"""The one way a test builds a `Bar` (or `DailyBar`): bars that cannot exist are refused.

`make_bar` raises on high < max(open, close), low > min(open, close), a missing price, negative volume, and a
timestamp that is naive or not New York time (utc offset differs from America/New_York at that instant).
It reuses the session report's bad-OHLC check. A test that needs a bar real data can carry (bad OHLC, missing
price, UTC stamp) says so by calling `defective_bar`. `tests/invariants/test_bar_builder.py` fails any other
test module that constructs a bar directly.
"""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from barstore.bars import Bar
from barstore.daily import DailyBar
from barstore.report import _bad_ohlc

NEW_YORK = ZoneInfo("America/New_York")


class ImpossibleBar(ValueError):
    pass


def _check(prices, volume, label):
    if any(p is None for p in prices):
        raise ImpossibleBar(f"{label}: missing price")
    o, h, low, c = prices
    if h < max(o, c, low) or low > min(o, c):
        raise ImpossibleBar(f"{label}: inconsistent OHLC {tuple(prices)}")
    if volume is not None and volume < 0:
        raise ImpossibleBar(f"{label}: negative volume {volume}")


def make_bar(t: datetime, o, h, low, c, volume=Decimal(1000), average=None, barCount=10) -> Bar:
    if not isinstance(t, datetime) or t.utcoffset() is None:
        raise ImpossibleBar(f"naive timestamp {t!r}")
    if t.utcoffset() != t.astimezone(NEW_YORK).utcoffset():
        raise ImpossibleBar(f"{t!r} is not America/New_York time")
    _check((o, h, low, c), volume, str(t))
    return Bar(t, o, h, low, c, volume, c if average is None else average, barCount)


def make_daily_bar(session, o, h, low, c, volume=Decimal(100)) -> DailyBar:
    _check((o, h, low, c), volume, str(session))
    return DailyBar(session, o, h, low, c, volume)


def defective_bar(t: datetime, o, h, low, c, volume=Decimal(1000), average=None, barCount=10) -> Bar:
    """A bar real data can carry but `make_bar` refuses. Using it states that the test is about the defect."""
    return Bar(t, o, h, low, c, volume, c if average is None else average, barCount)
