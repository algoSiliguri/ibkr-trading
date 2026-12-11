"""Strategy #4 variant #1 verdict on the development period (PRODUCT.md "Daily verdict rules v2").

    uv run python -m research.s4_verdict [--out-dir docs/reports]

Reads the stored ETF daily bars only; no broker connection. The development period runs from 2002-01-02 to the day
before the held-out start (36 months before the latest stored session). Bars from the held-out start on are dropped
at load, before any scan, so that period is never read or run; trades still open at the end of the development window
are excluded from the metrics and reported. This command never records or runs the held-out run.

`analyze` is a pure function over data in memory; `main` loads the stores, calls it and writes the JSON, Markdown and
HTML reports. The JSON carries `kind: pool` and `pool.long` so the research hub lists it (strategy #4 is long only).
"""

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from barstore.report import ET
from research import etf_dip as E
from research.pool_verdict import session_bootstrap
from research.pullback import _by_day, with_slippage
from research.report import RESAMPLES, SENSITIVITY_SLIPPAGE, metrics
from research.s2_verdict import (EDGE_AVG_R, EDGE_MAX_DRAWDOWN_R, EDGE_MAX_STREAK, MISSING_BAR_LIMIT, _f, edge_failures,
                                 to_bars)
from research.s2_verdict import render_html as _render_html, render_markdown as _render_markdown
from research.trades import Costs, load_costs
from research.variants import get_variant, months_before, require_committed, REGISTRY_FILE, variants_tried

VARIANT = 4
HELDOUT_MONTHS = 36
MIN_TRADES = 100
MIN_ENTRY_DAYS = 100
FIRST_SESSION = date(2002, 1, 2)
STALE_AFTER = 5  # a fund with no bar in the last 5 sessions of the window is listed as having no recent bar
SEED = 20251205
REPORT_NAME = "178-strategy-4-variant1-development"
CAVEAT = ("IBKR documents its TRADES and ADJUSTED_LAST daily bars as split-adjusted as of the fetch date, so prices "
          "are not split-corrected here; report only, no repair.")


def heldout_start_for(last_session: date) -> date:
    return months_before(last_session, HELDOUT_MONTHS)


# --- statistics ----------------------------------------------------------------------------------------------------


def _exit_order(trades):
    return sorted(trades, key=lambda t: (t.exit_time, t.entry_time, t.signal.symbol))


def losing_entry_day_streak(trades) -> int:
    """Longest run of consecutive entry days whose trades' total net R is below 0 (days with no entry are skipped)."""
    by: dict = defaultdict(float)
    for t in trades:
        by[t.entry_session] += float(t.net_r)
    streak = run = 0
    for d in sorted(by):
        run = run + 1 if by[d] < 0 else 0
        streak = max(streak, run)
    return streak


def _drawdown_r(net_r: list) -> float:
    """Largest fall of the cumulative net R from a peak (the start counts as a peak), in exact decimal arithmetic so a
    drawdown of exactly 20R is never pushed over the limit by float rounding."""
    cum = peak = dd = Decimal(0)
    for x in net_r:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return float(dd)


def as_traded_stats(trades) -> dict:
    """Drawdown on the trade-by-trade curve in exit order (never merged by day), losing streak by entry day."""
    ordered = _exit_order(trades)
    return {"trades": len(ordered), "entry_days": len({t.entry_session for t in trades}),
            "max_drawdown_r": _drawdown_r([t.net_r for t in ordered]) if ordered else None,
            "longest_losing_streak": losing_entry_day_streak(trades)}


def stats(base: list, sens: list, resamples: int = RESAMPLES) -> dict:
    """Results of trades at $0.01 (`base`) and the same trades at $0.02 (`sens`, same order). The bootstrap resamples
    whole entry days (trading days with at least one trade)."""
    r, r2 = [float(t.net_r) for t in base], [float(t.net_r) for t in sens]
    days = [t.entry_session for t in base]
    wins, losses = [x for x in r if x > 0], [x for x in r if x < 0]
    out = {"trades": len(r), "entry_days": len(set(days)), "average_r": None, "ci_low": None, "ci_high": None,
           "average_r_at_0_02": None, "win_rate": None, "average_win_r": None, "average_loss_r": None,
           "reward_to_risk": None, "holding_days": None}
    if r:
        lo, hi = session_bootstrap(r, days, resamples, SEED)
        out.update(average_r=sum(r) / len(r), ci_low=lo, ci_high=hi, average_r_at_0_02=sum(r2) / len(r2),
                   win_rate=len(wins) / len(r), average_win_r=sum(wins) / len(wins) if wins else None,
                   average_loss_r=sum(losses) / len(losses) if losses else None,
                   reward_to_risk=metrics(r)["reward_to_risk"],
                   holding_days=sum((t.exit_session - t.entry_session).days for t in base) / len(base))
    return out


def decide(main: dict, at: dict, data: dict) -> dict:
    """edge / no edge / no verdict: pooled missing bars, sample (trades and entry days), then the edge rule.
    Survivorship is report only and never blocks."""
    blocks = []
    if data["missing_bar_share"] > MISSING_BAR_LIMIT:
        blocks.append(f"data: missing bars are {data['missing_bar_share']:.3%} of fund-days pooled, over the "
                      f"{MISSING_BAR_LIMIT:.0%} limit")
    if main["trades"] < MIN_TRADES:
        blocks.append(f"insufficient sample: {main['trades']} of {MIN_TRADES} closed trades")
    if main["entry_days"] < MIN_ENTRY_DAYS:
        blocks.append(f"insufficient sample: {main['entry_days']} of {MIN_ENTRY_DAYS} distinct entry days")
    fails = edge_failures(main, at)
    if blocks:
        return {"verdict": "No verdict", "rule": blocks[0], "all_rules": blocks, "edge_rule_failures": fails,
                "edge_rule_on_data_as_is": "met" if not fails else "not met"}
    if fails:
        return {"verdict": "No edge", "rule": fails[0], "all_rules": fails, "edge_rule_failures": fails}
    return {"verdict": "Edge", "rule": "average net R at least +0.10, CI lower bound above 0, average above 0 at "
            "$0.02/share, as-traded drawdown and entry-day losing streak within limits", "all_rules": [],
            "edge_rule_failures": []}


# --- reasons -------------------------------------------------------------------------------------------------------


_REASONS = (("entry session is beyond", "entry session beyond the development window (left out)"),
            ("entry bar", "entry bar missing or unusable"),
            ("entry open", "entry skipped: open at or below the stop (gap over 2 ATR)"),
            ("sizing gives", "sizing gives under 1 share"),
            ("adjusted entry open", "entry skipped: adjusted open at or above the 5-session average (target already reached)"),
            ("zero ATR", "excluded day: zero ATR"))


def category(reason: str) -> str:
    for prefix, label in _REASONS:
        if reason.startswith(prefix):
            return label
    out = re.sub(r"\d{4}-\d\d-\d\d", "<date>", reason)
    out = re.sub(r"\(\d+\)", "", out)
    return re.sub(r"\d+ missing", "N missing", out)


def _count(reasons) -> dict[str, int]:
    return dict(sorted(Counter(category(r) for r in reasons).items(), key=lambda kv: (-kv[1], kv[0])))


# --- missing bars --------------------------------------------------------------------------------------------------


def missing_bar_stats(actual: dict, adjusted: dict, days: list[date]) -> dict:
    """Fund-days over `days` (the development sessions from 2002-01-02), each fund counted only from its first stored
    bar, so a fund that did not exist yet (EEM before 2003-04-11) is never missing. A day is missing when either the
    actual or the adjusted bar is absent or unusable. Eligible: mean actual close x volume over T-19..T at least
    $10M with every bar of that window usable. Nothing is filled."""
    cal = E._calendar(actual, adjusted, extra=[days[0], days[-1]] if days else ())
    idx = {d: i for i, d in enumerate(cal.days)}
    funds, tot = {}, {"fund_days": 0, "missing": 0, "eligible_days": 0, "eligible_missing": 0}
    for sym in sorted(set(actual) | set(adjusted)):
        a, j = _by_day(actual.get(sym, ())), _by_day(adjusted.get(sym, ()))
        present = sorted((set(a) | set(j)) & set(idx))
        first = present[0] if present else None
        usable = {d: (E._slot(a, d, volume=True)[0], E._slot(j, d)[0]) for d in idx if d in a or d in j}
        row = {"first_bar": str(first) if first else None, "days": 0, "missing": [], "eligible_days": 0,
               "eligible_missing": 0}
        for d in days:
            if first is None or d < first:
                continue
            ab, jb = usable.get(d, (None, None))
            row["days"] += 1
            window = [usable.get(cal.days[k], (None, None))[0] for k in range(idx[d] - 19, idx[d] + 1)] if idx[d] >= 19 else []
            eligible = bool(window) and all(w is not None for w in window) and \
                sum(w.close * w.volume for w in window) / 20 >= E.MIN_DOLLAR_VOLUME
            row["eligible_days"] += eligible
            if ab is None or jb is None:
                row["missing"].append(str(d))
                row["eligible_missing"] += eligible
        row["missing_count"] = len(row["missing"])
        row["rate"] = row["missing_count"] / row["days"] if row["days"] else 0.0
        funds[sym] = row
        tot["fund_days"] += row["days"]
        tot["missing"] += row["missing_count"]
        tot["eligible_days"] += row["eligible_days"]
        tot["eligible_missing"] += row["eligible_missing"]
    return {"funds": funds, **tot, "missing_bar_share": tot["missing"] / tot["fund_days"] if tot["fund_days"] else 0.0,
            "eligible_missing_share": tot["eligible_missing"] / tot["eligible_days"] if tot["eligible_days"] else 0.0,
            "missing_bar_limit": MISSING_BAR_LIMIT}


# --- the run -------------------------------------------------------------------------------------------------------


def development_end(actual: dict, heldout: date) -> date:
    """The last NYSE session before the held-out start: the end of the development window even when the stored bars
    stop earlier, so missing final sessions count as missing bars instead of shortening the run."""
    cal = E._calendar(actual, extra=[heldout])
    return max(d for d in cal.days if d < heldout)


def analyze(actual: dict, adjusted: dict, not_servable: dict[str, str], span: tuple[date, date], heldout: date,
            costs: Costs, variants_tried: int, resamples: int = RESAMPLES) -> dict:
    """The whole development-period report. `actual`/`adjusted`: bars of servable funds, none on or after `heldout`.
    Bars after `span[1]` are ignored, so no entry or exit outside the reported window can reach the verdict."""
    late = [(s, b.date.astimezone(ET).date()) for bars in (actual, adjusted) for s, bs in bars.items() for b in bs
            if b.date.astimezone(ET).date() >= heldout]
    if late:
        raise ValueError(f"bars on or after the held-out start {heldout} were passed in: {late[:3]}")
    actual = {s: [b for b in bs if b.date.astimezone(ET).date() <= span[1]] for s, bs in actual.items()}
    adjusted = {s: [b for b in bs if b.date.astimezone(ET).date() <= span[1]] for s, bs in adjusted.items()}
    scan = E.find_signals(actual, adjusted, costs, span=span)
    run = E.simulate_trades(actual, adjusted, scan.signals, costs)
    sens_costs = with_slippage(costs, SENSITIVITY_SLIPPAGE)
    sens = E.simulate_trades(actual, adjusted, scan.signals, sens_costs)
    key = lambda t: (t.signal.symbol, t.signal.session)
    sens_by = {key(t): t for t in sens.trades}
    taken = E.simulate_as_traded(actual, adjusted, scan.signals, costs)
    taken_sens = {key(t): t for t in E.simulate_as_traded(actual, adjusted, scan.signals, sens_costs).trades}

    main = stats(list(run.trades), [sens_by[key(t)] for t in run.trades], resamples)
    at = {**as_traded_stats(taken.trades),
          **{k: v for k, v in stats(list(taken.trades), [taken_sens[key(t)] for t in taken.trades], resamples).items()
             if k not in ("trades", "entry_days")}}

    cal = E._calendar(actual, adjusted, extra=span)
    days = [d for d in cal.days if max(span[0], FIRST_SESSION) <= d <= span[1]]
    miss = missing_bar_stats(actual, adjusted, days)
    tail = days[-STALE_AFTER:]
    funds = {s: r for s, r in miss["funds"].items()}
    last_bar = lambda s: max(b.date.astimezone(ET).date() for b in (*actual.get(s, ()), *adjusted.get(s, ())))
    stale = {s: f"last bar {last_bar(s)}; closure not verified" for s in funds
             if tail and funds[s]["first_bar"] and last_bar(s) < tail[0]}
    surv = {"funds_expected": len(E.UNIVERSE), "funds_with_bars": len(funds),
            "unservable": dict(sorted(not_servable.items())), "no_recent_bar": dict(sorted(stale.items())),
            "note": "report only: a fund with no recent stored bar may be closed or its fetch incomplete; nothing is "
                    "filled in"}
    stress = {"stress_days": len(scan.stress_days),
              "sigma_invalid_sessions": len(scan.sigma_invalid_days),
              "few_prior_sessions": len(scan.few_prior_days),
              "partial_lookback_sessions": scan.partial_lookback_count}
    taken_gaps = [g for g in taken.gaps if g.reason != E.OPEN_AT_END]
    taken_open = [g for g in taken.gaps if g.reason == E.OPEN_AT_END]
    skips = {"signals": len(scan.signals), "repeat_signals": len(run.repeat_signals),
             "skipped_signals_by_reason": _count(x.reason for x in run.skipped_signals),
             "skipped_signals_total": len(run.skipped_signals),
             "trade_gaps_by_reason": _count(g.reason for g in run.gaps), "trade_gaps_total": len(run.gaps),
             "trade_gaps": [{"symbol": g.signal.symbol, "signal": str(g.signal.session), "missing": str(g.missing),
                             "reason": g.reason} for g in sorted(run.gaps, key=lambda g: (g.signal.session, g.signal.symbol))],
             "open_at_window_end": [{"symbol": o.signal.symbol, "signal": str(o.signal.session),
                                     "entry": str(o.entry_session)}
                                    for o in sorted(run.open_at_end, key=lambda o: (o.signal.session, o.signal.symbol))],
             "as_traded_skipped_signals_by_reason": _count(x.reason for x in taken.skipped_signals),
             "as_traded_skipped_signals_total": len(taken.skipped_signals),
             "as_traded_trade_gaps_by_reason": _count(g.reason for g in taken_gaps),
             "as_traded_trade_gaps_total": len(taken_gaps),
             "as_traded_trade_gaps": [{"symbol": g.signal.symbol, "signal": str(g.signal.session),
                                       "missing": str(g.missing), "reason": g.reason}
                                      for g in sorted(taken_gaps, key=lambda g: (g.signal.session, g.signal.symbol))],
             "as_traded_open_at_window_end": [
                 {"symbol": o.signal.symbol, "signal": str(o.signal.session), "entry": str(o.entry_session)}
                 for o in sorted(taken_open, key=lambda o: (o.signal.session, o.signal.symbol))],
             "as_traded_not_taken_by_reason": _count(r for _, r in taken.skipped),
             "as_traded_not_taken_total": len(taken.skipped),
             "as_traded_repeat_signals": len(taken.repeat_signals),
             "excluded_days_by_reason": _count(x.reason for x in scan.excluded), "excluded_days_total": len(scan.excluded)}
    data = {"fund_days": miss["fund_days"], "missing_bar_fund_days": miss["missing"],
            "missing_bar_share": miss["missing_bar_share"], "missing_bar_limit": MISSING_BAR_LIMIT,
            "eligible_fund_days": miss["eligible_days"], "eligible_missing": miss["eligible_missing"],
            "eligible_missing_share": miss["eligible_missing_share"],
            "per_fund": {s: {k: r[k] for k in ("first_bar", "days", "missing_count", "rate", "eligible_days",
                                               "eligible_missing")} for s, r in funds.items()},
            "bars_not_used": len(scan.ignored)}
    verdict = decide(main, at, data)
    v = {"verdict": verdict["verdict"], "decision": verdict["verdict"], "average_r": main["average_r"],
         "ci_low": main["ci_low"], "trades": main["trades"]}
    return {"kind": "pool", "strategy": 4, "variant": VARIANT, "variants_tried": variants_tried,
            "period": "development", "span": [str(span[0]), str(span[1])], "heldout_start": str(heldout),
            "heldout_run": False, "bootstrap": {"resamples": resamples, "seed": SEED, "confidence": 0.95},
            "pool": {"long": v, "short": {"verdict": "Not traded", "decision": "Not traded", "average_r": None,
                                          "ci_low": None, "trades": 0}},
            "verdict": verdict, "every_signal": main, "as_traded": at, "skips": skips, "stress": stress,
            "survivorship": surv, "data": data, "caveat": CAVEAT, "sessions": len(days)}


# --- rendering -----------------------------------------------------------------------------------------------------


def blocks(rep: dict) -> list:
    m, at, sk, st, sv, da, vd = (rep[k] for k in ("every_signal", "as_traded", "skips", "stress", "survivorship",
                                                  "data", "verdict"))
    pct = lambda x: "n/a" if x is None else f"{100 * x:.1f}%"
    table = lambda d: [[k, f"{n:,}"] for k, n in d.items()] or [["none", "0"]]
    out = [("h1", f"Strategy #4 variant #1 (registry id {rep['variant']}): verdict on development data "
                  f"({rep['span'][0]} to {rep['span'][1]})"),
           ("p", f"Verdict: {vd['verdict']}. Deciding rule: {vd['rule']}."),
           ("p", f"Long only. Net R after commission and slippage ($0.01/share per side; $0.02 sensitivity). "
                 f"Intervals: 95% bootstrap over whole trading days, {rep['bootstrap']['resamples']:,} resamples, "
                 f"seed {rep['bootstrap']['seed']}. {rep['variants_tried']} variant tried. The held-out period "
                 f"(from {rep['heldout_start']}) was not run or used."),
           ("p", "Every-signal results are the verdict population: every eligible signal, no position limits."),
           ("h2", "Every-signal results"),
           ("table", ["closed trades", "distinct entry days", "average net R [95% CI]", "average at $0.02", "win rate",
                      "average win R", "average loss R", "reward-to-risk", "holding days"],
            [[m["trades"], m["entry_days"], f"{_f(m['average_r'])} [{_f(m['ci_low'])}, {_f(m['ci_high'])}]",
              _f(m["average_r_at_0_02"]), pct(m["win_rate"]), _f(m["average_win_r"]), _f(m["average_loss_r"]),
              _f(m["reward_to_risk"]), _f(m["holding_days"])]]),
           ("h2", "As-traded run (2 new entries a day, 6 open, 2 per group, lowest RSI(2) first)"),
           ("table", ["closed trades", "distinct entry days", "average net R [95% CI]", "average at $0.02",
                      "win rate", "average win R", "average loss R", "reward-to-risk",
                      "max drawdown, trade by trade (R)", "longest losing streak (entry days)"],
            [[at["trades"], at["entry_days"], f"{_f(at['average_r'])} [{_f(at['ci_low'])}, {_f(at['ci_high'])}]",
              _f(at["average_r_at_0_02"]), pct(at["win_rate"]), _f(at["average_win_r"]),
              _f(at["average_loss_r"]), _f(at["reward_to_risk"]), _f(at["max_drawdown_r"]), at["longest_losing_streak"]]]),
           ("h2", "Stress"),
           ("p", f"Stress-on sessions: {st['stress_days']:,}. Sessions excluded because today's σ is invalid: "
                 f"{st['sigma_invalid_sessions']:,}. Sessions excluded because fewer than 202 prior σ values are valid: "
                 f"{st['few_prior_sessions']:,}. Partial-lookback sessions (202 to 251 valid prior values): "
                 f"{st['partial_lookback_sessions']:,}."),
           ("h2", "Skips and exclusions by reason"),
           ("p", f"{sk['signals']:,} signals; {sk['repeat_signals']:,} repeat signals while the fund's trade was open "
                 f"(counted, not traded)."),
           ("h3", f"Skipped signals ({sk['skipped_signals_total']})"),
           ("table", ["reason", "count"], table(sk["skipped_signals_by_reason"])),
           ("h3", f"Trade gaps, trade excluded ({sk['trade_gaps_total']})"),
           ("table", ["reason", "count"], table(sk["trade_gaps_by_reason"])),
           ("table", ["symbol", "signal day", "missing session", "reason"],
            [[g["symbol"], g["signal"], g["missing"], g["reason"]] for g in sk["trade_gaps"]] or [["none", "", "", ""]]),
           ("h3", f"Trades still open at the end of the development window, excluded from the metrics "
                  f"({len(sk['open_at_window_end'])})"),
           ("p", "Symbol, signal day and entry day of each are listed in the JSON report (skips.open_at_window_end)."),
           ("h3", f"As-traded run, skipped signals ({sk['as_traded_skipped_signals_total']})"),
           ("table", ["reason", "count"], table(sk["as_traded_skipped_signals_by_reason"])),
           ("h3", f"As-traded run, trade gaps, trade excluded ({sk['as_traded_trade_gaps_total']})"),
           ("table", ["reason", "count"], table(sk["as_traded_trade_gaps_by_reason"])),
           ("table", ["symbol", "signal day", "missing session", "reason"],
            [[g["symbol"], g["signal"], g["missing"], g["reason"]] for g in sk["as_traded_trade_gaps"]]
            or [["none", "", "", ""]]),
           ("p", f"As-traded run, trades still open at the end of the development window, excluded from the metrics: "
                 f"{len(sk['as_traded_open_at_window_end'])} (listed in the JSON report)."),
           ("h3", f"As-traded run, trades not taken ({sk['as_traded_not_taken_total']})"),
           ("table", ["reason", "count"], table(sk["as_traded_not_taken_by_reason"])),
           ("h3", f"Excluded fund-days ({sk['excluded_days_total']:,})"),
           ("table", ["reason", "count"], table(sk["excluded_days_by_reason"])),
           ("h2", "Survivorship (report only)"),
           ("p", f"{sv['funds_with_bars']} of {sv['funds_expected']} funds have stored bars. "
                 f"Unservable: {len(sv['unservable'])}; no bar in the last {STALE_AFTER} sessions (closure not verified): "
                 f"{len(sv['no_recent_bar'])}. Nothing is filled in."),
           ("table", ["fund", "status"], [[s, f"unservable: {r}"] for s, r in sv["unservable"].items()] +
            [[s, f"no recent bar: {r}"] for s, r in sv["no_recent_bar"].items()] or [["none", ""]]),
           ("h2", "Data"),
           ("p", f"Missing bars (either series), pooled over fund-days counted from each fund's first bar: "
                 f"{da['missing_bar_fund_days']:,} of {da['fund_days']:,} = {da['missing_bar_share']:.3%} "
                 f"(limit {da['missing_bar_limit']:.0%})."),
           ("p", f"On $10M-eligible fund-days: {da['eligible_missing']:,} of {da['eligible_fund_days']:,} = "
                 f"{da['eligible_missing_share']:.3%}."),
           ("table", ["fund", "first bar", "days", "missing", "rate", "eligible days", "eligible missing"],
            [[s, r["first_bar"], f"{r['days']:,}", r["missing_count"], f"{r['rate']:.3%}", f"{r['eligible_days']:,}",
              r["eligible_missing"]] for s, r in da["per_fund"].items()]),
           ("p", f"{da['bars_not_used']} bars were not used (no NYSE session, unusable, or not in the fixed universe)."),
           ("p", f"Caveat: {rep['caveat']}"),
           ("h2", "Verdict rules checked"),
           ("table", ["rule"], [[x] for x in vd["all_rules"]] or [["none triggered"]])]
    if vd.get("edge_rule_on_data_as_is"):
        out.append(("p", f"For information only, the edge rule on the data as it stands: {vd['edge_rule_on_data_as_is']}"
                         + (f" ({'; '.join(vd['edge_rule_failures'])})." if vd["edge_rule_failures"] else ".")))
    return out


def render_markdown(rep: dict) -> str:
    return _render_markdown(rep, blocks(rep))


def render_html(rep: dict) -> str:
    return _render_html(rep, blocks(rep), title="Strategy #4 verdict")


# --- the command ---------------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    from barstore.daily import daily_store, load_daily

    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "docs" / "reports")
    a = p.parse_args(argv)
    variant = get_variant(VARIANT)
    if variant.strategy != 4:
        raise SystemExit(f"REFUSED: variant {VARIANT} is not a strategy #4 variant")
    require_committed(REGISTRY_FILE)
    stored, not_servable = {}, {}
    for s in E.UNIVERSE:
        by = {w: load_daily(daily_store(s, w))[0] for w in ("TRADES", "ADJUSTED_LAST") if daily_store(s, w).exists()}
        if any(by.values()):
            stored[s] = by
        else:
            not_servable[s] = "no stored bars"
    latest = max(b.session for by in stored.values() for bars in by.values() for b in bars)
    heldout = heldout_start_for(latest)
    actual, adjusted = {}, {}
    for s, by in stored.items():  # only development bars are converted: the held-out period is dropped here, unused
        for what, into in (("TRADES", actual), ("ADJUSTED_LAST", adjusted)):
            if what in by:
                into[s] = to_bars([b for b in by[what] if b.session < heldout])
    del stored
    last_dev = development_end(actual, heldout)
    rep = analyze(actual, adjusted, not_servable, (FIRST_SESSION, last_dev), heldout, load_costs(VARIANT),
                  variants_tried(4))
    md = render_markdown(rep)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / f"{REPORT_NAME}.json").write_text(json.dumps(rep, indent=2) + "\n")
    (a.out_dir / f"{REPORT_NAME}.md").write_text(md)
    (a.out_dir / f"{REPORT_NAME}.html").write_text(render_html(rep))
    print(md)


if __name__ == "__main__":
    main()
