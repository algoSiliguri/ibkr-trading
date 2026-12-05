"""Pull 5-minute RTH TRADES bars from a source, store them as Parquet.

Stored bars are exactly what the source returned; nothing is filled or dropped.
"""

import json
import os
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Protocol

import pyarrow as pa
import pyarrow.parquet as pq

from barstore.bars import Bar
from barstore.guards import require_paper_accounts, require_paper_port

SCHEMA = pa.schema([
    ("date", pa.timestamp("us", tz="UTC")),
    # Exact decimals as IBKR sent them; nullable. Too many digits raises, never rounds.
    *[(f, pa.decimal128(38, 10)) for f in ("open", "high", "low", "close", "volume", "average")],
    ("barCount", pa.int64()),
])
FIELDS = SCHEMA.names
DECIMALS = FIELDS[1:7]


class BarSource(Protocol):
    port: int

    def accounts(self) -> list[str]: ...

    def fetch_bars(self, symbol: str, duration: str, bar_size: str) -> list[Bar]: ...


class FixtureSource:
    """Replays a recorded response (JSON list of bars) instead of calling IBKR."""

    def __init__(self, path: Path, port: int = 4002, accounts: list[str] | None = None):
        self.path, self.port = Path(path), port
        self._accounts = ["DU0000000"] if accounts is None else accounts

    def accounts(self) -> list[str]:
        return self._accounts

    def fetch_bars(self, symbol: str, duration: str, bar_size: str) -> list[Bar]:
        rows = json.loads(self.path.read_text())
        return [Bar(**{**r, "date": datetime.fromisoformat(r["date"]),
                        **{f: None if r[f] is None else Decimal(r[f]) for f in DECIMALS}}) for r in rows]


def default_store(symbol: str) -> Path:
    """One fixed folder outside the repo, so worktree cleanup can never delete bars: $IBKR_DATA_DIR, else ~/Developer/ibkr-data."""
    folder = Path(os.environ.get("IBKR_DATA_DIR") or Path.home() / "Developer" / "ibkr-data").expanduser()
    if not folder.is_absolute():
        raise SystemExit(f"REFUSED: IBKR_DATA_DIR must be an absolute path, got {folder}")
    return folder / f"{symbol}_5min.parquet"


FETCHED_AT = b"fetched_at"


def download(source: BarSource, symbol: str, store: Path, duration: str = "5 D",
             fetched_at: datetime | None = None) -> list[Bar]:
    """`fetched_at` (aware, at or before the request) is stored with the bars; default: now, just before the request."""
    require_paper_port(source.port)
    require_paper_accounts(source.accounts())  # before any data request
    fetched_at = fetched_at or datetime.now(timezone.utc)
    bars = source.fetch_bars(symbol, duration, "5 mins")
    if not bars:
        raise SystemExit(f"FAILED: no bars returned for {symbol}; existing store left untouched")
    save_bars(store, bars, fetched_at)
    return bars


def save_bars(store: Path, bars: list[Bar], fetched_at: datetime | None = None) -> None:
    """`fetched_at`: when the bars were requested; a bar not ended by then was still forming."""
    if fetched_at is not None and fetched_at.tzinfo is None:
        raise ValueError("fetched_at must be timezone-aware")
    store.parent.mkdir(parents=True, exist_ok=True)
    cols = {f: [getattr(b, f) for b in bars] for f in FIELDS}
    schema = SCHEMA if fetched_at is None else SCHEMA.with_metadata({FETCHED_AT: fetched_at.isoformat().encode()})
    # Write a temporary file beside the store, then rename: readers and other worktrees never see a half-written file.
    fd, tmp = tempfile.mkstemp(dir=store.parent, prefix=f".{store.name}.", suffix=".tmp")
    os.close(fd)
    try:
        pq.write_table(pa.table(cols, schema=schema), tmp)
        os.replace(tmp, store)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_store(store: Path) -> tuple[list[Bar], datetime | None]:
    """Bars and their fetch time from one read, so both come from the same snapshot of the store."""
    table = pq.read_table(store)
    raw = (table.schema.metadata or {}).get(FETCHED_AT)
    fetched_at = None if raw is None else datetime.fromisoformat(raw.decode())
    return [Bar(**row) for row in table.to_pylist()], fetched_at


def load_bars(store: Path) -> list[Bar]:
    return load_store(store)[0]


def load_fetched_at(store: Path) -> datetime | None:
    """When the stored bars were requested, or None for a store written without it."""
    return load_store(store)[1]


def dump_response(path: Path, bars: list[Bar]) -> None:
    """Record a response as a fixture that FixtureSource can replay."""
    def enc(f, v):
        if f == "date":
            return v.isoformat()
        return str(v) if f in DECIMALS and v is not None else v
    rows = [{f: enc(f, getattr(b, f)) for f in FIELDS} for b in bars]
    Path(path).write_text(json.dumps(rows, indent=1) + "\n")
