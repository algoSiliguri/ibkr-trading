"""The one way a test builds a `Bar` (or `DailyBar`): bars that cannot exist are refused.

`make_bar` raises on high < max(open, close), low > min(open, close), a missing price, negative volume, and a
timestamp that is naive or not in the America/New_York zone.
It reuses the session report's bad-OHLC check. A test that needs a bar real data can carry (bad OHLC, missing
price, UTC stamp) says so by calling `defective_bar`. `tests/invariants/test_bar_builder.py` fails any other
test module that constructs a bar directly.
"""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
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
    if _bad_ohlc(SimpleNamespace(open=prices[0], high=prices[1], low=prices[2], close=prices[3])):  # the report's rule
        raise ImpossibleBar(f"{label}: inconsistent OHLC {tuple(prices)}")
    if volume is not None and volume < 0:
        raise ImpossibleBar(f"{label}: negative volume {volume}")


def make_bar(t: datetime, o, h, low, c, volume=Decimal(1000), average=None, barCount=10) -> Bar:
    if not isinstance(t, datetime) or t.utcoffset() is None:
        raise ImpossibleBar(f"naive timestamp {t!r}")
    if getattr(t.tzinfo, "key", None) != NEW_YORK.key:
        raise ImpossibleBar(f"{t!r} is not America/New_York time")
    _check((o, h, low, c), volume, str(t))
    return Bar(t, o, h, low, c, volume, c if average is None else average, barCount)


def make_daily_bar(session, o, h, low, c, volume=Decimal(100)) -> DailyBar:
    _check((o, h, low, c), volume, str(session))
    return DailyBar(session, o, h, low, c, volume)


def defective_bar(t: datetime, o, h, low, c, volume=Decimal(1000), average=None, barCount=10) -> Bar:
    """A bar real data can carry but `make_bar` refuses. Using it states that the test is about the defect."""
    return Bar(t, o, h, low, c, volume, c if average is None else average, barCount)


def rebuild(b: Bar, **changes) -> Bar:
    """A copy of a bar with some fields changed, unchecked: for test helpers that transform a valid bar (reflect
    prices, store it in UTC, repeat a slot as a separate record). `dataclasses.replace` is flagged elsewhere."""
    return replace(b, **changes)
