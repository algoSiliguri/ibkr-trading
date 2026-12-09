"""Strategy #2 variant #1 verdict on the development period (PRODUCT.md "Decision rules (strategy #2 verdict)").

    uv run python -m research.s2_verdict [--out-dir docs/reports]

Reads the stored daily bars, committed membership and SEC filings only; no broker connection. The held-out period
(the last 12 months of stored history) is never used: bars from its first day on are dropped before any scan, and
a signal whose trade could still be open on that day is left out and counted. This command never records or runs
the held-out run.

`analyze` is a pure function over data in memory; `main` loads the stores, calls it and writes the JSON, Markdown and
HTML reports. The JSON carries `kind: pool` and `pool.long` so the research hub lists it (strategy #2 is long only).
"""

import argparse
import json
import re
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from html import escape
from pathlib import Path

from barstore.bars import Bar
from barstore.report import ET
from research import pullback as pb
from research.pool_verdict import session_bootstrap
from research.report import RESAMPLES, SENSITIVITY_SLIPPAGE, metrics
from research.trades import Costs, load_costs
from research.variants import get_variant, months_before, require_committed, REGISTRY_FILE, variants_tried

VARIANT = 2
HELDOUT_MONTHS = 12
EDGE_AVG_R = 0.10
EDGE_MAX_DRAWDOWN_R = 20.0
EDGE_MAX_STREAK = 12
MIN_TRADES = 100  # PRODUCT.md "Research method": fewer is an insufficient sample, no verdict
SURVIVORSHIP_LIMIT = 0.03
MISSING_BAR_LIMIT = 0.01
THIN_EARNINGS_LIMIT = 0.02
REPORT_NAME = "95-strategy-2-variant1-development"
CAVEAT = ("IBKR documents its TRADES daily bars as split-adjusted, so \"actual\" prices are as of the fetch date; "
          "splits are not undone here.")


def heldout_start_for(last_session: date) -> date:
    return months_before(last_session, HELDOUT_MONTHS)


def to_bars(daily) -> list[Bar]:
    return [Bar(datetime(d.session.year, d.session.month, d.session.day, tzinfo=ET), d.open, d.high, d.low, d.close,
                d.volume, d.close, 1) for d in daily]


# --- statistics --------------------------------------------------------------------------------------------------


def stats(base: list, sens: list, resamples: int = RESAMPLES) -> dict:
    """Every-signal results of trades at $0.01 (`base`) and the same trades at $0.02 (`sens`, same order)."""
    r, r2 = [float(t.net_r) for t in base], [float(t.net_r) for t in sens]
    days = [t.signal.session for t in base]
    wins, losses = [x for x in r if x > 0], [x for x in r if x < 0]
    out = {"trades": len(r), "sessions": len(set(days)), "average_r": None, "ci_low": None, "ci_high": None,
           "average_r_at_0_02": None, "win_rate": None, "average_win_r": None, "average_loss_r": None,
           "holding_days": None}
    if r:
        lo, hi = session_bootstrap(r, days, resamples)
        out.update(average_r=sum(r) / len(r), ci_low=lo, ci_high=hi, average_r_at_0_02=sum(r2) / len(r2),
                   win_rate=len(wins) / len(r), average_win_r=sum(wins) / len(wins) if wins else None,
                   average_loss_r=sum(losses) / len(losses) if losses else None,
                   holding_days=sum((t.exit_session - t.entry_session).days for t in base) / len(base))
    return out


def as_traded_stats(trades: list) -> dict:
    """Maximum drawdown, longest losing streak and worst month (by exit month) of trades in exit order."""
    ordered = sorted(trades, key=lambda t: (t.exit_time, t.entry_time, t.signal.symbol))
    r = [float(t.net_r) for t in ordered]
    streak = run = 0
    for x in r:
        run = run + 1 if x < 0 else 0
        streak = max(streak, run)
    months: dict[str, float] = defaultdict(float)
    for t in ordered:
        months[f"{t.exit_time.astimezone(ET):%Y-%m}"] += float(t.net_r)
    worst = min(months.items(), key=lambda kv: kv[1]) if months else (None, None)
    return {"trades": len(r), "max_drawdown_r": metrics(r)["max_drawdown_r"] if r else None, "longest_losing_streak": streak,
            "worst_month": worst[0], "worst_month_r": worst[1]}


def fill_in(base: list, sens: list, missing_days: int, servable_days: int, resamples: int = RESAMPLES,
            observed: int | None = None, limited: list | None = None) -> dict:
    """Add every expected missing trade as -1R. Expected = missing member-days x the observed rate (`observed`
    trades and data-gap trades, default the trades, per evaluated member-day). The added trades are spread over the
    observed trade sessions in turn. `limited` (the position-limited trades) gets the same added -1R trades, spread
    evenly through its exit order, and must stay within the as-traded drawdown and losing-streak limits. With nothing to add, the check passes: the edge rule is judged on the real trades."""
    n = round(missing_days * (len(base) if observed is None else observed) / servable_days) if servable_days else 0
    r, r2 = [float(t.net_r) for t in base], [float(t.net_r) for t in sens]
    days = [t.signal.session for t in base]
    pool = sorted(set(days))
    if n and not pool:
        return {"added_trades": n, "trades": 0, "sessions": 0, "average_r": None, "ci_low": None,
                "average_r_at_0_02": None, "stress_max_drawdown_r": None, "stress_longest_losing_streak": None,
                "passes": False}
    lim = [float(t.net_r) for t in sorted(limited or [], key=lambda t: (t.exit_time, t.entry_time, t.signal.symbol))]
    stressed = list(lim)
    for i in range(n):  # evenly spread: the i-th added loss goes after position (i + 1) * len / (n + 1)
        stressed.insert((i + 1) * len(lim) // (n + 1) + i, -1.0)
    run = streak = 0
    for x in stressed:
        run = run + 1 if x < 0 else 0
        streak = max(streak, run)
    dd = metrics(stressed)["max_drawdown_r"] if stressed else None
    within = limited is None or n == 0 or (dd is not None and dd <= EDGE_MAX_DRAWDOWN_R and streak <= EDGE_MAX_STREAK)
    days += [pool[i % len(pool)] for i in range(n)]
    r, r2 = r + [-1.0] * n, r2 + [-1.0] * n
    lo = session_bootstrap(r, days, resamples)[0] if r else None
    avg, avg2 = (sum(r) / len(r), sum(r2) / len(r2)) if r else (None, None)
    return {"added_trades": n, "trades": len(r), "sessions": len(set(days)), "average_r": avg, "ci_low": lo,
            "average_r_at_0_02": avg2, "stress_max_drawdown_r": dd, "stress_longest_losing_streak": streak if stressed else None,
            "passes": n == 0 or (bool(r) and avg >= EDGE_AVG_R and lo > 0 and avg2 > 0 and within)}


def edge_failures(s: dict, at: dict | None) -> list[str]:
    """Which parts of the edge rule a result fails (empty: edge). `at` None leaves the as-traded parts out."""
    out = []
    if s["average_r"] is None or s["average_r"] < EDGE_AVG_R:
        out.append(f"average net R {_f(s['average_r'])} is below +{EDGE_AVG_R:.2f}")
    if s["ci_low"] is None or not s["ci_low"] > 0:
        out.append(f"95% CI lower bound {_f(s['ci_low'])} is not above 0")
    if s["average_r_at_0_02"] is None or not s["average_r_at_0_02"] > 0:
        out.append(f"average net R at $0.02/share {_f(s['average_r_at_0_02'])} is not above 0")
    if at is not None:
        if at["max_drawdown_r"] is None or at["max_drawdown_r"] > EDGE_MAX_DRAWDOWN_R:
            out.append(f"as-traded max drawdown {_f(at['max_drawdown_r'])}R is above {EDGE_MAX_DRAWDOWN_R:.0f}R")
        if at["longest_losing_streak"] > EDGE_MAX_STREAK:
            out.append(f"as-traded longest losing streak {at['longest_losing_streak']} is above {EDGE_MAX_STREAK}")
    return out


def decide(main: dict, at: dict, surv: dict, data: dict) -> dict:
    """edge / no edge / no verdict, in the order of PRODUCT.md: data, survivorship, sample size, then the edge rule."""
    blocks = []
    if data["missing_bar_share"] > MISSING_BAR_LIMIT:
        blocks.append(f"data: missing daily bars are {data['missing_bar_share']:.3%} of member-days, over the "
                      f"{MISSING_BAR_LIMIT:.0%} limit")
    if data["earnings_thin_share"] > THIN_EARNINGS_LIMIT:
        blocks.append(f"data: {data['earnings_thin_members']} of {data['members']} members "
                      f"({data['earnings_thin_share']:.1%}) have fewer than 3 Item 2.02 filings per 12 months or no CIK, "
                      f"over the {THIN_EARNINGS_LIMIT:.0%} limit")
    if surv["not_servable_share"] > SURVIVORSHIP_LIMIT:
        blocks.append(f"survivorship: {surv['not_servable_member_days']:,} not-servable member-days are "
                      f"{surv['not_servable_share']:.2%} of member-days, over the {SURVIVORSHIP_LIMIT:.0%} limit")
    if not surv["fill_in"]["passes"]:
        blocks.append("survivorship: adding the expected missing signals as -1R trades fails the edge rule")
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


def _f(v) -> str:
    return "n/a" if v is None else f"{v:.3f}"


# --- skips and exclusions by reason ------------------------------------------------------------------------------


_REASONS = (("Item 2.02 filing accepted", "event filter: filing in the last 5 sessions"),
            ("predicted Item 2.02", "event filter: predicted filing window overlaps the trade"),
            ("entry day", "entry day is Friday"), ("entry open", None), ("sizing gives", "sizing gives under 1 share"),
            ("entry session is beyond", "entry session beyond the calendar"), ("entry bar", "entry bar missing or unusable"),
            ("insufficient history", "excluded day: insufficient history"),
            ("zero ATR", "excluded day: zero ATR"), ("5-day average needs", "trade gap: 5-day average needs a missing bar"),
            ("target exit at the next open", "trade gap: target exit has no usable next open"))


def category(reason: str) -> str:
    for prefix, label in _REASONS:
        if reason.startswith(prefix):
            if label:
                return label
            return ("entry skipped: open at or above the 5-day average (target already reached)" if "at or above" in reason
                    else "entry skipped: open at or below the stop (gap over 2 ATR)")
    if "missing or unusable bars among" in reason:
        return "excluded day: missing or unusable bar in the 200-session window"
    return re.sub(r"\d{4}-\d\d-\d\d", "<date>", reason)


def _count(reasons) -> dict[str, int]:
    return dict(sorted(Counter(category(r) for r in reasons).items(), key=lambda kv: (-kv[1], kv[0])))


# --- the run -----------------------------------------------------------------------------------------------------


def membership_fn(spells):
    by = defaultdict(list)
    for s, a, r in spells:
        by[s].append((a, r))
    return lambda sym, d: any((a is None or a <= d) and (r is None or d < r) for a, r in by.get(sym, ()))


def analyze(actual: dict, adjusted: dict, spells: list, not_servable: dict[str, str], filings: dict, earnings: dict,
            span: tuple[date, date], heldout: date, costs: Costs, resamples: int = RESAMPLES) -> dict:
    """The whole development-period report. `actual`/`adjusted`: bars of servable symbols, none on or after `heldout`.
    `not_servable`: symbol -> reason. `earnings`: {members, no_cik: [..], thin: [..]} from earnings.report.coverage."""
    late = [(s, b.date.astimezone(ET).date()) for bars in (actual, adjusted) for s, bs in bars.items() for b in bs
            if b.date.astimezone(ET).date() >= heldout]
    if late:
        raise ValueError(f"bars on or after the held-out start {heldout} were passed in: {late[:3]}")
    pit = membership_fn(spells)
    today = {s for s, _, r in spells if r is None}
    scan = pb.find_signals(actual, adjusted, lambda s, d: pit(s, d) or s in today, costs, span=span)
    cal = pb.calendar_for(actual, adjusted, extra=span)
    days = [d for d in cal.days if span[0] <= d <= span[1]]

    def window_open(sig) -> bool:  # its exit could come on or after the held-out start
        return cal.days[pb._last_exit_index(cal, cal.index(sig.session))] >= heldout

    boundary = [s for s in scan.signals if window_open(s)]
    sigs = [s for s in scan.signals if not window_open(s)]
    base = pb.simulate_trades(actual, sigs, costs, filings)
    sens = pb.simulate_trades(actual, sigs, pb.with_slippage(costs, SENSITIVITY_SLIPPAGE), filings)
    key = lambda t: (t.signal.symbol, t.signal.session)
    sens_by = {key(t): t for t in sens.trades}
    in_pit = lambda t: pit(*key(t))
    pit_trades = [t for t in base.trades if in_pit(t)]
    pit_sens = [sens_by[key(t)] for t in pit_trades]
    today_trades = [t for t in base.trades if t.signal.symbol in today]
    today_sens = [sens_by[key(t)] for t in today_trades]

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
    pit_gaps = [g for g in base.gaps if pit(g.signal.symbol, g.signal.session)]
    at = as_traded_stats(list(pb.as_traded(pit_trades, pit_gaps).trades))
    fi = fill_in(pit_trades, pit_sens, sum(ns_md.values()), servable_md, resamples, observed=len(pit_trades) + len(pit_gaps),
                 limited=list(pb.as_traded(pit_trades, pit_gaps).trades))
    today_stats = stats(today_trades, today_sens, resamples)

    no_cik, thin = earnings["no_cik"], earnings["thin"]
    data = {"member_days": total_md, "servable_member_days": servable_md, "missing_bar_member_days": missing_md,
            "missing_bar_share": missing_md / servable_md if servable_md else 0.0, "missing_bar_limit": MISSING_BAR_LIMIT,
            "members": earnings["members"], "earnings_no_cik_members": len(no_cik), "earnings_thin_only_members": len(thin),
            "earnings_thin_members": len(no_cik) + len(thin),
            "earnings_thin_share": (len(no_cik) + len(thin)) / earnings["members"] if earnings["members"] else 0.0,
            "earnings_thin_limit": THIN_EARNINGS_LIMIT, "earnings_no_cik": no_cik, "earnings_thin": thin,
            "excluded_days_by_reason": _count(x.reason for x in scan.excluded if pit(x.symbol, x.session)),
            "excluded_days_total": sum(1 for x in scan.excluded if pit(x.symbol, x.session)),
            "bars_not_used": len(scan.ignored)}
    ns_share = sum(ns_md.values()) / total_md if total_md else 0.0
    surv = {"member_days": total_md, "not_servable_member_days": sum(ns_md.values()), "not_servable_share": ns_share,
            "limit": SURVIVORSHIP_LIMIT, "not_servable": {s: {"member_days": n, "reason": not_servable[s]} for s, n in sorted(ns_md.items())},
            "fill_in": fi, "today_list": {**today_stats, "symbols": len(today),
            "difference_average_r": None if main["average_r"] is None or today_stats["average_r"] is None
            else today_stats["average_r"] - main["average_r"]}}
    ev_skips = [x for x in base.skipped_signals if pit(x.signal.symbol, x.signal.session)]
    unsched = {}
    for t in pit_trades:  # a filing accepted while the position was open (entry open to exit), not one before entry
        hit = min((f for f in filings.get(t.signal.symbol, ()) if t.entry_time < f <= t.exit_time), default=None)
        if hit is not None:
            unsched[key(t)] = (t, hit)
    unsched = list(unsched.values())
    ur = [float(t.net_r) for t, _ in unsched]
    events = {"signals": len([s for s in sigs if pit(s.symbol, s.session)]),
              "skipped_by_recent_filing": sum(category(x.reason).startswith("event filter: filing") for x in ev_skips),
              "skipped_by_predicted_schedule": sum(category(x.reason).startswith("event filter: predicted") for x in ev_skips),
              "unscheduled_trades": len(unsched), "unscheduled_average_r": sum(ur) / len(ur) if ur else None,
              "unscheduled_rows": [{"symbol": t.signal.symbol, "session": str(t.signal.session),
                                    "filing": f.isoformat(), "net_r": float(t.net_r)} for t, f in unsched],
              "kept_in_results": True}
    skips = {"signals": len(scan.signals), "signals_in_member_days": events["signals"],
             "left_out_window_reaches_heldout": len([s for s in boundary if pit(s.symbol, s.session)]),
             "skipped_signals_by_reason": _count(x.reason for x in ev_skips),
             "skipped_signals_total": len(ev_skips),
             "trade_gaps_by_reason": _count(g.reason for g in pit_gaps), "trade_gaps_total": len(pit_gaps),
             "as_traded_skipped_by_reason": _count(r for _, r in pb.as_traded(pit_trades, pit_gaps).skipped),
             "excluded_days_by_reason": data["excluded_days_by_reason"], "excluded_days_total": data["excluded_days_total"]}
    verdict = decide(main, at, surv, data)
    v = {"verdict": verdict["verdict"], "decision": verdict["verdict"], "average_r": main["average_r"],
         "ci_low": main["ci_low"], "trades": main["trades"]}
    return {"kind": "pool", "strategy": 2, "variant": VARIANT, "variants_tried": variants_tried(2), "period": "development",
            "span": [str(span[0]), str(span[1])], "heldout_start": str(heldout), "heldout_run": False,
            "bootstrap": {"resamples": resamples, "seed": 20251205, "confidence": 0.95},
            "pool": {"long": v, "short": {"verdict": "Not traded", "decision": "Not traded", "average_r": None, "ci_low": None,
                                          "trades": 0}},
            "verdict": verdict, "every_signal": main, "as_traded": at, "skips": skips, "survivorship": surv,
            "events": events, "data": data, "caveat": CAVEAT, "sessions": len(days)}


# --- rendering (Markdown and HTML from the same blocks) ---------------------------------------------------------


def blocks(rep: dict) -> list:
    m, at, sk, sv, ev, da, vd = (rep[k] for k in ("every_signal", "as_traded", "skips", "survivorship", "events", "data", "verdict"))
    pct = lambda x: "n/a" if x is None else f"{100 * x:.1f}%"
    table = lambda d: [[k, f"{n:,}"] for k, n in d.items()] or [["none", "0"]]
    out = [("h1", f"Strategy #2 variant #1 (registry id {rep['variant']}): verdict on development data ({rep['span'][0]} to {rep['span'][1]})"),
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
           ("h2", "As-traded run (2 new entries a day, 6 open, lowest RSI first)"),
           ("table", ["trades", "max drawdown (R)", "longest losing streak", "worst month"],
            [[at["trades"], _f(at["max_drawdown_r"]), at["longest_losing_streak"],
              f"{at['worst_month']} ({_f(at['worst_month_r'])}R)"]]),
           ("h2", "Skips and exclusions by reason"),
           ("p", f"{sk['signals_in_member_days']:,} signals on member-days; {sk['left_out_window_reaches_heldout']} more left out "
                 f"because their trade could still be open on the held-out start."),
           ("h3", f"Skipped signals ({sk['skipped_signals_total']})"), ("table", ["reason", "count"], table(sk["skipped_signals_by_reason"])),
           ("h3", f"Trade gaps, trade excluded ({sk['trade_gaps_total']})"), ("table", ["reason", "count"], table(sk["trade_gaps_by_reason"])),
           ("h3", "As-traded run, trades not taken"), ("table", ["reason", "count"], table(sk["as_traded_skipped_by_reason"])),
           ("h3", f"Excluded member-days ({sk['excluded_days_total']:,})"),
           ("table", ["reason", "count"], table(sk["excluded_days_by_reason"])),
           ("h2", "Survivorship"),
           ("p", f"Not servable by IBKR (mostly acquired or bankrupt): {sv['not_servable_member_days']:,} of {sv['member_days']:,} "
                 f"member-days = {sv['not_servable_share']:.2%} (limit {sv['limit']:.0%})."),
           ("p", f"Minus-1R check: {sv['fill_in']['added_trades']} expected missing trades added at -1R (missing member-days x observed "
                 f"trade rate, {sv['fill_in']['trades']} trades in {sv['fill_in']['sessions']} sessions): average net R {_f(sv['fill_in']['average_r'])}, CI lower bound {_f(sv['fill_in']['ci_low'])}, "
                 f"average at $0.02 {_f(sv['fill_in']['average_r_at_0_02'])}; edge rule on those parts "
                 f"{'met' if sv['fill_in']['passes'] else 'not met'}."),
           ("p", f"Same run on today's member list ({sv['today_list']['symbols']} symbols, all days): {sv['today_list']['trades']} trades in {sv['today_list']['sessions']} sessions, "
                 f"average net R {_f(sv['today_list']['average_r'])} [CI lower {_f(sv['today_list']['ci_low'])}], "
                 f"average at $0.02 {_f(sv['today_list']['average_r_at_0_02'])}; "
                 f"difference from the point-in-time run {_f(sv['today_list']['difference_average_r'])} R."),
           ("table", ["symbol", "member-days", "reason"], [[s, d["member_days"], d["reason"]] for s, d in sv["not_servable"].items()]),
           ("h2", "Events"),
           ("p", f"The event filter skipped {ev['skipped_by_predicted_schedule']} signals by the predicted schedule and "
                 f"{ev['skipped_by_recent_filing']} by a filing in the last 5 sessions."),
           ("p", f"Trades that ran into a filing the schedule missed (kept in the results above): {ev['unscheduled_trades']}, "
                 f"average net R {_f(ev['unscheduled_average_r'])}."),
           ("table", ["symbol", "session", "filing accepted", "net R"],
            [[r["symbol"], r["session"], r["filing"], f"{r['net_r']:.2f}"] for r in ev["unscheduled_rows"]]),
           ("h2", "Data"),
           ("p", f"Missing daily bars (either series), servable members: {da['missing_bar_member_days']:,} of "
                 f"{da['servable_member_days']:,} member-days = {da['missing_bar_share']:.3%} (limit {da['missing_bar_limit']:.0%})."),
           ("p", f"Earnings coverage: {da['earnings_thin_members']} of {da['members']} members = {da['earnings_thin_share']:.1%} "
                 f"({da['earnings_no_cik_members']} with no CIK in the committed table, {da['earnings_thin_only_members']} with "
                 f"fewer than 3 Item 2.02 filings in some 12 months of membership; limit {da['earnings_thin_limit']:.0%})."),
           ("p", f"{da['bars_not_used']} bars were not used (no NYSE session, or unusable)."),
           ("p", f"Caveat: {rep['caveat']}"),
           ("h2", "Verdict rules checked"),
           ("table", ["rule"], [[x] for x in vd["all_rules"]] or [["none triggered"]])]
    if vd.get("edge_rule_on_data_as_is"):
        out.append(("p", f"For information only, the edge rule on the data as it stands: {vd['edge_rule_on_data_as_is']}"
                         + (f" ({'; '.join(vd['edge_rule_failures'])})." if vd["edge_rule_failures"] else ".")))
    return out


def render_markdown(rep: dict, blks: list | None = None) -> str:
    out = []
    for b in blks or blocks(rep):
        if b[0] in ("h1", "h2", "h3"):
            out.append(f"{'#' * int(b[0][1])} {b[1]}\n")
        elif b[0] == "p":
            out.append(f"{b[1]}\n")
        else:
            out += ["| " + " | ".join(map(str, b[1])) + " |", "|" + "---|" * len(b[1])]
            out += ["| " + " | ".join(str(c).replace("|", "/") for c in r) + " |" for r in b[2]] + [""]
    return "\n".join(out)


def render_html(rep: dict, blks: list | None = None, title: str = "Strategy #2 verdict") -> str:
    out = []
    for b in blks or blocks(rep):
        if b[0] in ("h1", "h2", "h3"):
            out.append(f"<{b[0]}>{escape(b[1])}</{b[0]}>")
        elif b[0] == "p":
            out.append(f"<p>{escape(b[1])}</p>")
        else:
            head = "".join(f"<th>{escape(str(h))}</th>" for h in b[1])
            rows = "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>" for r in b[2])
            out.append(f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>")
    css = ("body{font:14px system-ui,sans-serif;margin:24px;max-width:1100px;color:#1a1a1a}table{border-collapse:collapse;margin:6px 0}"
           "th,td{border-bottom:1px solid #ddd;padding:3px 8px;text-align:left}th{background:#f4f4f4}")
    return (f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{escape(title)}</title><style>{css}</style></head>"
            f"<body>{''.join(out)}</body></html>\n")


# --- the command -------------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    from barstore.daily import daily_store, load_daily
    from earnings.edgar import member_ciks, read_events
    from earnings.report import coverage
    from membership import build, resolve

    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "docs" / "reports")
    a = p.parse_args(argv)
    variant = get_variant(VARIANT)
    if variant.strategy != 2:
        raise SystemExit(f"REFUSED: variant {VARIANT} is not a strategy #2 variant")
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
    filings = defaultdict(list)
    for e in read_events():
        filings[e.symbol].append(e.accepted)
    dev_spells = [(s, a, min(r, heldout) if r else heldout) for s, a, r in spells if a is None or a < heldout]
    dev_events = [e for e in read_events() if e.accepted.astimezone(ET).date() < heldout]
    no_cik, thin = coverage(member_ciks(), dev_events, dev_spells)  # development period only, same population
    earnings = {"members": len({s for s, _, _ in dev_spells}), "no_cik": no_cik, "thin": thin}
    span = (build.START, max(d for d in resolve.sessions(end=latest) if d < heldout))
    rep = analyze(actual, adjusted, spells, not_servable, dict(filings), earnings, span, heldout, load_costs(VARIANT))
    md = render_markdown(rep)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / f"{REPORT_NAME}.json").write_text(json.dumps(rep, indent=2) + "\n")
    (a.out_dir / f"{REPORT_NAME}.md").write_text(md)
    (a.out_dir / f"{REPORT_NAME}.html").write_text(render_html(rep))
    print(md)


if __name__ == "__main__":
    main()
