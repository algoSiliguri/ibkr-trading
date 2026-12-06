"""I3: conservation. Nothing is lost between input and report.

Each scheduled session is exactly one of skipped day or scanned. Each scanned direction-day is exactly one of
signal, gap or nothing, and "nothing" is checked against an independent reading of the rules. Each signal is
exactly one of trade, skipped signal or trade gap. Every input bar is either used or listed in `ignored`. Every
output time is timezone-aware America/New_York.

Protects PRODUCT.md: "Data is never fabricated, forward-filled or repaired silently. Gaps are reported." and
"Every eligible mechanical signal is recorded".
"""

import re
from collections import Counter, defaultdict
from dataclasses import fields, is_dataclass
from datetime import datetime

import pytest
from hypothesis import given, settings

from barstore.report import BAR, ET, _bar_starts, _schedule
from invariant_support import SPANS, VARIANTS, run, scenarios, variant_settings
from research.signals import FIRST_BREAKOUT, LAST_RETEST, OPENING_RANGE, SignalScan, find_signals


def oracle(bars, span, tolerance, as_of):
    """What the scan must report, read straight from the rules: each window slot becomes one letter
    (U unusable, B beyond the range, R beyond and near it, N usable and neither), then a pattern decides."""
    by = defaultdict(list)
    for b in bars:
        by[b.date.astimezone(ET)].append(b)

    def usable(t):
        got = by.get(t, [])
        if len(got) != 1:
            return None
        b = got[0]
        if None in (b.open, b.high, b.low, b.close) or b.high < max(b.open, b.close, b.low) \
                or b.low > min(b.open, b.close) or (as_of is not None and t + BAR > as_of):
            return None
        return b

    skipped, signals, gaps, unusable, slotted = {}, {}, {}, set(), set()
    for day, (open_, close) in _schedule(*span).items():
        starts = _bar_starts(open_, close)
        slotted.update(starts)
        unusable.update(t for t in starts if t in by and usable(t) is None)
        range_bars = [usable(t) for t in starts if t.time() in OPENING_RANGE]
        if None in range_bars:
            skipped[day] = "opening range"
            continue
        high, low = max(b.high for b in range_bars), min(b.low for b in range_bars)
        if high == low:
            skipped[day] = "zero range width"
            continue
        window = [t for t in starts if FIRST_BREAKOUT <= t.time() <= LAST_RETEST]
        for direction in ("long", "short"):
            letters = ""
            for t in window:
                b = usable(t)
                if b is None:
                    letters += "U"
                elif direction == "long":
                    letters += ("R" if b.low <= high + tolerance * (high - low) else "B") if b.close > high else "N"
                else:
                    letters += ("R" if b.high >= low - tolerance * (high - low) else "B") if b.close < low else "N"
            m = re.match(r"([UN]*)([BR])(B*)(.?)", letters)
            if not m:
                continue
            breakout = len(m[1])
            after = breakout + 1 + len(m[3])
            if m[4] == "R":
                signals[day, direction] = (window[breakout], window[after])
            elif m[4] == "U":
                gaps[day, direction] = (window[breakout], window[after])
    ignored = {t for t in unusable if t.time() <= LAST_RETEST} | {t for t in by if t not in slotted}
    return skipped, signals, gaps, ignored


def datetimes(obj):
    if isinstance(obj, datetime):
        yield obj
    elif is_dataclass(obj):
        for f in fields(obj):
            yield from datetimes(getattr(obj, f.name))
    elif isinstance(obj, (tuple, list)):
        for item in obj:
            yield from datetimes(item)


@pytest.mark.parametrize("vid", VARIANTS)
@given(sc=scenarios(with_as_of=True))
def test_every_session_signal_and_bar_is_accounted_for(vid, sc):
    tolerance, _ = variant_settings(vid)
    scan, trades = run(sc.bars, sc.span, vid, as_of=sc.as_of)
    skipped, signals, gaps, ignored = oracle(sc.bars, sc.span, tolerance, sc.as_of)
    scheduled = set(_schedule(*sc.span))

    # sessions: each is a skipped day or scanned, never both, never twice
    assert scan.sessions == len(scheduled)
    assert len(scan.skipped_days) == len({s.session for s in scan.skipped_days})
    kind = lambda reason: "opening range" if reason.startswith("opening range") else reason.split(" (")[0]
    assert {s.session: kind(s.reason) for s in scan.skipped_days} == skipped

    # direction-days: signal, gap or nothing, never two of them; nothing is what the rules say
    got_signals = {(s.session, s.direction): (s.breakout, s.retest) for s in scan.signals}
    got_gaps = {(g.session, g.direction): (g.breakout, g.missing) for g in scan.gaps}
    assert len(got_signals) == len(scan.signals) and len(got_gaps) == len(scan.gaps)
    assert got_signals == signals and got_gaps == gaps
    assert not got_signals.keys() & got_gaps.keys()
    assert not {k[0] for k in got_signals | got_gaps} & {s.session for s in scan.skipped_days}

    # signals: each is exactly one of trade, skipped signal, trade gap
    outcomes = [t.signal for t in trades.trades] + [s.signal for s in trades.skipped_signals] + \
        [g.signal for g in trades.gaps]
    assert Counter(map(repr, outcomes)) == Counter(map(repr, scan.signals))

    # bars: each unusable bar up to the cut-off, and each bar with no slot, is listed
    assert [t for t, _ in scan.ignored] == sorted({t for t, _ in scan.ignored})
    assert {t for t, _ in scan.ignored} == ignored
    assert all(why for _, why in scan.ignored)

    # every output time is aware America/New_York
    for t in datetimes((scan.signals, scan.gaps, scan.ignored, trades.trades, trades.gaps, trades.skipped_signals)):
        assert t.tzinfo == ET


@pytest.mark.parametrize("vid", VARIANTS)
@pytest.mark.parametrize("span", SPANS)
def test_a_span_with_no_bars_reports_every_session_as_skipped(vid, span):
    scan, trades = run([], span, vid)
    assert scan.sessions == len(_schedule(*span))
    assert sorted(s.session for s in scan.skipped_days) == sorted(_schedule(*span))
    assert not scan.signals and not scan.gaps and not trades.trades


def test_no_bars_and_no_span_is_an_empty_scan():
    assert find_signals([]) == SignalScan((), (), ())


@pytest.mark.parametrize("vid", VARIANTS)
@settings(max_examples=300)  # a gap in two sessions of one run is rare in the first examples
@given(sc=scenarios(repeat=True))
def test_each_session_reports_the_same_alone_as_in_a_run_of_sessions(vid, sc):
    """Sessions are independent: scanning a run of them reports exactly what scanning each one alone reports."""
    tolerance, _ = variant_settings(vid)
    whole = find_signals(sc.bars, tolerance=tolerance, span=sc.span)
    parts = [find_signals([b for b in sc.bars if b.date.astimezone(ET).date() == day], tolerance=tolerance,
                          span=(day, day)) for day in sorted(_schedule(*sc.span))]
    for field in ("signals", "gaps", "skipped_days"):
        assert sorted(getattr(whole, field), key=repr) == sorted((x for p in parts for x in getattr(p, field)), key=repr)
