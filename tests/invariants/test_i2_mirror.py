"""I2: long and short mirror each other.

Reflecting every price (p becomes K - p, high and low swap) turns every long signal and trade into the matching
short one and back, with the same times, shares, exit reason, ambiguity and net R. Skipped days, gaps, skipped
signals and ignored bars are the same apart from the direction and the prices quoted in a reason.

Protects PRODUCT.md: "Long and short are researched separately" and "longs shown, shorts mirror": a rule that
treats the two sides differently would make a direction's verdict wrong.
"""

import pytest
from hypothesis import given, strategies as st

from barstore.bars import Bar
from invariant_support import CENT, VARIANTS, run, scenarios
from research.signals import Gap, OpeningRange, Signal

FLIP = {"long": "short", "short": "long"}


def reflect(bars, k):
    f = lambda p: None if p is None else k - p
    return [Bar(b.date, f(b.open), f(b.low), f(b.high), f(b.close), b.volume, b.average, b.barCount) for b in bars]


def words(reason):  # drop the prices quoted after the first bracket
    return reason.split(" (")[0]


@pytest.mark.parametrize("vid", VARIANTS)
@given(sc=scenarios(), extra=st.integers(0, 5000), ambiguous=st.booleans())
def test_reflected_prices_mirror_every_signal_and_trade(vid, sc, extra, ambiguous):
    k = 20000 * CENT + extra * CENT  # above every generated price
    scan, trades = run(sc.bars, sc.span, vid, ambiguous_as_target=ambiguous)
    m_scan, m_trades = run(reflect(sc.bars, k), sc.span, vid, ambiguous_as_target=ambiguous)

    def mirror_signal(s):
        return Signal(s.session, FLIP[s.direction], OpeningRange(k - s.opening_range.low, k - s.opening_range.high),
                      s.breakout, s.retest)

    assert m_scan.sessions == scan.sessions and m_scan.ignored == scan.ignored
    assert sorted(m_scan.signals, key=repr) == sorted(map(mirror_signal, scan.signals), key=repr)
    assert sorted(m_scan.gaps, key=repr) == sorted(
        (Gap(g.session, FLIP[g.direction], g.breakout, g.missing, g.reason) for g in scan.gaps), key=repr)
    assert sorted((s.session, words(s.reason)) for s in m_scan.skipped_days) == \
        sorted((s.session, words(s.reason)) for s in scan.skipped_days)

    key = lambda s: (s.session, s.direction)
    by = {key(t.signal): t for t in trades.trades}
    m_by = {key(mirror_signal(t.signal)): t for t in m_trades.trades}
    assert by.keys() == m_by.keys()
    for kk, t in by.items():
        m = m_by[kk]
        assert (m.entry_time, m.exit_time, m.shares, m.exit_reason, m.ambiguous, m.risk, m.commission, m.net_r) == \
            (t.entry_time, t.exit_time, t.shares, t.exit_reason, t.ambiguous, t.risk, t.commission, t.net_r)
        assert (m.entry_price, m.exit_price, m.stop, m.target) == \
            (k - t.entry_price, k - t.exit_price, k - t.stop, k - t.target)
    assert sorted((key(mirror_signal(s.signal)), words(s.reason)) for s in trades.skipped_signals) == \
        sorted((key(s.signal), words(s.reason)) for s in m_trades.skipped_signals)
    assert sorted((key(mirror_signal(g.signal)), g.missing, g.reason) for g in trades.gaps) == \
        sorted((key(g.signal), g.missing, g.reason) for g in m_trades.gaps)
