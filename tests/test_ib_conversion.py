"""ib_async 3.0 BarData carries Decimal | None; it must survive Parquet and fixture recording."""

from datetime import datetime, timezone
from decimal import Decimal as D

from ib_async import BarData

from barstore.download import FixtureSource, dump_response, load_bars, save_bars
from barstore.ib_source import to_bar


def ib_bars():
    t = datetime(2025, 11, 28, 14, 30, tzinfo=timezone.utc)
    return [
        BarData(t, D("277.26"), D("277.9"), D("276.82"), D("277.47"), D("512340"), D("277.3512"), 3121),
        BarData(t.replace(minute=35), D("277.47"), D("277.6"), D("276.95"), D("277.01"), None, None, 0),
    ]


def test_ib_bars_round_trip_through_parquet_unchanged(tmp_path):
    bars = [to_bar(b) for b in ib_bars()]
    save_bars(tmp_path / "s.parquet", bars)
    stored = load_bars(tmp_path / "s.parquet")
    assert stored == bars
    assert stored[0].average == D("277.3512") and stored[1].volume is None


def test_ib_bars_round_trip_through_recorded_fixture(tmp_path):
    bars = [to_bar(b) for b in ib_bars()]
    dump_response(tmp_path / "r.json", bars)
    assert FixtureSource(tmp_path / "r.json").fetch_bars("AAPL", "5 D", "5 mins") == bars
