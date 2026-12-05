"""Backfill 5-minute bars for every stock in the committed top-10 pool, one store per symbol.

    uv run python -m pool.backfill --port 4002

Read-only (paper port and accounts only). Stocks whose store already covers the period cost no requests.
A failure on one stock is reported and the others still run; rerunning resumes from what is stored.
"""

import argparse
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from barstore import ib_source
from barstore.backfill import backfill
from barstore.download import BarSource, default_store, load_bars
from barstore.fetch import ET, print_backfill_report
from barstore.report import session_report

HERE = Path(__file__).parent
GAP_LIMIT = 0.05  # call out a stock when more than this share of its sessions has problems


@dataclass
class StockSummary:
    symbol: str
    sessions: int = 0
    bars: int = 0
    problem_sessions: int = 0
    requests: int = 0
    error: str | None = None

    @property
    def flagged(self) -> bool:
        return self.sessions > 0 and self.problem_sessions / self.sessions > GAP_LIMIT

    def line(self) -> str:
        if self.error:
            return f"{self.symbol}: FAILED ({self.error})"
        flag = f"  <-- {self.problem_sessions / self.sessions:.1%} of sessions affected, over {GAP_LIMIT:.0%}" if self.flagged else ""
        return (f"{self.symbol}: {self.sessions} sessions, {self.bars} bars, {self.problem_sessions} sessions with gaps "
                f"or bad bars, {self.requests} requests{flag}")


def load_pool(path: Path = HERE / "top10.json") -> tuple[list[str], date, date]:
    d = json.loads(path.read_text())
    start, end = (date.fromisoformat(x) for x in d["period"])
    return [t["symbol"] for t in d["top10"]], start, end


def backfill_pool(source: BarSource, symbols: list[str], start: date, end: date, now: datetime,
                  store_for: Callable[[str], Path] = default_store, **kwargs) -> list[StockSummary]:
    out = []
    for symbol in symbols:
        store = store_for(symbol)
        s = StockSummary(symbol)
        try:
            result = backfill(source, symbol, store, start, end, fetched_at=now, **kwargs)
            bars = [b for b in (load_bars(store) if store.exists() else []) if start <= b.date.astimezone(ET).date() <= end]
            rows = session_report(bars, start, end, now=now)
            s.sessions, s.bars, s.requests = len(rows), len(bars), result.requests
            s.problem_sessions = sum(1 for r in rows if r.problems)
            print_backfill_report(symbol, bars, start, end, now, result)
        except (Exception, SystemExit) as e:  # one stock's failure must not stop the others
            s.error = f"{type(e).__name__}: {e}"
            print(f"# {symbol} FAILED: {s.error}")
        print()
        out.append(s)
    return out


def print_summary(summaries: list[StockSummary]) -> None:
    print("# Pool summary\n")
    for s in summaries:
        print(s.line())
    failed = [s.symbol for s in summaries if s.error]
    if failed:
        print(f"\n{len(failed)} failed: {', '.join(failed)}. Rerun to resume.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=4002, help="4002 = IB Gateway paper")
    p.add_argument("--client-id", type=int, default=18)
    p.add_argument("--pool", type=Path, default=HERE / "top10.json")
    a = p.parse_args(argv)
    symbols, start, end = load_pool(a.pool)
    src = ib_source.IBSource(a.port, a.client_id)
    try:
        summaries = backfill_pool(src, symbols, start, end, datetime.now(ET))
    finally:
        src.close()
    print_summary(summaries)
    if any(s.error for s in summaries):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
