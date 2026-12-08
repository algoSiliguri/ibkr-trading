"""Generated sessions for the invariant tests: random 5-minute paths with the defects real data has.

Prices sit on the cent grid as exact Decimals. A session can lose bars, repeat a slot, carry a bar with bad or
missing OHLC, or gain a bar off the NYSE grid. Nothing here knows the strategy's numbers: times come from the NYSE
calendar and `barstore.report`, rule settings from the variant registry.
"""

from datetime import UTC, date, timedelta
from zoneinfo import ZoneInfo

import exchange_calendars as xc
from decimal import Decimal

from hypothesis import strategies as st

from barstore.bars import Bar
from tests.invariants.bar_builder import defective_bar, make_bar, rebuild
from barstore.report import BAR
from research.trades import load_costs
from research.variants import load_registry

CENT = Decimal("0.01")
DAYS = (date(2025, 11, 24), date(2025, 11, 28))  # a full session and an early close (13:00)
WEEKEND = {date(2025, 11, 24): date(2025, 11, 23), date(2025, 11, 28): date(2025, 11, 29)}  # next to each, no session


def variants_for(strategy: int):
    return sorted((v for v in load_registry().values() if v.strategy == strategy), key=lambda v: v.id)


VARIANTS = variants_for(1)  # the strategy #1 variants: the intraday property tests below run on these


def costs(variant):
    return load_costs(variant.id)


NEW_YORK = ZoneInfo("America/New_York")
_NYSE = xc.get_calendar("XNYS")


def slots(day: date):
    """Every 5-minute bar start of the NYSE session on `day`, New York time, built here from the exchange calendar
    rather than with the helpers the code under test uses, so a shared off-by-one can't hide."""
    open_, close = (_NYSE.session_open(day).tz_convert(NEW_YORK).to_pydatetime(),
                    _NYSE.session_close(day).tz_convert(NEW_YORK).to_pydatetime())
    out = [open_]
    while out[-1] + BAR < close:
        out.append(out[-1] + BAR)
    return out


def bar(t, o, h, low, c) -> Bar:
    return make_bar(t, o, h, low, c)


@st.composite
def ohlc_path(draw, n: int, start_cents: int):
    """`n` consistent (open, high, low, close) in cents: a drifting random walk at a drawn volatility, so breakouts,
    retests, stops, targets and time exits all happen; a few wide bars reach both stop and target (ambiguous)."""
    vol = draw(st.sampled_from([3, 15, 60]))
    drift = draw(st.integers(-vol // 3, vol // 3))
    wide = set(draw(st.lists(st.integers(0, n - 1), max_size=8)))
    flat_from = draw(st.one_of(st.none(), st.integers(0, n - 1)))  # the market goes quiet: time exits happen
    price = start_cents
    out = []
    for i in range(n):
        if flat_from is not None and i >= flat_from:
            out.append((price, price, price, price))
            continue
        o = max(price + draw(st.integers(-vol // 3, vol // 3)), 500)
        c = max(o + drift + draw(st.integers(-vol, vol)), 500)
        wick = 20 * vol if i in wide else vol
        h = max(o, c) + draw(st.integers(0, wick))
        low = max(min(o, c) - draw(st.integers(0, wick)), 1)
        out.append((o, h, low, c))
        price = c
    return out


@st.composite
def sessions(draw, defects: bool = True, day: date | None = None):
    """(day, bars) for one NYSE session; with `defects`, some slots are missing, doubled, bad or off-grid, and the
    timestamps may come in UTC (as the Parquet store loads them) instead of New York time."""
    day = draw(st.sampled_from(DAYS)) if day is None else day
    times = slots(day)
    path = draw(ohlc_path(len(times), draw(st.integers(5_000, 20_000))))
    bars = [bar(t, *(Decimal(p) * CENT for p in ohlc)) for t, ohlc in zip(times, path)]
    if not defects:
        return day, bars
    idx = st.integers(0, len(bars) - 1)
    missing = set(draw(st.lists(idx, max_size=3)))
    doubled = set(draw(st.lists(idx, max_size=2)))
    bad = set(draw(st.lists(idx, max_size=2)))
    out = []
    for i, b in enumerate(bars):
        if i in missing:
            continue
        if i in bad:
            b = draw(st.sampled_from([
                defective_bar(b.date, b.open, b.low - CENT, b.high, b.close),  # high below low
                defective_bar(b.date, None, b.high, b.low, b.close),  # IBKR sent no open
            ]))
        out.append(b)
        if i in doubled:
            out.append(rebuild(b))  # the slot twice, as a separate record
    if draw(st.booleans()) and draw(st.booleans()):  # a bar with no NYSE slot: between bar starts, or on a weekend
        slot = times[draw(idx)]
        t = draw(st.sampled_from([slot + timedelta(minutes=2), slot.replace(year=WEEKEND[day].year,
                                  month=WEEKEND[day].month, day=WEEKEND[day].day)]))
        out.append(bar(t, Decimal(100), Decimal(100), Decimal(100), Decimal(100)))
    if draw(st.booleans()):
        out = [rebuild(b, date=b.date.astimezone(UTC)) for b in out]  # the store's UTC form
    return day, out


def reflect(bars: list[Bar], k: Decimal) -> list[Bar]:
    """Each price p becomes k - p, high and low swap: a long market becomes the matching short one."""
    def m(p):
        return None if p is None else k - p
    return [rebuild(b, open=m(b.open), high=m(b.low), low=m(b.high), close=m(b.close), average=m(b.average))
            for b in bars]


def before(bars: list[Bar], t) -> list[Bar]:
    return [b for b in bars if b.date < t]


__all__ = ["BAR", "CENT", "VARIANTS", "variants_for", "bar", "before", "costs", "reflect", "sessions", "slots"]
