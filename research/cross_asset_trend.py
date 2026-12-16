"""Strategy #5: cross-asset ETF trend following on daily bars, long only (docs/strategies/05-cross-asset-trend.md).

Pure functions over bars. `find_signals` (a new 100-session closing high with a positive 252-session return, at T's
close), `simulate_trades` (every-signal run: orders fixed at T's close, entry at T+1's open, stop first, trailing exit
at the next open, one open trade per fund) and `simulate_as_traded` (the same plus at most 2 open per exposure).
Both runs credit distributions by the #197 method (`research.s4_diagnostic.credit_dividends`).

Adjusted bars drive the signal and the trailing exit; actual bars drive the dollar-volume filter, ATR, stop, sizing,
fills and costs. Bars are read, never filled or changed: a signal day with a gap in its lookback is excluded and
reported; a trade that meets a gap while open, or is still open when the data ends, is excluded from the results and
listed with its reason in both runs.
Assumptions (rule text silent): a gap trade holds its fund and exposure slot through the missing session (the last
session it is known to be open) and a trade open at the end of the data through the last bar; `simulate_as_traded`
judges repeat signals against its own positions, so a fund the exposure limit refused can signal again; a bar present
on a day with no NYSE session is reported and ignored.
"""

from dataclasses import dataclass
from datetime import date, time
from decimal import ROUND_FLOOR, Decimal
from typing import Mapping, Sequence

from barstore.bars import Bar
from research.etf_dip import SkippedSignal, Trade, TradeGap, _calendar, _Series, _slot
from research.pullback import Calendar, ExcludedDay, _by_day, _fmt
from research.s4_diagnostic import credit_dividends
from research.trades import Costs
from barstore.report import ET

EXPOSURES: dict[str, tuple[str, ...]] = {
    "Equities": ("SPY", "IWM", "EFA", "EEM"),
    "Bonds": ("SHY", "IEF", "TLT", "TIP", "AGG", "LQD"),
    "Gold": ("GLD",),
    "Commodities": ("DBC", "USO"),
    "Currencies": ("UUP", "FXE", "FXY"),
}
EXPOSURE = {sym: e for e, syms in EXPOSURES.items() for sym in syms}
UNIVERSE = tuple(sorted(EXPOSURE))
HIGH_SESSIONS = 100
RETURN_SESSIONS = 252
TRAIL_SESSIONS = 50
ATR_DAYS = 20
STOP_ATRS = 3
DOLLAR_VOLUME_DAYS = 20
MIN_DOLLAR_VOLUME = Decimal(10_000_000)
MAX_PER_EXPOSURE = 2
OPEN_AT_END = "data ends before the trade exits"


@dataclass(frozen=True)
class Signal:
    symbol: str
    session: date  # T
    close: Decimal  # actual close at T
    atr: Decimal  # ATR(20) of actual bars
    stop: Decimal  # close - 3 ATR, fixed at T's close
    shares: int  # floor(risk per trade / (3 ATR)); may be 0 (reported when simulated)
    ret252: Decimal  # adjusted close T / adjusted close T-252 - 1


@dataclass(frozen=True)
class Scan:
    signals: tuple[Signal, ...]
    excluded: tuple[ExcludedDay, ...]  # fund-days a data hole or short history kept from being evaluated
    ignored: tuple[tuple[str, date, str], ...]  # bars not used: (symbol, day, reason)
    fund_days: int


@dataclass(frozen=True)
class Run:
    trades: tuple[Trade, ...]  # closed trades: the only ones in the metrics
    skipped_signals: tuple[SkippedSignal, ...]
    gaps: tuple[TradeGap, ...]  # a bar was unusable while open
    open_at_end: tuple[TradeGap, ...]  # still open when the data ends
    repeat_signals: tuple[Signal, ...]  # signals while the fund's trade was open: counted, not traded
    refused: tuple[tuple[Trade | TradeGap, str], ...] = ()  # as-traded only: refused by the exposure limit
    not_derivable: tuple[tuple[str, date], ...] = ()  # distributions that could not be derived: (symbol, ex-date)
    ambiguous: tuple[tuple[str, date], ...] = ()  # steps within price rounding, credited to no trade


# --- signals -------------------------------------------------------------------------------------------------


def find_signals(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]], costs: Costs,
                 span: tuple[date, date] | None = None) -> Scan:
    """Every signal at the close of each session in `span` (default: all) for each fund, using only bars up to
    that close. `costs` supplies the dollar risk per trade for sizing."""
    cal = _calendar(actual, adjusted, extra=span or ())
    last = span[1] if span else max((b.date.astimezone(ET).date() for bars in (*actual.values(), *adjusted.values())
                                     for b in bars), default=date.min)
    in_span = [i for i, T in enumerate(cal.days) if T <= last and (not span or span[0] <= T <= span[1])]
    signals, excluded, ignored, fund_days = [], [], [], 0
    for sym in sorted(set(actual) | set(adjusted)):
        if sym not in EXPOSURE:  # the universe is fixed: other symbols are never scanned
            ignored += [(sym, b.date.astimezone(ET).date(), "not in the fixed ETF universe")
                        for b in sorted((*actual.get(sym, ()), *adjusted.get(sym, ())), key=lambda b: b.date)[:1]]
            continue
        s = _Series(cal, actual.get(sym, ()), adjusted.get(sym, ()))
        ignored += [(sym, d, why) for d, why in s.ignored]
        for i in in_span:
            T = cal.days[i]
            if i < s.first:  # a fund counts from its first bar
                continue
            fund_days += 1
            if problem := s.window_problem(i, RETURN_SESSIONS + 1):  # T-252..T cover every window the signal reads
                excluded.append(ExcludedDay(sym, T, problem))
                continue
            if (s.dollar_sum[i + 1] - s.dollar_sum[i + 1 - DOLLAR_VOLUME_DAYS]) / DOLLAR_VOLUME_DAYS < MIN_DOLLAR_VOLUME:
                continue
            close = s.j[i].close
            if not close > max(s.j[k].close for k in range(i - HIGH_SESSIONS, i)):
                continue
            base = s.j[i - RETURN_SESSIONS].close
            if not close > base:
                continue
            tr_sum = Decimal(0)
            for k in range(i - ATR_DAYS + 1, i + 1):
                b, prev = s.a[k], s.a[k - 1].close
                tr_sum += max(b.high - b.low, abs(b.high - prev), abs(b.low - prev))
            if tr_sum == 0:
                excluded.append(ExcludedDay(sym, T, f"zero ATR: the last {ATR_DAYS} sessions have no range"))
                continue
            atr = tr_sum / ATR_DAYS
            shares = int((costs.risk_per_trade * ATR_DAYS / (STOP_ATRS * tr_sum)).to_integral_value(ROUND_FLOOR))
            signals.append(Signal(sym, T, s.a[i].close, atr, s.a[i].close - STOP_ATRS * atr, shares, close / base - 1))
    return Scan(tuple(signals), tuple(excluded), tuple(ignored), fund_days)


# --- trades --------------------------------------------------------------------------------------------------


def _trade(cal: Calendar, a: Mapping[date, list[Bar]], j: Mapping[date, list[Bar]], s: Signal, costs: Costs,
           data_end: date) -> Trade | SkippedSignal | TradeGap:
    e = cal.index(s.session) + 1
    if e >= len(cal.days) or cal.days[e] > data_end:
        return SkippedSignal(s, "entry session is beyond the data")
    day = cal.days[e]
    bar, why = _slot(a, day)
    if bar is None:
        return SkippedSignal(s, f"entry bar {day} missing or unusable ({why})")
    if s.shares < 1:
        return SkippedSignal(s, f"sizing gives {s.shares} shares (3 ATR = {_fmt(STOP_ATRS * s.atr)} per share, "
                                f"${_fmt(costs.risk_per_trade)} per trade)")
    slip = costs.slippage_per_share

    def done(k, when, fill, reason):
        # an open at or below the stop is no risk per share: the planned one (close - stop) stands in (#197)
        return Trade(s, day, cal.open(e), bar.open + slip, s.shares, s.stop,
                     bar.open - s.stop if bar.open > s.stop else s.close - s.stop, cal.days[k], when,
                     fill - slip, reason, 2 * costs.commission(s.shares))

    def gap(d, why, last):
        return TradeGap(s, d, why, day, last)

    if bar.open <= s.stop:
        if why := _slot(j, day)[1]:
            return gap(day, f"stop exit needs the adjusted bar of {day}: {why}", day)
        return done(e, cal.open(e), bar.open, "stop")
    k = e
    while True:
        if k >= len(cal.days) or cal.days[k] > data_end:
            return gap(data_end, OPEN_AT_END, data_end)
        d = cal.days[k]
        b, why = _slot(a, d)
        if why:
            return gap(d, why, d)
        if b.low <= s.stop:  # the stop is checked before the close-based exit
            if why := _slot(j, d)[1]:
                return gap(d, f"stop exit needs the adjusted bar of {d}: {why}", d)
            return done(k, cal.open(k), b.open, "stop") if b.open <= s.stop else done(k, cal.close(k), s.stop, "stop")
        window = [_slot(j, cal.days[m]) for m in range(k - TRAIL_SESSIONS, k + 1)]
        if bad := next((w for w in window if w[1]), None):
            return gap(d, f"trailing exit needs adjusted bars to {d}: {bad[1]}", d)
        if window[-1][0].close < min(w[0].close for w in window[:-1]):
            if k + 1 >= len(cal.days) or cal.days[k + 1] > data_end:
                return gap(data_end, OPEN_AT_END, data_end)
            nxt = a.get(cal.days[k + 1], [])  # the exit fills at the open: only that price must be usable
            if len(nxt) != 1 or nxt[0].open is None or nxt[0].open <= 0:
                return gap(cal.days[k + 1], "trailing exit at the next open: no single bar with an open", cal.days[k + 1])
            if why := _slot(j, cal.days[k + 1])[1]:
                return gap(cal.days[k + 1], f"trailing exit needs the adjusted bar of {cal.days[k + 1]}: {why}",
                           cal.days[k + 1])
            return done(k + 1, cal.open(k + 1), nxt[0].open, "trailing")
        k += 1


def _still_open(x: Trade | TradeGap, session: date, cal: Calendar) -> bool:
    """Whether the position is open at `session`'s close."""
    return x.last_exit_session >= session if isinstance(x, TradeGap) else x.exit_time > cal.close(cal.index(session))


def _holds(x: Trade | TradeGap, day: date) -> bool:
    """Whether a position still uses a slot when orders for `day`'s open are fixed (the prior close). Only a
    trailing exit at that open frees it: it was scheduled at that close. A stop gap at that open was not yet known."""
    if isinstance(x, TradeGap):
        return x.last_exit_session >= day
    return x.exit_session > day or (x.exit_session == day and (
        x.exit_reason != "trailing" or x.exit_time.astimezone(ET).time() > time(9, 30)))


def _finish(actual, adjusted, taken: Sequence[Trade | TradeGap], skipped, repeats, refused=()) -> Run:
    trades = [x for x in taken if isinstance(x, Trade)]
    trades, _, unknown, ambiguous = credit_dividends(trades, actual, adjusted)
    gaps = [x for x in taken if isinstance(x, TradeGap)]
    return Run(tuple(trades), tuple(skipped), tuple(x for x in gaps if x.reason != OPEN_AT_END),
               tuple(x for x in gaps if x.reason == OPEN_AT_END), tuple(repeats), tuple(refused),
               tuple(unknown), tuple(ambiguous))


def _setup(actual, adjusted, signals):
    cal = _calendar(actual, adjusted, extra=[x.session for x in signals])
    a = {sym: _by_day(bars) for sym, bars in actual.items()}
    j = {sym: _by_day(bars) for sym, bars in adjusted.items()}
    return cal, a, j, max((d for by in a.values() for d in by), default=date.min)


def simulate_trades(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                    signals: Sequence[Signal], costs: Costs) -> Run:
    """The every-signal run: every signal that is not a repeat becomes a trade or a reported skip."""
    cal, a, j, data_end = _setup(actual, adjusted, signals)
    taken: list[Trade | TradeGap] = []
    skipped, repeats = [], []
    for s in sorted(signals, key=lambda x: (x.session, x.symbol)):
        if any(_still_open(x, s.session, cal) for x in taken if x.signal.symbol == s.symbol):
            repeats.append(s)
            continue
        out = _trade(cal, a.get(s.symbol, {}), j.get(s.symbol, {}), s, costs, data_end)
        (skipped if isinstance(out, SkippedSignal) else taken).append(out)
    return _finish(actual, adjusted, taken, skipped, repeats)


def simulate_as_traded(actual: Mapping[str, Sequence[Bar]], adjusted: Mapping[str, Sequence[Bar]],
                       signals: Sequence[Signal], costs: Costs, max_per_exposure: int = MAX_PER_EXPOSURE) -> Run:
    """The capped run: at most `max_per_exposure` open per exposure, candidates ranked by 252-session return then
    alphabetically; refused candidates are returned with the limit. A signal is a repeat only while this run holds
    the fund, so a fund the limit refused can signal again."""
    cal, a, j, data_end = _setup(actual, adjusted, signals)
    taken: list[tuple[date, Trade | TradeGap]] = []
    skipped, repeats, refused = [], [], []
    for session in sorted({x.session for x in signals}):
        cands: list[Trade | TradeGap] = []
        for s in sorted((x for x in signals if x.session == session), key=lambda x: x.symbol):
            if any(_still_open(x, session, cal) for _, x in taken if x.signal.symbol == s.symbol):
                repeats.append(s)
                continue
            out = _trade(cal, a.get(s.symbol, {}), j.get(s.symbol, {}), s, costs, data_end)
            (skipped if isinstance(out, SkippedSignal) else cands).append(out)
        for c in sorted(cands, key=lambda c: (-c.signal.ret252, c.signal.symbol)):
            day = c.entry_session
            exposure = EXPOSURE[c.signal.symbol]
            # entries admitted at this same open count even if they stop out at it: that was unknown when orders were fixed
            held = [x for d, x in taken if (d == day or _holds(x, day)) and EXPOSURE[x.signal.symbol] == exposure]
            if len(held) >= max_per_exposure:
                refused.append((c, f"as-traded: {max_per_exposure} positions already open in exposure {exposure}"))
            else:
                taken.append((day, c))
    return _finish(actual, adjusted, [x for _, x in taken], skipped, repeats, refused)
