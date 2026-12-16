"""I3 Conservation: every session, direction-day, signal and bar is accounted for exactly once, nothing silently lost.

PRODUCT.md "Research integrity": "Every eligible mechanical signal is recorded"; "Data is never fabricated,
forward-filled or repaired silently. Gaps are reported." AGENTS.md: timestamps stay timezone-aware,
America/New_York for sessions. So each scheduled session is skipped or scanned; each scanned direction-day is one
of signal, gap or nothing; each signal is one of trade, skipped signal or trade gap; every input bar with no NYSE
slot is listed; every time out is aware New York time.
"""

from collections import Counter
from datetime import date, datetime

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from barstore.report import ET, _schedule
from research.signals import FIRST_BREAKOUT, LAST_RETEST, OPENING_RANGE, find_signals
from research.trades import simulate_trades
from tests.invariants.bars import BAR, CENT, DAYS, VARIANTS, bar, costs, sessions, slots
from tests.invariants.bar_builder import defective_bar, rebuild

pytestmark = pytest.mark.parametrize("variant", VARIANTS, ids=lambda v: f"variant{v.id}")
STRATEGIES = {1, 2, 3, 4, 5}  # strategies this invariant covers; #2-#5: test_s2_invariants.py, test_s3_invariants.py, test_s4_invariants.py, test_s5_invariants.py


def _bad(b) -> bool:
    """The defects the generator injects: a missing price, or high below low."""
    return None in (b.open, b.high, b.low, b.close) or b.high < b.low


def _new_york(t: datetime) -> bool:
    return t.tzinfo is not None and t.utcoffset() == t.astimezone(ET).utcoffset() and getattr(t.tzinfo, "key", None) == ET.key


@given(s=sessions())
def test_every_session_direction_day_signal_and_bar_is_accounted_for(variant, s):
    day, bars = s
    scan = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    scheduled = set(_schedule(day, day))
    assert scan.sessions == len(scheduled)
    skipped = Counter(d.session for d in scan.skipped_days)
    assert all(n == 1 for n in skipped.values()) and set(skipped) <= scheduled

    # A session whose opening range lacks exactly one plain bar per slot must be reported as skipped.
    by_time = Counter(b.date.astimezone(ET) for b in bars)
    unusable = {b.date.astimezone(ET) for b in bars if _bad(b)} | {t for t, n in by_time.items() if n > 1}
    or_slots = slots(day)[:len(OPENING_RANGE)]
    if any(t not in by_time or t in unusable for t in or_slots):
        assert day in skipped
    else:  # all three bars usable: skipped exactly when the range has zero width
        or_bars = [b for b in bars if b.date.astimezone(ET) in or_slots]
        assert (day in skipped) == (max(b.high for b in or_bars) == min(b.low for b in or_bars))
    # Every doubled or bad bar up to the retest cut-off is listed as ignored, not silently used or dropped.
    # ... exactly once each, and nothing else is: a usable on-grid bar is never listed.
    expected = {t for t in unusable if t.time() <= LAST_RETEST and t in set(slots(day))}
    expected |= {b.date.astimezone(ET) for b in bars if b.date.astimezone(ET) not in set(slots(day))}
    assert Counter(t for t, _ in scan.ignored) == Counter(expected)

    per_day = Counter((x.session, x.direction) for x in [*scan.signals, *scan.gaps])
    assert all(n == 1 for n in per_day.values()), per_day  # one of signal, gap or nothing
    assert not any(d in skipped for d, _ in per_day)  # a skipped session has no direction-days

    # Every exclusion names its session and a reason.
    assert all(isinstance(x, tuple) for x in (scan.signals, scan.skipped_days, scan.gaps, scan.ignored))
    assert all(d.reason for d in scan.skipped_days) and all(g.session == day and g.reason for g in scan.gaps)

    run = simulate_trades(bars, scan.signals, costs(variant))
    assert all(x.reason for x in run.skipped_signals) and all(g.reason for g in run.gaps)
    outcomes = Counter([*(t.signal for t in run.trades), *(x.signal for x in run.skipped_signals),
                        *(g.signal for g in run.gaps)])
    assert outcomes == Counter(scan.signals)  # each signal exactly once
    event(f"signals: {min(len(scan.signals), 2)}")

    on_grid = set(slots(day))
    off_grid = {b.date.astimezone(ET) for b in bars if b.date.astimezone(ET) not in on_grid}
    assert {t for t, why in scan.ignored if why == "no NYSE slot"} == off_grid
    assert {t for t, _ in scan.ignored} <= {b.date.astimezone(ET) for b in bars}  # nothing ignored that wasn't given

    times = [t for t, _ in scan.ignored]
    times += [x for s in scan.signals for x in (s.breakout, s.retest)]
    times += [x for g in scan.gaps for x in (g.breakout, g.missing)]
    times += [x for t in run.trades for x in (t.entry_time, t.exit_time)] + [g.missing for g in run.gaps]
    assert all(_new_york(t) for t in times)


@given(s=sessions(defects=False), pick=st.integers(0, 200))
def test_a_bar_missing_during_a_pending_setup_turns_the_signal_into_a_reported_gap(variant, s, pick):
    """PRODUCT.md "Gaps: a missing bar during a pending setup ... excludes that direction-day ...; it is listed"."""
    day, bars = s
    for sig in find_signals(bars, tolerance=variant.tolerance, span=(day, day)).signals:
        pending = [t for t in slots(day) if sig.breakout < t <= sig.retest]
        t = pending[pick % len(pending)]
        holed = find_signals([b for b in bars if b.date != t], tolerance=variant.tolerance, span=(day, day))
        mine = [g for g in holed.gaps if g.direction == sig.direction]
        assert [(g.breakout, g.missing) for g in mine] == [(sig.breakout, t)]
        assert not [x for x in holed.signals if x.direction == sig.direction]


FIRST, LAST = DAYS  # Monday 2025-11-24 and Friday 2025-11-28
BETWEEN = (date(2025, 11, 25), date(2025, 11, 26))  # NYSE sessions with no bars here; 2025-11-27 is Thanksgiving


@given(first=sessions(day=FIRST), last=sessions(day=LAST))
def test_a_multi_day_span_keeps_every_day_and_reports_the_sessions_with_no_bars(variant, first, last):
    """Sessions are independent: scanning the span gives each day's own results, nothing lost or merged, and the
    sessions in between with no bars are counted and reported as skipped."""
    scan = find_signals(first[1] + last[1], tolerance=variant.tolerance, span=(FIRST, LAST))
    assert scan.sessions == 4  # 24, 25, 26 and 28 November 2025: a calendar fact, not computed here
    assert sorted(d.session for d in scan.skipped_days if d.session in BETWEEN) == list(BETWEEN)
    days = [find_signals(b, tolerance=variant.tolerance, span=(d, d)) for d, b in (first, last)]
    assert scan.signals == days[0].signals + days[1].signals
    assert scan.gaps == days[0].gaps + days[1].gaps
    assert [d for d in scan.skipped_days if d.session not in BETWEEN] == [*days[0].skipped_days, *days[1].skipped_days]
    assert scan.ignored == tuple(sorted(days[0].ignored + days[1].ignored))



@given(s=sessions(defects=False), pick=st.integers(0, 200), kind=st.sampled_from(["doubled", "bad"]))
def test_a_doubled_or_bad_bar_while_a_trade_is_open_turns_it_into_a_reported_gap(variant, s, pick, kind):
    """PRODUCT.md "Gaps: a missing bar during ... an open trade excludes that direction-day ...; it is listed." A
    doubled or inconsistent bar is unusable too: never silently resolved by picking one of the copies."""
    day, bars = s
    scan = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    for trade in simulate_trades(bars, scan.signals, costs(variant)).trades:
        open_slots = [t for t in slots(day) if trade.entry_time < t <= trade.exit_time]
        if not open_slots:
            continue  # exited on the entry bar itself
        t = open_slots[pick % len(open_slots)]
        b = next(x for x in bars if x.date == t)
        spoiled = rebuild(b) if kind == "doubled" else defective_bar(t, b.open, b.low - CENT, b.high, b.close)
        holed = [*bars, spoiled] if kind == "doubled" else [spoiled if x.date == t else x for x in bars]
        run = simulate_trades(holed, [trade.signal], costs(variant))
        assert run.trades == () and [g.missing for g in run.gaps] == [t]


@given(r=st.tuples(st.sampled_from(DAYS), st.integers(5_000, 20_000), st.integers(2, 500)))
def test_a_long_and_a_short_signal_on_one_day_each_get_exactly_one_outcome(variant, r):
    """Both directions are researched separately (PRODUCT.md "Strategy"), so one session can hold both signals."""
    day, low_cents, width = r
    low, high = low_cents * CENT, (low_cents + width) * CENT
    mid = (high + low) / 2
    times = slots(day)
    b = next(t for t in times if t.time() >= FIRST_BREAKOUT)

    def flat(t, p):
        return bar(t, p, p, p, p)
    plan = {b: flat(b, high + CENT), b + BAR: bar(b + BAR, high + CENT, high + CENT, high, high + CENT),  # long
            b + 2 * BAR: flat(b + 2 * BAR, mid),  # back inside: long direction over
            b + 3 * BAR: flat(b + 3 * BAR, low - CENT), b + 4 * BAR: bar(b + 4 * BAR, low - CENT, low, low - CENT, low - CENT)}
    bars = [bar(times[0], mid, high, mid, mid), bar(times[1], mid, mid, low, mid)]
    bars += [plan.get(t, flat(t, mid if t < b + 4 * BAR else low - CENT)) for t in times[2:]]
    scan = find_signals(bars, tolerance=variant.tolerance, span=(day, day))
    assert sorted(x.direction for x in scan.signals) == ["long", "short"]
    run = simulate_trades(bars, scan.signals, costs(variant))
    outcomes = Counter([*(t.signal for t in run.trades), *(x.signal for x in run.skipped_signals),
                        *(g.signal for g in run.gaps)])
    assert outcomes == Counter(scan.signals)
