"""Session report: bars + NYSE calendar in, expected vs actual counts out.

Expected values are hand-worked: 09:30-16:00 is 390 min = 78 five-minute bars;
the day after Thanksgiving closes 13:00, 210 min = 42 bars.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from barstore.bars import Bar
from barstore.report import session_report
from tests.invariants.bar_builder import defective_bar, make_bar

ET = ZoneInfo("America/New_York")


def bars_for(day: date, n: int) -> list[Bar]:
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    return [make_bar(start + timedelta(minutes=5 * i), 1.0, 1.0, 1.0, 1.0, 100.0, 1.0, 1) for i in range(n)]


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
        defective_bar(datetime(2025, 11, 24, 9, 30), 1, 1, 1, 1, 1, 1, 1)


class NoOffset(__import__("datetime").tzinfo):
    def utcoffset(self, dt):
        return None


def test_tzinfo_without_offset_rejected():
    import pytest
    with pytest.raises(ValueError, match="naive"):
        defective_bar(datetime(2025, 11, 24, 9, 30, tzinfo=NoOffset()), 1, 1, 1, 1, 1, 1, 1)


def test_recent_sessions_come_from_the_calendar_not_the_response():
    from barstore.report import recent_sessions
    # Mon 1 Dec 2025, after the close: last five sessions skip Thanksgiving (27 Nov).
    now = datetime(2025, 12, 1, 17, 0, tzinfo=ET)
    assert recent_sessions(now, 5) == [date(2025, 11, d) for d in (24, 25, 26, 28)] + [date(2025, 12, 1)]
    # Tue 2 Dec before the open: today is not yet a session.
    assert recent_sessions(datetime(2025, 12, 2, 9, 0, tzinfo=ET), 1) == [date(2025, 12, 1)]


def test_report_shows_a_session_missing_at_the_window_edge():
    # Bars only for 24 Nov, window 24-25 Nov: 25 Nov must appear with 0 actual.
    rows = session_report(bars_for(date(2025, 11, 24), 78), date(2025, 11, 24), date(2025, 11, 25))
    assert [(r.session, r.actual) for r in rows] == [(date(2025, 11, 24), 78), (date(2025, 11, 25), 0)]


# --- Per-session problems (#7). Nothing is filled, dropped or repaired. ---

MON = date(2025, 11, 24)


def bar(h: int, m: int, o=1, hi=1, lo=1, c=1, v=100, day=MON) -> Bar:
    return defective_bar(datetime(day.year, day.month, day.day, h, m, tzinfo=ET), o, hi, lo, c, v, 1, 1)  # the tests here feed it defects


def test_one_bar_removed_reports_exactly_that_bar_time_missing():
    bars = bars_for(MON, 78)
    del bars[40]  # 09:30 + 40 * 5 min = 12:50
    [row] = session_report(bars, MON, MON)
    assert row.missing == (datetime(2025, 11, 24, 12, 50, tzinfo=ET),)


def test_duplicate_bar_reported_once_and_both_kept_in_the_count():
    bars = bars_for(MON, 78) + [bar(10, 0)]
    [row] = session_report(bars, MON, MON)
    assert row.duplicates == (datetime(2025, 11, 24, 10, 0, tzinfo=ET),)
    assert (row.actual, row.missing) == (79, ())


@pytest.mark.parametrize("o, hi, lo, c", [
    (10, 9, 8, 8.5),     # high below open
    (8.5, 9, 8, 10),     # high below close
    (9, 8, 8.5, 8.5),    # high below low
    (8, 10, 9, 9.5),     # low above open
    (9.5, 10, 9, 8),     # low above close
    (None, 10, 8, 9),    # a missing price cannot be checked, so it is listed
])
def test_ohlc_inconsistent_bar_reported(o, hi, lo, c):
    bars = bars_for(MON, 78)
    bars[6] = bar(10, 0, o, hi, lo, c)
    [row] = session_report(bars, MON, MON)
    assert row.bad_ohlc == (datetime(2025, 11, 24, 10, 0, tzinfo=ET),)


def test_consistent_ohlc_not_reported():
    bars = bars_for(MON, 78)
    bars[6] = bar(10, 0, 9, 10, 8, 9)
    [row] = session_report(bars, MON, MON)
    assert row.bad_ohlc == ()


@pytest.mark.parametrize("v", [0, None])
def test_zero_or_missing_volume_bar_reported(v):
    bars = bars_for(MON, 78)
    bars[6] = bar(10, 0, v=v)
    [row] = session_report(bars, MON, MON)
    assert row.zero_volume == (datetime(2025, 11, 24, 10, 0, tzinfo=ET),)


@pytest.mark.parametrize("day, n", [(MON, 78), (date(2025, 11, 28), 42)])  # full day, early close
def test_clean_session_reports_no_problems(day, n):
    [row] = session_report(bars_for(day, n), day, day)
    assert not row.problems
    assert (row.missing, row.duplicates, row.bad_ohlc, row.zero_volume) == ((), (), (), ())


def test_early_close_bars_after_13_00_are_not_expected():
    # 28 Nov 2025 closes 13:00; its last expected bar starts 12:55.
    bars = bars_for(date(2025, 11, 28), 41)
    [row] = session_report(bars, date(2025, 11, 28), date(2025, 11, 28))
    assert row.missing == (datetime(2025, 11, 28, 12, 55, tzinfo=ET),)


def test_producing_the_report_leaves_stored_data_unchanged(tmp_path):
    from decimal import Decimal as D
    from barstore.download import load_bars, save_bars
    one = D("1")
    bars = [bar(9 + (30 + 5 * i) // 60, (30 + 5 * i) % 60, one, one, one, one, D("100")) for i in range(78)]
    bars[3] = bar(9, 45, one, one, one, one, D("0"))  # zero volume
    bars.append(bar(10, 0, one, one, one, one, D("100")))  # duplicate
    store = tmp_path / "AAPL_5min.parquet"
    save_bars(store, bars)
    before = store.read_bytes()
    loaded = load_bars(store)
    snapshot = list(loaded)
    [row] = session_report(loaded, MON, MON)
    assert (row.duplicates, row.zero_volume) == ((datetime(2025, 11, 24, 10, 0, tzinfo=ET),),
                                                 (datetime(2025, 11, 24, 9, 45, tzinfo=ET),))
    assert loaded == snapshot
    assert store.read_bytes() == before


def test_recorded_real_aapl_response_has_five_clean_sessions():
    from pathlib import Path
    from barstore.download import FixtureSource
    bars = FixtureSource(Path(__file__).parent / "fixtures" / "aapl_5min_real.json").fetch_bars("AAPL", "5 D", "5 mins")
    rows = session_report(bars, date(2026, 11, 30), date(2026, 12, 4))
    assert [(r.session.day, r.actual, r.problems) for r in rows] == [(d, 78, False) for d in (30, 1, 2, 3, 4)]


def test_printout_lists_each_problem_with_its_bar_time(capsys):
    from barstore.fetch import print_report
    bars = bars_for(MON, 78)
    del bars[40]
    bars[6] = bar(10, 0, v=0)
    print_report("AAPL", bars, datetime(2025, 11, 24, 17, 0, tzinfo=ET), sessions=1)
    assert "| 2025-11-24 | 78 | 77 | count mismatch; missing 12:50; zero volume 10:00 |" in capsys.readouterr().out


def test_open_session_expects_only_bars_that_have_ended():
    # At 10:00 ET the bars 09:30..09:55 (6) have ended; 10:00 onward is not yet due.
    now = datetime(2025, 11, 24, 10, 0, tzinfo=ET)
    [row] = session_report(bars_for(MON, 6), MON, MON, now=now)
    assert (row.expected, row.actual, row.missing, row.in_progress, row.problems) == (6, 6, (), True, False)


def test_open_session_still_reports_a_missing_ended_bar():
    now = datetime(2025, 11, 24, 10, 2, tzinfo=ET)
    bars = bars_for(MON, 6)
    del bars[2]  # 09:40
    [row] = session_report(bars, MON, MON, now=now)
    assert row.missing == (datetime(2025, 11, 24, 9, 40, tzinfo=ET),)


def test_forming_bar_is_listed_separately_not_counted_as_a_mismatch():
    now = datetime(2025, 11, 24, 10, 2, tzinfo=ET)
    [row] = session_report(bars_for(MON, 7), MON, MON, now=now)  # 09:30..09:55 ended, 10:00 forming
    assert (row.expected, row.actual, row.forming, row.problems) == (
        6, 6, (datetime(2025, 11, 24, 10, 0, tzinfo=ET),), False)


def test_request_straddling_the_close_is_not_a_mismatch():
    # As-of time taken before the request (15:59:59); IBKR answered after 16:00 with all 78 bars.
    now = datetime(2025, 11, 24, 15, 59, 59, tzinfo=ET)
    [row] = session_report(bars_for(MON, 78), MON, MON, now=now)
    assert (row.expected, row.actual, len(row.forming), row.in_progress, row.problems) == (77, 77, 1, True, False)


def test_session_not_yet_open_is_not_in_progress():
    now = datetime(2025, 11, 24, 9, 0, tzinfo=ET)
    rows = session_report([], MON, date(2025, 11, 25), now=now)
    assert [(r.session.day, r.expected, r.in_progress) for r in rows] == [(24, 0, False), (25, 0, False)]


def test_bar_outside_the_schedule_is_flagged_not_treated_as_forming():
    # 28 Nov 2025 closes 13:00; a 13:00 bar has no NYSE slot.
    fri = date(2025, 11, 28)
    now = datetime(2025, 11, 28, 13, 1, tzinfo=ET)
    [row] = session_report(bars_for(fri, 43), fri, fri, now=now)
    assert (row.unexpected, row.forming, row.problems) == ((datetime(2025, 11, 28, 13, 0, tzinfo=ET),), (), True)


def test_off_grid_bar_is_flagged():
    bars = bars_for(MON, 78) + [make_bar(datetime(2025, 11, 24, 10, 2, tzinfo=ET), 1, 1, 1, 1, 100, 1, 1)]
    [row] = session_report(bars, MON, MON)
    assert row.unexpected == (datetime(2025, 11, 24, 10, 2, tzinfo=ET),)


def test_last_closed_session_skips_an_open_session_and_the_weekend():
    from barstore.report import last_closed_session
    # Fri 4 Dec 2026 15:59 ET: still open, so Thursday; Saturday: Friday.
    assert last_closed_session(datetime(2026, 12, 4, 15, 59, tzinfo=ET)) == date(2026, 12, 3)
    assert last_closed_session(datetime(2026, 12, 5, 12, 0, tzinfo=ET)) == date(2026, 12, 4)
