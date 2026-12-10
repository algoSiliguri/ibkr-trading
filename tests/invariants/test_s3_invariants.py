"""Strategy #3 under the locked invariants (ADR 0003): I1 no lookahead, I3 conservation, I4 cost monotonicity, I5
boundaries. I2 (long/short mirror) does not apply: strategy #3 is long only (PRODUCT.md, Strategy #3 rules).
Each strategy #1 invariant file declares STRATEGIES; test_strategies_covered.py checks this file backs every one that
names strategy 3. Markets are 200 sessions of calm history, a breakout on T and a random path after it, with random
data defects, on both the actual and the dividend-adjusted series.
"""

import re
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal as D
from fractions import Fraction
from pathlib import Path

import exchange_calendars as xc
import pytest
from hypothesis import event, given, settings
from hypothesis import strategies as st

import research.breakout as B
from research.breakout import OpenTrade, Signal, as_traded, find_signals, simulate_trades
from research.trades import load_costs
from tests.invariants.bar_builder import rebuild
from tests.invariants.bars import CENT, NEW_YORK, bar, variants_for

COVERS = {"I1", "I3", "I4", "I5"}
pytestmark = pytest.mark.parametrize("variant", variants_for(3), ids=lambda v: f"variant{v.id}")
RULES = (Path(__file__).parents[2] / "docs" / "strategies" / "03-trend-breakout.md").read_text()
FEW = settings(max_examples=40)  # each example scans 200+ sessions of daily bars: keep the gate fast
SESSIONS = tuple(d.date() for d in xc.get_calendar("XNYS").sessions_in_range("2024-07-01", "2025-06-30"))
T = date(2025, 6, 12)
SUNDAY = date(2025, 6, 15)
AFTER = 10


def day(offset):
    return SESSIONS[SESSIONS.index(T) + offset]


def daily(session, o, h, low, c, volume=1_000_000):
    return rebuild(bar(datetime.combine(session, time(), NEW_YORK), *map(D, (o, h, low, c))), volume=D(volume))


def _day(b):
    return b.date.astimezone(NEW_YORK).date()


def base(price=100, volume=1_000_000):
    """(actual, adjusted) as {session: bar}: a breakout on T (stop 96, 25 shares), flat afterwards."""
    actual, adjusted = {}, {}
    i = SESSIONS.index(T)
    for s in SESSIONS[i - 199:i + AFTER + 1]:
        actual[s] = daily(s, price, price + 1, price - 1, price, volume)
        p = 80 if s < T else 82
        adjusted[s] = daily(s, p, p + 1, p - 1, p)
    return actual, adjusted


def scan(actual, adjusted, costs, span=(T, T)):
    return find_signals({"XYZ": list(actual.values())}, {"XYZ": list(adjusted.values())},
                        lambda _s, _d: True, costs, span=span)


@st.composite
def markets(draw, defects=True):
    """(actual, adjusted) bar lists: a signal on T, random paths after it, optional missing / doubled / bad / off-calendar bars."""
    actual, adjusted = base()
    price, adj = D(100), D(82)
    for s in SESSIONS[SESSIONS.index(T) + 1:SESSIONS.index(T) + AFTER + 1]:
        o = max(price + D(draw(st.integers(-300, 300))) * CENT, D(1))
        c = max(o + D(draw(st.integers(-500, 500))) * CENT, D(1))
        hi = max(o, c) + D(draw(st.integers(0, 400))) * CENT
        lo = max(min(o, c) - D(draw(st.integers(0, 400))) * CENT, D("0.01"))
        actual[s] = daily(s, o, hi, lo, c)
        price = c
        ao = max(adj + D(draw(st.integers(-200, 200))) * CENT, D(1))
        ac = max(ao + D(draw(st.integers(-400, 400))) * CENT, D(1))
        adjusted[s] = daily(s, ao, max(ao, ac) + D(draw(st.integers(0, 300))) * CENT,
                            max(min(ao, ac) - D(draw(st.integers(0, 300))) * CENT, D("0.01")), ac)
        adj = ac
    out = []
    for series in (actual, adjusted):
        bars = list(series.values())
        if defects:
            for i in sorted(set(draw(st.lists(st.integers(len(bars) - 40, len(bars) - 1), max_size=3))), reverse=True):
                kind = draw(st.sampled_from(["missing", "doubled", "bad"]))
                if kind == "missing":
                    del bars[i]
                elif kind == "doubled":
                    bars.insert(i, bars[i])
                else:
                    bars[i] = rebuild(bars[i], open=None)
        out.append(bars)
    if defects and draw(st.booleans()):
        out[0].append(daily(SUNDAY, 1, 1, 1, 1))
    return tuple(out)


def run(mk, variant, costs=None, span=None):
    actual, adjusted = mk
    costs = costs or load_costs(variant.id)
    a, j = {"XYZ": actual}, {"XYZ": adjusted}
    sc = find_signals(a, j, lambda _s, _d: True, costs, span=span)
    return sc, simulate_trades(a, j, sc.signals, costs)


# --- I1 no lookahead --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets(), cut=st.integers(0, AFTER))
def test_i1_bars_after_a_day_never_change_what_that_days_close_decided(variant, mk, cut):
    actual, adjusted = mk
    last = day(cut)
    full, _ = run(mk, variant)
    cut_scan, _ = run(([b for b in actual if _day(b) <= last], [b for b in adjusted if _day(b) <= last]), variant)
    assert cut_scan.signals == tuple(s for s in full.signals if s.session <= last)
    assert list(cut_scan.excluded) == [e for e in full.excluded if e.session <= last]


@FEW
@given(mk=markets(defects=False))
def test_i1_a_trade_is_decided_only_by_bars_up_to_its_exit_session(variant, mk):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    _, r = run(mk, variant)
    for t in r.trades:
        a = {"XYZ": [b for b in actual if _day(b) <= t.exit_session]}
        j = {"XYZ": [b for b in adjusted if _day(b) <= t.exit_session]}
        assert simulate_trades(a, j, [t.signal], costs).trades == (t,)
    event(f"trades: {min(len(r.trades), 2)}")


@FEW
@given(mk=markets(defects=False), cut=st.integers(0, AFTER - 1))
def test_i1_an_open_trade_or_pending_exit_does_not_depend_on_bars_after_the_window_end(variant, mk, cut):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    sc, _ = run(mk, variant, span=(T, T))
    end = day(cut)
    a, j = {"XYZ": actual}, {"XYZ": adjusted}
    full = simulate_trades(a, j, sc.signals, costs, end=end)
    cut_run = simulate_trades({"XYZ": [b for b in actual if _day(b) <= end]},
                              {"XYZ": [b for b in adjusted if _day(b) <= end]}, sc.signals, costs, end=end)
    assert full == cut_run


# --- I3 conservation --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets())
def test_i3_every_signal_has_exactly_one_outcome_and_every_bar_and_member_day_is_accounted_for(variant, mk):
    actual, adjusted = mk
    sc, r = run(mk, variant)
    spanned, _ = run(mk, variant, span=(day(-5), day(AFTER)))
    assert spanned.member_days == sum(day(-5) <= d <= day(AFTER) for d in SESSIONS)  # independent NYSE count
    key = lambda s: (s.symbol, s.session)
    got = [*(t.signal for t in r.trades), *(x.signal for x in r.skipped_signals), *(g.signal for g in r.gaps),
           *(o.signal for o in r.open_trades)]
    assert sorted(got, key=key) == sorted(sc.signals, key=key)
    assert all(x.reason for x in (*r.skipped_signals, *r.gaps, *sc.excluded))
    days = [s.session for s in sc.signals] + [e.session for e in sc.excluded]
    assert len(set(days)) == len(days)  # a member-day is a signal or excluded, never both
    for name, bars in (("actual", actual), ("adjusted", adjusted)):
        seen = [_day(b) for b in bars]
        reported = {d for _, d, why in sc.ignored if f"({name})" in why}
        assert reported == ({SUNDAY} if name == "actual" and SUNDAY in seen else set())
        rejected = {d for _, d, why in sc.ignored if why.startswith(f"{name} bar rejected")}
        assert rejected == {d for d in set(seen) if seen.count(d) > 1 and d != SUNDAY} | \
            {_day(b) for b in bars if b.open is None}
    for t in (*r.trades, *r.gaps, *r.open_trades):
        assert t.entry_time.utcoffset() == t.entry_time.astimezone(NEW_YORK).utcoffset() is not None
    for t in r.trades:
        assert t.exit_time.utcoffset() == t.exit_time.astimezone(NEW_YORK).utcoffset() is not None
    event(f"signals: {min(len(sc.signals), 2)}")


@FEW
@given(mk=markets(defects=False), pick=st.integers(0, 3))
def test_i3_a_bar_missing_while_a_trade_is_open_makes_it_a_reported_gap_not_a_changed_trade(variant, mk, pick):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    _, r = run(mk, variant)
    for t in r.trades:
        held = [_day(b) for b in actual if t.entry_session <= _day(b) <= t.exit_session]
        gone = held[pick % len(held)]
        again = simulate_trades({"XYZ": [b for b in actual if _day(b) != gone]}, {"XYZ": adjusted}, [t.signal], costs)
        assert t not in again.trades and not again.open_trades
        if gone == t.entry_session:
            assert [x.signal for x in again.skipped_signals] == [t.signal] and not again.gaps
        else:
            assert [(g.signal, g.missing) for g in again.gaps] == [(t.signal, gone)] and not again.skipped_signals


@FEW
@given(mk=markets(defects=False))
def test_i3_the_as_traded_run_takes_or_skips_every_entered_position_exactly_once(variant, mk):
    _, r = run(mk, variant)
    at = as_traded(r.trades, r.gaps, r.open_trades)
    entered = [*r.trades, *r.gaps, *r.open_trades]
    out = [*at.trades, *at.gaps, *at.open_trades, *(p for p, _ in at.skipped)]
    assert sorted(out, key=lambda p: (p.entry_time, p.signal.symbol)) == \
        sorted(entered, key=lambda p: (p.entry_time, p.signal.symbol))
    assert all(why for _, why in at.skipped)


# --- I4 monotonicity ---------------------------------------------------------------------------------------------


def _shape(t):
    return (t.signal, t.entry_time, t.shares, t.stop, t.exit_time, t.exit_reason)


@FEW
@given(mk=markets(defects=False), extra=st.integers(1, 5))
def test_i4_more_slippage_keeps_the_same_trades_and_lowers_every_net_r(variant, mk, extra):
    base_costs = load_costs(variant.id)
    worse = replace(base_costs, slippage_per_share=base_costs.slippage_per_share + extra * CENT)
    sc, x = run(mk, variant, base_costs)
    sc_worse, y = run(mk, variant, worse)
    assert sc_worse.signals == sc.signals
    assert [_shape(t) for t in x.trades] == [_shape(t) for t in y.trades]
    assert (x.skipped_signals, x.gaps) == (y.skipped_signals, y.gaps)
    assert [(o.signal, o.entry_time, o.exit_pending) for o in x.open_trades] == \
        [(o.signal, o.entry_time, o.exit_pending) for o in y.open_trades]
    assert all(q.net_r < p.net_r for p, q in zip(x.trades, y.trades))


@FEW
@given(mk=markets(defects=False), extra=st.integers(1, 5))
def test_i4_higher_commission_keeps_the_same_trades_and_lowers_every_net_r(variant, mk, extra):
    base_costs = load_costs(variant.id)
    worse = replace(base_costs, commission_per_share=base_costs.commission_per_share + extra,
                    commission_min=base_costs.commission_min + extra)
    sc, x = run(mk, variant, base_costs)
    sc_worse, y = run(mk, variant, worse)
    assert sc_worse.signals == sc.signals
    assert [_shape(t) for t in x.trades] == [_shape(t) for t in y.trades]
    assert all(q.net_r < p.net_r for p, q in zip(x.trades, y.trades))


# --- I5 boundaries -------------------------------------------------------------------------------------------------


def test_i5_code_constants_are_the_rules_in_product_md(variant):
    """The constants the properties use must be the ones PRODUCT.md (locked) states."""
    text = RULES[RULES.index("## Strategy #3 rules"):RULES.index("## Decision rules (strategy #3")]

    def num(pattern, group=1):
        found = re.search(pattern, text)
        assert found, f"PRODUCT.md no longer states {pattern!r}: the invariants need the rule restated"
        return int(found.group(group))
    assert B.TREND_DAYS == num(r"above its (\d+)-day average")
    assert B.ENTRY_DAYS == num(r"highest high of the prior (\d+) sessions")
    assert B.EXIT_DAYS == num(r"lowest low of the prior (\d+) sessions")
    assert B.DOLLAR_VOLUME_DAYS == num(r"(\d+)-session average dollar volume")
    assert B.MIN_PRICE == num(r"price at least \$(\d+)")
    assert B.MIN_DOLLAR_VOLUME == num(r"dollar volume at least \$(\d+)M") * 1_000_000
    assert B.ATR_DAYS == num(r"ATR\((\d+)\)")
    assert num(r"stop = close − (\d) × ATR") == 2 and num(r"floor\(100 / \((\d) × ATR") == 2
    assert B.MAX_NEW_PER_DAY == num(r"at most (\d) new entries a day")
    assert B.MAX_OPEN == num(r"at most (\d) open positions")
    assert "Monday to Friday" in text and "no Friday exit" in text


@FEW
@given(over=st.integers(-3, 3))
def test_i5_the_close_must_be_strictly_above_the_prior_20_session_high(variant, over):
    actual, adjusted = base()
    c = D(81) + over * CENT  # prior highs are 81
    adjusted[T] = daily(T, c, c + 1, c - 1, c)
    assert bool(scan(actual, adjusted, load_costs(variant.id)).signals) == (over > 0)


@FEW
@given(k=st.integers(-3, 3))
def test_i5_the_close_must_be_strictly_above_the_200_session_average(variant, k):
    actual, adjusted = base()
    for off in range(-199, -20):
        adjusted[day(off)] = daily(day(off), 82, 83, 81, 82)
    x = D(122) + k  # k = 0 puts the average exactly on T's close of 82
    adjusted[day(-199)] = daily(day(-199), x, x + 1, x - 1, x)
    assert bool(scan(actual, adjusted, load_costs(variant.id)).signals) == (k < 0)


@FEW
@given(dv=st.integers(-2, 2))
def test_i5_the_dollar_volume_floor_is_inclusive(variant, dv):
    actual, adjusted = base(price=10, volume=5_000_000)  # exactly $50M a session
    actual[T] = daily(T, 10, 11, 9, 10, 5_000_000 + dv)
    assert bool(scan(actual, adjusted, load_costs(variant.id)).signals) == (dv >= 0)


@FEW
@given(k=st.integers(-3, 3))
def test_i5_the_price_floor_is_inclusive(variant, k):
    actual, adjusted = base(price=10, volume=9_000_000)
    c = D(10) + k * CENT
    actual[T] = daily(T, c, c + 1, c - 1, c, 9_000_000)
    assert bool(scan(actual, adjusted, load_costs(variant.id)).signals) == (c >= 10)


@FEW
@given(over=st.integers(-3, 3), low_over=st.integers(-3, 3))
def test_i5_entry_open_and_stop_edges_are_where_product_md_puts_them(variant, over, low_over):
    """An open at or below the stop is skipped; a day's low reaching the stop (not merely near it) is a stop."""
    costs = load_costs(variant.id)
    actual, adjusted = base()
    (s,) = scan(actual, adjusted, costs).signals
    assert s.stop == 96
    o = s.stop + over * CENT  # below, at and above the stop
    actual[day(1)] = daily(day(1), o, o + 2, o - 1, o + 1)
    a, j = {"XYZ": list(actual.values())}, {"XYZ": list(adjusted.values())}
    r = simulate_trades(a, j, [s], costs)
    assert bool(r.trades or r.open_trades) == (o > s.stop) and bool(r.skipped_signals) == (o <= s.stop)
    actual, adjusted = base()
    actual[day(2)] = daily(day(2), 100, 101, s.stop + low_over * CENT, 100)
    r = simulate_trades({"XYZ": list(actual.values())}, {"XYZ": list(adjusted.values())}, [s], costs)
    assert bool(r.trades) == (low_over <= 0) and all(t.exit_reason == "stop" for t in r.trades)


@FEW
@given(delta=st.integers(-3, 3))
def test_i5_the_donchian_exit_needs_a_close_strictly_below_the_prior_10_session_low(variant, delta):
    actual, adjusted = base()  # stop out of reach; the prior 10 adjusted lows on day 3 bottom out at 79
    c = D(79) + delta * CENT
    adjusted[day(3)] = daily(day(3), 80, max(80, c) + 1, min(80, c) - 1, c)
    (s,) = scan(actual, adjusted, load_costs(variant.id)).signals
    r = simulate_trades({"XYZ": list(actual.values())}, {"XYZ": list(adjusted.values())}, [s], load_costs(variant.id))
    if delta < 0:
        assert [(t.exit_reason, t.exit_session) for t in r.trades] == [("donchian", day(4))] and not r.open_trades
    else:
        assert not r.trades and [o.exit_pending for o in r.open_trades] == [False]


def _position(symbol, session_day, n):
    sig = Signal(symbol, session_day, D(100), D(2), D(96), 25, Fraction(n))
    opened = datetime.combine(session_day, time(9, 30), NEW_YORK)
    return OpenTrade(sig, opened, D("100.01"), D(4), session_day)


@FEW
@given(counts=st.lists(st.integers(0, 5), min_size=1, max_size=6))
def test_i5_as_traded_takes_at_most_2_new_entries_a_day_and_holds_at_most_6_positions(variant, counts):
    entries = [_position(f"S{d}{n}", day(d), n) for d, k in enumerate(counts) for n in range(k)]
    at = as_traded((), (), entries)
    open_now = 0
    for d, k in enumerate(counts):  # nothing exits, so slots only fill
        took = min(k, 2, 6 - open_now)
        got = [p for p in at.open_trades if p.entry_session == day(d)]
        assert len(got) == took
        open_now += took
        assert [p.signal.symbol for p in got] == [f"S{d}{n}" for n in reversed(range(k))][:took]  # strongest first
    assert len(at.open_trades) + len(at.skipped) == len(entries)
