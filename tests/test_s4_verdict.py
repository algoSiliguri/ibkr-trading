"""Strategy #4 verdict run (PRODUCT.md "Daily verdict rules v2"): rules on small fixtures, expected values by hand."""

import json
from datetime import date, datetime, time
from decimal import Decimal as D
from types import SimpleNamespace as NS

import exchange_calendars as xc
import pytest

import research.etf_dip as E
import research.s2_verdict as s2
import research.s4_verdict as v
from barstore.report import ET
from research.trades import load_costs
from tests.invariants.bar_builder import rebuild
from tests.invariants.bars import NEW_YORK, bar

COSTS = load_costs(4)
SESSIONS = tuple(d.date() for d in xc.get_calendar("XNYS").sessions_in_range("2024-01-02", "2025-06-30"))


def daily(s, price=100, volume=1_000_000):
    return rebuild(bar(datetime.combine(s, time(), NEW_YORK), *(D(price),) * 4), volume=D(volume))


def fund(days):
    return [daily(d) for d in days]


def fake(r, entry, exit_=None, hour=16):
    x = exit_ or entry
    t = datetime(x.year, x.month, x.day, hour, tzinfo=ET)
    return NS(net_r=D(str(r)), signal=NS(session=entry, symbol="S"), entry_session=entry, exit_session=x,
              exit_time=t, entry_time=datetime(entry.year, entry.month, entry.day, 9, 30, tzinfo=ET))


GOOD = {"trades": 200, "entry_days": 150, "average_r": 0.2, "ci_low": 0.05, "average_r_at_0_02": 0.1}
GOOD_AT = {"max_drawdown_r": 10.0, "longest_losing_streak": 5}
OK_DATA = {"missing_bar_share": 0.0}


# --- the verdict rule -----------------------------------------------------------------------------------------------


def test_at_least_100_trades_but_fewer_than_100_entry_days_is_no_verdict():
    d = v.decide({**GOOD, "trades": 150, "entry_days": 99}, GOOD_AT, OK_DATA)
    assert d["verdict"] == "No verdict" and "99 of 100 distinct entry days" in d["rule"]
    assert d["edge_rule_on_data_as_is"] == "met"
    assert v.decide({**GOOD, "entry_days": 100}, GOOD_AT, OK_DATA)["verdict"] == "Edge"
    assert v.decide({**GOOD, "trades": 99}, GOOD_AT, OK_DATA)["verdict"] == "No verdict"


def test_pooled_missing_bars_over_one_percent_is_no_verdict():
    assert v.decide(GOOD, GOOD_AT, {"missing_bar_share": 0.0101})["verdict"] == "No verdict"
    assert v.decide(GOOD, GOOD_AT, {"missing_bar_share": 0.01})["verdict"] == "Edge"


BAD_AT = {"max_drawdown_r": 20.5, "longest_losing_streak": 13}
AT_FAILURES = ["as-traded max drawdown 20.500R is above 20R", "as-traded longest losing streak 13 is above 12"]


@pytest.mark.parametrize("change, failure", [
    ({"average_r": 0.09}, "average net R 0.090 is below +0.10"),
    ({"ci_low": 0.0}, "95% CI lower bound 0.000 is not above 0"),
    ({"average_r_at_0_02": 0.0}, "average net R at $0.02/share 0.000 is not above 0"),
])
@pytest.mark.parametrize("at, at_failures", [(GOOD_AT, []), (BAD_AT, AT_FAILURES)])
def test_edge_failures_match_v1(change, failure, at, at_failures):
    """Expected failures are written out by hand from the v1 edge rule, not computed by the shared function."""
    d = v.decide({**GOOD, **change}, at, OK_DATA)
    assert d["verdict"] == "No edge" and d["edge_rule_failures"] == [failure, *at_failures]
    assert d["rule"] == failure


def test_drawdown_limit_is_inclusive_at_20r_and_streak_at_12():
    assert v.decide(GOOD, {"max_drawdown_r": 20.0, "longest_losing_streak": 12}, OK_DATA)["verdict"] == "Edge"
    assert v.decide(GOOD, {"max_drawdown_r": 20.0, "longest_losing_streak": 13}, OK_DATA)["verdict"] == "No edge"


# --- as-traded streak and drawdown ----------------------------------------------------------------------------------


def losing_days(n, extra_win_same_day=False):
    """n consecutive entry days, each with two trades: -1 and -1 (or -2 and +1.5 when `extra_win_same_day`: the day nets -0.5)."""
    days = SESSIONS[10:10 + n]
    return [t for d in days for t in ((fake(-2, d), fake(1.5, d)) if extra_win_same_day else (fake(-1, d), fake(-1, d)))]


def test_twelve_losing_entry_days_in_a_row_pass_and_thirteen_do_not_with_several_trades_a_day():
    twelve, thirteen = losing_days(12), losing_days(13)
    assert v.losing_entry_day_streak(twelve) == 12 and v.losing_entry_day_streak(thirteen) == 13
    assert len(twelve) == 24  # 24 losing trades is not what is counted
    streak = lambda ts: {**GOOD_AT, "longest_losing_streak": v.as_traded_stats(ts)["longest_losing_streak"]}
    assert v.decide(GOOD, streak(twelve), OK_DATA)["verdict"] == "Edge"
    assert v.decide(GOOD, streak(thirteen), OK_DATA)["rule"].startswith("as-traded longest losing streak 13")


def test_a_day_is_a_loss_by_its_total_not_by_its_trades():
    days = SESSIONS[10:14]
    trades = [fake(-3, days[0]), fake(1, days[0]),    # total -2: loss
              fake(-1, days[1]), fake(2, days[1]),    # total +1: win, breaks the run
              fake(-1, days[2]), fake(-1, days[3]), fake(2, days[3])]  # loss, then total 0: not a loss
    assert v.losing_entry_day_streak(trades) == 1


def test_drawdown_is_on_the_trade_by_trade_curve_not_merged_by_day():
    d1, d2 = SESSIONS[10], SESSIONS[11]
    # exit order: +5, -4, +4 (day d1 nets +5), then -3, +3 (day d2). Merged by day the curve is 5 then 5.
    trades = [fake(5, d1, d1, 10), fake(-4, d1, d1, 11), fake(4, d1, d1, 12), fake(-3, d2, d2, 10), fake(3, d2, d2, 11)]
    assert v.as_traded_stats(trades)["max_drawdown_r"] == 4.0  # peak 5, trough 1 (5 - 4); merged-by-day would give 0
    # exit order is by time, not by the order the trades are given
    assert v.as_traded_stats(list(reversed(trades)))["max_drawdown_r"] == 4.0
    r = [5, -4, 4, -3, 3]
    assert v.as_traded_stats(trades)["trades"] == len(r)


def test_stats_bootstrap_resamples_entry_days_and_counts_them():
    d1, d2 = SESSIONS[10], SESSIONS[11]
    base = [fake(1, d1), fake(1, d1), fake(-1, d2)]
    sens = [fake(0.5, d1), fake(0.5, d1), fake(-1.5, d2)]
    s = v.stats(base, sens, resamples=300)
    assert s["trades"] == 3 and s["entry_days"] == 2
    assert s["average_r"] == pytest.approx(1 / 3) and s["average_r_at_0_02"] == pytest.approx(-0.5 / 3)
    assert v.stats(base, sens, resamples=300) == s  # fixed seed


# --- missing bars: counted from each fund's first bar -----------------------------------------------------------------


def test_a_fund_is_counted_only_from_its_first_bar_so_eem_before_it_existed_is_not_missing():
    days = list(SESSIONS[:100])
    first_eem = days[60]
    actual = {"SPY": fund(days), "EEM": fund(days[60:])}
    adjusted = {"SPY": fund(days), "EEM": fund(days[60:])}
    m = v.missing_bar_stats(actual, adjusted, days)
    assert m["funds"]["EEM"]["days"] == 40 and m["funds"]["EEM"]["missing_count"] == 0
    assert m["funds"]["EEM"]["first_bar"] == str(first_eem)
    assert m["fund_days"] == 140 and m["missing"] == 0 and m["missing_bar_share"] == 0.0


def test_pooled_rate_counts_either_series_missing_over_all_fund_days():
    days = list(SESSIONS[:100])
    gone = days[50:53]  # three days missing the adjusted bar only
    actual = {"SPY": fund(days), "XLF": fund(days)}
    adjusted = {"SPY": fund(days), "XLF": [daily(d) for d in days if d not in gone]}
    m = v.missing_bar_stats(actual, adjusted, days)
    assert m["missing"] == 3 and m["fund_days"] == 200 and m["missing_bar_share"] == 3 / 200
    assert m["funds"]["XLF"]["missing"] == [str(d) for d in gone]
    # eligibility reads actual bars only (all present, $100M a day): from the 20th session on; the 3 adjusted holes are missing on eligible days
    assert m["eligible_days"] == 2 * 81 and m["eligible_missing"] == 3 and m["eligible_missing_share"] == 3 / 162


# --- the whole analysis -----------------------------------------------------------------------------------------------


def flat_market(first, last, funds=("SPY", "XLF")):
    days = [d for d in SESSIONS if first <= d <= last]
    return {s: fund(days) for s in funds}, {s: fund(days) for s in funds}


def test_heldout_cut_is_36_months_before_the_latest_session():
    assert v.heldout_start_for(date(2026, 12, 10)) == date(2023, 12, 10)
    assert v.heldout_start_for(date(2026, 2, 28)) == date(2023, 2, 28)
    assert v.heldout_start_for(date(2024, 2, 29)) == date(2021, 2, 28)


def test_analyze_refuses_any_bar_on_or_after_the_heldout_start():
    held = date(2025, 3, 3)
    actual, adjusted = flat_market(date(2024, 1, 2), held)  # last bar is the held-out start itself
    with pytest.raises(ValueError, match="held-out"):
        v.analyze(actual, adjusted, {}, (date(2024, 1, 2), date(2025, 2, 28)), held, COSTS, variants_tried=1, resamples=50)


def run(not_servable=None):
    held = date(2025, 3, 3)
    actual, adjusted = flat_market(date(2024, 1, 2), date(2025, 2, 28))
    return v.analyze(actual, adjusted, not_servable or {}, (date(2024, 1, 2), date(2025, 2, 28)), held, COSTS,
                     variants_tried=1, resamples=50), (actual, adjusted)


def test_report_carries_every_required_section_and_never_marks_heldout_as_run():
    rep, (actual, adjusted) = run()
    assert rep["heldout_run"] is False and rep["heldout_start"] == "2025-03-03" and rep["variant"] == 4
    assert rep["bootstrap"] == {"resamples": 50, "seed": v.SEED, "confidence": 0.95}
    for k in ("every_signal", "as_traded", "skips", "stress", "survivorship", "data", "verdict", "caveat"):
        assert k in rep
    for k in ("closed trades", "entry_days", "average_r_at_0_02", "ci_low"):
        assert k.replace("closed trades", "trades") in rep["every_signal"]
    assert {"max_drawdown_r", "longest_losing_streak", "ci_low", "average_r_at_0_02"} <= set(rep["as_traded"])
    sk = rep["skips"]
    assert {"skipped_signals_by_reason", "as_traded_not_taken_by_reason", "trade_gaps_by_reason",
            "excluded_days_by_reason", "open_at_window_end"} <= set(sk)
    scan = E.find_signals(actual, adjusted, COSTS, span=(date(2024, 1, 2), date(2025, 2, 28)))
    assert rep["stress"] == {"stress_days": len(scan.stress_days), "sigma_invalid_sessions": len(scan.sigma_invalid_days),
                             "few_prior_sessions": len(scan.few_prior_days),
                             "partial_lookback_sessions": scan.partial_lookback_count}
    assert rep["stress"]["few_prior_sessions"] > 0  # a flat 14-month market has no 202 prior values early on
    assert rep["verdict"]["verdict"] == "No verdict"  # no trades: insufficient sample
    json.dumps(rep)
    text = v.render_markdown(rep)
    for needle in ("Sessions excluded because today's σ is invalid", "fewer than 202 prior σ values", "Partial-lookback",
                   "Stress-on sessions", "$0.02", "Survivorship", "split-adjusted"):
        assert needle in text
    assert "<table>" in v.render_html(rep)


def test_survivorship_is_report_only_and_never_changes_the_verdict_or_data():
    base, _ = run()
    rep, _ = run({"EWK": "unservable: no contract"})
    assert rep["survivorship"]["unservable"] == {"EWK": "unservable: no contract"}
    assert "EWK" in v.render_markdown(rep)
    assert rep["verdict"] == base["verdict"] and rep["data"] == base["data"]
    assert not any("survivorship" in r for r in rep["verdict"]["all_rules"])


def test_a_fund_with_no_recent_bar_is_listed_as_stale_not_closed_without_fill_in():
    held = date(2025, 3, 3)
    actual, adjusted = flat_market(date(2024, 1, 2), date(2025, 2, 28))
    cut = date(2024, 6, 28)
    for book in (actual, adjusted):
        book["XLF"] = [b for b in book["XLF"] if b.date.astimezone(ET).date() <= cut]
    rep = v.analyze(actual, adjusted, {}, (date(2024, 1, 2), date(2025, 2, 28)), held, COSTS, variants_tried=1, resamples=50)
    assert rep["survivorship"]["no_recent_bar"] == {"XLF": "last bar 2024-06-28; closure not verified"}
    assert "closed" not in rep["survivorship"]
    assert rep["data"]["per_fund"]["XLF"]["missing_count"] == len([d for d in SESSIONS if date(2024, 6, 28) < d <= date(2025, 2, 28)])


def test_worked_market_runs_end_to_end_with_sensitivity_and_as_traded_beside_every_signal():
    from tests.invariants.test_s4_invariants import day, world
    actual, adjusted = world()  # one fund signals on T, enters T+1, exits on a close within the window
    rep = v.analyze(actual, adjusted, {}, (day(-3), day(11)), day(12), COSTS, variants_tried=1, resamples=50)
    m, at = rep["every_signal"], rep["as_traded"]
    assert (m["trades"], m["entry_days"], at["trades"], at["entry_days"]) == (1, 1, 1, 1)
    assert m["average_r_at_0_02"] < m["average_r"]  # twice the slippage costs more
    assert m["ci_low"] == m["ci_high"] == m["average_r"]  # one entry day: every resample is that day
    assert rep["stress"]["stress_days"] > 0 and rep["skips"]["signals"] >= 1
    assert rep["verdict"]["verdict"] == "No verdict" and "1 of 100 closed trades" in rep["verdict"]["rule"]


# --- review follow-ups ------------------------------------------------------------------------------------------------


def test_drawdown_of_exactly_20r_passes_through_as_traded_stats():
    d = SESSIONS[10]
    trades = [fake("-0.01", d, d, 10), fake("-16.01", d, d, 11), fake("-3.98", d, d, 12)]
    at = v.as_traded_stats(trades)
    assert at["max_drawdown_r"] == 20.0
    assert v.decide(GOOD, {**at, "longest_losing_streak": 1}, OK_DATA)["verdict"] == "Edge"


def test_drawdown_only_just_above_20r_is_no_edge_with_the_drawdown_reason():
    d = v.decide(GOOD, {"max_drawdown_r": 20.01, "longest_losing_streak": 1}, OK_DATA)
    assert d["verdict"] == "No edge" and len(d["edge_rule_failures"]) == 1 and "drawdown" in d["rule"]


def test_bootstrap_resamples_whole_entry_days_not_trades():
    d1, d2 = SESSIONS[10], SESSIONS[11]
    base = [fake(1, d1), fake(1, d1), fake(1, d1), fake(-1, d2)]
    s = v.stats(base, base, resamples=2000)
    # two entry days: day 1 averages +1, day 2 averages -1. Resampling days gives only 4 draws of 2 days:
    # (d1,d1) = +1, (d1,d2) = 0.5, (d2,d2) = -1 (never -0.5 or 0), so the lower bound is -1 and the upper +1.
    assert (s["ci_low"], s["ci_high"]) == (pytest.approx(-1.0), pytest.approx(1.0))
    # trade-level resampling of the same four trades could not reach -1 with these tails (it gives 0.5 mean values too)
    assert s["reward_to_risk"] == pytest.approx(1.0)


def test_reward_to_risk_is_reported_and_unavailable_without_losses_or_wins():
    d1, d2 = SESSIONS[10], SESSIONS[11]
    s = v.stats([fake(2, d1), fake(-1, d2)], [fake(2, d1), fake(-1, d2)], resamples=20)
    assert s["reward_to_risk"] == pytest.approx(2.0)
    assert v.stats([fake(2, d1)], [fake(2, d1)], resamples=20)["reward_to_risk"] is None
    assert v.stats([], [], resamples=20)["reward_to_risk"] is None
    rep, _ = run()
    assert "reward_to_risk" in rep["every_signal"] and "reward_to_risk" in rep["as_traded"]
    assert "reward-to-risk" in v.render_markdown(rep)


def test_trades_cannot_enter_after_the_reported_end_of_the_analysis():
    from tests.invariants.test_s4_invariants import day, world
    actual, adjusted = world()
    rep = v.analyze(actual, adjusted, {}, (day(-3), day(0)), day(12), COSTS, variants_tried=1, resamples=50)
    assert rep["every_signal"]["trades"] == 0 and rep["as_traded"]["trades"] == 0
    assert rep["skips"]["signals"] >= 1


def test_the_capped_run_reports_its_own_skips_and_gaps_apart_from_open_positions():
    rep, _ = run()
    sk = rep["skips"]
    for k in ("as_traded_skipped_signals_by_reason", "as_traded_skipped_signals_total", "as_traded_trade_gaps_by_reason",
              "as_traded_trade_gaps_total", "as_traded_trade_gaps", "as_traded_open_at_window_end"):
        assert k in sk
    text = v.render_markdown(rep)
    assert "As-traded run, skipped signals" in text and "As-traded run, trade gaps" in text


def test_the_variant_count_comes_from_the_caller_not_the_registry_file():
    held = date(2025, 3, 3)
    actual, adjusted = flat_market(date(2024, 1, 2), date(2025, 2, 28))
    rep = v.analyze(actual, adjusted, {}, (date(2024, 1, 2), date(2025, 2, 28)), held, COSTS, variants_tried=7,
                    resamples=50)
    assert rep["variants_tried"] == 7


def test_development_end_is_the_last_session_before_the_heldout_start_even_when_the_last_bars_are_missing():
    actual, _ = flat_market(date(2024, 1, 2), date(2025, 2, 20))
    assert v.development_end(actual, date(2025, 3, 3)) == date(2025, 2, 28)
