"""Run the baseline rules (variant #1) over the stored bars and print the signals and trades.

    uv run python -m research.backtest [--symbol AAPL] [--store PATH] [--out-dir reports]

Reads the bar store only; no broker connection.
"""

import argparse
import json
from pathlib import Path

from barstore.download import default_store, load_store
from barstore.report import BAR
from research.signals import SignalScan, find_signals
from research.report import SENSITIVITY_SLIPPAGE, build_report, render_markdown, simulate_both
from research.trades import TradeRun, load_costs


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


def _p(d) -> str:
    return f"{d.normalize():f}"


def print_trades(run: TradeRun) -> None:
    print(f"\n# Trades\n\n{len(run.trades)} trades, {len(run.skipped_signals)} skipped signals, "
          f"{len(run.gaps)} trade gaps, {run.ambiguous} ambiguous bars\n")
    print("Entry and exit bar are bar start times (a time exit fills at the close of that bar). Prices are fills after slippage; stop and target are levels. Net R is after commission and slippage.\n")
    print("| session | direction | entry | entry price | stop | target | shares | exit bar | exit price | exit reason "
          "| net R |\n|---|---|---|---|---|---|---|---|---|---|---|")
    for t in run.trades:
        reason = t.exit_reason + (" (ambiguous bar)" if t.ambiguous else "")
        print(f"| {t.signal.session} | {t.direction} | {t.entry_time:%H:%M} | {_p(t.entry_price)} | {_p(t.stop)} "
              f"| {_p(t.target)} | {t.shares} | {t.exit_time:%H:%M} | {_p(t.exit_price)} | {reason} | {t.net_r:.2f} |")
    print("\n## Skipped signals\n\n| session | direction | reason |\n|---|---|---|")
    for s in run.skipped_signals:
        print(f"| {s.signal.session} | {s.signal.direction} | {s.reason} |")
    print("\n## Trade gaps (trade excluded)\n\n| session | direction | entry bar | bar | reason |\n|---|---|---|---|---|")
    for g in run.gaps:
        print(f"| {g.signal.session} | {g.signal.direction} | {g.signal.retest + BAR:%H:%M} | {g.missing:%H:%M} "
              f"| {g.reason} |")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--out-dir", type=Path, default=Path("reports"), help="writes <symbol>_report.json and .md here")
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
    costs = load_costs()
    base, sens = simulate_both(bars, scan, costs, as_of=as_of)
    print_trades(base)
    report = build_report(a.symbol, scan, base, sens, scan.sessions,
                          slippage=(costs.slippage_per_share, SENSITIVITY_SLIPPAGE))
    md = render_markdown(report)
    print("\n" + md)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / f"{a.symbol}_report.json").write_text(json.dumps(report, indent=2) + "\n")
    (a.out_dir / f"{a.symbol}_report.md").write_text(md + "\n")


if __name__ == "__main__":
    main()
