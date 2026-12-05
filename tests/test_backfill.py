"""Backfill seam: paced requests, resume from the store, driven by the fixture adapter."""

from datetime import date
from pathlib import Path

import pytest

from barstore.backfill import backfill
from barstore.download import FixtureSource, load_bars, save_bars

# Recorded from paper IB Gateway on 2026-12-05: 30 Nov - 4 Dec 2026, 78 bars each.
REAL = Path(__file__).parent / "fixtures" / "aapl_5min_real.json"
START, END = date(2026, 11, 30), date(2026, 12, 4)


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        assert s >= 0
        self.t += s


class Recorder(FixtureSource):
    """Records when each request is made and what it asked for."""

    def __init__(self, clock, request_takes=0.0):
        super().__init__(REAL)
        self.clock, self.request_takes, self.calls = clock, request_takes, []

    def qualify(self, symbol):
        self.qualified = getattr(self, "qualified", 0) + 1
        self.clock.t += 0.5  # contract lookup takes time before the first historical request

    def fetch_bars(self, symbol, duration, bar_size, end=None):
        self.calls.append((self.clock.now(), duration, end))
        self.clock.t += self.request_takes
        return super().fetch_bars(symbol, duration, bar_size, end)


@pytest.mark.parametrize("request_takes", [0.0, 3.0, 12.0])
def test_requests_start_at_least_10_seconds_apart(tmp_path, request_takes):
    clock = FakeClock()
    src = Recorder(clock, request_takes)
    backfill(src, "AAPL", tmp_path / "s.parquet", START, END, chunk=1, clock=clock.now, sleep=clock.sleep)
    starts = [t for t, _, _ in src.calls]
    assert len(starts) == 5 and src.qualified == 1  # contract looked up once, before the paced requests
    assert all(b - a >= 10 for a, b in zip(starts, starts[1:]))
    # Waits only as long as needed: no gap beyond 10 s or the request's own duration.
    assert all(b - a == max(10, request_takes) for a, b in zip(starts, starts[1:]))


def test_rerun_fetches_only_sessions_not_yet_stored(tmp_path):
    store = tmp_path / "s.parquet"
    all_bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    save_bars(store, all_bars[:156], "AAPL")  # 30 Nov and 1 Dec already stored
    clock = FakeClock()
    src = Recorder(clock)
    result = backfill(src, "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)
    # One request for the three missing sessions, ending at the 4 Dec close (16:00 ET = 21:00 UTC).
    assert [(d, e.isoformat()) for _, d, e in src.calls] == [("3 D", "2026-12-04T21:00:00+00:00")]
    assert result.fetched == [date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)]
    assert load_bars(store) == all_bars

    again = Recorder(clock)
    result = backfill(again, "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)
    assert again.calls == [] and result.fetched == []
    assert load_bars(store) == all_bars


def test_empty_chunk_is_reported_and_other_chunks_still_stored(tmp_path):
    clock = FakeClock()

    class Flaky(Recorder):
        def fetch_bars(self, symbol, duration, bar_size, end=None):
            bars = super().fetch_bars(symbol, duration, bar_size, end)
            if end.day == 1:
                self.errors.append("162: Historical Market Data Service error message: HMDS query returned no data")
                return []
            return bars

    store = tmp_path / "s.parquet"
    result = backfill(Flaky(clock), "AAPL", store, START, END, chunk=1, clock=clock.now, sleep=clock.sleep)
    assert result.empty == [date(2026, 12, 1)]
    assert result.errors == ["162: Historical Market Data Service error message: HMDS query returned no data"]
    stored_days = sorted({b.date.date() for b in load_bars(store)})
    assert date(2026, 12, 1) not in stored_days and len(load_bars(store)) == 4 * 78


def test_non_paper_account_refused_before_any_request(tmp_path):
    clock = FakeClock()
    src = Recorder(clock)
    src._accounts = ["U1234567"]
    with pytest.raises(SystemExit, match="REFUSED"):
        backfill(src, "AAPL", tmp_path / "s.parquet", START, END, clock=clock.now, sleep=clock.sleep)
    assert src.calls == []


def test_backfill_summary_counts_sessions_problems_and_errors(tmp_path, capsys):
    from datetime import datetime, timezone
    from barstore.backfill import BackfillResult
    from barstore.fetch import print_backfill_report
    bars = [b for b in FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins") if b.date.day != 2]  # 2 Dec lost
    result = BackfillResult(fetched=[date(2026, 12, 2)], empty=[date(2026, 12, 2)], errors=["162: no data"], requests=1)
    print_backfill_report("AAPL", bars, START, END, datetime(2026, 12, 5, 12, tzinfo=timezone.utc), result)
    out = capsys.readouterr().out
    assert "5 sessions, 1 with problems, 1 requests, 1 IBKR errors, 0 IBKR warnings" in out
    assert "| 2026-12-02 | 78 | 0 | count mismatch; missing 09:30" in out
    assert "2026-12-03" not in out  # clean sessions are counted, not listed
    assert "162: no data" in out


def test_store_for_another_symbol_unlabelled_or_with_an_unfinished_snapshot_is_refused_before_any_request(tmp_path):
    from barstore.download import download
    bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    partial = tmp_path / "partial.json"  # 30 Nov complete, 1 Dec cut off: a 5-day fetch during market hours
    import json
    partial.write_text(json.dumps(json.loads(REAL.read_text())[:78 + 40]))
    another, unlabelled, unfinished = tmp_path / "m.parquet", tmp_path / "u.parquet", tmp_path / "AAPL_5min.parquet"
    save_bars(another, bars[:78], "MSFT")
    save_bars(unlabelled, bars[:78])  # no ticker: can't tell whose bars these are
    download(FixtureSource(partial), "AAPL", unfinished)
    for store in (another, unlabelled, unfinished):
        before = store.read_bytes()
        clock = FakeClock()
        src = Recorder(clock)
        with pytest.raises(SystemExit, match="REFUSED"):
            backfill(src, "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)
        assert src.calls == [] and store.read_bytes() == before


def test_complete_five_day_snapshot_is_resumed_and_becomes_a_backfill_store(tmp_path):
    import json
    from barstore.download import download, store_symbol
    store = tmp_path / "AAPL_5min.parquet"
    two = tmp_path / "two.json"  # a 5-day fetch taken after the close: 30 Nov and 1 Dec, complete
    two.write_text(json.dumps(json.loads(REAL.read_text())[:156]))
    download(FixtureSource(two), "AAPL", store)
    clock = FakeClock()
    src = Recorder(clock)
    result = backfill(src, "AAPL", store, START, END, chunk=1, clock=clock.now, sleep=clock.sleep)
    assert result.fetched == [date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)]
    assert load_bars(store) == FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins") and store_symbol(store) == "AAPL"


def test_lock_never_truncates_a_file_at_the_lock_path(tmp_path):
    store = tmp_path / "s.parquet"
    lock = tmp_path / "s.parquet.lock"
    lock.write_bytes(b"someone's bars")
    clock = FakeClock()
    backfill(Recorder(clock), "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)
    assert lock.read_bytes() == b"someone's bars"


def test_range_before_the_calendar_starts_is_refused_before_any_request(tmp_path):
    clock = FakeClock()
    src = Recorder(clock)
    with pytest.raises(SystemExit, match="REFUSED"):
        backfill(src, "AAPL", tmp_path / "s.parquet", date(1990, 1, 2), END, clock=clock.now, sleep=clock.sleep)
    assert src.calls == []


def test_failed_write_leaves_previous_store_readable(tmp_path, monkeypatch):
    import pyarrow.parquet as pq
    store = tmp_path / "s.parquet"
    bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    save_bars(store, bars[:78], "AAPL")

    def boom(table, where, *a, **k):
        Path(where).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(pq, "write_table", boom)
    with pytest.raises(OSError):
        save_bars(store, bars, "AAPL")
    monkeypatch.undo()
    assert load_bars(store) == bars[:78]


def test_ibkr_warnings_are_counted_apart_from_errors(tmp_path, capsys):
    from datetime import datetime, timezone
    from barstore.backfill import BackfillResult
    from barstore.fetch import print_backfill_report
    bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    result = BackfillResult(fetched=[START], warnings=["2188: delayed"], requests=1)
    print_backfill_report("AAPL", bars, START, END, datetime(2026, 12, 5, 12, tzinfo=timezone.utc), result)
    out = capsys.readouterr().out
    assert "0 IBKR errors, 1 IBKR warnings" in out and "IBKR warning: 2188: delayed" in out


def test_second_backfill_on_the_same_store_is_refused_while_one_runs(tmp_path):
    from barstore.backfill import store_lock
    store = tmp_path / "s.parquet"
    clock = FakeClock()
    src = Recorder(clock)
    with store_lock(store):
        with pytest.raises(SystemExit, match="REFUSED"):
            backfill(src, "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)
    assert src.calls == []
    backfill(src, "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)  # lock released
    assert len(load_bars(store)) == 390


def test_write_never_touches_an_unrelated_sibling_file(tmp_path):
    store = tmp_path / "s.parquet"
    sibling = tmp_path / "s.parquet.tmp"
    sibling.write_bytes(b"someone else's file")
    save_bars(store, FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")[:78], "AAPL")
    assert sibling.read_bytes() == b"someone else's file"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["s.parquet", "s.parquet.tmp"]


def test_backfilled_store_records_its_fetch_time_so_the_backtest_can_read_it(tmp_path):
    """The backtest refuses a store without a fetch time; a backfill stores only closed sessions, so its start is it."""
    from datetime import datetime, timezone

    from barstore.download import load_store

    store = tmp_path / "s.parquet"
    clock = FakeClock()
    started = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    backfill(Recorder(clock), "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep, fetched_at=started)
    bars, fetched_at = load_store(store)
    assert fetched_at == started
    assert all(b.date < fetched_at for b in bars)


def test_complete_store_from_older_code_gets_a_fetch_time_without_any_request(tmp_path):
    from datetime import datetime, timezone

    from barstore.download import load_store

    store = tmp_path / "s.parquet"
    all_bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    save_bars(store, all_bars, "AAPL")  # every session present, written before fetch times existed
    clock = FakeClock()
    src = Recorder(clock)
    started = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    backfill(src, "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep, fetched_at=started)
    assert src.calls == []
    assert load_store(store) == (all_bars, started)


def test_existing_fetch_time_is_kept_when_nothing_new_is_stored(tmp_path):
    from datetime import datetime, timezone

    from barstore.download import load_store

    store = tmp_path / "s.parquet"
    all_bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    first = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    save_bars(store, all_bars, "AAPL", fetched_at=first)
    clock = FakeClock()
    backfill(Recorder(clock), "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep,
             fetched_at=datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc))
    assert load_store(store)[1] == first


@pytest.mark.parametrize("fetched_at", [
    "2026-12-04T20:57:00+00:00",  # 15:57 ET: all 78 bars present, the 15:55 bar still forming
    None,  # snapshot written before fetch times existed: whether its last bar had ended is unknown
])
def test_snapshot_whose_last_bar_had_not_ended_at_its_fetch_time_is_refused(tmp_path, fetched_at):
    from datetime import datetime

    from barstore.download import download, load_store

    store = tmp_path / "s.parquet"
    all_bars = FixtureSource(REAL).fetch_bars("AAPL", "5 D", "5 mins")
    if fetched_at is None:
        save_bars(store, all_bars, "AAPL", snapshot=True)
    else:
        download(FixtureSource(REAL), "AAPL", store, fetched_at=datetime.fromisoformat(fetched_at))
    before = load_store(store)
    clock = FakeClock()
    src = Recorder(clock)
    with pytest.raises(SystemExit, match="REFUSED"):
        backfill(src, "AAPL", store, date(2026, 11, 23), END, clock=clock.now, sleep=clock.sleep)
    assert src.calls == [] and load_store(store) == before


def test_snapshot_fetched_after_its_last_bar_ended_is_resumed(tmp_path):
    from datetime import datetime

    from barstore.download import download

    store = tmp_path / "s.parquet"
    download(FixtureSource(REAL), "AAPL", store, fetched_at=datetime.fromisoformat("2026-12-04T21:00:00+00:00"))
    clock = FakeClock()
    backfill(Recorder(clock), "AAPL", store, START, END, clock=clock.now, sleep=clock.sleep)
    assert len(load_bars(store)) == 390
