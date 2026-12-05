"""Session report: bars + NYSE calendar in, expected vs actual counts out.

Expected values are hand-worked: 09:30-16:00 is 390 min = 78 five-minute bars;
the day after Thanksgiving closes 13:00, 210 min = 42 bars.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from barstore.bars import Bar
from barstore.report import session_report

ET = ZoneInfo("America/New_York")


def bars_for(day: date, n: int) -> list[Bar]:
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    return [Bar(start + timedelta(minutes=5 * i), 1.0, 1.0, 1.0, 1.0, 100.0, 1.0, 1) for i in range(n)]


def test_full_session_expects_78_bars():
    [row] = session_report(bars_for(date(2025, 11, 24), 78), date(2025, 11, 24), date(2025, 11, 24))
    assert (row.session, row.expected, row.actual) == (date(2025, 11, 24), 78, 78)


def test_day_after_thanksgiving_expects_42_bars():
    [row] = session_report(bars_for(date(2025, 11, 28), 42), date(2025, 11, 28), date(2025, 11, 28))
    assert (row.expected, row.actual) == (42, 42)


def test_thanksgiving_holiday_has_no_session():
    rows = session_report([], date(2025, 11, 26), date(2025, 11, 28))
    assert [(r.session, r.expected) for r in rows] == [(date(2025, 11, 26), 78), (date(2025, 11, 28), 42)]


def test_session_with_one_bar_removed_is_short_by_one():
    bars = bars_for(date(2025, 11, 24), 78)
    del bars[40]
    [row] = session_report(bars, date(2025, 11, 24), date(2025, 11, 24))
    assert (row.expected, row.actual) == (78, 77)


def test_bars_on_a_holiday_are_reported_not_dropped():
    rows = session_report(bars_for(date(2025, 11, 27), 3), date(2025, 11, 27), date(2025, 11, 27))
    assert [(r.session, r.expected, r.actual) for r in rows] == [(date(2025, 11, 27), 0, 3)]


def test_naive_timestamp_rejected():
    import pytest
    with pytest.raises(ValueError, match="naive"):
        Bar(datetime(2025, 11, 24, 9, 30), 1, 1, 1, 1, 1, 1, 1)
