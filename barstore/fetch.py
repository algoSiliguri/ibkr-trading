"""Fetch the last 5 sessions of 5-minute RTH bars and print session counts.

    uv run python -m barstore.fetch --symbol AAPL --port 4002 [--record tests/fixtures/x.json]

Read-only: paper port and paper accounts only; no orders, no settings.
"""

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from barstore.download import download, dump_response
from barstore.report import session_report

ET = ZoneInfo("America/New_York")


def print_report(symbol: str, bars) -> None:
    days = [b.date.astimezone(ET).date() for b in bars]
    print(f"# {symbol} 5-minute RTH TRADES ({datetime.now(ET):%Y-%m-%d %H:%M} ET), {len(bars)} bars\n")
    print("| session | expected | actual | flag |\n|---|---|---|---|")
    if not days:
        print("| - | - | 0 | no bars returned |")
        return
    for r in session_report(bars, min(days), max(days)):
        flag = "" if r.expected == r.actual else "MISMATCH"
        print(f"| {r.session} | {r.expected} | {r.actual} | {flag} |")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=18)
    p.add_argument("--store", type=Path, default=None, help="default data/<symbol>_5min.parquet")
    p.add_argument("--record", type=Path, default=None, help="also save the raw response as a test fixture")
    a = p.parse_args()

    from barstore.ib_source import IBSource
    src = IBSource(a.port, a.client_id)
    try:
        bars = download(src, a.symbol, a.store or Path("data") / f"{a.symbol}_5min.parquet")
    finally:
        src.close()
    if a.record:
        dump_response(a.record, bars)
    print_report(a.symbol, bars)


if __name__ == "__main__":
    main()
