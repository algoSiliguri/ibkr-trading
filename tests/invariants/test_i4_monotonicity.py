"""I4: monotonicity.

Raising slippage gives the same trades with strictly lower net R. Resolving ambiguous bars as targets
(`ambiguous_as_target`) never lowers any trade's net R, and leaves every trade that has no ambiguous bar unchanged.

Protects PRODUCT.md: "Costs: ... slippage $0.01/share per side, with a $0.02 sensitivity run" and "Ambiguous bars:
rerun the verdict with every ambiguous bar counted as a target": the two reruns are only comparable to the baseline
if they move results in the stated direction only.
"""

from dataclasses import replace

import pytest
from hypothesis import given, strategies as st

from invariant_support import CENT, VARIANTS, run, scenarios, variant_settings


def shape(trade):
    return (trade.signal, trade.entry_time, trade.shares, trade.stop, trade.target, trade.risk, trade.exit_time)


@pytest.mark.parametrize("vid", VARIANTS)
@given(sc=scenarios(), more=st.integers(1, 50))
def test_more_slippage_same_trades_lower_net_r(vid, sc, more):
    _, costs = variant_settings(vid)
    worse = replace(costs, slippage_per_share=costs.slippage_per_share + more * CENT)
    _, base = run(sc.bars, sc.span, vid)
    _, slipped = run(sc.bars, sc.span, vid, costs=worse)
    assert [shape(t) for t in base.trades] == [shape(t) for t in slipped.trades]
    assert [(s.signal, s.reason) for s in base.skipped_signals] == [(s.signal, s.reason) for s in slipped.skipped_signals]
    assert base.gaps == slipped.gaps
    for b, s in zip(base.trades, slipped.trades):
        assert s.net_r < b.net_r


@pytest.mark.parametrize("vid", VARIANTS)
@given(sc=scenarios(wild=True))
def test_ambiguous_as_target_never_lowers_net_r(vid, sc):
    _, base = run(sc.bars, sc.span, vid)
    _, as_target = run(sc.bars, sc.span, vid, ambiguous_as_target=True)
    assert base.skipped_signals == as_target.skipped_signals and base.gaps == as_target.gaps
    assert [t.signal for t in base.trades] == [t.signal for t in as_target.trades]
    for b, a in zip(base.trades, as_target.trades):
        assert a.net_r >= b.net_r
        if not b.ambiguous:
            assert a == b
        else:
            assert a.exit_reason == "target" and a.ambiguous


@pytest.mark.parametrize("vid", VARIANTS)
@given(sc=scenarios(), more=st.integers(1, 50))
def test_more_commission_per_share_same_trades_lower_net_r(vid, sc, more):
    """The raise is large enough that even a one-share trade pays more than the minimum commission."""
    _, costs = variant_settings(vid)
    worse = replace(costs, commission_per_share=costs.commission_per_share + costs.commission_min + more * CENT)
    _, base = run(sc.bars, sc.span, vid)
    _, charged = run(sc.bars, sc.span, vid, costs=worse)
    assert [shape(t) for t in base.trades] == [shape(t) for t in charged.trades]
    for b, c in zip(base.trades, charged.trades):
        assert c.net_r < b.net_r
