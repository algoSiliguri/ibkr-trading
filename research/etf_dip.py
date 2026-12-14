"""Strategy #4: ETF panic dip-buying on daily bars, long only (docs/strategies/04-etf-dip.md, variant #1).

Pure functions over bars. `find_signals` (signal at day T's close, from data up to T, while SPY is under stress),
`simulate_trades` (every-signal run: orders fixed at T's close, entry at T+1's open, stop first, target, session-5 time
exit, one open trade per fund) and `as_traded` (2 new entries a day, 6 open, 2 open per group).
Bars are read, never filled or changed: a day with a missing or unusable bar in a window a rule needs is reported, not
repaired; a trade that meets one while open is excluded and listed as a gap.
A bar is unusable when a price is missing, non-positive or inconsistent; volume is required only on actual bars.

Adjusted bars drive stress, RSI, the target and the entry skip check; actual bars drive the dollar-volume filter, ATR,
stop, sizing, fills and costs.
Assumptions (rule text silent): a signal is a repeat when its fund's trade is still open at T's close (a gap trade:
until its session 5); `as_traded` takes the every-signal run's trades, so a repeat signal is not re-offered to a fund
whose earlier trade the limits refused (`simulate_as_traded` judges repeats against the capped run's own positions);
a bar present on a day with no NYSE session is reported and ignored.
"""

import math
import statistics
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction
from datetime import timedelta
from typing import Mapping, Sequence

import exchange_calendars as xc

from barstore.bars import Bar
from barstore.report import ET, _bad_ohlc
from research.pullback import Calendar, ExcludedDay, _by_day, _fmt
from research.trades import Costs

GROUPS: dict[str, tuple[str, ...]] = {
    "US broad": ("SPY", "MDY", "DIA", "QQQ", "IWM"),
    "US sectors": ("XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"),
    "Europe": ("EWO", "EWK", "EWQ", "EWG", "EWI", "EWN", "EWP", "EWD", "EWL", "EWU"),
    "Asia-Pacific": ("EWA", "EWH", "EWJ", "EWM", "EWS"),
    "Americas and regional": ("EWC", "EWW", "EFA", "EEM"),
}
GROUP_OF = {sym: g for g, syms in GROUPS.items() for sym in syms}
UNIVERSE = tuple(sorted(GROUP_OF))
STRESS_SYMBOL = "SPY"
VOL_DAYS = 20  # log returns in one volatility value
VOL_HISTORY = 252  # prior volatility values compared with today's
VOL_MIN_AT_OR_BELOW = 202
STRESS_SESSIONS = VOL_DAYS + VOL_HISTORY  # closes T-272..T are all present only when no stress value is lost
RSI_DAYS = 2
RSI_WINDOW = 21  # closes T-20..T
RSI_BELOW = 10
ATR_DAYS = 14
STOP_ATRS = 2
DOLLAR_VOLUME_DAYS = 20
MIN_DOLLAR_VOLUME = Decimal(10_000_000)
AVERAGE_DAYS = 5
HOLD_SESSIONS = 5  # the entry day counts
MAX_NEW_PER_DAY = 2
MAX_OPEN = 6
MAX_PER_GROUP = 2
ZERO = Fraction(0)


@dataclass(frozen=True)
class Signal:
    symbol: str
    session: date  # T
    close: Decimal  # actual close at T
    rsi: Decimal
    atr: Decimal
    stop: Decimal  # close - 2 ATR, fixed at T's close
    shares: int  # floor(risk per trade / (2 ATR)), fixed at T's close; may be 0 (reported when simulated)
    average: Decimal  # 5-session average of adjusted closes through T


@dataclass(frozen=True)
class Scan:
    signals: tuple[Signal, ...]
    excluded: tuple[ExcludedDay, ...]  # fund-days a data hole kept from being evaluated
    ignored: tuple[tuple[str, date, str], ...]  # bars not used: (symbol, day, reason)
    fund_days: int
    stress_days: tuple[date, ...]  # sessions at which SPY stress is on
    sigma_invalid_days: tuple[date, ...] = ()  # sessions excluded: today's σ has a missing SPY close in its window
    few_prior_days: tuple[date, ...] = ()  # sessions excluded: fewer than 202 valid prior σ values
    partial_lookback_days: tuple[date, ...] = ()  # sessions evaluated with 202 <= valid priors < 252

    @property
    def partial_lookback_count(self) -> int:
        return len(self.partial_lookback_days)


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
    exit_reason: str  # "stop" | "target" | "time"
    commission: Decimal  # both sides
    dividend_per_share: Decimal = Decimal(0)  # credited only by the #197 diagnostic; 0 in the frozen run

    @property
    def risk_dollars(self) -> Decimal:
        return self.shares * self.risk

    @property
    def net_pnl(self) -> Decimal:
        return (self.exit_price - self.entry_price + self.dividend_per_share) * self.shares - self.commission

    @property
    def net_r(self) -> Decimal:
        return self.net_pnl / self.risk_dollars


@dataclass(frozen=True)
class SkippedSignal:
    signal: Signal
    reason: str


@dataclass(frozen=True)
class TradeGap:
    """A trade with a missing or unusable bar while open (or, in `open_at_end`, one the data ends inside)."""
    signal: Signal
    missing: date
    reason: str
    entry_session: date
    last_exit_session: date  # session 5: it holds its slots through that close


@dataclass(frozen=True)
class TradeRun:
    trades: tuple[Trade, ...]
    skipped_signals: tuple[SkippedSignal, ...]
    gaps: tuple[TradeGap, ...]
    repeat_signals: tuple[Signal, ...]  # signals while the fund's trade was open: counted, not traded
    open_at_end: tuple[TradeGap, ...]  # trades whose exit lies beyond the last bar


@dataclass(frozen=True)
class AsTraded:
    trades: tuple[Trade, ...]
    skipped: tuple[tuple[Trade | TradeGap, str], ...]  # refused by a limit, with the limit
    gaps: tuple[TradeGap, ...] = ()  # taken, then met a data hole while open (`simulate_as_traded` only)
    skipped_signals: tuple[SkippedSignal, ...] = ()  # `simulate_as_traded` only
    repeat_signals: tuple[Signal, ...] = ()  # signals while the capped run held the fund (`simulate_as_traded` only)


# --- bars ----------------------------------------------------------------------------------------------------


def _calendar(*bar_sets: Mapping[str, Sequence[Bar]], extra: Sequence[date] = ()) -> Calendar:
    """NYSE sessions from the earliest bar (or `extra` less 14 days) to 60 days past the latest, with explicit bounds:
    the library's default schedule only reaches back about 20 years."""
    days = [b.date.astimezone(ET).date() for bars in bar_sets for series in bars.values() for b in series]
    days += [min(extra) - timedelta(days=14), max(extra)] if extra else []
    if not days:
        return Calendar((), {})
    start, end = min(days), max(days) + timedelta(days=60)
    sched = xc.get_calendar("XNYS", start=str(start), end=str(end)).schedule.loc[str(start):str(end)]
    hours = {ts.date(): (r.open.to_pydatetime().astimezone(ET), r.close.to_pydatetime().astimezone(ET))
             for ts, r in sched.iterrows()}
    return Calendar(tuple(sorted(hours)), hours)


def _slot(by_day: Mapping[date, list[Bar]], d: date, volume: bool = False) -> tuple[Bar | None, str | None]:
    """The one usable bar of a day, or why there is none. Volume is required only where it is used."""
    got = by_day.get(d, [])
    if not got:
        return None, "no bar"
    if len(got) > 1:
        return None, "duplicate bars"
    b = got[0]
    if _bad_ohlc(b) or min(b.open, b.high, b.low, b.close) <= 0 or (volume and b.volume is None):
        return None, "bad or missing price" + (" or volume" if volume else "")
    return b, None

class _Series:
    """One symbol's actual and adjusted bars on the calendar, with prefix sums for the rolling tests."""

    def __init__(self, cal: Calendar, actual: Sequence[Bar], adjusted: Sequence[Bar]):
        a, j = _by_day(actual), _by_day(adjusted)
        self.cal = cal
        self.a: list[Bar | None] = []
        self.j: list[Bar | None] = []
        self.ok: list[bool] = []
        for d in cal.days:
            ab, jb = _slot(a, d, volume=True)[0], _slot(j, d)[0]
            self.a.append(ab if ab and jb else None)
            self.j.append(jb)  # stress needs the adjusted bar alone
            self.ok.append(bool(ab and jb))
        n = len(cal.days)
        self.first = next((i for i, d in enumerate(cal.days) if d in a or d in j), n)
        self.bad, self.jbad, self.dollar_sum = [0], [0], [Decimal(0)]
        for i in range(n):
            self.bad.append(self.bad[-1] + (not self.ok[i]))
            self.jbad.append(self.jbad[-1] + (self.j[i] is None))
            self.dollar_sum.append(self.dollar_sum[-1] + (self.a[i].close * self.a[i].volume if self.ok[i] else 0))
        self.ignored = [(d, "no NYSE session") for d in sorted(set(a) | set(j)) if cal.index(d) is None]
        for name, by in (("actual", a), ("adjusted", j)):
            for d in sorted(by):
                if cal.index(d) is not None and (why := _slot(by, d, volume=name == "actual")[1]):
                    self.ignored.append((d, f"{name} bar rejected: {why}"))

    def window_problem(self, i: int, n: int, adjusted_only: bool = False) -> str | None:
        """Why the n sessions ending at i cannot all be used, or None."""
        lo = i - n + 1
        if self.first == len(self.cal.days):
            return "no bars"
        if lo < self.first:
            return f"insufficient history: {n} sessions needed, first bar {self.cal.days[self.first]}"
        bad = self.jbad if adjusted_only else self.bad
        if holes := bad[i + 1] - bad[lo]:
            return f"{holes} missing or unusable bars among the {n} sessions to {self.cal.days[i]}"
        return None

    def rsi(self, i: int) -> Fraction:
        """Wilder RSI(2) of adjusted closes over the 21 closes ending at i."""
        closes = [Fraction(self.j[k].close) for k in range(i - RSI_WINDOW + 1, i + 1)]
        changes = [y - x for x, y in zip(closes, closes[1:])]
        gain = sum((max(c, ZERO) for c in changes[:RSI_DAYS]), ZERO) / RSI_DAYS
        loss = sum((max(-c, ZERO) for c in changes[:RSI_DAYS]), ZERO) / RSI_DAYS
        for c in changes[RSI_DAYS:]:
            gain = (gain * (RSI_DAYS - 1) + max(c, ZERO)) / RSI_DAYS
            loss = (loss * (RSI_DAYS - 1) + max(-c, ZERO)) / RSI_DAYS
        return Fraction(50) if gain + loss == 0 else 100 * gain / (gain + loss)


def _stress(spy: _Series) -> dict[int, tuple[bool | None, str | None, bool]]:
    """Per calendar index: (stress on, None, partial lookback), or (None, why it cannot be evaluated, False).
    σ_k is valid only when all 21 closes k-20..k are usable; invalid prior values never count towards the 202."""
    n = len(spy.cal.days)
    sigma: list[float | None] = [None] * n
    for k in range(VOL_DAYS, n):
        lo = k - VOL_DAYS
        if lo >= spy.first and spy.jbad[k + 1] == spy.jbad[lo]:
            rets = [math.log(float(spy.j[m].close) / float(spy.j[m - 1].close)) for m in range(lo + 1, k + 1)]
            sigma[k] = statistics.stdev(rets)
    out: dict[int, tuple[bool | None, str | None, bool]] = {}
    for i in range(n):
        today = sigma[i]
        if today is None:
            out[i] = (None, f"SPY stress: today's volatility is invalid: a SPY close is missing or unusable among the "
                            f"{VOL_DAYS + 1} sessions to {spy.cal.days[i]}", False)
            continue
        prior = [sigma[m] for m in range(max(i - VOL_HISTORY, 0), i) if sigma[m] is not None]
        if i - STRESS_SESSIONS < spy.first:  # initial warm-up, not a gap: closes from T-272 are not all there yet
            out[i] = (None, f"SPY stress: fewer than {VOL_MIN_AT_OR_BELOW} valid prior σ values ({len(prior)}): "
                            f"insufficient history, {STRESS_SESSIONS + 1} sessions needed", False)
            continue
        if len(prior) < VOL_MIN_AT_OR_BELOW:
            out[i] = (None, f"SPY stress: fewer than {VOL_MIN_AT_OR_BELOW} valid prior σ values ({len(prior)})", False)
            continue
        on = sum(1 for v in prior if v <= today) >= VOL_MIN_AT_OR_BELOW
        out[i] = (on, None, len(prior) < VOL_HISTORY)
    return out


# --- signals -------------------------------------------------------------------------------------------------


def find_signals(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]], costs: Costs,
                 span: tuple[date, date] | None = None) -> Scan:
    """Every signal at the close of each session in `span` (default: all) for each fund, using only bars up to
    that close. SPY's adjusted bars give the stress test. `costs` supplies the dollar risk per trade for sizing."""
    cal = _calendar(actual, adjusted, extra=span or ())
    last = span[1] if span else max((b.date.astimezone(ET).date() for bars in (*actual.values(), *adjusted.values())
                                     for b in bars), default=date.min)  # nothing is evaluated past the latest bar
    spy = _Series(cal, actual.get(STRESS_SYMBOL, ()), adjusted.get(STRESS_SYMBOL, ()))
    stress = _stress(spy)
    in_span = [i for i, T in enumerate(cal.days) if T <= last and (not span or span[0] <= T <= span[1])]
    stress_days = tuple(cal.days[i] for i in in_span if stress[i][0])
    sigma_invalid = tuple(cal.days[i] for i in in_span if stress[i][1] and "invalid" in stress[i][1])
    few_prior = tuple(cal.days[i] for i in in_span if stress[i][1] and "fewer" in stress[i][1])
    partial = tuple(cal.days[i] for i in in_span if stress[i][2])
    signals, excluded, ignored, fund_days = [], [], [], 0
    for sym in sorted(set(actual) | set(adjusted)):
        if sym not in GROUP_OF:  # the universe is fixed: other symbols are never scanned
            ignored += [(sym, b.date.astimezone(ET).date(), "not in the fixed ETF universe")
                        for b in sorted((*actual.get(sym, ()), *adjusted.get(sym, ())), key=lambda b: b.date)[:1]]
            continue
        s = spy if sym == STRESS_SYMBOL else _Series(cal, actual.get(sym, ()), adjusted.get(sym, ()))
        ignored += [(sym, d, why) for d, why in s.ignored]
        for i in in_span:
            T = cal.days[i]
            fund_days += 1
            problems = [p for p in (s.window_problem(i, RSI_WINDOW), stress[i][1]) if p]
            if problems:
                excluded.append(ExcludedDay(sym, T, "; ".join(problems)))
                continue
            if not stress[i][0]:
                continue
            if (s.dollar_sum[i + 1] - s.dollar_sum[i + 1 - DOLLAR_VOLUME_DAYS]) / DOLLAR_VOLUME_DAYS < MIN_DOLLAR_VOLUME:
                continue
            rsi = s.rsi(i)
            if not rsi < RSI_BELOW:
                continue
            tr_sum = Decimal(0)
            for k in range(i - ATR_DAYS + 1, i + 1):
                b, prev = s.a[k], s.a[k - 1].close
                tr_sum += max(b.high - b.low, abs(b.high - prev), abs(b.low - prev))
            if tr_sum == 0:
                excluded.append(ExcludedDay(sym, T, "zero ATR: the last 14 sessions have no range"))
                continue
            atr = tr_sum / ATR_DAYS
            shares = int((costs.risk_per_trade * ATR_DAYS / (STOP_ATRS * tr_sum)).to_integral_value(ROUND_FLOOR))
            average = sum((s.j[k].close for k in range(i - AVERAGE_DAYS + 1, i + 1)), Decimal(0)) / AVERAGE_DAYS
            signals.append(Signal(sym, T, s.a[i].close, Decimal(rsi.numerator) / Decimal(rsi.denominator), atr,
                                  s.a[i].close - STOP_ATRS * atr, shares, average))
    return Scan(tuple(signals), tuple(excluded), tuple(ignored), fund_days, stress_days,
                sigma_invalid, few_prior, partial)


# --- trades --------------------------------------------------------------------------------------------------


def simulate_trades(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                    signals: Sequence[Signal], costs: Costs, enter_at_any_open: bool = False) -> TradeRun:
    cal = _calendar(actual, adjusted, extra=[x.session for x in signals])
    a = {sym: _by_day(bars) for sym, bars in actual.items()}
    j = {sym: _by_day(bars) for sym, bars in adjusted.items()}
    data_end = max((d for by in a.values() for d in by), default=date.min)
    trades, skipped, gaps, repeats, open_end = [], [], [], [], []
    held: dict[str, list[Trade | TradeGap]] = {}
    for s in sorted(signals, key=lambda x: (x.session, x.symbol)):
        ti = cal.index(s.session)
        if any((x.exit_time > cal.close(ti)) if isinstance(x, Trade) else x.last_exit_session > s.session
               for x in held.get(s.symbol, ())):
            repeats.append(s)
            continue
        out = _trade(cal, a.get(s.symbol, {}), j.get(s.symbol, {}), s, costs, data_end, enter_at_any_open)
        if isinstance(out, Trade):
            trades.append(out)
        elif isinstance(out, SkippedSignal):
            skipped.append(out)
            continue
        else:
            (open_end if out.reason == OPEN_AT_END else gaps).append(out)
        held.setdefault(s.symbol, []).append(out)
    return TradeRun(tuple(trades), tuple(skipped), tuple(gaps), tuple(repeats), tuple(open_end))


OPEN_AT_END = "data ends before the trade's last possible exit"


def _trade(cal: Calendar, a: Mapping[date, list[Bar]], j: Mapping[date, list[Bar]], s: Signal, costs: Costs,
           data_end: date, enter_at_any_open: bool = False) -> Trade | SkippedSignal | TradeGap:
    """`enter_at_any_open` is a diagnostic convention (#197), never the frozen rule: the open-price skips are not
    applied (an order is placed before the open is known); sizing under 1 share still skips. When the open is at or
    below the stop the per-share risk is the planned one (close - stop), since open - stop is not a risk."""
    ti = cal.index(s.session)
    e = ti + 1
    if e >= len(cal.days) or cal.days[e] > data_end:
        return SkippedSignal(s, "entry session is beyond the data")
    day = cal.days[e]
    (bar, aw), (adj, jw) = _slot(a, day), _slot(j, day)
    if bar is None or adj is None:
        why = "; ".join(w for w in (aw and f"actual: {aw}", jw and f"adjusted: {jw}") if w)
        return SkippedSignal(s, f"entry bar {day} missing or unusable ({why})")
    if bar.open <= s.stop and not enter_at_any_open:
        return SkippedSignal(s, f"entry open {_fmt(bar.open)} is at or below the stop {_fmt(s.stop)}: gap of more than 2 ATR")
    if s.shares < 1:
        return SkippedSignal(s, f"sizing gives {s.shares} shares (2 ATR = {_fmt(STOP_ATRS * s.atr)} per share, "
                                f"${_fmt(costs.risk_per_trade)} per trade)")
    if adj.open >= s.average and not enter_at_any_open:
        return SkippedSignal(s, f"adjusted entry open {_fmt(adj.open)} is at or above the adjusted 5-session average "
                                f"{_fmt(s.average)}: target already reached")
    slip = costs.slippage_per_share
    last = e + HOLD_SESSIONS - 1

    def done(k, when, fill, reason):
        return Trade(s, day, cal.open(e), bar.open + slip, s.shares, s.stop,
                     bar.open - s.stop if bar.open > s.stop else s.close - s.stop, cal.days[k], when,
                     fill - slip, reason, 2 * costs.commission(s.shares))

    def gap(d, why):
        return TradeGap(s, d, why, day, cal.days[min(last, len(cal.days) - 1)])

    for k in range(e, last + 1):
        if k >= len(cal.days) or cal.days[k] > data_end:
            return gap(cal.days[min(k, len(cal.days) - 1)], OPEN_AT_END)
        b, why = _slot(a, cal.days[k])
        if why:
            return gap(cal.days[k], why)
        if b.low <= s.stop:  # the stop is checked before any close-based exit
            return done(k, cal.open(k), b.open, "stop") if b.open <= s.stop else done(k, cal.close(k), s.stop, "stop")
        if k == last:
            return done(k, cal.close(k), b.close, "time")
        window = [_slot(j, cal.days[m]) for m in range(k - AVERAGE_DAYS + 1, k + 1)]
        if bad := next((w for w in window if w[1]), None):
            return gap(cal.days[k], f"5-session average needs adjusted bars to {cal.days[k]}: {bad[1]}")
        if window[-1][0].close > sum((w[0].close for w in window), Decimal(0)) / AVERAGE_DAYS:
            if cal.days[k + 1] > data_end:
                return gap(cal.days[k + 1], OPEN_AT_END)
            nxt = a.get(cal.days[k + 1], [])  # the exit fills at the open: only that price must be usable
            if len(nxt) != 1 or nxt[0].open is None or nxt[0].open <= 0:
                return gap(cal.days[k + 1], "target exit at the next open: no single bar with an open")
            return done(k + 1, cal.open(k + 1), nxt[0].open, "target")
    raise AssertionError("unreachable: the last session always exits")


# --- as traded -----------------------------------------------------------------------------------------------


def _holds(x: Trade | TradeGap, day: date) -> bool:
    """Whether a taken position still uses a slot at `day`'s open. An exit at the open frees it; a gap keeps it
    until the close of its session 5."""
    if isinstance(x, TradeGap):
        return x.last_exit_session >= day
    return x.exit_session > day or (x.exit_session == day and x.exit_time.astimezone(ET).time() > time(9, 30))


def _admit(day: date, cands: Sequence[Trade | TradeGap], taken: Sequence[tuple[date, Trade | TradeGap]], max_new: int,
           max_open: int, max_group: int) -> tuple[list[Trade | TradeGap], list[tuple[Trade | TradeGap, str]]]:
    """One entry day: candidates in rank order (lowest RSI(2), then alphabetical) taken or refused by the limits."""
    today: list[Trade | TradeGap] = []
    refused: list[tuple[Trade | TradeGap, str]] = []
    for c in sorted(cands, key=lambda c: (c.signal.rsi, c.signal.symbol)):
        held = [x for e, x in taken if e < day and _holds(x, day)] + today
        group = GROUP_OF[c.signal.symbol]
        if len(today) >= max_new:
            refused.append((c, f"as-traded: {max_new} new entries already taken that day"))
        elif len(held) >= max_open:
            refused.append((c, f"as-traded: {max_open} positions already open"))
        elif sum(GROUP_OF[x.signal.symbol] == group for x in held) >= max_group:
            refused.append((c, f"as-traded: {max_group} positions already open in group {group}"))
        else:
            today.append(c)
    return today, refused


def as_traded(trades: Sequence[Trade], gaps: Sequence[TradeGap] = (), max_new: int = MAX_NEW_PER_DAY,
              max_open: int = MAX_OPEN, max_group: int = MAX_PER_GROUP) -> AsTraded:
    """Beside the every-signal run: at most `max_new` new entries a day, `max_open` open and `max_group` open per
    group; lowest RSI(2) first, then alphabetical. Slots go by what was known at entry, so a gap trade (listed in
    `gaps`, open and open-at-end alike) still holds its slots through its session 5 and never frees one for a
    lower-ranked trade. Candidates refused, trades and gap trades alike, are returned with the limit that refused them.
    The trades are taken as given: use `simulate_as_traded` to judge repeat signals against this run's own positions."""
    cands = [*trades, *gaps]
    taken: list[tuple[date, Trade | TradeGap]] = []
    out: list[Trade] = []
    skipped: list[tuple[Trade | TradeGap, str]] = []
    for day in sorted({c.entry_session for c in cands}):
        accepted, refused = _admit(day, [c for c in cands if c.entry_session == day], taken, max_new, max_open, max_group)
        taken += [(day, c) for c in accepted]
        out += [c for c in accepted if isinstance(c, Trade)]
        skipped += refused
    return AsTraded(tuple(out), tuple(skipped))


def simulate_as_traded(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                       signals: Sequence[Signal], costs: Costs, max_new: int = MAX_NEW_PER_DAY, max_open: int = MAX_OPEN,
                       max_group: int = MAX_PER_GROUP, enter_at_any_open: bool = False) -> AsTraded:
    """The capped run from signals: a signal is a repeat only while this run holds the fund (a trade it took still
    open at T's close, a gap trade until its session 5), so a fund the limits refused can signal again."""
    cal = _calendar(actual, adjusted, extra=[x.session for x in signals])
    a = {sym: _by_day(bars) for sym, bars in actual.items()}
    j = {sym: _by_day(bars) for sym, bars in adjusted.items()}
    data_end = max((d for by in a.values() for d in by), default=date.min)
    taken: list[tuple[date, Trade | TradeGap]] = []
    out: list[Trade] = []
    gaps: list[TradeGap] = []
    skipped: list[tuple[Trade | TradeGap, str]] = []
    skipped_signals: list[SkippedSignal] = []
    repeats: list[Signal] = []
    for session in sorted({x.session for x in signals}):
        ti = cal.index(session)
        cands: list[Trade | TradeGap] = []
        for s in sorted((x for x in signals if x.session == session), key=lambda x: x.symbol):
            if any((x.exit_time > cal.close(ti)) if isinstance(x, Trade) else x.last_exit_session > session
                   for _, x in taken if x.signal.symbol == s.symbol):
                repeats.append(s)
                continue
            got = _trade(cal, a.get(s.symbol, {}), j.get(s.symbol, {}), s, costs, data_end, enter_at_any_open)
            if isinstance(got, SkippedSignal):
                skipped_signals.append(got)
            else:
                cands.append(got)
        for day in sorted({c.entry_session for c in cands}):
            accepted, refused = _admit(day, [c for c in cands if c.entry_session == day], taken, max_new, max_open,
                                       max_group)
            taken += [(day, c) for c in accepted]
            out += [c for c in accepted if isinstance(c, Trade)]
            gaps += [c for c in accepted if isinstance(c, TradeGap)]
            skipped += refused
    return AsTraded(tuple(out), tuple(skipped), tuple(gaps), tuple(skipped_signals), tuple(repeats))
