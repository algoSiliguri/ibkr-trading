"""Pool backfill: skips complete stocks, isolates a failing stock, resumes on rerun."""

from datetime import date, datetime
from pathlib import Path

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
                         sleep=lambda s: None)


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


def test_main_exits_nonzero_when_a_stock_failed(tmp_path, monkeypatch):
    src = Source(fail={"AAPL"})
    src.close = lambda: None
    monkeypatch.setattr(pb.ib_source, "IBSource", lambda *a, **k: src)
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pb, "load_pool", lambda p=None: (["AAPL"], START, END))
    import pytest
    with pytest.raises(SystemExit) as e:
        pb.main([])
    assert e.value.code == 1
