"""Strategy #4 under the locked invariants (ADR 0003): I1 no lookahead, I3 conservation, I4 cost monotonicity, I5
boundaries. I2 (long/short mirror) does not apply: strategy #4 is long only (docs/strategies/04-etf-dip.md).
Each strategy #1 invariant file declares STRATEGIES; test_strategies_covered.py checks this file backs every one that
names strategy 4.

Markets are SPY (flat, a block of huge swings long ago, then +-2% swings to T) and a few funds that are flat at 100 and
fall `drop` on T-1 and rise 1 on T, with random paths after T and random data defects. The fixed 'worked' world uses
drop 24: closes 76 then 77, ATR 3.5, stop 70, 14 shares, adjusted 5-session average 90.6 at T.
"""

import math
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import exchange_calendars as xc
import pytest
from hypothesis import event, given, settings
from hypothesis import strategies as st

import research.etf_dip as E
from research.etf_dip import (GROUP_OF, UNIVERSE, Signal, Trade, TradeGap, as_traded, find_signals, simulate_as_traded,
                              simulate_trades)
from research.trades import load_costs
from tests.invariants.bar_builder import make_bar, rebuild
from tests.invariants.bars import CENT, NEW_YORK, variants_for

COVERS = {"I1", "I3", "I4", "I5"}
pytestmark = pytest.mark.parametrize("variant", variants_for(4), ids=lambda v: f"variant{v.id}")
RULES = (Path(__file__).parents[2] / "docs" / "strategies" / "04-etf-dip.md").read_text()
FEW = settings(max_examples=25)  # each example scans ~330 sessions of daily bars for several funds: keep the gate fast
CAL = xc.get_calendar("XNYS")
SESSIONS = tuple(d.date() for d in CAL.sessions_in_range("2024-01-01", "2025-09-30"))
T = date(2025, 6, 11)
SUNDAY = date(2025, 6, 15)
AFTER = 11
FUNDS = ("XLF", "XLE", "EWG")  # XLF and XLE share a group
BASE = 100_000


def day(r):
    return SESSIONS[SESSIONS.index(T) + r]


def _day(b):
    return b.date.astimezone(NEW_YORK).date()


def daily(session, o, h, low, c, volume=BASE):
    return make_bar(datetime(session.year, session.month, session.day, tzinfo=NEW_YORK),
                    *(D(str(x)) for x in (o, h, low, c)), volume=D(volume))


def world(drop=24, huge=31, dv=0, after=None, adj_shift=0, funds=(FUNDS[0],), adj_after=None, tie=False):
    """(actual, adjusted) as {symbol: [bars]}. `after` maps symbol -> {r: (o, h, low, c)} for r >= 1 (default: flat at
    T's close). `dv` shares over the exact $10M-a-session average ($200M over 20 sessions). `adj_after` overrides
    `after` for the adjusted bars only. `tie` swaps today's +-2% swings for exact ones and repeats the identical 20
    swings once in the history, so one earlier volatility equals today's to the last bit."""
    close_t = 101 - drop
    extra = (200_000_000 - BASE * (1800 + 100 - drop + close_t)) // 100 + dv
    actual, adjusted = {}, {}
    for sym in funds:
        rows = {}
        for r in range(-300, AFTER + 1):
            rows[r] = ((100, 101, 99, 100) if r <= -2 else (100, 100, 100 - drop, 100 - drop) if r == -1 else
                       (100 - drop, close_t, 100 - drop, close_t) if r == 0 else (close_t,) * 4)
        rows.update((after or {}).get(sym, {}))
        rows_j = {**rows, **(adj_after or {}).get(sym, {})}
        a, j = [], []
        for r, (o, h, low, c) in rows.items():
            v = BASE + (extra if r == -10 else 0)
            a.append(daily(day(r), o, h, low, c, v))
            o, h, low, c = rows_j[r]
            s = adj_shift if r <= 0 else 0
            j.append(daily(day(r), o + s, h + s, low + s, c + s, v))
        actual[sym], adjusted[sym] = a, j
    spy, price, base = [], 100.0, None
    for r in range(-300, AFTER + 1):
        if -252 <= r < -252 + huge:
            price *= math.exp(0.5 if (r + 252) % 2 == 0 else -0.5)
        elif tie and (-19 <= r <= 0 or -150 <= r <= -131):
            base = base or price  # the flat level after the huge swings
            start = -19 if r >= -19 else -150
            price = round(base * 1.02, 8) if (r - start) % 2 == 0 else base
        elif -19 <= r <= 0:
            price *= math.exp(0.02 if (r + 19) % 2 == 0 else -0.02)
        price = round(price, 8)
        spy.append(daily(day(r), price, price, price, price, 1))
    actual["SPY"], adjusted["SPY"] = spy, list(spy)
    return actual, adjusted


@st.composite
def markets(draw, defects=True):
    """(actual, adjusted): three funds that all signal on T, random paths after it, optional defects in the last 40
    bars of a fund (missing, doubled, bad open) and a bar on a Sunday."""
    paths = {}
    for sym in FUNDS:
        price, rows = D(77), {}
        for r in range(1, AFTER + 1):
            o = max(price + D(draw(st.integers(-300, 300))) * CENT, D(1))
            c = max(o + D(draw(st.integers(-500, 500))) * CENT, D(1))
            hi = max(o, c) + D(draw(st.integers(0, 400))) * CENT
            lo = max(min(o, c) - D(draw(st.integers(0, 400))) * CENT, D("0.01"))
            rows[r] = (o, hi, lo, c)
            price = c
        paths[sym] = rows
    drops = {sym: draw(st.integers(24, 30)) for sym in FUNDS}
    actual, adjusted = world(after=paths, funds=FUNDS[:0])  # SPY only
    for sym in FUNDS:  # each fund's own fall: rebuild its history from its own drop
        a, j = world(drop=drops[sym], after={sym: paths[sym]}, funds=(sym,))
        actual[sym], adjusted[sym] = a[sym], j[sym]
    if defects:
        for series in (actual, adjusted):
            for sym in FUNDS:
                bars = series[sym]
                for i in sorted(set(draw(st.lists(st.integers(len(bars) - 40, len(bars) - 1), max_size=3))),
                                reverse=True):
                    kind = draw(st.sampled_from(["missing", "doubled", "bad"]))
                    if kind == "missing":
                        del bars[i]
                    elif kind == "doubled":
                        bars.insert(i, bars[i])
                    else:
                        bars[i] = rebuild(bars[i], open=None)
        if draw(st.booleans()):
            actual[FUNDS[0]].append(daily(SUNDAY, 1, 1, 1, 1))
    return actual, adjusted


SPAN = (day(-3), day(AFTER))


def run(mk, variant, costs=None, span=SPAN):
    actual, adjusted = mk
    costs = costs or load_costs(variant.id)
    sc = find_signals(actual, adjusted, costs, span=span)
    return sc, simulate_trades(actual, adjusted, sc.signals, costs)


def cut_at(series, last):
    return {sym: [b for b in bars if _day(b) <= last] for sym, bars in series.items()}


# --- I1 no lookahead --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets(), cut=st.integers(-3, AFTER))
def test_i1_bars_after_a_day_never_change_what_that_days_close_decided(variant, mk, cut):
    actual, adjusted = mk
    last = day(cut)
    full, _ = run(mk, variant)
    part = find_signals(cut_at(actual, last), cut_at(adjusted, last), load_costs(variant.id), span=(SPAN[0], last))
    assert part.signals == tuple(s for s in full.signals if s.session <= last)
    assert list(part.excluded) == [e for e in full.excluded if e.session <= last]
    assert part.stress_days == tuple(d for d in full.stress_days if d <= last)
    event(f"signals: {min(len(part.signals), 2)}")


@FEW
@given(mk=markets(defects=False))
def test_i1_a_trade_is_decided_only_by_bars_up_to_its_exit_session(variant, mk):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    _, r = run(mk, variant)
    for t in r.trades:
        again = simulate_trades(cut_at(actual, t.exit_session), cut_at(adjusted, t.exit_session), [t.signal], costs)
        assert again.trades == (t,)
    event(f"trades: {min(len(r.trades), 2)}")


@FEW
@given(high=st.integers(76, 95), low=st.integers(71, 76), close=st.integers(71, 95))
def test_i1_a_target_fill_ignores_the_exit_sessions_later_prices(variant, high, low, close):
    """The target exits at session 3's open (76): its high, low and close are not known then."""
    costs = load_costs(variant.id)
    base = {r: (73,) * 4 for r in range(1, AFTER + 1)}
    base[2] = (77, 83, 77, 83)  # beats the 82.5 average: exit at day 3's open
    a, j = world(after={"XLF": {**base, 3: (76, 76, 76, 76)}})
    (s,) = find_signals(a, j, costs, span=(T, T)).signals
    (t,) = simulate_trades(a, j, [s], costs).trades
    assert (t.exit_reason, t.exit_session) == ("target", day(3))
    a2, j2 = world(after={"XLF": {**base, 3: (76, max(high, close), min(low, close), close)}})
    (u,) = simulate_trades(a2, j2, [s], costs).trades
    assert u == t


# --- I3 conservation --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets())
def test_i3_every_signal_has_exactly_one_outcome_and_every_fund_day_and_bar_is_accounted_for(variant, mk):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    sc, r = run(mk, variant)
    in_span = [d for d in SESSIONS if SPAN[0] <= d <= SPAN[1]]  # independent NYSE count
    assert sc.fund_days == len(set(actual) | set(adjusted)) * len(in_span)
    key = lambda s: (s.symbol, s.session)
    got = [*(t.signal for t in r.trades), *(x.signal for x in r.skipped_signals), *(g.signal for g in r.gaps),
           *(g.signal for g in r.open_at_end), *r.repeat_signals]
    assert sorted(got, key=key) == sorted(sc.signals, key=key)
    assert all(x.reason for x in (*r.skipped_signals, *r.gaps, *r.open_at_end, *sc.excluded))
    days = [(s.symbol, s.session) for s in sc.signals] + [(e.symbol, e.session) for e in sc.excluded]
    assert len(set(days)) == len(days)  # a fund-day is a signal or excluded, never both
    unusable = {}  # per fund: sessions with no single bar with an open, in either series
    for sym in FUNDS:
        bad = set()
        for series in (actual, adjusted):
            seen = [_day(b) for b in series[sym]]
            bad |= {d for d in SESSIONS if seen.count(d) != 1}
            bad |= {_day(b) for b in series[sym] if b.open is None}
        unusable[sym] = bad
    expected = {(sym, d) for sym in FUNDS for d in in_span
                if unusable[sym] & set(SESSIONS[SESSIONS.index(d) - 20:SESSIONS.index(d) + 1])}
    assert {(e.symbol, e.session) for e in sc.excluded} == expected  # every broken 21-session lookback is reported
    for name, series in (("actual", actual), ("adjusted", adjusted)):
        for sym in FUNDS:
            seen = [_day(b) for b in series[sym]]
            reported = {d for s, d, why in sc.ignored if s == sym and why == "no NYSE session"}
            sundays = {SUNDAY} if SUNDAY in [_day(b) for b in actual[sym]] + [_day(b) for b in adjusted[sym]] else set()
            assert reported == sundays
            rejected = {d for s, d, why in sc.ignored if s == sym and why.startswith(f"{name} bar rejected")}
            assert rejected == {d for d in set(seen) if seen.count(d) > 1 and d != SUNDAY} | \
                {_day(b) for b in series[sym] if b.open is None}
    for t in (*r.trades,):
        for stamp in (t.entry_time, t.exit_time):
            assert stamp.utcoffset() == stamp.astimezone(NEW_YORK).utcoffset() is not None
    capped = simulate_as_traded(actual, adjusted, sc.signals, costs)
    sigs = [*(t.signal for t in capped.trades), *(g.signal for g in capped.gaps),
            *(c.signal for c, _ in capped.skipped), *(x.signal for x in capped.skipped_signals),
            *capped.repeat_signals]
    assert sorted(sigs, key=key) == sorted(sc.signals, key=key)  # the capped run takes or refuses each exactly once
    event(f"signals: {min(len(sc.signals), 2)}")


@FEW
@given(mk=markets(defects=False), pick=st.integers(0, 5))
def test_i3_a_bar_missing_while_a_trade_is_open_makes_it_a_reported_gap_not_a_changed_trade(variant, mk, pick):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    _, r = run(mk, variant)
    for t in r.trades:
        held = [_day(b) for b in actual[t.signal.symbol] if t.entry_session <= _day(b) <= t.exit_session]
        gone = held[pick % len(held)]
        thinned = {t.signal.symbol: [b for b in actual[t.signal.symbol] if _day(b) != gone]}
        again = simulate_trades(thinned, adjusted, [t.signal], costs)
        assert not again.trades and not again.open_at_end
        if gone == t.entry_session:
            assert [x.signal for x in again.skipped_signals] == [t.signal] and not again.gaps
        else:
            assert [(g.signal, g.missing) for g in again.gaps] == [(t.signal, gone)] and not again.skipped_signals


def _held(rsi, entry_r, symbol):
    s = Signal(symbol, day(entry_r - 1), D(80), D(rsi), D(2), D(76), 25, D(90))
    d = day(entry_r)
    opened = datetime(d.year, d.month, d.day, 9, 30, tzinfo=NEW_YORK)
    closed = datetime(day(entry_r + 4).year, day(entry_r + 4).month, day(entry_r + 4).day, 16, tzinfo=NEW_YORK)
    return Trade(s, d, opened, D(80), 25, D(76), D(4), day(entry_r + 4), closed, D(80), "time", D(1))


@FEW
@given(picks=st.lists(st.tuples(st.integers(0, 3), st.integers(0, 9), st.sampled_from(UNIVERSE)), unique_by=lambda p: p[2],
                      max_size=14))
def test_i3_the_as_traded_run_takes_or_refuses_every_trade_exactly_once_and_names_the_limit(variant, picks):
    entered = [_held(rsi, 1 + d, sym) for d, rsi, sym in picks]
    at = as_traded(entered)
    out = [*at.trades, *(t for t, _ in at.skipped)]
    assert sorted(out, key=lambda t: (t.entry_time, t.signal.symbol)) == \
        sorted(entered, key=lambda t: (t.entry_time, t.signal.symbol))
    assert all("as-traded:" in why for _, why in at.skipped)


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
    assert (x.skipped_signals, x.gaps, x.repeat_signals, x.open_at_end) == \
        (y.skipped_signals, y.gaps, y.repeat_signals, y.open_at_end)
    assert all(q.net_r < p.net_r for p, q in zip(x.trades, y.trades))
    event(f"trades: {min(len(x.trades), 2)}")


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


@FEW
@given(mk=markets(defects=False), extra=st.integers(1, 5))
def test_i4_a_higher_per_share_commission_alone_lowers_every_net_r(variant, mk, extra):
    """The minimum stays put and the rate rises until it sets the fee, so a flat-minimum engine would not move."""
    base_costs = load_costs(variant.id)
    worse = replace(base_costs, commission_per_share=base_costs.commission_per_share + extra)
    sc, x = run(mk, variant, base_costs)
    sc_worse, y = run(mk, variant, worse)
    assert sc_worse.signals == sc.signals
    assert [_shape(t) for t in x.trades] == [_shape(t) for t in y.trades]
    assert all(q.commission > p.commission and q.net_r < p.net_r for p, q in zip(x.trades, y.trades))


# --- I5 boundaries -------------------------------------------------------------------------------------------------


def test_i5_code_constants_are_the_rules_in_the_strategy_file(variant):
    """The constants the properties use must be the ones docs/strategies/04-etf-dip.md (settled) states."""
    text = RULES[RULES.index("## Strategy #4 rules"):RULES.index("## Decision rules (strategy #4")]

    def num(pattern):
        found = re.search(pattern, text)
        assert found, f"the strategy file no longer states {pattern!r}: the invariants need the rule restated"
        return int(found.group(1))
    assert len(UNIVERSE) == num(r"\((\d+) funds, fixed\)")
    listed = {name: tuple(x.strip() for x in funds.split(","))
              for name, funds in re.findall(r"^- \*\*([^*:]+):\*\* ([A-Z, ]+)\.$", text, re.M)}
    assert listed == E.GROUPS and "XLRE" not in UNIVERSE  # the same funds in the same groups, not just as many
    assert E.VOL_DAYS == num(r"r_\{T−(\d+)\}\.\.r_T") + 1
    assert E.VOL_HISTORY == num(r"σ_\{T−(\d+)\}")
    assert E.VOL_MIN_AT_OR_BELOW == num(r"at least (\d+) of")
    assert E.STRESS_SESSIONS == num(r"SPY closes from T−(\d+)")
    assert E.RSI_DAYS == num(r"RSI\((\d)\)") and E.RSI_BELOW == num(r"RSI\(2\) on adjusted closes is below (\d+)")
    assert E.RSI_WINDOW == num(r"\((\d+) closes, T−20")
    assert E.DOLLAR_VOLUME_DAYS == num(r"The fund's (\d+)-session average") and E.MIN_DOLLAR_VOLUME == \
        num(r"is at least \$(\d+)M") * 1_000_000
    assert E.ATR_DAYS == num(r"ATR\((\d+)\) is the simple") and E.STOP_ATRS == num(r"close − (\d) × ATR")
    assert E.AVERAGE_DAYS == num(r"adjusted (\d)-session average") and E.HOLD_SESSIONS == num(r"session (\d)'s actual close")
    assert (E.MAX_NEW_PER_DAY, E.MAX_OPEN, E.MAX_PER_GROUP) == tuple(
        int(x) for x in re.search(r"at most (\d) new entries a day, (\d) open in total, and (\d) open per group", text).groups())
    assert "no Friday exit" in text


@FEW
@given(drop=st.integers(15, 22))
def test_i5_rsi_must_be_strictly_below_10(variant, drop):
    """RSI(2) = 200 / (2 + drop): 10 at drop 18 exactly."""
    a, j = world(drop=drop)
    assert bool(find_signals(a, j, load_costs(variant.id), span=(T, T)).signals) == (drop > 18)


@FEW
@given(huge=st.integers(29, 33))
def test_i5_a_tied_volatility_counts_towards_the_202(variant, huge):
    """One earlier window repeats today's 20 returns exactly, so at 31 huge swings the 202nd window qualifies only by
    equality: `<` instead of `<=` would switch stress off."""
    a, j = world(huge=huge, tie=True)
    sc = find_signals(a, j, load_costs(variant.id), span=(T, T))
    assert bool(sc.signals) == (233 - huge >= 202) == bool(sc.stress_days)


@FEW
@given(huge=st.integers(28, 35))
def test_i5_stress_needs_202_of_the_prior_252_volatility_values_at_or_below_today(variant, huge):
    """`huge` swings touch huge + 19 of the 252 windows, so 233 - huge are at or below today: 202 at huge 31."""
    a, j = world(huge=huge)
    sc = find_signals(a, j, load_costs(variant.id), span=(T, T))
    assert bool(sc.signals) == (233 - huge >= 202) == bool(sc.stress_days)


@FEW
@given(dv=st.integers(-2, 2))
def test_i5_the_dollar_volume_floor_of_10_million_is_inclusive(variant, dv):
    """One share on the $100 day moves the 20-session total by $100; $200M is exactly $10M a session."""
    a, j = world(dv=dv)
    assert bool(find_signals(a, j, load_costs(variant.id), span=(T, T)).signals) == (dv >= 0)


# a slow slide that stays above the stop (70) and never closes above the 5-session average
SLIDE = {1: (77,) * 4, 2: (77, 77, 76, 76), 3: (76, 76, 75, 75), 4: (75, 75, 74, 74), 5: (74, 74, 73, 73)}


def _worked(variant, after=None, shift=0):
    costs = load_costs(variant.id)
    a, j = world(after={"XLF": {**{r: (73,) * 4 for r in range(1, AFTER + 1)}, **SLIDE, **(after or {})}}, adj_shift=shift)
    (s,) = find_signals(a, j, costs, span=(T, T)).signals
    assert (s.stop, s.shares, s.average) == (70, 14, D("90.6"))  # worked by hand: ATR (24 + 24 + 1) / 14 = 3.5
    return simulate_trades(a, j, [s], costs)


@FEW
@given(over=st.integers(-3, 3))
def test_i5_an_entry_open_at_or_below_the_stop_is_skipped(variant, over):
    o = D(70) + over * CENT
    r = _worked(variant, {1: (o, o + 2, o - 1, o + 1)})
    assert bool(r.skipped_signals) == (over <= 0) and bool(r.trades) == (over > 0)


@FEW
@given(over=st.integers(-3, 3))
def test_i5_a_day_whose_low_reaches_the_stop_is_a_stop(variant, over):
    r = _worked(variant, {2: (77, 77, D(70) + over * CENT, 76)})
    (t,) = r.trades
    assert (t.exit_reason == "stop") == (over <= 0) and (over > 0) == (t.exit_reason == "time")


@FEW
@given(delta=st.integers(-3, 3))
def test_i5_the_target_needs_a_close_strictly_above_the_adjusted_5_session_average(variant, delta):
    """Session 2's average is (100 + 76 + 77 + 77 + c) / 5, which c beats only above 82.5."""
    c = D("82.5") + delta * CENT
    (t,) = _worked(variant, {2: (77, 83, 77, c)}).trades
    assert (t.exit_reason, t.exit_session) == (("target", day(3)) if delta > 0 else ("time", day(5)))


@FEW
@given(delta=st.integers(-3, 3))
def test_i5_the_target_reads_adjusted_closes_not_actual_ones(variant, delta):
    """On session 2 the adjusted close sits on one side of the 82.5 average and the actual close on the other."""
    costs = load_costs(variant.id)
    adj_close = D("82.5") + delta * CENT
    actual_row = (77, 77, 74, 75) if delta > 0 else (77, 90, 77, 90)
    a, j = world(after={"XLF": {**{r: (73,) * 4 for r in range(1, AFTER + 1)}, **SLIDE, 2: actual_row}},
                 adj_after={"XLF": {2: (77, 90, 77, adj_close)}})
    (s,) = find_signals(a, j, costs, span=(T, T)).signals
    (t,) = simulate_trades(a, j, [s], costs).trades
    assert (t.exit_reason, t.exit_session) == (("target", day(3)) if delta > 0 else ("time", day(5)))


@FEW
@given(close5=st.integers(71, 95))
def test_i5_session_5_closes_the_trade_whatever_the_target_says_and_none_reaches_session_6(variant, close5):
    r = _worked(variant, {5: (74, max(95, close5), min(73, close5), close5)})
    (t,) = r.trades
    assert (t.exit_session, t.exit_reason) == (day(5), "time") and not r.open_at_end and not r.gaps
    five = day(5)
    assert t.exit_time == datetime(five.year, five.month, five.day, 16, tzinfo=NEW_YORK)  # the close, not the open
    assert t.exit_price == D(close5) - load_costs(variant.id).slippage_per_share


@FEW
@given(over=st.integers(-3, 3))
def test_i5_on_session_5_the_stop_is_checked_before_the_time_exit(variant, over):
    r = _worked(variant, {5: (74, 95, D(70) + over * CENT, 90)})
    (t,) = r.trades
    slip = load_costs(variant.id).slippage_per_share
    assert (t.exit_session, t.exit_reason) == (day(5), "stop" if over <= 0 else "time")
    assert t.exit_price == (D(70) if over <= 0 else D(90)) - slip


@FEW
@given(mk=markets(defects=False))
def test_i5_no_trade_outlives_session_5_counting_the_entry_day_as_session_1(variant, mk):
    _, r = run(mk, variant)
    for t in r.trades:
        assert SESSIONS.index(t.exit_session) <= SESSIONS.index(t.entry_session) + 4
    for g in (*r.gaps, *r.open_at_end):
        assert SESSIONS.index(g.last_exit_session) == SESSIONS.index(g.entry_session) + 4 or \
            g.last_exit_session == SESSIONS[-1]


@FEW
@given(counts=st.lists(st.integers(0, 6), min_size=1, max_size=4), seed=st.integers(0, 10_000))
def test_i5_as_traded_takes_at_most_2_new_a_day_6_open_and_2_per_group_lowest_rsi_first(variant, counts, seed):
    pool = sorted(UNIVERSE, key=lambda s: (sum(map(ord, s)) * (seed + 1)) % 97)  # a fixed shuffle per seed
    entered, i = [], 0
    for d, k in enumerate(counts):
        for _ in range(k):
            sym = pool[i % len(pool)]
            entered.append(_held((i * 7) % 10, 1 + d, sym))
            i += 1
        if i > len(pool):
            break
    entered = list({t.signal.symbol: t for t in entered}.values())  # one trade per fund
    at = as_traded(entered)
    for d in sorted({t.entry_session for t in entered}):
        todays = [t for t in at.trades if t.entry_session == d]
        assert len(todays) <= 2
        open_now = [t for t in at.trades if t.entry_session <= d]  # nothing exits within 5 sessions here
        assert len(open_now) <= 6
        for g in {GROUP_OF[t.signal.symbol] for t in open_now}:
            assert sum(GROUP_OF[t.signal.symbol] == g for t in open_now) <= 2
        rank = lambda t: (t.signal.rsi, t.signal.symbol)
        for c, why in at.skipped:
            if c.entry_session == d and "new entries" in why:
                assert len(todays) == 2 and all(rank(t) < rank(c) for t in todays)


def _as_traded_taking(taken, candidates):
    at = as_traded([*taken, *candidates])
    return {t.signal.symbol for t in at.trades}, {t.signal.symbol: why for t, why in at.skipped}


def test_i5_the_sixth_open_slot_and_the_second_group_slot_are_still_filled(variant):
    """Five open (one per group, sizes 1-1-1-1-1) leave exactly one total slot: the lowest RSI, alphabetical on a tie,
    takes it and the next is refused for the total. XLY and DIA tie, and are offered in reverse alphabetical order."""
    five = [_held(0, 1, "SPY"), _held(1, 1, "XLB"), _held(0, 2, "EWO"), _held(1, 2, "EWA"), _held(0, 3, "EWC")]
    took, refused = _as_traded_taking(five, [_held(3, 4, "XLY"), _held(3, 4, "DIA")])
    assert took == {"SPY", "XLB", "EWO", "EWA", "EWC", "DIA"}  # DIA is the sixth: the 6-open limit is inclusive
    assert "6 positions already open" in refused["XLY"]
    at = as_traded([_held(0, 1, "SPY"), _held(0, 2, "MDY"), _held(0, 3, "DIA")])
    assert {t.signal.symbol for t in at.trades} == {"SPY", "MDY"}  # the second slot in a group is open, the third not
    assert "in group US broad" in dict((t.signal.symbol, why) for t, why in at.skipped)["DIA"]


@FEW
@given(d=st.integers(3, 6))
def test_i5_a_gap_trade_holds_its_slots_through_session_5(variant, d):
    gap_signal = Signal("SPY", day(0), D(80), D(1), D(2), D(76), 25, D(90))
    gap = TradeGap(gap_signal, day(3), "no bar", day(1), day(5))
    at = as_traded([_held(0, 2, "MDY"), _held(2, d, "IWM")], gaps=[gap])  # US broad holds SPY (gap) and MDY
    taken = {t.signal.symbol for t in at.trades}
    assert ("IWM" in taken) == (d == 6)  # refused through session 5, admitted when the gap's slot frees on day 6
