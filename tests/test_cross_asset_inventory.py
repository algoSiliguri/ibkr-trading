"""Cross-asset ETF inventory probe (#198): availability and metadata only, read-only."""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from barstore import cross_asset_inventory as inv
from barstore.daily import ContractUnavailable
from tests.invariants.bar_builder import make_daily_bar, rebuild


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
    def __init__(self, data, refused=(), raises=(), ib_errors=None):
        self.data, self.refused, self.calls = data, set(refused), []
        self.raises, self.ib_errors = set(raises), ib_errors or {}
        self.errors = []

    def describe(self, symbol):
        if symbol in self.refused:
            raise ContractUnavailable("no security definition", [])
        return f"{symbol}@SMART/USD"

    def fetch_daily_bars(self, symbol, what, start, end):
        self.calls.append((symbol, what))
        if (symbol, what) in self.raises:
            raise RuntimeError("request refused")
        if (symbol, what) in self.ib_errors:
            self.errors.append(self.ib_errors[(symbol, what)])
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


def _overlap_data(spec):
    d = {}
    for sym, t0, a0 in spec:
        d[(sym, "TRADES")] = bars(t0, 60)
        d[(sym, "ADJUSTED_LAST")] = bars(a0, 60)
    return d


def test_group_earliest_is_latest_of_member_earliest_dates():  # AC3
    d = _overlap_data([("AAA", date(2010, 1, 1), date(2010, 1, 21)), ("BBB", date(2010, 1, 11), date(2010, 1, 1))])
    r = inv.inventory(Fake(d), {"Equities": ["AAA", "BBB"]}, today=date(2020, 3, 1))
    assert r["symbols"]["AAA"]["both_first"] == "2010-01-21"
    assert r["symbols"]["BBB"]["both_first"] == "2010-01-11"
    assert r["groups"]["Equities"]["earliest_all_members_both"] == "2010-01-21"


def test_series_that_never_overlap_have_no_both_date():
    d = _overlap_data([("AAA", date(2010, 1, 1), date(2015, 1, 1))])
    r = inv.inventory(Fake(d), {"G": ["AAA"]}, today=date(2020, 3, 1))
    assert r["symbols"]["AAA"]["both_first"] is None
    assert r["groups"]["G"]["earliest_all_members_both"] is None


def test_members_without_common_coverage_give_no_group_date():
    d = _overlap_data([("AAA", date(2010, 1, 1), date(2010, 1, 1)), ("BBB", date(2015, 1, 1), date(2015, 1, 1))])
    r = inv.inventory(Fake(d), {"G": ["AAA", "BBB"]}, today=date(2020, 3, 1))
    assert r["groups"]["G"]["earliest_all_members_both"] is None


def test_one_series_failing_keeps_the_other():
    d = _overlap_data([("AAA", date(2010, 1, 1), date(2010, 1, 1))])
    r = inv.inventory(Fake(d, raises=[("AAA", "ADJUSTED_LAST")]), {"G": ["AAA"]}, today=date(2020, 3, 1))
    a = r["symbols"]["AAA"]
    assert a["trades_first"] == "2010-01-01" and a["missing"] == ["ADJUSTED_LAST"]
    assert "ADJUSTED_LAST" in a["error"] and "request refused" in a["error"]
    r = inv.inventory(Fake(d, raises=[("AAA", "TRADES")]), {"G": ["AAA"]}, today=date(2020, 3, 1))
    assert r["symbols"]["AAA"]["adjusted_first"] == "2010-01-01"


def test_ibkr_recorded_errors_are_attached_to_the_series():
    f = Fake({}, ib_errors={("AAA", "TRADES"): "162 timed out"})
    r = inv.inventory(f, {"G": ["AAA"]}, today=date(2020, 3, 1))
    a = r["symbols"]["AAA"]
    assert "TRADES: 162 timed out" in a["error"] and a["missing"] == ["TRADES", "ADJUSTED_LAST"]


def test_unusable_and_duplicate_bars_are_reported():
    t = bars(date(2020, 1, 1), 30)
    t[3] = rebuild(t[3], open=None, high=None, low=None, close=None, volume=None)
    t.append(t[5])
    r = inv.inventory(Fake({("AAA", "TRADES"): t}), {"G": ["AAA"]}, today=date(2020, 3, 1))
    issues = " ".join(r["symbols"]["AAA"]["data_issues"])
    assert "TRADES" in issues and "no close" in issues and "duplicate" in issues


def test_latest_bar_missing_high_low_does_not_silently_use_older_close():
    t = bars(date(2020, 1, 1), 30)
    t[-1] = rebuild(t[-1], high=None)
    r = inv.inventory(Fake({("AAA", "TRADES"): t}), {"G": ["AAA"]}, today=date(2020, 3, 1))
    a = r["symbols"]["AAA"]
    assert a["capital_for_100_risk"] is None and any("latest" in x for x in a["data_issues"])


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
    assert r["symbols"]["AAA"]["median_20d_dollar_volume"] == "100000"  # $100 x 1,000 shares a day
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


def test_dollar_volume_is_the_median_of_20_session_daily_averages():
    # 20 sessions at $100 x 1,000 then one at $100 x 3,000: the two 20-session windows average
    # $100,000 and $110,000 a day, so the median is $105,000 (a 20-session total would be 20x that)
    start = date(2019, 1, 1)
    t = bars(start, 20, vol=1000) + bars(start + timedelta(days=20), 1, vol=3000)
    r = inv.inventory(Fake({("AAA", "TRADES"): t, ("AAA", "ADJUSTED_LAST"): t}), {"G": ["AAA"]},
                      today=start + timedelta(days=21))
    assert Decimal(r["symbols"]["AAA"]["median_20d_dollar_volume"]) == Decimal(105000)
