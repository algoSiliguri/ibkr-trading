"""Strategy #5 under the locked invariants (ADR 0003): I1 no lookahead, I3 conservation, I4 cost monotonicity, and the
position limits (docs/strategies/05-cross-asset-trend.md). I2 (long/short mirror) does not apply: strategy #5 is long
only.

Markets: five funds (four Equities, so the 2-per-exposure limit binds, and GLD) flat at 100 for about 300 sessions,
then a random walk with a drawn drift from a drawn start (the Equities sometimes share one walk, so they break out
together); after a new closing high an open sometimes falls a quarter. New 100-session closing highs, trailing exits,
stops and gaps through the stop at an open that fills or frees a full exposure all happen. With `defects`, recent bars
go missing, doubled or lose their open, and adjusted bars before a drawn session are scaled down (a distribution
step). Times come from the NYSE calendar, not from the code
under test.
"""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal as D

import exchange_calendars as xc
import pytest
from hypothesis import event, given, settings
from hypothesis import strategies as st

from research.cross_asset_trend import EXPOSURE, MAX_PER_EXPOSURE, find_signals, simulate_as_traded, simulate_trades
from research.etf_dip import Trade, TradeGap
from research.trades import load_costs
from tests.invariants.bar_builder import make_bar, rebuild
from tests.invariants.bars import CENT, NEW_YORK, variants_for

COVERS = {"I1", "I3", "I4", "limits"}
pytestmark = pytest.mark.parametrize("variant", variants_for(5), ids=lambda v: f"variant{v.id}")
FEW = settings(max_examples=25)  # each example scans ~60 sessions of five funds with 300-session lookbacks
CAL = xc.get_calendar("XNYS")
SESSIONS = tuple(d.date() for d in CAL.sessions_in_range("2024-01-01", "2025-12-31"))
T = date(2025, 6, 11)
AFTER = 40
FUNDS = ("EEM", "EFA", "IWM", "SPY", "GLD")
# The generated funds' exposures, restated from the strategy file rather than read from the simulator
GROUP = {"EEM": "Equities", "EFA": "Equities", "IWM": "Equities", "SPY": "Equities", "GLD": "Gold"}
VOLUME = D(300_000)  # $10M a session down to a price of about $33


def day(r):
    return SESSIONS[SESSIONS.index(T) + r]


SPAN = (day(-20), day(AFTER))


def _day(b):
    return b.date.astimezone(NEW_YORK).date()


def daily(session, o, h, low, c):
    return make_bar(datetime(session.year, session.month, session.day, tzinfo=NEW_YORK),
                    *(D(x) * CENT for x in (o, h, low, c)), volume=VOLUME)


@st.composite
def walk(draw):
    """(o, h, low, c) in cents for sessions -300..AFTER: flat at 100, then a drifting random walk from a drawn start."""
    start = draw(st.integers(-40, 10))
    drift = draw(st.integers(-40, 120))  # cents a session
    price, rows = 10_000, []
    for r in range(-300, AFTER + 1):
        if r < start:
            rows.append((10_000, 10_100, 9_900, 10_000))
            continue
        o = max(price + draw(st.integers(-300, 300)), 500)
        c = max(o + drift + draw(st.integers(-500, 500)), 500)
        rows.append((o, max(o, c) + draw(st.integers(0, 300)), max(min(o, c) - draw(st.integers(0, 300)), 1), c))
        price = c
    return rows


@st.composite
def markets(draw, defects=True):
    actual, adjusted = {}, {}
    shared = draw(walk()) if draw(st.booleans()) else None  # the Equities break out together: same-open entries
    for sym in FUNDS:
        rows = list(shared if shared and GROUP[sym] == "Equities" else draw(walk()))
        top = rows[0][3]
        for i in range(1, len(rows)):  # after a new closing high, sometimes an open a quarter down: a gap through the stop
            if rows[i - 1][3] > top and draw(st.integers(0, 3)) == 0:
                o, h, low, c = rows[i]
                o = max(rows[i - 1][3] * 3 // 4, 1)
                rows[i] = (o, max(h, o), min(low, o), c)
            top = max(top, rows[i - 1][3])
        a = [daily(day(r), *row) for r, row in zip(range(-300, AFTER + 1), rows)]
        j = list(a)
        if defects and draw(st.booleans()):  # a distribution step: adjusted bars before it scaled down
            k = draw(st.integers(len(j) - 60, len(j) - 1))
            f = D("0.99")
            j = [rebuild(b, open=b.open * f, high=b.high * f, low=b.low * f, close=b.close * f) if i < k else b
                 for i, b in enumerate(j)]
        actual[sym], adjusted[sym] = a, j
    if defects:
        for series in (actual, adjusted):
            for sym in FUNDS:
                bars = series[sym]
                for i in sorted(set(draw(st.lists(st.integers(len(bars) - 60, len(bars) - 1), max_size=2))),
                                reverse=True):
                    kind = draw(st.sampled_from(["missing", "doubled", "bad"]))
                    if kind == "missing":
                        del bars[i]
                    elif kind == "doubled":
                        bars.insert(i, bars[i])
                    else:
                        bars[i] = rebuild(bars[i], open=None)
    return actual, adjusted


def scan(mk, variant, costs=None, span=SPAN):
    actual, adjusted = mk
    return find_signals(actual, adjusted, costs or load_costs(variant.id), span=span)


def runs(mk, variant, costs=None):
    actual, adjusted = mk
    costs = costs or load_costs(variant.id)
    sc = scan(mk, variant, costs)
    return sc, simulate_trades(actual, adjusted, sc.signals, costs), simulate_as_traded(actual, adjusted, sc.signals,
                                                                                         costs)


def cut_at(series, last):
    return {sym: [b for b in bars if _day(b) <= last] for sym, bars in series.items()}


def changed_after(series, last, k):
    """Every bar after `last` with its prices times `k` (doubled or halved): a different future."""
    return {sym: [rebuild(b, open=b.open and b.open * k, high=b.high * k, low=b.low * k, close=b.close * k)
                  if _day(b) > last else b for b in bars] for sym, bars in series.items()}


# --- I1 no lookahead --------------------------------------------------------------------------------------------


@FEW
@given(mk=markets(), cut=st.integers(-20, AFTER - 1), k=st.sampled_from([D(2), D("0.5")]))
def test_i1_bars_after_a_day_change_neither_its_signals_nor_their_stop_or_shares(variant, mk, cut, k):
    actual, adjusted = mk
    last = day(cut)
    costs = load_costs(variant.id)
    full = [s for s in scan(mk, variant).signals if s.session <= last]
    other = find_signals(changed_after(actual, last, k), changed_after(adjusted, last, k), costs, span=SPAN)
    part = find_signals(cut_at(actual, last), cut_at(adjusted, last), costs, span=(SPAN[0], last))
    assert [s for s in other.signals if s.session <= last] == full  # Signal carries the stop and the shares
    assert list(part.signals) == full
    event(f"signals to the cut: {min(len(full), 3)}")


@FEW
@given(mk=markets(defects=False))
def test_i1_a_trade_is_decided_only_by_bars_up_to_its_exit_session(variant, mk):
    actual, adjusted = mk
    costs = load_costs(variant.id)
    _, every, _ = runs(mk, variant)
    for t in every.trades:
        again = simulate_trades(cut_at(actual, t.exit_session), cut_at(adjusted, t.exit_session), [t.signal], costs)
        assert [replace(x, dividend_per_share=D(0)) for x in again.trades] == \
            [replace(t, dividend_per_share=D(0))]  # distributions are credited from the whole series, not the rule
    event(f"trades: {min(len(every.trades), 3)}")


# --- I3 conservation --------------------------------------------------------------------------------------------


def _key(s):
    return (s.symbol, s.session)


@FEW
@given(mk=markets())
def test_i3_every_signal_ends_as_exactly_one_outcome_in_both_runs(variant, mk):
    sc, every, capped = runs(mk, variant)
    for r, extra in ((every, []), (capped, [c.signal for c, _ in capped.refused])):
        got = [*(t.signal for t in r.trades), *(x.signal for x in r.skipped_signals), *(g.signal for g in r.gaps),
               *(g.signal for g in r.open_at_end), *r.repeat_signals, *extra]
        assert sorted(got, key=_key) == sorted(sc.signals, key=_key)
        assert all(x.reason for x in (*r.skipped_signals, *r.gaps, *r.open_at_end))
    assert every.refused == ()
    assert all("as-traded:" in why for _, why in capped.refused)
    event(f"signals: {min(len(sc.signals), 5)}, refused: {min(len(capped.refused), 2)}")


# --- I4 monotonicity ---------------------------------------------------------------------------------------------


def _shape(t):
    return (t.signal, t.entry_time, t.shares, t.stop, t.exit_time, t.exit_reason)


@FEW
@given(mk=markets(defects=False), extra=st.integers(1, 5))
def test_i4_more_slippage_keeps_the_same_trades_and_never_raises_a_net_r(variant, mk, extra):
    base = load_costs(variant.id)
    worse = replace(base, slippage_per_share=base.slippage_per_share + extra * CENT)
    sc, *xs = runs(mk, variant, base)
    sc_worse, *ys = runs(mk, variant, worse)
    assert sc_worse.signals == sc.signals
    for x, y in zip(xs, ys):
        assert [_shape(t) for t in x.trades] == [_shape(t) for t in y.trades]
        assert all(q.net_r <= p.net_r for p, q in zip(x.trades, y.trades))
    event(f"trades: {min(len(xs[0].trades), 3)}")


# --- position limits ---------------------------------------------------------------------------------------------


def _span(x):
    """[entry, exit) in New York time, from the NYSE calendar: a gap holds through its last session's close."""
    if isinstance(x, Trade):
        return x.entry_time, x.exit_time
    assert isinstance(x, TradeGap)
    return (CAL.session_open(x.entry_session).tz_convert(NEW_YORK).to_pydatetime(),
            CAL.session_close(x.last_exit_session).tz_convert(NEW_YORK).to_pydatetime())


def _open_at(positions, t):
    return [x for x in positions if _span(x)[0] <= t < _span(x)[1]]


def _prior_close(d):
    return CAL.session_close(SESSIONS[SESSIONS.index(d) - 1]).tz_convert(NEW_YORK).to_pydatetime()


def _holds_fund_at_admission(y, d):
    """Whether `y` holds its fund when the order for `d`'s open is fixed: it enters at that open, or is still open at
    the prior close (a signal then is a repeat), whatever happens at `d`'s open."""
    if y.entry_session >= d:
        return y.entry_session == d
    if isinstance(y, TradeGap):
        return y.last_exit_session >= SESSIONS[SESSIONS.index(d) - 1]
    return y.exit_time > _prior_close(d)


def _holds_slot_at_admission(y, d):
    """Whether `y` uses a slot when orders for `d`'s open are fixed at the prior close: entries at that same open
    count, and so does anything open at the prior close except a trailing exit at `d`'s open, scheduled at that close.
    A stop gap at `d`'s open was not known then, so it still counts."""
    if y.entry_session == d:
        return True
    if y.entry_session > d:
        return False
    if isinstance(y, TradeGap):
        return y.last_exit_session >= d
    trailing_at_open = y.exit_reason == "trailing" and \
        y.exit_time == CAL.session_open(d).tz_convert(NEW_YORK).to_pydatetime()
    return y.exit_time > _prior_close(d) and not trailing_at_open


@FEW
@given(mk=markets())
def test_limits_one_open_trade_per_fund_in_both_runs_and_at_most_2_per_exposure_as_traded(variant, mk):
    assert {sym: EXPOSURE[sym] for sym in FUNDS} == GROUP and MAX_PER_EXPOSURE == 2
    _, every, capped = runs(mk, variant)
    for r in (every, capped):
        held = [*r.trades, *r.gaps, *r.open_at_end]
        for t in {_span(x)[0] for x in held}:
            now = _open_at(held, t)
            assert len({x.signal.symbol for x in now}) == len(now), f"a fund has two open trades at {t}"
        for x in held:  # also when orders are fixed, so a second entry that stops out at its own open is caught
            twice = [y for y in held if y is not x and y.signal.symbol == x.signal.symbol
                     and _holds_fund_at_admission(y, x.entry_session)]
            assert not twice, f"{x.signal.symbol} entered at {x.entry_session} while already held"
    held = [*capped.trades, *capped.gaps, *capped.open_at_end]
    for x in held:
        d, e = x.entry_session, GROUP[x.signal.symbol]
        using = [y for y in held if GROUP[y.signal.symbol] == e and _holds_slot_at_admission(y, d)]
        assert len(using) <= 2, f"{e} has {len(using)} positions when orders for {d} were fixed"
    event(f"as-traded positions: {min(len(held), 5)}")
