"""I5 Boundaries: each rule's edge is where PRODUCT.md puts it, for any opening range and every variant.

PRODUCT.md "Strategy rules": breakout `close > range high` (strict); retest `low <= range high + tolerance * range
width` and `close > range high`; "the bar closing at 11:30 is the last that can be a retest"; "Stop: the range
midpoint"; "Target: entry open + 2 x risk"; "A bar reaching both counts as a stop"; "a bar opening beyond the
target fills at the target". Each test builds the same session twice, one cent either side of an edge (longs;
shorts follow by I2). Times come from `research.signals` and the NYSE calendar, settings from the variant.
"""

import re
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from research.signals import FIRST_BREAKOUT, LAST_RETEST, OPENING_RANGE, find_signals
from research.trades import simulate_trades
from tests.invariants.bars import BAR, CENT, DAYS, VARIANTS, bar, costs, slots

pytestmark = pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: f"variant{v.id}")
RULES = (Path(__file__).parents[2] / "PRODUCT.md").read_text()


def _rule(pattern: str) -> str:
    m = re.search(pattern, RULES)
    assert m, f"PRODUCT.md no longer states {pattern!r}: the invariants need the rule restated"
    return m.group(1)


def _clock(hhmm: str) -> time:
    return time(*map(int, hhmm.split(":")))


TARGET_R = int(_rule(r"\*\*Target:\*\* entry open \+ (\d+) × risk"))


def test_code_constants_are_the_rules_in_product_md(variant):  # same for every variant until one moves a rule
    """The constants the properties import must be the ones PRODUCT.md (locked) states, so moving a constant in code
    without restating the rule fails here."""
    bars = re.findall(r"\d\d:\d\d", _rule(r"\*\*Opening range:\*\* bars ([\d:, ]+)"))
    assert OPENING_RANGE == tuple(_clock(t) for t in bars)
    assert FIRST_BREAKOUT == _clock(_rule(r"a bar starting at or after (\d\d:\d\d)"))
    closes = _clock(_rule(r"the bar closing at (\d\d:\d\d) is the last that can be a retest"))
    assert (datetime.combine(DAYS[0], LAST_RETEST) + BAR).time() == closes


@st.composite
def ranges(draw):
    """(day, range high, range low) in dollars on the cent grid."""
    low = draw(st.integers(5_000, 20_000))
    return draw(st.sampled_from(DAYS)), Decimal(low + draw(st.integers(2, 500))) * CENT, Decimal(low) * CENT


def flat(t, p):
    return bar(t, p, p, p, p)


def build(day, high, low, given: dict[datetime, tuple], after: Decimal | None = None):
    """One session: the opening range (high, low), quiet bars inside it until the first `given` slot, `given` bars,
    then flat bars at `after` (default: inside the range)."""
    times = slots(day)
    mid = (high + low) / 2
    first = min(given)
    out = [bar(times[0], mid, high, mid, mid), bar(times[1], mid, mid, low, mid)]
    out += [flat(t, mid) for t in times[2:len(OPENING_RANGE)]]
    for t in times[len(OPENING_RANGE):]:
        if t in given:
            out.append(bar(t, *given[t]))
        else:
            out.append(flat(t, mid if t < first or after is None else after))
    return out


def at(day, clock):
    return next(t for t in slots(day) if t.time() == clock)


def up(p):
    return (p, p, p, p)


def signals(variant, bars):
    return find_signals(bars, tolerance=variant.tolerance).signals


@given(r=ranges())
def test_breakout_needs_a_close_strictly_above_the_range_high(variant, r):
    day, high, low = r
    b = at(day, FIRST_BREAKOUT)
    retest = (high + CENT, high + CENT, high, high + CENT)  # touches the range high, closes above it
    exactly = build(day, high, low, {b: up(high), b + BAR: retest})
    above = build(day, high, low, {b: up(high + CENT), b + BAR: retest})
    assert signals(variant, exactly) == ()  # close == high is no breakout; the next bar then breaks out, then
    assert [s.retest for s in signals(variant, above)] == [b + BAR]  # falls back inside: direction over


@given(r=ranges())
def test_retest_needs_a_close_strictly_above_the_range_high(variant, r):
    day, high, low = r
    b = at(day, FIRST_BREAKOUT)

    def session(retest_close):
        return build(day, high, low, {b: up(high + CENT), b + BAR: (high + CENT, high + CENT, high, retest_close)})
    assert signals(variant, session(high)) == ()  # closes back on the range high: the direction ends
    assert [s.retest for s in signals(variant, session(high + CENT))] == [b + BAR]


@given(r=ranges())
def test_the_bar_starting_at_the_last_retest_time_can_retest_and_the_next_cannot(variant, r):
    day, high, low = r
    retest = (high + CENT, high + CENT, high, high + CENT)
    last = at(day, LAST_RETEST)
    in_time = build(day, high, low, {last - BAR: up(high + CENT), last: retest})
    too_late = build(day, high, low, {last: up(high + CENT), last + BAR: retest})
    assert [s.retest for s in signals(variant, in_time)] == [last]
    assert signals(variant, too_late) == ()


@given(r=ranges())
def test_retest_low_at_the_tolerance_limit_counts_and_one_cent_above_does_not(variant, r):
    day, high, low = r
    limit = high + variant.tolerance * (high - low)
    b = at(day, FIRST_BREAKOUT)
    far = limit + 100 * CENT  # closes above the range, never near it again
    close = max(limit, high) + CENT

    def session(retest_low):
        return build(day, high, low, {b: up(far), b + BAR: (close, close, retest_low, close)}, after=far)
    assert [s.retest for s in signals(variant, session(limit))] == [b + BAR]
    assert signals(variant, session(limit + CENT)) == ()


@st.composite
def trade_setups(draw):
    """A long signal right after FIRST_BREAKOUT, built from a drawn stop (the range midpoint) and risk, so expected
    levels don't come from the simulator: (day, range high, range low, entry open, stop, risk)."""
    day = draw(st.sampled_from(DAYS))
    stop = Decimal(draw(st.integers(5_000, 20_000))) * CENT
    half = Decimal(draw(st.integers(1, 250))) * CENT
    risk = Decimal(draw(st.integers(1, 300))) * CENT
    return day, stop + half, stop - half, stop + risk, stop, risk


def _trade(variant, day, high, low, entry_open, exit_bar=None, ambiguous_as_target=False):
    b = at(day, FIRST_BREAKOUT)
    retest = (high + CENT, high + CENT, high, high + CENT)
    entry = (entry_open, entry_open + CENT, entry_open, entry_open + CENT)  # opens and closes at different prices
    given = {b: up(high + CENT), b + BAR: retest, b + 2 * BAR: entry}
    if exit_bar is not None:
        given[b + 3 * BAR] = exit_bar
    bars = build(day, high, low, given, after=entry_open)
    scan = find_signals(bars, tolerance=variant.tolerance)
    run = simulate_trades(bars, scan.signals, costs(variant), ambiguous_as_target=ambiguous_as_target)
    trades = [t for t in run.trades if t.direction == "long"]
    return trades[0] if trades else None


@given(s=trade_setups())
def test_entry_at_next_bar_open_stop_at_midpoint_target_at_two_risk(variant, s):
    day, high, low, entry_open, stop, risk = s
    t = _trade(variant, day, high, low, entry_open)
    assert t is not None  # risk is at most $3, so sizing always gives at least one share
    slip = costs(variant).slippage_per_share
    assert (t.entry_time, t.entry_price) == (at(day, FIRST_BREAKOUT) + 2 * BAR, entry_open + slip)
    assert (t.stop, t.risk, t.target) == (stop, risk, entry_open + TARGET_R * risk)
    assert t.exit_reason == "time"  # flat after entry: neither level is reached


@given(s=trade_setups())
def test_a_bar_reaching_both_stop_and_target_is_a_stop_and_counted(variant, s):
    day, high, low, entry_open, stop, risk = s
    target = entry_open + TARGET_R * risk
    slip = costs(variant).slippage_per_share
    both = (entry_open, target, stop, entry_open)
    t = _trade(variant, day, high, low, entry_open, both)
    assert (t.exit_reason, t.ambiguous, t.exit_price) == ("stop", True, stop - slip)
    one_cent_short = _trade(variant, day, high, low, entry_open, (entry_open, target - CENT, stop, entry_open))
    assert (one_cent_short.exit_reason, one_cent_short.ambiguous) == ("stop", False)
    as_target = _trade(variant, day, high, low, entry_open, both, ambiguous_as_target=True)
    assert (as_target.exit_reason, as_target.exit_price) == ("target", target - slip)


@given(s=trade_setups(), gap_cents=st.integers(0, 500))
def test_a_bar_opening_at_or_beyond_the_target_fills_only_at_the_target(variant, s, gap_cents):
    day, high, low, entry_open, stop, risk = s
    target = entry_open + TARGET_R * risk
    o = target + gap_cents * CENT
    t = _trade(variant, day, high, low, entry_open, (o, o, o, o))
    assert (t.exit_reason, t.exit_price) == ("target", target - costs(variant).slippage_per_share)
