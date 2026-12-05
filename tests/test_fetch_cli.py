"""CLI refuses a --record path that would overwrite the Parquet store, before connecting."""

import pytest

import barstore.ib_source as m
from barstore.fetch import main


def test_record_onto_store_refused_before_connecting(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "IBSource", lambda *a, **k: pytest.fail("connected"))
    p = tmp_path / "AAPL_5min.parquet"
    with pytest.raises(SystemExit, match="REFUSED"):
        main(["--store", str(p), "--record", str(tmp_path / "." / "AAPL_5min.parquet")])
