"""Backfill 5-minute bars for every stock in the committed top-10 pool, one store per symbol.

    uv run python -m pool.backfill --port 4002

Read-only (paper port and accounts only). Stocks whose store already covers the period cost no requests.
A failure on one stock is reported and the others still run; rerunning resumes from what is stored.
"""

import argparse
import json
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Callable

from barstore import ib_source
from barstore.backfill import PACE, BackfillResult, backfill
from barstore.download import BarSource, default_store, load_bars
from barstore.fetch import ET, print_backfill_report
from barstore.report import _schedule, last_closed_session, session_report

HERE = Path(__file__).parent
GAP_LIMIT = 0.05  # call out a stock when more than this share of its sessions has problems


@dataclass
class StockSummary:
    symbol: str
    sessions: int = 0  # scheduled sessions in the period
    stored_sessions: int = 0  # of those, sessions with at least one stored bar
    bars: int = 0
    problem_sessions: int = 0
    requests: int = 0
    error: str | None = None

    @property
    def flagged(self) -> bool:
        return self.sessions > 0 and self.problem_sessions / self.sessions > GAP_LIMIT

    def line(self) -> str:
        flag = f"  <-- {self.problem_sessions / self.sessions:.1%} of sessions affected, over {GAP_LIMIT:.0%}" if self.flagged else ""
        if self.error:
            return (f"{self.symbol}: FAILED ({self.error}); stored {self.stored_sessions} of {self.sessions} sessions, "
                    f"{self.bars} bars, {self.problem_sessions} sessions with problems{flag}")
        return (f"{self.symbol}: {self.sessions} sessions, {self.bars} bars, {self.problem_sessions} sessions with gaps "
                f"or bad bars, {self.requests} requests{flag}")


def load_pool(path: Path = HERE / "top10.json") -> tuple[list[str], date, date]:
    d = json.loads(path.read_text())
    start, end = (date.fromisoformat(x) for x in d["period"])
    return [t["symbol"] for t in d["top10"]], start, end


def first_trading_dates(path: Path = HERE / "top10.json") -> dict[str, date]:
    """First session with IBKR daily bars, for stocks whose missing sessions start at the period's first session
    (listed after the period began). Mid-period gaps are not listings, so they stay requested."""
    d = json.loads(path.read_text())
    start, end = (date.fromisoformat(x) for x in d["period"])
    sessions = sorted(_schedule(start, end))
    out = {}
    for symbol, missing in d.get("stocks_with_missing_bars", {}).items():
        missing = {date.fromisoformat(x) for x in missing}
        n = 0
        while n < len(sessions) and sessions[n] in missing:
            n += 1
        if 0 < n < len(sessions):
            out[symbol] = sessions[n]
    return out


def backfill_pool(source: BarSource, symbols: list[str], start: date, end: date, now: datetime,
                  first_dates: dict[str, date] | None = None,
                  store_for: Callable[[str], Path] = default_store,
                  clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                  **kwargs) -> list[StockSummary]:
    end = min(end, last_closed_session(now))  # never request a session still open at `now`
    out = []
    last_request = None  # when the previous stock last asked IBKR for history, so pacing holds across stocks
    for symbol in symbols:
        store = store_for(symbol)
        s = StockSummary(symbol)
        result = BackfillResult()
        if last_request is not None:
            sleep(max(0.0, last_request + PACE - clock()))
        try:
            # Sessions before the stock's first trading date are not requested; the report below still counts them as gaps.
            first = max(start, (first_dates or {}).get(symbol, start))
            result = backfill(source, symbol, store, first, end, fetched_at=now, clock=clock, sleep=sleep,
                              result=result, **kwargs)
            if result.requests:
                last_request = clock()
            if result.errors:  # a timeout or rejected request returns no bars; never read it as "no data"
                s.error = f"{len(result.errors)} IBKR errors, first: {result.errors[0]}"
        except (Exception, SystemExit) as e:  # one stock's failure must not stop the others
            s.error = f"{type(e).__name__}: {e}"
            last_request = clock()
        s.requests = result.requests
        try:  # coverage as stored, even after a failure
            bars = [b for b in (load_bars(store) if store.exists() else []) if start <= b.date.astimezone(ET).date() <= end]
            rows = session_report(bars, start, end, now=now)
            s.sessions, s.bars = len(rows), len(bars)
            s.stored_sessions = sum(1 for r in rows if r.actual)
            s.problem_sessions = sum(1 for r in rows if r.problems)
            print_backfill_report(symbol, bars, start, end, now, result)
        except Exception as e:  # never leave a stock looking clean when its coverage is unknown
            msg = f"coverage unverified: could not read store: {type(e).__name__}: {e}"
            s.error = f"{s.error}; {msg}" if s.error else msg
        if s.error:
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
    a = p.parse_args(argv)
    symbols, start, end = load_pool()
    src = ib_source.IBSource(a.port, a.client_id)
    try:
        summaries = backfill_pool(src, symbols, start, end, datetime.now(ET), first_dates=first_trading_dates(), sleep=lambda s: time.sleep(s))
    finally:
        src.close()
    print_summary(summaries)
    if any(s.error for s in summaries):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
