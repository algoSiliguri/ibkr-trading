"""Per-session expected vs actual bar counts against the NYSE calendar."""

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import exchange_calendars as xc

from barstore.bars import Bar

ET = ZoneInfo("America/New_York")
BAR = timedelta(minutes=5)


@dataclass(frozen=True)
class SessionCount:
    session: date
    expected: int  # 0 when NYSE has no session that day
    actual: int


def expected_bars(start: date, end: date) -> dict[date, int]:
    sched = xc.get_calendar("XNYS").schedule.loc[str(start):str(end)]
    return {ts.date(): (row.close - row.open) // BAR for ts, row in sched.iterrows()}


def session_report(bars: list[Bar], start: date, end: date) -> list[SessionCount]:
    actual = Counter(b.date.astimezone(ET).date() for b in bars)
    expected = expected_bars(start, end)
    return [SessionCount(d, expected.get(d, 0), actual.get(d, 0)) for d in sorted(expected.keys() | actual.keys())]


def recent_sessions(now: datetime, n: int) -> list[date]:
    """The last n NYSE sessions that had opened by `now`, from the calendar alone."""
    sched = xc.get_calendar("XNYS").schedule
    opened = sched[sched.open <= now]
    return [ts.date() for ts in opened.index[-n:]]
