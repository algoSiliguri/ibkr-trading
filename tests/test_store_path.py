"""The default bar store lives in one fixed folder outside the repo, whatever the current folder."""

from pathlib import Path

from barstore.download import default_store


def test_env_var_sets_the_store_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path / "bars"))
    monkeypatch.chdir(tmp_path)
    assert default_store("AAPL") == tmp_path / "bars" / "AAPL_5min.parquet"


def test_default_folder_is_under_home_not_the_current_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("IBKR_DATA_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    assert default_store("AAPL") == tmp_path / "home" / "Documents" / "ibkr-data" / "AAPL_5min.parquet"
    assert default_store("AAPL").is_absolute()


def test_cli_uses_default_store_without_flag(tmp_path, monkeypatch):
    """--record onto the default store is refused, which proves the CLI resolved the same default path."""
    import pytest

    import barstore.ib_source as m
    from barstore.fetch import main

    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path / "bars"))
    monkeypatch.setattr(m, "IBSource", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(SystemExit, match="REFUSED"):
        main(["--record", str(tmp_path / "bars" / "AAPL_5min.parquet")])
    assert Path(tmp_path / "bars").exists() is False  # nothing written before refusing


def test_relative_data_dir_is_refused(tmp_path, monkeypatch):
    """A relative folder would land inside whichever worktree runs the command."""
    import pytest

    monkeypatch.setenv("IBKR_DATA_DIR", "data")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="absolute"):
        default_store("AAPL")


def test_failed_write_leaves_existing_store_intact(tmp_path, monkeypatch):
    """Writes go to a temporary file and replace the store only when complete."""
    import pytest

    import barstore.download as d

    store = tmp_path / "AAPL_5min.parquet"
    store.write_bytes(b"previous snapshot")

    def broken_write(table, where):
        Path(where).write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(d.pq, "write_table", broken_write)
    with pytest.raises(OSError):
        d.save_bars(store, [])
    assert store.read_bytes() == b"previous snapshot"
    assert list(tmp_path.iterdir()) == [store]  # no temporary file left behind
