"""Run the baseline rules (variant #1) over the stored bars and print what they find.

    uv run python -m research.backtest [--symbol AAPL] [--store PATH]

Reads the bar store only; no broker connection.
"""

import argparse
from pathlib import Path

from barstore.download import default_store, load_store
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
    print("\n## Bars not used (unusable up to the 11:30 cut-off, or no NYSE slot)\n\n| session | bar | reason |\n|---|---|---|")
    for t, why in scan.ignored:
        print(f"| {t.date()} | {t:%H:%M} | {why} |")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--store", type=Path, default=None, help="default $IBKR_DATA_DIR/<symbol>_5min.parquet")
    a = p.parse_args(argv)
    store = a.store or default_store(a.symbol)
    # Taken before the fetch's request: a bar not ended by then was still forming when stored.
    bars, as_of = load_store(store)  # one read: bars and fetch time from the same snapshot
    if as_of is None:
        raise SystemExit(f"REFUSED: {store} has no fetch time, so forming bars can't be told apart; "
                         "re-run `uv run python -m barstore.fetch`")
    scan = find_signals(bars, as_of=as_of)
    print_scan(a.symbol, scan.sessions, scan)


if __name__ == "__main__":
    main()
