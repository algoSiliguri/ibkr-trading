"""Variant registry and held-out lock (ADR 0002)."""

import json
from datetime import date
from decimal import Decimal as D

import pytest

from barstore.download import save_bars
from research import variants as V
from research.backtest import main
from research.report import render_markdown
from research.variants import (REGISTRY_FILE, get_variant, heldout_start, load_registry, record_heldout_run,
                               registry_at_main, registry_violations, split_bars)
from tests.test_report import _report
from tests.test_trades import DAY, LONG, at, session

ENTRY = '[[variant]]\nid = {id}\nhypothesis = "{h}"\n' + "".join(f'{k} = "1"\n' for k in V._DECIMALS)


def registry(tmp_path, *entries):
    p = tmp_path / "variants.toml"
    p.write_text("".join(ENTRY.format(id=i, h=h) for i, h in entries))
    return p


def test_undeclared_variant_is_refused(tmp_path):
    p = registry(tmp_path, (1, "baseline"))
    assert get_variant(1, p).id == 1
    with pytest.raises(SystemExit, match="variant 2 is not declared"):
        get_variant(2, p)


def test_variant_without_hypothesis_is_refused(tmp_path):
    for h in ("", "   "):
        with pytest.raises(SystemExit, match="no one-line hypothesis"):
            get_variant(1, registry(tmp_path, (1, h)))
    p = tmp_path / "v.toml"
    p.write_text(ENTRY.format(id=1, h="x").replace('hypothesis = "x"\n', ""))
    with pytest.raises(SystemExit, match="no one-line hypothesis"):
        get_variant(1, p)
    p.write_text(ENTRY.format(id=1, h="x").replace('hypothesis = "x"', "hypothesis = 23"))
    with pytest.raises(SystemExit, match="no one-line hypothesis"):
        get_variant(1, p)
    p.write_text(ENTRY.format(id=1, h="x").replace('hypothesis = "x"', 'hypothesis = """a\nb"""'))
    with pytest.raises(SystemExit, match="no one-line hypothesis"):
        get_variant(1, p)


def test_committed_registry_declares_the_baseline_with_a_hypothesis():
    v = load_registry()[1]
    assert v.hypothesis and v.slippage_per_share == D("0.01") and v.tolerance == D("0.10")


def test_removed_or_changed_entry_is_a_violation_but_an_addition_is_not(tmp_path):
    old = registry(tmp_path, (1, "a"), (2, "b")).read_text()
    assert registry_violations(old, old) == []
    assert registry_violations(old, old + ENTRY.format(id=3, h="c")) == []
    assert registry_violations(old, registry(tmp_path, (1, "a")).read_text()) == ["variant 2 removed"]
    assert registry_violations(old, registry(tmp_path, (1, "a"), (2, "B")).read_text()) == ["variant 2 changed"]


def test_registry_is_unchanged_or_extended_compared_with_main():
    main_text = registry_at_main()
    if main_text is None:
        pytest.skip("no main ref to compare with")
    assert registry_violations(main_text, REGISTRY_FILE.read_text()) == []


def test_heldout_starts_six_calendar_months_before_the_latest_session():
    bars = session(LONG, day=date(2025, 11, 24))
    assert heldout_start(bars) == date(2025, 5, 24)
    assert heldout_start(session(LONG, day=date(2025, 8, 29))) == date(2025, 2, 28)  # clamped to month end
    assert heldout_start([]) is None
    stray_saturday = session(LONG, day=date(2025, 11, 28)) + session(LONG, day=date(2025, 11, 29), n=1)
    assert heldout_start(stray_saturday) == date(2025, 5, 28)  # anchored on the Friday session


def _store(tmp_path):
    """One session before the held-out start and one inside it; latest 2025-11-24, so held-out from 2025-05-24."""
    old = date(2025, 5, 22)  # Thursday, before the cut
    store = tmp_path / "AAPL_5min.parquet"
    save_bars(store, session(LONG, day=old) + session(LONG, day=DAY), fetched_at=at(DAY, "17:00"))
    return store, old


def test_split_and_development_run_exclude_the_heldout_period(tmp_path, capsys):
    store, old = _store(tmp_path)
    from barstore.download import load_bars
    bars = load_bars(store)
    assert {b.date.date() for b in split_bars(bars, held_out=False)} == {old}
    assert {b.date.date() for b in split_bars(bars, held_out=True)} == {DAY}
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert str(old) in out and str(DAY) not in out
    rep = json.loads((tmp_path / "out" / "AAPL_report.json").read_text())
    assert rep["sessions"] > 1 and rep["period"] == "development"
    assert len(rep["baseline"]["skipped_days"]) >= rep["sessions"] - 1  # the sessions with no bars are reported, not absent
    assert all(r["session"] == str(old) for r in rep["baseline"]["trade_rows"])


def test_second_heldout_run_of_a_variant_is_refused(tmp_path, monkeypatch, capsys):
    ledger = tmp_path / "heldout_runs.toml"
    ledger.write_text("")
    monkeypatch.setattr(V, "HELDOUT_FILE", ledger)
    monkeypatch.setattr("research.backtest.record_heldout_run",
                        lambda *a: record_heldout_run(*a, path=ledger))
    monkeypatch.setattr("research.backtest.refuse_if_run", lambda v: V.refuse_if_run(v, ledger))
    store, _ = _store(tmp_path)
    args = ["--store", str(store), "--out-dir", str(tmp_path / "out"), "--held-out"]
    main(args)
    rep = json.loads((tmp_path / "out" / "AAPL_heldout_report.json").read_text())
    assert rep["period"] == "held-out" and rep["sessions"] > 100  # every session from 2025-05-24, missing ones reported
    assert all(r["session"] == str(DAY) for r in rep["baseline"]["trade_rows"])
    assert 'variant = 1\nsymbol = "AAPL"' in ledger.read_text()
    capsys.readouterr()
    with pytest.raises(SystemExit, match="already had its held-out run"):
        main(args)
    assert capsys.readouterr().out == ""  # refused before anything was shown
    other = ["--symbol", "MSFT", "--store", str(store), "--out-dir", str(tmp_path / "out")]
    with pytest.raises(SystemExit, match="already had its held-out run"):
        main(other + ["--held-out"])  # once per variant, whatever the symbol


def test_heldout_run_on_a_truncated_store_is_refused_and_not_recorded(tmp_path, monkeypatch):
    ledger = tmp_path / "heldout_runs.toml"
    ledger.write_text("")
    monkeypatch.setattr("research.backtest.record_heldout_run", lambda *a: record_heldout_run(*a, path=ledger))
    store = tmp_path / "AAPL_5min.parquet"
    save_bars(store, session(LONG), fetched_at=at(DAY, "17:00"))  # one session: starts at the latest, not 6 months back
    with pytest.raises(SystemExit, match="truncated"):
        main(["--store", str(store), "--out-dir", str(tmp_path), "--held-out"])
    assert ledger.read_text() == ""


def test_undeclared_variant_flag_is_refused_by_the_command(tmp_path):
    store, _ = _store(tmp_path)
    with pytest.raises(SystemExit, match="variant 9 is not declared"):
        main(["--store", str(store), "--out-dir", str(tmp_path), "--variant", "9"])


def test_variant_count_is_in_markdown_and_json():
    rep = _report(session(LONG))
    assert rep["variants_tried"] == 1
    assert "(1 variant tried" in render_markdown(rep)
    from research.report import build_report
    from research.report import simulate_both
    from research.signals import find_signals
    from tests.test_trades import COSTS
    bars = session(LONG)
    scan = find_signals(bars)
    b, s = simulate_both(bars, scan, COSTS)
    rep3 = json.loads(json.dumps(build_report("AAPL", scan, b, s, 78, resamples=50, variants_tried=3)))
    assert rep3["variants_tried"] == 3 and "(3 variants tried" in render_markdown(rep3)


def test_uncommitted_registry_is_refused_by_the_command(tmp_path, monkeypatch):
    import subprocess
    reg = tmp_path / "variants.toml"
    reg.write_text(REGISTRY_FILE.read_text())
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setattr("research.backtest.REGISTRY_FILE", reg)
    store, _ = _store(tmp_path)
    with pytest.raises(SystemExit, match="uncommitted"):
        main(["--store", str(store), "--out-dir", str(tmp_path / "out")])  # untracked
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"], cwd=tmp_path, check=True)
    reg.write_text(reg.read_text().replace('tolerance = "0.10"', 'tolerance = "0.50"'))
    with pytest.raises(SystemExit, match="uncommitted"):
        main(["--store", str(store), "--out-dir", str(tmp_path / "out")])  # edited after commit


def test_uncommitted_pool_file_is_refused_by_symbols_run(tmp_path, monkeypatch):
    import subprocess
    pool = tmp_path / "top10.json"
    pool.write_text("{}")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setattr("research.backtest.POOL_FILE", pool)
    with pytest.raises(SystemExit, match="top10.json has uncommitted"):
        main(["--symbols", "AAPL", "--out-dir", str(tmp_path / "out")])
