"""Strategy #5 rules (docs/strategies/05-cross-asset-trend.md): synthetic bars, expected values worked out by hand.

Every fund is flat at 100 (bars 99-101, true range 2, volume 100,000 = $10M a day) for 300 sessions, then T closes at
105 on a 106/104 bar: the close is above the prior-100 high (100) and the 252-session return is +5%. T's true range is
max(2, 6, 4) = 6, so ATR(20) = (19 x 2 + 6) / 20 = 2.2, stop = 105 - 6.6 = 98.4 and shares = floor(100 / 6.6) = 15.
Sessions after T are flat at 105 (bars 104-106) unless a row is overridden. r is the session offset from T.
"""

from datetime import date, timedelta
from decimal import Decimal as D

from research.cross_asset_trend import EXPOSURE, UNIVERSE, find_signals, simulate_as_traded, simulate_trades
from research.pullback import make_calendar
from research.trades import load_costs
from research.variants import load_registry
from tests.pullback_market import bar

COSTS = load_costs(5)
T = date(2025, 6, 11)
CAL = make_calendar(T - timedelta(days=600), T + timedelta(days=60))
DAYS = CAL.days[CAL.days.index(T) - 300:CAL.days.index(T) + 13]


def day(r: int) -> date:
    return DAYS[r + 300]


def fund(rows=None, vol=100_000, gap=(), scale_before=None):
    """(actual, adjusted) bars of one fund. `scale_before=(r, f)`: adjusted bars before session r are times f."""
    base = {r: (100, 101, 99, 100) for r in range(-300, 0)}
    base[0] = (100, 106, 100, 105)
    base.update({r: (105, 106, 104, 105) for r in range(1, 13)})
    base.update(rows or {})
    actual, adjusted = [], []
    for r, (o, h, lo, c) in sorted(base.items()):
        if r in gap:
            continue
        actual.append(bar(day(r), o, h, lo, c, vol))
        f = D(str(scale_before[1])) if scale_before and r < scale_before[0] else D(1)
        adjusted.append(bar(day(r), *(D(str(x)) * f for x in (o, h, lo, c)), vol))
    return actual, adjusted


def market(**funds):
    """funds: symbol -> keyword arguments of `fund`."""
    built = {s: fund(**kw) for s, kw in funds.items()}
    return {s: b[0] for s, b in built.items()}, {s: b[1] for s, b in built.items()}


def signals_of(actual, adjusted, span=(T, T)):
    return find_signals(actual, adjusted, COSTS, span=span)


def one(actual, adjusted, sym="SPY"):
    got = [s for s in signals_of(actual, adjusted).signals if s.symbol == sym]
    assert len(got) == 1
    return got[0]


def only_trade(rows=None, **kw):
    a, j = market(SPY=dict(rows=rows, **kw))
    run = simulate_trades(a, j, [one(a, j)], COSTS)
    assert len(run.trades) == 1 and not run.skipped_signals and not run.gaps, run
    return run.trades[0]


# --- registry ------------------------------------------------------------------------------------------------


def test_registry_declares_strategy_5_variant_1_with_standard_costs():
    v = load_registry()[5]
    assert v.strategy == 5
    assert (v.risk_per_trade, v.commission_per_share, v.commission_min, v.slippage_per_share) == (
        D(100), D("0.005"), D("0.35"), D("0.01"))


def test_universe_is_the_16_fixed_funds_in_five_exposures():
    assert len(UNIVERSE) == 16 and set(EXPOSURE.values()) == {"Equities", "Bonds", "Gold", "Commodities", "Currencies"}
    assert sum(e == "Bonds" for e in EXPOSURE.values()) == 6


# --- AC1 signals ---------------------------------------------------------------------------------------------


def test_close_above_prior_100_high_with_positive_252_return_signals_with_stop_and_size_fixed_at_close():
    s = one(*market(SPY={}))
    assert (s.session, s.close) == (T, D(105))
    assert abs(s.atr - D("2.2")) < D("1e-20") and abs(s.stop - D("98.4")) < D("1e-20")
    assert s.shares == 15 and s.ret252 == D("0.05")


def test_close_equal_to_the_prior_100_high_does_not_signal_and_just_above_does():
    flat = market(SPY=dict(rows={0: (100, 106, 99, 100)}))  # prior-100 high close 100, T closes 100
    above = market(SPY=dict(rows={0: (100, 106, 99, "100.01")}))
    assert signals_of(*flat).signals == () and len(signals_of(*above).signals) == 1


def test_close_equal_to_a_higher_prior_close_does_not_signal():
    a, j = market(SPY=dict(rows={-5: (100, 106, 99, 105)}))  # prior-100 high close is 105, T closes 105
    assert signals_of(a, j).signals == ()


def test_non_positive_252_session_return_does_not_signal():
    zero = market(SPY=dict(rows={-252: (105, 106, 104, 105)}))
    neg = market(SPY=dict(rows={-252: (110, 111, 109, 110)}))
    pos = market(SPY=dict(rows={-252: (104, 105, 103, 104)}))
    assert signals_of(*zero).signals == () and signals_of(*neg).signals == ()
    assert len(signals_of(*pos).signals) == 1  # +1/104 > 0


def test_dollar_volume_under_10m_does_not_signal():
    # T-19..T: 19 closes of 100 and T at 105 -> average dollar volume 100.25 x volume
    assert signals_of(*market(SPY=dict(vol=99_700))).signals == ()  # $9.99M
    assert len(signals_of(*market(SPY=dict(vol=99_800))).signals) == 1  # $10.005M


def test_a_gap_in_the_lookback_window_excludes_the_day_and_is_reported():
    for r in (-50, -252):  # inside the 100-session window; at the 252-session return's start
        scan = signals_of(*market(SPY=dict(gap=(r,))))
        assert scan.signals == ()
        assert [(x.symbol, x.session) for x in scan.excluded] == [("SPY", T)]
        assert "missing" in scan.excluded[0].reason


def test_funds_outside_the_universe_are_not_scanned():
    assert signals_of(*market(QQQ={})).signals == ()


# --- AC2 entry -----------------------------------------------------------------------------------------------


def test_open_at_or_below_the_stop_enters_and_exits_at_that_open_and_is_a_trade():
    t = only_trade({1: (98, 99, 97, 98)})  # stop 98.4
    assert (t.entry_session, t.exit_session, t.exit_reason) == (day(1), day(1), "stop")
    assert (t.entry_price, t.exit_price, t.shares) == (D("98.01"), D("97.99"), 15)
    assert t.risk == D("6.6")  # planned: close - stop, since open - stop is not a risk
    # (97.99 - 98.01) x 15 - 2 x 0.35 = -1.00 ; risk dollars 15 x 6.6 = 99
    assert t.net_pnl == D("-1.00") and t.net_r == D("-1") / D(99)


def test_open_exactly_at_the_stop_also_enters_and_exits_at_the_open():
    t = only_trade({1: ("98.4", 99, 97, 98)})
    assert t.exit_session == day(1) and t.exit_price == D("98.39")


def test_open_above_the_stop_uses_the_actual_open_for_risk():
    t = only_trade({1: (106, 107, 105, 106), 2: (106, 106, 98, 106)})
    assert t.entry_price == D("106.01") and t.risk == D("106") - D("98.4")


def test_missing_entry_bar_skips_the_signal_with_its_reason():
    a, j = market(SPY=dict(gap=(1,)))
    run = simulate_trades(a, j, [one(a, j)], COSTS)
    assert run.trades == () and [x.reason for x in run.skipped_signals] == [
        f"entry bar {day(1)} missing or unusable (no bar)"]


def test_sizing_under_one_share_skips_the_signal_with_its_reason():
    a, j = market(SPY=dict(rows={0: (100, 900, 100, 800)}))  # TR 800 -> ATR 41.9, 3 ATR 125.7 > $100
    run = simulate_trades(a, j, [one(a, j)], COSTS)
    assert run.trades == () and len(run.skipped_signals) == 1
    assert run.skipped_signals[0].reason.startswith("sizing gives 0 shares")


# --- AC3 exits -----------------------------------------------------------------------------------------------


def test_a_day_whose_low_reaches_the_stop_exits_at_the_stop():
    t = only_trade({2: (105, 105, 98, 105)})  # low 98 <= 98.4, open above
    assert (t.exit_session, t.exit_reason, t.exit_price) == (day(2), "stop", D("98.39"))


def test_a_day_opening_at_or_below_the_stop_exits_at_its_open():
    t = only_trade({2: (98, 99, 97, 98)})
    assert (t.exit_session, t.exit_reason, t.exit_price) == (day(2), "stop", D("97.99"))
    assert t.exit_time == CAL.hours[day(2)][0]


def test_first_adjusted_close_below_the_prior_50_low_close_exits_at_the_next_open():
    t = only_trade({2: (100, 100, 99, 99), 3: ("99.5", 100, 99, "99.5")})  # prior-50 low close is 100
    assert (t.exit_session, t.exit_reason, t.exit_price) == (day(3), "trailing", D("99.49"))


def test_a_close_equal_to_the_prior_50_low_close_does_not_exit():
    a, j = market(SPY=dict(rows={2: (100, 101, 99, 100)}))
    run = simulate_trades(a, j, [one(a, j)], COSTS)
    assert run.trades == () and len(run.open_at_end) == 1


def test_trailing_exit_uses_adjusted_closes():
    # actual closes stay at 105 but the adjusted close on r2 falls below the adjusted prior low (100)
    a, j = market(SPY={})
    shift = lambda b: 10 if b.date.date() == day(2) else 0
    j["SPY"] = [bar(b.date.date(), b.open - shift(b), b.high - shift(b), b.low - shift(b), b.close - shift(b), b.volume)
                for b in j["SPY"]]
    run = simulate_trades(a, j, [one(a, j)], COSTS)
    assert [(t.exit_session, t.exit_reason) for t in run.trades] == [(day(3), "trailing")]


def test_stop_wins_on_a_day_both_exits_apply():
    t = only_trade({2: (100, 100, 98, 99)})  # low reaches the stop and the close is below the prior-50 low
    assert (t.exit_session, t.exit_reason, t.exit_price) == (day(2), "stop", D("98.39"))


# --- AC4 dividends -------------------------------------------------------------------------------------------


def test_distribution_over_the_ex_date_is_credited_per_share_held():
    # adjusted bars before r3 are 0.98 of actual: ex-date r3, P = r2 closes 105 -> 105 x (1 - 0.98) = 2.1 a share
    t = only_trade({5: (105, 105, 98, 105)}, scale_before=(3, "0.98"))
    assert t.exit_session == day(5) and t.dividend_per_share == D("2.1")
    # (98.39 - 105.01 + 2.1) x 15 - 0.70 = -68.5 ; risk 15 x (105.01 - ... open 105 - stop 98.4 = 6.6) = 99
    assert t.net_pnl == D("-68.50") and t.net_r == D("-68.5") / D("99")


def test_distribution_after_the_trade_exits_is_not_credited():
    t = only_trade({2: (105, 105, 98, 105)}, scale_before=(3, "0.98"))
    assert t.exit_session == day(2) and t.dividend_per_share == 0


# --- AC5 as-traded -------------------------------------------------------------------------------------------


def traded(**funds):
    a, j = market(**funds)
    sigs = list(signals_of(a, j).signals)
    return simulate_as_traded(a, j, sigs, COSTS), simulate_trades(a, j, sigs, COSTS)


def history(close_252):  # a fund whose 252-session return differs: its close at T-252
    return dict(rows={-252: (close_252, close_252 + 1, close_252 - 1, close_252)})


def test_at_most_2_open_per_exposure_ranked_by_252_session_return():
    run, every = traded(SPY=history(100), IWM=history(90), EFA=history(80), EEM=history(95))
    assert sorted(x.signal.symbol for x in run.open_at_end) == ["EFA", "IWM"]  # returns 31%, 17%; EEM 10%, SPY 5%
    assert sorted(c.signal.symbol for c, _ in run.refused) == ["EEM", "SPY"]
    assert all("2 positions already open in exposure Equities" in why for _, why in run.refused)
    assert len(every.open_at_end) == 4 and every.refused == ()


def test_equal_returns_break_ties_alphabetically():
    run, _ = traded(SPY={}, IWM={}, EEM={})
    assert sorted(x.signal.symbol for x in run.open_at_end) == ["EEM", "IWM"]
    assert [c.signal.symbol for c, _ in run.refused] == ["SPY"]


def test_other_exposures_are_not_limited_by_a_full_one():
    run, _ = traded(SPY={}, IWM={}, EEM={}, GLD={}, TLT={}, IEF={})
    assert sorted(x.signal.symbol for x in run.open_at_end) == ["EEM", "GLD", "IEF", "IWM", "TLT"]
    assert [c.signal.symbol for c, _ in run.refused] == ["SPY"]


def test_a_repeat_signal_while_the_fund_is_open_is_counted_in_both_runs():
    rows = {1: (105, 107, 105, 106), 2: (106, 107, 105, 106)}  # r1 closes above T's 105: a second signal
    a, j = market(SPY=dict(rows=rows))
    sigs = list(signals_of(a, j, span=(T, day(1))).signals)
    assert [s.session for s in sigs] == [T, day(1)]
    for run in (simulate_trades(a, j, sigs, COSTS), simulate_as_traded(a, j, sigs, COSTS)):
        assert len(run.open_at_end) == 1 and [s.session for s in run.repeat_signals] == [day(1)]


# --- AC6 exclusions ------------------------------------------------------------------------------------------


def test_a_trade_with_a_gap_while_open_or_open_at_the_end_is_excluded_and_listed_in_both_runs():
    a, j = market(SPY=dict(gap=(3,)), GLD={})
    sigs = list(signals_of(a, j).signals)
    for run in (simulate_trades(a, j, sigs, COSTS), simulate_as_traded(a, j, sigs, COSTS)):
        assert run.trades == ()
        assert [(g.signal.symbol, g.missing, g.reason) for g in run.gaps] == [("SPY", day(3), "no bar")]
        assert [g.signal.symbol for g in run.open_at_end] == ["GLD"]
        assert "data ends" in run.open_at_end[0].reason


# --- review follow-ups ---------------------------------------------------------------------------------------


def test_same_open_entries_all_count_toward_the_exposure_limit_even_if_one_stops_out_at_that_open():
    a, j = market(SPY=history(100), IWM=history(90), EEM=history(80))
    sigs = list(signals_of(a, j).signals)
    stop = next(s.stop for s in sigs if s.symbol == "EEM")
    for book in (a, j):  # EEM, the top-ranked, opens below its stop at T+1
        book["EEM"] = [bar(day(1), stop - 1, 106, stop - 2, 105, 100_000) if b.date == bar(day(1), 1, 1, 1, 1, 1).date
                       else b for b in book["EEM"]]
    run = simulate_as_traded(a, j, sigs, COSTS)
    assert [c.signal.symbol for c, _ in run.refused] == ["SPY"]


def test_fund_days_count_from_each_funds_first_bar():
    a, j = market(SPY={}, GLD={})
    a["GLD"], j["GLD"] = a["GLD"][291:], j["GLD"][291:]
    scan = find_signals(a, j, COSTS, span=(day(-9), day(0)))
    assert scan.fund_days == 20 and {x.symbol for x in scan.excluded} == {"GLD"}


def test_a_stop_exit_on_a_day_without_an_adjusted_bar_is_a_gap_not_a_trade():
    a, j = market(SPY=dict(rows={2: (105, 106, 90, 100)}))
    j["SPY"] = [b for b in j["SPY"] if b.date != a["SPY"][302].date]
    run = simulate_trades(a, j, list(signals_of(a, j).signals), COSTS)
    assert run.trades == () and len(run.gaps) == 1 and run.gaps[0].missing == day(2)


def _equities_full_then_efa_signals_at_day_5(spy_rows):
    """SPY and IWM fill Equities from T+1; EFA signals at day 5, entering at day 6's open."""
    efa = {r: (100, 101, 99, 100) for r in range(0, 5)} | {5: (100, 106, 100, 105)}
    a, j = market(SPY=dict(rows=spy_rows), IWM={}, EFA=dict(rows=efa))
    sigs = list(signals_of(a, j, span=(T, day(5))).signals)
    assert sorted((s.symbol, s.session) for s in sigs) == [("EFA", day(5)), ("IWM", T), ("SPY", T)]
    return simulate_as_traded(a, j, sigs, COSTS)


def test_a_stop_gap_at_the_entry_open_does_not_free_an_exposure_slot():
    run = _equities_full_then_efa_signals_at_day_5({6: (90, 91, 89, 90)})  # SPY opens below its 98.4 stop at day 6
    spy = next(x for x in run.trades if x.signal.symbol == "SPY")
    assert (spy.exit_session, spy.exit_reason) == (day(6), "stop")
    assert [c.signal.symbol for c, _ in run.refused] == ["EFA"]  # the gap was unknown at day 5's close


def test_a_trailing_exit_scheduled_at_the_signal_close_frees_its_slot_at_the_next_open():
    run = _equities_full_then_efa_signals_at_day_5({5: (99, "99.5", "98.9", 99)})  # closes below the 50-session low
    spy = next(x for x in run.trades if x.signal.symbol == "SPY")
    assert (spy.exit_session, spy.exit_reason) == (day(6), "trailing")
    assert run.refused == () and "EFA" in {x.signal.symbol for x in run.open_at_end}
