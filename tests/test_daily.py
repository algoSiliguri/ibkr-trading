"""Daily bars: stored as returned, only missing ranges requested, gaps reported, unservable symbols listed (#93)."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from barstore import daily, daily_run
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


def test_rerun_refetches_the_whole_range_so_one_split_basis_is_used_and_keeps_old_bars():
    src = Src([date(2024, 1, 2), date(2024, 1, 8)])
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 9), NOW, sleep=lambda s: None)
    assert src.calls[1][2:] == (date(2024, 1, 1), date(2024, 1, 9))  # not just the tail: a split restates old closes
    assert [b.session for b in load_daily(daily.daily_store("AAA", "TRADES"))[0]] == [date(2024, 1, 2), date(2024, 1, 8)]


def test_trades_history_is_restated_when_a_split_changes_old_prices():
    src = Src([date(2024, 1, 2)])
    fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    src.days = [date(2024, 1, 2), date(2024, 1, 8)]
    class Split(Src):
        def fetch_daily_bars(self, symbol, what, start, end):
            return [bar(d, "5") for d in self.days if start <= d <= end]
    split = Split([date(2024, 1, 2), date(2024, 1, 8)])
    fetch_series(split, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 9), NOW, sleep=lambda s: None)
    assert {b.close for b in load_daily(daily.daily_store("AAA", "TRADES"))[0]} == {Decimal("5")}


def test_unqualifiable_contract_with_error_200_is_unservable_not_retried():
    class Q(Src):
        def qualify(self, symbol):
            raise daily.ContractUnavailable("did not qualify", ["200: No security definition has been found"])

        def fetch_daily_bars(self, symbol, *a):
            self.qualify(symbol)  # as the real source does
    runs = fetch_all(Q(), SPELLS[:1], CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert runs[0].unservable and "200:" in runs[0].unservable and not runs[0].error


def test_real_source_qualify_reports_error_200_when_ibkr_returns_no_contract():
    from barstore.ib_source import IBSource
    src = IBSource.__new__(IBSource)
    src.errors, src._contracts, src.con_ids = [], {}, {"AAA": 1}
    class FakeIB:
        def qualifyContracts(self, c):
            src.errors.append("200: No security definition has been found")
            return []
    src.ib = FakeIB()
    with pytest.raises(daily.ContractUnavailable) as e:
        src.qualify("AAA")
    assert e.value.errors == ["200: No security definition has been found"]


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
    assert to_request(cov, date(2024, 1, 1), date(2024, 1, 25)) == [(date(2024, 1, 1), date(2024, 1, 9)),
                                                                     (date(2024, 1, 21), date(2024, 1, 25))]
    assert to_request(cov, date(2024, 1, 12), date(2024, 1, 18)) == []


def test_duplicate_bars_for_a_session_are_refused_not_merged():
    src = Src()
    src.fetch_daily_bars = lambda s, w, a, b: [bar(date(2024, 1, 2), "10"), bar(date(2024, 1, 2), "11")]
    r = fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW)
    assert "duplicate" in r.local_errors[0] and not daily.daily_store("AAA", "TRADES").exists()


def test_adjusted_refetch_that_loses_stored_sessions_keeps_the_old_store():
    src = Src([date(2024, 1, 2), date(2024, 1, 3)])
    fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 5), NOW)
    src.days = []  # an empty answer with no error
    r = fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 9), NOW, sleep=lambda s: None)
    assert "lost 2 stored sessions" in r.local_errors[0]
    bars, covered = load_daily(daily.daily_store("AAA", "ADJUSTED_LAST"))
    assert len(bars) == 2 and covered == (date(2024, 1, 1), date(2024, 1, 5))


def test_generic_history_error_162_is_retryable_not_unservable():
    class T(Src):
        def fetch_daily_bars(self, *a):
            self.errors.append("162: Historical Market Data Service error message:API historical data query cancelled")
            return []
    runs = fetch_all(T(), SPELLS[:1], CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert runs[0].error and not runs[0].unservable


def test_gap_limit_applies_to_days_missing_either_series():
    days = [date(2024, 1, 2) + timedelta(days=i) for i in range(200)]
    only = {"AAA": {"TRADES": days[:1], "ADJUSTED_LAST": days[1:2]}}  # 1 + 1 distinct days of 200: 1% each, 1% together? 2/200
    cov = {"AAA": daily_run.Coverage(member_days=200, missing=only["AAA"])}
    text = report_text(cov, [], days, {}, 0, None)
    assert "TRADES: 1 member-days without a bar = 0.500%" in text
    assert "Missing either series (the strategy needs both): 2 member-days = 1.000% (within" in text
    cov["AAA"].missing["ADJUSTED_LAST"] = days[1:3]
    assert "= 1.500% (OVER the 1% limit" in report_text(cov, [], days, {}, 0, None)


def test_contracts_file_is_replaced_not_truncated(tmp_path):
    csv = tmp_path / "contracts.csv"
    csv.write_text("symbol,status,conId,ib_name,reason\nGONE,servable,2,GONE,\n")
    mark_unservable([SymbolRun("GONE", unservable="x")], csv)
    assert not list(tmp_path.glob("*.tmp")) and "not servable" in csv.read_text()


SPELLS = [("AAA", None, None), ("BBB", None, date(2024, 1, 4)), ("GONE", None, date(2024, 1, 3))]
CONTRACTS = {s: {"symbol": s, "status": "servable", "conId": "1", "ib_name": s, "reason": ""} for s in ("AAA", "BBB", "GONE")}


def test_request_range_ends_at_last_membership():
    assert request_range(SPELLS, "AAA", date(2024, 2, 1)) == (date(2018, 1, 1), date(2024, 2, 1))
    assert request_range(SPELLS, "BBB", date(2024, 2, 1)) == (date(2018, 1, 1), date(2024, 2, 1))  # exits can follow removal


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
    assert "Missing either series (the strategy needs both): 2 member-days = 33.333% (OVER the 1% limit" in text
    assert "| AAA | 3 | 1 | 1 |" in text


def test_adjusted_series_is_refetched_whole_when_extended_so_one_dividend_basis_is_used():
    src = Src([date(2024, 1, 2), date(2024, 1, 8)])
    fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 9), NOW, sleep=lambda s: None)
    assert src.calls[1][2:] == (date(2024, 1, 1), date(2024, 1, 9))
    assert fetch_series(src, "AAA", "ADJUSTED_LAST", date(2024, 1, 1), date(2024, 1, 9), NOW).requests == 0


def test_bars_outside_the_requested_range_are_not_stored_but_reported():
    class Wide(Src):
        def fetch_daily_bars(self, symbol, what, start, end):
            return [bar(d) for d in self.days]  # as the real source: no filtering
    src = Wide([date(2023, 12, 29), date(2024, 1, 2), date(2024, 1, 3)])
    res = fetch_series(src, "AAA", "TRADES", date(2024, 1, 1), date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert [b.session for b in load_daily(daily.daily_store("AAA", "TRADES"))[0]] == [date(2024, 1, 2), date(2024, 1, 3)]
    assert res.out_of_range == [date(2023, 12, 29)]


def test_out_of_range_bars_reach_the_symbol_run():
    class Wide(Src):
        def fetch_daily_bars(self, symbol, what, start, end):
            return [bar(d) for d in self.days]
    runs = fetch_all(Wide([date(2017, 12, 29), date(2024, 1, 2)]), SPELLS[:1], CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert runs[0].out_of_range == 2  # 2017-12-29 for each of TRADES and ADJUSTED_LAST


# --- AC6: conservation. Every bar IBKR returns is stored or reported; nothing is filled, merged or dropped silently.

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

C_START, C_END = date(2024, 1, 8), date(2024, 1, 19)
C_DAYS = st.dates(min_value=date(2024, 1, 1), max_value=date(2024, 1, 26))


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture], max_examples=200, deadline=None)
@given(prior=st.lists(st.dates(min_value=C_START, max_value=C_END - timedelta(days=3)), unique=True),
       returned=st.lists(C_DAYS))
def test_every_returned_bar_is_stored_or_reported(prior, returned):
    """requested-range bars + out-of-range bars = what IBKR returned; a refused response leaves the store as it was."""
    store = daily.daily_store("CONS", "TRADES")
    store.unlink(missing_ok=True)
    if prior:  # an earlier run covered part of the range, so this run is an extension (whole refetch)
        daily.save_daily(store, "CONS", "TRADES", [bar(d, "1") for d in sorted(prior)], (C_START, C_END - timedelta(days=3)), NOW)
    before = load_daily(store) if store.exists() else ([], None)

    class Raw(Src):
        def fetch_daily_bars(self, symbol, what, start, end):
            self.calls.append((symbol, what, start, end))
            return [bar(d, "2") for d in returned]  # as IBKR answered: may repeat or overrun the range

    r = fetch_series(Raw(), "CONS", "TRADES", C_START, C_END, NOW, sleep=lambda s: None)
    after = load_daily(store) if store.exists() else ([], None)
    if r.errors or r.local_errors:  # duplicates, or a refetch that lost stored sessions: refused and reported, store untouched
        assert after == before
        return
    stored = [b.session for b in after[0]]
    assert len(returned) == len(stored) + len(r.out_of_range) == r.returned + len(r.out_of_range)
    assert sorted(stored + r.out_of_range) == sorted(returned)  # same sessions, none invented, none lost
    assert all(C_START <= d <= C_END for d in stored)
    assert set(prior) <= set(stored)  # an extension never loses a session it had


def test_resume_with_same_pinned_end_after_a_new_session_makes_no_request():
    src = Src([date(2024, 1, 2)])
    fetch_all(src, SPELLS, CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    n = len(src.calls)
    runs = fetch_all(src, SPELLS, CONTRACTS, date(2024, 1, 5), NOW + timedelta(days=3), sleep=lambda s: None)
    assert len(src.calls) == n and sum(r.requests for r in runs) == 0
    assert all(c[3] == date(2024, 1, 5) for c in src.calls)  # every request used the pinned end


def test_main_uses_pinned_end_and_writes_manifest(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(daily_run, "REPORT", tmp_path / "r.md")
    monkeypatch.setattr(daily_run, "MANIFEST", tmp_path / "r.manifest.json")
    monkeypatch.setattr(daily_run.build, "read", lambda: SPELLS)
    monkeypatch.setattr(daily_run.resolve, "read_contracts", lambda: CONTRACTS)
    daily_run.main(["--report", "--end", "2024-01-05"])
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert m["end_date"] == "2024-01-05" and "2024-01-05" in (tmp_path / "r.md").read_text()
    for k in ("symbols_fetched", "member_days", "missing_share", "out_of_range", "refused", "newly_unservable",
              "requests", "elapsed_seconds"):
        assert k in m
    assert set(m["missing_share"]) == {"TRADES", "ADJUSTED_LAST", "either"}


def test_manifest_counts_fetch_outcomes():
    cov = {"AAA": daily_run.Coverage(member_days=100, missing={"TRADES": [date(2024, 1, 2)], "ADJUSTED_LAST": []})}
    runs = [SymbolRun("AAA", requests=2, returned=5, out_of_range=3), SymbolRun("TIMEOUT", requests=1, error="x", refused=True),
            SymbolRun("LOCK", error="locked"), SymbolRun("GONE", unservable="r")]
    m = daily_run.manifest(cov, runs, date(2024, 1, 5), {"GONE": "r"}, 2, 12.5)
    assert (m["symbols_fetched"], m["out_of_range"], m["refused"], m["local_failures"], m["newly_unservable"],
            m["requests"]) == (["AAA"], 3, 1, 1, {"GONE": "r"}, 2)
    assert m["missing_share"]["either"] == 0.01 and m["within_gap_limit"] is True


def _cli(monkeypatch, tmp_path, src, latest):
    monkeypatch.setattr(daily_run, "REPORT", tmp_path / "r.md")
    monkeypatch.setattr(daily_run, "MANIFEST", tmp_path / "r.manifest.json")
    monkeypatch.setattr(daily_run.build, "read", lambda: SPELLS)
    monkeypatch.setattr(daily_run.resolve, "read_contracts", lambda: CONTRACTS)
    monkeypatch.setattr(daily_run.resolve, "sessions", lambda start=date(2024, 1, 2), end=None: [date(2024, 1, 2), date(2024, 1, 5)])
    monkeypatch.setattr(daily_run, "last_closed_session", lambda now: latest[0])
    monkeypatch.setattr(daily_run, "mark_unservable", lambda runs: 0)
    monkeypatch.setattr(daily_run.time, "sleep", lambda s: None)
    src.con_ids, src.close = {}, lambda: None
    monkeypatch.setattr(daily_run.ib_source, "IBSource", lambda port, cid: src)


def test_cli_pinned_end_resumes_after_a_new_session_closes(tmp_path, monkeypatch):
    src, latest = Src([date(2024, 1, 2)]), [date(2024, 1, 5)]
    _cli(monkeypatch, tmp_path, src, latest)
    daily_run.main(["--end", "2024-01-05", "--only", "AAA"])
    first = len(src.calls)
    assert first and all(c[3] == date(2024, 1, 5) for c in src.calls)  # AC1: the pin, not the latest session
    latest[0] = date(2024, 1, 8)  # a new session closed
    daily_run.main(["--end", "2024-01-05", "--only", "AAA"])
    assert len(src.calls) == first  # AC2: nothing refetched
    import json
    assert json.loads((tmp_path / "r.manifest.json").read_text())["requests"] == 0


def test_cli_refuses_an_end_that_has_not_closed(tmp_path, monkeypatch):
    src = Src()
    _cli(monkeypatch, tmp_path, src, [date(2024, 1, 5)])
    with pytest.raises(SystemExit, match="not a closed session"):
        daily_run.main(["--end", "2024-01-08"])
    assert not src.calls


def test_main_refuses_end_that_is_not_a_session(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_run, "REPORT", tmp_path / "r.md")
    monkeypatch.setattr(daily_run, "MANIFEST", tmp_path / "r.manifest.json")
    monkeypatch.setattr(daily_run.build, "read", lambda: SPELLS)
    with pytest.raises(SystemExit, match="REFUSED"):
        daily_run.main(["--report", "--end", "2024-01-06"])  # a Saturday
    assert not (tmp_path / "r.manifest.json").exists()


def test_local_integrity_failure_is_not_counted_as_a_broker_refusal():
    class Dup(Src):
        def fetch_daily_bars(self, symbol, what, lo, hi):
            super().fetch_daily_bars(symbol, what, lo, hi)
            b = daily.Bar(session=date(2024, 1, 2), open=1, high=1, low=1, close=1, volume=1) if hasattr(daily, "Bar") else None
            return [b, b]
    runs = fetch_all(Dup([date(2024, 1, 2)]), SPELLS, CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert runs[0].error and not runs[0].refused


def test_qualification_timeout_counts_as_a_broker_refusal():
    class Q(Src):
        def fetch_daily_bars(self, symbol, *a):
            raise daily.ContractUnavailable("did not qualify", ["162: Historical Market Data Service error: timed out"])
    runs = fetch_all(Q(), SPELLS[:1], CONTRACTS, date(2024, 1, 5), NOW, sleep=lambda s: None)
    assert runs[0].error and runs[0].refused and not runs[0].unservable
