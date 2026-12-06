"""Pool backfill: skips complete stocks, isolates a failing stock, resumes on rerun."""

from datetime import date, datetime
from pathlib import Path

import pytest

from barstore.download import FixtureSource, load_bars
from pool import backfill as pb
from pool.backfill import StockSummary, backfill_pool, load_pool

REAL = Path(__file__).parent / "fixtures" / "aapl_5min_real.json"
START, END = date(2026, 11, 30), date(2026, 12, 4)
NOW = datetime.fromisoformat("2026-12-05T12:00:00-05:00")


class Source(FixtureSource):
    def __init__(self, fail=()):
        super().__init__(REAL)
        self.fail, self.calls = set(fail), []

    def fetch_bars(self, symbol, duration, bar_size, end=None):
        self.calls.append(symbol)
        if symbol in self.fail:
            raise RuntimeError("boom")
        return super().fetch_bars(symbol, duration, bar_size, end)


def run(tmp_path, src, symbols):
    return backfill_pool(src, symbols, START, END, NOW, store_for=lambda s: tmp_path / f"{s}.parquet",
                         sleep=lambda s: None, clock=lambda: 0.0)


def test_committed_pool_is_ten_symbols_over_the_aapl_period():
    symbols, start, end = load_pool()
    assert len(symbols) == 10 and "AAPL" in symbols
    assert (start, end) == (date(2024, 12, 4), date(2026, 12, 4))


def test_complete_stock_is_skipped_and_others_fetched(tmp_path):
    run(tmp_path, Source(), ["AAA"])
    src = Source()
    out = run(tmp_path, src, ["AAA", "BBB"])
    assert set(src.calls) == {"BBB"}  # AAA is complete: no request
    assert [(s.symbol, s.sessions, s.bars, s.error) for s in out] == [("AAA", 5, 390, None), ("BBB", 5, 390, None)]


def test_failure_on_one_stock_is_reported_and_others_still_run_then_rerun_resumes(tmp_path, capsys):
    out = run(tmp_path, Source(fail={"BBB"}), ["AAA", "BBB", "CCC"])
    assert [s.error is None for s in out] == [True, False, True]
    assert "boom" in out[1].error and "FAILED" in out[1].line()
    assert len(load_bars(tmp_path / "AAA.parquet")) == 390 and len(load_bars(tmp_path / "CCC.parquet")) == 390
    assert "FAILED" in capsys.readouterr().out

    src = Source()
    out = run(tmp_path, src, ["AAA", "BBB", "CCC"])
    assert src.calls == ["BBB"] and all(s.error is None for s in out)


def test_gappy_stock_is_called_out_over_five_percent():
    ok = StockSummary("A", sessions=100, problem_sessions=5)
    bad = StockSummary("B", sessions=100, problem_sessions=6)
    assert not ok.flagged and bad.flagged and "6.0% of sessions" in bad.line()


def test_complete_stock_makes_no_contract_lookup(tmp_path):
    run(tmp_path, Source(), ["AAA"])
    src = Source()
    src.qualify = lambda symbol: pytest.fail("looked up a complete stock")
    run(tmp_path, src, ["AAA"])


def test_ibkr_errors_mark_the_stock_failed_without_raising(tmp_path):
    class Timeouts(Source):
        def fetch_bars(self, *a, **k):
            self.errors.append("timeout: reqHistoricalData got no answer")
            return []

    out = run(tmp_path, Timeouts(), ["AAA"])
    assert out[0].error and "timeout" in out[0].error


def test_pacing_holds_across_stock_boundary(tmp_path):
    t = [0.0]
    starts = []

    class Timed(Source):
        def fetch_bars(self, *a, **k):
            starts.append(t[0])
            return super().fetch_bars(*a, **k)

    def sleep(s):
        t[0] += s

    backfill_pool(Timed(), ["AAA", "BBB"], START, END, NOW, store_for=lambda s: tmp_path / f"{s}.parquet",
                  clock=lambda: t[0], sleep=sleep)
    assert len(starts) == 2 and starts[1] - starts[0] >= 10


def test_session_open_at_now_is_not_requested(tmp_path):
    src = Source()
    now = datetime.fromisoformat("2026-12-04T12:00:00-05:00")  # 4 Dec still trading
    out = backfill_pool(src, ["AAA"], START, END, now, store_for=lambda s: tmp_path / f"{s}.parquet",
                        sleep=lambda s: None, clock=lambda: 0.0)
    assert out[0].sessions == 4 and date(2026, 12, 4) not in {b.date.date() for b in load_bars(tmp_path / "AAA.parquet")}


def test_failure_after_partial_save_still_reports_stored_coverage(tmp_path):
    class Dies(Source):
        def fetch_bars(self, symbol, *a, **k):
            if self.calls:
                raise RuntimeError("late boom")
            return super().fetch_bars(symbol, *a, **k) or []

    # chunk=1: first request stores 1 session (a 5-day-fixture window), second raises
    out = backfill_pool(Dies(), ["AAA"], START, END, NOW, store_for=lambda s: tmp_path / f"{s}.parquet",
                        sleep=lambda s: None, clock=lambda: 0.0, chunk=1)
    assert out[0].error and out[0].sessions == 5 and out[0].bars >= 78
    assert out[0].stored_sessions == 1  # five scheduled, one actually stored
    assert "stored 1 of 5 sessions" in out[0].line()


def test_failed_stock_over_five_percent_is_still_flagged():
    s = StockSummary("S", sessions=100, stored_sessions=50, problem_sessions=50, error="timeout")
    assert "FAILED" in s.line() and "50.0% of sessions affected" in s.line()


def test_unreadable_store_after_success_fails_the_stock(tmp_path, monkeypatch):
    run(tmp_path, Source(), ["AAA"])
    monkeypatch.setattr(pb, "load_bars", lambda store: (_ for _ in ()).throw(OSError("corrupt")))
    out = run(tmp_path, Source(), ["AAA"])
    assert out[0].error and "coverage unverified" in out[0].error and "corrupt" in out[0].error


def test_bars_excluded_before_a_later_failure_are_still_reported(tmp_path, capsys):
    class Extra(Source):
        def fetch_bars(self, symbol, *a, **k):
            if self.calls:
                raise RuntimeError("late boom")
            bars = super().fetch_bars(symbol, *a, **k)
            self.calls.append(symbol)
            return bars

    # first response holds bars for more sessions than requested: those are excluded, then the next request dies
    backfill_pool(Extra(), ["AAA"], START, END, NOW, store_for=lambda s: tmp_path / f"{s}.parquet",
                  sleep=lambda s: None, clock=lambda: 0.0, chunk=1)
    assert "returned bars outside the requested sessions (not stored)" in capsys.readouterr().out


def test_main_takes_no_pool_override():
    with pytest.raises(SystemExit):
        pb.main(["--pool", "x.json"])


def test_main_runs_every_symbol_of_the_committed_pool(tmp_path, monkeypatch):
    src = Source()
    src.close = lambda: None
    monkeypatch.setattr(pb.ib_source, "IBSource", lambda *a, **k: src)
    monkeypatch.setattr(pb.time, "sleep", lambda s: None)
    monkeypatch.setattr(pb, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: NOW)}))
    monkeypatch.setattr(pb, "load_pool", lambda p=None, _o=pb.load_pool: (_o()[0], START, END))
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))
    pb.main([])
    symbols = load_pool()[0]
    assert sorted(set(src.calls)) == sorted(symbols)
    assert all((tmp_path / f"{s}_5min.parquet").exists() for s in symbols)


def test_main_exits_nonzero_when_a_stock_failed(tmp_path, monkeypatch):
    src = Source(fail={"AAPL"})
    src.close = lambda: None
    monkeypatch.setattr(pb.ib_source, "IBSource", lambda *a, **k: src)
    monkeypatch.setattr(pb.time, "sleep", lambda s: None)
    monkeypatch.setattr(pb, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: NOW)}))
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pb, "load_pool", lambda p=None: (["AAPL"], START, END))
    with pytest.raises(SystemExit) as e:
        pb.main([])
    assert e.value.code == 1


def test_sessions_before_first_trading_date_are_not_requested_but_stay_gaps(tmp_path):
    class Spy(Source):
        def fetch_bars(self, symbol, duration, bar_size, end=None):
            self.ends = getattr(self, "ends", []) + [end]
            return super().fetch_bars(symbol, duration, bar_size, end)

    src = Spy()
    first = date(2026, 12, 4)  # the fixture's sessions are 11/30..12/4; only the last "exists"
    out = backfill_pool(src, ["AAA"], START, END, NOW, first_dates={"AAA": first},
                        store_for=lambda s: tmp_path / f"{s}.parquet", sleep=lambda s: None, clock=lambda: 0.0)
    assert len(src.ends) == 1 and src.ends[0].date() == first  # one request, for the first session only
    assert out[0].sessions == 5 and out[0].problem_sessions >= 4 and out[0].error is None  # earlier ones stay gaps


def test_cli_skips_sndk_pre_listing_sessions_and_still_fails_on_listed_date_errors(tmp_path, monkeypatch, capsys):
    from barstore import ib_source

    class Broker(Source):
        port = 4002

        def __init__(self):
            super().__init__()
            self.ends = []

        def accounts(self):
            return ["DU1"]

        def close(self):
            pass

        def fetch_bars(self, symbol, duration, bar_size, end=None):
            self.ends.append(end.date())
            if end.date() < date(2025, 2, 13):
                pytest.fail("requested a pre-listing session")
            self.errors.append("timeout: listed date")
            return []

    broker = Broker()
    monkeypatch.setattr(ib_source, "IBSource", lambda *a: broker)
    monkeypatch.setattr(pb, "load_pool", lambda: (["SNDK"], date(2025, 2, 10), date(2025, 2, 14)))
    monkeypatch.setattr(pb, "default_store", lambda s: tmp_path / f"{s}.parquet")
    monkeypatch.setattr(pb, "backfill_pool", lambda *a, **k: _real(*a, **{**k, "store_for": lambda s: tmp_path / f"{s}.parquet", "sleep": lambda s: None, "clock": lambda: 0.0}))
    with pytest.raises(SystemExit) as e:
        pb.main([])
    assert e.value.code == 1 and min(broker.ends) >= date(2025, 2, 13)
    assert "SNDK: FAILED" in capsys.readouterr().out


_real = pb.backfill_pool
