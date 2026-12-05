"""Backfill a date range of 5-minute RTH bars in paced requests, skipping sessions already stored.

Each request covers up to `chunk` consecutive missing NYSE sessions and ends at the
last one's close. Request starts are at least PACE seconds apart. Returned bars are
stored exactly as IBKR sent them; bars for sessions already stored or outside the
requested sessions are not stored and are counted in the result.
"""

import fcntl
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from barstore.bars import Bar
from barstore.download import ET, BarSource, load_bars, save_bars, store_symbol
from barstore.guards import require_paper_accounts, require_paper_port
from barstore.report import _schedule

PACE = 10.0  # seconds between request starts; IBKR allows 60 per 10 minutes


@dataclass
class BackfillResult:
    fetched: list[date] = field(default_factory=list)  # sessions requested this run
    empty: list[date] = field(default_factory=list)  # requested sessions that came back with no bars
    errors: list[str] = field(default_factory=list)  # IBKR errors raised during this run's requests
    warnings: list[str] = field(default_factory=list)  # IBKR warnings (2100-2199); the request still ran
    not_stored: int = 0  # returned bars outside the requested sessions (not stored)
    requests: int = 0


def _session(b: Bar) -> date:
    return b.date.astimezone(ET).date()


def backfill(source: BarSource, symbol: str, store: Path, start: date, end: date, chunk: int = 5,
             clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> BackfillResult:
    require_paper_port(source.port)
    require_paper_accounts(source.accounts())  # before any data request
    with store_lock(store):
        return _backfill(source, symbol, store, start, end, chunk, clock, sleep)


@contextmanager
def store_lock(store: Path):
    """One writer per store: a second run would rewrite the file from a stale snapshot."""
    store.parent.mkdir(parents=True, exist_ok=True)
    with open(store.with_name(store.name + ".lock"), "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(f"REFUSED: another backfill is writing {store}") from None
        yield


def _backfill(source, symbol, store, start, end, chunk, clock, sleep) -> BackfillResult:
    if store.exists() and store_symbol(store) != symbol:
        raise SystemExit(f"REFUSED: {store} is labelled {store_symbol(store)!r}, not {symbol!r} "
                         "(unlabelled = a 5-day fetch, which may hold an unfinished session); use another --store")
    source.qualify(symbol)  # before pacing starts, so pacing is measured at the historical requests
    stored = load_bars(store) if store.exists() else []
    have = {_session(b) for b in stored}
    sched = _schedule(start, end)
    missing = [d for d in sorted(sched) if d not in have]
    result = BackfillResult()
    last_start = None
    for i in range(0, len(missing), chunk):
        sessions = _runs(missing[i:i + chunk], sorted(sched))
        for part in sessions:
            if last_start is not None:
                sleep(max(0.0, last_start + PACE - clock()))
            last_start = clock()
            errors_before, warnings_before = len(source.errors), len(source.warnings)
            bars = source.fetch_bars(symbol, f"{len(part)} D", "5 mins", end=sched[part[-1]][1])
            result.requests += 1
            result.errors += source.errors[errors_before:]
            result.warnings += source.warnings[warnings_before:]
            result.fetched += part
            wanted = set(part)
            keep = [b for b in bars if _session(b) in wanted]
            result.not_stored += len(bars) - len(keep)
            got = {_session(b) for b in keep}
            result.empty += [d for d in part if d not in got]
            if keep:
                stored = sorted(stored + keep, key=lambda b: b.date)
                save_bars(store, stored, symbol)  # after every request, so an interrupted run resumes
    return result


def _runs(days: list[date], calendar: list[date]) -> list[list[date]]:
    """Split missing sessions into runs that are consecutive NYSE sessions, so "N D" covers exactly them."""
    pos = {d: i for i, d in enumerate(calendar)}
    runs: list[list[date]] = []
    for d in days:
        if runs and pos[d] == pos[runs[-1][-1]] + 1:
            runs[-1].append(d)
        else:
            runs.append([d])
    return runs
