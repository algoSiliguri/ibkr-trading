"""A bar exactly as IBKR returned it, with a timezone-aware timestamp."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Bar:
    date: datetime  # bar start, timezone-aware
    open: float
    high: float
    low: float
    close: float
    volume: float
    average: float
    barCount: int

    def __post_init__(self):
        if not isinstance(self.date, datetime) or self.date.tzinfo is None:
            raise ValueError(f"naive bar timestamp {self.date!r}: refusing to guess timezone")
