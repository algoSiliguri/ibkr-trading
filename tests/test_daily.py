"""Daily bars: stored as returned, only missing ranges requested, gaps reported, unservable symbols listed (#93)."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from barstore import daily
from barstore.daily import DailyBar, fetch_series, load_daily, to_request
from barstore.daily_run import (SymbolRun, coverage_by_symbol, fetch_all, mark_unservable, report_text,
                                request_range)

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def bar(d, c="10"):
    return DailyBar(d, Decimal(c), Decimal(c), Decimal(c), Decimal(c), Decimal("100"))


class Src:
    port = 4002

    def __init__(self, days=(), errors_for=()):
        self.errors, self.calls, self.days, self.errors_for = [], [], list(days), errors_for

    def accounts(self):
        return ["DU1"]

    def qualify(self, symbol):
        pass

    def fetch_daily_bars(self, symbol, what, start, end):
        self.calls.append((symbol, what, start, end))
        if symbol in self.errors_for:
            self.errors.append("200: No security definition has been found")
            return []
        return [bar(d) for d in self.days if start <= d <= end]


@pytest.fixture(autouse=True)
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))


def test_store_round_trip_keeps_decimals_and_aware_session_open():
    store = daily.daily_store("AAA", "TRADES")
    daily.save_daily(store, "AAA", "TRADES", [bar(date(2024, 1, 2), "187.1234")], (date(2024, 1, 1), date(2024, 1, 5)), NOW)
    bars, covered = load_daily(store)
    assert bars == [bar(date(2024, 1, 2), "187.1234")]
    assert covered == (date(2024, 1, 1), date(2024, 1, 5))
    import pyarrow.parquet as pq
    row = pq.read_table(store).to_pylist()[0]
    assert row["opened_at"].utcoffset() is not None and row["opened_at"].hour == 14  # 09:30 EST = 14:30 UTC


def test_both_series_have_their_own_store():
    assert daily.daily_store("AAA", "TRADES") != daily.daily_store("AAA", "ADJUSTED_LAST")


def test_rerun_with_nothing_new_makes_no_request():
    src = Src([date(2024, 1, 2), date(2024, 1, 3)])
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    n = len(src.calls)
    r = fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert (n, r.requests, len(src.calls)) == (1, 0, 1)


def test_rerun_requests_only_the_new_tail_and_keeps_old_bars():
    src = Src([date(2024, 1, 2), date(2024, 1, 8)])
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 9), NOW, sleep=lambda s: None)
    assert src.calls[1][2:] == (date(2024, 1, 5), date(2024, 1, 9))
    assert [b.session for b in load_daily(daily.daily_store("AAA", "TRADES"))[0]] == [date(2024, 1, 2), date(2024, 1, 8)]


def test_gap_inside_covered_range_is_not_filled_or_refetched():
    src = Src([date(2024, 1, 2), date(2024, 1, 4)])  # Jan 3 absent
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    bars, _ = load_daily(daily.daily_store("AAA", "TRADES"))
    assert [b.session for b in bars] == [date(2024, 1, 2), date(2024, 1, 4)]
    assert fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW).requests == 0


def test_bars_outside_requested_range_are_not_stored():
    src = Src([date(2023, 12, 29), date(2024, 1, 2)])
    src.fetch_daily_bars = lambda s, w, a, b: [bar(date(2023, 12, 29)), bar(date(2024, 1, 2))]
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW)
    assert [b.session for b in load_daily(daily.daily_store("AAA", "TRADES"))[0]] == [date(2024, 1, 2)]


def test_ibkr_error_stores_nothing_and_leaves_range_uncovered():
    src = Src(errors_for=("AAA",))
    r = fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW)
    assert r.errors and not daily.daily_store("AAA", "TRADES").exists()


def test_requests_are_paced_across_symbols():
    sleeps, t = [], [0.0]
    cell = [None]
    src = Src([date(2024, 1, 2)])
    for sym in ("AAA", "BBB"):
        fetch_series(src, sym, "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, clock=lambda: t[0],
                     sleep=sleeps.append, last_start=cell)
    assert sleeps == [daily.PACE]


def test_non_paper_port_refused_before_any_request():
    src = Src()
    src.port = 7496
    with pytest.raises(SystemExit):
        fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW)
    assert src.calls == []


def test_to_request_extends_both_sides():
    cov = (date(2024, 1, 10), date(2024, 1, 20))
    assert to_request(cov, date(2024, 1, 1), date(2024, 1, 25)) == [(date(2024, 1, 1), date(2024, 1, 10)),
                                                                     (date(2024, 1, 20), date(2024, 1, 25))]
    assert to_request(cov, date(2024, 1, 12), date(2024, 1, 18)) == []


SPELLS = [("AAA", None, None), ("BBB", None, date(2024, 1, 4)), ("GONE", None, date(2024, 1, 3))]
CONTRACTS = {s: {"symbol": s, "status": "servable", "conId": "1", "ib_name": s, "reason": ""} for s in ("AAA", "BBB", "GONE")}


def test_request_range_ends_at_last_membership():
    assert request_range(SPELLS, "AAA", date(2024, 2, 1)) == (date(2018, 1, 1), date(2024, 2, 1))
    assert request_range(SPELLS, "BBB", date(2024, 2, 1)) == (date(2018, 1, 1), date(2024, 1, 4))


def test_unservable_symbol_is_marked_with_reason_and_others_are_fetched(tmp_path):
    src = Src([date(2024, 1, 2)], errors_for=("GONE",))
    runs = fetch_all(src, SPELLS, CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    by = {r.symbol: r for r in runs}
    assert by["GONE"].unservable.startswith("no daily bars from IBKR: 200:")
    assert not by["AAA"].unservable and not by["AAA"].error
    csv = tmp_path / "contracts.csv"
    csv.write_text("# header\nsymbol,status,conId,ib_name,reason\nAAA,servable,1,AAA,\nGONE,servable,2,GONE,\n")
    assert mark_unservable(runs, csv) == 1
    text = csv.read_text()
    assert text.startswith("# header\n") and "AAA,servable,1,AAA," in text
    assert "GONE,not servable,2,GONE,unknown: no daily bars from IBKR: 200:" in text


def test_transient_error_is_a_failure_not_unservable():
    class T(Src):
        def fetch_daily_bars(self, *a):
            self.errors.append("timeout: reqHistoricalData got no answer")
            return []
    runs = fetch_all(T(), SPELLS[:1], CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert runs[0].error and not runs[0].unservable


def test_missing_member_days_counted_per_symbol_and_in_total():
    days = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)]
    stored = lambda s, w: {"AAA": {days[0], days[2]}, "BBB": set(days[:2])}.get(s, set())  # noqa: E731
    cov = coverage_by_symbol(SPELLS, CONTRACTS, days, stored)
    assert cov["AAA"].member_days == 3 and cov["AAA"].missing["TRADES"] == [days[1]]
    assert cov["BBB"].member_days == 2 and cov["BBB"].missing["TRADES"] == []  # left on Jan 4 (exclusive)
    text = report_text(cov, [], days, {}, 4, 120.0)
    assert "TRADES: 2 member-days without a bar = 33.333% (OVER the 1% limit" in text
    assert "| AAA | 3 | 1 | 1 |" in text


def test_adjusted_series_is_refetched_whole_when_extended_so_one_dividend_basis_is_used():
    src = Src([date(2024, 1, 2), date(2024, 1, 8)])
    fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 9), NOW, sleep=lambda s: None)
    assert src.calls[1][2:] == (date(2024, 1, 1), date(2024, 1, 9))
    assert fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 9), NOW).requests == 0
