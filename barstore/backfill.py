"""Backfill a date range of 5-minute RTH bars in paced requests, skipping sessions already stored.

Each request covers up to `chunk` consecutive missing NYSE sessions and ends at the
last one's close. Request starts are at least PACE seconds apart. Returned bars are
stored exactly as IBKR sent them; bars for sessions already stored or outside the
requested sessions are not stored and are counted in the result.
"""

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import exchange_calendars as xc

from barstore.bars import Bar
from barstore.download import (ET, BarSource, is_snapshot, load_bars, load_fetched_at, load_store, save_bars,
                               store_lock, store_symbol)
from barstore.guards import require_paper_accounts, require_paper_port
from barstore.report import BAR, _schedule, session_report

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
             clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
             fetched_at: datetime | None = None, result: BackfillResult | None = None) -> BackfillResult:
    """`fetched_at` (aware): taken before the first request. Only sessions closed by then are requested, so every
    stored bar had ended by then; it is stored with the bars for the backtest. Default: now."""
    require_paper_port(source.port)
    require_paper_accounts(source.accounts())  # before any data request
    fetched_at = fetched_at or datetime.now(timezone.utc)
    with store_lock(store):
        return _backfill(source, symbol, store, start, end, chunk, clock, sleep, fetched_at, result or BackfillResult())


def _backfill(source, symbol, store, start, end, chunk, clock, sleep, fetched_at, result) -> BackfillResult:
    if store.exists():
        label = store_symbol(store)
        if label != symbol:
            raise SystemExit(f"REFUSED: {store} is labelled {label!r}, not {symbol!r}; use another --store")
        if is_snapshot(store):
            _require_finished_snapshot(store)
    first = xc.get_calendar("XNYS").first_session.date()
    if start < first:
        raise SystemExit(f"REFUSED: {start} is before the NYSE calendar's first session {first}")
    stored = load_bars(store) if store.exists() else []
    have = {_session(b) for b in stored}
    sched = _schedule(start, end)
    missing = [d for d in sorted(sched) if d not in have]
    if missing:
        source.qualify(symbol)  # before pacing starts, so pacing is measured at the historical requests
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
                save_bars(store, stored, symbol, fetched_at=fetched_at)  # after every request, so an interrupted run resumes
    if stored and load_fetched_at(store) is None:
        # A store written before fetch times existed: every session in it had closed by now, so now is a valid stamp.
        save_bars(store, stored, symbol, fetched_at=fetched_at)
    return result


def _require_finished_snapshot(store: Path) -> None:
    """A 5-day fetch may have run mid-session: resume it only if every session is whole and every bar had ended
    by its fetch time. Backfill replaces the fetch time, so a still-forming bar would later pass as final."""
    bars, snapshot_fetched_at = load_store(store)
    if snapshot_fetched_at is None:
        raise SystemExit(f"REFUSED: {store} is a 5-day fetch without a fetch time, so its last bar may have "
                         "been forming; use another --store")
    unfinished = _unfinished_sessions(bars)
    if unfinished:
        raise SystemExit(f"REFUSED: {store} is a 5-day fetch and {unfinished[0]} is incomplete "
                         "(maybe fetched mid-session); use another --store")
    forming = [b for b in bars if b.date + BAR > snapshot_fetched_at]
    if forming:
        raise SystemExit(f"REFUSED: {store} is a 5-day fetch from {snapshot_fetched_at.isoformat()} and its "
                         f"{forming[0].date.astimezone(ET):%Y-%m-%d %H:%M} ET bar had not ended; use another --store")


def _unfinished_sessions(bars: list[Bar]) -> list[date]:
    """Sessions in a 5-day snapshot that don't hold every bar exactly once: it may have been fetched mid-session."""
    if not bars:
        return []
    days = sorted({_session(b) for b in bars})
    return [r.session for r in session_report(bars, days[0], days[-1]) if r.problems and r.actual > 0]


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
