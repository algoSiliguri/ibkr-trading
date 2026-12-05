"""Fetch the last 5 sessions of 5-minute RTH bars and print session counts and problems.

    uv run python -m barstore.fetch --symbol AAPL --port 4002 [--record tests/fixtures/x.json]

Read-only: paper port and paper accounts only; no orders, no settings.
"""

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from barstore.download import default_store, download, dump_response
from barstore import ib_source
from barstore.report import recent_sessions, session_report

ET = ZoneInfo("America/New_York")


def print_report(symbol: str, bars, now: datetime, sessions: int = 5) -> None:
    window = recent_sessions(now, sessions)  # from the calendar, so edge gaps show as 0
    print(f"# {symbol} 5-minute RTH TRADES ({now.astimezone(ET):%Y-%m-%d %H:%M} ET), {len(bars)} bars\n")
    print("| session | expected | actual | problems |\n|---|---|---|---|")
    for r in session_report(bars, window[0], window[-1], now=now):
        print(f"| {r.session} | {r.expected} | {r.actual} | {describe_problems(r)} |")


def describe_problems(r) -> str:
    parts = ["in progress"] if r.in_progress else []
    if r.expected != r.actual:
        parts.append("count mismatch")
    for label, times in (("forming, not counted", r.forming), ("missing", r.missing), ("duplicate", r.duplicates),
                         ("unexpected", r.unexpected), ("bad OHLC", r.bad_ohlc), ("zero volume", r.zero_volume)):
        if times:
            parts.append(f"{label} {', '.join(f'{t:%H:%M}' for t in times)}")
    return "; ".join(parts)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=18)
    p.add_argument("--store", type=Path, default=None, help="default $IBKR_DATA_DIR or ~/Documents/ibkr-data/<symbol>_5min.parquet")
    p.add_argument("--record", type=Path, default=None, help="also save the raw response as a test fixture")
    a = p.parse_args(argv)
    store = a.store or default_store(a.symbol)
    if a.record and a.record.resolve() == store.resolve():
        raise SystemExit("REFUSED: --record would overwrite the Parquet store")

    src = ib_source.IBSource(a.port, a.client_id)
    now = datetime.now(ET)  # after connecting, before the request: bars not ended by now are forming
    try:
        bars = download(src, a.symbol, store, fetched_at=now)
    finally:
        src.close()
    if a.record:
        dump_response(a.record, bars)
    print_report(a.symbol, bars, now)


if __name__ == "__main__":
    main()
