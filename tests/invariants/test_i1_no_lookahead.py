"""I1: no lookahead.

Removing every bar that starts at or after a time T changes no signal, gap, skipped day, ignored bar,
trade, skipped signal or trade gap that was decided before T (a decision is made when the bar that
settles it has ended).

Protects PRODUCT.md: "Breakout: a bar starting at or after 09:45 with close > range high" and "Entry: the
open of the next bar": every rule is stated on bars that have already closed, so a signal can be traded live.
"""

import pytest
from hypothesis import given, strategies as st

from barstore.report import BAR, ET
from invariant_support import VARIANTS, run, scenarios
from research.signals import FIRST_BREAKOUT, LAST_RETEST


@pytest.mark.parametrize("vid", VARIANTS)
@given(sc=scenarios(), data=st.data())
def test_removing_bars_after_t_changes_nothing_decided_before_t(vid, sc, data):
    # Cut points are drawn mostly from where signals form (breakout to cut-off, and the entry bars after it).
    busy = [t for t in sc.slots if FIRST_BREAKOUT <= t.time() <= LAST_RETEST]
    full_scan, full_run = run(sc.bars, sc.span, vid)
    for t in data.draw(st.lists(st.sampled_from(busy * 3 + sc.slots), min_size=1, max_size=6)):
        check(vid, sc, t, full_scan, full_run)


def check(vid, sc, t, full_scan, full_run):
    kept = [b for b in sc.bars if b.date.astimezone(ET) < t]
    cut_scan, cut_run = run(kept, sc.span, vid)

    def before(when):  # the bar starting at `when` has ended by T
        return when + BAR <= t

    def decided(day):  # the opening range is settled once the first breakout bar can start
        return day < t.date() or (day == t.date() and t.time() >= FIRST_BREAKOUT)

    pick = lambda items, keep: sorted((i for i in items if keep(i)), key=repr)
    assert pick(full_scan.signals, lambda s: before(s.retest)) == pick(cut_scan.signals, lambda s: before(s.retest))
    assert pick(full_scan.gaps, lambda g: before(g.missing)) == pick(cut_scan.gaps, lambda g: before(g.missing))
    assert pick(full_scan.skipped_days, lambda s: decided(s.session)) == \
        pick(cut_scan.skipped_days, lambda s: decided(s.session))
    assert pick(full_scan.ignored, lambda i: before(i[0])) == pick(cut_scan.ignored, lambda i: before(i[0]))
    assert pick(full_run.trades, lambda x: before(x.exit_time)) == pick(cut_run.trades, lambda x: before(x.exit_time))
    assert pick(full_run.skipped_signals, lambda x: before(x.signal.retest + BAR)) == \
        pick(cut_run.skipped_signals, lambda x: before(x.signal.retest + BAR))
    assert pick(full_run.gaps, lambda x: before(x.missing)) == pick(cut_run.gaps, lambda x: before(x.missing))
