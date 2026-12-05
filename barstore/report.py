"""Per-session bar counts and problems against the NYSE calendar.

The report only lists problems; it never fills, drops or repairs a bar.
"""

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
    actual: int  # bars that had ended by the as-of time
    missing: tuple[datetime, ...] = ()  # expected bar start times (ET) with no bar
    duplicates: tuple[datetime, ...] = ()  # bar start times returned more than once
    bad_ohlc: tuple[datetime, ...] = ()  # high/low not bounding the bar, or a price missing
    zero_volume: tuple[datetime, ...] = ()  # volume 0 or missing
    in_progress: bool = False  # session open at the report's as-of time
    forming: tuple[datetime, ...] = ()  # returned bars in a scheduled slot not yet ended at the as-of time; not counted
    unexpected: tuple[datetime, ...] = ()  # bars with no NYSE slot (off the 5-minute grid or outside hours)

    @property
    def problems(self) -> bool:
        return self.expected != self.actual or any(
            (self.missing, self.duplicates, self.bad_ohlc, self.zero_volume, self.unexpected))


def _schedule(start: date, end: date) -> dict[date, tuple[datetime, datetime]]:
    sched = xc.get_calendar("XNYS").schedule.loc[str(start):str(end)]
    return {ts.date(): (row.open.to_pydatetime(), row.close.to_pydatetime()) for ts, row in sched.iterrows()}


def expected_bars(start: date, end: date) -> dict[date, int]:
    return {d: (close - open_) // BAR for d, (open_, close) in _schedule(start, end).items()}


def _bar_starts(open_: datetime, close: datetime) -> list[datetime]:
    return [(open_ + i * BAR).astimezone(ET) for i in range((close - open_) // BAR)]


def _bad_ohlc(b: Bar) -> bool:
    prices = (b.open, b.high, b.low, b.close)
    if any(p is None for p in prices):
        return True
    return b.high < max(b.open, b.close, b.low) or b.low > min(b.open, b.close)


def session_report(bars: list[Bar], start: date, end: date, now: datetime | None = None) -> list[SessionCount]:
    """`now` (aware): only bars that have ended by then are expected and counted.

    Take `now` before requesting the bars: a returned bar that had not ended by
    then is listed as forming, never counted as complete.
    """
    by_day: dict[date, list[Bar]] = {}
    for b in bars:
        by_day.setdefault(b.date.astimezone(ET).date(), []).append(b)
    sched = _schedule(start, end)
    rows = []
    for d in sorted(sched.keys() | by_day.keys()):
        day = by_day.get(d, [])
        slots = set(_bar_starts(*sched[d])) if d in sched else set()
        expected = sorted(slots)
        in_progress = now is not None and d in sched and sched[d][0] <= now < sched[d][1]
        if now is not None:
            expected = [t for t in expected if t + BAR <= now]
        forming = tuple(sorted(b.date.astimezone(ET) for b in day
                               if b.date in slots and now is not None and b.date + BAR > now))
        unexpected = tuple(sorted({b.date.astimezone(ET) for b in day if b.date not in slots}))
        times = Counter(b.date.astimezone(ET) for b in day)
        missing = tuple(t for t in expected if t not in times)
        duplicates = tuple(sorted(t for t, n in times.items() if n > 1))
        bad_ohlc = tuple(sorted({b.date.astimezone(ET) for b in day if _bad_ohlc(b)}))
        zero_volume = tuple(sorted({b.date.astimezone(ET) for b in day if not b.volume}))
        rows.append(SessionCount(d, len(expected), len(day) - len(forming), missing, duplicates, bad_ohlc,
                                 zero_volume, in_progress, forming, unexpected))
    return rows


def recent_sessions(now: datetime, n: int) -> list[date]:
    """The last n NYSE sessions that had opened by `now`, from the calendar alone."""
    sched = xc.get_calendar("XNYS").schedule
    opened = sched[sched.open <= now]
    return [ts.date() for ts in opened.index[-n:]]


def last_closed_session(now: datetime) -> date:
    """The last NYSE session that had closed by `now`."""
    sched = xc.get_calendar("XNYS").schedule
    return sched[sched.close <= now].index[-1].date()
