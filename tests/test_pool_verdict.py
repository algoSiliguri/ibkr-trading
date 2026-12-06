"""Pool verdict, worked by hand (see each test)."""

import json

from research.pool_verdict import GAP_LIMIT, build_pool, verdict, verdict_with_check
from research.trades import simulate_trades
from research.signals import find_signals
from tests.test_trades import COSTS, DAY, LATEST, LONG, QUIET, session

N = 50  # resamples: enough for these constructed samples
EDGE = [1.0] * 150 + [-0.5] * 50  # mean 0.625, CI far above 0


def test_edge():
    v = verdict(EDGE, EDGE, 0, 1000, N)
    assert v["verdict"] == "Edge" and v["ci_low"] > 0


def test_positive_average_with_lower_bound_at_zero_is_no_edge():
    # 3 winners in 200: average 0.015; a resample has no winner with chance 0.985**200 ~ 4.9% > 2.5%
    r = [1.0] * 3 + [0.0] * 197  # P(no winner) = 0.985**200 ~ 0.049 > 2.5%
    v = verdict(r, r, 0, 1000, 400)
    assert v["average_r"] > 0 and v["ci_low"] == 0
    assert v["verdict"] == "No edge"


def test_negative_pool_is_no_edge():
    r = [-1.0] * 150 + [0.5] * 50
    assert verdict(r, r, 0, 1000, N)["verdict"] == "No edge"


def test_the_two_cent_condition_alone_turns_edge_into_no_edge():
    worse = [x - 1.0 for x in EDGE]  # average -0.375 at $0.02
    assert verdict(EDGE, EDGE, 0, 1000, N)["verdict"] == "Edge"
    v = verdict(EDGE, worse, 0, 1000, N)
    assert v["ci_low"] > 0 and v["verdict"] == "No edge"
    assert "$0.02" in v["reason"]


def test_gap_rule_at_exactly_five_percent_and_just_above():
    assert GAP_LIMIT == 0.05
    assert verdict(EDGE, EDGE, 50, 1000, N)["verdict"] == "Edge"  # exactly 5%
    v = verdict(EDGE, EDGE, 51, 1000, N)  # 5.1%
    assert v["verdict"] == "No verdict" and "gaps" in v["reason"]


def test_fewer_than_100_trades_is_no_verdict():
    assert verdict([1.0] * 99, [1.0] * 99, 0, 1000, N)["verdict"] == "No verdict"


def test_ambiguous_check_flags_a_flip():
    flip = verdict_with_check([0.0] * 200, [0.0] * 200, EDGE, EDGE, 0, 1000, N)
    assert flip["verdict"] == "No edge"
    assert flip["ambiguous_check"]["changed"] and flip["ambiguous_check"]["verdict"] == "Edge"
    same = verdict_with_check(EDGE, EDGE, EDGE, EDGE, 0, 1000, N)
    assert not same["ambiguous_check"]["changed"]


def test_simulation_counts_ambiguous_bar_as_target():
    # entry 101.50, stop 100, target 104.50; the 10:00 bar reaches both
    bars = session({**LONG, "10:00": ("102", "105", "99.5", "102")}) + LATEST
    sig = find_signals(bars).signals
    stop = simulate_trades(bars, sig, COSTS).trades[0]
    tgt = simulate_trades(bars, sig, COSTS, ambiguous_as_target=True).trades[0]
    assert (stop.exit_reason, tgt.exit_reason) == ("stop", "target")
    assert stop.ambiguous and tgt.net_r > 0 > stop.net_r


LOSS = [-1.0] * 150 + [0.5] * 50  # No edge


def _run(sym, base, gaps=0, sessions=1000, short=None):
    mk = lambda b: {"base": b, "sens": b, "amb_base": b, "amb_sens": b}
    days = lambda b: {"base": list(range(len(b))), "amb_base": list(range(len(b)))}
    return {"report": {"symbol": sym}, "sessions": sessions, "days": {"long": days(base), "short": days(short if short is not None else base)}, "gap_days": {"long": gaps, "short": gaps},
            "r": {"long": mk(base), "short": mk(short if short is not None else base)}}


POOL = {"AAA", "BBB"}


def test_pool_shape_has_verdict_and_per_stock_rows():
    pool = build_pool([_run("AAA", EDGE[:100], short=LOSS[:100]), _run("BBB", EDGE[100:], short=LOSS[100:])], N, POOL)
    json.dumps(pool)
    assert pool["long"]["verdict"] == "Edge" and pool["short"]["verdict"] == "No edge"
    assert [s["symbol"] for s in pool["short"]["per_stock"]] == ["AAA", "BBB"]
    assert pool["short"]["per_stock"][0]["average_r"] == -1.0
    assert "Survivorship" in pool["survivorship_note"]
    assert [s["symbol"] for s in pool["long"]["per_stock"]] == ["AAA", "BBB"]
    assert pool["long"]["trades"] == 200


def test_single_symbol_is_a_pipeline_check():
    pool = build_pool([_run("AAPL", EDGE)], N, POOL)
    assert pool["single_symbol"] and pool["long"]["verdict"] == "No verdict"
    assert pool["long"]["reason"] == "pipeline check, no verdict"


def test_json_and_html_carry_the_pooled_verdict_and_per_stock_rows():
    from research.html_report import render_html, render_pool_html
    from research.pool_verdict import build_pool_report
    rep = build_pool_report([_run("AAA", EDGE[:100], short=LOSS[:100]), _run("BBB", EDGE[100:], short=LOSS[100:])],
                            1, 2, N, POOL)
    assert rep["pool"]["short"]["verdict"] == "No edge" and rep["pool"]["long"]["verdict"] == "Edge"
    assert set(rep["pool"]["long"]) >= {"verdict", "per_stock", "ambiguous_check", "ci_low", "gap_share"}
    html = render_pool_html(rep)
    assert "Short: <span" in html and ">No edge<" in html
    assert "Long: <span" in html and ">Edge<" in html and "AAA" in html and "BBB" in html and "Survivorship" in html
    single = build_pool_report([_run("AAPL", EDGE)], 1, 1, N, POOL)
    assert "pipeline check, no verdict" in render_pool_html(single)


def test_single_symbol_report_page_says_pipeline_check():
    from research.html_report import render_html
    from tests.test_html_report import REP
    html = render_html({**REP, "pool": build_pool([_run("AAPL", EDGE)], N, POOL)})
    assert "pipeline check, no verdict" in html


def test_only_the_committed_pool_gets_a_verdict():
    sub = build_pool([_run("AAA", EDGE)], N, POOL)  # a subset of the pool
    two = build_pool([_run("AAA", EDGE), _run("ZZZ", EDGE)], N, POOL)  # not the pool
    for p in (sub, two):
        for d in ("long", "short"):
            assert p[d]["verdict"] == p[d]["decision"] == p[d]["ambiguous_check"]["verdict"] == "No verdict"
    assert "not the committed pool" in two["long"]["reason"]


def test_flipping_ambiguity_makes_the_decision_pending():
    r = _run("AAA", [0.0] * 200)
    r["r"]["long"]["amb_base"] = r["r"]["long"]["amb_sens"] = EDGE
    long = build_pool([r], N, {"AAA"})["long"]
    assert long["verdict"] == "No edge" and long["decision"].startswith("Pending")


def test_gap_days_count_missing_opening_range_and_entry_bars():
    from research.backtest import _gap_days
    from research.signals import SignalScan
    bars = session(LONG, omit=("09:55",)) + session({}, day=DAY.replace(day=25), omit=("09:35",)) + LATEST
    scan = find_signals(bars, span=(DAY, DAY.replace(day=25)))
    run = simulate_trades(bars, scan.signals, COSTS)
    assert _gap_days(scan, run) == {"long": 2, "short": 1}  # day 2 lost both directions; day 1 its long entry bar


def test_empty_symbols_is_refused_before_anything_runs():
    import pytest
    from research.backtest import main
    for arg in ("", ",", " , "):
        with pytest.raises(SystemExit, match="empty"):
            main(["--symbols", arg, "--held-out"])


def test_missing_leading_history_counts_as_gap_days_not_a_refusal():
    from datetime import timedelta
    from research.backtest import _gap_days
    bars = session(LONG) + LATEST
    start = DAY - timedelta(days=7)  # the pool starts a week before the store: 5 NYSE sessions missing
    scan = find_signals(bars, span=(start, DAY))
    run = simulate_trades(bars, scan.signals, COSTS)
    gaps = _gap_days(scan, run)
    assert gaps["short"] >= 5 and gaps["long"] >= 5


def test_ci_resamples_whole_sessions_not_trades():
    # 100 sessions, 2 trades each in the same session: +1/+1 or -1/-1. Per-trade resampling sees 200 independent
    # draws; sessions see 100, so the interval is wider (by hand: sd of mean = 1/sqrt(100) vs 1/sqrt(200)).
    from research.pool_verdict import session_bootstrap
    r = [x for i in range(100) for x in ([1.0, 1.0] if i % 2 else [-1.0, -1.0])]
    days = [i // 2 for i in range(200)]
    lo, hi = session_bootstrap(r, days, 2000)
    lo1, hi1 = session_bootstrap(r, list(range(200)), 2000)
    assert hi - lo > 1.2 * (hi1 - lo1)
    assert lo < 0 < hi


def test_distinct_sessions_are_counted_across_stocks():
    a, b = _run("AAA", EDGE[:100]), _run("BBB", EDGE[100:])
    assert build_pool([a, b], N, POOL)["long"]["sessions"] == 100  # both stocks trade the same 100 days
