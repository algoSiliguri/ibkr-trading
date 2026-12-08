"""Signals: hand-worked sessions in, signals / skipped days / gaps out.

Every session below uses an opening range of high 101, low 99 (width 2, midpoint 100),
so the 10% retest tolerance is 0.20: a long retest needs low <= 101.20, a short one high >= 98.80.
Slots not given explicitly are a quiet bar at 100 (inside the range).
"""

import copy
from datetime import date, datetime
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from barstore.bars import Bar
from tests.invariants.bar_builder import defective_bar, make_bar
from research.signals import find_signals
from tests.test_trades import LATEST

ET = ZoneInfo("America/New_York")
DAY = date(2025, 11, 24)  # a full NYSE session
OR = {"09:30": ("100", "101", "99.5", "100"), "09:35": ("100", "100.5", "99", "100"),
      "09:40": ("100", "100.8", "99.6", "100")}


def at(day: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ET)


def session(given: dict, day: date = DAY, omit: tuple = (), quiet=("100", "100", "100", "100"),
            defective: tuple = ()) -> list[Bar]:
    """78 five-minute bars 09:30-15:55; `given` overrides OHLC by start time; `omit` leaves slots out."""
    bars = []
    for i in range(78):
        t = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET) + i * (at(day, "09:35") - at(day, "09:30"))
        key = f"{t:%H:%M}"
        if key in omit:
            continue
        ohlc = {**OR, **given}.get(key, quiet)
        o, h, l, c = (None if v is None else D(v) for v in ohlc)
        build = defective_bar if key in defective or None in (o, h, l, c) else make_bar  # only the named slots may be defective
        bars.append(build(t, o, h, l, c))
    return bars


def sig(scan, direction):
    return [(s.session, s.breakout.strftime("%H:%M"), s.retest.strftime("%H:%M"))
            for s in scan.signals if s.direction == direction]


def test_long_signal():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),   # breakout: close 101.5 > 101
                                 "09:50": ("101.5", "101.7", "101.1", "101.4")}))  # retest: low 101.1 <= 101.2
    assert sig(scan, "long") == [(DAY, "09:45", "09:50")]
    assert sig(scan, "short") == []


def test_short_signal():
    scan = find_signals(session({"09:45": ("99.2", "99.3", "98.4", "98.5"),    # breakout: close 98.5 < 99
                                 "09:50": ("98.5", "98.9", "98.3", "98.6")}))  # retest: high 98.9 >= 98.8
    assert sig(scan, "short") == [(DAY, "09:45", "09:50")]
    assert sig(scan, "long") == []


def test_long_and_short_on_one_day():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.7", "101.1", "101.4"),   # long retest
                                 "10:30": ("99.2", "99.3", "98.4", "98.5"),       # short breakout
                                 "10:35": ("98.5", "98.9", "98.3", "98.6")}))     # short retest
    assert sig(scan, "long") == [(DAY, "09:45", "09:50")]
    assert sig(scan, "short") == [(DAY, "10:30", "10:35")]


def test_close_exactly_at_range_high_is_not_a_breakout():
    scan = find_signals(session({"09:45": ("100.5", "101.3", "100.4", "101"),     # close == high 101: no breakout
                                 "09:50": ("101", "101.6", "101", "101.4"),       # so this is the breakout, not a retest
                                 "09:55": ("101.4", "101.4", "100", "100")}))     # back inside: failed
    # With >= the 09:45 bar would break out and 09:50 (low 101 <= 101.2, close 101.4) would confirm it.
    assert scan.ignored == () and scan.gaps == ()
    assert sig(scan, "long") == []


def test_retest_low_exactly_at_tolerance_counts():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.7", "101.2", "101.4")}))  # low 101.20 == 101 + 0.1*2
    assert sig(scan, "long") == [(DAY, "09:45", "09:50")]


def test_retest_low_just_outside_tolerance_does_not_count():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.7", "101.21", "101.4"),  # 101.21 > 101.20
                                 "09:55": ("101.4", "101.4", "100", "100")}))     # then back inside
    assert sig(scan, "long") == []


def test_wick_through_level_that_closes_beyond_counts():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.6", "100.5", "101.3")}))  # wick to 100.5, close 101.3
    assert sig(scan, "long") == [(DAY, "09:45", "09:50")]


def test_failed_breakout_ends_that_direction_for_the_day():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.5", "100.6", "100.8"),   # close 100.8 back inside
                                 "09:55": ("101.2", "101.6", "101.1", "101.4"),   # would be a retest
                                 "10:00": ("101.4", "101.7", "101.1", "101.5")}))
    assert scan.ignored == () and scan.gaps == ()
    assert sig(scan, "long") == []


NOT_NEAR = ("101.6", "101.9", "101.5", "101.8")  # above the level, low 101.5 > 101.2: neither retest nor failure
RETEST = ("101.8", "101.8", "101.1", "101.4")


def test_retest_on_bar_closing_at_1130_counts():
    scan = find_signals(session({"11:15": ("100.5", "101.6", "100.4", "101.5"),
                                 "11:20": NOT_NEAR, "11:25": RETEST}))
    assert sig(scan, "long") == [(DAY, "11:15", "11:25")]


def test_retest_on_bar_after_cut_off_does_not_count():
    scan = find_signals(session({"11:15": ("100.5", "101.6", "100.4", "101.5"),
                                 "11:20": NOT_NEAR, "11:25": NOT_NEAR, "11:30": RETEST}))
    assert sig(scan, "long") == []


def test_missing_opening_range_bar_is_a_reported_skipped_day():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.7", "101.1", "101.4")}, omit=("09:35",)))
    assert scan.signals == ()
    assert [(s.session, s.reason) for s in scan.skipped_days] == [(DAY, "opening range missing bar at 09:35")]


def test_zero_range_width_is_a_reported_skipped_day():
    flat = ("100", "100", "100", "100")
    scan = find_signals(session({"09:30": flat, "09:35": flat, "09:40": flat,
                                 "09:45": ("100", "100.6", "100", "100.5"),
                                 "09:50": ("100.5", "100.6", "100", "100.4")}))
    assert scan.signals == ()
    assert [(s.session, s.reason) for s in scan.skipped_days] == [(DAY, "zero range width (high = low = 100)")]


def test_missing_bar_between_breakout_and_retest_excludes_direction_day():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:55": ("101.5", "101.7", "101.1", "101.4")}, omit=("09:50",)))
    assert scan.signals == ()
    assert [(g.session, g.direction, f"{g.breakout:%H:%M}", f"{g.missing:%H:%M}", g.reason) for g in scan.gaps] == [
        (DAY, "long", "09:45", "09:50", "missing bar")]


def test_bar_with_no_ohlc_value_between_breakout_and_retest_excludes_direction_day():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.7", "101.1", None),
                                 "09:55": ("101.5", "101.7", "101.1", "101.4")}))
    assert scan.signals == ()
    assert [(g.direction, f"{g.missing:%H:%M}", g.reason) for g in scan.gaps] == [
        ("long", "09:50", "bar with no OHLC value")]


def test_bars_are_never_filled_dropped_or_changed():
    bars = session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                    "09:55": ("101.5", "101.7", "101.1", None)}, omit=("09:50", "14:00"))
    before = copy.deepcopy(bars)
    find_signals(bars)
    assert bars == before and len(bars) == 76


def test_command_prints_signals_skipped_days_and_gaps_from_the_store(tmp_path, capsys):
    from barstore.download import save_bars
    from research.backtest import main

    store = tmp_path / "AAPL_5min.parquet"
    day2 = date(2025, 11, 25)
    save_bars(store, session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                              "09:50": ("101.5", "101.7", "101.1", "101.4")})
              + session({}, day=day2, omit=("09:40",)) + LATEST, fetched_at=at(day2, "17:00"))
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "| 2025-11-24 | long | 101 | 99 | 09:45 | 09:50 |" in out
    assert "| 2025-11-25 | opening range missing bar at 09:40 |" in out
    assert "4 sessions, 1 signals (1 long, 0 short), 3 skipped days, 0 gaps" in out


def ignored(scan):
    return [(f"{t:%H:%M}", why) for t, why in scan.ignored]


def test_duplicate_bars_before_a_breakout_are_listed_not_silently_skipped():
    bars = session({"09:45": ("100.5", "101.6", "100.4", "101.5"), "09:50": ("101.5", "101.7", "101.1", "101.4")})
    bars.insert(3, bars[3])  # 09:45 twice
    scan = find_signals(bars)
    assert ignored(scan) == [("09:45", "2 bars for one slot")]


def test_bar_with_no_nyse_slot_is_listed():
    bars = session({}) + [make_bar(at(DAY, "09:46"), D(100), D(100), D(100), D(100), D(1), D(100), 1)]
    assert ignored(find_signals(bars)) == [("09:46", "no NYSE slot")]


def test_inconsistent_ohlc_cannot_confirm_a_retest():
    scan = find_signals(session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                 "09:50": ("101.5", "101.7", "101.6", "101.4")}, defective=("09:50",)))  # low 101.6 above close 101.4
    assert scan.signals == ()
    assert [(g.direction, f"{g.missing:%H:%M}", g.reason) for g in scan.gaps] == [
        ("long", "09:50", "bar with inconsistent OHLC")]


def test_bar_still_forming_when_stored_cannot_confirm_a_retest():
    bars = session({"09:45": ("100.5", "101.6", "100.4", "101.5"), "09:50": ("101.5", "101.7", "101.1", "101.4")})
    scan = find_signals(bars[:5], as_of=at(DAY, "09:52"))  # 09:30-09:50 stored at 09:52
    assert scan.signals == ()
    assert [(g.direction, f"{g.missing:%H:%M}", g.reason) for g in scan.gaps] == [
        ("long", "09:50", "bar still forming when stored")]


def test_command_lists_gaps_and_ignored_bars(tmp_path, capsys):
    from barstore.download import save_bars
    from research.backtest import main

    store = tmp_path / "AAPL_5min.parquet"
    bars = session({"09:45": ("100.5", "101.6", "100.4", "101.5")}, omit=("09:50",))
    save_bars(store, bars + [b for b in bars if b.date == at(DAY, "11:00")] + LATEST, fetched_at=at(DAY, "17:00"))  # 11:00 twice
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "| 2025-11-24 | long | 09:45 | 09:50 | missing bar |" in out
    assert "| 2025-11-24 | 11:00 | 2 bars for one slot |" in out


def test_command_judges_forming_bars_by_the_stored_fetch_time_not_file_mtime(tmp_path, capsys):
    from barstore.download import save_bars
    from research.backtest import main

    store = tmp_path / "AAPL_5min.parquet"
    bars = session({"09:45": ("100.5", "101.6", "100.4", "101.5"), "09:50": ("101.5", "101.7", "101.1", "101.4")})
    save_bars(store, bars[:5] + LATEST, fetched_at=at(DAY, "09:54"))  # request at 09:54; file written now (mtime years later)
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "0 signals" in out
    assert "| 2025-11-24 | long | 09:45 | 09:50 | bar still forming when stored |" in out


def test_command_refuses_a_store_without_a_fetch_time(tmp_path):
    import pytest

    from barstore.download import save_bars
    from research.backtest import main

    store = tmp_path / "AAPL_5min.parquet"
    save_bars(store, session({}))
    with pytest.raises(SystemExit, match="fetch time"):
        main(["--store", str(store), "--out-dir", str(tmp_path / "out")])


def test_command_reads_bars_and_fetch_time_from_one_snapshot(tmp_path, capsys, monkeypatch):
    import pyarrow.parquet as pq

    from barstore import download
    from barstore.download import save_bars
    from research.backtest import main

    store = tmp_path / "AAPL_5min.parquet"
    day2 = date(2025, 11, 25)
    save_bars(store, session({}) + LATEST, fetched_at=at(DAY, "17:00"))  # yesterday's store
    newer = tmp_path / "newer.parquet"
    save_bars(newer, LATEST + session({}) + session({"09:45": ("100.5", "101.6", "100.4", "101.5"),
                                            "09:50": ("101.5", "101.7", "101.1", "101.4")}, day=day2),
              fetched_at=at(day2, "17:00"))
    opens = []

    def replaced_after_first_open(read):
        def wrapper(*args, **kwargs):
            result = read(*args, **kwargs)
            if not opens:
                newer.replace(store)  # a fetch replaces the store between two reads
            opens.append(read)
            return result
        return wrapper

    monkeypatch.setattr(download.pq, "read_table", replaced_after_first_open(pq.read_table))
    monkeypatch.setattr(download.pq, "read_schema", replaced_after_first_open(pq.read_schema))
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "forming" not in out


def test_span_with_no_bars_reports_every_session_as_skipped():
    last = date(2025, 11, 25)  # Mon 24 and Tue 25 are both NYSE sessions
    scan = find_signals([], span=(DAY, last))
    assert scan.sessions == 2
    assert [s.session for s in scan.skipped_days] == [DAY, last]
    assert all("missing bar" in s.reason for s in scan.skipped_days)


def test_no_span_and_no_bars_is_an_empty_scan():
    scan = find_signals([])
    assert (scan.sessions, scan.signals, scan.skipped_days, scan.gaps) == (0, (), (), ())
