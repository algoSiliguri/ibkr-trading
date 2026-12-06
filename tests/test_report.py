"""Report: metrics worked by hand, bootstrap, insufficient sample, sensitivity run, JSON shape.

Hand-worked trades (net R): 2, -1, -1, 1, 0.5 in that order.
  expectancy = 1.5 / 5 = 0.3; win rate = 3 / 5 = 0.6
  average win = 3.5 / 3, average loss = 1, so realised reward-to-risk = 3.5 / 3
  cumulative R: 2, 1, 0, 1, 1.5; peak 2, lowest after it 0, so max drawdown = 2
"""

import json
from decimal import Decimal as D

import pytest

from research.report import _direction as _direction_metrics
from research.report import MIN_TRADES, bootstrap, build_report, metrics, render_markdown, simulate_both
from research.signals import find_signals
from tests.test_trades import COSTS, DAY, LATEST, LONG, session

R = [2, -1, -1, 1, 0.5]


def test_metrics_by_hand():
    m = metrics(R)
    assert m["trades"] == 5
    assert m["expectancy_r"] == pytest.approx(0.3)
    assert m["win_rate"] == pytest.approx(0.6)
    assert m["reward_to_risk"] == pytest.approx(3.5 / 3)
    assert m["max_drawdown_r"] == pytest.approx(2)


def test_metrics_no_losses_has_no_reward_to_risk():
    assert metrics([1, 2])["reward_to_risk"] is None
    assert metrics([-1, -2])["reward_to_risk"] is None


def test_bootstrap_same_seed_same_interval_and_brackets_point():
    a, b = bootstrap(R, resamples=500), bootstrap(R, resamples=500)
    assert a == b
    lo, hi = a["expectancy_r"]
    assert -1 <= lo <= 0.3 <= hi <= 2
    assert bootstrap(R, resamples=500, seed=2) != a


def test_bootstrap_constant_sample_is_a_point():
    assert bootstrap([1.0] * 4, resamples=50)["expectancy_r"] == (1.0, 1.0)


class _T:
    def __init__(self, i):
        self.net_r = D(1 if i % 2 else -1)
        self.signal = type("S", (), {"session": i})()


def _direction(n):
    return _direction_metrics([_T(i) for i in range(n)], 50)


def test_99_trades_are_an_insufficient_sample_100_are_not():
    assert MIN_TRADES == 100
    s99, s100 = _direction(99), _direction(100)
    assert s99["sample"] == "Insufficient sample" and s99["verdict"] is None
    assert s100["sample"] == "Sufficient" and s100["verdict"] is not None
    assert s99["trades"] == 99  # numbers and intervals still shown
    assert s99["expectancy_ci"] is not None


def _report(bars):
    scan = find_signals(bars)
    base, sens = simulate_both(bars, scan, COSTS)
    return build_report("AAPL", scan, base, sens, 78, resamples=50)


def test_sensitivity_run_in_json_and_markdown():
    rep = _report(session(LONG))
    assert rep["baseline"]["slippage_per_share"] == "0.01"
    assert rep["sensitivity"]["slippage_per_share"] == "0.02"
    # Quiet bar at 102 to the end: time exit at close 102; 66 shares. Slippage .01 each side:
    # (102-.01 - 101.51) * 66 - 0.70 = 31.68 - 0.70 = 30.98 over risk 99 -> 0.3129...
    # at .02: (102-.02 - 101.52) * 66 - 0.70 = 0.46*66 - 0.70 = 29.66 over 99 -> 0.2996...
    assert rep["baseline"]["trade_rows"][0]["net_r"] == pytest.approx(30.98 / 99)
    assert rep["sensitivity"]["trade_rows"][0]["net_r"] == pytest.approx(29.66 / 99)
    md = render_markdown(rep)
    assert "$0.01" in md and "$0.02" in md and "Insufficient sample" in md


def test_json_shape_and_counts():
    rep = _report(session(LONG))
    rep = json.loads(json.dumps(rep))  # JSON-serialisable
    assert {"symbol", "variant", "sessions", "min_trades", "bootstrap", "baseline", "sensitivity"} <= rep.keys()
    for run in (rep["baseline"], rep["sensitivity"]):
        assert {"long", "short", "trade_rows", "skipped_days", "skipped_signals", "ambiguous_bars", "gaps",
                "counts"} <= run.keys()
        for d in ("long", "short"):
            assert {"trades", "expectancy_r", "expectancy_ci", "win_rate", "win_rate_ci", "reward_to_risk",
                    "reward_to_risk_ci", "max_drawdown_r", "max_drawdown_r_ci", "sample", "verdict"} <= run[d].keys()
        assert set(run["counts"]) == {"skipped_days", "skipped_signals", "ambiguous_bars", "gaps"}
    row = rep["baseline"]["trade_rows"][0]
    assert {"session", "direction", "entry_time", "entry_price", "stop", "target", "shares", "exit_time",
            "exit_price", "exit_reason", "ambiguous", "net_r"} <= row.keys()
    assert row["session"] == str(DAY) and row["direction"] == "long"
    assert rep["baseline"]["long"]["trades"] == 1 and rep["baseline"]["short"]["trades"] == 0
    assert rep["baseline"]["short"]["expectancy_r"] is None  # no trades, no number


def test_ambiguous_and_gap_lists():
    # entry bar 09:55 then a bar reaching stop (100) and target (104.5) at 10:00
    bars = session({**LONG, "10:00": ("102", "105", "99", "102")})
    rep = _report(bars)["baseline"]
    assert rep["counts"]["ambiguous_bars"] == 1
    assert rep["ambiguous_bars"][0]["session"] == str(DAY)
    gapped = session(LONG, omit=("10:00",))
    rep = _report(gapped)["baseline"]
    assert rep["counts"]["gaps"] == 1 and rep["gaps"][0]["missing"] == "2025-11-24T10:00:00-05:00"
    assert rep["long"]["trades"] == 0


def test_command_writes_both_runs_to_markdown_and_json(tmp_path, capsys):
    from barstore.download import save_bars
    from research.backtest import main
    from tests.test_trades import at

    store = tmp_path / "AAPL_5min.parquet"
    save_bars(store, session(LONG) + LATEST, fetched_at=at(DAY, "17:00"))
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    rep = json.loads((tmp_path / "out" / "AAPL_report.json").read_text())
    md = (tmp_path / "out" / "AAPL_report.md").read_text()
    # hand-worked in test_sensitivity_run_in_json_and_markdown: 30.98 / 99 = 0.31 and 29.66 / 99 = 0.30
    assert rep["baseline"]["long"]["expectancy_r"] == pytest.approx(30.98 / 99)
    assert rep["sensitivity"]["long"]["expectancy_r"] == pytest.approx(29.66 / 99)
    assert rep["baseline"]["trade_rows"][0]["entry_time"] == "2025-11-24T09:55:00-05:00"
    assert "| long | 1 | 1 | 0.31 [0.31, 0.31]" in md.split("## Sensitivity")[0]
    assert "| long | 1 | 1 | 0.30 [0.30, 0.30]" in md.split("## Sensitivity")[1]
    html = (tmp_path / "out" / "AAPL_report.html").read_text()
    base_html, sens_html = html.split('<section id="sensitivity">')
    assert "<td>0.31</td>" in base_html and "<td>0.30</td>" not in base_html
    assert "<td>0.30</td>" in sens_html and "$0.02/share" in sens_html
    assert "Sensitivity: slippage" not in capsys.readouterr().out.split("## Sensitivity")[0]


def test_drawdown_interval_keeps_loss_streaks_and_undefined_ratio_has_no_interval():
    streak = [1.0] * 50 + [-1.0] * 50  # chronological drawdown 50; iid mixing would give ~5-24
    lo, hi = bootstrap(streak, resamples=300)["max_drawdown_r"]
    assert hi >= 40
    rare = [2.0] * 99 + [-1.0]  # ~37% of resamples draw no loss: reward-to-risk undefined
    assert bootstrap(rare, resamples=300)["reward_to_risk"] is None


def test_bootstrap_resamples_whole_sessions_and_widens_interval():
    r = [x for i in range(100) for x in ([1.0, 1.0] if i % 2 else [-1.0, -1.0])]
    days = [i // 2 for i in range(200)]
    s = bootstrap(r, 1000, days=days)["expectancy_r"]
    t = bootstrap(r, 1000)["expectancy_r"]
    assert s[1] - s[0] > 1.2 * (t[1] - t[0])


def test_one_trade_per_session_matches_pre_change_per_trade_intervals():
    r = [1.0, -1.0, 2.0, -0.5, 0.3, -1.0, 1.5, -1.0, 0.8, -1.0]
    # Pinned from the per-trade bootstrap before this change (500 resamples, default seed).
    assert bootstrap(r, 500, days=list(range(10))) == {
        "expectancy_r": (-0.55, 0.74), "win_rate": (0.2, 0.8),
        "reward_to_risk": (0.6333333333333334, 2.1212121212121215), "max_drawdown_r": (1.0, 3.7)}


def test_unequal_sessions_weight_by_trades():
    from research.pool_verdict import session_bootstrap
    # Session a: 3 trades of +1; session b: 1 trade of -1. Only draws are (a,a)=1, (a,b)=0.5, (b,b)=-1 (total/trades).
    lo, hi = session_bootstrap([1.0, 1.0, 1.0, -1.0], ["a", "a", "a", "b"], 400)
    assert (lo, hi) == (-1.0, 1.0)


def test_direction_reports_distinct_sessions_and_pool_leaves_out_no_trade_sessions():
    from research.pool_verdict import session_bootstrap
    # Sessions with no trade never appear in `days`, so they cannot be drawn: 2 sessions, 3 trades.
    lo, hi = session_bootstrap([1.0, 1.0, -1.0], ["d1", "d1", "d2"], 200)
    assert (lo, hi) == (-1.0, 1.0)  # only d1 (avg 1) and d2 (avg -1) can be drawn: no zero-trade session
    from research.report import _direction
    from types import SimpleNamespace as NS
    t = lambda d, r: NS(net_r=r, signal=NS(session=d))
    out = _direction([t("d1", 1), t("d1", 1), t("d2", -1)], 50)
    assert (out["trades"], out["sessions"]) == (3, 2)
