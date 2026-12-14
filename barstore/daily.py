"""Daily RTH bars (actual TRADES and dividend-adjusted ADJUSTED_LAST), one Parquet store per symbol and series.

Stored exactly as IBKR returned them: nothing filled, interpolated or dropped. Each store records the date range
already requested ("covered"), so a rerun asks only for the sessions outside it; a session inside that range that
IBKR did not return stays a reported gap and is not asked for again.
"""

import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from barstore.download import default_store, store_lock
from barstore.guards import require_paper_accounts, require_paper_port

ET = ZoneInfo("America/New_York")
KINDS = {"TRADES": "trades", "ADJUSTED_LAST": "adjusted"}
PACE = 10.0  # seconds between request starts; IBKR allows 60 per 10 minutes
_PRICE = ("open", "high", "low", "close", "volume")
SCHEMA = pa.schema([
    ("session", pa.date32()),  # the NYSE session date (America/New_York)
    ("opened_at", pa.timestamp("us", tz="UTC")),  # 09:30 America/New_York of that session, timezone-aware
    *[(f, pa.decimal128(38, 10)) for f in _PRICE],
])


@dataclass(frozen=True)
class DailyBar:
    session: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None


class ContractUnavailable(SystemExit):
    """IBKR could not qualify the contract; `errors` are the request errors it reported meanwhile."""

    def __init__(self, message: str, errors: list[str]):
        super().__init__(message)
        self.errors = errors


class DailySource(Protocol):
    port: int
    errors: list[str]

    def accounts(self) -> list[str]: ...

    def qualify(self, symbol: str) -> None: ...

    def fetch_daily_bars(self, symbol: str, what: str, start: date, end: date) -> list[DailyBar]: ...


def daily_store(symbol: str, what: str) -> Path:
    return default_store(symbol).with_name(f"{symbol}_daily_{KINDS[what]}.parquet")


def save_daily(store: Path, symbol: str, what: str, bars: list[DailyBar], covered: tuple[date, date],
               fetched_at: datetime) -> None:
    if fetched_at.tzinfo is None:
        raise ValueError("fetched_at must be timezone-aware")
    cols = {"session": [b.session for b in bars],
            "opened_at": [datetime.combine(b.session, dtime(9, 30), ET) for b in bars],
            **{f: [getattr(b, f) for b in bars] for f in _PRICE}}
    meta = {"symbol": symbol, "what": what, "covered_from": covered[0].isoformat(),
            "covered_to": covered[1].isoformat(), "fetched_at": fetched_at.isoformat()}
    store.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=store.parent, prefix=f".{store.name}.", suffix=".tmp")
    os.close(fd)
    try:
        pq.write_table(pa.table(cols, schema=SCHEMA.with_metadata(meta)), tmp)
        os.replace(tmp, store)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_daily(store: Path, before: date | None = None) -> tuple[list[DailyBar], tuple[date, date] | None]:
    """Stored bars and the date range already requested (None if never). With `before`, only sessions strictly
    earlier are read from the file, so later bars are never materialized."""
    table = pq.read_table(store, filters=[("session", "<", before)] if before else None)
    meta = {k.decode(): v.decode() for k, v in (table.schema.metadata or {}).items()}
    covered = (date.fromisoformat(meta["covered_from"]), date.fromisoformat(meta["covered_to"])) \
        if "covered_from" in meta else None
    bars = [DailyBar(**{f: r[f] for f in ("session", *_PRICE)}) for r in table.to_pylist()]
    return bars, covered


def to_request(covered: tuple[date, date] | None, start: date, end: date) -> list[tuple[date, date]]:
    """Date ranges still to request so that [start, end] is covered. Always one range per side of what's covered."""
    if covered is None:
        return [(start, end)]
    out = []
    if start < covered[0]:
        out.append((start, min(end, covered[0] - timedelta(days=1))))
    if end > covered[1]:
        out.append((max(start, covered[1] + timedelta(days=1)), end))
    return out


@dataclass
class SeriesResult:
    requests: int = 0
    errors: list[str] = field(default_factory=list)  # IBKR rejections or timeouts
    local_errors: list[str] = field(default_factory=list)  # our own integrity checks (duplicates, lost sessions)
    returned: int = 0  # bars IBKR returned for the requested ranges
    out_of_range: list[date] = field(default_factory=list)  # returned outside the requested range: not stored


def fetch_series(source: DailySource, symbol: str, what: str, start: date, end: date, fetched_at: datetime,
                 store: Path | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, last_start: list[float | None] | None = None
                 ) -> SeriesResult:
    """Request what [start, end] still needs and merge it into the store. `last_start` (one shared cell) keeps
    the pacing across symbols. A request that raised an IBKR error stores nothing and does not mark its range as covered."""
    require_paper_port(source.port)
    require_paper_accounts(source.accounts())
    store = store or daily_store(symbol, what)
    last_start = last_start if last_start is not None else [None]
    result = SeriesResult()
    with store_lock(store):
        bars, covered = load_daily(store) if store.exists() else ([], None)
        by_session = {b.session: b for b in bars}
        old: set[date] = set()
        ranges = to_request(covered, start, end)
        if ranges:
            # A dividend restates every earlier ADJUSTED_LAST price and a split every earlier TRADES price (IBKR
            # split-adjusts TRADES as of the fetch date), so old and new bars must come from one request.
            old = set(by_session)
            ranges, by_session, covered = [(start, end)], {}, None
        for lo, hi in ranges:
            if last_start[0] is not None:
                sleep(max(0.0, last_start[0] + PACE - clock()))
            last_start[0] = clock()
            before = len(source.errors)
            got = source.fetch_daily_bars(symbol, what, lo, hi)
            result.requests += 1
            if len(source.errors) > before:
                result.errors += source.errors[before:]
                break  # a rejected or timed-out request is not "no data"; leave the range uncovered
            result.out_of_range += sorted(b.session for b in got if not lo <= b.session <= hi)
            got = [b for b in got if lo <= b.session <= hi]
            dup = sorted({b.session for b in got if sum(x.session == b.session for x in got) > 1})
            if dup:  # never pick one of two conflicting bars silently
                result.local_errors.append(f"duplicate bars for {dup[0]} (and {len(dup) - 1} more sessions): nothing stored")
                break
            if (lost := sorted(set(old) - {b.session for b in got})):
                result.local_errors.append(f"refetch lost {len(lost)} stored sessions (first {lost[0]}): kept the old store")
                break
            result.returned += len(got)
            by_session.update({b.session: b for b in got})
            covered = (min(covered[0], lo), max(covered[1], hi)) if covered else (lo, hi)
            save_daily(store, symbol, what, [by_session[s] for s in sorted(by_session)], covered, fetched_at)
    return result
