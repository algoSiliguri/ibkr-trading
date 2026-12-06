"""Opening range, breakout and retest per session (baseline rules, variant #1 in PRODUCT.md).

Pure function over bars. Bars are read, never filled, dropped or changed; every session
that cannot be scanned and every direction-day lost to a gap is returned, not hidden.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from barstore.bars import Bar
from barstore.report import BAR, ET, _bad_ohlc, _bar_starts, _schedule

OPENING_RANGE = (time(9, 30), time(9, 35), time(9, 40))
FIRST_BREAKOUT = time(9, 45)
LAST_RETEST = time(11, 25)  # the bar closing at 11:30 (entry cut-off)
TOLERANCE = Decimal("0.10")  # of range width; fixed, not tuned


@dataclass(frozen=True)
class OpeningRange:
    high: Decimal
    low: Decimal

    @property
    def width(self) -> Decimal:
        return self.high - self.low


@dataclass(frozen=True)
class Signal:
    session: date
    direction: str  # "long" | "short"
    opening_range: OpeningRange
    breakout: datetime  # bar start, ET
    retest: datetime  # bar start, ET


@dataclass(frozen=True)
class SkippedDay:
    session: date
    reason: str


@dataclass(frozen=True)
class Gap:
    """A direction-day excluded because a bar was missing during a pending setup."""
    session: date
    direction: str
    breakout: datetime
    missing: datetime  # start of the missing bar, ET
    reason: str


@dataclass(frozen=True)
class SignalScan:
    signals: tuple[Signal, ...]
    skipped_days: tuple[SkippedDay, ...]
    gaps: tuple[Gap, ...]
    sessions: int = 0  # NYSE sessions scanned
    # Input bars not used: unusable ones from 09:30 to the cut-off, and any with no NYSE slot. (bar start ET, why)
    ignored: tuple[tuple[datetime, str], ...] = ()


def _why_unusable(slot: list[Bar], start: datetime, as_of: datetime | None) -> str | None:
    """None if the slot holds exactly one complete, consistent bar; otherwise why not."""
    if not slot:
        return "missing bar"
    if len(slot) > 1:
        return f"{len(slot)} bars for one slot"
    if None in (slot[0].open, slot[0].high, slot[0].low, slot[0].close):
        return "bar with no OHLC value"
    if _bad_ohlc(slot[0]):
        return "bar with inconsistent OHLC"
    if as_of is not None and start + BAR > as_of:
        return "bar still forming when stored"
    return None


def find_signals(bars: list[Bar], as_of: datetime | None = None, tolerance: Decimal = TOLERANCE,
                 span: tuple[date, date] | None = None) -> SignalScan:
    """Every signal, skipped day and gap for the NYSE sessions spanned by `bars`.

    `as_of` (aware): when the bars were stored; a bar that had not ended by then is unusable.
    `span` (first, last date): sessions to cover; default is the first to last date of `bars`, so sessions missing
    outside that are not reported.
    """
    if not bars and span is None:
        return SignalScan((), (), ())
    by_start: dict[datetime, list[Bar]] = {}
    for b in bars:
        by_start.setdefault(b.date.astimezone(ET), []).append(b)
    days = sorted({t.date() for t in by_start})
    signals, skipped, gaps, ignored = [], [], [], []
    schedule = _schedule(*(span or (days[0], days[-1])))
    slotted = set()
    for day, (open_, close) in sorted(schedule.items()):
        slots = [(t, by_start.get(t, [])) for t in _bar_starts(open_, close)]
        slotted.update(t for t, _ in slots)
        slots = [(t, slot, _why_unusable(slot, t, as_of)) for t, slot in slots]
        ignored += [(t, why) for t, slot, why in slots if slot and why and t.time() <= LAST_RETEST]
        s, sk, g = _scan_session(day, slots, tolerance)
        signals += s
        skipped += sk
        gaps += g
    ignored += [(t, "no NYSE slot") for t in by_start if t not in slotted]
    return SignalScan(tuple(signals), tuple(skipped), tuple(gaps), len(schedule), tuple(sorted(ignored)))


def _scan_session(day: date, slots: list[tuple[datetime, list[Bar]]], tolerance: Decimal = TOLERANCE):
    by_time = {t.time(): (slot, why) for t, slot, why in slots}
    or_bars = []
    for hhmm in OPENING_RANGE:
        slot, why = by_time[hhmm]
        if why:
            return [], [SkippedDay(day, f"opening range {why} at {hhmm:%H:%M}")], []
        or_bars.append(slot[0])
    rng = OpeningRange(max(b.high for b in or_bars), min(b.low for b in or_bars))
    if rng.width == 0:
        return [], [SkippedDay(day, f"zero range width (high = low = {rng.high})")], []
    window = [(t, slot, why) for t, slot, why in slots if FIRST_BREAKOUT <= t.time() <= LAST_RETEST]
    signals, gaps = [], []
    for direction in ("long", "short"):
        out = _scan_direction(day, direction, rng, window, tolerance)
        (signals if isinstance(out, Signal) else gaps).extend([out] if out else [])
    return signals, [], gaps


def _scan_direction(day, direction, rng: OpeningRange, window, tolerance: Decimal = TOLERANCE) -> Signal | Gap | None:
    tol = tolerance * rng.width
    long = direction == "long"
    beyond = (lambda c: c > rng.high) if long else (lambda c: c < rng.low)
    near = (lambda b: b.low <= rng.high + tol) if long else (lambda b: b.high >= rng.low - tol)
    breakout = None
    for t, slot, why in window:
        b = None if why else slot[0]
        if breakout is None:
            if b is not None and beyond(b.close):
                breakout = t
            continue
        if b is None:
            return Gap(day, direction, breakout, t, why)
        if not beyond(b.close):
            return None  # failed breakout: a close back inside the range ends this direction
        if near(b):
            return Signal(day, direction, rng, breakout, t)
    return None
