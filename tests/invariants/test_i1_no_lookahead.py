"""I1 No lookahead: no signal, gap or trade depends on a bar that starts after the moment it is decided.

PRODUCT.md "Strategy rules": a retest is "a later bar" after the breakout; "Entry: the open of the next bar";
"the bar closing at 11:30 is the last that can be a retest". So removing every bar from time T on changes nothing
decided before T, and bars after the retest cut-off never change a signal.
"""

from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from research.signals import LAST_RETEST, OPENING_RANGE, find_signals
from research.trades import simulate_trades
from tests.invariants.bars import BAR, VARIANTS, before, costs, sessions, slots

pytestmark = pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: f"variant{v.id}")


@given(s=sessions(), cut=st.integers(0, 200))
def test_signals_and_gaps_before_a_cut_do_not_change_when_later_bars_are_removed(variant, s, cut):
    day, bars = s
    times = slots(day)
    t = times[cut % len(times)]
    full = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    cut_scan = find_signals(before(bars, t), tolerance=variant.tolerance, span=(day, day))
    if t <= times[len(OPENING_RANGE) - 1] or not before(bars, t):
        # The opening range is not complete before t, or nothing at all came before it: nothing can be decided yet.
        # (An empty input reports no sessions even with a span; tracked in #79.)
        assert (cut_scan.signals, cut_scan.gaps) == ((), ())
        return
    assert set(cut_scan.signals) == {x for x in full.signals if x.retest < t}
    assert {g for g in cut_scan.gaps if g.missing < t} == {g for g in full.gaps if g.missing < t}
    assert cut_scan.skipped_days == full.skipped_days


@given(s=sessions())
def test_bars_after_the_retest_cut_off_never_change_a_signal(variant, s):
    day, bars = s
    after_cutoff = next(x for x in slots(day) if x.time() > LAST_RETEST)
    full = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    cut_scan = find_signals(before(bars, after_cutoff), tolerance=variant.tolerance, span=(day, day))
    assert (cut_scan.signals, cut_scan.gaps, cut_scan.skipped_days) == (full.signals, full.gaps, full.skipped_days)


@given(s=sessions())
def test_whatever_a_prefix_of_the_day_decides_stays_decided_when_later_bars_arrive(variant, s):
    """Cut at every slot of the day (so no cut is chosen by looking at the results): every trade, setup gap and
    skipped signal the bars before the cut settle is in the full day's results unchanged (a later bar never
    reclassifies a finished trade)."""
    day, bars = s
    times = slots(day)
    f_scan = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    f_run = simulate_trades(bars, f_scan.signals, costs(variant))
    for t in times:
        prefix = before(bars, t)
        p_scan = find_signals(prefix, tolerance=variant.tolerance, span=(day, day))
        p_run = simulate_trades(prefix, p_scan.signals, costs(variant))
        # What the prefix settled equals what the full day settled before t: nothing added, dropped or changed.
        assert set(p_run.trades) == {x for x in f_run.trades if x.exit_time < t}
        assert {g for g in p_run.gaps if g.missing < t} == {g for g in f_run.gaps if g.missing < t}
        assert {x for x in p_run.skipped_signals if x.signal.retest + BAR < t} == {
            x for x in f_run.skipped_signals if x.signal.retest + BAR < t}


@given(s=sessions(), cut=st.integers(0, 200))
def test_a_trade_is_decided_only_by_bars_up_to_its_exit(variant, s, cut):
    day, bars = s
    scan = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    run = simulate_trades(bars, scan.signals, costs(variant))
    for trade in run.trades:
        assert trade.entry_time >= trade.signal.retest + BAR  # never acts before the retest bar has closed
        assert simulate_trades(before(bars, trade.exit_time + BAR), [trade.signal], costs(variant)).trades == (trade,)
        # Cut while the trade is still open: it becomes a skipped signal (no entry bar) or a gap at the cut, never a
        # trade with a different exit.
        open_slots = [x for x in slots(day) if trade.entry_time <= x <= trade.exit_time]
        t = open_slots[cut % len(open_slots)]
        cut_run = simulate_trades(before(bars, t), [trade.signal], costs(variant))
        assert cut_run.trades == ()
        if t == trade.entry_time:
            assert len(cut_run.skipped_signals) == 1 and not cut_run.gaps
        else:
            assert [g.missing for g in cut_run.gaps] == [t] and not cut_run.skipped_signals


@given(s=sessions(), cut=st.integers(0, 200))
def test_a_bar_not_finished_when_the_bars_were_stored_is_never_used(variant, s, cut):
    """`as_of` (when the bars were stored) acts as a cut: a bar that had not ended by then decides nothing, exactly
    as if it were absent (only the reason it is unusable differs)."""
    day, bars = s
    t = slots(day)[cut % len(slots(day))]
    prefix = before(bars, t)
    stored = find_signals(bars, as_of=t, tolerance=variant.tolerance, span=(day, day))
    cut_scan = find_signals(prefix, tolerance=variant.tolerance, span=(day, day))
    assert set(stored.signals) == set(cut_scan.signals)
    assert {(g.direction, g.breakout, g.missing) for g in stored.gaps} == {
        (g.direction, g.breakout, g.missing) for g in cut_scan.gaps}
    if prefix:  # an empty prefix reports no sessions at all (#79)
        assert [d.session for d in stored.skipped_days] == [d.session for d in cut_scan.skipped_days]
    s_run = simulate_trades(bars, stored.signals, costs(variant), as_of=t)
    c_run = simulate_trades(prefix, cut_scan.signals, costs(variant))
    assert set(s_run.trades) == set(c_run.trades)
    assert {(g.signal, g.missing) for g in s_run.gaps} == {(g.signal, g.missing) for g in c_run.gaps}
    # Stored one second before t: the bar that started at t - BAR had not closed, so it is not used either.
    early = find_signals(bars, as_of=t - timedelta(seconds=1), tolerance=variant.tolerance, span=(day, day))
    assert set(early.signals) == set(find_signals(before(bars, t - BAR), tolerance=variant.tolerance,
                                                  span=(day, day)).signals)
