"""Verdict-gate calibration study (#199): synthetic only."""

import builtins
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest

from research import gate_calibration as G


def exact_prob_loss_run(q: float, n: int, k: int) -> float:
    """P(at least one run of k losses in n trades), loss probability q; state = current run length (< k)."""
    state = [1.0] + [0.0] * (k - 1)
    hit = 0.0
    for _ in range(n):
        new = [0.0] * k
        for s, pr in enumerate(state):
            new[0] += pr * (1 - q)
            if s + 1 == k:
                hit += pr * q
            else:
                new[s + 1] += pr * q
        state = new
    return hit


def test_ac1_streak_frequency_matches_exact_recurrence():
    exact = exact_prob_loss_run(0.7, 300, 12)
    res = G.simulate_case(0.30, 3.0, 300, histories=1000, resamples=10)
    sim = float((res["longest_streak"] >= 12).mean())
    assert abs(sim - exact) < 0.04


def test_recurrence_known_value():
    assert exact_prob_loss_run(0.5, 3, 2) == 3 / 8  # two tails in a row in 3 flips: TTH, TTT, HTT


def test_ac2_all_wins_pass_streak_and_drawdown_all_losses_fail_both():
    good = G.simulate_case(1.0, 1.0, 150, histories=50, resamples=50)
    assert good["passed"]["streak"].all() and good["passed"]["drawdown"].all()
    bad = G.simulate_case(0.0, 1.0, 150, histories=50, resamples=50)
    assert not bad["passed"]["streak"].any() and not bad["passed"]["drawdown"].any()
    assert not bad["passed"]["all"].any()


def test_gate_helpers_by_hand():
    wins = np.array([[True, False, False, True, False]])
    assert G.longest_loss_streak(wins)[0] == 2
    assert G.max_drawdown(np.array([[1.0, -1.0, -2.0, 1.0, -1.0]]))[0] == 3.0
    assert G.expectancy(0.3, 3.0) == 0.2


def test_ac3_report_covers_every_case_and_names_failing_good_cases():
    rep = G.run_study(histories=40, resamples=200)
    assert len(rep["cases"]) == 36
    for c in rep["cases"]:
        assert set(c["pass_rate"]) == {*G.GATES, "all"} and "true_expectancy_r" in c
    grid = {(p, w, n) for p in (0.25, 0.30, 0.35, 0.40) for w in (2.5, 3.0, 4.0) for n in (150, 300, 600)}
    assert {(c["p"], c["win_r"], c["trades"]) for c in rep["cases"]} == grid
    by = {(c["p"], c["win_r"], c["trades"]): c for c in rep["cases"]}
    # hand-computed true expectancies: p*W - (1-p)
    assert by[(0.25, 2.5, 150)]["true_expectancy_r"] == pytest.approx(-0.125)
    assert by[(0.30, 3.0, 300)]["true_expectancy_r"] == pytest.approx(0.2)
    assert by[(0.40, 4.0, 600)]["true_expectancy_r"] == pytest.approx(1.0)
    # negative-edge case cannot pass the edge gate; strong-edge, long case passes it nearly always
    assert by[(0.25, 2.5, 150)]["pass_rate"]["edge"] < 0.1
    assert by[(0.40, 4.0, 600)]["pass_rate"]["edge"] > 0.9
    assert all(c["pass_rate"]["sample"] == 1.0 for c in rep["cases"])
    for c in rep["good_strategy_fails_majority"]:
        assert c["true_expectancy_r"] >= 0.20 and c["all_gates"] < 0.5
    md = G.render_markdown(rep)
    assert "true expectancy" in md and "less than half the time" in md


def test_committed_report_matches_the_study_shape():
    rep = json.loads((Path(__file__).parent.parent / "docs/reports/199-verdict-gate-calibration.json").read_text())
    assert rep["histories"] == 1000 and len(rep["cases"]) == 36


def test_ac4_study_never_opens_the_bar_store(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("bar store / parquet access")

    for name in ("read_table", "ParquetFile", "read_metadata", "ParquetDataset"):
        monkeypatch.setattr(pq, name, boom)
    real_open = builtins.open

    def guarded(f, *a, **k):
        assert ".parquet" not in str(f) and "barstore" not in str(f)
        return real_open(f, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    G.run_study(histories=5, resamples=20)
    src = Path(G.__file__).read_text()
    assert "barstore" not in src and "load_daily" not in src and "load_bars" not in src
    assert "parquet" not in src.lower()


def test_cli_rejects_non_positive_histories(tmp_path):
    with pytest.raises(SystemExit):
        G.main(["--histories", "0", "--out-dir", str(tmp_path)])
    assert not list(tmp_path.iterdir())
