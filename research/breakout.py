"""Strategy #3, the daily multi-week trend breakout (variant #1).

Dividend-adjusted bars drive the trend and channel tests. Actual bars drive liquidity, sizing, stops and fills.
The ATR is the mean of the last 14 true ranges, as in the daily pullback strategy.
"""

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from fractions import Fraction
from itertools import groupby
from typing import Callable, Mapping, Sequence

from barstore.bars import Bar
from barstore.report import ET, _bad_ohlc
from research.pullback import Calendar, ExcludedDay, _by_day, calendar_for
from research.trades import Costs

TREND_DAYS = 200
ENTRY_DAYS = 20
EXIT_DAYS = 10
DOLLAR_VOLUME_DAYS = 20
ATR_DAYS = 14
MIN_PRICE = Decimal(10)
MIN_DOLLAR_VOLUME = Decimal(50_000_000)
MAX_NEW_PER_DAY = 2
MAX_OPEN = 6


@dataclass(frozen=True)
class Signal:
    symbol: str
    session: date
    close: Decimal  # actual close
    atr: Decimal  # actual ATR
    stop: Decimal
    shares: int
    strength: Fraction  # breakout distance on the actual price scale / actual ATR


@dataclass(frozen=True)
class Scan:
    signals: tuple[Signal, ...]
    excluded: tuple[ExcludedDay, ...]
    ignored: tuple[tuple[str, date, str], ...]
    member_days: int


@dataclass(frozen=True)
class SkippedSignal:
    signal: Signal
    reason: str


@dataclass(frozen=True)
class Position:
    signal: Signal
    entry_time: datetime
    entry_price: Decimal  # actual open plus slippage
    risk: Decimal  # actual open minus stop, per share

    @property
    def entry_session(self) -> date:
        return self.entry_time.date()

    @property
    def shares(self) -> int:
        return self.signal.shares

    @property
    def stop(self) -> Decimal:
        return self.signal.stop

    @property
    def risk_dollars(self) -> Decimal:
        return self.shares * self.risk


@dataclass(frozen=True)
class Trade(Position):
    exit_time: datetime
    exit_price: Decimal
    exit_reason: str
    commission: Decimal  # both sides

    @property
    def exit_session(self) -> date:
        return self.exit_time.date()

    @property
    def net_pnl(self) -> Decimal:
        return (self.exit_price - self.entry_price) * self.shares - self.commission

    @property
    def net_r(self) -> Decimal:
        return self.net_pnl / self.risk_dollars


@dataclass(frozen=True)
class TradeGap(Position):
    missing: date
    reason: str
    flat_by: datetime | None = None  # latest possible exit time, when established by usable data


@dataclass(frozen=True)
class OpenTrade(Position):
    as_of: date
    exit_pending: bool = False  # Donchian exit signalled at the final close


@dataclass(frozen=True)
class TradeRun:
    trades: tuple[Trade, ...]
    skipped_signals: tuple[SkippedSignal, ...]
    gaps: tuple[TradeGap, ...]
    open_trades: tuple[OpenTrade, ...]


@dataclass(frozen=True)
class AsTraded:
    trades: tuple[Trade, ...]
    gaps: tuple[TradeGap, ...]
    open_trades: tuple[OpenTrade, ...]
    skipped: tuple[tuple[Trade | TradeGap | OpenTrade, str], ...]


def _positive(price: Decimal | None) -> bool:
    return price is not None and price.is_finite() and price > 0


def _usable_prices(bar: Bar) -> bool:
    return all(map(_positive, (bar.open, bar.high, bar.low, bar.close))) and not _bad_ohlc(bar)


def _bar_problem(bars: list[Bar]) -> str | None:
    if len(bars) != 1:
        return "duplicate bars"
    b = bars[0]
    if not _usable_prices(b) or b.volume is None or not b.volume.is_finite() or b.volume < 0:
        return "bad or missing price or volume"
    return None


class _DailyBars:
    def __init__(self, bars: Sequence[Bar]):
        self.by_day = _by_day(bars)
        self.problems = {d: why for d, group in self.by_day.items() if (why := _bar_problem(group))}

    def problem(self, day: date) -> str | None:
        return self.problems.get(day) if day in self.by_day else "no bar"

    def get(self, day: date) -> Bar | None:
        return None if self.problem(day) else self.by_day[day][0]

    def priced_bar(self, day: date) -> Bar | None:
        """The unique bar with consistent OHLC, regardless of volume."""
        group = self.by_day.get(day, ())
        return group[0] if len(group) == 1 and _usable_prices(group[0]) else None

    def stop_low(self, day: date) -> Decimal | None:
        """A low that can establish a stop touch even if other fields are missing."""
        group = self.by_day.get(day, ())
        if len(group) != 1:
            return None
        bar = group[0]
        prices = [p for p in (bar.open, bar.high, bar.close) if p is not None]
        if not _positive(bar.low) or any(not _positive(p) or p < bar.low for p in prices):
            return None
        if bar.high is not None and any(p > bar.high for p in prices):
            return None
        return bar.low

    def opening(self, day: date) -> tuple[Decimal | None, str | None]:
        """The price available when allocating positions at the session's open."""
        group = self.by_day.get(day, ())
        if not group:
            return None, "no bar"
        if len(group) > 1:
            return None, "duplicate bars"
        opening = group[0].open
        if not _positive(opening):
            return None, "no usable open"
        return opening, None

    def fill_opening(self, day: date) -> tuple[Decimal | None, str | None]:
        opening, why = self.opening(day)
        if opening is None:
            return None, why
        bar = self.by_day[day][0]
        # A missing later price does not invalidate an open, but a contradictory range does.
        if ((bar.low is not None and bar.low.is_finite() and opening < bar.low)
                or (bar.high is not None and bar.high.is_finite() and opening > bar.high)):
            return None, "open outside the reported range"
        return opening, None


def _make_signal(symbol: str, day: date, bars: Sequence[Bar], adjusted_close: Decimal,
                 channel_high: Decimal, costs: Costs) -> Signal | None:
    current = bars[-1].close
    ranges = (max(b.high - b.low, abs(b.high - prev.close), abs(b.low - prev.close))
              for prev, b in zip(bars, bars[1:]))
    total = sum(ranges, Decimal(0))
    if total == 0:
        return None
    atr = total / ATR_DAYS
    risk = 2 * total / ATR_DAYS
    shares = (Fraction(costs.risk_per_trade) * ATR_DAYS) // (2 * Fraction(total))
    # Convert the adjusted distance to actual dollars using T's close. A later dividend can rescale both
    # adjusted prices, but cannot change the historical entry ranking.
    distance = Fraction(adjusted_close - channel_high) * Fraction(current) / Fraction(adjusted_close)
    strength = distance * ATR_DAYS / Fraction(total)
    return Signal(symbol, day, current, atr, current - risk, shares, strength)


def find_signals(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                 is_member: Callable[[str, date], bool], costs: Costs,
                 span: tuple[date, date] | None = None) -> Scan:
    """Scan each point-in-time member-day in the inclusive span, using only data through that close."""
    cal = calendar_for(actual, adjusted, extra=span or ())
    sessions = set(cal.days)
    signals, excluded, ignored = [], [], []
    member_days = 0
    series = {s: (_DailyBars(actual.get(s, ())), _DailyBars(adjusted.get(s, ())))
              for s in sorted(set(actual) | set(adjusted))}
    last = span[1] if span else max((d for pair in series.values() for bars in pair
                                    for d in bars.by_day if d in sessions), default=date.min)
    for symbol, (a, j) in series.items():
        for name, bars in (("actual", a), ("adjusted", j)):
            for d in sorted(bars.by_day):
                if d not in sessions:
                    ignored.append((symbol, d, f"no NYSE session ({name})"))
                elif why := bars.problems.get(d):
                    ignored.append((symbol, d, f"{name} bar rejected: {why}"))
        actual_days, adjusted_days = [], []
        close_sum, dollar_sum = [Decimal(0)], [Decimal(0)]
        actual_gaps, adjusted_gaps = [], []
        # A missing bar contributes nothing to the prefix totals. A window containing it cannot use those totals.
        for i, d in enumerate(cal.days):
            if d > last:
                break
            ab, jb = a.get(d), j.get(d)
            actual_days.append(ab)
            adjusted_days.append(jb)
            close_sum.append(close_sum[-1] + (jb.close if jb else 0))
            dollar_sum.append(dollar_sum[-1] + (ab.close * ab.volume if ab else 0))
            if ab is None:
                actual_gaps.append(i)
            if jb is None:
                adjusted_gaps.append(i)
            if (span and d < span[0]) or not is_member(symbol, d):
                continue
            member_days += 1
            start = i + 1 - TREND_DAYS
            if start < 0:
                excluded.append(ExcludedDay(symbol, d, f"insufficient history: {TREND_DAYS} sessions needed"))
                continue
            actual_start = i + 1 - max(DOLLAR_VOLUME_DAYS, ATR_DAYS + 1)
            if ((actual_gaps and actual_gaps[-1] >= actual_start)
                    or (adjusted_gaps and adjusted_gaps[-1] >= start)):
                details = [f"{name} {cal.days[k]}: {bars.problem(cal.days[k])}"
                           for name, bars, gaps, lo in (("actual", a, actual_gaps, actual_start),
                                                        ("adjusted", j, adjusted_gaps, start))
                           for k in gaps[bisect_left(gaps, lo):]]
                excluded.append(ExcludedDay(symbol, d, f"missing or unusable bars ({', '.join(details)})"))
                continue
            if ab.close < MIN_PRICE:
                continue
            dollars = dollar_sum[i + 1] - dollar_sum[i + 1 - DOLLAR_VOLUME_DAYS]
            if dollars < MIN_DOLLAR_VOLUME * DOLLAR_VOLUME_DAYS:
                continue
            if jb.close * TREND_DAYS <= close_sum[i + 1] - close_sum[start]:
                continue
            channel_high = max(b.high for b in adjusted_days[i - ENTRY_DAYS:i])
            if jb.close <= channel_high:
                continue
            signal = _make_signal(symbol, d, actual_days[i - ATR_DAYS:i + 1], jb.close, channel_high, costs)
            if signal is None:
                excluded.append(ExcludedDay(symbol, d, "zero ATR: the last 14 sessions have no range"))
            else:
                signals.append(signal)
    return Scan(tuple(signals), tuple(excluded), tuple(ignored), member_days)


def simulate_trades(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                    signals: Sequence[Signal], costs: Costs, *, end: date | None = None) -> TradeRun:
    """Simulate each signal independently through `end` (inclusive), defaulting to the last supplied NYSE session."""
    if not signals:
        return TradeRun((), (), (), ())
    extra = [s.session for s in signals]
    if end is not None:
        extra.append(end)
    cal = calendar_for(actual, adjusted, extra=extra)
    symbols = {s.symbol for s in signals}
    series = {s: (_DailyBars(actual.get(s, ())), _DailyBars(adjusted.get(s, ()))) for s in symbols}
    if end is None:
        days = {b.date.astimezone(ET).date()
                for bank in (actual, adjusted) for bars in bank.values() for b in bars}
        end = max((d for d in cal.days if d in days), default=date.min)
    trades, skipped, gaps, open_trades = [], [], [], []
    for signal in signals:
        a, j = series[signal.symbol]
        result = _simulate_trade(cal, a, j, signal, costs, end)
        {Trade: trades, SkippedSignal: skipped, TradeGap: gaps, OpenTrade: open_trades}[type(result)].append(result)
    return TradeRun(tuple(trades), tuple(skipped), tuple(gaps), tuple(open_trades))


def _simulate_trade(cal: Calendar, actual: _DailyBars, adjusted: _DailyBars,
                    signal: Signal, costs: Costs, end: date) -> Trade | SkippedSignal | TradeGap | OpenTrade:
    index = cal.index(signal.session)
    if index is None or index + 1 == len(cal.days):
        return SkippedSignal(signal, "no NYSE entry session after the signal")
    entry = index + 1
    day = cal.days[entry]
    if day > end:
        return SkippedSignal(signal, f"entry bar {day}: beyond the evaluation window")
    opening, why = actual.opening(day)
    if why:
        return SkippedSignal(signal, f"entry bar {day}: {why}")
    if opening <= signal.stop:
        return SkippedSignal(signal, f"entry open {opening} on {day} is at or below the stop {signal.stop}")
    if signal.shares < 1:
        return SkippedSignal(signal, f"sizing gives {signal.shares} shares")
    slip = costs.slippage_per_share
    position = (signal, cal.open(entry), opening + slip, opening - signal.stop)
    gap = None

    def finish(when, price, reason):
        if gap is not None:
            return TradeGap(*position, *gap, flat_by=when)
        return Trade(*position, when, price - slip, reason, 2 * costs.commission(signal.shares))

    as_of = day
    exit_pending = False
    for i in range(entry, len(cal.days)):
        day = cal.days[i]
        if day > end:
            break
        as_of = day
        o, why = actual.fill_opening(day)
        if exit_pending:
            if o is not None:
                return finish(cal.open(i), o, "donchian")
            gap = gap or (day, f"Donchian exit open: {why}")
            # The adjusted open confirms trading occurred. The actual fill price remains unknown.
            adjusted_open, _ = adjusted.fill_opening(day)
            if adjusted_open is not None:
                return TradeGap(*position, *gap, flat_by=cal.open(i))
            continue  # Keep the exit pending until either series confirms an open.
        if o is not None and o <= signal.stop:
            return finish(cal.open(i), o, "stop")

        # A gap invalidates the outcome. Keep checking usable prices for the latest time by which
        # any position that survived the gap would have exited.
        ab, jb = actual.get(day), adjusted.get(day)
        if gap is None:
            if ab is None:
                gap = (day, f"actual bar: {why or actual.problem(day)}")
            elif jb is None:
                gap = (day, f"adjusted bar: {adjusted.problem(day)}")
        low = ab.low if ab is not None else actual.stop_low(day)
        if low is not None and low <= signal.stop:
            return finish(cal.close(i), signal.stop, "stop")

        if jb is None:
            # The gap has been recorded. Consistent adjusted prices can still prove an exit without volume.
            jb = adjusted.priced_bar(day)
            if jb is None:
                continue
        if i < EXIT_DAYS:
            gap = gap or (day, f"insufficient history for the {EXIT_DAYS}-session exit lookback")
            continue
        lows = []
        for previous in cal.days[i - EXIT_DAYS:i]:
            bar = adjusted.get(previous)
            if bar is None:
                gap = gap or (previous, f"adjusted exit lookback: {adjusted.problem(previous)}")
                bar = adjusted.priced_bar(previous)
                if bar is None:
                    break
            lows.append(bar.low)
        else:
            exit_pending = jb.close < min(lows)
    if gap is not None:
        return TradeGap(*position, *gap)
    return OpenTrade(*position, as_of, exit_pending=exit_pending)


def as_traded(trades: Sequence[Trade], gaps: Sequence[TradeGap] = (),
              open_trades: Sequence[OpenTrade] = ()) -> AsTraded:
    """Apply position limits to all entered outcomes from one simulation window.

    A gap holds its slot until usable data establishes that the position must be flat. Exits at a session's open
    free slots for that session's entries.
    """
    candidates = sorted([*trades, *gaps, *open_trades],
                        key=lambda p: (p.entry_time, -p.signal.strength, p.signal.symbol))
    taken = {Trade: [], TradeGap: [], OpenTrade: []}
    active_until: list[datetime | None] = []
    skipped = []
    for opening, entries in groupby(candidates, key=lambda p: p.entry_time):
        active_until = [until for until in active_until if until is None or until > opening]
        new = 0
        for position in entries:
            if new >= MAX_NEW_PER_DAY:
                skipped.append((position, f"as-traded: {MAX_NEW_PER_DAY} new entries already taken on {opening.date()}"))
            elif len(active_until) >= MAX_OPEN:
                skipped.append((position, f"as-traded: {MAX_OPEN} positions already open on {opening.date()}"))
            else:
                taken[type(position)].append(position)
                flat_by = None
                if isinstance(position, Trade):
                    flat_by = position.exit_time
                elif isinstance(position, TradeGap):
                    flat_by = position.flat_by
                active_until.append(flat_by)
                new += 1
    return AsTraded(tuple(taken[Trade]), tuple(taken[TradeGap]), tuple(taken[OpenTrade]), tuple(skipped))
