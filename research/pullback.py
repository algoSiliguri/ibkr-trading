"""Strategy #2: pullback in an uptrend on daily bars, long only (PRODUCT.md "Strategy #2 rules", variant #1).

Pure functions over bars, point-in-time membership and SEC Item 2.02 filing times. Three steps:
`find_signals` (signal at day T's close, using only data up to T), `simulate_trades` (event filter known at T,
then entry, exits and costs, pessimistic stop-first fills), `as_traded` (2 new entries a day, 6 open).
Bars are read, never filled or changed: a day with a missing or unusable bar in a window a rule needs is reported,
not repaired; a trade that meets one while open is excluded and listed as a gap.

Dividend-adjusted bars drive the trend and RSI tests; actual bars drive everything priced: the $10 and dollar-volume
filters, ATR, the 5-day average, stop, fills and costs.
Assumptions (rule text silent): RSI(2) is Wilder-smoothed over the 200-session window (older bars weigh under 2^-198,
so the result needs no earlier history); ATR(14) is the mean of the last 14 true ranges; a filing accepted after a
session's close counts toward the next session for the 5-session lookback.
"""

from bisect import bisect_left
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction
from typing import Callable, Mapping, Sequence

from barstore.bars import Bar
from barstore.report import ET, _bad_ohlc, _schedule
from research.trades import Costs

TREND_DAYS = 200
RSI_DAYS = 2
RSI_BELOW = 10
ATR_DAYS = 14
STOP_ATRS = 2
MIN_PRICE = Decimal(10)
DOLLAR_VOLUME_DAYS = 20
MIN_DOLLAR_VOLUME = Decimal(50_000_000)
AVERAGE_DAYS = 5
HOLD_SESSIONS = 4  # the entry day counts
LAST_ENTRY_WEEKDAY = 3  # Thursday; Monday is 0
EVENT_LOOKBACK_SESSIONS = 5
PREDICTED_SESSIONS = 5  # a predicted event window is the date +/- this many sessions
SAME_QUARTER_LAST_YEAR = (336, 392)  # days since a filing that predict an event 364 days after it
YEAR_DAYS = 364
QUARTER_DAYS = 91
MAX_NEW_PER_DAY = 2
MAX_OPEN = 6
ZERO = Fraction(0)
_CALENDAR_MARGIN = timedelta(days=60)


@dataclass(frozen=True)
class Calendar:
    days: tuple[date, ...]
    hours: Mapping[date, tuple[datetime, datetime]]  # session -> (open, close), America/New_York

    def index(self, d: date) -> int | None:
        i = bisect_left(self.days, d)
        return i if i < len(self.days) and self.days[i] == d else None

    def open(self, i: int) -> datetime:
        return self.hours[self.days[i]][0]

    def close(self, i: int) -> datetime:
        return self.hours[self.days[i]][1]

    def week_end(self, i: int) -> int:
        """Index of the last session in the ISO week of session i (the Friday, or Thursday if Friday is a holiday)."""
        week = self.days[i].isocalendar()[:2]
        while i + 1 < len(self.days) and self.days[i + 1].isocalendar()[:2] == week:
            i += 1
        return i


def make_calendar(start: date, end: date) -> Calendar:
    sched = _schedule(start, end)
    hours = {d: (o.astimezone(ET), c.astimezone(ET)) for d, (o, c) in sched.items()}
    return Calendar(tuple(sorted(hours)), hours)


def calendar_for(*bar_sets: Mapping[str, Sequence[Bar]], extra: Sequence[date] = ()) -> Calendar:
    """Sessions from the earliest bar (or `extra` date, less 14 days of lookback) to 60 days past the latest."""
    days = [b.date.astimezone(ET).date() for bars in bar_sets for series in bars.values() for b in series]
    days += [min(extra) - timedelta(days=14), max(extra)] if extra else []
    if not days:
        return Calendar((), {})
    return make_calendar(min(days), max(days) + _CALENDAR_MARGIN)


# --- results -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Signal:
    symbol: str
    session: date  # T
    close: Decimal  # actual close at T
    rsi: Decimal
    atr: Decimal
    stop: Decimal  # close - 2 ATR, fixed at T's close
    shares: int  # floor(risk per trade / (2 ATR)), fixed at T's close; may be 0 (reported when simulated)
    average: Decimal  # 5-day average of actual closes at T


@dataclass(frozen=True)
class ExcludedDay:
    """A member-day that could not be evaluated because of the data."""
    symbol: str
    session: date
    reason: str


@dataclass(frozen=True)
class Scan:
    signals: tuple[Signal, ...]
    excluded: tuple[ExcludedDay, ...]
    ignored: tuple[tuple[str, date, str], ...]  # bars not used: (symbol, day, reason), e.g. no NYSE session
    member_days: int


@dataclass(frozen=True)
class Trade:
    signal: Signal
    entry_session: date
    entry_time: datetime  # open of the entry day, ET
    entry_price: Decimal  # actual open plus slippage
    shares: int
    stop: Decimal
    risk: Decimal  # per share: entry open - stop
    exit_session: date
    exit_time: datetime  # ET: an open, or a close
    exit_price: Decimal  # after slippage
    exit_reason: str  # "stop" | "target" | "time" | "friday"
    commission: Decimal  # both sides
    unscheduled_filing: datetime | None  # an Item 2.02 accepted after T's close and before the exit

    @property
    def risk_dollars(self) -> Decimal:
        return self.shares * self.risk

    @property
    def net_pnl(self) -> Decimal:
        return (self.exit_price - self.entry_price) * self.shares - self.commission

    @property
    def net_r(self) -> Decimal:
        return self.net_pnl / self.risk_dollars


@dataclass(frozen=True)
class SkippedSignal:
    signal: Signal
    reason: str


@dataclass(frozen=True)
class TradeGap:
    signal: Signal
    missing: date
    reason: str
    entry_session: date | None = None  # when the position would have opened
    last_exit_session: date | None = None  # the latest session it could have exited (time or Friday rule)


@dataclass(frozen=True)
class TradeRun:
    trades: tuple[Trade, ...]
    skipped_signals: tuple[SkippedSignal, ...]
    gaps: tuple[TradeGap, ...]


@dataclass(frozen=True)
class AsTraded:
    trades: tuple[Trade, ...]
    skipped: tuple[tuple[Trade, str], ...]


# --- bars ----------------------------------------------------------------------------------------------------


def _flaw(b: Bar) -> str | None:
    if b.volume is None or _bad_ohlc(b):
        return "bad or missing price or volume"
    return None


def _by_day(bars: Sequence[Bar]) -> dict[date, list[Bar]]:
    out: dict[date, list[Bar]] = {}
    for b in bars:
        out.setdefault(b.date.astimezone(ET).date(), []).append(b)
    return out


def _slot(by_day: Mapping[date, list[Bar]], d: date) -> tuple[Bar | None, str | None]:
    """The one usable bar of a day, or why there is none."""
    got = by_day.get(d, [])
    if not got:
        return None, "no bar"
    if len(got) > 1:
        return None, "duplicate bars"
    why = _flaw(got[0])
    return (None, why) if why else (got[0], None)


class _Series:
    """One symbol's actual and adjusted bars on the calendar, with prefix sums for the rolling tests."""

    def __init__(self, cal: Calendar, actual: Sequence[Bar], adjusted: Sequence[Bar]):
        a, j = _by_day(actual), _by_day(adjusted)
        self.cal = cal
        self.a: list[Bar | None] = []
        self.j: list[Bar | None] = []
        self.why: list[str | None] = []
        for d in cal.days:
            (ab, aw), (jb, jw) = _slot(a, d), _slot(j, d)
            ok = ab is not None and jb is not None
            self.a.append(ab if ok else None)
            self.j.append(jb if ok else None)
            self.why.append(None if ok else "; ".join(w for w in (aw and f"actual: {aw}", jw and f"adjusted: {jw}") if w))
        has_bar = [i for i, d in enumerate(cal.days) if d in a or d in j]
        self.first = has_bar[0] if has_bar else len(cal.days)
        self.bad = [0]
        self.adj_sum = [Decimal(0)]
        self.dollar_sum = [Decimal(0)]
        for i in range(len(cal.days)):
            ok = self.a[i] is not None
            self.bad.append(self.bad[-1] + (not ok and i >= self.first))
            self.adj_sum.append(self.adj_sum[-1] + (self.j[i].close if ok else 0))
            self.dollar_sum.append(self.dollar_sum[-1] + (self.a[i].close * self.a[i].volume if ok else 0))
        self.ignored = [(d, "no NYSE session") for d in sorted(set(a) | set(j)) if cal.index(d) is None]
        for name, by in (("actual", a), ("adjusted", j)):  # a bar on a session that is present but unusable
            for d in sorted(by):
                if cal.index(d) is not None and (why := _slot(by, d)[1]):
                    self.ignored.append((d, f"{name} bar rejected: {why}"))

    def window_problem(self, i: int, n: int) -> str | None:
        """Why the n sessions ending at i cannot all be used, or None."""
        lo = i - n + 1
        if self.first == len(self.cal.days):
            return "no bars"
        if lo < self.first:
            return f"insufficient history: {n} sessions needed, first bar {self.cal.days[self.first]}"
        if holes := self.bad[i + 1] - self.bad[lo]:
            return f"{holes} missing or unusable bars among the {n} sessions to {self.cal.days[i]}"
        return None

    def mean_close(self, i: int, n: int) -> Decimal:
        return sum((self.a[k].close for k in range(i - n + 1, i + 1)), Decimal(0)) / n

    def true_range_sum(self, i: int) -> Decimal:
        total = Decimal(0)
        for k in range(i - ATR_DAYS + 1, i + 1):
            b, prev = self.a[k], self.a[k - 1].close
            total += max(b.high - b.low, abs(b.high - prev), abs(b.low - prev))
        return total

    def rsi(self, i: int) -> Fraction:
        """Wilder RSI(2) of adjusted closes over the TREND_DAYS-session window ending at i."""
        closes = [Fraction(self.j[k].close) for k in range(i - TREND_DAYS + 1, i + 1)]
        changes = [y - x for x, y in zip(closes, closes[1:])]
        gain = sum((max(c, ZERO) for c in changes[:RSI_DAYS]), ZERO) / RSI_DAYS
        loss = sum((max(-c, ZERO) for c in changes[:RSI_DAYS]), ZERO) / RSI_DAYS
        for c in changes[RSI_DAYS:]:
            gain = (gain * (RSI_DAYS - 1) + max(c, ZERO)) / RSI_DAYS
            loss = (loss * (RSI_DAYS - 1) + max(-c, ZERO)) / RSI_DAYS
        return Fraction(50) if gain + loss == 0 else 100 * gain / (gain + loss)


# --- signals -------------------------------------------------------------------------------------------------


def find_signals(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                 is_member: Callable[[str, date], bool], costs: Costs,
                 span: tuple[date, date] | None = None) -> Scan:
    """Every signal at the close of each session in `span` (default: all) for each member, using only bars up to
    that close. `costs` supplies the dollar risk per trade for sizing."""
    cal = calendar_for(actual, adjusted, extra=span or ())
    signals, excluded, ignored, member_days = [], [], [], 0
    last = span[1] if span else max((b.date.astimezone(ET).date() for bars in (*actual.values(), *adjusted.values())
                                     for b in bars), default=date.min)  # nothing is evaluated past the latest bar
    for sym in sorted(set(actual) | set(adjusted)):
        s = _Series(cal, actual.get(sym, ()), adjusted.get(sym, ()))
        ignored += [(sym, d, why) for d, why in s.ignored]
        for i, T in enumerate(cal.days):
            if T > last or (span and not span[0] <= T <= span[1]) or not is_member(sym, T):
                continue
            member_days += 1
            problem = s.window_problem(i, TREND_DAYS)  # the longest window; ATR, volume and average fit inside
            if problem:
                excluded.append(ExcludedDay(sym, T, problem))
                continue
            bar, adj = s.a[i], s.j[i]
            if bar.close < MIN_PRICE:
                continue
            if (s.dollar_sum[i + 1] - s.dollar_sum[i + 1 - DOLLAR_VOLUME_DAYS]) / DOLLAR_VOLUME_DAYS < MIN_DOLLAR_VOLUME:
                continue
            trend = (s.adj_sum[i + 1] - s.adj_sum[i + 1 - TREND_DAYS]) / TREND_DAYS
            if not adj.close > trend:
                continue
            rsi = s.rsi(i)
            if not rsi < RSI_BELOW:
                continue
            tr_sum = s.true_range_sum(i)
            atr = tr_sum / ATR_DAYS
            if tr_sum == 0:
                excluded.append(ExcludedDay(sym, T, "zero ATR: the last 14 sessions have no range"))
                continue
            risk = STOP_ATRS * atr
            shares = int((costs.risk_per_trade * ATR_DAYS / (STOP_ATRS * tr_sum)).to_integral_value(ROUND_FLOOR))  # exact: no rounded ATR
            signals.append(Signal(sym, T, bar.close, Decimal(rsi.numerator) / Decimal(rsi.denominator), atr,
                                  bar.close - risk, shares, s.mean_close(i, AVERAGE_DAYS)))
    return Scan(tuple(signals), tuple(excluded), tuple(ignored), member_days)


# --- event filter (known at T only) ----------------------------------------------------------------------------


def _last_exit_index(cal: Calendar, ti: int) -> int:
    entry = ti + 1
    return min(entry + HOLD_SESSIONS - 1, cal.week_end(entry))


def event_skip_reason(cal: Calendar, ti: int, filings: Sequence[datetime]) -> str | None:
    """Why T's signal is skipped by the event filter, from filings accepted before T's close only."""
    T, close = cal.days[ti], cal.close(ti)
    known = sorted(f for f in filings if f < close)
    floor = cal.close(ti - EVENT_LOOKBACK_SESSIONS) if ti >= EVENT_LOOKBACK_SESSIONS else None
    recent = [f for f in known if floor is None or f > floor]
    if recent:
        return f"Item 2.02 filing accepted {recent[-1]:%Y-%m-%d %H:%M} in the {EVENT_LOOKBACK_SESSIONS} sessions to {T}"
    predicted = [f.astimezone(ET).date() + timedelta(days=YEAR_DAYS) for f in known
                 if SAME_QUARTER_LAST_YEAR[0] <= (T - f.astimezone(ET).date()).days <= SAME_QUARTER_LAST_YEAR[1]]
    if not predicted and known:
        predicted = [known[-1].astimezone(ET).date() + timedelta(days=QUARTER_DAYS)]
    first, last = ti + 1, _last_exit_index(cal, ti) + 1
    for p in sorted(predicted):
        pi = bisect_left(cal.days, p)
        if pi >= len(cal.days):
            continue  # beyond the calendar (60 days past the last bar): cannot reach the trade window
        if max(pi - PREDICTED_SESSIONS, 0) <= last and pi + PREDICTED_SESSIONS >= first:
            return (f"predicted Item 2.02 on {p} (window of {PREDICTED_SESSIONS} sessions either side) "
                    f"overlaps the trade window {cal.days[first]} to {cal.days[min(last, len(cal.days) - 1)]}")
    return None


# --- trades --------------------------------------------------------------------------------------------------


def simulate_trades(actual: Mapping[str, Sequence[Bar]], signals: Sequence[Signal], costs: Costs,
                    filings: Mapping[str, Sequence[datetime]] | None = None) -> TradeRun:
    for fs in (filings or {}).values():
        if any(f.utcoffset() is None for f in fs):
            raise ValueError("naive filing timestamp: refusing to guess timezone")
    cal = calendar_for(actual, extra=[x.session for x in signals])
    by_day = {sym: _by_day(bars) for sym, bars in actual.items()}
    trades, skipped, gaps = [], [], []
    for s in signals:
        out = _trade(cal, by_day.get(s.symbol, {}), s, costs, (filings or {}).get(s.symbol, ()))
        if isinstance(out, TradeGap):
            ti = cal.index(s.session)
            out = replace(out, entry_session=cal.days[ti + 1], last_exit_session=cal.days[_last_exit_index(cal, ti)])
        {Trade: trades, SkippedSignal: skipped, TradeGap: gaps}[type(out)].append(out)
    return TradeRun(tuple(trades), tuple(skipped), tuple(gaps))


def _trade(cal: Calendar, bars: Mapping[date, list[Bar]], s: Signal, costs: Costs,
           filings: Sequence[datetime]) -> Trade | SkippedSignal | TradeGap:
    ti = cal.index(s.session)
    entry = ti + 1
    if entry >= len(cal.days):
        return SkippedSignal(s, "entry session is beyond the calendar")
    if cal.days[entry].weekday() > LAST_ENTRY_WEEKDAY:
        return SkippedSignal(s, f"entry day {cal.days[entry]} is a {cal.days[entry]:%A}: entries are Monday to Thursday")
    if why := event_skip_reason(cal, ti, filings):
        return SkippedSignal(s, why)
    got = bars.get(cal.days[entry], [])  # only the open is known at entry: later fields are checked while holding
    if len(got) != 1 or got[0].open is None or got[0].open <= 0:
        return SkippedSignal(s, f"entry bar {cal.days[entry]}: "
                                f"{'no bar' if not got else 'duplicate bars' if len(got) > 1 else 'no usable open'}")
    bar = got[0]
    if bar.open >= s.average:
        return SkippedSignal(s, f"entry open {_fmt(bar.open)} is at or above the 5-day average {_fmt(s.average)}: "
                                "target already reached")
    if bar.open <= s.stop:
        return SkippedSignal(s, f"entry open {_fmt(bar.open)} is at or below the stop {_fmt(s.stop)}: gap of more "
                                "than 2 ATR")
    if s.shares < 1:
        return SkippedSignal(s, f"sizing gives {s.shares} shares (2 ATR = {_fmt(STOP_ATRS * s.atr)} per share, "
                                f"${_fmt(costs.risk_per_trade)} per trade)")
    slip = costs.slippage_per_share
    last = _last_exit_index(cal, ti)

    def done(k, when, price, reason):
        late = [f for f in filings if cal.close(ti) <= f <= when]
        return Trade(s, cal.days[entry], cal.open(entry), bar.open + slip, s.shares, s.stop, bar.open - s.stop,
                     cal.days[k], when, price - slip, reason, 2 * costs.commission(s.shares), min(late, default=None))

    for k in range(entry, last + 1):
        b, why = _slot(bars, cal.days[k])
        if why:
            return TradeGap(s, cal.days[k], why)
        if b.low <= s.stop:  # the stop is checked before any close-based exit
            return done(k, cal.open(k), b.open, "stop") if b.open <= s.stop else done(k, cal.close(k), s.stop, "stop")
        if k == last:
            return done(k, cal.close(k), b.close, "time" if k == entry + HOLD_SESSIONS - 1 else "friday")
        for j in range(k - AVERAGE_DAYS + 1, k + 1):
            if (m := _slot(bars, cal.days[j]))[1]:
                return TradeGap(s, cal.days[j], f"5-day average needs {cal.days[j]}: {m[1]}")
        if b.close > sum((_slot(bars, cal.days[j])[0].close for j in range(k - AVERAGE_DAYS + 1, k + 1)),
                         Decimal(0)) / AVERAGE_DAYS:
            nxt = bars.get(cal.days[k + 1], [])  # the exit fills at the open: only that price must be usable
            if len(nxt) != 1 or nxt[0].open is None:
                return TradeGap(s, cal.days[k + 1], "target exit at the next open: no single bar with an open")
            return done(k + 1, cal.open(k + 1), nxt[0].open, "target")
    raise AssertionError("unreachable: the last exit day always exits")


def _holds(x: Trade | TradeGap, day: date) -> bool:
    """Whether a taken position still uses a slot at `day`'s open. An exit at the open frees it; a gap keeps it
    until the close of its last possible exit session."""
    if isinstance(x, TradeGap):
        return x.last_exit_session is None or x.last_exit_session >= day
    return x.exit_session > day or (x.exit_session == day and x.exit_time.astimezone(ET).time() > time(9, 30))


def as_traded(trades: Sequence[Trade], gaps: Sequence[TradeGap] = (), max_new: int = MAX_NEW_PER_DAY,
              max_open: int = MAX_OPEN) -> AsTraded:
    """Beside the verdict run: at most `max_new` new entries a day (lowest RSI first) and `max_open` open positions.
    Slots are given out from what was known at each entry, so a trade that later turns out to have a data gap still
    holds its slot (open from its entry until its last possible exit session) and never lets a lower-ranked trade take its place."""
    candidates = [(t.signal.rsi, t.signal.symbol, t.entry_session, t) for t in trades]
    candidates += [(g.signal.rsi, g.signal.symbol, g.entry_session, g) for g in gaps if g.entry_session]
    taken: list[tuple[date, Trade | TradeGap]] = []
    out: list[Trade] = []
    skipped: list[tuple[Trade, str]] = []
    for day in sorted({c[2] for c in candidates}):
        new = 0
        for _, _, _, c in sorted((c for c in candidates if c[2] == day), key=lambda c: c[:2]):
            open_now = sum(1 for e, x in taken if e < day and _holds(x, day))
            reason = None
            if new >= max_new:
                reason = f"as-traded: {max_new} new entries already taken on {day}"
            elif open_now + new >= max_open:
                reason = f"as-traded: {open_now + new} positions already open on {day}"
            if reason is None:
                taken.append((day, c))
                new += 1
                if isinstance(c, Trade):
                    out.append(c)
            elif isinstance(c, Trade):
                skipped.append((c, reason))
    return AsTraded(tuple(out), tuple(skipped))


def with_slippage(costs: Costs, slippage: Decimal) -> Costs:
    return replace(costs, slippage_per_share=slippage)


def _fmt(d: Decimal) -> str:
    return f"{d.normalize():f}"
