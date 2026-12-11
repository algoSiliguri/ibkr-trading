"""I5 Boundaries: each rule's edge is where PRODUCT.md puts it, for any opening range and every variant.

PRODUCT.md "Strategy rules": breakout `close > range high` (strict); retest `low <= range high + tolerance * range
width` and `close > range high`; "the bar closing at 11:30 is the last that can be a retest"; "Stop: the range
midpoint"; "Target: entry open + 2 x risk"; "A bar reaching both counts as a stop"; "a bar opening beyond the
target fills at the target". Each test builds the same session twice, one cent either side of an edge (longs;
shorts follow by I2). Times come from `research.signals` and the NYSE calendar, settings from the variant.
"""

import re
from datetime import datetime, time
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from research.signals import FIRST_BREAKOUT, LAST_RETEST, OPENING_RANGE, find_signals
from research.trades import simulate_trades
from tests.invariants.bars import BAR, CENT, DAYS, VARIANTS, bar, costs, reflect, slots
from tests.invariants.bar_builder import defective_bar

pytestmark = pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: f"variant{v.id}")
STRATEGIES = {1, 2, 3, 4}  # strategies this invariant covers; #2-#4: test_s2_invariants.py, test_s3_invariants.py, test_s4_invariants.py
RULES = (Path(__file__).parents[2] / "docs" / "strategies" / "01-orb-retest.md").read_text()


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


def build(day, high, low, given: dict[datetime, tuple], after: Decimal | None = None, defective=frozenset()):
    """One session: the opening range (high, low), quiet bars inside it until the first `given` slot, `given` bars,
    then flat bars at `after` (default: inside the range). Only the slots in `defective` may be impossible bars."""
    times = slots(day)
    mid = (high + low) / 2
    first = min(given)
    out = [bar(times[0], mid, high, mid, mid), bar(times[1], mid, mid, low, mid)]
    out += [flat(t, mid) for t in times[2:len(OPENING_RANGE)]]
    for t in times[len(OPENING_RANGE):]:
        if t in given:
            out.append((defective_bar if t in defective else bar)(t, *given[t]))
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
    first_cent_above = (limit / CENT).to_integral_value(ROUND_FLOOR) * CENT + CENT  # limit itself may be fractional
    assert [s.retest for s in signals(variant, session(limit))] == [b + BAR]
    assert signals(variant, session(first_cent_above)) == ()


@st.composite
def trade_setups(draw, variant):
    """A long signal right after FIRST_BREAKOUT, built from a drawn stop (the range midpoint) and risk, so expected
    levels don't come from the simulator: (day, range high, range low, entry open, stop, risk). Risk stays within
    the variant's budget, so sizing gives at least one share."""
    day = draw(st.sampled_from(DAYS))
    stop = Decimal(draw(st.integers(5_000, 20_000))) * CENT
    half = Decimal(draw(st.integers(1, 250))) * CENT
    risk = Decimal(draw(st.integers(1, int(min(300, variant.risk_per_trade / CENT))))) * CENT
    return day, stop + half, stop - half, stop + risk, stop, risk


MIRROR = Decimal(1000)  # reflect prices around this to get the matching short (I2)


def _run(variant, day, high, low, entry_open, exit_bar=None, ambiguous_as_target=False, short=False):
    """The long setup (or, with `short`, the same session reflected so it is a short), simulated."""
    b = at(day, FIRST_BREAKOUT)
    retest = (high + CENT, high + CENT, high, high + CENT)
    entry = (entry_open, entry_open + CENT, entry_open, entry_open + CENT)  # opens and closes at different prices
    given = {b: up(high + CENT), b + BAR: retest, b + 2 * BAR: entry}
    if exit_bar is not None:
        given[b + 3 * BAR] = exit_bar
    bars = build(day, high, low, given, after=entry_open)
    bars = reflect(bars, MIRROR) if short else bars
    scan = find_signals(bars, tolerance=variant.tolerance)
    return simulate_trades(bars, [x for x in scan.signals if x.direction == ("short" if short else "long")],
                           costs(variant), ambiguous_as_target=ambiguous_as_target)


def _trade(*args, **kw):
    trades = _run(*args, **kw).trades
    return trades[0] if trades else None


@given(data=st.data())
def test_entry_at_next_bar_open_stop_at_midpoint_target_at_two_risk(variant, data):
    s = data.draw(trade_setups(variant))
    day, high, low, entry_open, stop, risk = s
    t = _trade(variant, day, high, low, entry_open)
    assert t is not None  # risk is within the variant's budget, so sizing gives at least one share
    slip = costs(variant).slippage_per_share
    assert (t.entry_time, t.entry_price) == (at(day, FIRST_BREAKOUT) + 2 * BAR, entry_open + slip)
    assert (t.stop, t.risk, t.target) == (stop, risk, entry_open + TARGET_R * risk)
    c = costs(variant)  # PRODUCT.md "Sizing: floor(100 / risk) shares"; "commission max($0.35, $0.005 x shares) per side"
    shares = int(c.risk_per_trade // risk)
    assert t.shares == shares and t.commission == 2 * max(c.commission_min, c.commission_per_share * shares)
    assert (t.exit_reason, t.exit_time) == ("time", slots(day)[-1])  # flat after entry: exits on the last bar


@given(data=st.data())
def test_a_bar_reaching_both_stop_and_target_is_a_stop_and_counted(variant, data):
    s = data.draw(trade_setups(variant))
    day, high, low, entry_open, stop, risk = s
    target = entry_open + TARGET_R * risk
    slip = costs(variant).slippage_per_share
    both = (entry_open, target, stop, entry_open)
    t = _trade(variant, day, high, low, entry_open, both)
    assert (t.exit_reason, t.ambiguous, t.exit_price) == ("stop", True, stop - slip)
    one_cent_short = _trade(variant, day, high, low, entry_open, (entry_open, target - CENT, stop, entry_open))
    assert (one_cent_short.exit_reason, one_cent_short.ambiguous) == ("stop", False)
    as_target = _trade(variant, day, high, low, entry_open, both, ambiguous_as_target=True)
    exit_bar = at(day, FIRST_BREAKOUT) + 3 * BAR
    assert (as_target.exit_reason, as_target.exit_time, as_target.exit_price) == ("target", exit_bar, target - slip)
    short = _trade(variant, day, high, low, entry_open, both, short=True)
    assert (short.exit_reason, short.ambiguous, short.exit_price) == ("stop", True, MIRROR - stop + slip)


@given(data=st.data(), gap_cents=st.integers(0, 500))
def test_a_bar_opening_at_or_beyond_the_target_fills_only_at_the_target(variant, data, gap_cents):
    s = data.draw(trade_setups(variant))
    day, high, low, entry_open, stop, risk = s
    target = entry_open + TARGET_R * risk
    o = target + gap_cents * CENT
    t = _trade(variant, day, high, low, entry_open, (o, o, o, o))
    assert (t.exit_reason, t.exit_price) == ("target", target - costs(variant).slippage_per_share)
    short = _trade(variant, day, high, low, entry_open, (o, o, o, o), short=True)
    assert (short.exit_reason, short.exit_price) == ("target", MIRROR - target + costs(variant).slippage_per_share)


@given(data=st.data(), gap_cents=st.integers(0, 500))
def test_a_bar_opening_at_or_beyond_the_stop_fills_at_its_open(variant, data, gap_cents):
    """PRODUCT.md "Fills": "a bar opening beyond the stop fills at its open"."""
    day, high, low, entry_open, stop, risk = data.draw(trade_setups(variant))
    o = stop - gap_cents * CENT
    slip = costs(variant).slippage_per_share
    t = _trade(variant, day, high, low, entry_open, (o, o, o, o))
    assert (t.exit_reason, t.exit_price, t.ambiguous) == ("stop", o - slip, False)
    short = _trade(variant, day, high, low, entry_open, (o, o, o, o), short=True)
    assert (short.exit_reason, short.exit_price) == ("stop", MIRROR - o + slip)


@given(data=st.data())
def test_entry_opening_at_the_stop_is_skipped_and_one_cent_above_trades(variant, data):
    """PRODUCT.md "Entry": skipped and reported "if that bar ... opens at or beyond the stop"."""
    day, high, low, _, stop, _ = data.draw(trade_setups(variant))
    at_stop = _run(variant, day, high, low, stop)
    assert at_stop.trades == () and [(x.signal.direction, bool(x.reason)) for x in at_stop.skipped_signals] == [
        ("long", True)]
    assert _trade(variant, day, high, low, stop + CENT) is not None


@given(r=ranges())
def test_one_share_at_exactly_the_risk_budget_and_skipped_one_cent_above(variant, r):
    """PRODUCT.md "Sizing": floor(budget / risk) shares; "skipped and reported ... if sizing gives under one share"."""
    day, high, low = r
    stop = (high + low) / 2
    budget = costs(variant).risk_per_trade
    one = _trade(variant, day, high, low, stop + budget)
    assert one is not None and one.shares == 1
    over = _run(variant, day, high, low, stop + budget + CENT)
    assert over.trades == () and [(x.signal.direction, bool(x.reason)) for x in over.skipped_signals] == [
        ("long", True)]


@given(r=ranges())
def test_an_unusable_entry_bar_skips_the_signal_with_a_reason(variant, r):
    """PRODUCT.md "Entry": "Skipped and reported if that bar is missing"; an inconsistent bar is unusable too."""
    day, high, low = r
    b = at(day, FIRST_BREAKOUT)
    retest = (high + CENT, high + CENT, high, high + CENT)
    bars = build(day, high, low, {b: up(high + CENT), b + BAR: retest, b + 2 * BAR: (high, high - CENT, high, high)},
                 after=high, defective={b + 2 * BAR})
    scan = find_signals(bars, tolerance=variant.tolerance)
    run = simulate_trades(bars, [x for x in scan.signals if x.direction == "long"], costs(variant))
    assert run.trades == () and [(x.signal.direction, bool(x.reason)) for x in run.skipped_signals] == [("long", True)]


@given(r=ranges())
def test_an_unusable_bar_at_the_last_retest_time_is_listed_and_the_next_is_not(variant, r):
    """The scanner lists unusable bars from the open to the retest cut-off (`SignalScan.ignored`), the cut-off bar
    included; later bars are out of its scope (a trade that meets one reports a gap instead)."""
    day, high, low = r
    last = at(day, LAST_RETEST)
    for t, listed in ((last, True), (last + BAR, False)):
        mid = (high + low) / 2
        bars = build(day, high, low, {t: (mid, low, high, mid)}, defective={t})  # high below low
        assert (t in {x for x, _ in find_signals(bars, tolerance=variant.tolerance).ignored}) == listed
