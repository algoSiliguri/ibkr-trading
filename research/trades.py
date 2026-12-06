"""Each signal becomes a trade or a skipped signal (baseline rules, variant #1 in PRODUCT.md, ADR 0001).

Pure function over bars. Entry at the open of the bar after the retest, stop at the range
midpoint, target at 2 risk, time exit at the close of the session's last regular bar. Fills are
pessimistic. Bars are read, never filled or changed; a trade that meets an unusable bar while
open is excluded and listed as a gap.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_FLOOR, Decimal

from barstore.bars import Bar
from barstore.report import BAR, ET, _bar_starts, _schedule
from research.signals import Signal, _why_unusable

TARGET_R = 2  # target distance in multiples of risk


@dataclass(frozen=True)
class Costs:
    risk_per_trade: Decimal
    commission_per_share: Decimal
    commission_min: Decimal
    slippage_per_share: Decimal

    def commission(self, shares: int) -> Decimal:
        """One side."""
        return max(self.commission_min, self.commission_per_share * shares)


def load_costs(variant_id: int = 1) -> Costs:
    """Costs and sizing of a declared variant (research/variants.toml)."""
    from research.variants import get_variant
    v = get_variant(variant_id)
    return Costs(**{k: getattr(v, k) for k in Costs.__dataclass_fields__})


@dataclass(frozen=True)
class Trade:
    signal: Signal
    entry_time: datetime  # entry bar start, ET
    entry_price: Decimal  # fill, after slippage
    shares: int
    stop: Decimal
    target: Decimal
    risk: Decimal  # per share: abs(entry open - stop)
    exit_time: datetime  # start of the bar the exit happened in, ET
    exit_price: Decimal  # fill, after slippage
    exit_reason: str  # "stop" | "target" | "time"
    ambiguous: bool  # the exit bar reached both stop and target
    commission: Decimal  # both sides

    @property
    def direction(self) -> str:
        return self.signal.direction

    @property
    def risk_dollars(self) -> Decimal:
        return self.shares * self.risk

    @property
    def net_pnl(self) -> Decimal:
        sign = 1 if self.direction == "long" else -1
        return sign * (self.exit_price - self.entry_price) * self.shares - self.commission

    @property
    def net_r(self) -> Decimal:
        return self.net_pnl / self.risk_dollars


@dataclass(frozen=True)
class SkippedSignal:
    signal: Signal
    reason: str


@dataclass(frozen=True)
class TradeGap:
    """A trade excluded from results because a bar was unusable while it was open."""
    signal: Signal
    missing: datetime  # start of the unusable bar, ET
    reason: str


@dataclass(frozen=True)
class TradeRun:
    trades: tuple[Trade, ...]
    skipped_signals: tuple[SkippedSignal, ...]
    gaps: tuple[TradeGap, ...]

    @property
    def ambiguous(self) -> int:
        return sum(t.ambiguous for t in self.trades)


def simulate_trades(bars: list[Bar], signals: tuple[Signal, ...] | list[Signal], costs: Costs,
                    as_of: datetime | None = None, ambiguous_as_target: bool = False) -> TradeRun:
    """`as_of` (aware): when the bars were stored; a bar that had not ended by then is unusable.
    `ambiguous_as_target`: the pool verdict's check (PRODUCT.md "Decision rules"); a bar reaching both
    stop and target fills at the target instead of the stop."""
    by_start: dict[datetime, list[Bar]] = {}
    for b in bars:
        by_start.setdefault(b.date.astimezone(ET), []).append(b)
    schedule = _schedule(min(s.session for s in signals), max(s.session for s in signals)) if signals else {}
    trades, skipped, gaps = [], [], []
    for s in signals:
        open_, close = schedule[s.session]
        slots = [(t, by_start.get(t, [])) for t in _bar_starts(open_, close) if t >= s.retest + BAR]
        out = _trade(s, [(t, slot, _why_unusable(slot, t, as_of)) for t, slot in slots], costs, ambiguous_as_target)
        {Trade: trades, SkippedSignal: skipped, TradeGap: gaps}[type(out)].append(out)
    return TradeRun(tuple(trades), tuple(skipped), tuple(gaps))


def _trade(s: Signal, slots, costs: Costs, ambiguous_as_target: bool = False) -> Trade | SkippedSignal | TradeGap:
    entry_t, entry_slot, why = slots[0]
    if why:
        return SkippedSignal(s, f"entry bar at {entry_t:%H:%M}: {why}")
    long = s.direction == "long"
    sign = 1 if long else -1
    stop = (s.opening_range.high + s.opening_range.low) / 2
    entry_open = entry_slot[0].open
    risk = sign * (entry_open - stop)
    if risk <= 0:
        return SkippedSignal(s, f"entry opens at or beyond the stop (open {_fmt(entry_open)}, stop {_fmt(stop)})")
    shares = int((costs.risk_per_trade / risk).to_integral_value(ROUND_FLOOR))
    if shares < 1:
        return SkippedSignal(s, f"sizing gives {shares} shares (risk {_fmt(risk)} per share, "
                                f"${_fmt(costs.risk_per_trade)} per trade)")
    target = entry_open + sign * TARGET_R * risk
    slip = costs.slippage_per_share
    past = (lambda p, level: p <= level) if long else (lambda p, level: p >= level)  # at or beyond, against a long
    beyond = (lambda p, level: p >= level) if long else (lambda p, level: p <= level)  # at or beyond, for a long

    def done(t, price, reason, ambiguous=False):
        return Trade(s, entry_t, entry_open + sign * slip, shares, stop, target, risk,
                     t, price - sign * slip, reason, ambiguous, 2 * costs.commission(shares))

    for t, slot, why in slots:
        if why:
            return TradeGap(s, t, why)
        b = slot[0]
        adverse, favourable = (b.low, b.high) if long else (b.high, b.low)
        hits_stop, hits_target = past(adverse, stop), beyond(favourable, target)
        if hits_stop and hits_target and ambiguous_as_target:
            return done(t, target, "target", ambiguous=True)
        if hits_stop:  # also when the bar reaches the target: ambiguous, resolved as a stop (ADR 0001)
            return done(t, b.open if past(b.open, stop) else stop, "stop", ambiguous=hits_target)
        if hits_target:  # a bar opening beyond the target still fills only at the target
            return done(t, target, "target")
    t, slot, _ = slots[-1]
    return done(t, slot[0].close, "time")


def _fmt(d: Decimal) -> str:
    return f"{d.normalize():f}"
