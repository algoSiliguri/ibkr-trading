"""Strategy #4 diagnostic (#197): how much two simulator conventions move the development result.

    uv run python -m research.s4_diagnostic [--out-dir docs/reports]

Diagnostic only. The frozen verdict, strategy file and variant registry are untouched, and no result here can revive
Strategy #4. Reads stored development bars only: the held-out period is dropped at load and `analyze` refuses bars
on or after the held-out start.

Cases: frozen; alternative entry (every signal sizing to at least 1 share enters at T+1's open whatever it is, then
follows the stop, target and time rules from that session); dividends credited; both.

Dividend method: ADJUSTED_LAST is dividend-adjusted, TRADES is not, so f = adjusted close / actual close steps down
at an ex-date D. With P the session before D, the distribution per share is  close_P x (1 - f_P / f_D)  (actual close
of P). A step under DIVIDEND_MIN_STEP of the price is rounding noise and is no distribution. A trade holds a
distribution when entry_session < D <= exit_session (held at P's close). Where P or D lacks a usable bar in either
series the distribution cannot be derived: it is counted and listed, never estimated.
"""

import argparse
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from barstore.report import ET
from research import etf_dip as E
from research import s4_verdict as V
from research.pullback import _by_day
from research.s2_verdict import to_bars
from research.trades import Costs, load_costs
from research.variants import REGISTRY_FILE, require_committed

REPORT_NAME = "197-strategy-4-open-skip-dividend-diagnostic"
DIVIDEND_MIN_STEP = Decimal("0.0005")  # 0.05% of price
CASES = (("frozen", False, False), ("alternative entry", True, False), ("dividends credited", False, True),
         ("alternative entry and dividends credited", True, True))


def credit_dividends(trades, actual, adjusted):
    """Trades with dividend_per_share set, plus the credits [(symbol, ex-date, per share)] per trade and the
    distributions that could not be derived [(symbol, ex-date)] (duplicates across trades removed)."""
    cal = E._calendar(actual, adjusted, extra=[t.entry_session for t in trades] + [t.exit_session for t in trades])
    idx = {d: i for i, d in enumerate(cal.days)}
    a = {s: _by_day(b) for s, b in actual.items()}
    j = {s: _by_day(b) for s, b in adjusted.items()}
    out, credits, unknown = [], [], set()
    for t in trades:
        sym, total = t.signal.symbol, Decimal(0)
        for k in range(idx[t.entry_session] + 1, idx[t.exit_session] + 1):
            p, d = cal.days[k - 1], cal.days[k]
            (ap, _), (jp, _), (ad, _), (jd, _) = (E._slot(a.get(sym, {}), p), E._slot(j.get(sym, {}), p),
                                                  E._slot(a.get(sym, {}), d), E._slot(j.get(sym, {}), d))
            if None in (ap, jp, ad, jd):
                unknown.add((sym, d))
                continue
            step = 1 - (jp.close / ap.close) / (jd.close / ad.close)
            if step > DIVIDEND_MIN_STEP:
                amount = ap.close * step
                total += amount
                credits.append((sym, d, amount))
        out.append(replace(t, dividend_per_share=total))
    return out, credits, sorted(unknown)


def _case(actual, adjusted, signals, costs, alt: bool, divs: bool) -> dict:
    run = E.simulate_trades(actual, adjusted, signals, costs, enter_at_any_open=alt)
    taken = E.simulate_as_traded(actual, adjusted, signals, costs, enter_at_any_open=alt)
    res, unknown, n_credits = {}, set(), {}
    for name, trades in (("every_signal", list(run.trades)), ("as_traded", list(taken.trades))):
        if divs:
            trades, credits, miss = credit_dividends(trades, actual, adjusted)
            unknown |= set(miss)
            n_credits[name] = len(credits)
        ordered = V._exit_order(trades)
        r = [float(t.net_r) for t in trades]
        res[name] = {"trades": len(trades), "average_net_r": sum(r) / len(r) if r else None}
        if name == "as_traded":
            res[name]["max_drawdown_r"] = V._drawdown_r([t.net_r for t in ordered]) if ordered else None
    res["distributions_credited"] = n_credits.get("every_signal", 0) if divs else 0
    res["distributions_credited_as_traded"] = n_credits.get("as_traded", 0) if divs else 0
    res["distributions_not_derivable"] = [{"symbol": s, "ex_date": str(d)} for s, d in sorted(unknown)]
    return res


def analyze(actual: dict, adjusted: dict, span: tuple[date, date], heldout: date, costs: Costs) -> dict:
    if span[1] >= heldout:
        raise ValueError(f"diagnostic window {span} reaches the held-out start {heldout}")
    late = [(s, b.date.astimezone(ET).date()) for bars in (actual, adjusted) for s, bs in bars.items() for b in bs
            if b.date.astimezone(ET).date() >= heldout]
    if late:
        raise ValueError(f"bars on or after the held-out start {heldout} were passed in: {late[:3]}")
    actual = {s: [b for b in bs if b.date.astimezone(ET).date() <= span[1]] for s, bs in actual.items()}
    adjusted = {s: [b for b in bs if b.date.astimezone(ET).date() <= span[1]] for s, bs in adjusted.items()}
    signals = E.find_signals(actual, adjusted, costs, span=span).signals
    return {"kind": "diagnostic", "strategy": 4, "issue": 197, "period": "development",
            "span": [str(span[0]), str(span[1])], "heldout_start": str(heldout), "heldout_run": False,
            "signals": len(signals), "dividend_method": __doc__.split("Dividend method: ")[1].split("\n\n")[0],
            "cases": {name: _case(actual, adjusted, signals, costs, alt, divs) for name, alt, divs in CASES}}


def render_markdown(rep: dict) -> str:
    f = lambda x: "n/a" if x is None else f"{x:.4f}"
    lines = [f"# Strategy #4 diagnostic: open-price skips and uncredited dividends ({rep['span'][0]} to "
             f"{rep['span'][1]})", "",
             "Diagnostic only: the frozen verdict, strategy file and variant registry are unchanged and no result "
             f"here can revive Strategy #4. The held-out period (from {rep['heldout_start']}) was not read. "
             f"{rep['signals']:,} signals.", "",
             "Dividend method: " + " ".join(rep["dividend_method"].split()), "",
             "| case | every-signal trades | every-signal avg net R | as-traded trades | as-traded avg net R | "
             "as-traded max drawdown (R) | distributions credited (every-signal / as-traded) | not derivable |",
             "|---|---|---|---|---|---|---|---|"]
    for name, c in rep["cases"].items():
        e, t = c["every_signal"], c["as_traded"]
        lines.append(f"| {name} | {e['trades']:,} | {f(e['average_net_r'])} | {t['trades']:,} | "
                     f"{f(t['average_net_r'])} | {f(t['max_drawdown_r'])} | {c['distributions_credited']:,} / "
                     f"{c['distributions_credited_as_traded']:,} | {len(c['distributions_not_derivable'])} |")
    for name, c in rep["cases"].items():
        if c["distributions_not_derivable"]:
            lines += ["", f"Distributions that could not be derived ({name}):", ""]
            lines += [f"- {x['symbol']} {x['ex_date']}" for x in c["distributions_not_derivable"]]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    from barstore.daily import daily_store, load_daily

    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "docs" / "reports")
    a = p.parse_args(argv)
    require_committed(REGISTRY_FILE)
    stored = {}
    for s in E.UNIVERSE:
        by = {w: load_daily(daily_store(s, w))[0] for w in ("TRADES", "ADJUSTED_LAST") if daily_store(s, w).exists()}
        if any(by.values()):
            stored[s] = by
    latest = max(b.session for by in stored.values() for bars in by.values() for b in bars)
    heldout = V.heldout_start_for(latest)
    actual, adjusted = {}, {}
    for s, by in stored.items():
        for what, into in (("TRADES", actual), ("ADJUSTED_LAST", adjusted)):
            if what in by:
                into[s] = to_bars([b for b in by[what] if b.session < heldout])
    del stored
    last_dev = V.development_end(actual, heldout)
    rep = analyze(actual, adjusted, (V.FIRST_SESSION, last_dev), heldout, load_costs(V.VARIANT))
    md = render_markdown(rep)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / f"{REPORT_NAME}.json").write_text(json.dumps(rep, indent=2) + "\n")
    (a.out_dir / f"{REPORT_NAME}.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
