"""Pull 5-minute RTH TRADES bars from a source, store them as Parquet.

Stored bars are exactly what the source returned; nothing is filled or dropped.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Protocol

import pyarrow as pa
import pyarrow.parquet as pq

from barstore.bars import Bar
from barstore.guards import require_paper_accounts, require_paper_port

SCHEMA = pa.schema([
    ("date", pa.timestamp("us", tz="UTC")),
    ("open", pa.float64()), ("high", pa.float64()), ("low", pa.float64()), ("close", pa.float64()),
    ("volume", pa.float64()), ("average", pa.float64()), ("barCount", pa.int64()),
])
FIELDS = SCHEMA.names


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
        return [Bar(**{**r, "date": datetime.fromisoformat(r["date"])}) for r in rows]


def download(source: BarSource, symbol: str, store: Path, duration: str = "5 D") -> list[Bar]:
    require_paper_port(source.port)
    require_paper_accounts(source.accounts())  # before any data request
    bars = source.fetch_bars(symbol, duration, "5 mins")
    save_bars(store, bars)
    return bars


def save_bars(store: Path, bars: list[Bar]) -> None:
    store.parent.mkdir(parents=True, exist_ok=True)
    cols = {f: [getattr(b, f) for b in bars] for f in FIELDS}
    pq.write_table(pa.table(cols, schema=SCHEMA), store)


def load_bars(store: Path) -> list[Bar]:
    return [Bar(**row) for row in pq.read_table(store).to_pylist()]


def dump_response(path: Path, bars: list[Bar]) -> None:
    """Record a response as a fixture that FixtureSource can replay."""
    rows = [{f: (getattr(b, f).isoformat() if f == "date" else getattr(b, f)) for f in FIELDS} for b in bars]
    Path(path).write_text(json.dumps(rows, indent=1) + "\n")
