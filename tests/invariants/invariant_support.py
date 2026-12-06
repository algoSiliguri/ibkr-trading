"""Shared bar generator, variant settings and run helpers for the invariant tests.

Times come from the code's own constants and the NYSE schedule; settings come from the variant registry.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from decimal import Decimal

from hypothesis import strategies as st

from barstore.bars import Bar
from barstore.report import BAR, ET, _bar_starts, _schedule
from research.signals import FIRST_BREAKOUT, find_signals
from research.trades import load_costs, simulate_trades
from research.variants import get_variant, load_registry

CENT = Decimal(1) / 100  # the price grid of generated bars
EPS = CENT / 10  # smaller than any price step: "one tick past" an exact boundary
VARIANTS = sorted(load_registry())
# Full days, an early close (28th), a holiday (27th) between two sessions.
SPANS = [(date(2025, 11, 24), date(2025, 11, 24)), (date(2025, 11, 28), date(2025, 11, 28)),
         (date(2025, 11, 24), date(2025, 11, 25)), (date(2025, 11, 26), date(2025, 11, 28))]
HOLIDAY = date(2025, 11, 27)


def variant_settings(vid: int):
    return get_variant(vid).tolerance, load_costs(vid)


def at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=ET)


def make_bar(start: datetime, o, h, l, c, utc: bool = False) -> Bar:
    when = start.astimezone(timezone.utc) if utc else start
    return Bar(when, o, h, l, c, Decimal(100), None, 1)


@dataclass(frozen=True)
class Scenario:
    bars: list[Bar]
    span: tuple[date, date]
    slots: list[datetime]  # every scheduled bar start in the span
    as_of: datetime | None


def slots_of(span) -> list[datetime]:
    return [t for _, (o, c) in sorted(_schedule(*span).items()) for t in _bar_starts(o, c)]


def first_day_start(start, slots):
    return next(t for t in slots if t.date() == start.date())


# Mostly clean bars; some missing, duplicated, with a missing price, or with high/low not bounding the bar.
_KINDS = ["ok"] * 46 + ["missing", "dup", "none", "bad"]


@st.composite
def scenarios(draw, with_as_of: bool = False, wild: bool = False, repeat: bool = False) -> Scenario:
    """`wild`: long wicks after the opening range, so bars often reach both stop and target.
    `repeat`: every session is the first one again, so a problem in one session is in all of them."""
    span = draw(st.sampled_from(SPANS))
    slots = slots_of(span)
    utc = draw(st.booleans())
    base = draw(st.integers(5000, 15000))
    one = st.tuples(st.sampled_from(_KINDS), st.integers(-60, 60), st.integers(0, 600), st.integers(0, 600))
    draws = draw(st.lists(one, min_size=len(slots), max_size=len(slots)))
    if repeat:  # every session looks like the first
        first_day = [t for t in slots if t.date() == slots[0].date()]
        draws = [draws[i] for t in slots for i in [[u for u in slots if u.date() == t.date()].index(t)]
                 if i < len(first_day)]
    px = lambda x: x * CENT
    bars, price = [], base
    for start, (kind, step, up, down) in zip(slots, draws):
        if repeat and start == first_day_start(start, slots):
            price = base
        o, c = price, price + step
        price = c
        if not (wild and start.time() >= FIRST_BREAKOUT):
            up, down = up % 41, down % 41
        h, l = max(o, c) + up, min(o, c) - down
        if kind == "missing":
            continue
        if kind == "none":
            bars.append(make_bar(start, px(o), None, px(l), px(c), utc))
            continue
        if kind == "bad":
            h = min(o, c) - 1  # high below the open or close
        bars.append(make_bar(start, px(o), px(h), px(l), px(c), utc))
        if kind == "dup":
            bars.append(make_bar(start, px(o + 1), px(h + 2), px(l), px(c), utc))
    # Bars with no NYSE slot: off the grid, at the close, on a holiday.
    for extra in draw(st.lists(st.sampled_from(["off-grid", "at-close", "holiday"]), max_size=2, unique=True)):
        day = draw(st.sampled_from(sorted(_schedule(*span))))
        o_, c_ = _schedule(*span)[day]
        start = {"off-grid": o_ + BAR / 2, "at-close": c_, "holiday": at(HOLIDAY, o_.astimezone(ET).time())}[extra]
        if extra == "holiday" and not span[0] < HOLIDAY < span[1]:
            continue
        bars.append(make_bar(start.astimezone(ET), px(base), px(base + 5), px(base - 5), px(base), utc))
    as_of = draw(st.sampled_from(slots)) if with_as_of and draw(st.booleans()) else None
    return Scenario(bars, span, slots, as_of)


def run(sc_bars, span, vid, as_of=None, ambiguous_as_target=False, costs=None):
    """Scan, then trade, with the variant's settings. Returns (scan, trade run)."""
    tolerance, variant_costs = variant_settings(vid)
    scan = find_signals(sc_bars, as_of=as_of, tolerance=tolerance, span=span)
    trades = simulate_trades(sc_bars, scan.signals, costs or variant_costs, as_of=as_of,
                             ambiguous_as_target=ambiguous_as_target)
    return scan, trades
