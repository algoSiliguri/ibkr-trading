"""Strategy #4 rules (docs/strategies/04-etf-dip.md): synthetic bars, expected values worked out by hand.

Fixture: SPY is flat except a block of huge alternating returns (the old volatility) and a run of +-2% returns in the
20 sessions to T (today's volatility). A window holding any huge return is above today's value, an all-flat one is below,
so the number of earlier values at or below today's is 252 minus the windows touching the block (31 huge returns touch
50 windows -> 202; 32 touch 51 -> 201).
The fund XLF is flat at 100 (bars 99-101, true range 2), then falls to `100 - drop` on T-1 and rises 1 on T:
RSI(2) = 100 * 2 / (2 + drop) and ATR = (12 * 2 + drop + 1) / 14.
"""

import math
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from barstore.report import ET
from research.etf_dip import (GROUPS, UNIVERSE, AsTraded, Signal, Trade, TradeGap, _Series, as_traded, find_signals,
                              simulate_as_traded,
                              simulate_trades)
from research.pullback import calendar_for, make_calendar
from research.trades import load_costs
from research.variants import load_registry
from tests.invariants.bar_builder import rebuild
from tests.pullback_market import bar

COSTS = load_costs(4)
T = date(2025, 6, 11)  # Wednesday: T+1 is Thu 12; session 5 is Wed 18
FUND = "XLF"


class World:
    def __init__(self, T=T, *, drop=19, huge=31, dollar_extra=None, after=None, adj_history_shift=0, fund_gap=(),
                 spy_gap=(), fund_rows=None):
        cal = make_calendar(T - timedelta(days=600), T + timedelta(days=60))
        i = cal.days.index(T)
        self.cal, self.i = cal, i
        self.days = cal.days[i - 300:i + 12]
        close_t = 100 - drop + 1
        fund_closes = {-1: 100 - drop, 0: close_t}
        # dollar volume over T-19..T: 18 closes of 100 plus the last two; one day at T-10 carries the rest of $200M
        base = 100_000
        self.dollar_extra = dollar_extra if dollar_extra is not None else (
            200_000_000 - base * (1800 + 100 - drop + close_t)) // 100
        self.actual, self.adjusted = {}, {}
        rows = {}
        for r in range(-300, 12):
            if r <= -2:
                rows[r] = (100, 101, 99, 100)
            elif r == -1:
                rows[r] = (100, 100, 100 - drop, 100 - drop)
            elif r == 0:
                rows[r] = (100 - drop, close_t, 100 - drop, close_t)
            else:
                rows[r] = (close_t,) * 4
        rows.update(after or {})
        rows.update(fund_rows or {})
        fund, fund_adj = [], []
        for r, (o, h, lo, c) in rows.items():
            if r in fund_gap:
                continue
            v = base + (self.dollar_extra if r == -10 else 0)
            d = self.days[r + 300]
            fund.append(bar(d, o, h, lo, c, v))
            s = adj_history_shift if r <= 0 else 0
            fund_adj.append(bar(d, o + s, h + s, lo + s, c + s, v))
        self.actual[FUND], self.adjusted[FUND] = fund, fund_adj
        spy, price = [], 100.0
        for r in range(-300, 12):
            if -252 <= r < -252 + huge:
                price *= math.exp(0.5 if (r + 252) % 2 == 0 else -0.5)
            elif -19 <= r <= 0:
                price *= math.exp(0.02 if (r + 19) % 2 == 0 else -0.02)
            price = round(price, 8)
            if r not in spy_gap:
                spy.append(bar(self.days[r + 300], price, price, price, price, 1))
        self.actual["SPY"], self.adjusted["SPY"] = spy, list(spy)

    def day(self, r: int) -> date:
        return self.days[r + 300]

    def scan(self):
        return find_signals(self.actual, self.adjusted, COSTS, span=(T, T))

    def signal(self):
        s = self.scan()
        assert [x.symbol for x in s.signals] == [FUND], s
        return s.signals[0]

    def run(self, signals=None, **kw):
        return simulate_trades(self.actual, self.adjusted, signals or [self.signal()], COSTS, **kw)

    def trade(self):
        r = self.run()
        assert len(r.trades) == 1 and not r.skipped_signals and not r.gaps, r
        return r.trades[0]

    def skip(self):
        r = self.run()
        assert not r.trades and len(r.skipped_signals) == 1, r
        return r.skipped_signals[0].reason


def et(d: date, h: int, m: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=ET)


# --- registry ------------------------------------------------------------------------------------------------


def test_registry_declares_strategy_4_variant_1_with_standard_costs():
    v = load_registry()[4]
    assert v.strategy == 4 and v.tolerance is None
    assert v.hypothesis.startswith("Baseline: buying a canonical liquid ETF at the next open after its 2-day RSI")
    assert (v.risk_per_trade, v.commission_per_share, v.commission_min, v.slippage_per_share) == (
        D(100), D("0.005"), D("0.35"), D("0.01"))


def test_universe_is_the_33_fixed_funds_in_five_groups():
    assert len(UNIVERSE) == 33 and [len(g) for g in GROUPS.values()] == [5, 9, 10, 5, 4]


# --- signal --------------------------------------------------------------------------------------------------


def test_signal_fixes_stop_and_size_at_the_close_from_the_2_atr():
    w = World()  # drop 19: closes 81 then 82; true ranges 12 x 2, 19, 1 -> ATR 44/14
    s = w.signal()
    assert (s.session, s.close) == (T, D(82))
    assert abs(s.rsi - D(200) / 21) < D("1e-20")  # 100 * 2 / (2 + 19)
    assert abs(s.atr - D(22) / 7) < D("1e-20") and abs(s.stop - (82 - D(44) / 7)) < D("1e-20")
    assert s.shares == 15  # floor(100 / (2 x 22/7)) = floor(15.9)
    assert s.average == D("92.6")  # (100 + 100 + 100 + 81 + 82) / 5


def test_rsi_exactly_10_does_not_signal_and_just_below_does():
    exact = World(drop=18)  # 100 * 2 / (2 + 18) = 10
    assert exact.scan().signals == () and exact.scan().excluded == ()
    cal = calendar_for(exact.actual, exact.adjusted)
    assert _Series(cal, exact.actual[FUND], exact.adjusted[FUND]).rsi(cal.index(T)) == 10
    assert len(World(drop=19).scan().signals) == 1


def test_flat_series_has_rsi_50_and_never_signals():
    flat = {-1: (100, 101, 99, 100), 0: (100, 101, 99, 100)}
    w = World(fund_rows=flat)  # no fall at all: every close is 100
    cal = calendar_for(w.actual, w.adjusted)
    assert _Series(cal, w.actual[FUND], w.adjusted[FUND]).rsi(cal.index(T)) == 50
    assert w.scan().signals == ()


def test_stress_needs_202_earlier_volatility_values_at_or_below_today():
    assert len(World(huge=31).scan().signals) == 1  # 202 at or below
    assert World(huge=32).scan().signals == ()  # 201
    assert T in World(huge=31).scan().stress_days and T not in World(huge=32).scan().stress_days


def test_dollar_volume_must_be_at_least_10_million():
    assert len(World().scan().signals) == 1  # 37,000 extra shares on a 100 close: exactly $200M over 20 sessions
    assert World(dollar_extra=37_000 - 1).scan().signals == ()  # $199,999,900: average just below $10M


def test_missing_bar_in_the_funds_lookback_excludes_the_day_and_reports_it():
    w = World(fund_gap={-20})  # the oldest of the 21 closes
    s = w.scan()
    assert s.signals == () and [(x.symbol, x.session) for x in s.excluded] == [(FUND, T)]
    assert "missing" in s.excluded[0].reason
    assert len(World(fund_gap={-21}).scan().signals) == 1  # one session outside the lookback


def test_a_missing_spy_bar_excludes_only_the_sessions_whose_own_21_close_window_holds_it():
    w = World(spy_gap={-25})
    s = find_signals(w.actual, w.adjusted, COSTS, span=(w.day(-28), T))
    assert s.sigma_invalid_days == tuple(w.day(r) for r in range(-25, -4))  # 21 sessions, not 273
    assert s.few_prior_days == ()
    assert {e.session for e in s.excluded if e.symbol == FUND} == set(s.sigma_invalid_days)
    assert all("SPY" in e.reason for e in s.excluded)
    assert w.scan().partial_lookback_days == (T,) and w.scan().sigma_invalid_days == ()  # T is evaluated, not excluded


def test_an_invalid_prior_volatility_is_never_counted_as_at_or_below_today_so_a_gap_cannot_switch_stress_on():
    # 32 huge returns: 201 at or below. A gap inside the block invalidates only above-today values.
    assert World(huge=32, spy_gap={-252}).scan().signals == ()
    # 31 huge returns: 202 at or below. A gap at -100 invalidates 21 of them (σ_{-100..-80}): 181 left, not 202.
    assert World(huge=31, spy_gap={-100}).scan().signals == ()
    assert T not in World(huge=31, spy_gap={-100}).scan().stress_days


def test_exactly_202_valid_priors_at_or_below_gives_stress_and_201_does_not_even_with_a_gap():
    on, off = World(huge=31, spy_gap={-252}).scan(), World(huge=32, spy_gap={-252}).scan()
    assert len(on.signals) == 1 and T in on.stress_days  # 231 valid priors, 202 at or below
    assert off.signals == () and T not in off.stress_days  # 201
    assert on.partial_lookback_days == (T,) and off.partial_lookback_days == (T,)


def test_201_valid_priors_is_excluded_and_reported_and_202_is_evaluated_as_partial_lookback():
    ok = World(spy_gap=set(range(-80, -50))).scan()  # σ_{-80..-31} invalid: 50, so V = 202
    assert ok.partial_lookback_count == 1
    assert ok.partial_lookback_days == (T,) and ok.few_prior_days == () and ok.sigma_invalid_days == ()
    assert not any(e.symbol == FUND for e in ok.excluded)
    bad = World(spy_gap=set(range(-80, -49))).scan()  # 51 invalid: V = 201
    assert bad.few_prior_days == (T,) and bad.partial_lookback_days == () and bad.signals == ()
    assert any(e.symbol == FUND and e.session == T and "fewer than 202 valid prior" in e.reason for e in bad.excluded)


def test_short_gap_free_spy_history_is_still_excluded_like_the_old_rule():
    # 223 consecutive SPY closes would leave 202 valid priors, but the old rule needed closes from T-272.
    w = World()
    cut = w.day(-222)
    short = {k: [b for b in v if b.date.astimezone(ET).date() >= cut] if k == "SPY" else v
             for k, v in w.actual.items()}
    short_adj = {k: [b for b in v if b.date.astimezone(ET).date() >= cut] if k == "SPY" else v
                 for k, v in w.adjusted.items()}
    s = find_signals(short, short_adj, COSTS, span=(T, T))
    assert s.signals == () and s.few_prior_days == (T,) and s.partial_lookback_days == ()
    assert any(e.symbol == FUND and e.session == T for e in s.excluded)


def test_a_gap_in_todays_own_window_excludes_the_day_and_reports_it():
    s = World(spy_gap={-20}).scan()
    assert s.signals == () and s.sigma_invalid_days == (T,)
    assert any(e.symbol == FUND and e.session == T and "SPY" in e.reason for e in s.excluded)
    assert World(spy_gap={-21}).scan().sigma_invalid_days == ()  # one session outside today's 21 closes


def test_with_no_gaps_the_result_is_the_old_rule_and_nothing_is_reported():
    for huge, expect in ((31, 1), (32, 0)):
        s = World(huge=huge).scan()
        assert len(s.signals) == expect and (T in s.stress_days) == bool(expect)
        assert s.sigma_invalid_days == s.few_prior_days == s.partial_lookback_days == () and s.excluded == ()


# --- entry ---------------------------------------------------------------------------------------------------


def test_entry_at_next_open_with_slippage_and_commission_then_target_exit_at_the_next_open():
    w = World()  # flat at 82 after T: the average through session 3 (81,82,82,82,82 = 81.8) is first below the close
    t = w.trade()
    assert (t.entry_session, t.shares, t.exit_session, t.exit_reason) == (w.day(1), 15, w.day(4), "target")
    assert (t.entry_price, t.exit_price, t.commission) == (D("82.01"), D("81.99"), D("0.70"))
    assert t.exit_time == et(w.day(4), 9, 30)
    assert abs(t.net_r - D(-7) / 660) < D("1e-20")  # pnl 15 x -0.02 - 0.70 = -1.00 over risk 15 x 44/7


def test_skip_when_t_plus_1_bar_is_missing():
    assert "missing or unusable" in World(fund_gap={1}).skip()


def test_skip_when_open_is_at_or_below_the_stop():
    stop = 82 - D(44) / 7  # 75.714...
    assert "at or below the stop" in World(after={1: (75, 80, 75, 79)}).skip()
    assert len(World(after={1: (76, 80, 76, 79)}).run().trades) == 1  # 76 > 75.714: entered


def test_skip_when_size_is_under_one_share():
    w = World(fund_rows={r: (100, 150, 50, 100) for r in range(-13, -1)})  # ATR (12 x 100 + 19 + 1) / 14 = 87: 2 ATR > $100
    assert w.signal().shares == 0
    assert "sizing gives 0 shares" in w.skip()


def test_skip_uses_adjusted_open_against_adjusted_average_when_t_plus_1_is_ex_dividend():
    # actual open 84 is below the actual average 92.6, so a rescaled check would enter; the adjusted history is 10
    # lower (average 82.6) while T+1's adjusted open is 84, which is above it
    w = World(after={1: (84, 85, 83, 84)}, adj_history_shift=-10)
    assert w.signal().average == D("82.6")
    assert "adjusted 5-session average" in w.skip()
    assert len(World(after={1: (84, 85, 83, 84)}).run().trades) == 1  # no dividend: 84 < 92.6


# --- exits ---------------------------------------------------------------------------------------------------

DOWN = {1: (81, 81, 80, 80), 2: (80, 80, 79, 79), 3: (79, 79, 78, 78), 4: (78, 78, 77, 77)}  # lows above the stop


def test_gap_down_through_the_stop_fills_at_the_open():
    t = World(after={**DOWN, 2: (70, 71, 69, 70)}).trade()
    assert (t.exit_session, t.exit_reason, t.exit_price, t.exit_time) == (
        World().day(2), "stop", D("69.99"), et(World().day(2), 9, 30))


def test_stop_reached_intraday_fills_at_the_stop():
    t = World(after={**DOWN, 2: (80, 80, 75, 76)}).trade()
    assert (t.exit_reason, t.exit_price) == ("stop", 82 - D(44) / 7 - D("0.01"))


def test_time_exit_is_session_5_close_and_a_target_close_there_does_not_defer_it_to_session_6():
    w = World(after={**DOWN, 5: (77, 91, 77, 90)})  # session 5 = T+5; closes 80,79,78,77 then 90 (> average 80.8)
    t = w.trade()
    assert (t.exit_session, t.exit_reason, t.exit_price, t.exit_time) == (w.day(5), "time", D("89.99"), et(w.day(5), 16))


def test_on_session_5_the_stop_is_checked_before_the_time_exit():
    t = World(after={**DOWN, 5: (77, 91, 75, 90)}).trade()  # low 75 reaches the stop, close 90 does not matter
    assert (t.exit_session, t.exit_reason, t.exit_price) == (World().day(5), "stop", 82 - D(44) / 7 - D("0.01"))


def test_target_is_the_first_close_strictly_above_the_adjusted_average():
    # session 2's average is (100 + 81 + 82 + 82 + c) / 5, so its close c beats it only above 86.25
    equal = World(after={2: (82, 87, 82, D("86.25"))}).trade()
    assert (equal.exit_session, equal.exit_reason) == (World().day(5), "time")  # not the target: it runs to session 5
    above = World(after={2: (82, 87, 82, D("86.26"))}).trade()
    assert (above.exit_session, above.exit_reason) == (World().day(3), "target")


def test_weekends_are_held_with_no_friday_exit():
    wk = date(2025, 6, 12)  # Thursday T: entry Fri 13, then Mon 16, Tue 17, Wed 18, session 5 is Fri 20 (19th is a holiday)
    w = World(T=wk, after=DOWN)
    s = find_signals(w.actual, w.adjusted, COSTS, span=(wk, wk)).signals
    assert [x.symbol for x in s] == [FUND]
    t = simulate_trades(w.actual, w.adjusted, s, COSTS).trades[0]
    assert (t.entry_session, t.exit_session, t.exit_reason) == (date(2025, 6, 13), date(2025, 6, 20), "time")


# --- one trade per fund ----------------------------------------------------------------------------------------


def test_one_open_trade_per_fund_and_repeat_signals_are_counted():
    w = World(after=DOWN)
    s = w.signal()
    again = replace(s, session=w.day(2))  # the trade (entry T+1, time exit T+5) is open at T+2's close
    r = w.run([s, again])
    assert len(r.trades) == 1 and r.repeat_signals == (again,)


def test_a_signal_at_the_close_where_the_trade_exits_is_not_a_repeat():
    w = World(after={**DOWN, 5: (77, 78, 77, 78), 6: (78, 78, 78, 78)})
    s = w.signal()
    later = replace(s, session=w.day(5))
    r = w.run([s, later])
    assert r.repeat_signals == () and [t.signal.session for t in r.trades] == [T, w.day(5)]


# --- gaps ------------------------------------------------------------------------------------------------------


def test_a_missing_bar_while_open_is_a_listed_gap_that_holds_its_slot_through_session_5():
    w = World(after=DOWN, fund_gap={3})
    s = w.signal()
    again = replace(s, session=w.day(4))  # still inside the gap trade's session 5: the fund slot is held
    r = w.run([s, again])
    assert not r.trades and len(r.gaps) == 1
    g = r.gaps[0]
    assert (g.missing, g.entry_session, g.last_exit_session) == (w.day(3), w.day(1), w.day(5))
    assert r.repeat_signals == (again,)


def test_trades_still_open_when_the_data_ends_are_reported():
    w = World(after=DOWN)
    short = {k: [b for b in v if b.date.astimezone(ET).date() <= w.day(2)] for k, v in w.actual.items()}
    r = simulate_trades(short, {k: v for k, v in w.adjusted.items()}, [w.signal()], COSTS)
    assert not r.trades and not r.gaps and len(r.open_at_end) == 1


# --- as traded -------------------------------------------------------------------------------------------------

D9, D10, D11, D12, D13, D16 = (date(2025, 6, n) for n in (9, 10, 11, 12, 13, 16))


def mk(sym, rsi, entry, exit_day=date(2025, 6, 20), exit_hour=16) -> Trade:
    s = Signal(sym, entry - timedelta(days=1), D(80), D(rsi), D(2), D(76), 25, D(90))
    return Trade(s, entry, et(entry, 9, 30), D(80), 25, D(76), D(4), exit_day, et(exit_day, exit_hour, 0 if exit_hour == 16 else 30),
                 D(80), "time", D(1))


def gap(sym, rsi, entry, last) -> TradeGap:
    return TradeGap(mk(sym, rsi, entry).signal, entry, "no bar", entry, last)


def names(r: AsTraded):
    return [t.signal.symbol for t in r.trades]


def test_at_most_2_new_entries_a_day_lowest_rsi_first_then_alphabetical():
    r = as_traded([mk("SPY", 5, D9), mk("EWG", 5, D9), mk("XLF", 3, D9), mk("EWJ", 7, D9)])
    assert names(r) == ["XLF", "EWG"]  # RSI 3, then the 5-5 tie goes to EWG before SPY
    assert [(t.signal.symbol, why) for t, why in r.skipped] == [
        ("SPY", "as-traded: 2 new entries already taken that day"), ("EWJ", "as-traded: 2 new entries already taken that day")]


def test_at_most_6_open_in_total_and_an_exit_at_the_open_frees_a_slot():
    six = [mk("SPY", 1, D9, D12, 9), mk("XLF", 1, D9), mk("EWG", 1, D10), mk("EWJ", 1, D10), mk("EWC", 1, D11), mk("EWU", 1, D11)]
    r = as_traded(six + [mk("EWA", 1, D12), mk("EEM", 2, D12)])
    assert names(r) == ["SPY", "XLF", "EWG", "EWJ", "EWC", "EWU", "EWA"]  # SPY leaves at D12's open: one slot, lowest RSI first
    assert r.skipped[0][0].signal.symbol == "EEM" and "positions already open" in r.skipped[0][1]


def test_6_open_refuses_a_seventh():
    six = [mk("SPY", 1, D9), mk("XLF", 1, D9), mk("EWG", 1, D10), mk("EWJ", 1, D10), mk("EWC", 1, D11), mk("EWU", 1, D11)]
    r = as_traded(six + [mk("EWA", 1, D12)])
    assert len(r.trades) == 6 and r.skipped[0][1] == "as-traded: 6 positions already open"


def test_at_most_2_open_per_group():
    r = as_traded([mk("DIA", 1, D9), mk("QQQ", 1, D9), mk("IWM", 1, D10), mk("EWG", 5, D10)])
    assert names(r) == ["DIA", "QQQ", "EWG"]
    assert r.skipped[0][1] == "as-traded: 2 positions already open in group US broad"


def test_group_limit_counts_todays_entries_too():
    r = as_traded([mk("DIA", 1, D9), mk("QQQ", 2, D9), mk("IWM", 3, D9)])
    assert names(r) == ["DIA", "QQQ"] and r.skipped[0][0].signal.symbol == "IWM"


def test_a_gap_trade_holds_its_group_and_total_slots_through_session_5():
    gaps = [gap("MDY", 1, D9, D13), gap("DIA", 1, D9, D13)]
    r = as_traded([mk("QQQ", 1, D11)], gaps)
    assert names(r) == [] and r.skipped[0][1] == "as-traded: 2 positions already open in group US broad"
    assert names(as_traded([mk("QQQ", 1, D16)], gaps)) == ["QQQ"]  # session 5 has closed
    total = as_traded([mk("EWG", 1, D11)], gaps, max_open=2)
    assert names(total) == [] and total.skipped[0][1] == "as-traded: 2 positions already open"
    assert names(as_traded([mk("EWG", 1, D16)], gaps, max_open=2)) == ["EWG"]


# --- review follow-ups (#176) --------------------------------------------------------------------------------


def test_calendar_reaches_back_before_the_default_schedule():
    from research.etf_dip import _calendar
    d = date(2003, 6, 11)
    assert _calendar({"X": [bar(d, 100, 101, 99, 100)]}).index(d) is not None


def test_adjusted_bars_without_volume_still_signal():
    w = World()
    for sym in (FUND, "SPY"):
        w.adjusted[sym] = [rebuild(b, volume=None) for b in w.adjusted[sym]]
    assert [x.symbol for x in w.scan().signals] == [FUND]
    assert w.scan().ignored == ()


def test_all_zero_spy_bar_is_reported_not_a_crash():
    w = World()
    z = w.day(-5)
    w.adjusted["SPY"] = [bar(z, 0, 0, 0, 0, 1) if b.date.astimezone(ET).date() == z else b for b in w.adjusted["SPY"]]
    s = w.scan()
    assert s.signals == () and any("SPY stress" in e.reason for e in s.excluded)
    assert any(sym == "SPY" and d == z for sym, d, _ in s.ignored)


def test_symbols_outside_the_fixed_universe_are_never_scanned():
    w = World()
    w.actual["XLRE"], w.adjusted["XLRE"] = w.actual[FUND], w.adjusted[FUND]
    s = w.scan()
    assert [x.symbol for x in s.signals] == [FUND]
    assert any(sym == "XLRE" and "universe" in why for sym, _, why in s.ignored)


def test_a_refused_gap_candidate_is_reported():
    gaps = [gap("MDY", 1, D9, D13), gap("DIA", 2, D9, D13), gap("QQQ", 3, D9, D13)]
    r = as_traded([], gaps)
    assert [(g.signal.symbol, why) for g, why in r.skipped] == [
        ("QQQ", "as-traded: 2 new entries already taken that day")]


def test_capped_run_judges_repeat_signals_against_its_own_positions():
    w = World()
    first = w.signal()
    w.actual["XLE"], w.adjusted["XLE"] = w.actual[FUND], w.adjusted[FUND]
    sigs = [first, replace(first, symbol="XLE"), replace(first, session=w.day(1))]
    every = simulate_trades(w.actual, w.adjusted, sigs, COSTS)
    assert len(every.repeat_signals) == 1  # XLF's first trade is still open
    capped = simulate_as_traded(w.actual, w.adjusted, sigs, COSTS, max_group=1)
    # XLE (alphabetical first) takes the only sector slot; XLF is refused both days and was never held
    assert [t.signal.symbol for t in capped.trades] == ["XLE"]
    assert capped.repeat_signals == ()
    assert [(c.signal.symbol, c.signal.session) for c, _ in capped.skipped] == [(FUND, T), (FUND, w.day(1))]
