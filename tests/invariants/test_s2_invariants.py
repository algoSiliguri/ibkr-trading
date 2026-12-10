"""Strategy #2 under the locked invariants (ADR 0003): I1 no lookahead, I3 conservation, I4 cost monotonicity, I5
boundaries. I2 (long/short mirror) does not apply: strategy #2 is long only (PRODUCT.md, Strategy #2 rules).
Each strategy #1 invariant file declares STRATEGIES; test_strategies_covered.py checks this file backs every one that
names strategy 2. Markets are the fixtures of tests/pullback_market.py with random post-T paths and data defects.
"""

import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest
from hypothesis import event, given, settings
from hypothesis import strategies as st

import research.pullback as P
from barstore.report import ET
from research.pullback import find_signals, simulate_trades
from research.trades import load_costs
from tests.invariants.bars import CENT, variants_for
from tests.pullback_market import T_FRI, T_GOOD_FRIDAY_WEEK, T_MON, T_THU, T_WED, Market, bar, members
from tests.invariants.bar_builder import rebuild

COVERS = {"I1", "I3", "I4", "I5"}
pytestmark = pytest.mark.parametrize("variant", variants_for(2), ids=lambda v: f"variant{v.id}")
RULES = (Path(__file__).parents[2] / "docs" / "strategies" / "02-pullback.md").read_text()
TS = (T_MON, T_FRI, T_WED, T_THU, T_GOOD_FRIDAY_WEEK)
SUNDAY = date(2025, 6, 8)
FEW = settings(max_examples=40)  # each example scans 260 sessions of daily bars: keep the gate fast


def _day(b):
    return b.date.astimezone(ET).date()


@st.composite
def markets(draw, defects=True):
    """(market, bars): a signal on T, a random walk after it, and optionally missing / doubled / bad / off-calendar bars."""
    m = Market(draw(st.sampled_from(TS)))
    price = m.t_close
    for d in m.after:
        o = max(price + D(draw(st.integers(-300, 300))) * CENT, D(1))
        c = max(o + D(draw(st.integers(-500, 500))) * CENT, D(1))
        high = max(o, c) + D(draw(st.integers(0, 400))) * CENT
        low = max(min(o, c) - D(draw(st.integers(0, 400))) * CENT, D("0.01"))
        m.rows[d] = (o, high, low, c)
        price = c
    bars = m.bars()
    if defects:
        for i in sorted(set(draw(st.lists(st.integers(0, len(bars) - 1), max_size=3))), reverse=True):
            kind = draw(st.sampled_from(["missing", "doubled", "bad"]))
            if kind == "missing":
                del bars[i]
            elif kind == "doubled":
                bars.insert(i, bars[i])
            else:
                bars[i] = rebuild(bars[i], open=None)
        if draw(st.booleans()):
            bars.append(bar(SUNDAY, 1, 1, 1, 1))
    return m, bars


def scan_and_run(bars, variant, filings=None, span=None):
    costs = load_costs(variant.id)
    a = {"XYZ": bars}
    scan = find_signals(a, a, members, costs, span=span)
    return scan, simulate_trades(a, scan.signals, costs, filings)


# --- I1 no lookahead --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets(), cut=st.integers(0, 9))
def test_i1_bars_after_a_day_never_change_what_that_days_close_decided(variant, mk, cut):
    m, bars = mk
    day = m.days[-1] if cut == 0 else m.after[cut - 1]
    full, _ = scan_and_run(bars, variant)
    cut_scan, _ = scan_and_run([b for b in bars if _day(b) <= day], variant)
    assert cut_scan.signals == tuple(s for s in full.signals if s.session <= day)
    assert list(cut_scan.excluded) == [e for e in full.excluded if e.session <= day]


@FEW
@given(mk=markets(defects=False))
def test_i1_a_trade_is_decided_only_by_bars_up_to_its_exit_session(variant, mk):
    m, bars = mk
    _, run = scan_and_run(bars, variant)
    for t in run.trades:
        cut = [b for b in bars if _day(b) <= t.exit_session]
        assert simulate_trades({"XYZ": cut}, [t.signal], load_costs(variant.id)).trades == (t,)
    event(f"trades: {len(run.trades)}")


@FEW
@given(mk=markets(defects=False), hours=st.integers(0, 24 * 12))
def test_i1_a_filing_accepted_after_ts_close_never_changes_the_signal_or_the_trade_decision(variant, mk, hours):
    m, bars = mk
    after = datetime(m.T.year, m.T.month, m.T.day, 16, tzinfo=ET) + timedelta(hours=hours)
    span = (m.T, m.T)  # later days legitimately see the filing as known; T itself must not
    _, base = scan_and_run(bars, variant, span=span)
    _, with_filing = scan_and_run(bars, variant, {"XYZ": [after]}, span=span)
    assert [replace(t, unscheduled_filing=None) for t in with_filing.trades] == list(base.trades)
    assert with_filing.skipped_signals == base.skipped_signals and with_filing.gaps == base.gaps


# --- I3 conservation --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets())
def test_i3_every_signal_has_exactly_one_outcome_and_every_bar_and_member_day_is_accounted_for(variant, mk):
    m, bars = mk
    scan, run = scan_and_run(bars, variant)
    key = lambda s: (s.symbol, s.session)
    got = [*(t.signal for t in run.trades), *(x.signal for x in run.skipped_signals), *(g.signal for g in run.gaps)]
    assert sorted(got, key=key) == sorted(scan.signals, key=key)
    assert all(x.reason for x in (*run.skipped_signals, *run.gaps, *scan.excluded))
    days = [s.session for s in scan.signals] + [e.session for e in scan.excluded]
    assert len(set(days)) == len(days) <= scan.member_days  # a member-day is a signal or excluded, never both
    assert {d for _, d, why in scan.ignored if why == "no NYSE session"} == {_day(b) for b in bars if _day(b) == SUNDAY}
    rejected = {d for _, d, why in scan.ignored if "rejected" in why}  # every duplicated or bad bar is listed by day
    seen = [_day(b) for b in bars]
    assert rejected == {d for d in set(seen) if seen.count(d) > 1} | {_day(b) for b in bars if b.open is None}
    for t in run.trades:
        assert t.entry_time.utcoffset() == t.entry_time.astimezone(ET).utcoffset() is not None
        assert t.exit_time.utcoffset() == t.exit_time.astimezone(ET).utcoffset() is not None
    event(f"signals: {min(len(scan.signals), 2)}")


@FEW
@given(mk=markets(defects=False), pick=st.integers(0, 3))
def test_i3_a_bar_missing_while_a_trade_is_open_makes_it_a_reported_gap_not_a_changed_trade(variant, mk, pick):
    m, bars = mk
    _, run = scan_and_run(bars, variant)
    for t in run.trades:
        held = [_day(b) for b in bars if t.entry_session <= _day(b) <= t.exit_session]
        gone = held[pick % len(held)]
        _, again = scan_and_run([b for b in bars if _day(b) != gone], variant)
        assert t not in again.trades and (again.gaps or again.skipped_signals)


# --- I4 monotonicity ---------------------------------------------------------------------------------------------


@FEW
@given(mk=markets(defects=False), extra=st.integers(1, 5))
def test_i4_more_slippage_keeps_the_same_trades_and_lowers_every_net_r(variant, mk, extra):
    m, bars = mk
    base = load_costs(variant.id)
    worse = replace(base, slippage_per_share=base.slippage_per_share + extra * CENT)
    a = {"XYZ": bars}
    scan = find_signals(a, a, members, base)
    x, y = simulate_trades(a, scan.signals, base), simulate_trades(a, scan.signals, worse)
    shape = lambda t: (t.signal, t.entry_time, t.shares, t.stop, t.exit_time, t.exit_reason)
    assert [shape(t) for t in x.trades] == [shape(t) for t in y.trades]
    assert (x.skipped_signals, x.gaps) == (y.skipped_signals, y.gaps)
    assert all(q.net_r < p.net_r for p, q in zip(x.trades, y.trades))


# --- I5 boundaries -------------------------------------------------------------------------------------------------


def test_i5_code_constants_are_the_rules_in_product_md(variant):
    """The constants the properties use must be the ones PRODUCT.md (locked) states."""
    text = RULES[RULES.index("## Strategy #2 rules"):RULES.index("## Decision rules (strategy #2")]

    def num(pattern, group=1):
        found = re.search(pattern, text)
        assert found, f"PRODUCT.md no longer states {pattern!r}: the invariants need the rule restated"
        return int(found.group(group))
    assert P.TREND_DAYS == num(r"above its (\d+)-day average")
    assert (P.RSI_DAYS, P.RSI_BELOW) == (num(r"(\d)-day RSI below"), num(r"RSI below (\d+)"))
    assert P.MIN_PRICE == num(r"price at least \$(\d+)")
    assert P.MIN_DOLLAR_VOLUME == num(r"dollar volume at least \$(\d+)M") * 1_000_000
    assert P.EVENT_LOOKBACK_SESSIONS == num(r"in the (\d) sessions up to and including T")
    assert P.SAME_QUARTER_LAST_YEAR == (num(r"accepted (\d+)–\d+ days before T"), num(r"accepted \d+–(\d+) days before T"))
    assert P.YEAR_DAYS == num(r"event (\d+) days after it")
    assert P.QUARTER_DAYS == num(r"filing plus (\d+) days")
    assert P.PREDICTED_SESSIONS == num(r"predicted date ± (\d) sessions")
    assert (P.STOP_ATRS, P.ATR_DAYS) == (num(r"stop = close − (\d) × ATR"), num(r"ATR\((\d+)\)"))
    assert P.AVERAGE_DAYS == num(r"first close above the (\d)-day average")
    assert P.HOLD_SESSIONS == num(r"close of the (\d)th session")
    assert P.MAX_NEW_PER_DAY == num(r"at most (\d) new entries a day")
    assert P.MAX_OPEN == num(r"at most (\d) open positions")
    assert "only Monday to Thursday" in text and P.LAST_ENTRY_WEEKDAY == 3


@FEW
@given(over=st.integers(-3, 3), low_over=st.integers(-3, 3))
def test_i5_entry_open_and_stop_edges_are_where_product_md_puts_them(variant, over, low_over):
    """An open at or above the 5-day average, or at or below the stop, is skipped; a day's low reaching the stop (not
    merely near it) is a stop."""
    costs = load_costs(variant.id)
    m = Market(T_MON)
    s = find_signals(m.actual(), m.adjusted(), members, costs, span=(m.T, m.T)).signals[0]
    o = s.average + over * CENT
    m.set(m.day(1), o=o, h=o + 1, low=o - 1, c=o)
    assert bool(simulate_trades(m.actual(), [s], costs).trades) == (o < s.average and o > s.stop)
    m2 = Market(T_MON)
    m2.set(m2.day(2), low=s.stop + low_over * CENT)
    t = simulate_trades(m2.actual(), [s], costs).trades[0]
    assert (t.exit_reason == "stop") == (low_over <= 0)
