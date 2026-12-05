"""CLI refuses a --record path that would overwrite the Parquet store, before connecting."""

import pytest

import barstore.ib_source as m
from barstore.fetch import main


def test_record_onto_store_refused_before_connecting(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "IBSource", lambda *a, **k: pytest.fail("connected"))
    p = tmp_path / "AAPL_5min.parquet"
    with pytest.raises(SystemExit, match="REFUSED"):
        main(["--store", str(p), "--record", str(tmp_path / "." / "AAPL_5min.parquet")])


def test_five_day_fetch_refuses_to_overwrite_an_existing_store_before_connecting(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "IBSource", lambda *a, **k: pytest.fail("connected"))
    p = tmp_path / "AAPL_5min.parquet"
    p.write_bytes(b"history")
    with pytest.raises(SystemExit, match="REFUSED"):
        main(["--store", str(p)])
    assert p.read_bytes() == b"history"


@pytest.mark.parametrize("years", ["0", "-1"])
def test_nonpositive_years_refused_before_connecting(tmp_path, monkeypatch, years):
    monkeypatch.setattr(m, "IBSource", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(SystemExit):
        main(["--store", str(tmp_path / "x.parquet"), "--years", years])


def test_five_day_fetch_refused_while_a_backfill_holds_the_store(tmp_path, monkeypatch):
    from barstore.download import store_lock
    monkeypatch.setattr(m, "IBSource", lambda *a, **k: pytest.fail("connected"))
    p = tmp_path / "AAPL_5min.parquet"  # not written yet: the backfill is still on its first request
    with store_lock(p):
        with pytest.raises(SystemExit, match="REFUSED"):
            main(["--store", str(p)])
    assert not p.exists()
