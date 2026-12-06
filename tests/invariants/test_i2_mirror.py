"""I2 Long/short mirror: reflect every price (p -> K - p, high and low swap) and long and short trade places exactly.

PRODUCT.md "Strategy rules": "Times are America/New_York; longs shown, shorts mirror." The same bars upside down
give the same sessions skipped, the opposite direction's signals and gaps at the same times, and trades with the
same entry and exit times, shares, exit reason, ambiguity, commission and net R. A variant that means to break
this symmetry must change this locked file, so the owner approves it explicitly (ADR 0003).
"""

from decimal import Decimal

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from research.signals import find_signals
from research.trades import simulate_trades
from tests.invariants.bars import VARIANTS, costs, reflect, sessions

pytestmark = pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: f"variant{v.id}")
STRATEGIES = {1}  # strategies this invariant covers; long only: nothing to mirror in strategy #2 (PRODUCT.md, Strategy #2 rules)
OTHER = {"long": "short", "short": "long"}


def _signal_key(s, k=None):
    rng = (s.opening_range.high, s.opening_range.low) if k is None else (k - s.opening_range.low,
                                                                         k - s.opening_range.high)
    return (s.session, s.direction if k is None else OTHER[s.direction], rng, s.breakout, s.retest)


def _day(d):
    """A skipped day without the price its reason quotes (a zero-width range names its reflected price)."""
    return d.session, d.reason.split(" (high = low")[0]


def _trade_key(t, k=None):
    m = (lambda p: p) if k is None else (lambda p: k - p)
    return (_signal_key(t.signal, k), t.entry_time, m(t.entry_price), t.shares, m(t.stop), m(t.target), t.risk,
            t.exit_time, m(t.exit_price), t.exit_reason, t.ambiguous, t.commission, t.net_r)


@given(s=sessions(), k_dollars=st.integers(300, 600), amb_as_target=st.booleans())
def test_reflected_prices_swap_long_and_short_exactly(variant, s, k_dollars, amb_as_target):
    day, bars = s
    k = Decimal(k_dollars)
    mirrored = reflect(bars, k)
    scan = find_signals(bars, tolerance=variant.tolerance)
    m_scan = find_signals(mirrored, tolerance=variant.tolerance)
    assert [_day(d) for d in m_scan.skipped_days] == [_day(d) for d in scan.skipped_days]
    assert m_scan.ignored == scan.ignored
    assert sorted(_signal_key(x) for x in m_scan.signals) == sorted(_signal_key(x, k) for x in scan.signals)
    assert sorted((g.session, g.direction, g.breakout, g.missing, g.reason) for g in m_scan.gaps) == sorted(
        (g.session, OTHER[g.direction], g.breakout, g.missing, g.reason) for g in scan.gaps)

    run = simulate_trades(bars, scan.signals, costs(variant), ambiguous_as_target=amb_as_target)
    m_run = simulate_trades(mirrored, m_scan.signals, costs(variant), ambiguous_as_target=amb_as_target)
    event(f"trades: {min(len(run.trades), 2)}")
    assert sorted(_trade_key(t) for t in m_run.trades) == sorted(_trade_key(t, k) for t in run.trades)
    assert sorted((_signal_key(g.signal), g.missing, g.reason) for g in m_run.gaps) == sorted(
        (_signal_key(g.signal, k), g.missing, g.reason) for g in run.gaps)
    assert len(m_run.skipped_signals) == len(run.skipped_signals)
