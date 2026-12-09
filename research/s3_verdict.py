"""Strategy #3 variant #1 verdict on the development period (PRODUCT.md "Decision rules (strategy #3 verdict)").

    uv run python -m research.s3_verdict [--out-dir docs/reports]

Reads the stored daily bars and committed membership only; no broker connection. The held-out period (the last 12
months of stored history) is never used: bars from its first day on are dropped before any scan, trades still open
at the end of the development window are excluded from the metrics and reported. This command never records or
runs the held-out run.

`analyze` is a pure function over data in memory; `main` loads the stores, calls it and writes the JSON, Markdown and
HTML reports. The JSON carries `kind: pool` and `pool.long` so the research hub lists it (strategy #3 is long only).
"""

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from barstore.report import ET
from research import breakout as bo
from research.report import RESAMPLES, metrics, SENSITIVITY_SLIPPAGE
from research.s2_verdict import (EDGE_AVG_R, EDGE_MAX_DRAWDOWN_R, EDGE_MAX_STREAK, MIN_TRADES, MISSING_BAR_LIMIT,
                                 _f, as_traded_stats, edge_failures, fill_in, heldout_start_for, membership_fn, stats,
                                 to_bars)
from research.s2_verdict import render_html as _render_html, render_markdown as _render_markdown
from research.trades import Costs, load_costs
from research.pullback import with_slippage
from research.variants import get_variant, require_committed, REGISTRY_FILE, variants_tried

VARIANT = 3
REPORT_NAME = "146-strategy-3-variant1-development"
CAVEAT = ("IBKR documents its TRADES daily bars as split-adjusted, so \"actual\" prices are as of the fetch date; "
          "splits are not undone here.")
SEED = 20251205


def decide(main: dict, at: dict, surv: dict, data: dict) -> dict:
    """edge / no edge / no verdict: missing bars, the worst-case fill-in, sample size, then the edge rule.
    There is no hard ceiling on unservable member-days: the fill-in check is the survivorship gate."""
    blocks = []
    if data["missing_bar_share"] > MISSING_BAR_LIMIT:
        blocks.append(f"data: missing daily bars are {data['missing_bar_share']:.3%} of servable member-days, over the "
                      f"{MISSING_BAR_LIMIT:.0%} limit")
    if not surv["fill_in"]["passes"]:
        blocks.append("survivorship: adding the expected missing trades as -1R trades fails the edge rule")
    if main["trades"] < MIN_TRADES:
        blocks.append(f"insufficient sample: {main['trades']} of {MIN_TRADES} trades")
    fails = edge_failures(main, at)
    if blocks:
        return {"verdict": "No verdict", "rule": blocks[0], "all_rules": blocks, "edge_rule_failures": fails,
                "edge_rule_on_data_as_is": "met" if not fails else "not met"}
    if fails:
        return {"verdict": "No edge", "rule": fails[0], "all_rules": fails, "edge_rule_failures": fails}
    return {"verdict": "Edge", "rule": "average net R at least +0.10, CI lower bound above 0, average above 0 at "
            "$0.02/share, as-traded drawdown and losing streak within limits", "all_rules": [], "edge_rule_failures": []}


_REASONS = (("entry bar", "entry bar missing or unusable"), ("entry open", "entry skipped: open at or below the stop (gap over 2 ATR)"),
            ("sizing gives", "sizing gives under 1 share"), ("no NYSE entry session", "no entry session after the signal"),
            ("insufficient history", "excluded day: insufficient history"), ("zero ATR", "excluded day: zero ATR"),
            ("missing or unusable bars", "excluded day: missing or unusable bar in a required lookback window"),
            ("Donchian exit open", "trade gap: Donchian exit open missing or unusable"),
            ("actual bar", "trade gap: actual bar missing or unusable while the trade was open"),
            ("adjusted bar", "trade gap: adjusted bar missing or unusable while the trade was open"),
            ("adjusted exit lookback", "trade gap: adjusted exit lookback has a missing bar"),
            ("insufficient history for", "trade gap: insufficient history for the exit lookback"))


def category(reason: str) -> str:
    if "beyond the evaluation window" in reason:
        return "entry on or after the held-out start (left out)"
    for prefix, label in _REASONS:
        if reason.startswith(prefix):
            return label
    return re.sub(r"\d{4}-\d\d-\d\d", "<date>", reason)


def _count(reasons) -> dict[str, int]:
    return dict(sorted(Counter(category(r) for r in reasons).items(), key=lambda kv: (-kv[1], kv[0])))


def fill_in_both(trades: list, sens: list, gaps: list, taken: list, taken_count: int, missing_days: int,
                 servable_days: int, resamples: int = RESAMPLES, every_open: int = 0) -> dict:
    """The worst-case survivorship check for the every-signal and the as-traded run. Each run gets its own expected
    missing trades (missing member-days x that run's observed trades per evaluated member-day), added as -1R.
    `taken`: the as-traded trades; `taken_count`: those plus the as-traded data-gap and still-open trades;
    `every_open`: every-signal trades still open at the window end (observed entries, unknown returns)."""
    fi = fill_in(trades, sens, missing_days, servable_days, resamples, observed=len(trades) + len(gaps) + every_open)
    n = round(missing_days * taken_count / servable_days) if servable_days else 0
    stressed = [float(t.net_r) for t in sorted(taken, key=lambda t: (t.exit_time, t.entry_time, t.signal.symbol))]
    base = len(stressed)
    for i in range(n):  # evenly spread through the exit order
        stressed.insert((i + 1) * base // (n + 1) + i, -1.0)
    streak = run = 0
    for x in stressed:
        run = run + 1 if x < 0 else 0
        streak = max(streak, run)
    dd = metrics(stressed)["max_drawdown_r"] if stressed else None
    within = n == 0 or (dd is not None and dd <= EDGE_MAX_DRAWDOWN_R and streak <= EDGE_MAX_STREAK)
    return {**fi, "as_traded_added_trades": n, "stress_max_drawdown_r": dd,
            "stress_longest_losing_streak": streak if stressed else None, "passes": fi["passes"] and within}


def analyze(actual: dict, adjusted: dict, spells: list, not_servable: dict[str, str], span: tuple[date, date],
            heldout: date, costs: Costs, resamples: int = RESAMPLES) -> dict:
    """The whole development-period report. `actual`/`adjusted`: bars of servable symbols, none on or after `heldout`."""
    late = [(s, b.date.astimezone(ET).date()) for bars in (actual, adjusted) for s, bs in bars.items() for b in bs
            if b.date.astimezone(ET).date() >= heldout]
    if late:
        raise ValueError(f"bars on or after the held-out start {heldout} were passed in: {late[:3]}")
    pit = membership_fn(spells)
    today = {s for s, _, r in spells if r is None}
    scan = bo.find_signals(actual, adjusted, lambda s, d: pit(s, d) or s in today, costs, span=span)
    cal = bo.calendar_for(actual, adjusted, extra=span)
    days = [d for d in cal.days if span[0] <= d <= span[1]]
    end = span[1]
    run = bo.simulate_trades(actual, adjusted, scan.signals, costs, end=end)
    sens = bo.simulate_trades(actual, adjusted, scan.signals, with_slippage(costs, SENSITIVITY_SLIPPAGE), end=end)
    key = lambda t: (t.signal.symbol, t.signal.session)
    sens_by = {key(t): t for t in sens.trades}
    pit_trades = [t for t in run.trades if pit(*key(t))]
    pit_sens = [sens_by[key(t)] for t in pit_trades]
    today_trades = [t for t in run.trades if t.signal.symbol in today]
    today_sens = [sens_by[key(t)] for t in today_trades]
    pit_gaps = [g for g in run.gaps if pit(*key(g))]
    pit_open = [o for o in run.open_trades if pit(*key(o))]

    member_days = defaultdict(set)
    for s, a, r in spells:
        member_days[s] |= {d for d in days if (a is None or a <= d) and (r is None or d < r)}
    total_md = sum(len(v) for v in member_days.values())
    servable_md = sum(len(v) for s, v in member_days.items() if s not in not_servable)
    ns_md = {s: len(member_days[s]) for s in not_servable if member_days.get(s)}
    have = {s: ({b.date.astimezone(ET).date() for b in actual.get(s, ())} & {b.date.astimezone(ET).date() for b in adjusted.get(s, ())})
            for s in member_days if s not in not_servable}
    missing_md = sum(len(ds - have[s]) for s, ds in member_days.items() if s not in not_servable)

    main = stats(pit_trades, pit_sens, resamples)
    taken = bo.as_traded(pit_trades, pit_gaps, pit_open)
    at = {**as_traded_stats(list(taken.trades)),
          **{k: v for k, v in stats(list(taken.trades), [sens_by[key(t)] for t in taken.trades], resamples).items()
             if k != "trades"}}
    fi = fill_in_both(pit_trades, pit_sens, pit_gaps, list(taken.trades),
                      len(taken.trades) + len(taken.gaps) + len(taken.open_trades),
                      sum(ns_md.values()), servable_md, resamples, every_open=len(pit_open))
    today_stats = stats(today_trades, today_sens, resamples)
    pit_skips = [x for x in run.skipped_signals if pit(x.signal.symbol, x.signal.session)]
    pit_excluded = [x for x in scan.excluded if pit(x.symbol, x.session)]
    data = {"member_days": total_md, "servable_member_days": servable_md, "missing_bar_member_days": missing_md,
            "missing_bar_share": missing_md / servable_md if servable_md else 0.0, "missing_bar_limit": MISSING_BAR_LIMIT,
            "excluded_days_by_reason": _count(x.reason for x in pit_excluded), "excluded_days_total": len(pit_excluded),
            "bars_not_used": len(scan.ignored)}
    ns_share = sum(ns_md.values()) / total_md if total_md else 0.0
    surv = {"member_days": total_md, "not_servable_member_days": sum(ns_md.values()), "not_servable_share": ns_share,
            "not_servable": {s: {"member_days": n, "reason": not_servable[s]} for s, n in sorted(ns_md.items())},
            "fill_in": fi, "today_list": {**today_stats, "symbols": len(today),
            "difference_average_r": None if main["average_r"] is None or today_stats["average_r"] is None
            else today_stats["average_r"] - main["average_r"]}}
    skips = {"signals_in_member_days": len([s for s in scan.signals if pit(s.symbol, s.session)]),
             "skipped_signals_by_reason": _count(x.reason for x in pit_skips), "skipped_signals_total": len(pit_skips),
             "trade_gaps_by_reason": _count(g.reason for g in pit_gaps), "trade_gaps_total": len(pit_gaps),
             "trade_gaps": [{"symbol": g.signal.symbol, "signal": str(g.signal.session), "missing": str(g.missing),
                             "reason": g.reason} for g in sorted(pit_gaps, key=lambda g: (g.signal.session, g.signal.symbol))],
             "open_at_window_end": [{"symbol": o.signal.symbol, "signal": str(o.signal.session), "entry": str(o.entry_session)}
                                    for o in sorted(pit_open, key=lambda o: (o.signal.session, o.signal.symbol))],
             "as_traded_skipped_by_reason": _count(r for _, r in taken.skipped),
             "excluded_days_by_reason": data["excluded_days_by_reason"], "excluded_days_total": len(pit_excluded)}
    verdict = decide(main, at, surv, data)
    v = {"verdict": verdict["verdict"], "decision": verdict["verdict"], "average_r": main["average_r"],
         "ci_low": main["ci_low"], "trades": main["trades"]}
    return {"kind": "pool", "strategy": 3, "variant": VARIANT, "variants_tried": variants_tried(3), "period": "development",
            "span": [str(span[0]), str(span[1])], "heldout_start": str(heldout), "heldout_run": False,
            "bootstrap": {"resamples": resamples, "seed": SEED, "confidence": 0.95},
            "pool": {"long": v, "short": {"verdict": "Not traded", "decision": "Not traded", "average_r": None, "ci_low": None,
                                          "trades": 0}},
            "verdict": verdict, "every_signal": main, "as_traded": at, "skips": skips, "survivorship": surv,
            "data": data, "caveat": CAVEAT, "sessions": len(days)}


def blocks(rep: dict) -> list:
    m, at, sk, sv, da, vd = (rep[k] for k in ("every_signal", "as_traded", "skips", "survivorship", "data", "verdict"))
    pct = lambda x: "n/a" if x is None else f"{100 * x:.1f}%"
    table = lambda d: [[k, f"{n:,}"] for k, n in d.items()] or [["none", "0"]]
    fi, td = sv["fill_in"], sv["today_list"]
    out = [("h1", f"Strategy #3 variant #1 (registry id {rep['variant']}): verdict on development data ({rep['span'][0]} to {rep['span'][1]})"),
           ("p", f"Verdict: {vd['verdict']}. Deciding rule: {vd['rule']}."),
           ("p", f"Long only. Net R after commission and slippage ($0.01/share per side; $0.02 sensitivity). "
                 f"Intervals: 95% bootstrap over whole sessions, {rep['bootstrap']['resamples']:,} resamples, seed {rep['bootstrap']['seed']}. "
                 f"{rep['variants_tried']} variant tried. The held-out period (from {rep['heldout_start']}) was not run or used."),
           ("p", "Every-signal results are the verdict population: every eligible signal, no position limits."),
           ("h2", "Every-signal results"),
           ("table", ["trades", "sessions", "average net R [95% CI]", "average at $0.02", "win rate", "average win R",
                      "average loss R", "holding days"],
            [[m["trades"], m["sessions"], f"{_f(m['average_r'])} [{_f(m['ci_low'])}, {_f(m['ci_high'])}]",
              _f(m["average_r_at_0_02"]), pct(m["win_rate"]), _f(m["average_win_r"]), _f(m["average_loss_r"]),
              _f(m["holding_days"])]]),
           ("h2", "As-traded run (2 new entries a day, 6 open, strongest breakout first)"),
           ("table", ["trades", "average net R [95% CI]", "average at $0.02", "max drawdown (R)", "longest losing streak",
                      "worst month"],
            [[at["trades"], f"{_f(at['average_r'])} [{_f(at['ci_low'])}, {_f(at['ci_high'])}]", _f(at["average_r_at_0_02"]),
              _f(at["max_drawdown_r"]), at["longest_losing_streak"], f"{at['worst_month']} ({_f(at['worst_month_r'])}R)"]]),
           ("h2", "Skips and exclusions by reason"),
           ("p", f"{sk['signals_in_member_days']:,} signals on member-days."),
           ("h3", f"Skipped signals ({sk['skipped_signals_total']})"), ("table", ["reason", "count"], table(sk["skipped_signals_by_reason"])),
           ("h3", f"Trade gaps, trade excluded ({sk['trade_gaps_total']})"), ("table", ["reason", "count"], table(sk["trade_gaps_by_reason"])),
           ("table", ["symbol", "signal day", "missing session", "reason"],
            [[g["symbol"], g["signal"], g["missing"], g["reason"]] for g in sk["trade_gaps"]] or [["none", "", "", ""]]),
           ("h3", f"Trades still open at the end of the development window, excluded from the metrics ({len(sk['open_at_window_end'])})"),
           ("p", "Symbol, signal day and entry day of each are listed in the JSON report (skips.open_at_window_end)."),
           ("h3", "As-traded run, trades not taken"), ("table", ["reason", "count"], table(sk["as_traded_skipped_by_reason"])),
           ("h3", f"Excluded member-days ({sk['excluded_days_total']:,})"), ("table", ["reason", "count"], table(sk["excluded_days_by_reason"])),
           ("h2", "Survivorship"),
           ("p", f"Unservable on free IBKR data (mostly acquired or bankrupt): {sv['not_servable_member_days']:,} of {sv['member_days']:,} "
                 f"member-days = {sv['not_servable_share']:.2%}. No hard ceiling; the gate is the worst-case check below."),
           ("p", f"Minus-1R check: {fi['added_trades']} expected missing trades added at -1R (missing member-days x observed trade rate, "
                 f"{fi['trades']} trades in {fi['sessions']} sessions; as-traded: {fi['as_traded_added_trades']} added at its own rate): every-signal average net R {_f(fi['average_r'])}, CI lower bound "
                 f"{_f(fi['ci_low'])}, average at $0.02 {_f(fi['average_r_at_0_02'])}; as-traded drawdown {_f(fi['stress_max_drawdown_r'])}R, "
                 f"losing streak {fi['stress_longest_losing_streak']}; edge rule {'met' if fi['passes'] else 'not met'}."),
           ("p", f"Same run on today's member list ({td['symbols']} symbols, all days): {td['trades']} trades in {td['sessions']} sessions, "
                 f"average net R {_f(td['average_r'])} [CI lower {_f(td['ci_low'])}], average at $0.02 {_f(td['average_r_at_0_02'])}; "
                 f"difference from the point-in-time run {_f(td['difference_average_r'])} R."),
           ("table", ["symbol", "member-days", "reason"], [[s, d["member_days"], d["reason"]] for s, d in sv["not_servable"].items()]),
           ("h2", "Data"),
           ("p", f"Missing daily bars (either series), servable members: {da['missing_bar_member_days']:,} of "
                 f"{da['servable_member_days']:,} member-days = {da['missing_bar_share']:.3%} (limit {da['missing_bar_limit']:.0%})."),
           ("p", f"{da['bars_not_used']} bars were not used (no NYSE session, or unusable)."),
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
    return _render_html(rep, blocks(rep), title="Strategy #3 verdict")


def main(argv: list[str] | None = None) -> None:
    from barstore.daily import daily_store, load_daily
    from membership import build, resolve

    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "docs" / "reports")
    a = p.parse_args(argv)
    variant = get_variant(VARIANT)
    if variant.strategy != 3:
        raise SystemExit(f"REFUSED: variant {VARIANT} is not a strategy #3 variant")
    require_committed(REGISTRY_FILE)
    spells = build.read()
    contracts = resolve.read_contracts()
    servable = sorted(s for s in {s for s, _, _ in spells} if contracts.get(s, {}).get("status") == "servable")
    not_servable = {s: contracts.get(s, {}).get("reason") or contracts.get(s, {}).get("status", "no contract row")
                    for s in {s for s, _, _ in spells} if s not in servable}
    stored = {s: {w: load_daily(daily_store(s, w))[0] for w in ("TRADES", "ADJUSTED_LAST") if daily_store(s, w).exists()}
              for s in servable}
    latest = max(bars[-1].session for by in stored.values() for bars in by.values() if bars)
    heldout = heldout_start_for(latest)
    actual, adjusted = {}, {}
    for s, by in stored.items():  # only development bars are converted: the held-out period is dropped here, unused
        for what, into in (("TRADES", actual), ("ADJUSTED_LAST", adjusted)):
            if what in by:
                into[s] = to_bars([b for b in by[what] if b.session < heldout])
    del stored
    span = (build.START, max(d for d in resolve.sessions(end=latest) if d < heldout))
    rep = analyze(actual, adjusted, spells, not_servable, span, heldout, load_costs(VARIANT))
    md = render_markdown(rep)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / f"{REPORT_NAME}.json").write_text(json.dumps(rep, indent=2) + "\n")
    (a.out_dir / f"{REPORT_NAME}.md").write_text(md)
    (a.out_dir / f"{REPORT_NAME}.html").write_text(render_html(rep))
    print(md)


if __name__ == "__main__":
    main()
