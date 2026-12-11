"""Daily bars for Strategy #4's fixed 33-fund ETF universe, 1999-01-01 to a pinned end date (#173).

    uv run python -m barstore.etf_daily_run --end 2026-12-04 [--port 4002]   # fetch what is missing, then report
    uv run python -m barstore.etf_daily_run --end 2026-12-04 --report        # report from stored bars only; no Gateway

Read-only (paper port and accounts only). Same store and rerun rules as `barstore.daily_run`, but it never touches
an S&P 500 member series, membership/contracts.csv or docs/reports/93-daily-bars.*. Missing bars are counted per
fund and pooled from 2002-01-02, overall and on $10M-eligible fund-days; nothing is filled or interpolated.
"""

import argparse
import json
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import exchange_calendars as xc

from barstore import ib_source
from barstore.daily import daily_store, load_daily
from barstore.daily_run import GAP_LIMIT, SymbolRun, fetch_all
from barstore.fetch import ET
from barstore.report import last_closed_session

UNIVERSE = {  # fixed by fund family (#171); the five groups are also Strategy #4's correlated groups
    "US broad": ["SPY", "MDY", "DIA", "QQQ", "IWM"],
    "US sectors": ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"],
    "Europe": ["EWO", "EWK", "EWQ", "EWG", "EWI", "EWN", "EWP", "EWD", "EWL", "EWU"],
    "Asia-Pacific": ["EWA", "EWH", "EWJ", "EWM", "EWS"],
    "Americas and regional": ["EWC", "EWW", "EFA", "EEM"],
}
FUNDS = sorted(s for g in UNIVERSE.values() for s in g)
WARMUP_START = date(1999, 1, 1)
FIRST_SESSION = date(2002, 1, 2)  # missing bars are counted from here; 1999-2001 is warm-up
ELIGIBLE_DOLLARS = Decimal(10_000_000)
ELIGIBLE_WINDOW = 20
CLOSED_AFTER = 5  # a fund with no bar in the last 5 sessions up to the end date is reported as closed
ISSUE = 173
REPORT = Path(__file__).resolve().parent.parent / "docs" / "reports" / f"{ISSUE}-etf-daily-bars.md"
MANIFEST = REPORT.with_suffix(".manifest.json")
SPLIT_CAVEAT = ("IBKR TRADES and ADJUSTED_LAST bars are both split-adjusted as of the fetch date, so per-share "
                "prices and the dollar-volume test reflect that; report only, no repair.")


def sessions(start: date, end: date) -> list[date]:
    # explicit bounds: the default schedule only reaches back ~20 years, which would drop early sessions silently
    cal = xc.get_calendar("XNYS", start=str(start), end=str(end))
    return [t.date() for t in cal.schedule.loc[str(start):str(end)].index]


@dataclass
class FundStats:
    symbol: str
    days: int = 0  # sessions from 2002-01-02 to the end date
    missing: dict[str, list[date]] = field(default_factory=dict)  # TRADES / ADJUSTED_LAST / either
    eligible_days: int = 0
    eligible_missing: int = 0
    eligibility_unknown_days: int = 0  # 20-session window incomplete or holding an unusable TRADES bar: not eligible
    first_bar: date | None = None
    last_bar: date | None = None
    problem: str | None = None  # unservable or closed: reason


def _usable(b, what: str) -> bool:
    """Strategy #4 enters on the open and sizes on close x volume: a bar lacking those is a missing bar (PRODUCT.md)."""
    return b.open is not None and b.close is not None and (what != "TRADES" or b.volume is not None)


def _stored(symbol: str, what: str):
    p = daily_store(symbol, what)
    return {b.session: b for b in load_daily(p)[0] if _usable(b, what)} if p.exists() else {}


def fund_stats(symbol: str, days: list[date], stored=_stored) -> FundStats:
    """`days`: every session from 1999-01-01 to the end date. `stored(symbol, what)` -> {session: bar}."""
    trades, adj = stored(symbol, "TRADES"), stored(symbol, "ADJUSTED_LAST")
    st = FundStats(symbol)
    in_period = set(days)  # bars stored past the pinned end date are not part of this report
    bars = sorted((set(trades) | set(adj)) & in_period)
    st.first_bar, st.last_bar = (bars[0], bars[-1]) if bars else (None, None)
    st.missing = {"TRADES": [], "ADJUSTED_LAST": [], "either": []}
    for i, d in enumerate(days):
        if d < FIRST_SESSION:
            continue
        st.days += 1
        miss_t, miss_a = d not in trades, d not in adj
        # Eligible: mean of actual close x volume over the 20 sessions T-19..T, all of which must have a usable bar
        # (none filled). An incomplete window is unknown, not eligible.
        window = [trades.get(x) for x in days[max(0, i - ELIGIBLE_WINDOW + 1):i + 1]]
        known = i >= ELIGIBLE_WINDOW - 1 and all(b is not None for b in window)
        eligible = known and sum(b.close * b.volume for b in window) / ELIGIBLE_WINDOW >= ELIGIBLE_DOLLARS
        st.eligible_days += eligible
        st.eligibility_unknown_days += not known
        if miss_t:
            st.missing["TRADES"].append(d)
        if miss_a:
            st.missing["ADJUSTED_LAST"].append(d)
        if miss_t or miss_a:
            st.missing["either"].append(d)
            st.eligible_missing += eligible
    return st


def mark_problems(stats: list[FundStats], runs: list[SymbolRun], days: list[date]) -> None:
    by = {r.symbol: r for r in runs}
    tail = days[-CLOSED_AFTER:]
    for st in stats:
        r = by.get(st.symbol)
        if r and r.unservable:
            st.problem = f"unservable: {r.unservable}"
        elif r is None or r.error:  # no completed fetch this run: coverage is unverified, not a confirmed fact
            why = f"request failed: {r.error}" if r else "report only, no fetch this run"
            if st.last_bar is None:
                st.problem = f"unverified: no stored bars ({why})"
            elif st.last_bar < tail[0]:
                st.problem = f"unverified: last bar {st.last_bar}, not confirmed closed ({why})"
        elif st.last_bar is None:
            st.problem = "unservable: no stored bars"
        elif st.last_bar < tail[0]:
            st.problem = f"closed: last bar {st.last_bar}"


def pooled(stats: list[FundStats]) -> dict:
    days = sum(s.days for s in stats)
    miss = sum(len(s.missing["either"]) for s in stats)
    ed, em = sum(s.eligible_days for s in stats), sum(s.eligible_missing for s in stats)
    return {"fund_days": days, "missing": miss, "missing_rate": miss / days if days else 0.0,
            "eligibility_unknown_fund_days": sum(s.eligibility_unknown_days for s in stats),
            "eligible_fund_days": ed, "eligible_missing": em, "eligible_missing_rate": em / ed if ed else 0.0}


def manifest(stats: list[FundStats], runs: list[SymbolRun], end: date, requests: int, elapsed: float | None) -> dict:
    p = pooled(stats)
    return {
        "end_date": end.isoformat(), "bars_from": WARMUP_START.isoformat(), "counted_from": FIRST_SESSION.isoformat(),
        "funds": FUNDS, "pooled": p, "gap_limit": GAP_LIMIT, "within_gap_limit": p["missing_rate"] <= GAP_LIMIT,
        "eligible_rule": f"mean of actual close x volume over T-19..T >= ${ELIGIBLE_DOLLARS:,}",
        "per_fund": {s.symbol: {"days": s.days, "missing_trades": len(s.missing["TRADES"]),
                                "missing_adjusted_last": len(s.missing["ADJUSTED_LAST"]),
                                "missing": len(s.missing["either"]),
                                "missing_rate": len(s.missing["either"]) / s.days if s.days else 0.0,
                                "eligible_days": s.eligible_days, "eligible_missing": s.eligible_missing,
                                "eligibility_unknown_days": s.eligibility_unknown_days,
                                "first_bar": s.first_bar and s.first_bar.isoformat(),
                                "last_bar": s.last_bar and s.last_bar.isoformat(),
                                "missing_sessions": [d.isoformat() for d in s.missing["either"]]} for s in stats},
        "problem_funds": {s.symbol: s.problem for s in stats if s.problem},
        "failed": {r.symbol: r.error for r in runs if r.error},
        "out_of_range_bars_not_stored": {r.symbol: r.out_of_range for r in runs if r.out_of_range},
        "split_caveat": SPLIT_CAVEAT, "requests": requests, "elapsed_seconds": elapsed,
    }


def report_text(stats: list[FundStats], runs: list[SymbolRun], end: date, requests: int, elapsed: float | None) -> str:
    p = pooled(stats)
    verdict = f"OVER the {GAP_LIMIT:.0%} limit: no verdict until explained" if p["missing_rate"] > GAP_LIMIT \
        else f"within the {GAP_LIMIT:.0%} limit"
    lines = [f"# ETF daily bars for Strategy #4 (#{ISSUE})", "",
             f"{len(FUNDS)} funds; bars requested {WARMUP_START} to {end}; gaps counted from {FIRST_SESSION}.", "",
             f"- Fund-days: {p['fund_days']:,}. Missing either series (the strategy needs both): {p['missing']:,} = "
             f"{p['missing_rate']:.3%} ({verdict}).",
             f"- $10M-eligible fund-days (mean actual close x volume over T-19..T, bars present only): "
             f"{p['eligible_fund_days']:,}; missing on those: {p['eligible_missing']:,} = {p['eligible_missing_rate']:.3%}.",
             f"- Eligibility unknown (20-session window incomplete, counted as not eligible): "
             f"{p['eligibility_unknown_fund_days']:,} fund-days.",
             f"- Caveat: {SPLIT_CAVEAT}", "- Nothing is filled or interpolated.",
             f"- This run: {requests} requests" + (f", {elapsed / 60:.1f} minutes." if elapsed is not None else "."), ""]
    oor = sum(r.out_of_range for r in runs)
    if oor:
        lines += [f"- {oor:,} bars IBKR returned outside the requested range were not stored "
                  f"({sum(1 for r in runs if r.out_of_range)} funds: the request always ends at the present, "
                  f"later than --end).", ""]
    bad = [s for s in stats if s.problem]
    lines += ["Funds IBKR cannot serve, that have closed, or whose coverage is unverified:"] + ([f"- {s.symbol}: {s.problem}" for s in bad] or ["- none"])
    err = [r for r in runs if r.error]
    if err:
        lines += ["", f"Failed this run ({len(err)}; rerun resumes):"] + [f"- {r.symbol}: {r.error}" for r in err]
    lines += ["", "| Fund | Days | Missing | Rate | TRADES missing | ADJUSTED_LAST missing | Eligible days | Eligible missing |",
              "|---|---|---|---|---|---|---|---|"]
    for s in stats:
        m = len(s.missing["either"])
        lines.append(f"| {s.symbol} | {s.days:,} | {m} | {(m / s.days if s.days else 0.0):.3%} | {len(s.missing['TRADES'])} | "
                     f"{len(s.missing['ADJUSTED_LAST'])} | {s.eligible_days:,} | {s.eligible_missing} |")
    lines += ["", "Every missing session (either series):"]
    for s in stats:
        if s.missing["either"]:
            lines.append(f"- {s.symbol} ({len(s.missing['either'])}): " + ", ".join(d.isoformat() for d in s.missing["either"]))
    if not any(s.missing["either"] for s in stats):
        lines.append("- none")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=21)
    p.add_argument("--end", type=date.fromisoformat, required=True, help="pinned end date (YYYY-MM-DD), a closed session")
    p.add_argument("--report", action="store_true", help="no Gateway: report from stored bars")
    a = p.parse_args(argv)
    now = datetime.now(ET)
    if a.end > last_closed_session(now):
        raise SystemExit(f"REFUSED: --end {a.end} is not a closed session (latest is {last_closed_session(now)})")
    days = sessions(WARMUP_START, a.end)
    if a.end not in days:
        raise SystemExit(f"REFUSED: --end {a.end} is not a trading session")
    runs: list[SymbolRun] = []
    requests, elapsed = 0, None
    if not a.report:
        spells = [(s, None, None) for s in FUNDS]
        contracts = {s: {"status": "servable"} for s in FUNDS}
        t0 = time.monotonic()
        src = ib_source.IBSource(a.port, a.client_id)
        try:
            runs = fetch_all(src, spells, contracts, a.end, now, start=WARMUP_START)
        finally:
            src.close()
        elapsed = time.monotonic() - t0
        requests = sum(r.requests for r in runs)
    stats = [fund_stats(s, days) for s in FUNDS]
    mark_problems(stats, runs, days)
    text = report_text(stats, runs, a.end, requests, elapsed)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text)
    MANIFEST.write_text(json.dumps(manifest(stats, runs, a.end, requests, elapsed), indent=2) + "\n")
    print(text)
    if any(r.error for r in runs):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
