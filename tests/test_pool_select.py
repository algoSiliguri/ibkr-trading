"""Pool ranking: hand-worked example and missing-bar reporting."""

import json
import pytest
import pool.select as sel
from datetime import date
from decimal import Decimal as D

from pool.select import Daily, expected_sessions, rank, write_top, load_symbols

S = [date(2026, 1, 5), date(2026, 1, 6)]


def d(day, close, vol):
    return Daily(day, D(close), D(vol))


def test_ranks_four_stocks_by_average_close_times_volume():
    # AAA: (10*100 + 20*100)/2 = 1500; BBB: (5*1000 + 5*1000)/2 = 5000
    # CCC: (100*10 + 100*30)/2 = 2000; DDD: (1*1 + 1*1)/2 = 1
    daily = {
        "AAA": [d(S[0], "10", "100"), d(S[1], "20", "100")],
        "BBB": [d(S[0], "5", "1000"), d(S[1], "5", "1000")],
        "CCC": [d(S[0], "100", "10"), d(S[1], "100", "30")],
        "DDD": [d(S[0], "1", "1"), d(S[1], "1", "1")],
    }
    r = rank(daily, S)
    assert [x.symbol for x in r] == ["BBB", "CCC", "AAA", "DDD"]
    assert [x.avg_dollar_volume for x in r] == [D(5000), D(2000), D(1500), D(1)]


def test_missing_bars_are_reported_and_do_not_lower_the_rank(tmp_path):
    daily = {
        "FULL": [d(S[0], "10", "100"), d(S[1], "10", "100")],  # 1000
        "GAPPY": [d(S[0], "11", "100")],  # 1100 over the one bar it has; a zero-fill would give 550
    }
    r = rank(daily, S)
    assert [x.symbol for x in r] == ["GAPPY", "FULL"]
    gappy = r[0]
    assert gappy.missing == (S[1],) and gappy.sessions_with_bars == 1
    doc = write_top(r, S, 2, tmp_path / "t.json")
    assert doc["stocks_with_missing_bars"] == {"GAPPY": [str(S[1])]}
    assert json.loads((tmp_path / "t.json").read_text())["top10"][0]["missing_sessions"] == 1


def test_stock_with_no_bars_is_reported_last_not_dropped():
    r = rank({"NONE": [], "A": [d(S[0], "1", "1")]}, S)
    assert [x.symbol for x in r] == ["A", "NONE"] and r[1].missing == tuple(S)


def test_committed_list_names_source_and_date():
    head = (__import__("pathlib").Path("pool/sp100.csv").read_text().splitlines()[:2])
    assert "http" in head[0] and "as of 2026-09-21" in head[0] and "Published" in head[1]
    assert "AAPL" in load_symbols() and len(load_symbols()) == 101


class FakeSource:
    def __init__(self, n=12, errors=()):
        self.n, self.errors = n, list(errors)

    def fetch_daily(self, symbol, start, end):
        i = int(symbol[1:]) if symbol[1:].isdigit() else 0
        return [Daily(s, D(1), D(i + 1)) for s in expected_sessions()]

    def close(self):
        pass


def test_main_writes_exactly_the_ten_highest(tmp_path, monkeypatch):
    syms = [f"S{i}" for i in range(12)]
    monkeypatch.setattr(sel, "load_symbols", lambda: syms)
    out = tmp_path / "top10.json"
    sel.main([], source=FakeSource(), out=out)
    assert [r["symbol"] for r in json.loads(out.read_text())["top10"]] == [f"S{i}" for i in range(11, 1, -1)]


def test_failed_request_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(sel, "load_symbols", lambda: [f"S{i}" for i in range(12)])
    out = tmp_path / "top10.json"
    with pytest.raises(SystemExit, match="FAILED"):
        sel.main([], source=FakeSource(errors=["timeout"]), out=out)
    assert not out.exists()


def test_duplicate_daily_bars_are_reported_not_collapsed():
    with pytest.raises(SystemExit, match="duplicate.*2026-01-05"):
        rank({"A": [d(S[0], "1", "1"), d(S[0], "2", "1")]}, S)
