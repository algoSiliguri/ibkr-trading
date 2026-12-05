"""A bar exactly as IBKR returned it, with a timezone-aware timestamp."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Bar:
    date: datetime  # bar start, timezone-aware
    # ib_async 3.0 returns Decimal | None; None means IBKR sent no value.
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    average: Decimal | None
    barCount: int

    def __post_init__(self):
        if not isinstance(self.date, datetime) or self.date.utcoffset() is None:
            raise ValueError(f"naive bar timestamp {self.date!r}: refusing to guess timezone")
