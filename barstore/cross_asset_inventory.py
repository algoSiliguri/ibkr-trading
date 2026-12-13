"""Cross-asset ETF history inventory (#198): what IBKR can supply for a candidate universe. Availability and metadata
only; no strategy signal or return.

    uv run python -m barstore.cross_asset_inventory [--port 4002]

Read-only (paper port and accounts only). Missing or refused data is reported per symbol, never filled.
"""

import argparse
import json
import statistics
import sys
from datetime import date
from decimal import Decimal

CLIENT_ID = 98  # runs use 17-21; the gateway probe owns 97
UNIVERSE = {  # illustrative candidates, not a fixed Strategy #5 universe
    "Equities": ["SPY", "IWM", "EFA", "EEM"],
    "Bonds": ["SHY", "IEF", "TLT", "TIP", "AGG", "LQD"],
    "Gold": ["GLD"],
    "Commodities": ["DBC", "USO"],
    "Currencies": ["UUP", "FXE", "FXY"],
}
HISTORY_START = date(1990, 1, 1)
WINDOW = 20
YEAR_SESSIONS = 252
ATR_DAYS = 14
RISK = Decimal(100)
ATR_STOP = Decimal(2)
RATIO_TOLERANCE = Decimal("0.0001")  # relative spread of adj/trades below this is rounding, not distributions


def _iso(d):
    return d.isoformat() if d else None


def _usable(bars):
    return [b for b in bars if b.close is not None]


def _ratio_changes(trades, adjusted):
    adj = {b.session: b.close for b in _usable(adjusted)}
    ratios = [adj[b.session] / b.close for b in _usable(trades) if b.session in adj and b.close]
    if len(ratios) < 2:
        return None
    return (max(ratios) - min(ratios)) / max(ratios) > RATIO_TOLERANCE


def _median_dollar_volume(trades):
    t = [b for b in _usable(trades) if b.volume is not None][-YEAR_SESSIONS:]
    if len(t) < WINDOW:
        return None
    sums = [sum(b.close * b.volume for b in t[i:i + WINDOW]) for i in range(len(t) - WINDOW + 1)]
    return statistics.median(sums)


def _capital(trades):
    t = [b for b in trades if None not in (b.high, b.low, b.close)]
    if len(t) < ATR_DAYS + 1:
        return None
    trs = [max(b.high - b.low, abs(b.high - p.close), abs(b.low - p.close)) for p, b in zip(t, t[1:])]
    atr = sum(trs[-ATR_DAYS:]) / ATR_DAYS
    if atr == 0:
        return None
    return RISK / (ATR_STOP * atr) * t[-1].close


def inventory(src, groups, today=None):
    today = today or date.today()
    symbols = {}
    for sym in sorted({s for g in groups.values() for s in g}):
        row = {"contract": None, "trades_first": None, "adjusted_first": None, "both_first": None, "missing": [],
               "distributions_reflected": None, "median_20d_dollar_volume": None, "capital_for_100_risk": None,
               "error": None}
        symbols[sym] = row
        try:
            row["contract"] = src.describe(sym)
            series = {w: _usable(src.fetch_daily_bars(sym, w, HISTORY_START, today))
                      for w in ("TRADES", "ADJUSTED_LAST")}
        except Exception as e:  # refused or unavailable: report it for this symbol and go on
            row["error"] = f"{type(e).__name__}: {e}"
            row["missing"] = ["TRADES", "ADJUSTED_LAST"]
            continue
        row["missing"] = [w for w, b in series.items() if not b]
        t, a = series["TRADES"], series["ADJUSTED_LAST"]
        row["trades_first"] = _iso(t[0].session) if t else None
        row["adjusted_first"] = _iso(a[0].session) if a else None
        if t and a:
            row["both_first"] = _iso(max(t[0].session, a[0].session))
            row["distributions_reflected"] = _ratio_changes(t, a)
        if t:
            dv, cap = _median_dollar_volume(t), _capital(t)
            row["median_20d_dollar_volume"] = None if dv is None else str(dv.quantize(Decimal(1)))
            row["capital_for_100_risk"] = None if cap is None else str(cap.quantize(Decimal(1)))
    out = {}
    for name, members in groups.items():
        firsts = [symbols[s]["both_first"] for s in members]
        out[name] = {"members": members,
                     "earliest_all_members_both": None if None in firsts else max(firsts),
                     "members_missing_a_series": [s for s in members if symbols[s]["both_first"] is None]}
    return {"symbols": symbols, "groups": out}


class _Source:
    """Adapts IBSource: contract description plus its daily-bar fetch."""

    def __init__(self, ib):
        self.ib = ib

    def describe(self, symbol):
        self.ib.qualify(symbol)
        c = self.ib._contracts[symbol]
        return f"conId={c.conId} {c.symbol} {c.primaryExchange or c.exchange} {c.currency}"

    def fetch_daily_bars(self, symbol, what, start, end):
        return self.ib.fetch_daily_bars(symbol, what, start, end)


def run(port: int = 4002):
    from barstore.ib_source import IBSource
    ib = IBSource(port, CLIENT_ID)  # refuses non-paper ports/accounts; connects readonly=True
    try:
        return inventory(_Source(ib), UNIVERSE)
    finally:
        ib.close()


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=4002)
    print(json.dumps(run(p.parse_args().port), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
