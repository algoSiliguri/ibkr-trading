"""I4 Cost and ambiguity monotonicity: worse costs never help, and the optimistic ambiguous-bar rule never hurts.

PRODUCT.md "Strategy rules" (costs: slippage $0.01/share per side "with a $0.02 sensitivity run"; "A bar reaching
both counts as a stop") and "Decision rules" ("rerun the verdict with every ambiguous bar counted as a target").
More slippage changes no trade's entry, exit, shares or reason and lowers every net R; counting ambiguous bars as
targets changes only ambiguous trades, and only upwards.
"""

from dataclasses import replace

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from research.signals import find_signals
from research.trades import simulate_trades
from tests.invariants.bars import CENT, VARIANTS, costs, sessions

pytestmark = pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: f"variant{v.id}")
STRATEGIES = {1, 2, 3, 4, 5}  # strategies this invariant covers; #2-#5: test_s2_invariants.py, test_s3_invariants.py, test_s4_invariants.py, test_s5_invariants.py


def _shape(t):
    return (t.signal, t.entry_time, t.shares, t.stop, t.target, t.exit_time, t.exit_reason, t.ambiguous)


@given(s=sessions(), extra_cents=st.integers(1, 5))
def test_more_slippage_keeps_the_same_trades_and_lowers_every_net_r(variant, s, extra_cents):
    day, bars = s
    scan = find_signals(bars, tolerance=variant.tolerance)
    base = costs(variant)
    worse = replace(base, slippage_per_share=base.slippage_per_share + extra_cents * CENT)
    a, b = simulate_trades(bars, scan.signals, base), simulate_trades(bars, scan.signals, worse)
    assert [_shape(t) for t in a.trades] == [_shape(t) for t in b.trades]
    assert (a.skipped_signals, a.gaps) == (b.skipped_signals, b.gaps)
    assert all(y.net_r < x.net_r for x, y in zip(a.trades, b.trades))
    event(f"trades: {min(len(a.trades), 2)}")


@given(s=sessions())
def test_counting_ambiguous_bars_as_targets_only_raises_ambiguous_trades(variant, s):
    day, bars = s
    scan = find_signals(bars, tolerance=variant.tolerance)
    stop_first = simulate_trades(bars, scan.signals, costs(variant))
    target_first = simulate_trades(bars, scan.signals, costs(variant), ambiguous_as_target=True)
    assert len(stop_first.trades) == len(target_first.trades)
    assert (stop_first.skipped_signals, stop_first.gaps) == (target_first.skipped_signals, target_first.gaps)
    for x, y in zip(stop_first.trades, target_first.trades):
        assert x.signal == y.signal and x.ambiguous == y.ambiguous
        if x.ambiguous:
            event("ambiguous trade")
            assert y.net_r > x.net_r and (x.exit_reason, y.exit_reason) == ("stop", "target")
        else:
            assert y == x
