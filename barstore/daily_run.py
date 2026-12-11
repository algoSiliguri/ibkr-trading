"""Daily bars for every servable S&P 500 member, from 2018-01-01 to the latest closed session (#93).

    uv run python -m barstore.daily_run [--port 4002]         # fetch what is missing, then write the report
    uv run python -m barstore.daily_run --report              # report from the stored bars only; no Gateway

Read-only (paper port and accounts only). A rerun asks IBKR only for what is outside the ranges already requested.
Symbols IBKR cannot serve are moved to "not servable" in membership/contracts.csv with the reason. Gaps are
counted per symbol and in total as a share of member-days; nothing is filled.
"""

import argparse
import csv
import json
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from barstore import ib_source
from barstore.daily import KINDS, ContractUnavailable, SeriesResult, daily_store, fetch_series, load_daily
from barstore.fetch import ET
from barstore.report import last_closed_session
from membership import build, resolve

WARMUP_START = date(2018, 1, 1)  # a year before the first strategy session, for the 200-day average
GAP_LIMIT = 0.01  # PRODUCT.md: no verdict above 1% of member-days
REPORT = Path(__file__).resolve().parent.parent / "docs" / "reports" / "93-daily-bars.md"
MANIFEST = REPORT.with_suffix(".manifest.json")
# IBKR codes meaning "this contract has no such history", not a transient failure.
NO_DATA_CODES = ("200:",)  # 162 is a generic history error (also a cancelled query): retryable, never "no data"


@dataclass
class SymbolRun:
    symbol: str
    requests: int = 0
    returned: int = 0  # bars IBKR returned in range: the symbol was actually retrieved
    refused: bool = False  # IBKR rejected or timed out a request (not a local failure)
    error: str | None = None  # transient or unexplained: rerun resumes
    unservable: str | None = None  # IBKR has no daily bars for this symbol: reason
    out_of_range: int = 0  # bars returned outside the requested range, not stored


def request_range(spells, symbol: str, end: date, start: date = WARMUP_START) -> tuple[date, date]:
    """From the warm-up start to the latest closed session: a signal issued while a member can exit after it leaves."""
    return start, end


def fetch_all(source, spells, contracts, end: date, fetched_at: datetime, only: list[str] | None = None,
              start: date = WARMUP_START, **kwargs) -> list[SymbolRun]:
    last_start: list[float | None] = [None]
    runs = []
    for symbol in sorted({s for s, _, _ in spells}):
        if contracts.get(symbol, {}).get("status") != "servable" or (only and symbol not in only):
            continue
        run = SymbolRun(symbol)
        start, stop = request_range(spells, symbol, end, start)
        try:
            returned = 0
            for what in KINDS:
                res: SeriesResult = fetch_series(source, symbol, what, start, stop, fetched_at, last_start=last_start, **kwargs)
                run.requests += res.requests
                returned += res.returned
                run.returned += res.returned
                run.out_of_range += len(res.out_of_range)
                if res.local_errors and not res.errors:
                    run.error = f"local check failed: {res.local_errors[0]}"
                    break
                if res.errors:
                    codes = [e for e in res.errors if e.startswith(NO_DATA_CODES)]
                    if len(codes) == len(res.errors):
                        run.unservable = f"no daily bars from IBKR: {codes[0]}"
                    else:
                        run.refused = True
                        run.error = f"{len(res.errors)} IBKR errors, first: {res.errors[0]}"
                    break
            else:
                if run.requests and not returned and not _stored_any(symbol):
                    run.unservable = "no daily bars from IBKR: requests returned no bars"
        except ContractUnavailable as e:
            if e.errors and all(x.startswith(NO_DATA_CODES) for x in e.errors):
                run.unservable = f"no daily bars from IBKR: {e.errors[0]}"
            else:
                run.refused = bool(e.errors)  # IBKR reported errors (e.g. a timeout) while qualifying
                run.error = f"{type(e).__name__}: {e}"
        except (Exception, SystemExit) as e:
            run.error = f"{type(e).__name__}: {e}"
        runs.append(run)
        if run.unservable or run.error:
            print(f"{symbol}: {run.unservable or run.error}", flush=True)
    return runs


def _stored_any(symbol: str) -> bool:
    return any(daily_store(symbol, w).exists() and load_daily(daily_store(symbol, w))[0] for w in KINDS)


def mark_unservable(runs: list[SymbolRun], path: Path = resolve.HERE / "contracts.csv") -> int:
    """Move symbols IBKR cannot serve to "not servable", keeping the file's comment header and other rows."""
    bad = {r.symbol: r.unservable for r in runs if r.unservable}
    if not bad:
        return 0
    lines = path.read_text().splitlines()
    header = [ln for ln in lines if ln.startswith("#")]
    rows = list(csv.DictReader(ln for ln in lines if not ln.startswith("#")))
    for r in rows:
        if r["symbol"] in bad:
            r["status"], r["reason"] = "not servable", f"unknown: {bad[r['symbol']]}"
    tmp = path.with_name(path.name + ".tmp")  # written beside, then renamed: an interrupted run never truncates the list
    with open(tmp, "w", newline="") as f:
        f.write("".join(h + "\n" for h in header))
        w = csv.DictWriter(f, ["symbol", "status", "conId", "ib_name", "reason"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    tmp.replace(path)
    return len(bad)


@dataclass
class Coverage:
    member_days: int = 0
    missing: dict[str, list[date]] = field(default_factory=lambda: defaultdict(list))  # kind -> member sessions with no bar


def coverage_by_symbol(spells, contracts, days: list[date], stored: dict) -> dict[str, Coverage]:
    """Per servable symbol: member sessions with no stored bar, per series. `stored(symbol, what)` -> set of sessions."""
    md = resolve.member_days(spells, days)
    out = {}
    for s, ds in md.items():
        if contracts.get(s, {}).get("status") != "servable":
            continue
        c = Coverage(member_days=len(ds))
        for what in KINDS:
            have = stored(s, what)
            c.missing[what] = sorted(d for d in ds if d not in have)
        out[s] = c
    return out


def stored_sessions(symbol: str, what: str) -> set[date]:
    p = daily_store(symbol, what)
    return {b.session for b in load_daily(p)[0]} if p.exists() else set()


def report_text(cov: dict[str, Coverage], runs: list[SymbolRun], days: list[date], newly_unservable: dict[str, str],
                requests: int, elapsed: float | None) -> str:
    total = sum(c.member_days for c in cov.values())
    lines = ["# Daily bars for S&P 500 members (#93)", "",
             f"Sessions {days[0]} to {days[-1]} ({len(days)}); bars requested from {WARMUP_START}. "
             f"Servable symbols with member-days: {len(cov)}; member-days: {total:,}.", ""]
    for what in KINDS:
        miss = sum(len(c.missing[what]) for c in cov.values())
        lines.append(f"- {what}: {miss:,} member-days without a bar = {(miss / total if total else 0.0):.3%}.")
    either = sum(len(set(c.missing["TRADES"]) | set(c.missing["ADJUSTED_LAST"])) for c in cov.values())
    share = either / total if total else 0.0
    verdict = f"OVER the {GAP_LIMIT:.0%} limit: no verdict until explained" if share > GAP_LIMIT else f"within the {GAP_LIMIT:.0%} limit"
    lines.append(f"- Missing either series (the strategy needs both): {either:,} member-days = {share:.3%} ({verdict}).")
    lines.append("- Caveat: IBKR documents its TRADES daily bars as split-adjusted, so \"actual\" prices are as of the "
                 "fetch date; splits are not undone here.")
    lines.append(f"- This run: {requests} requests" + (f", {elapsed / 60:.1f} minutes." if elapsed is not None else "."))
    oor = sum(r.out_of_range for r in runs)
    if oor:
        lines.append(f"- {oor:,} bars IBKR returned outside the requested range were not stored "
                     f"({sum(1 for r in runs if r.out_of_range)} symbols; the request span is rounded up to whole years).")
    err = [r for r in runs if r.error]
    if err:
        lines += ["", f"Failed this run ({len(err)}; rerun resumes):"] + [f"- {r.symbol}: {r.error}" for r in err]
    if newly_unservable:
        lines += ["", f"Moved to not servable this run ({len(newly_unservable)}):"] + \
            [f"- {s}: {why}" for s, why in sorted(newly_unservable.items())]
    lines += ["", "Missing member-days per symbol (TRADES / ADJUSTED_LAST), symbols with any gap:", "",
              "| Symbol | Member-days | TRADES missing | ADJUSTED_LAST missing |", "|---|---|---|---|"]
    for s, c in sorted(cov.items()):
        a, b = len(c.missing["TRADES"]), len(c.missing["ADJUSTED_LAST"])
        if a or b:
            lines.append(f"| {s} | {c.member_days:,} | {a} | {b} |")
    return "\n".join(lines) + "\n"


def manifest(cov: dict[str, Coverage], runs: list[SymbolRun], end: date, newly_unservable: dict[str, str],
             requests: int, elapsed: float | None) -> dict:
    """Machine-readable run record, committed beside the report as the run ticket's evidence.
    "refused" counts symbols whose requests IBKR rejected or timed out (run.error); a rerun resumes them."""
    total = sum(c.member_days for c in cov.values())
    either = sum(len(set(c.missing["TRADES"]) | set(c.missing["ADJUSTED_LAST"])) for c in cov.values())
    share = either / total if total else 0.0
    return {
        "end_date": end.isoformat(),
        "symbols_fetched": sorted(r.symbol for r in runs if r.returned and not r.error),
        "member_days": total,
        "missing_share": {**{k: (sum(len(c.missing[k]) for c in cov.values()) / total if total else 0.0) for k in KINDS},
                          "either": share},
        "gap_limit": GAP_LIMIT,
        "within_gap_limit": share <= GAP_LIMIT,
        "out_of_range": sum(r.out_of_range for r in runs),
        "refused": sum(1 for r in runs if r.refused),
        "local_failures": sum(1 for r in runs if r.error and not r.refused),
        "newly_unservable": dict(sorted(newly_unservable.items())),
        "requests": requests,
        "elapsed_seconds": elapsed,
    }


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=20)
    p.add_argument("--report", action="store_true", help="no Gateway: report from stored bars")
    p.add_argument("--only", nargs="*", help="limit to these symbols (for trial runs)")
    p.add_argument("--end", type=date.fromisoformat, help="pin the end date (YYYY-MM-DD) so a paused run resumes on it; "
                   "default: the latest closed session")
    a = p.parse_args(argv)
    spells = build.read()
    now = datetime.now(ET)
    end = a.end or last_closed_session(now)
    if end > last_closed_session(now):
        raise SystemExit(f"REFUSED: --end {end} is not a closed session (latest is {last_closed_session(now)})")
    if end not in resolve.sessions(end=end):
        raise SystemExit(f"REFUSED: --end {end} is not a trading session on or after the first membership session {build.START}")
    runs: list[SymbolRun] = []
    requests, elapsed, newly = 0, None, {}
    if not a.report:
        contracts = resolve.read_contracts()
        t0 = time.monotonic()
        src = ib_source.IBSource(a.port, a.client_id)
        try:
            src.con_ids = {s: int(c["conId"]) for s, c in contracts.items() if c["status"] == "servable"}
            runs = fetch_all(src, spells, contracts, end, now, only=a.only)
        finally:
            src.close()
        elapsed = time.monotonic() - t0
        requests = sum(r.requests for r in runs)
        newly = {r.symbol: r.unservable for r in runs if r.unservable}
        mark_unservable(runs)
    contracts = resolve.read_contracts()
    days = resolve.sessions(end=end)
    cov = coverage_by_symbol(spells, contracts, days, stored_sessions)
    text = report_text(cov, runs, days, newly, requests, elapsed)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text)
    MANIFEST.write_text(json.dumps(manifest(cov, runs, end, newly, requests, elapsed), indent=2) + "\n")
    print(text)
    if any(r.error for r in runs):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
