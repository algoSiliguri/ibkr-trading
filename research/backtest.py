"""Run the baseline rules (variant #1) over the stored bars and print what they find.

    uv run python -m research.backtest [--symbol AAPL] [--store PATH]

Reads the bar store only; no broker connection.
"""

import argparse
from pathlib import Path

from barstore.download import default_store, load_bars
from research.signals import SignalScan, find_signals


def print_scan(symbol: str, sessions: int, scan: SignalScan) -> None:
    n_long = sum(s.direction == "long" for s in scan.signals)
    print(f"# {symbol} signals, variant #1\n")
    print(f"{sessions} sessions, {len(scan.signals)} signals ({n_long} long, {len(scan.signals) - n_long} short), "
          f"{len(scan.skipped_days)} skipped days, {len(scan.gaps)} gaps\n")
    print("## Signals\n\n| session | direction | range high | range low | breakout | retest |\n|---|---|---|---|---|---|")
    for s in scan.signals:
        print(f"| {s.session} | {s.direction} | {s.opening_range.high.normalize():f} | {s.opening_range.low.normalize():f} "
              f"| {s.breakout:%H:%M} | {s.retest:%H:%M} |")
    print("\n## Skipped days\n\n| session | reason |\n|---|---|")
    for d in scan.skipped_days:
        print(f"| {d.session} | {d.reason} |")
    print("\n## Gaps (direction-day excluded)\n\n| session | direction | breakout | bar | reason |\n|---|---|---|---|---|")
    for g in scan.gaps:
        print(f"| {g.session} | {g.direction} | {g.breakout:%H:%M} | {g.missing:%H:%M} | {g.reason} |")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--store", type=Path, default=None, help="default $IBKR_DATA_DIR/<symbol>_5min.parquet")
    a = p.parse_args(argv)
    scan = find_signals(load_bars(a.store or default_store(a.symbol)))
    print_scan(a.symbol, scan.sessions, scan)


if __name__ == "__main__":
    main()
