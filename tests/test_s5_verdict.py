"""Strategy #5 verdict run (PRODUCT.md "Daily verdict rules v3"): rules and diagnostics on small fixtures, expected
values worked out by hand."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal as D
from types import SimpleNamespace as NS

import pytest

import research.s5_verdict as v
from barstore.daily import daily_store, save_daily
from barstore.report import ET
from research.trades import load_costs
from tests.invariants.bar_builder import make_daily_bar
from tests.test_cross_asset_trend import T, day, market

COSTS = load_costs(5)

GOOD = {"trades": 200, "entry_days": 150, "average_r": 0.2, "ci_low": 0.05, "average_r_at_0_02": 0.1}
OK_DATA = {"missing_bar_share": 0.0}


def fake(r, entry, symbol="SPY", exit_=None, shares=10, risk=D(10), price=D(100), exit_hour=16, dividend=D(0)):
    x = exit_ or entry
    return NS(net_r=D(str(r)), signal=NS(session=entry, symbol=symbol), entry_session=entry, exit_session=x,
              dividend_per_share=dividend,
              entry_time=datetime(entry.year, entry.month, entry.day, 9, 30, tzinfo=ET),
              exit_time=datetime(x.year, x.month, x.day, exit_hour, 0 if exit_hour != 9 else 30, tzinfo=ET),
              shares=shares, risk=risk, risk_dollars=shares * risk, entry_price=price)


# --- AC1: the v3 verdict ---------------------------------------------------------------------------------------------


def test_good_results_are_an_edge_whatever_the_as_traded_drawdown_and_streak():
    """v3: drawdown and losing streak are reported, never pass/fail (v2 would fail both of these)."""
    d = v.decide(GOOD, {"max_drawdown_r": 55.0, "longest_losing_streak": 40}, OK_DATA)
    assert d["verdict"] == "Edge" and d["all_rules"] == [] and d["edge_rule_failures"] == []


@pytest.mark.parametrize("change, failure", [
    ({"average_r": 0.099}, "average net R 0.099 is below +0.10"),
    ({"ci_low": 0.0}, "95% CI lower bound 0.000 is not above 0"),
    ({"average_r_at_0_02": 0.0}, "average net R at $0.02/share 0.000 is not above 0"),
])
def test_each_part_of_the_edge_test_fails_on_its_own(change, failure):
    d = v.decide({**GOOD, **change}, {"max_drawdown_r": 1.0, "longest_losing_streak": 1}, OK_DATA)
    assert (d["verdict"], d["rule"], d["edge_rule_failures"]) == ("No edge", failure, [failure])


def test_edge_bounds_are_inclusive_at_0_10_and_strict_at_0():
    assert v.decide({**GOOD, "average_r": 0.10}, {}, OK_DATA)["verdict"] == "Edge"
    assert v.decide({**GOOD, "ci_low": 1e-9, "average_r_at_0_02": 1e-9}, {}, OK_DATA)["verdict"] == "Edge"


@pytest.mark.parametrize("change, rule", [
    ({"trades": 99}, "insufficient sample: 99 of 100 closed trades"),
    ({"entry_days": 99}, "insufficient sample: 99 of 100 distinct entry days"),
])
def test_the_sample_gate_needs_100_trades_and_100_entry_days(change, rule):
    d = v.decide({**GOOD, **change}, {}, OK_DATA)
    assert (d["verdict"], d["rule"], d["edge_rule_on_data_as_is"]) == ("No verdict", rule, "met")
    assert v.decide({**GOOD, "trades": 100, "entry_days": 100}, {}, OK_DATA)["verdict"] == "Edge"


def test_the_missing_bar_gate_blocks_above_1_percent_only():
    d = v.decide(GOOD, {}, {"missing_bar_share": 0.0101})
    assert d["verdict"] == "No verdict" and d["rule"].startswith("data: missing bars are 1.010% of fund-days")
    assert v.decide(GOOD, {}, {"missing_bar_share": 0.01})["verdict"] == "Edge"


def test_a_blocked_run_still_reports_the_edge_test_on_the_data_as_is():
    d = v.decide({**GOOD, "trades": 50, "average_r": 0.0}, {}, OK_DATA)
    assert d["verdict"] == "No verdict" and d["edge_rule_on_data_as_is"] == "not met"
    assert d["edge_rule_failures"] == ["average net R 0.000 is below +0.10"]


def test_the_missing_bar_gate_counts_post_2002_fund_days_and_reports_the_whole_window():
    """SPY from 2001-12-03: 20 December 2001 sessions with 5 missing, then January 2002 complete (21 sessions)."""
    import exchange_calendars as xc
    from tests.invariants.bar_builder import rebuild
    from tests.invariants.bars import NEW_YORK, bar
    days = [d.date() for d in xc.get_calendar("XNYS", start="2001-01-01").sessions_in_range("2001-12-03", "2002-01-31")]
    gone = set(days[3:8])
    bars = [rebuild(bar(datetime.combine(d, time(), NEW_YORK), *(D(100),) * 4), volume=D(1_000_000))
            for d in days if d not in gone]
    data, _ = v.missing_data({"SPY": bars}, {"SPY": list(bars)}, days)
    jan = [d for d in days if d.year == 2002]
    assert (data["fund_days"], data["missing_bar_fund_days"], data["missing_bar_share"]) == (len(jan), 0, 0.0)
    assert data["whole_window"] == {"fund_days": len(days), "missing": 5, "missing_bar_share": 5 / len(days)}
    assert v.decide(GOOD, {}, data)["verdict"] == "Edge"  # 5 / 41 = 12% before 2002 does not block


# --- AC2: the held-out period is never read ----------------------------------------------------------------------------


def test_the_heldout_start_is_36_months_before_the_latest_stored_session():
    assert v.heldout_start_for(date(2026, 12, 15)) == date(2023, 12, 15)
    assert v.heldout_start_for(date(2026, 2, 28)) == date(2023, 2, 28)


def test_analyze_refuses_any_bar_on_or_after_the_heldout_start():
    a, j = market(SPY={})
    heldout = day(5)
    a_dev = {s: [b for b in bs if b.date.astimezone(ET).date() < heldout] for s, bs in a.items()}
    j_dev = {s: [b for b in bs if b.date.astimezone(ET).date() < heldout] for s, bs in j.items()}
    span = (day(-300), day(4))
    with pytest.raises(ValueError, match="held-out start"):
        v.analyze(a, j_dev, {}, span, heldout, COSTS, (5, 2), resamples=50)
    with pytest.raises(ValueError, match="held-out start"):
        v.analyze(a_dev, j, {}, span, heldout, COSTS, (5, 2), resamples=50)
    rep = v.analyze(a_dev, j_dev, {}, span, heldout, COSTS, (5, 2), resamples=50)
    assert rep["heldout_start"] == str(heldout) and rep["heldout_run"] is False


def test_the_loader_never_reads_a_bar_on_or_after_the_heldout_start(tmp_path, monkeypatch):
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))
    sessions = [date(2020, 1, 2), date(2023, 12, 14), date(2023, 12, 15), date(2026, 12, 15)]
    bars = [make_daily_bar(s, D(100), D(101), D(99), D(100), D(1_000_000)) for s in sessions]
    for what in ("TRADES", "ADJUSTED_LAST"):
        save_daily(daily_store("SPY", what), "SPY", what, bars, (sessions[0], sessions[-1]),
                   datetime(2026, 12, 16, tzinfo=ET))
    read = []
    real = v.load_daily

    def spy(store, before=None):
        out = real(store, before)
        read.extend(b.session for b in out[0])
        return out

    monkeypatch.setattr(v, "load_daily", spy)
    actual, adjusted, not_servable, heldout = v.load_development()
    assert heldout == date(2023, 12, 15)
    assert sorted(set(read)) == [date(2020, 1, 2), date(2023, 12, 14)]  # never materialized, not just filtered
    assert [b.date.astimezone(ET).date() for b in actual["SPY"]] == [date(2020, 1, 2), date(2023, 12, 14)]
    assert len(adjusted["SPY"]) == 2 and "TLT" in not_servable and "SPY" not in not_servable


# --- AC3: diagnostics -------------------------------------------------------------------------------------------------


def test_month_and_week_blocks_keep_whole_months_and_weeks():
    assert v.month_block(date(2025, 1, 31)) == v.month_block(date(2025, 1, 2)) != v.month_block(date(2025, 2, 3))
    assert v.week_block(date(2025, 1, 3)) != v.week_block(date(2025, 1, 6))  # Friday, then Monday
    assert v.week_block(date(2025, 1, 6)) == v.week_block(date(2025, 1, 10))
    assert v.week_block(date(2024, 12, 30)) == v.week_block(date(2025, 1, 3))  # one ISO week across the new year


def test_trades_in_one_month_on_different_days_give_a_single_point_month_interval():
    """Every month resample draws that one month whole: the interval is its average, 0.5. Days resample apart."""
    trades = [fake(2, date(2025, 3, 3)), fake(-1, date(2025, 3, 10)), fake(-1, date(2025, 3, 17)),
              fake(2, date(2025, 3, 24))]
    b = v.block_intervals(trades, resamples=200)
    assert b["month"] == {"blocks": 1, "ci_low": 0.5, "ci_high": 0.5}
    assert b["week"]["blocks"] == 4 and b["week"]["ci_low"] < 0.5 < b["week"]["ci_high"]


def test_a_month_block_moves_all_its_trades_together():
    """Two months: January (+3, +3 on two days) and February (-1). A month resample is all-January (avg 3), all-
    February (-1) or one of each (total 5 over 3 trades); never a single January trade with February."""
    trades = [fake(3, date(2025, 1, 6)), fake(3, date(2025, 1, 20)), fake(-1, date(2025, 2, 3))]
    b = v.block_intervals(trades, resamples=2000)
    assert b["month"]["blocks"] == 2
    assert (b["month"]["ci_low"], b["month"]["ci_high"]) == (-1.0, 3.0)


def test_results_per_exposure_and_with_each_left_out():
    trades = [fake(1, date(2025, 1, 6), "SPY"), fake(3, date(2025, 1, 7), "IWM"), fake(-1, date(2025, 1, 8), "TLT"),
              fake(2, date(2025, 1, 9), "GLD")]
    out = v.by_exposure(trades, trades, resamples=50)
    assert out["Equities"]["only"]["trades"] == 2 and out["Equities"]["only"]["average_r"] == 2.0
    assert out["Equities"]["left_out"]["average_r"] == 0.5  # (-1 + 2) / 2
    assert out["Bonds"]["only"]["average_r"] == -1.0 and out["Bonds"]["left_out"]["average_r"] == 2.0
    assert out["Commodities"]["only"]["trades"] == 0 and out["Commodities"]["left_out"]["trades"] == 4


def test_results_by_entry_year_and_with_each_episode_left_out():
    trades = [fake(2, date(2008, 10, 6)), fake(-1, date(2020, 3, 9)), fake(4, date(2020, 4, 6)),
              fake(-2, date(2022, 6, 1)), fake(1, date(2023, 1, 3))]
    out = v.by_period(trades, trades, resamples=50)
    assert {y: r["average_r"] for y, r in out["years"].items()} == {"2008": 2.0, "2020": 1.5, "2022": -2.0, "2023": 1.0}
    assert out["left_out"]["2008"]["average_r"] == pytest.approx(2 / 4)       # -1 + 4 - 2 + 1
    assert out["left_out"]["March 2020"]["average_r"] == pytest.approx(5 / 4)  # 2 + 4 - 2 + 1
    assert out["left_out"]["2022"]["average_r"] == pytest.approx(6 / 4)       # 2 - 1 + 4 + 1


def test_concentration_is_the_share_of_total_net_r_from_the_10_largest_winners():
    """Winners 10, 9, ..., 1 and an 11th winner of 0.5, plus two losers of -5: total 50.5 - 10 = 45.5."""
    trades = [fake(r, date(2025, 1, 6)) for r in (*range(1, 11), 0.5, -5, -5)]
    c = v.concentration(trades)
    assert c["top_10_net_r"] == 55.0 and c["total_net_r"] == 45.5
    assert c["top_10_share"] == pytest.approx(55 / 45.5)
    assert c["average_r_without_top_10"] == pytest.approx(-9.5 / 3)  # 0.5 - 5 - 5 over 3 trades


def test_concentration_share_is_not_a_number_when_the_total_is_not_positive():
    assert v.concentration([fake(1, date(2025, 1, 6)), fake(-2, date(2025, 1, 7))])["top_10_share"] is None


def test_peak_open_risk_and_capital_per_day():
    """Mon 6 Jan to Fri 10 Jan 2025. A: Mon-Wed, 10 sh x $10 risk at $100 (1R, $1,000). B: Tue-Thu, 20 sh x $5 risk at
    $50 (1R, $1,000). C: Wed, 5 sh x $10 at $200 (0.5R, $1,000). D exits at Wed's open: out that day. E enters and
    stops out at Fri's open: bought that day, so it counts (1R, $1,000).
    Mon: A = 1R, $1,000. Tue: A+B+D = 3R, $3,000. Wed: A+B+C = 2.5R, $3,000. Thu: B = 1R, $1,000. Fri: E."""
    mon, tue, wed, thu = date(2025, 1, 6), date(2025, 1, 7), date(2025, 1, 8), date(2025, 1, 9)
    trades = [fake(0, mon, exit_=wed), fake(0, tue, exit_=thu, shares=20, risk=D(5), price=D(50)),
              fake(0, wed, shares=5, price=D(200)), fake(0, tue, exit_=wed, exit_hour=9),
              fake(0, date(2025, 1, 10), exit_hour=9)]
    o = v.overlap(trades, [mon, tue, wed, thu, date(2025, 1, 10)], risk_per_trade=D(100))
    assert (o["peak_open_risk_r"], o["peak_open_risk_day"]) == (3.0, str(tue))
    assert (o["peak_capital"], o["peak_capital_day"]) == (3000.0, str(tue))
    assert o["days_with_positions"] == 5 and o["average_capital_on_those_days"] == 1800.0  # 9000 / 5
    assert o["peak_positions"] == 3
    assert o["daily"] == [[str(mon), 1.0, 1000.0, 1], [str(tue), 3.0, 3000.0, 3], [str(wed), 2.5, 3000.0, 3],
                          [str(thu), 1.0, 1000.0, 1], ["2025-01-10", 1.0, 1000.0, 1]]
    assert o["by_year"] == {"2025": {"sessions": 5, "peak_open_risk_r": 3.0, "peak_capital": 3000.0,
                                     "average_capital": 1800.0}}  # 9000 over 5 sessions
    idle = v.overlap(trades[:1], [mon, date(2025, 1, 10)], risk_per_trade=D(100))["daily"]
    assert idle[-1] == ["2025-01-10", 0.0, 0.0, 0]  # every session is listed, idle ones at 0


def test_distributions_are_reported_as_their_share_of_net_r_and_the_results_without_them():
    """10 shares x $10 risk = $100. SPY +2R with $5/share paid (0.5R); TLT +3R with $20/share (2R); GLD -1R, none.
    From distributions: 2.5R of 4R total; without them 1.5 + 1 - 1 = 1.5R over 3 trades."""
    trades = [fake(2, date(2025, 1, 6), "SPY", dividend=D(5)), fake(3, date(2025, 1, 7), "TLT", dividend=D(20)),
              fake(-1, date(2025, 1, 8), "GLD")]
    d = v.distributions(trades, resamples=50)
    assert d["total_r_from_distributions"] == 2.5 and d["share_of_total_net_r"] == pytest.approx(2.5 / 4)
    assert d["average_r_from_distributions"] == pytest.approx(2.5 / 3)
    assert d["without"]["average_r"] == pytest.approx(0.5) and d["without"]["trades"] == 3
    assert d["per_exposure"]["Bonds"] == {"trades": 1, "average_r": 3.0, "average_r_from_distributions": 2.0}
    assert d["per_exposure"]["Commodities"]["trades"] == 0


def test_variants_tried_across_the_product_and_in_the_momentum_family(tmp_path):
    reg = tmp_path / "variants.toml"
    reg.write_text("".join(f'[[variant]]\nid = {i}\nstrategy = {s}\nhypothesis = "h"\nrisk_per_trade = "100"\n'
                           f'commission_per_share = "0.005"\ncommission_min = "0.35"\nslippage_per_share = "0.01"\n\n'
                           for i, s in ((1, 1), (2, 3), (3, 4), (4, 5), (5, 5))))
    assert v.variants_counted(reg) == (5, 3)  # strategies 3 and 5 are the momentum family


# --- the statistics-to-verdict path on constructed trade populations ------------------------------------------------


DAYS = [date(2024, 1, 2) + timedelta(days=k) for k in range(200)]


def population(r, n, days=None, symbol="SPY"):
    days = days or DAYS[:n]
    return [fake(r, days[k % len(days)], symbol) for k in range(n)]


def test_100_trades_on_100_days_at_plus_0_2_is_an_edge():
    base = population(0.2, 100)
    _, _, d = v.judge(base, population(0.1, 100), [], [], OK_DATA, resamples=100)
    assert d["verdict"] == "Edge"


def test_100_trades_on_99_distinct_days_is_no_verdict_the_gate_counts_days_not_trades():
    base = population(0.2, 100, days=DAYS[:99])
    main, _, d = v.judge(base, base, [], [], OK_DATA, resamples=100)
    assert (main["trades"], main["entry_days"]) == (100, 99)
    assert d["rule"] == "insufficient sample: 99 of 100 distinct entry days"


def test_the_verdict_reads_the_every_signal_population_not_the_as_traded_one():
    good, bad = population(0.2, 100), population(-1, 100)
    assert v.judge(good, good, bad, bad, OK_DATA, resamples=100)[2]["verdict"] == "Edge"  # as-traded loses: reported
    main, at, d = v.judge(bad, bad, good, good, OK_DATA, resamples=100)
    assert d["verdict"] == "No edge" and at["average_r"] == pytest.approx(0.2) and at["max_drawdown_r"] == 0.0


def test_the_sensitivity_leg_reads_the_0_02_trades():
    _, _, d = v.judge(population(0.2, 100), population(0, 100), [], [], OK_DATA, resamples=100)
    assert d["edge_rule_failures"] == ["average net R at $0.02/share 0.000 is not above 0"]


def test_an_exactly_zero_sensitivity_average_is_not_above_0():
    """+0.1, +0.2, -0.3 and 97 zeros sum to exactly 0 in decimals; in floats the sum is a hair above 0."""
    sens = [fake(r, DAYS[k]) for k, r in enumerate([0.1, 0.2, -0.3] + [0] * 97)]
    _, _, d = v.judge(population(0.2, 100), sens, [], [], OK_DATA, resamples=100)
    assert d["verdict"] == "No edge" and d["edge_rule_failures"] == ["average net R at $0.02/share 0.000 is not above 0"]


def test_equity_only_runs_the_same_rules_on_the_four_equity_funds_alone():
    """SPY and TLT both signal at T (stop 98.4, 15 shares, risk 6.6/share = $99), enter at 105.01.
    SPY's low reaches the stop on day 2: exit 98.39, P&L -6.62 x 15 - $0.70 = -$100.00, net R -100/99.
    TLT opens at 95 on day 3: exit 94.99, P&L -10.02 x 15 - $0.70 = -$151.00, net R -151/99."""
    a, j = market(SPY=dict(rows={2: (105, 106, 90, 100)}), TLT=dict(rows={3: (95, 96, 90, 95)}))
    rep = v.analyze(dev(a), dev(j), {}, (day(-300), day(11)), day(12), COSTS, (5, 2), resamples=50)
    assert rep["every_signal"]["average_r"] == pytest.approx((-100 - 151) / 99 / 2)
    eq = rep["diagnostics"]["equity_only"]
    for run in ("every_signal", "as_traded"):
        assert eq[run]["trades"] == 1 and eq[run]["average_r"] == pytest.approx(-100 / 99)


# --- the whole report on a small market --------------------------------------------------------------------------------


def dev(bars):
    return {s: [b for b in bs if b.date.astimezone(ET).date() < day(12)] for s, bs in bars.items()}


def test_the_report_carries_every_diagnostic_and_the_equity_only_comparison():
    a, j = market(SPY={}, IWM={}, TLT={}, GLD={})
    rep = v.analyze(dev(a), dev(j), {"USO": "no stored bars"}, (day(-300), day(11)), day(12), COSTS, (5, 2),
                    resamples=50)
    assert rep["strategy"] == 5 and rep["verdict"]["verdict"] == "No verdict"  # 4 trades: under the sample gate
    assert rep["variants_tried"] == {"product": 5, "momentum_family": 2}
    for key in ("blocks", "exposures", "periods", "concentration", "overlap", "equity_only", "distributions"):
        assert key in rep["diagnostics"], key
    assert rep["diagnostics"]["equity_only"]["symbols"] == ["EEM", "EFA", "IWM", "SPY"]
    assert rep["diagnostics"]["equity_only"]["every_signal"]["trades"] == 0  # SPY and IWM are open at the window's end
    assert len(rep["skips"]["open_at_window_end"]) == 4
    ov = rep["diagnostics"]["overlap"]["as_traded"]  # the four open positions count while held: 15 sh x 6.6 = 0.99R
    assert ov["peak_positions"] == 4 and ov["peak_open_risk_r"] == pytest.approx(4 * 0.99)
    assert ov["peak_capital"] == pytest.approx(4 * 15 * 105.01)
    md, html = v.render_markdown(rep), v.render_html(rep)
    for text in ("month blocks", "week blocks", "Equity-only", "10 largest winners", "open risk", "Left out",
                 "Distributions"):
        assert text in md and text in html, text
