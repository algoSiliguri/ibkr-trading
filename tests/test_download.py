"""Downloader seam, driven by the fixture adapter (no Gateway needed)."""

import json
from decimal import Decimal as D
from datetime import datetime, timezone
from pathlib import Path

import pytest

from barstore.download import FixtureSource, download, load_bars

FIXTURE = Path(__file__).parent / "fixtures" / "aapl_5min_synthetic.json"


def test_stored_bars_are_tz_aware_and_identical_to_the_response(tmp_path):
    store = tmp_path / "AAPL_5min.parquet"
    returned = download(FixtureSource(FIXTURE), "AAPL", store)
    stored = load_bars(store)
    assert stored == returned
    assert all(b.date.tzinfo is not None for b in stored)
    raw = json.loads(FIXTURE.read_text())[0]
    first = stored[0]
    assert first.date == datetime(2025, 11, 28, 14, 30, tzinfo=timezone.utc)
    assert (first.open, first.high, first.low, first.close, first.volume, first.average, first.barCount) == (
        D("277.26"), D("277.9"), D("276.82"), D("277.47"), D("512340.0"), D("277.35"), 3121)
    assert raw["open"] == "277.26"


class Spy(FixtureSource):
    def __init__(self, port=4002, accounts=("DU1234567",)):
        super().__init__(FIXTURE, port=port, accounts=list(accounts))
        self.fetched = False

    def fetch_bars(self, *a, **k):
        self.fetched = True
        return super().fetch_bars(*a, **k)


@pytest.mark.parametrize("port", [4001, 7496])
def test_live_port_refused_before_any_data_request(tmp_path, port):
    src = Spy(port=port)
    with pytest.raises(SystemExit, match="REFUSED"):
        download(src, "AAPL", tmp_path / "x.parquet")
    assert not src.fetched and not (tmp_path / "x.parquet").exists()


@pytest.mark.parametrize("accounts", [(), ("U1234567",), ("DU1", "U2")])
def test_non_paper_account_refused_before_any_data_request(tmp_path, accounts):
    src = Spy(accounts=accounts)
    with pytest.raises(SystemExit, match="REFUSED"):
        download(src, "AAPL", tmp_path / "x.parquet")
    assert not src.fetched


def test_recorded_response_replays_identically(tmp_path):
    from barstore.download import dump_response
    bars = FixtureSource(FIXTURE).fetch_bars("AAPL", "5 D", "5 mins")
    dump_response(tmp_path / "rec.json", bars)
    assert FixtureSource(tmp_path / "rec.json").fetch_bars("AAPL", "5 D", "5 mins") == bars


def test_empty_response_fails_and_keeps_existing_store(tmp_path):
    store = tmp_path / "AAPL_5min.parquet"
    download(FixtureSource(FIXTURE), "AAPL", store)
    before = store.read_bytes()
    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    with pytest.raises(SystemExit, match="no bars"):
        download(FixtureSource(empty), "AAPL", store)
    assert store.read_bytes() == before


REAL = Path(__file__).parent / "fixtures" / "aapl_5min_real.json"


def test_real_ibkr_response_stores_unchanged_and_counts_78_per_session(tmp_path):
    # Recorded from paper IB Gateway on 2026-12-05: last 5 sessions, 30 Nov - 4 Dec 2026.
    from datetime import date
    from barstore.report import session_report
    store = tmp_path / "AAPL_5min.parquet"
    returned = download(FixtureSource(REAL), "AAPL", store)
    stored = load_bars(store)
    assert stored == returned and len(stored) == 390
    assert all(b.date.utcoffset() is not None for b in stored)
    rows = session_report(stored, date(2026, 11, 30), date(2026, 12, 4))
    assert [(r.session.day, r.expected, r.actual) for r in rows] == [(d, 78, 78) for d in (30, 1, 2, 3, 4)]


def test_store_records_a_fetch_time_taken_before_the_request(tmp_path):
    from barstore.download import load_fetched_at

    class Clocked(FixtureSource):
        def fetch_bars(self, *a):
            self.requested = datetime.now(timezone.utc)
            return super().fetch_bars(*a)

    store, src = tmp_path / "AAPL_5min.parquet", Clocked(FIXTURE)
    download(src, "AAPL", store)
    assert load_fetched_at(store) <= src.requested and load_fetched_at(store).tzinfo is not None
    given = datetime(2025, 11, 28, 9, 54, tzinfo=timezone.utc)
    download(FixtureSource(FIXTURE), "AAPL", store, fetched_at=given)
    assert load_fetched_at(store) == given
