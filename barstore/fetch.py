"""Fetch the last 5 sessions of 5-minute RTH bars and print session counts and problems.

    uv run python -m barstore.fetch --symbol AAPL --port 4002 [--record tests/fixtures/x.json]
    uv run python -m barstore.fetch --symbol AAPL --years 2   # backfill, paced, skips stored sessions

Read-only: paper port and paper accounts only; no orders, no settings.
"""

import argparse
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from barstore.backfill import BackfillResult, backfill
from barstore.download import default_store, download, dump_response, load_bars, store_lock
from barstore import ib_source
from barstore.report import last_closed_session, recent_sessions, session_report

ET = ZoneInfo("America/New_York")


def print_report(symbol: str, bars, now: datetime, sessions: int = 5) -> None:
    window = recent_sessions(now, sessions)  # from the calendar, so edge gaps show as 0
    print(f"# {symbol} 5-minute RTH TRADES ({now.astimezone(ET):%Y-%m-%d %H:%M} ET), {len(bars)} bars\n")
    print("| session | expected | actual | problems |\n|---|---|---|---|")
    for r in session_report(bars, window[0], window[-1], now=now):
        print(f"| {r.session} | {r.expected} | {r.actual} | {describe_problems(r)} |")


def print_backfill_report(symbol: str, bars, start: date, end: date, now: datetime, result: BackfillResult) -> None:
    bars = [b for b in bars if start <= b.date.astimezone(ET).date() <= end]
    rows = session_report(bars, start, end, now=now)
    bad = [r for r in rows if r.problems]
    print(f"# {symbol} 5-minute RTH TRADES backfill {start} to {end}, {len(bars)} bars stored\n")
    print(f"{len(rows)} sessions, {len(bad)} with problems, {result.requests} requests, "
          f"{len(result.errors)} IBKR errors, {len(result.warnings)} IBKR warnings; {len(result.fetched)} sessions requested this run, "
          f"{len(result.empty)} came back empty, {result.not_stored} returned bars outside the requested sessions "
          "(not stored)\n")
    if bad:
        print("| session | expected | actual | problems |\n|---|---|---|---|")
        for r in bad:
            print(f"| {r.session} | {r.expected} | {r.actual} | {describe_problems(r)} |")
    for e in result.errors:
        print(f"IBKR error: {e}")
    for w in sorted(set(result.warnings)):
        print(f"IBKR warning: {w} (x{result.warnings.count(w)})")


def describe_problems(r) -> str:
    parts = ["in progress"] if r.in_progress else []
    if r.expected != r.actual:
        parts.append("count mismatch")
    for label, times in (("forming, not counted", r.forming), ("missing", r.missing), ("duplicate", r.duplicates),
                         ("unexpected", r.unexpected), ("bad OHLC", r.bad_ohlc), ("zero volume", r.zero_volume)):
        if times:
            parts.append(f"{label} {', '.join(f'{t:%H:%M}' for t in times)}")
    return "; ".join(parts)


def positive_int(v: str) -> int:
    n = int(v)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=18)
    p.add_argument("--store", type=Path, default=None, help="default $IBKR_DATA_DIR or ~/Developer/ibkr-data/<symbol>_5min.parquet")
    p.add_argument("--record", type=Path, default=None, help="also save the raw response as a test fixture")
    p.add_argument("--years", type=positive_int, default=None, help="backfill this many years, skipping stored sessions")
    a = p.parse_args(argv)
    store = a.store or default_store(a.symbol)
    if a.record and a.record.resolve() == store.resolve():
        raise SystemExit("REFUSED: --record would overwrite the Parquet store")

    if a.years:
        if a.record:
            raise SystemExit("REFUSED: --record is for a single request, not a backfill")
        return run_backfill(a, store)
    with store_lock(store):  # held from the existence check through the write, so a backfill can't land in between
        if store.exists():
            raise SystemExit(f"REFUSED: {store} already holds bars; a 5-day fetch would replace them. "
                             "Use --years to add sessions, or another --store")
        src = ib_source.IBSource(a.port, a.client_id)
        now = datetime.now(ET)  # after connecting, before the request: bars not ended by now are forming
        try:
            bars = download(src, a.symbol, store, fetched_at=now)
        finally:
            src.close()
    if a.record:
        dump_response(a.record, bars)
    print_report(a.symbol, bars, now)


def run_backfill(a, store: Path) -> None:
    src = ib_source.IBSource(a.port, a.client_id)
    now = datetime.now(ET)  # a session not closed by now is left for a later run
    end = last_closed_session(now)
    start = end - timedelta(days=round(365.25 * a.years))
    try:
        result = backfill(src, a.symbol, store, start, end, fetched_at=now)
    finally:
        src.close()
    bars = load_bars(store) if store.exists() else []
    print_backfill_report(a.symbol, bars, start, end, now, result)

if __name__ == "__main__":
    main()
