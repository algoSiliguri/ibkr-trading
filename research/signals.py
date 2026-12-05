"""Opening range, breakout and retest per session (baseline rules, variant #1 in PRODUCT.md).

Pure function over bars. Bars are read, never filled, dropped or changed; every session
that cannot be scanned and every direction-day lost to a gap is returned, not hidden.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from barstore.bars import Bar
from barstore.report import ET, _bar_starts, _schedule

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


def _usable(slot: list[Bar]) -> Bar | None:
    """The one bar in a slot, or None if it is missing, duplicated or has no OHLC value."""
    if len(slot) != 1:
        return None
    b = slot[0]
    return None if None in (b.open, b.high, b.low, b.close) else b


def _why_unusable(slot: list[Bar]) -> str:
    if not slot:
        return "missing bar"
    if len(slot) > 1:
        return f"{len(slot)} bars for one slot"
    return "bar with no OHLC value"


def find_signals(bars: list[Bar]) -> SignalScan:
    """Every signal, skipped day and gap for the NYSE sessions spanned by `bars`."""
    if not bars:
        return SignalScan((), (), ())
    by_start: dict[datetime, list[Bar]] = {}
    for b in bars:
        by_start.setdefault(b.date.astimezone(ET), []).append(b)
    days = sorted({t.date() for t in by_start})
    signals, skipped, gaps = [], [], []
    schedule = _schedule(days[0], days[-1])
    for day, (open_, close) in sorted(schedule.items()):
        slots = [(t, by_start.get(t, [])) for t in _bar_starts(open_, close)]
        s, sk, g = _scan_session(day, slots)
        signals += s
        skipped += sk
        gaps += g
    return SignalScan(tuple(signals), tuple(skipped), tuple(gaps), len(schedule))


def _scan_session(day: date, slots: list[tuple[datetime, list[Bar]]]):
    by_time = {t.time(): (t, slot) for t, slot in slots}
    or_bars = []
    for hhmm in OPENING_RANGE:
        t, slot = by_time.get(hhmm, (datetime.combine(day, hhmm, ET), []))
        b = _usable(slot)
        if b is None:
            return [], [SkippedDay(day, f"opening range {_why_unusable(slot)} at {t:%H:%M}")], []
        or_bars.append(b)
    rng = OpeningRange(max(b.high for b in or_bars), min(b.low for b in or_bars))
    if rng.width == 0:
        return [], [SkippedDay(day, f"zero range width (high = low = {rng.high})")], []
    window = [(t, slot) for t, slot in slots if FIRST_BREAKOUT <= t.time() <= LAST_RETEST]
    signals, gaps = [], []
    for direction in ("long", "short"):
        out = _scan_direction(day, direction, rng, window)
        (signals if isinstance(out, Signal) else gaps).extend([out] if out else [])
    return signals, [], gaps


def _scan_direction(day, direction, rng: OpeningRange, window) -> Signal | Gap | None:
    tol = TOLERANCE * rng.width
    long = direction == "long"
    beyond = (lambda c: c > rng.high) if long else (lambda c: c < rng.low)
    near = (lambda b: b.low <= rng.high + tol) if long else (lambda b: b.high >= rng.low - tol)
    breakout = None
    for t, slot in window:
        b = _usable(slot)
        if breakout is None:
            if b is not None and beyond(b.close):
                breakout = t
            continue
        if b is None:
            return Gap(day, direction, breakout, t, _why_unusable(slot))
        if not beyond(b.close):
            return None  # failed breakout: a close back inside the range ends this direction
        if near(b):
            return Signal(day, direction, rng, breakout, t)
    return None
