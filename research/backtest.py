"""Run a declared variant (default: the baseline, variant #1) over the stored bars and print the signals and trades.

    uv run python -m research.backtest [--symbol AAPL] [--variant 1] [--held-out] [--store PATH] [--out-dir reports]

Reads the bar store only; no broker connection.
"""

import argparse
import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

from barstore.download import default_store, load_store
from barstore.report import BAR, ET
from research.html_report import render_html, render_pool_html
from research.pool_verdict import POOL_FILE, build_pool, committed_pool, build_pool_report, render_pool_markdown
from research.signals import SignalScan, find_signals
from research.report import SENSITIVITY_SLIPPAGE, build_report, render_markdown, simulate_both
from research.trades import TradeRun, load_costs, simulate_trades
from research.variants import (get_variant, heldout_start, record_heldout_run, refuse_if_run, variants_tried,
                               require_committed, REGISTRY_FILE, split_bars)


def print_scan(symbol: str, sessions: int, scan: SignalScan, variant: int = 1) -> None:
    n_long = sum(s.direction == "long" for s in scan.signals)
    print(f"# {symbol} signals, variant #{variant}\n")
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


def _gap_days(scan, run: TradeRun) -> dict:
    """Direction-days excluded for a missing or unusable bar: mid-setup, mid-trade, a missing opening-range bar
    (both directions) or a missing entry bar. A zero-width range, stop placement and sizing are not gaps."""
    range_gaps = sum(not d.reason.startswith("zero range") for d in scan.skipped_days)
    return {d: range_gaps + sum(g.direction == d for g in scan.gaps)
            + sum(s.signal.direction == d and s.reason.startswith("entry bar at") for s in run.skipped_signals)
            + sum(g.signal.direction == d for g in run.gaps)
            for d in ("long", "short")}


def run_symbol(symbol: str, variant, held_out: bool, store: Path | None, quiet: bool = False,
               period_start: date | None = None) -> dict:
    """One symbol's development (or held-out) run: its report plus what the pool verdict needs."""
    store = store or default_store(symbol)
    # Taken before the fetch's request: a bar not ended by then was still forming when stored.
    bars, as_of = load_store(store)  # one read: bars and fetch time from the same snapshot
    if as_of is None:
        raise SystemExit(f"REFUSED: {store} has no fetch time, so forming bars can't be told apart; "
                         "re-run `uv run python -m barstore.fetch`")
    start = heldout_start(bars)
    first = min((b.date for b in bars), default=None)
    last_day = max((b.date.astimezone(ET).date() for b in bars), default=None)
    bars = split_bars(bars, held_out)  # development runs never see the held-out period
    if not bars:
        raise SystemExit(f"REFUSED: {symbol}: no bars in the " + ("held-out" if held_out else "development") + " period")
    if held_out and first.astimezone(ET).date() > start + timedelta(days=7):
        raise SystemExit(f"REFUSED: the store starts {first:%Y-%m-%d}, after the held-out period "
                         f"begins ({start}); a truncated run would use up the variant's one held-out run")
    if held_out:  # recorded before anything is shown: seeing the period counts as the run
        record_heldout_run(variant.id, symbol, start, datetime.now(ET))
    # Cover the whole period (a pool run starts at the pool's start, so missing leading history counts as gap days), so sessions missing at its edges or in the middle are reported, not silently absent.
    span = (start, last_day) if held_out else (period_start or first.astimezone(ET).date(), start - timedelta(days=1))
    scan = find_signals(bars, as_of=as_of, tolerance=variant.tolerance, span=span)
    costs = load_costs(variant.id)
    base, sens = simulate_both(bars, scan, costs, as_of=as_of)
    print_scan(symbol, scan.sessions, scan, variant.id)  # includes the bars not used, never dropped silently
    if not quiet:
        print_trades(base)
    amb_base = simulate_trades(bars, scan.signals, costs, as_of=as_of, ambiguous_as_target=True)
    amb_sens = simulate_trades(bars, scan.signals, replace(costs, slippage_per_share=SENSITIVITY_SLIPPAGE),
                               as_of=as_of, ambiguous_as_target=True)
    report = build_report(symbol, scan, base, sens, scan.sessions,
                          slippage=(costs.slippage_per_share, SENSITIVITY_SLIPPAGE), variant=variant.id,
                          variants_tried=variants_tried(1), period="held-out" if held_out else "development")
    rs = lambda run, d: [float(t.net_r) for t in run.trades if t.direction == d]
    ds = lambda run, d: [t.signal.session for t in run.trades if t.direction == d]
    return {"report": report, "sessions": scan.sessions,
            "days": {d: {"base": ds(base, d), "amb_base": ds(amb_base, d)} for d in ("long", "short")}, "gap_days": _gap_days(scan, base),
            "r": {d: {"base": rs(base, d), "sens": rs(sens, d), "amb_base": rs(amb_base, d),
                      "amb_sens": rs(amb_sens, d)} for d in ("long", "short")}}


def _write(out_dir: Path, tag: str, report: dict, md: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{tag}_report.json").write_text(json.dumps(report, indent=2) + "\n")
    (out_dir / f"{tag}_report.md").write_text(md + "\n")
    (out_dir / f"{tag}_report.html").write_text(render_html(report))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbol", default="AAPL")
    p.add_argument("--symbols", default=None,
                   help="comma-separated pool (e.g. the symbols in pool/top10.json): pooled verdict per direction; "
                        "development period only")
    p.add_argument("--out-dir", type=Path, default=Path("reports"), help="writes <symbol>_report.json, .md and .html here")
    p.add_argument("--variant", type=int, default=1, help="a variant declared in research/variants.toml")
    p.add_argument("--held-out", action="store_true",
                   help="run the held-out period instead of the development period; once per variant")
    p.add_argument("--store", type=Path, default=None, help="default $IBKR_DATA_DIR/<symbol>_5min.parquet")
    a = p.parse_args(argv)
    variant = get_variant(a.variant)  # refuses an undeclared variant or one without a hypothesis
    if variant.strategy != 1:
        raise SystemExit(f"REFUSED: variant {variant.id} is a strategy #{variant.strategy} variant; this command runs strategy #1")
    require_committed(REGISTRY_FILE)
    if a.symbols is not None:
        require_committed(POOL_FILE)  # the verdict pool must be the one fixed before fetching
        symbols = [s.strip() for s in a.symbols.split(",") if s.strip()]
        if not symbols:
            raise SystemExit("REFUSED: --symbols is empty")
        if a.held_out or a.store:
            raise SystemExit("REFUSED: --symbols runs the development period from the default stores only")
        if len(set(symbols)) != len(symbols):
            raise SystemExit("REFUSED: duplicate symbol in --symbols")
        runs = [run_symbol(s, variant, False, None, quiet=True, period_start=committed_pool()[1]) for s in symbols]
        for r in runs:
            sym = r["report"]["symbol"]
            r["report"]["pool"] = build_pool([r])
            _write(a.out_dir, sym + (f"_v{variant.id}" if variant.id != 1 else ""), r["report"],
                   render_markdown(r["report"]))
        rep = build_pool_report(runs, variant.id, variants_tried(1))
        md = render_pool_markdown(rep)
        print(md)
        tag = "pool" + (f"_v{variant.id}" if variant.id != 1 else "")
        out = a.out_dir
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{tag}_report.json").write_text(json.dumps(rep, indent=2) + "\n")
        (out / f"{tag}_report.md").write_text(md + "\n")
        (out / f"{tag}_report.html").write_text(render_pool_html(rep))
        return
    if a.held_out:
        refuse_if_run(variant.id)
    r = run_symbol(a.symbol, variant, a.held_out, a.store)
    report = r["report"]
    report["pool"] = build_pool([r])  # one symbol: "pipeline check, no verdict"
    md = render_markdown(report)
    print("\n" + md)
    tag = a.symbol + (f"_v{variant.id}" if variant.id != 1 else "") + ("_heldout" if a.held_out else "")
    _write(a.out_dir, tag, report, md)


if __name__ == "__main__":
    main()
