"""Strategy #2 rules (PRODUCT.md "Strategy #2 rules"): one example test per rule, on fixtures (see pullback_market)."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from fractions import Fraction

import pytest

from barstore.report import ET
from research.pullback import (AsTraded, MAX_NEW_PER_DAY, MAX_OPEN, _Series, as_traded, calendar_for,
                               find_signals, simulate_trades)
from research.trades import load_costs
from research.variants import load_registry
from tests.invariants.bar_builder import rebuild
from tests.pullback_market import (HISTORY, T_FRI, T_GOOD_FRIDAY_WEEK, T_MON, T_THU, T_WED, Market, bar, members)

COSTS = load_costs(2)


def scan(m: Market, **kw):
    return find_signals(m.actual(), m.adjusted(), members, COSTS, span=(m.T, m.T), **kw)


def run(m: Market, filings=None, costs=COSTS):
    s = scan(m)
    assert len(s.signals) == 1, s
    return simulate_trades(m.actual(), s.signals, costs, {"XYZ": filings} if filings else None)


def one_trade(m: Market, filings=None):
    r = run(m, filings)
    assert not r.skipped_signals and not r.gaps, r
    return r.trades[0]


def skipped(m: Market, filings=None) -> str:
    r = run(m, filings)
    assert not r.trades and not r.gaps and len(r.skipped_signals) == 1, r
    return r.skipped_signals[0].reason


def et(d: date, h=12, m=0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ET)


# --- registry ----------------------------------------------------------------------------------------------


def test_registry_declares_strategy_2_variant_1_and_leaves_strategy_1_alone():
    reg = load_registry()
    assert reg[1].strategy == 1 and reg[1].tolerance == D("0.10")  # an entry without the field is strategy 1
    assert reg[2].strategy == 2 and reg[2].tolerance is None and reg[2].hypothesis
    assert (COSTS.risk_per_trade, COSTS.slippage_per_share) == (D(100), D("0.01"))


# --- signal ----------------------------------------------------------------------------------------------------


def test_signal_fixes_stop_and_size_at_the_close_from_the_2_atr():
    s = scan(Market(T_MON)).signals[0]
    m = Market(T_MON)
    assert (s.symbol, s.session, s.atr) == ("XYZ", T_MON, D(2))
    assert s.close == m.t_close and s.stop == m.t_close - 4 and s.shares == 25  # floor(100 / (2 x 2))
    assert s.rsi < 10


def test_no_signal_when_the_close_is_not_above_its_200_day_average():
    m = Market(T_MON, step="-0.1", base=140)  # a downtrend that also drops two days
    assert scan(m).signals == ()


def test_rsi_must_be_below_10_strictly():
    # flat history, then -18, then +1: Wilder RSI(2) is exactly 2y / (2y + x) = 10 with x = 18, y = 1
    m = Market(T_MON, step="0")
    a = m.bars()
    s = _Series(calendar_for({"X": a}), a, a)
    closes = [(d, c) for d, (_, _, _, c) in sorted(m.rows.items())][:HISTORY]
    assert s.rsi(HISTORY - 1) < 10  # the fixture's own drop, as a control
    flat = {d: (D(100),) * 4 for d in m.days}
    flat[m.days[-2]] = (D(100), D(100), D(82), D(82))
    flat[m.days[-1]] = (D(82), D(83), D(82), D(83))
    bars = [bar(d, *r) for d, r in sorted(flat.items())]
    series = _Series(calendar_for({"X": bars}), bars, bars)
    assert series.rsi(HISTORY - 1) == Fraction(10)
    assert closes  # silence the unused name above


def test_the_trend_and_rsi_tests_use_adjusted_prices_and_everything_priced_uses_actual():
    m = Market(T_MON)
    lifted = find_signals(m.actual(), m.adjusted(history=30), members, COSTS, span=(m.T, m.T))
    assert lifted.signals == ()  # adjusted history is far above the adjusted close: no uptrend
    lowered = find_signals(m.actual(), m.adjusted(shift=-50), members, COSTS, span=(m.T, m.T))
    assert [s.close for s in lowered.signals] == [m.t_close]  # the signal and its stop are in actual prices
    assert lowered.signals[0].stop == m.t_close - 4


@pytest.mark.parametrize("kw", [dict(base=5, step="0.01", dip="0.2", volume=100_000_000), dict(volume=400_000)],
                         ids=["price under $10", "20-day dollar volume under $50M"])
def test_universe_filters(kw):
    assert scan(Market(T_MON, **kw)).signals == ()
    assert len(scan(Market(T_MON, base=12, step="0.01", dip="0.2", volume=100_000_000)).signals) == 1  # control


def test_only_point_in_time_members_are_scanned():
    m = Market(T_MON)
    out = find_signals(m.actual(), m.adjusted(), lambda s, d: d != m.T, COSTS, span=(m.T, m.T))
    assert out.signals == () and out.member_days == 0


def test_a_missing_bar_in_the_lookback_is_reported_and_blocks_the_signal():
    m = Market(T_MON).drop(Market(T_MON).day(-30))
    out = scan(m)
    assert out.signals == () and [(e.symbol, e.session) for e in out.excluded] == [("XYZ", T_MON)]
    assert "1 missing or unusable" in out.excluded[0].reason


def test_too_little_history_is_reported():
    m = Market(T_MON)
    short = {"XYZ": m.bars()[-150:]}
    out = find_signals(short, short, members, COSTS, span=(T_MON, T_MON))
    assert out.signals == () and "insufficient history" in out.excluded[0].reason


def test_a_bar_on_a_day_with_no_session_is_ignored_and_listed():
    m = Market(T_MON)
    sunday = date(2025, 6, 8)
    actual = {"XYZ": m.bars() + [bar(sunday, 1, 1, 1, 1)]}
    out = find_signals(actual, actual, members, COSTS, span=(T_MON, T_MON))
    assert out.ignored == (("XYZ", sunday, "no NYSE session"),) and len(out.signals) == 1


# --- entry ---------------------------------------------------------------------------------------------------


def test_entry_is_the_next_open_plus_slippage_and_costs_are_per_side():
    m = Market(T_FRI)  # flat after T: the 4th session closes at the entry price
    t = one_trade(m)
    c = m.t_close
    assert (t.entry_session, t.entry_time, t.entry_price, t.shares) == (m.day(1), et(m.day(1), 9, 30), c + D("0.01"), 25)
    assert t.risk == 4 and t.exit_price == c - D("0.01")
    assert t.commission == D("0.70")  # 2 x max($0.35, 25 x $0.005)
    assert t.net_pnl == D("-0.02") * 25 - D("0.70") and t.net_r == D("-1.20") / 100


def test_entries_are_monday_to_thursday_only():
    assert "Friday" in skipped(Market(T_THU))
    assert one_trade(Market(T_FRI)).entry_session.weekday() == 0  # a Friday signal enters on Monday
    for T in (T_MON, T_WED):
        assert one_trade(Market(T)).entry_session.weekday() in range(4)


def avg5(m: Market) -> D:
    return sum(m.rows[m.day(n)][3] for n in range(-4, 1)) / 5


def test_skip_when_the_open_is_at_or_above_the_5_day_average():
    m = Market(T_MON)
    a = avg5(m)
    assert "at or above the 5-day average" in skipped(m.set(m.day(1), o=a, h=a + 1, c=a))
    below = Market(T_MON)
    below.set(below.day(1), o=a - D("0.01"), h=a, low=a - D("0.01"), c=a - D("0.01"))
    assert one_trade(below).entry_price == a


def test_skip_when_the_open_is_at_or_below_the_stop():
    m = Market(T_MON)
    stop = m.t_close - 4
    assert "at or below the stop" in skipped(m.set(m.day(1), o=stop, h=stop, low=stop - 1, c=stop))
    ok = Market(T_MON)
    ok.set(ok.day(1), o=stop + D("0.01"), h=stop + 1, low=stop + D("0.01"), c=stop + D("0.01"))
    assert one_trade(ok).risk == D("0.01")


def test_skip_when_sizing_gives_under_one_share():
    m = Market(T_MON, wide=350, wide_days=8)  # ATR ~ 200: 2 ATR is far above $100 of risk
    assert m_atr(m) > 50 and "sizing gives 0 shares" in skipped(m)


def m_atr(m):
    return scan(m).signals[0].atr


def test_missing_entry_bar_is_a_reported_skip():
    m = Market(T_MON)
    assert "entry bar" in skipped(m.drop(m.day(1)))


# --- exits ---------------------------------------------------------------------------------------------------


def test_stop_is_hit_when_the_low_reaches_it_and_fills_at_the_stop():
    m = Market(T_MON)
    stop = m.t_close - 4
    m.set(m.day(2), low=stop)
    t = one_trade(m)
    assert (t.exit_reason, t.exit_session, t.exit_price) == ("stop", m.day(2), stop - D("0.01"))
    assert t.exit_time == et(m.day(2), 16)
    m2 = Market(T_MON)
    m2.set(m2.day(2), low=stop + D("0.01"))
    assert one_trade(m2).exit_reason != "stop"


def test_a_day_opening_beyond_the_stop_fills_at_its_open():
    m = Market(T_MON)
    stop = m.t_close - 4
    m.set(m.day(2), o=stop - 3, h=stop - 3, low=stop - 5, c=stop - 4)
    t = one_trade(m)
    assert (t.exit_reason, t.exit_price, t.exit_time) == ("stop", stop - 3 - D("0.01"), et(m.day(2), 9, 30))


def test_the_stop_is_checked_before_a_close_based_exit():
    m = Market(T_MON)
    stop = m.t_close - 4
    a = avg5(m)
    m.set(m.day(2), o=m.t_close, h=a + 5, low=stop, c=a + 5)  # reaches the stop and closes above the average
    assert one_trade(m).exit_reason == "stop"


def test_target_is_the_first_close_above_the_5_day_average_exited_at_the_next_open():
    def market(close_over_average):
        m = Market(T_MON)
        # the average on day 2 covers sessions T-2 .. T+2 and includes day 2's own close c: c is above it when
        # c > the mean of the other four closes
        c = sum(m.rows[m.day(n)][3] for n in (-2, -1, 0, 1)) / 4 + close_over_average
        m.set(m.day(2), o=m.t_close, h=c + 1, low=m.t_close, c=c)
        m.set(m.day(3), o=c + 2, h=c + 2, low=c + 2, c=c + 2)
        if not close_over_average:
            m.set(m.day(3), o=m.t_close, h=m.t_close, low=m.t_close, c=m.t_close)
        return m, c
    m, c = market(D("0.01"))
    t = one_trade(m)
    assert (t.exit_reason, t.exit_session, t.exit_time, t.exit_price) == ("target", m.day(3), et(m.day(3), 9, 30),
                                                                         c + 2 - D("0.01"))
    assert one_trade(market(0)[0]).exit_reason == "time"  # a close equal to the average is not above it


def test_time_stop_is_the_close_of_the_4th_session_counting_the_entry_day():
    m = Market(T_FRI)  # entry Mon 9; Mon, Tue, Wed, Thu
    t = one_trade(m)
    assert (t.exit_reason, t.exit_session, t.exit_time) == ("time", m.day(4), et(m.day(4), 16))
    assert (m.day(4) - m.day(1)).days == 3


def test_friday_rule_exits_at_the_close_of_the_weeks_last_session():
    t = one_trade(Market(T_WED))  # entry Thu 12: Friday 13 is the 2nd session
    assert (t.exit_reason, t.exit_session) == ("friday", date(2025, 6, 13))
    assert t.exit_time == et(date(2025, 6, 13), 16)


def test_friday_rule_when_friday_is_a_holiday_exits_on_thursday():
    m = Market(T_GOOD_FRIDAY_WEEK)  # Good Friday 2025-04-18
    t = one_trade(m)
    assert (t.entry_session, t.exit_reason, t.exit_session) == (date(2025, 4, 16), "friday", date(2025, 4, 17))


def test_a_missing_bar_while_the_trade_is_open_is_a_reported_gap():
    m = Market(T_MON)
    r = run(m.drop(m.day(2)))
    assert r.trades == () and [(g.missing, g.signal.symbol) for g in r.gaps] == [(m.day(2), "XYZ")]


# --- event filter, known at T only ----------------------------------------------------------------------------


def test_a_filing_in_the_5_sessions_up_to_and_including_t_skips_the_signal():
    m = Market(T_MON)
    assert "5 sessions" in skipped(m, [et(m.day(-4), 8)])  # the 5th session back, counting T
    assert "5 sessions" in skipped(m, [et(m.T, 15, 59)])  # before T's close
    assert one_trade(m, [et(m.day(-5), 8)])  # the 6th session back is outside the lookback


def test_a_filing_after_a_session_closes_counts_toward_the_next_session():
    m = Market(T_MON)
    assert "5 sessions" in skipped(m, [et(m.day(-5), 17)])  # after the close 5 back: inside the lookback
    assert one_trade(m, [et(m.day(-5), 15)])


def test_a_filing_accepted_after_ts_close_never_changes_ts_signal_or_trade():
    m = Market(T_MON)
    base = one_trade(m)
    for when in (et(m.T, 16, 0), et(m.T, 17), et(m.day(1), 8)):
        later = one_trade(m, [when])
        assert later.unscheduled_filing == when
        assert (later.signal, later.entry_price, later.exit_price, later.exit_time, later.net_r) == (
            base.signal, base.entry_price, base.exit_price, base.exit_time, base.net_r)
    assert base.unscheduled_filing is None


def test_filings_the_schedule_missed_keep_the_trade_flagged_not_removed():
    m = Market(T_MON)
    during = et(m.day(2), 10)
    assert one_trade(m, [during]).unscheduled_filing == during
    assert one_trade(m, [et(m.day(4), 17)]).unscheduled_filing is None  # after the exit


def filing_on(T: date, days_before: int) -> datetime:
    return et(T - timedelta(days=days_before), 8)


def test_a_filing_336_to_392_days_ago_predicts_the_event_exactly_364_days_after_it():
    m = Market(T_MON)  # trade window Tue 10 .. Mon 16 (the day after the last possible exit, Fri 13)
    # a predicted date inside the window: filed 364 days before Wed 11 June 2025, i.e. 360 days before T
    assert "predicted" in skipped(m, [filing_on(T_MON, 360)])
    # the fallback (latest filing + 91 days) is used only when nothing is in the 336-392 range:
    latest = filing_on(T_MON, 88)  # + 91 days = T + 3
    assert "predicted" in skipped(m, [latest])
    for age in (336, 392):  # in range: the fallback is not used, and these predict far from the trade window
        assert one_trade(m, [latest, filing_on(T_MON, age)])
    for age in (335, 393):  # out of range: the fallback applies
        assert "predicted" in skipped(m, [latest, filing_on(T_MON, age)])


def test_predicted_window_is_5_sessions_either_side_counted_in_sessions():
    m = Market(T_MON)  # window must touch Tue 10 June .. Mon 16 June
    def at_prediction(p: date):  # a latest filing exactly 91 days before p
        return [et(p - timedelta(days=91), 8)]
    assert "predicted" in skipped(m, at_prediction(date(2025, 6, 24)))  # window starts Mon 16 (Jun 19 is closed)
    assert one_trade(m, at_prediction(date(2025, 6, 25)))  # starts Tue 17
    assert "predicted" in skipped(m, at_prediction(date(2025, 6, 3)))  # window ends Tue 10
    assert one_trade(m, at_prediction(date(2025, 6, 2)))  # ends Mon 9


def test_the_predicted_window_ends_one_session_after_the_last_possible_exit_which_friday_can_shorten():
    m = Market(T_GOOD_FRIDAY_WEEK)  # entry Wed 16, week ends Thu 17: the window runs to Mon 21 April
    def at_prediction(p: date):
        return [et(p - timedelta(days=91), 8)]
    assert "predicted" in skipped(m, at_prediction(date(2025, 4, 28)))  # starts Mon 21
    assert one_trade(m, at_prediction(date(2025, 4, 29)))  # starts Tue 22


# --- as-traded run ------------------------------------------------------------------------------------------


def several(T, dips):
    ms = {f"S{i}": Market(T, dip=dip) for i, dip in enumerate(dips)}
    actual = {s: m.bars() for s, m in ms.items()}
    sc = find_signals(actual, actual, members, COSTS, span=(T, T))
    return simulate_trades(actual, sc.signals, COSTS)


def test_as_traded_takes_at_most_2_new_entries_a_day_lowest_rsi_first():
    r = several(T_MON, [1, 2, 3, 4])  # a bigger drop gives a lower RSI
    assert len(r.trades) == 4
    out = as_traded(r.trades)
    assert [t.signal.symbol for t in out.trades] == ["S3", "S2"]
    assert [(t.signal.symbol, why.startswith("as-traded: 2 new entries")) for t, why in out.skipped] == [
        ("S1", True), ("S0", True)]
    assert (MAX_NEW_PER_DAY, MAX_OPEN) == (2, 6)


def test_as_traded_allows_at_most_6_open_positions():
    r = several(T_MON, [1, 2, 3])
    out = as_traded(r.trades, max_new=5, max_open=2)
    assert len(out.trades) == 2 and [why for _, why in out.skipped] == ["as-traded: 2 positions already open on "
                                                                       f"{r.trades[0].entry_session}"]


def test_a_position_that_exits_at_the_open_frees_its_slot_for_an_entry_at_that_open():
    first = several(T_MON, [3]).trades[0]  # entry Tue 10, exits Fri 13 close
    later = several(T_WED, [2]).trades[0]  # entry Thu 12: first is still open
    assert as_traded([first, later], max_open=1).skipped[0][0] is later
    opening = et(later.entry_session, 9, 30)
    by_target = replace(first, exit_reason="target", exit_session=later.entry_session, exit_time=opening)
    assert as_traded([by_target, later], max_open=1).skipped == ()  # exits at that day's open
    by_gap_stop = replace(first, exit_reason="stop", exit_session=later.entry_session, exit_time=opening)
    assert as_traded([by_gap_stop, later], max_open=1).skipped == ()  # a stop filled at the open frees it too
    by_close_stop = replace(by_gap_stop, exit_time=et(later.entry_session, 16))
    assert as_traded([by_close_stop, later], max_open=1).skipped[0][0] is later


def test_a_gap_holds_its_slot_only_through_its_last_possible_exit_session():
    m = [Market(T_MON, dip=d) for d in (3, 1)]
    actual = {f"S{i}": x.bars() for i, x in enumerate(m)}
    actual["S0"] = [b for b in actual["S0"] if b.date.astimezone(ET).date() != m[0].day(2)]
    sc = find_signals(actual, actual, members, COSTS, span=(T_MON, T_MON))
    r = simulate_trades(actual, sc.signals, COSTS)
    gap, held = r.gaps[0], r.trades[0]
    assert gap.last_exit_session == m[0].day(4)  # entry Tue 10: the 4th session is Fri 13
    before = replace(held, entry_session=gap.last_exit_session)
    after = replace(held, entry_session=gap.last_exit_session + timedelta(days=3))
    assert as_traded([held, before], [gap], max_open=2).skipped[0][0] is before
    assert as_traded([after], [gap], max_open=1).skipped == ()


def test_an_entry_day_bar_with_a_usable_open_but_a_bad_later_field_is_a_gap_not_a_skip():
    m = Market(T_MON)
    bars = [rebuild(b, close=None) if b.date.astimezone(ET).date() == m.day(1) else b for b in m.actual()["XYZ"]]
    sc = scan(m)
    r = simulate_trades({"XYZ": bars}, sc.signals, COSTS)
    assert r.skipped_signals == () and [(g.missing, g.entry_session) for g in r.gaps] == [(m.day(1), m.day(1))]


def test_a_trade_with_a_later_data_gap_still_holds_its_as_traded_slot():
    m = [Market(T_MON, dip=d) for d in (3, 2, 1)]
    actual = {f"S{i}": x.bars() for i, x in enumerate(m)}
    actual["S0"] = [b for b in actual["S0"] if b.date.astimezone(ET).date() != m[0].day(2)]  # lowest RSI: gap
    sc = find_signals(actual, actual, members, COSTS, span=(T_MON, T_MON))
    r = simulate_trades(actual, sc.signals, COSTS)
    assert [g.signal.symbol for g in r.gaps] == ["S0"] and len(r.trades) == 2
    out = as_traded(r.trades, r.gaps)
    assert [t.signal.symbol for t in out.trades] == ["S1"]  # S0 took one of the 2 slots; S2 is not promoted
    assert [(t.signal.symbol, why.startswith("as-traded: 2 new entries")) for t, why in out.skipped] == [("S2", True)]


def test_the_rsi_cut_is_strict_in_the_signal_scan(monkeypatch):
    m = Market(T_MON)
    for rsi, found in ((Fraction(10), 0), (Fraction(999, 100), 1)):
        monkeypatch.setattr(_Series, "rsi", lambda self, i, v=rsi: v)
        assert len(scan(m).signals) == found


def test_sizing_floors_the_exact_atr_not_a_rounded_one():
    m = Market(T_MON)
    for d in m.days[-14:-2]:  # 12 days of range 8 plus the 2 drop days of range 2: true ranges sum to exactly 100
        o, _, _, c = m.rows[d]
        m.rows[d] = (o, c + 4, c - 4, c)
    s = scan(m).signals[0]
    assert s.atr == D(100) / 14 and s.shares == 7  # floor(100 / (2 x 100/14)) = floor(7)


def test_a_rejected_bar_on_a_session_is_listed_with_its_series_and_day():
    m = Market(T_MON)
    bad = m.bars()
    bad.append(bad[5])  # duplicate
    out = find_signals({"XYZ": bad}, m.adjusted(), members, COSTS, span=(T_MON, T_MON))
    assert ("XYZ", m.days[5], "actual bar rejected: duplicate bars") in out.ignored


def test_an_explicit_span_counts_sessions_with_no_bars_as_excluded_member_days():
    m = Market(T_MON)
    out = find_signals(m.actual(), m.adjusted(), members, COSTS, span=(T_MON, m.day(3)))
    assert out.member_days == 4 and len(out.excluded) + len(out.signals) >= 1


def test_the_target_exit_needs_only_the_next_days_open():
    m = Market(T_MON)
    c = sum(m.rows[m.day(n)][3] for n in (-2, -1, 0, 1)) / 4 + D("0.01")
    m.set(m.day(2), o=m.t_close, h=c + 1, low=m.t_close, c=c)
    bars = m.bars()
    bars = [rebuild(b, close=None) if b.date.astimezone(ET).date() == m.day(3) else b for b in bars]
    sc = find_signals(m.actual(), m.adjusted(), members, COSTS, span=(T_MON, T_MON))
    t = simulate_trades({"XYZ": bars}, sc.signals, COSTS).trades[0]
    assert (t.exit_reason, t.exit_session) == ("target", m.day(3))
