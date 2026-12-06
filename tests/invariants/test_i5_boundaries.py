"""I5: boundaries. Bars straddling each edge behave as PRODUCT.md says.

- A close exactly at the range edge is not a breakout; one tick beyond is.
- The bar starting at LAST_RETEST can be the retest; the bar after it cannot.
- A low exactly at the tolerance limit is a retest; one tick beyond is not.
- A bar reaching exactly the stop, or exactly the target, counts as reaching it; a bar reaching both is a stop,
  or a target under `ambiguous_as_target`; one tick short of a level does not reach it.
- An entry open exactly at the stop is skipped; one tick inside it is a trade.

Protects PRODUCT.md: "Breakout: ... close > range high (strict)", "Retest: ... low <= range high + 0.10 * range
width", "Entry cut-off: the bar closing at 11:30 is the last that can be a retest", "A bar reaching both counts
as a stop". Every case runs long and short, for every variant.
"""

import re
from datetime import date
from pathlib import Path
from decimal import Decimal

import pytest
import exchange_calendars as xc
from hypothesis import assume, given, strategies as st

from barstore.report import BAR
from invariant_support import EPS, VARIANTS, at, make_bar, run, slots_of, variant_settings
from research.signals import FIRST_BREAKOUT, LAST_RETEST, OPENING_RANGE
from research.trades import TARGET_R

DAY = date(2025, 11, 24)
SPAN = (DAY, DAY)
SLOTS = slots_of(SPAN)
SIDES = [("long", 1), ("short", -1)]
low_and_width = st.tuples(st.integers(5000, 15000), st.integers(10, 400))  # range low and width, in cents


class Day:
    """One session in direction units: an offset is a distance beyond the range edge in the trade's direction
    (a long's high, a short's low), so a case reads the same for both sides."""

    def __init__(self, direction, low_cents, width_cents):
        self.sign = 1 if direction == "long" else -1
        self.low = Decimal(low_cents) / 100
        self.width = Decimal(width_cents) / 100
        self.high = self.low + self.width
        self.edge = self.high if self.sign == 1 else self.low
        self.inside = -self.width / 2  # the range midpoint: a quiet bar that is neither beyond nor near
        self.bars = {}
        for t in SLOTS:
            self.put(t, self.inside, self.inside, self.inside, self.inside)
        mid = self.low + self.width / 2
        first = at(DAY, OPENING_RANGE[0])
        self.bars[first] = make_bar(first, mid, self.high, self.low, mid)

    def px(self, offset):
        return self.edge + self.sign * offset

    def put(self, start, o, fav, adv, c):
        """A bar from offsets: open, most favourable, most adverse, close."""
        p = self.px
        high, low = (p(fav), p(adv)) if self.sign == 1 else (p(adv), p(fav))
        self.bars[start] = make_bar(start, p(o), high, low, p(c))

    def slot(self, i):
        return at(DAY, FIRST_BREAKOUT) + i * BAR

    def result(self, vid, **kw):
        return run(list(self.bars.values()), SPAN, vid, **kw)


def tolerance_of(vid, day):
    return variant_settings(vid)[0] * day.width


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width, past=st.booleans())
def test_close_at_the_range_edge_is_no_breakout_one_tick_beyond_is(vid, direction, sign, rw, past):
    d = Day(direction, *rw)
    first = EPS if past else 0
    d.put(d.slot(0), first, first, first, first)  # the first breakout bar closes at / just beyond the edge
    for i in (1, 2):  # retest-shaped bars: touch the edge, close beyond it
        d.put(d.slot(i), EPS, EPS, 0, EPS)
    scan, _ = d.result(vid)
    breakout = d.slot(0 if past else 1)
    assert [(s.direction, s.breakout, s.retest) for s in scan.signals] == [(direction, breakout, breakout + BAR)]


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width, last=st.booleans())
def test_the_bar_starting_at_last_retest_can_retest_the_next_cannot(vid, direction, sign, rw, last):
    d = Day(direction, *rw)
    far = tolerance_of(vid, d) + d.width  # beyond the edge and clear of the tolerance: no retest
    d.put(d.slot(0), EPS, EPS, EPS, EPS)  # breakout
    for t in SLOTS:
        if t > d.slot(0):
            d.put(t, far, far, far, far)
    retest_at = at(DAY, LAST_RETEST) + (0 if last else 1) * BAR
    d.put(retest_at, EPS, EPS, 0, EPS)
    scan, _ = d.result(vid)
    if last:
        assert [(s.direction, s.retest) for s in scan.signals] == [(direction, retest_at)]
    else:
        assert not scan.signals and not scan.gaps


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width, over=st.booleans())
def test_low_at_the_tolerance_limit_is_a_retest_one_tick_beyond_is_not(vid, direction, sign, rw, over):
    d = Day(direction, *rw)
    limit = tolerance_of(vid, d)
    far = limit + d.width
    d.put(d.slot(0), EPS, EPS, EPS, EPS)  # breakout
    lowest = limit + (EPS if over else 0)
    d.put(d.slot(1), lowest + EPS, lowest + EPS, lowest, lowest + EPS)
    for t in SLOTS:
        if t > d.slot(1):
            d.put(t, far, far, far, far)
    scan, _ = d.result(vid)
    assert [(s.direction, s.retest) for s in scan.signals] == ([] if over else [(direction, d.slot(1))])


def with_signal(d, entry, stop_hit, target_hit, at_entry):
    """Breakout, retest, then an entry bar opening `entry` beyond the edge and an exit bar that reaches the stop /
    the target exactly (True) or one tick short (False)."""
    stop, risk = d.inside, entry - d.inside
    target = entry + TARGET_R * risk
    d.put(d.slot(0), EPS, EPS, EPS, EPS)
    d.put(d.slot(1), EPS, EPS, 0, EPS)
    adverse = stop if stop_hit else stop + EPS
    favourable = target if target_hit else target - EPS
    d.put(d.slot(2), entry, entry + risk / 2, entry, entry + risk / 2)  # entry bar: its close differs from its open
    d.put(d.slot(3), entry, entry, entry, entry)  # quiet: between stop and target
    d.put(d.slot(2 if at_entry else 3), entry, favourable, adverse, entry)
    for t in SLOTS:
        if t > d.slot(3):
            d.put(t, entry, entry, entry, entry)
    return d.slot(2 if at_entry else 3)


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width, entry_cents=st.integers(1, 100), stop_hit=st.booleans(), target_hit=st.booleans(),
       at_entry=st.booleans(), as_target=st.booleans())
def test_stop_and_target_are_reached_exactly_at_their_levels(vid, direction, sign, rw, entry_cents, stop_hit,
                                                              target_hit, at_entry, as_target):
    d = Day(direction, *rw)
    entry = Decimal(entry_cents) / 100
    _, costs = variant_settings(vid)
    assume(entry - d.inside <= costs.risk_per_trade)  # risk small enough to size to at least one share
    exit_start = with_signal(d, entry, stop_hit, target_hit, at_entry)
    _, trades = d.result(vid, ambiguous_as_target=as_target)
    (trade,) = trades.trades
    assert trade.entry_time == d.slot(2) and trade.entry_price == d.px(entry) + sign * costs.slippage_per_share
    assert trade.shares == int(costs.risk_per_trade // (entry - d.inside))
    both = stop_hit and target_hit
    reason = "stop" if stop_hit and not (both and as_target) else "target" if target_hit else "time"
    assert (trade.exit_reason, trade.ambiguous) == (reason, both)
    if reason != "time":
        assert trade.exit_time == exit_start


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width, inside=st.booleans())
def test_entry_open_at_the_stop_is_skipped_one_tick_inside_is_a_trade(vid, direction, sign, rw, inside):
    d = Day(direction, *rw)
    entry = d.inside + (EPS if inside else 0)
    d.put(d.slot(0), EPS, EPS, EPS, EPS)
    d.put(d.slot(1), EPS, EPS, 0, EPS)
    d.put(d.slot(2), entry, entry, entry, entry)
    for t in SLOTS:
        if t > d.slot(2):
            d.put(t, entry, entry, entry, entry)
    _, trades = d.result(vid)
    assert (len(trades.trades), len(trades.skipped_signals)) == ((1, 0) if inside else (0, 1))


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width, over=st.booleans())
def test_risk_that_sizes_to_exactly_one_share_trades_a_hair_more_is_skipped(vid, direction, sign, rw, over):
    d = Day(direction, *rw)
    _, costs = variant_settings(vid)
    entry = d.inside + costs.risk_per_trade + (EPS if over else 0)  # risk = the dollars risked per trade (+ a hair)
    d.put(d.slot(0), EPS, EPS, EPS, EPS)
    d.put(d.slot(1), EPS, EPS, 0, EPS)
    for t in SLOTS:
        if t >= d.slot(2):
            d.put(t, entry, entry, entry, entry)
    _, trades = d.result(vid)
    if over:
        assert not trades.trades and [s.reason.startswith("sizing") for s in trades.skipped_signals] == [True]
    else:
        assert [t.shares for t in trades.trades] == [1]


def calendar_day(day):
    cal = xc.get_calendar("XNYS")
    return cal.session_open(day).to_pydatetime(), cal.session_close(day).to_pydatetime()


@pytest.mark.parametrize("day", [DAY, date(2025, 11, 28)])  # a full day and an early close
def test_the_session_grid_is_the_exchange_calendar_grid(day):
    open_, close = calendar_day(day)
    starts = slots_of((day, day))
    assert starts[0] == open_ and starts[-1] == close - BAR and all(b - a == BAR for a, b in zip(starts, starts[1:]))


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@given(rw=low_and_width)
def test_time_exit_is_the_last_regular_bar_of_the_session(vid, direction, sign, rw):
    d = Day(direction, *rw)
    with_signal(d, EPS * 10, False, False, False)
    _, trades = d.result(vid)
    (trade,) = trades.trades
    assert trade.exit_reason == "time" and trade.exit_time == calendar_day(DAY)[1] - BAR


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("direction,sign", SIDES)
@pytest.mark.parametrize("problem", ["missing", "duplicate", "bad"])
@given(rw=low_and_width)
def test_an_unusable_bar_while_a_trade_is_open_is_a_trade_gap(vid, direction, sign, problem, rw):
    d = Day(direction, *rw)
    with_signal(d, EPS * 10, False, False, False)
    bad_slot = d.slot(4)
    good = d.bars.pop(bad_slot)
    extra = {"missing": [], "duplicate": [good, good],
             "bad": [make_bar(bad_slot, good.open, good.high - EPS, good.low, good.close)]}[problem]  # high below the open
    _, trades = run(list(d.bars.values()) + extra, SPAN, vid)
    assert not trades.trades and [g.missing for g in trades.gaps] == [bad_slot]


def test_constants_match_the_settled_product_rules():
    """The cut-off and the target are read from PRODUCT.md, so changing the code constant alone fails."""
    text = Path("PRODUCT.md").read_text()
    cutoff = re.search(r"the bar closing at (\d\d):(\d\d) is the last that can be a retest", text)
    target = re.search(r"Target:\*\* entry open \+ (\d+) . risk", text)
    assert (LAST_RETEST.hour, LAST_RETEST.minute + 5) == (int(cutoff[1]), int(cutoff[2]))
    assert TARGET_R == int(target[1])
