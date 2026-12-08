"""Strategy #3 on synthetic NYSE daily bars."""

from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal as D
from fractions import Fraction

import exchange_calendars as xc
import pytest

from research.breakout import as_traded, find_signals, simulate_trades
from research.trades import load_costs
from research.variants import load_registry
from tests.invariants.bars import NEW_YORK, bar, rebuild

T = date(2025, 6, 12)  # Thursday
SESSIONS = tuple(d.date() for d in xc.get_calendar("XNYS").sessions_in_range("2024-07-01", "2025-06-30"))


def day(offset):
    return SESSIONS[SESSIONS.index(T) + offset]


def daily(session, o, h, low, c, volume=1_000_000):
    return rebuild(bar(datetime.combine(session, time(), NEW_YORK), *map(D, (o, h, low, c))), volume=D(volume))


def market(*, close=82, price=100, volume=1_000_000, signal_day=T, half_range=1):
    actual, adjusted = {}, {}
    i = SESSIONS.index(signal_day)
    for session in SESSIONS[i - 199:i + 10]:
        actual[session] = daily(session, price, price + half_range, price - half_range, price, volume)
        p = 80 if session < signal_day else close
        adjusted[session] = daily(session, p, p + 1, p - 1, p)
    return actual, adjusted


def scan(actual, adjusted, is_member=lambda _symbol, _session: True, span=(T, T)):
    return find_signals({"XYZ": list(actual.values())}, {"XYZ": list(adjusted.values())},
                        is_member, load_costs(3), span=span)


def test_registry_declares_breakout_variant_with_standard_costs():
    variant = load_registry()[3]
    assert variant.strategy == 3 and variant.hypothesis.strip()
    costs = load_costs(3)
    assert costs.risk_per_trade == D(100)
    assert costs.commission_per_share == D("0.005")
    assert costs.commission_min == D("0.35")
    assert costs.slippage_per_share == D("0.01")


def test_signal_uses_adjusted_breakout_and_actual_prices_to_size_at_the_close():
    actual, adjusted = market()
    result = scan(actual, adjusted)
    (signal,) = result.signals
    assert result.member_days == 1 and result.excluded == ()
    assert (signal.symbol, signal.session, signal.close) == ("XYZ", T, D(100))
    assert (signal.atr, signal.stop, signal.shares, signal.strength) == (D(2), D(96), 25, Fraction(25, 41))


@pytest.mark.parametrize("offset, expected_signals", [(-21, 1), (-20, 0), (-1, 0)])
def test_breakout_is_strictly_above_the_high_of_exactly_the_prior_twenty_sessions(offset, expected_signals):
    actual, adjusted = market()
    session = day(offset)
    adjusted[session] = daily(session, 80, 82, 79, 80)
    assert len(scan(actual, adjusted).signals) == expected_signals


def test_close_equal_to_the_200_session_sma_does_not_signal():
    actual, adjusted = market()
    for offset in range(-199, -20):
        adjusted[day(offset)] = daily(day(offset), 82, 83, 81, 82)
    # 20 closes at 80 and one at 122 offset one another around the other closes at 82.
    adjusted[day(-199)] = daily(day(-199), 122, 123, 121, 122)
    assert scan(actual, adjusted).signals == ()
    adjusted[day(-199)] = daily(day(-199), 121, 122, 120, 121)
    assert len(scan(actual, adjusted).signals) == 1


def test_actual_price_and_trailing_dollar_volume_floors_are_inclusive():
    actual, adjusted = market(price=10, volume=5_000_000)
    assert len(scan(actual, adjusted).signals) == 1
    # Only reducing today's volume makes the trailing average fall below the threshold.
    actual[T] = daily(T, 10, 11, 9, 10, 4_999_999)
    assert scan(actual, adjusted).signals == ()
    actual[T] = daily(T, "9.99", 11, 9, "9.99", 6_000_000)
    assert scan(actual, adjusted).signals == ()


def test_only_members_on_the_signal_date_are_evaluated():
    actual, adjusted = market()
    result = scan(actual, adjusted, lambda symbol, session: symbol == "XYZ" and session == day(1),
                  span=(T, day(1)))
    assert result.member_days == 1 and result.signals == ()


@pytest.mark.parametrize("series, offset", [("actual", -19), ("adjusted", -30)])
def test_a_required_lookback_gap_excludes_the_day_and_names_the_missing_session(series, offset):
    actual, adjusted = market()
    (actual if series == "actual" else adjusted).pop(day(offset))
    result = scan(actual, adjusted)
    assert result.signals == ()
    (excluded,) = result.excluded
    assert (excluded.symbol, excluded.session) == ("XYZ", T)
    assert series in excluded.reason and str(day(offset)) in excluded.reason


def test_excluded_member_day_names_every_missing_session_in_each_required_lookback():
    actual, adjusted = market()
    for bars, offsets in ((actual, (-20, -8, -5)), (adjusted, (-30, -24))):
        for offset in offsets:
            bars.pop(day(offset))

    result = scan(actual, adjusted)
    assert result.signals == () and result.member_days == 1
    (excluded,) = result.excluded
    assert excluded.session == T
    for series, offsets in (("actual", (-8, -5)), ("adjusted", (-30, -24))):
        for offset in offsets:
            assert f"{series} {day(offset)}: no bar" in excluded.reason
    assert f"actual {day(-20)}" not in excluded.reason


def test_the_200_session_trend_window_only_requires_adjusted_bars():
    actual, adjusted = market()
    actual.pop(day(-20))  # This is in the adjusted breakout lookback, outside the actual liquidity and ATR windows.
    result = scan(actual, adjusted)
    assert len(result.signals) == 1 and result.excluded == ()


def test_duplicate_malformed_and_non_session_bars_are_reported():
    actual, adjusted = market()
    actual["duplicate"] = actual[day(-4)]
    bad = day(-9)
    adjusted[bad] = rebuild(adjusted[bad], low=None)
    saturday = date(2025, 6, 14)
    actual[saturday] = daily(saturday, 100, 101, 99, 100)
    result = scan(actual, adjusted)
    assert result.signals == () and len(result.excluded) == 1
    ignored = {session: reason for _, session, reason in result.ignored}
    assert "duplicate" in ignored[day(-4)]
    assert "adjusted" in ignored[bad]
    assert "no NYSE session" in ignored[saturday]


def simulate(actual, adjusted, *, costs=None, **options):
    (signal,) = scan(actual, adjusted).signals
    return simulate_trades({"XYZ": list(actual.values())}, {"XYZ": list(adjusted.values())}, [signal],
                           costs or load_costs(3), **options)


@pytest.mark.parametrize("opening, reason", [(None, "no bar"), (96, "at or below the stop"), (95, "at or below the stop")])
def test_missing_or_gap_down_entry_is_reported_without_entering(opening, reason):
    actual, adjusted = market()
    if opening is None:
        actual.pop(day(1))
    else:
        actual[day(1)] = daily(day(1), opening, 102, opening, 101)
    run = simulate(actual, adjusted)
    assert run.trades == run.open_trades == run.gaps == ()
    (skip,) = run.skipped_signals
    assert reason in skip.reason and str(day(1)) in skip.reason


def test_entry_open_above_the_reported_high_is_recorded_as_a_gap():
    actual, adjusted = market()
    session = day(1)
    actual[session] = rebuild(actual[session], open=D(105))
    run = simulate(actual, adjusted)

    assert run.trades == run.open_trades == run.skipped_signals == ()
    (gap,) = run.gaps
    assert (gap.entry_session, gap.missing, gap.entry_price, gap.flat_by) == (session, session, D("105.01"), None)
    assert "outside the reported range" in gap.reason


def test_sizing_under_one_share_is_reported():
    actual, adjusted = market()
    for offset in range(-13, 1):
        actual[day(offset)] = daily(day(offset), 100, 160, 40, 100)
    run = simulate(actual, adjusted)
    assert run.trades == run.open_trades == run.gaps == ()
    assert "0 shares" in run.skipped_signals[0].reason


def test_friday_entry_and_stop_use_fixed_size_and_actual_risk_after_an_entry_gap_up():
    actual, adjusted = market()
    actual[day(1)] = daily(day(1), 101, 102, 96, 100)
    (trade,) = simulate(actual, adjusted).trades
    assert day(1) == date(2025, 6, 13)
    assert (trade.entry_time, trade.entry_price) == (datetime(2025, 6, 13, 9, 30, tzinfo=NEW_YORK), D("101.01"))
    assert (trade.exit_reason, trade.exit_price) == ("stop", D("95.99"))
    assert (trade.shares, trade.stop, trade.risk, trade.risk_dollars) == (25, D(96), D(5), D(125))
    assert (trade.commission, trade.net_pnl, trade.net_r) == (D("0.70"), D("-126.20"), D("-1.0096"))
    (sensitivity,) = simulate(actual, adjusted, costs=replace(load_costs(3), slippage_per_share=D("0.02"))).trades
    assert sensitivity.net_r == D("-1.0136")


@pytest.mark.parametrize("opening", [96, 93])
def test_stop_gap_fills_at_the_open_including_exactly_at_the_stop(opening):
    actual, adjusted = market()
    actual[day(2)] = daily(day(2), opening, 99, 92, 98)
    (trade,) = simulate(actual, adjusted).trades
    assert trade.exit_time == datetime(2025, 6, 16, 9, 30, tzinfo=NEW_YORK)
    assert (trade.exit_reason, trade.exit_price) == ("stop", D(opening) - D("0.01"))


def test_open_below_the_reported_low_cannot_fill_a_stop():
    actual, adjusted = market()
    session = day(2)
    actual[session] = rebuild(actual[session], open=D(93))
    run = simulate(actual, adjusted)

    assert run.trades == run.open_trades == run.skipped_signals == ()
    (gap,) = run.gaps
    assert gap.missing == session and gap.flat_by is None
    assert "outside the reported range" in gap.reason


def test_open_above_the_reported_high_cannot_price_a_donchian_exit():
    actual, adjusted = market()
    adjusted[day(2)] = daily(day(2), 80, 81, 77, 78)
    session = day(3)
    actual[session] = rebuild(actual[session], open=D(105))
    run = simulate(actual, adjusted)

    assert run.trades == run.open_trades == run.skipped_signals == ()
    (gap,) = run.gaps
    assert gap.missing == session and "outside the reported range" in gap.reason


def test_sizing_uses_the_unrounded_mean_of_actual_true_ranges():
    actual, adjusted = market()
    # 10 ranges of 8, 2 of 6 and 2 of 4 add up to 100, so the exact size is 7 shares.
    for offset, half_range in enumerate([4] * 10 + [3, 3, 2, 2], start=-13):
        actual[day(offset)] = daily(day(offset), 100, 100 + half_range, 100 - half_range, 100)
    (signal,) = scan(actual, adjusted).signals
    assert signal.atr == D(100) / 14 and signal.shares == 7


def test_atr_includes_the_gap_from_the_previous_actual_close():
    actual, adjusted = market()
    actual[T] = daily(T, 110, 111, 109, 110)
    (signal,) = scan(actual, adjusted).signals
    assert signal.atr == D(37) / 14
    assert (signal.stop, signal.shares) == (D("104.7142857142857142857142857"), 18)


def test_commission_uses_the_per_share_rate_on_both_sides_when_it_exceeds_the_minimum():
    actual, adjusted = market(half_range=D("0.25"))
    actual[day(1)] = daily(day(1), 100, 101, 99, 100)
    (trade,) = simulate(actual, adjusted).trades
    assert (trade.shares, trade.commission, trade.net_r) == (100, D("1.00"), D("-1.03"))


def test_trade_holds_over_the_weekend_and_an_earnings_gap_then_exits_at_the_next_open():
    actual, adjusted = market()
    friday = day(1)
    earnings_session = day(2)  # synthetic Monday earnings gap, with the stop untouched
    adjusted[friday] = daily(friday, 82, 83, 79, 79)  # equality with the prior low does not exit
    actual[earnings_session] = daily(earnings_session, 106, 109, 105, 108)
    adjusted[earnings_session] = daily(earnings_session, 82, 83, 77, 78)
    next_open = day(3)
    actual[next_open] = rebuild(daily(next_open, 105, 107, 104, 106), close=None)
    (trade,) = simulate(actual, adjusted).trades
    assert (trade.entry_session, earnings_session) == (date(2025, 6, 13), date(2025, 6, 16))
    assert (trade.exit_reason, trade.exit_price) == ("donchian", D("104.99"))
    assert trade.exit_time == datetime(2025, 6, 17, 9, 30, tzinfo=NEW_YORK)


@pytest.mark.parametrize("offset, exits", [(-9, True), (-8, False)])
def test_donchian_exit_uses_exactly_the_prior_ten_sessions(offset, exits):
    actual, adjusted = market()
    adjusted[day(offset)] = daily(day(offset), 80, 81, 77, 80)
    adjusted[day(2)] = daily(day(2), 80, 81, 78, 78)
    run = simulate(actual, adjusted)
    assert bool(run.trades) == exits and bool(run.open_trades) != exits


def test_intraday_stop_takes_precedence_over_the_same_sessions_donchian_exit():
    actual, adjusted = market()
    actual[day(2)] = daily(day(2), 100, 101, 96, 100)
    adjusted[day(2)] = daily(day(2), 80, 81, 77, 78)
    (trade,) = simulate(actual, adjusted).trades
    assert (trade.exit_reason, trade.exit_price) == ("stop", D("95.99"))
    assert trade.exit_time == datetime(2025, 6, 16, 16, tzinfo=NEW_YORK)


@pytest.mark.parametrize("offset", [1, 2], ids=["entry-session", "held-session"])
@pytest.mark.parametrize("missing", [True, False], ids=["missing-adjusted-bar", "unusable-adjusted-bar"])
def test_an_intraday_stop_on_a_session_with_an_adjusted_bar_gap_is_excluded(offset, missing):
    actual, adjusted = market()
    session = day(offset)
    actual[session] = daily(session, 100, 101, 96, 100)
    if missing:
        adjusted.pop(session)
    else:
        adjusted[session] = rebuild(adjusted[session], close=None)
    run = simulate(actual, adjusted)
    assert run.trades == run.open_trades == run.skipped_signals == ()
    (gap,) = run.gaps
    assert gap.missing == session and "adjusted bar" in gap.reason


@pytest.mark.parametrize("series", ["actual", "adjusted", "exit open"])
def test_missing_bars_while_holding_are_reported_with_the_session_and_reason(series):
    actual, adjusted = market()
    missing = day(2)
    if series == "exit open":
        adjusted[day(2)] = daily(day(2), 80, 81, 77, 78)
        missing = day(3)
    (adjusted if series == "adjusted" else actual).pop(missing)
    run = simulate(actual, adjusted)
    assert run.trades == run.open_trades == run.skipped_signals == ()
    (gap,) = run.gaps
    assert (gap.entry_session, gap.missing) == (day(1), missing)
    assert series in gap.reason and "no bar" in gap.reason


def test_an_entry_with_a_usable_open_and_unusable_later_prices_is_reported_as_an_open_trade_gap():
    actual, adjusted = market()
    actual[day(1)] = rebuild(actual[day(1)], high=None)
    run = simulate(actual, adjusted)
    assert run.trades == run.open_trades == run.skipped_signals == ()
    (gap,) = run.gaps
    assert (gap.entry_session, gap.missing) == (day(1), day(1))


@pytest.mark.parametrize("pending_exit", [False, True])
def test_open_trades_are_reported_without_reading_beyond_the_evaluation_window(pending_exit):
    actual, adjusted = market()
    if pending_exit:
        adjusted[day(2)] = daily(day(2), 80, 81, 77, 78)
    actual[day(3)] = daily(day(3), 91, 94, 90, 92)
    run = simulate(actual, adjusted, end=day(2))
    assert run.trades == run.gaps == run.skipped_signals == ()
    (open_trade,) = run.open_trades
    assert (open_trade.entry_session, open_trade.as_of, open_trade.exit_pending) == (day(1), day(2), pending_exit)


def portfolio(markets, *, end=day(6)):
    actual = {symbol: list(a.values()) for symbol, (_, a, _) in markets.items()}
    adjusted = {symbol: list(j.values()) for symbol, (_, _, j) in markets.items()}
    costs = load_costs(3)
    signals = find_signals(actual, adjusted, lambda symbol, session: markets[symbol][0] == session,
                           costs).signals
    assert len(signals) == len(markets)
    run = simulate_trades(actual, adjusted, signals, costs, end=end)
    return as_traded(run.trades, run.gaps, run.open_trades)


def test_a_later_dividend_restatement_does_not_change_which_breakouts_are_taken():
    markets = {"Z": (T, *market(close=84)), "A": (T, *market(close=D("82.1"))), "B": (T, *market())}
    before = portfolio(markets)
    assert [t.signal.symbol for t in before.open_trades] == ["Z", "A"]

    adjusted = markets["A"][2]
    for session, original in adjusted.items():
        if session <= T:
            adjusted[session] = daily(
                session, original.open * D("0.8"), original.high * D("0.8"),
                original.low * D("0.8"), original.close * D("0.8"),
            )

    after = portfolio(markets)
    assert [t.signal.symbol for t in after.open_trades] == ["Z", "A"]


def test_daily_limit_ranks_by_strength_over_atr_then_alphabetically_even_for_a_later_gap():
    markets = {"Z": (T, *market(close=84)), "B": (T, *market(close=82, price=82)),
               "A": (T, *market(close=83, price=83, half_range=2)), "C": (T, *market(close=83, half_range=4))}
    markets["Z"][1].pop(day(2))
    result = portfolio(markets)
    assert [g.signal.symbol for g in result.gaps] == ["Z"]
    assert [t.signal.symbol for t in result.open_trades] == ["A"]  # A and B have equal normalized strength
    assert [(t.signal.symbol, "2 new entries" in reason) for t, reason in result.skipped] == [
        ("B", True), ("C", True)]


def test_an_inconsistent_daily_range_cannot_reassign_an_entry_slot_at_the_open():
    markets = {symbol: (T, *market(close=close)) for symbol, close in zip("ABC", (84, 83, 82))}
    session = day(1)
    actual = markets["A"][1]
    actual[session] = daily(session, 105, 106, 99, 100)
    before = portfolio(markets)
    assert [t.signal.symbol for t in before.open_trades] == ["A", "B"]

    actual[session] = rebuild(actual[session], high=D(101))
    after = portfolio(markets)
    assert [(g.signal.symbol, g.missing) for g in after.gaps] == [("A", session)]
    assert [t.signal.symbol for t in after.open_trades] == ["B"]
    assert after.skipped == before.skipped


@pytest.mark.parametrize("exit_at_open", [True, False])
def test_six_open_positions_include_unresolved_gaps_and_only_open_exits_free_slots_at_that_open(exit_at_open):
    markets = {symbol: (day(i // 2), *market(signal_day=day(i // 2))) for i, symbol in enumerate("ABCDEFG")}
    markets["B"][1].pop(day(2))  # B's missing exit leaves its slot occupied.
    markets["A"][1][day(4)] = daily(day(4), 95 if exit_at_open else 100, 101, 95, 100)
    result = portfolio(markets)
    assert [t.signal.symbol for t in result.trades] == ["A"]
    assert [g.signal.symbol for g in result.gaps] == ["B"]
    expected_open = list("CDEFG" if exit_at_open else "CDEF")
    assert [t.signal.symbol for t in result.open_trades] == expected_open
    expected_skips = [] if exit_at_open else [("G", f"as-traded: 6 positions already open on {day(4)}")]
    assert [(t.signal.symbol, reason) for t, reason in result.skipped] == expected_skips


@pytest.mark.parametrize("adjusted_open", ["usable", "missing", "outside range"])
def test_donchian_exit_without_an_actual_fill_releases_its_slot_at_the_first_usable_open(adjusted_open):
    markets = {symbol: (day(i // 2 - 1), *market(signal_day=day(i // 2 - 1))) for i, symbol in enumerate("ABCDEFG")}
    markets["H"] = (day(3), *market(signal_day=day(3)))
    _, actual, adjusted = markets["A"]
    adjusted[day(2)] = daily(day(2), 80, 81, 77, 78)
    exit_session = day(3)
    actual.pop(exit_session)
    if adjusted_open == "missing":
        adjusted.pop(exit_session)
    elif adjusted_open == "outside range":
        adjusted[exit_session] = rebuild(adjusted[exit_session], open=D(90))

    result = portfolio(markets)

    assert result.trades == ()
    (gap,) = result.gaps
    assert (gap.signal.symbol, gap.missing) == ("A", exit_session)
    assert gap.reason == "Donchian exit open: no bar"
    if adjusted_open == "usable":
        flat_session, taken, skipped, skipped_day = day(3), "G", "H", day(4)
    else:
        flat_session, taken, skipped, skipped_day = day(4), "H", "G", day(3)
    assert gap.flat_by == datetime.combine(flat_session, time(9, 30), NEW_YORK)
    assert [t.signal.symbol for t in result.open_trades] == [*"BCDEF", taken]
    assert [(t.signal.symbol, reason) for t, reason in result.skipped] == [
        (skipped, f"as-traded: 6 positions already open on {skipped_day}")
    ]


@pytest.mark.parametrize("exit_evidence", ["stop at open", "intraday stop", "donchian"])
def test_a_gap_keeps_its_slot_until_later_data_proves_the_position_is_flat(exit_evidence):
    markets = {symbol: (day(i // 2), *market(signal_day=day(i // 2))) for i, symbol in enumerate("ABCDEFG")}
    markets["H"] = (day(4), *market(signal_day=day(4)))
    _, actual, adjusted = markets["B"]
    actual.pop(day(2))
    if exit_evidence == "donchian":
        adjusted[day(3)] = daily(day(3), 80, 81, 77, 78)
    else:
        opening = 96 if exit_evidence == "stop at open" else 100
        actual[day(4)] = daily(day(4), opening, 101, 96, 100)

    result = portfolio(markets)
    assert result.trades == ()
    assert [(g.signal.symbol, g.missing) for g in result.gaps] == [("B", day(2))]
    taken, skipped, skipped_day = ("H", "G", day(4)) if exit_evidence == "intraday stop" else ("G", "H", day(5))
    assert [t.signal.symbol for t in result.open_trades] == [*"ACDEF", taken]
    assert [(t.signal.symbol, reason) for t, reason in result.skipped] == [
        (skipped, f"as-traded: 6 positions already open on {skipped_day}")
    ]


@pytest.mark.parametrize("missing_field", ["volume", "close"])
def test_a_stop_touch_on_a_partial_bar_releases_a_gapped_positions_slot_after_that_session(missing_field):
    markets = {symbol: (day(i // 2), *market(signal_day=day(i // 2))) for i, symbol in enumerate("ABCDEFG")}
    markets["H"] = (day(4), *market(signal_day=day(4)))
    actual = markets["B"][1]
    actual.pop(day(2))
    stop_session = day(4)
    actual[stop_session] = rebuild(daily(stop_session, 100, 101, 96, 100), **{missing_field: None})

    result = portfolio(markets)

    assert result.trades == ()
    (gap,) = result.gaps
    assert (gap.signal.symbol, gap.missing) == ("B", day(2))
    assert gap.flat_by == datetime.combine(stop_session, time(16), NEW_YORK)
    assert [t.signal.symbol for t in result.open_trades] == list("ACDEFH")
    assert [(t.signal.symbol, reason) for t, reason in result.skipped] == [
        ("G", f"as-traded: 6 positions already open on {stop_session}")
    ]


@pytest.mark.parametrize("defect", ["contradictory low", "duplicate bar"])
def test_an_unreliable_low_cannot_release_a_gapped_positions_slot(defect):
    actual, adjusted = market()
    missing, stop_session = day(2), day(4)
    actual.pop(missing)
    stop_bar = daily(stop_session, 100, 101, 96, 100)
    if defect == "contradictory low":
        stop_bar = rebuild(stop_bar, open=D(95), close=None)
    else:
        actual["duplicate"] = actual[stop_session]
    actual[stop_session] = stop_bar

    result = simulate(actual, adjusted)

    assert result.trades == ()
    (gap,) = result.gaps
    assert (gap.missing, gap.flat_by) == (missing, None)


@pytest.mark.parametrize("missing_volume_on", [(2,), (3,), (2, 3)], ids=["lookback", "breach", "both"])
def test_donchian_exit_can_release_a_gapped_positions_slot_without_adjusted_volume(missing_volume_on):
    markets = {symbol: (day(i // 2), *market(signal_day=day(i // 2))) for i, symbol in enumerate("ABCDEFG")}
    markets["H"] = (day(4), *market(signal_day=day(4)))
    _, actual, adjusted = markets["B"]
    actual.pop(day(2))
    adjusted[day(3)] = daily(day(3), 80, 81, 77, 78)
    for offset in missing_volume_on:
        session = day(offset)
        adjusted[session] = rebuild(adjusted[session], volume=None)

    result = portfolio(markets)

    assert result.trades == ()
    (gap,) = result.gaps
    assert (gap.signal.symbol, gap.missing) == ("B", day(2))
    assert gap.flat_by == datetime.combine(day(4), time(9, 30), NEW_YORK)
    assert [t.signal.symbol for t in result.open_trades] == list("ACDEFG")
    assert [(t.signal.symbol, reason) for t, reason in result.skipped] == [
        ("H", f"as-traded: 6 positions already open on {day(5)}")
    ]
