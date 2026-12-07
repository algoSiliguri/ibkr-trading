"""Daily-bar fixtures for strategy #2 (shared by tests/test_pullback.py and tests/invariants/test_s2_invariants.py).

A steady uptrend (+0.10 a day, every bar 2 wide, so ATR is exactly 2) followed by a two-day drop of `dip` into
day T, which makes the 2-day RSI very low while the close stays above its 200-day average. Days after T are flat at
T's close unless overridden. With the defaults T's stop is close - 4 and the size is 25 shares.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal as D

from barstore.bars import Bar
from tests.invariants.bar_builder import make_bar
from barstore.report import ET
from research.pullback import make_calendar

HISTORY = 260  # sessions up to and including T
AFTER = 10
T_MON = date(2025, 6, 9)  # entry Tue 10; sessions Tue-Fri; the 4th session and the week's last coincide
T_FRI = date(2025, 6, 6)  # entry Mon 9; the 4th session is Thu 12
T_WED = date(2025, 6, 11)  # entry Thu 12; Friday rule on Fri 13
T_THU = date(2025, 6, 12)  # entry would be Friday
T_GOOD_FRIDAY_WEEK = date(2025, 4, 15)  # entry Wed 16; Friday 18 is a holiday: the week ends Thu 17


def bar(d: date, o, h, low, c, volume=1_000_000) -> Bar:
    o, h, low, c = (D(str(x)) for x in (o, h, low, c))
    return make_bar(datetime(d.year, d.month, d.day, tzinfo=ET), o, h, low, c, D(volume), barCount=1)


class Market:
    def __init__(self, T: date, *, base=100, step="0.1", dip=2, volume=1_000_000, wide: int = 0, wide_days: int = 0):
        cal = make_calendar(T - timedelta(days=500), T + timedelta(days=40))
        self.T = T
        self.days = [d for d in cal.days if d <= T][-HISTORY:]
        self.after = [d for d in cal.days if d > T][:AFTER]
        step, dip = D(str(step)), D(str(dip))
        self.rows: dict[date, tuple] = {}
        prev = D(str(base))
        for i, d in enumerate(self.days):
            if i < len(self.days) - 2:
                c = D(str(base)) + step * i
                w = wide if len(self.days) - 2 - wide_days <= i else 1
                self.rows[d] = (prev, c + w, c - w, c)
            else:  # the two-day drop: open at the previous close, high = open, low = close
                c = prev - dip
                self.rows[d] = (prev, prev, c, c)
            prev = c
        self.close = prev
        for d in self.after:
            self.rows[d] = (prev, prev, prev, prev)
        self.volume = volume
        self.t_close = prev

    def day(self, n: int) -> date:
        """Session T+n (n >= 1) or, for n <= 0, T-n sessions back."""
        return self.after[n - 1] if n > 0 else self.days[len(self.days) - 1 + n]

    def set(self, d: date, o=None, h=None, low=None, c=None):
        old = self.rows[d]
        self.rows[d] = tuple(D(str(n)) if n is not None else x for n, x in zip((o, h, low, c), old))
        return self

    def drop(self, d: date):
        self.rows.pop(d)
        return self

    def bars(self, shift=0) -> list[Bar]:
        return [bar(d, o + shift, h + shift, low + shift, c + shift, self.volume) for d, (o, h, low, c) in sorted(self.rows.items())]

    def actual(self, symbol="XYZ"):
        return {symbol: self.bars()}

    def adjusted(self, symbol="XYZ", shift=0, history=0):
        """Dividend-adjusted bars: `shift` moves every bar, `history` only the bars before the two-day drop."""
        keep = {self.days[-2], self.days[-1], *self.after}
        return {symbol: [b for b in (bar(d, *(x + (0 if d in keep else history) + shift for x in r), self.volume)
                                     for d, r in sorted(self.rows.items()))]}


def members(_symbol, _day) -> bool:
    return True
