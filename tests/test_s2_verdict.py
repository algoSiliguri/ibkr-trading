"""Strategy #2 verdict run (PRODUCT.md "Decision rules (strategy #2 verdict)"): rules on small fixtures, expected values by hand."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import research.s2_verdict as v
from barstore.report import ET
from research.trades import load_costs
from scripts import hub
from tests.pullback_market import T_MON, Market

COSTS = load_costs(2)
NOEARN = {"members": 1, "no_cik": [], "thin": []}
SPELLS = [("XYZ", None, None)]


def run(m: Market, heldout=date(2025, 7, 1), filings=None, spells=SPELLS, not_servable=None, earnings=NOEARN,
        keep_before_heldout=True):
    actual, adjusted = m.actual(), m.adjusted()
    if keep_before_heldout:
        cut = lambda bs: [b for b in bs if b.date.astimezone(ET).date() < heldout]
        actual, adjusted = {k: cut(b) for k, b in actual.items()}, {k: cut(b) for k, b in adjusted.items()}
    return v.analyze(actual, adjusted, spells, not_servable or {}, filings or {}, earnings, (m.T, m.T), heldout, COSTS,
                     resamples=200)


def fake(r, session, entry=None, exit_=None):
    sig = NS(session=session, symbol="S")
    e = entry or session + timedelta(days=1)
    x = exit_ or e + timedelta(days=3)
    t = datetime(x.year, x.month, x.day, 16, tzinfo=ET)
    return NS(net_r=r, signal=sig, entry_session=e, exit_session=x, exit_time=t, entry_time=t)


def ok_data(**kw):
    return {"missing_bar_share": 0.0, "earnings_thin_share": 0.0, "earnings_thin_members": 0, "members": 500, **kw}


def ok_surv(**kw):
    return {"not_servable_share": 0.0, "not_servable_member_days": 0, "fill_in": {"passes": True}, **kw}


GOOD = {"trades": 200, "average_r": 0.2, "ci_low": 0.05, "average_r_at_0_02": 0.1}
GOOD_AT = {"max_drawdown_r": 10.0, "longest_losing_streak": 5}


# --- the verdict rule ------------------------------------------------------------------------------------------------


def test_edge_needs_every_part_and_no_edge_names_the_first_failure():
    assert v.decide(GOOD, GOOD_AT, ok_surv(), ok_data())["verdict"] == "Edge"
    for change, text in (({"average_r": 0.09}, "below +0.10"), ({"ci_low": 0.0}, "lower bound"),
                         ({"average_r_at_0_02": 0.0}, "$0.02")):
        d = v.decide({**GOOD, **change}, GOOD_AT, ok_surv(), ok_data())
        assert d["verdict"] == "No edge" and text in d["rule"]
    for at, text in (({"max_drawdown_r": 20.5}, "drawdown"), ({"longest_losing_streak": 13}, "streak")):
        d = v.decide(GOOD, {**GOOD_AT, **at}, ok_surv(), ok_data())
        assert d["verdict"] == "No edge" and text in d["rule"]
    assert v.decide(GOOD, {"max_drawdown_r": 20.0, "longest_losing_streak": 12}, ok_surv(), ok_data())["verdict"] == "Edge"


@pytest.mark.parametrize("surv, data, text", [
    ({}, {"missing_bar_share": 0.0101}, "missing daily bars"),
    ({}, {"earnings_thin_share": 0.021, "earnings_thin_members": 11}, "Item 2.02"),
    ({"not_servable_share": 0.031, "not_servable_member_days": 31}, {}, "not-servable"),
    ({"fill_in": {"passes": False}}, {}, "-1R"),
])
def test_data_and_survivorship_limits_give_no_verdict_even_with_an_edge(surv, data, text):
    d = v.decide(GOOD, GOOD_AT, ok_surv(**surv), ok_data(**data))
    assert d["verdict"] == "No verdict" and text in d["rule"]


def test_limits_are_inclusive_and_few_trades_give_no_verdict():
    d = v.decide(GOOD, GOOD_AT, ok_surv(not_servable_share=0.03), ok_data(missing_bar_share=0.01, earnings_thin_share=0.02))
    assert d["verdict"] == "Edge"
    d = v.decide({**GOOD, "trades": 99}, GOOD_AT, ok_surv(), ok_data())
    assert d["verdict"] == "No verdict" and "99 of 100" in d["rule"]


def test_no_verdict_still_lists_every_triggered_rule_and_the_edge_rule_on_the_data_as_is():
    d = v.decide({**GOOD, "average_r": 0.0}, GOOD_AT, ok_surv(not_servable_share=0.2, not_servable_member_days=9),
                 ok_data(missing_bar_share=0.5))
    assert len(d["all_rules"]) == 2 and d["rule"] == d["all_rules"][0] and d["edge_rule_on_data_as_is"] == "not met"


# --- survivorship -----------------------------------------------------------------------------------------------


def test_fill_in_adds_expected_missing_trades_at_minus_one_r():
    trades = [fake(0.5, date(2025, 1, 1) + timedelta(days=i)) for i in range(100)]
    f = v.fill_in(trades, trades, missing_days=100, servable_days=1000, resamples=200)
    assert f["added_trades"] == 10  # 100 missing days x (100 trades / 1000 evaluated days)
    assert f["average_r"] == pytest.approx((100 * 0.5 - 10) / 110)  # 0.3636
    assert f["average_r_at_0_02"] == pytest.approx(40 / 110) and f["passes"]
    bad = v.fill_in(trades, trades, missing_days=600, servable_days=1000, resamples=200)
    assert bad["added_trades"] == 60 and bad["average_r"] == pytest.approx(-10 / 160) and not bad["passes"]


# --- as-traded metrics --------------------------------------------------------------------------------------------


def test_as_traded_drawdown_losing_streak_and_worst_month():
    rs = [1, -1, -1, -1, 2, -1, -1]
    days = [date(2025, 1, 6) + timedelta(days=7 * i) for i in range(7)]  # exits Jan 9, 16, 23, 30, Feb 6, 13, 20
    a = v.as_traded_stats([fake(r, d) for r, d in zip(rs, days)])
    assert a["longest_losing_streak"] == 3
    assert a["max_drawdown_r"] == pytest.approx(3.0)  # peak +1, trough -2
    assert (a["worst_month"], a["worst_month_r"]) == ("2025-01", pytest.approx(-2.0))  # +1 -1 -1 -1; Feb: +2 -1 -1 = 0


# --- skips by reason ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("reason, label", [
    ("Item 2.02 filing accepted 2025-06-03 16:01 in the 5 sessions to 2025-06-06", "event filter: filing in the last 5 sessions"),
    ("predicted Item 2.02 on 2025-06-10 (window of 5 sessions either side) overlaps", "event filter: predicted filing window overlaps the trade"),
    ("entry day 2025-06-13 is a Friday: entries are Monday to Thursday", "entry day is Friday"),
    ("entry open 99 is at or above the 5-day average 100: target already reached", "entry skipped: open at or above the 5-day average (target already reached)"),
    ("entry open 90 is at or below the stop 95: gap of more than 2 ATR", "entry skipped: open at or below the stop (gap over 2 ATR)"),
    ("12 missing or unusable bars among the 200 sessions to 2025-06-06", "excluded day: missing or unusable bar in the 200-session window"),
])
def test_reasons_group_without_their_dates_and_numbers(reason, label):
    assert v.category(reason) == label


# --- the whole analysis on a fixture ------------------------------------------------------------------------------


def test_analysis_counts_the_trade_and_marks_the_held_out_period_unrun():
    rep = run(Market(T_MON))
    assert rep["every_signal"]["trades"] == 1 and rep["heldout_run"] is False
    assert rep["verdict"]["verdict"] == "No verdict" and "1 of 100" in rep["verdict"]["all_rules"][-1]
    assert rep["every_signal"]["holding_days"] == 3  # entered Tue 10th, time stop on the 4th session, Fri 13th
    assert rep["data"]["missing_bar_share"] == 0.0 and rep["survivorship"]["not_servable_member_days"] == 0


def test_bars_from_the_held_out_start_are_refused():
    with pytest.raises(ValueError, match="held-out"):
        run(Market(T_MON), keep_before_heldout=False, heldout=T_MON + timedelta(days=2))


def test_a_signal_whose_trade_could_still_be_open_at_the_held_out_start_is_left_out_and_counted():
    m = Market(T_MON)
    rep = run(m, heldout=m.day(3))  # T_MON entry is T+1, last exit T+4: reaches the held-out period
    assert rep["every_signal"]["trades"] == 0 and rep["skips"]["left_out_window_reaches_heldout"] == 1
    assert run(m, heldout=m.day(5))["every_signal"]["trades"] == 1  # last possible exit T+4 is before the start


def test_a_filing_the_schedule_missed_stays_in_the_results_and_is_reported_on_its_own():
    m = Market(T_MON)
    f = datetime(2025, 6, 11, 16, 5, tzinfo=ET)  # accepted after T's close, while the trade is open
    rep = run(m, filings={"XYZ": [f]})
    assert rep["every_signal"]["trades"] == 1
    assert rep["events"]["unscheduled_trades"] == 1 and rep["events"]["unscheduled_average_r"] == rep["every_signal"]["average_r"]
    assert rep["events"]["kept_in_results"] is True


def test_not_servable_member_days_are_counted_and_listed():
    spells = SPELLS + [("GONE", None, date(2025, 6, 10))]  # a member on T, with no bars
    rep = run(Market(T_MON), spells=spells, not_servable={"GONE": "delisted"})
    s = rep["survivorship"]
    assert (s["member_days"], s["not_servable_member_days"], s["not_servable_share"]) == (2, 1, 0.5)
    assert s["not_servable"] == {"GONE": {"member_days": 1, "reason": "delisted"}}


def test_today_list_run_is_reported_beside_the_point_in_time_run():
    spells = [("XYZ", date(2025, 6, 10), None)]  # joins after T: a signal only on today's list, not point in time
    rep = run(Market(T_MON), spells=spells)
    assert rep["every_signal"]["trades"] == 0
    assert rep["survivorship"]["today_list"]["trades"] == 1 and rep["survivorship"]["today_list"]["symbols"] == 1


def test_earnings_coverage_share_counts_members_with_no_cik_or_thin_filings():
    rep = run(Market(T_MON), earnings={"members": 10, "no_cik": ["A"], "thin": ["B"]})
    assert rep["data"]["earnings_thin_share"] == pytest.approx(0.2) and "Item 2.02" in "".join(rep["verdict"]["all_rules"])


# --- outputs ----------------------------------------------------------------------------------------------------


def test_reports_render_every_section_and_the_hub_reads_the_json():
    rep = run(Market(T_MON))
    md, html = v.render_markdown(rep), v.render_html(rep)
    for part in ("Every-signal results", "As-traded run", "Skips and exclusions", "Survivorship", "Events", "Data",
                 "Verdict: No verdict"):
        assert part in md and part in html
    assert "<script" not in html and "http" not in html
    row = hub.parse_report("docs/reports/x.json", json.dumps(rep), "2026-12-07T10:00:00-05:00")
    assert "error" not in row and row["long"]["trades"] == 1 and row["held_out"] is False


def test_held_out_start_is_12_months_before_the_last_stored_session_and_the_run_never_records_a_held_out_run():
    assert v.heldout_start_for(date(2026, 12, 4)) == date(2025, 12, 4)
    assert v.months_before(date(2026, 3, 31), 1) == date(2026, 2, 28)
    assert "record_heldout_run" not in Path(v.__file__).read_text()


def test_a_filing_before_the_entry_open_is_not_a_filing_during_the_trade():
    rep = run(Market(T_MON), filings={"XYZ": [datetime(2025, 6, 10, 8, 0, tzinfo=ET)]})  # after T's close, before entry
    assert rep["every_signal"]["trades"] == 1 and rep["events"]["unscheduled_trades"] == 0


def test_fill_in_with_nothing_to_add_does_not_block_a_verdict():
    trades = [fake(-0.5, date(2025, 1, 1) + timedelta(days=i)) for i in range(120)]  # a losing strategy
    f = v.fill_in(trades, trades, missing_days=0, servable_days=1000, resamples=200)
    assert f["added_trades"] == 0 and f["passes"]
    d = v.decide(v.stats(trades, trades, 200), GOOD_AT, ok_surv(fill_in=f), ok_data())
    assert d["verdict"] == "No edge"  # not "No verdict": survivorship is not what decides it


def test_fill_in_rate_counts_data_gap_trades_as_observed_signals():
    trades = [fake(0.5, date(2025, 1, 1) + timedelta(days=i)) for i in range(100)]
    f = v.fill_in(trades, trades, missing_days=100, servable_days=1000, resamples=200, observed=150)
    assert f["added_trades"] == 15 and (f["trades"], f["sessions"]) == (115, 100)


def test_fill_in_fails_when_added_losses_break_as_traded_limits():
    trades = [fake(0.5, date(2025, 1, 1) + timedelta(days=i)) for i in range(100)]
    ok = v.fill_in(trades, trades, missing_days=100, servable_days=1000, resamples=200, limited=trades)
    assert ok["passes"] and ok["stress_longest_losing_streak"] == 1
    # 30 added -1R losses on 5 limited trades: expectancy is fine on the 100 trades, but the limited run's drawdown is far past 20R
    few = trades[:5]
    bad = v.fill_in(trades, trades, missing_days=300, servable_days=1000, resamples=200, limited=few)
    assert bad["added_trades"] == 30 and bad["stress_max_drawdown_r"] > v.EDGE_MAX_DRAWDOWN_R and not bad["passes"]
