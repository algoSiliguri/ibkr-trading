"""Daily bars for Strategy #5's fixed 16-fund cross-asset universe, from each fund's first bar to a pinned end date (#215).

    uv run python -m barstore.cross_asset_daily_run --end 2026-12-04 [--port 4002]   # fetch what is missing, then report
    uv run python -m barstore.cross_asset_daily_run --end 2026-12-04 --report        # stored bars only; no Gateway

Read-only (paper port and accounts only). Same store and rerun rules as `barstore.etf_daily_run`; a fund already
stored for Strategy #4 only gets what is missing, including history before its stored start. It never writes Strategy #4's ETF
report or manifest. Missing bars are counted per fund from that fund's first bar, overall and on $10M-eligible
fund-days; nothing is filled or interpolated.
"""

import argparse
import json
import time
from datetime import date, datetime
from pathlib import Path

from barstore import etf_daily_run as etf
from barstore import ib_source
from barstore.daily import daily_store, load_daily
from barstore.daily_run import GAP_LIMIT, SymbolRun, fetch_all
from barstore.fetch import ET
from barstore.report import last_closed_session

UNIVERSE = {
    "Equities": ["SPY", "IWM", "EFA", "EEM"],
    "Bonds": ["SHY", "IEF", "TLT", "TIP", "AGG", "LQD"],
    "Gold": ["GLD"],
    "Commodities": ["DBC", "USO"],
    "Currencies": ["UUP", "FXE", "FXY"],
}
FUNDS = sorted(s for g in UNIVERSE.values() for s in g)
HISTORY_START = date(1990, 1, 1)  # before any of these funds launched; IBKR returns from the first bar
ISSUE = 215
REPORT = Path(__file__).resolve().parent.parent / "docs" / "reports" / f"{ISSUE}-cross-asset-daily-bars.md"
MANIFEST = REPORT.with_suffix(".manifest.json")
sessions = etf.sessions


def _usable(b, what: str) -> bool:
    """Strategy #5 needs open, high, low and close (ATR(20), stops) and, for TRADES, volume (sizing)."""
    return all(x is not None for x in (b.open, b.high, b.low, b.close)) and (what != "TRADES" or b.volume is not None)


def _raw(symbol: str, what: str) -> dict:
    p = daily_store(symbol, what)
    return {b.session: b for b in load_daily(p)[0]} if p.exists() else {}


def _stored(symbol: str, what: str) -> dict:
    return {d: b for d, b in _raw(symbol, what).items() if _usable(b, what)}


def fund_stats(symbol: str, days: list[date], stored=_stored, raw=_raw) -> etf.FundStats:
    """`days`: every session up to the end date. Counting starts at the fund's first returned bar, usable or not."""
    trades, adj = stored(symbol, "TRADES"), stored(symbol, "ADJUSTED_LAST")
    st = etf.FundStats(symbol)
    in_period = set(days)
    bars = sorted((set(raw(symbol, "TRADES")) | set(raw(symbol, "ADJUSTED_LAST"))) & in_period)
    st.first_bar, st.last_bar = (bars[0], bars[-1]) if bars else (None, None)
    st.missing = {"TRADES": [], "ADJUSTED_LAST": [], "either": []}
    if st.first_bar is None:
        return st
    for i, d in enumerate(days):
        if d < st.first_bar:
            continue
        st.days += 1
        miss_t, miss_a = d not in trades, d not in adj
        window = [trades.get(x) for x in days[max(0, i - etf.ELIGIBLE_WINDOW + 1):i + 1]]
        known = i >= etf.ELIGIBLE_WINDOW - 1 and all(b is not None for b in window)
        eligible = known and sum(b.close * b.volume for b in window) / etf.ELIGIBLE_WINDOW >= etf.ELIGIBLE_DOLLARS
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


def manifest(stats, runs, end: date, requests: int, elapsed: float | None) -> dict:
    p = etf.pooled(stats)
    return {
        "end_date": end.isoformat(), "counted_from": "each fund's first bar", "funds": FUNDS, "pooled": p,
        "gap_limit": GAP_LIMIT, "within_gap_limit": p["missing_rate"] <= GAP_LIMIT,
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
        "split_caveat": etf.SPLIT_CAVEAT, "requests": requests, "elapsed_seconds": elapsed,
    }


def report_text(stats, runs, end: date, requests: int, elapsed: float | None) -> str:
    p = etf.pooled(stats)
    verdict = f"OVER the {GAP_LIMIT:.0%} limit" if p["missing_rate"] > GAP_LIMIT else f"within the {GAP_LIMIT:.0%} limit"
    lines = [f"# Cross-asset daily bars for Strategy #5 (#{ISSUE})", "",
             f"{len(FUNDS)} funds; bars requested from each fund's first bar to {end}; gaps counted from each fund's first bar.", "",
             f"- Fund-days: {p['fund_days']:,}. Missing either series: {p['missing']:,} = {p['missing_rate']:.3%} ({verdict}).",
             f"- $10M-eligible fund-days: {p['eligible_fund_days']:,}; missing on those: {p['eligible_missing']:,} = "
             f"{p['eligible_missing_rate']:.3%}.",
             f"- Eligibility unknown (20-session window incomplete, counted as not eligible): "
             f"{p['eligibility_unknown_fund_days']:,} fund-days.",
             f"- Caveat: {etf.SPLIT_CAVEAT}", "- Nothing is filled or interpolated.",
             f"- This run: {requests} requests" + (f", {elapsed / 60:.1f} minutes." if elapsed is not None else "."), ""]
    bad = [s for s in stats if s.problem]
    lines += ["Funds IBKR cannot serve, that have closed, or whose coverage is unverified:"] + \
        ([f"- {s.symbol}: {s.problem}" for s in bad] or ["- none"])
    err = [r for r in runs if r.error]
    if err:
        lines += ["", f"Failed this run ({len(err)}; rerun resumes):"] + [f"- {r.symbol}: {r.error}" for r in err]
    lines += ["", "| Fund | First bar | Days | Missing | Rate | Eligible days | Eligible missing |", "|---|---|---|---|---|---|---|"]
    for s in stats:
        m = len(s.missing["either"])
        lines.append(f"| {s.symbol} | {s.first_bar} | {s.days:,} | {m} | {(m / s.days if s.days else 0.0):.3%} | "
                     f"{s.eligible_days:,} | {s.eligible_missing} |")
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
    p.add_argument("--client-id", type=int, default=22)
    p.add_argument("--end", type=date.fromisoformat, required=True, help="pinned end date (YYYY-MM-DD), a closed session")
    p.add_argument("--report", action="store_true", help="no Gateway: report from stored bars")
    a = p.parse_args(argv)
    now = datetime.now(ET)
    if a.end > last_closed_session(now):
        raise SystemExit(f"REFUSED: --end {a.end} is not a closed session (latest is {last_closed_session(now)})")
    days = sessions(HISTORY_START, a.end)
    if a.end not in days:
        raise SystemExit(f"REFUSED: --end {a.end} is not a trading session")
    runs: list[SymbolRun] = []
    requests, elapsed = 0, None
    if not a.report:
        t0 = time.monotonic()
        src = ib_source.IBSource(a.port, a.client_id)
        try:
            # one call: request pacing carries across funds; a stored fund only has its missing sessions fetched
            runs = fetch_all(src, [(s, None, None) for s in FUNDS], {s: {"status": "servable"} for s in FUNDS},
                             a.end, now, start=HISTORY_START)
        finally:
            src.close()
        elapsed = time.monotonic() - t0
        requests = sum(r.requests for r in runs)
    stats = [fund_stats(s, days) for s in FUNDS]
    etf.mark_problems(stats, runs, days)
    text = report_text(stats, runs, a.end, requests, elapsed)
    man = manifest(stats, runs, a.end, requests, elapsed)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text)
    MANIFEST.write_text(json.dumps(man, indent=2) + "\n")
    print(text)
    if any(r.error for r in runs):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
