"""Cross-asset ETF inventory probe (#198): availability and metadata only, read-only."""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from barstore import cross_asset_inventory as inv
from tests.invariants.bar_builder import make_daily_bar


def bars(start, n, close=100, vol=1000, adj=None):
    out = []
    for i in range(n):
        d = start + timedelta(days=i)
        c = Decimal(close)
        if adj is None:
            out.append(make_daily_bar(d, c, c + 1, c - 1, c, Decimal(vol)))
        else:  # an adjusted series: the probe reads only its close
            a = Decimal(adj(i))
            out.append(make_daily_bar(d, a, a, a, a, Decimal(vol)))
    return out


class Fake:
    def __init__(self, data, refused=()):
        self.data, self.refused, self.calls = data, set(refused), []

    def describe(self, symbol):
        if symbol in self.refused:
            raise RuntimeError("no security definition")
        return f"{symbol}@SMART/USD"

    def fetch_daily_bars(self, symbol, what, start, end):
        self.calls.append((symbol, what))
        return self.data.get((symbol, what), [])


GROUPS = {"Equities": ["AAA", "BBB"], "Gold": ["GLD"]}


def test_symbol_without_adjusted_history_is_reported_missing_not_dropped_or_filled():  # AC2
    src = Fake({("AAA", "TRADES"): bars(date(2020, 1, 1), 30), ("BBB", "TRADES"): bars(date(2020, 1, 1), 30),
                ("BBB", "ADJUSTED_LAST"): bars(date(2020, 1, 1), 30)})
    r = inv.inventory(src, GROUPS, today=date(2020, 3, 1))
    a = r["symbols"]["AAA"]
    assert a["missing"] == ["ADJUSTED_LAST"] and a["adjusted_first"] is None and a["trades_first"] == "2020-01-01"
    assert a["distributions_reflected"] is None
    assert set(r["symbols"]) == {"AAA", "BBB", "GLD"}
    assert r["symbols"]["GLD"]["missing"] == ["TRADES", "ADJUSTED_LAST"]
    assert r["groups"]["Equities"]["earliest_all_members_both"] is None  # AAA lacks a series: not filled


def test_refused_contract_is_reported_per_symbol():
    r = inv.inventory(Fake({}, refused=["GLD"]), GROUPS, today=date(2020, 3, 1))
    assert "no security definition" in r["symbols"]["GLD"]["error"]


def test_group_earliest_is_latest_of_member_earliest_dates():  # AC3
    d = {}
    for sym, t0, a0 in [("AAA", date(2010, 1, 1), date(2012, 1, 1)), ("BBB", date(2015, 1, 1), date(2011, 1, 1))]:
        d[(sym, "TRADES")] = bars(t0, 5)
        d[(sym, "ADJUSTED_LAST")] = bars(a0, 5)
    r = inv.inventory(Fake(d), {"Equities": ["AAA", "BBB"]}, today=date(2020, 3, 1))
    assert r["symbols"]["AAA"]["both_first"] == "2012-01-01"
    assert r["symbols"]["BBB"]["both_first"] == "2015-01-01"
    assert r["groups"]["Equities"]["earliest_all_members_both"] == "2015-01-01"


def test_ratio_change_dollar_volume_and_capital():
    start = date(2019, 1, 1)
    t = bars(start, 400, close=100, vol=1000)
    a = bars(start, 400, close=100, adj=lambda i: 50 + i * Decimal("0.01"))
    flat = bars(start, 400, close=100)
    r = inv.inventory(Fake({("AAA", "TRADES"): t, ("AAA", "ADJUSTED_LAST"): a,
                            ("BBB", "TRADES"): t, ("BBB", "ADJUSTED_LAST"): flat}),
                      {"G": ["AAA", "BBB"]}, today=start + timedelta(days=400))
    assert r["symbols"]["AAA"]["distributions_reflected"] is True
    assert r["symbols"]["BBB"]["distributions_reflected"] is False
    assert r["symbols"]["AAA"]["median_20d_dollar_volume"] == str(20 * 100 * 1000)
    # true range is 2 on every bar (high-low), so ATR 2, stop 4, 25 shares at 100
    assert r["symbols"]["AAA"]["capital_for_100_risk"] == "2500"


def test_probe_connects_read_only_on_paper_and_makes_no_order_call(monkeypatch):  # AC4
    seen = {}

    class FakeIB:
        def __init__(self):
            from ib_async import IB
            self.errorEvent = IB().errorEvent
            self.requestTimeoutEvent = IB().requestTimeoutEvent

        def connect(self, host, port, **kw):
            seen.update(port=port, **kw)

        def managedAccounts(self):
            return ["DU123"]

        def disconnect(self):
            seen["closed"] = True

        def __getattr__(self, name):
            assert "order" not in name.lower(), name
            raise AttributeError(name)

    monkeypatch.setattr("barstore.ib_source.IB", FakeIB)
    monkeypatch.setattr(inv, "inventory", lambda src, groups, today=None: {"symbols": {}, "groups": {}})
    inv.run(4002)
    assert seen["port"] == 4002 and seen["readonly"] is True and seen["clientId"] == inv.CLIENT_ID
    assert inv.CLIENT_ID not in (17, 18, 19, 20, 21, 97) and seen["closed"]


def test_allowlist_has_cross_asset_inventory_target():  # AC1
    allow = json.loads((Path(__file__).resolve().parent.parent / "scripts" / "run_allowlist.json").read_text())
    assert allow["cross-asset-inventory"] == {
        "command": ["uv", "run", "python", "-m", "barstore.cross_asset_inventory"], "args": ["--port", "4002"]}
