"""Strategy #5 cross-asset daily bars: 16 funds, gaps from each fund's first bar, Strategy #4 files untouched (#215)."""

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from barstore import cross_asset_daily_run as ca, daily, etf_daily_run as etf
from barstore.daily import daily_store, load_daily
from tests.invariants.bar_builder import make_daily_bar

NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
D = [date(2002, 1, 2), date(2002, 1, 3), date(2002, 1, 4), date(2002, 1, 7)]


def bar(d, volume="1000000"):
    c = Decimal("10")
    return make_daily_bar(d, c, c, c, c, Decimal(volume))


class Src:
    port = 4002

    def __init__(self, days, start_of=None, skip=()):
        self.errors, self.calls, self.days, self.skip = [], [], days, set(skip)
        self.start_of = start_of or {}

    def accounts(self):
        return ["DU1"]

    def qualify(self, symbol):
        pass

    def fetch_daily_bars(self, symbol, what, start, end):
        self.calls.append((symbol, what, start, end))
        first = self.start_of.get(symbol, D[0])
        return [bar(d) for d in self.days if start <= d <= end and d >= first and (symbol, d) not in self.skip]


@pytest.fixture(autouse=True)
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ca, "REPORT", tmp_path / "r.md")
    monkeypatch.setattr(ca, "MANIFEST", tmp_path / "r.manifest.json")
    monkeypatch.setattr(ca, "sessions", lambda start, end: [d for d in D if start <= d <= end])
    monkeypatch.setattr(ca, "last_closed_session", lambda now: D[-1])
    monkeypatch.setattr(daily, "PACE", 0.0)


def _cli(monkeypatch, src):
    src.con_ids, src.close = {}, lambda: None
    seen = {}
    monkeypatch.setattr(ca.ib_source, "IBSource", lambda port, cid: seen.update(port=port) or src)
    return seen


def test_universe_is_the_16_funds():
    assert ca.FUNDS == sorted("SPY IWM EFA EEM SHY IEF TLT TIP AGG LQD GLD DBC USO UUP FXE FXY".split())


def test_missing_bars_counted_per_fund_from_its_first_bar_and_never_filled(tmp_path, monkeypatch):
    src = Src(D, start_of={"FXY": D[2]}, skip=[("SPY", D[1])])
    _cli(monkeypatch, src)
    ca.main(["--end", "2002-01-07", "--port", "4002"])
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert m["per_fund"]["FXY"]["days"] == 2 and m["per_fund"]["FXY"]["missing"] == 0  # launched later: not missing
    assert m["per_fund"]["FXY"]["first_bar"] == "2002-01-04"
    assert m["per_fund"]["SPY"]["missing_sessions"] == ["2002-01-03"] and m["per_fund"]["SPY"]["days"] == 4
    assert m["pooled"]["fund_days"] == 15 * 4 + 2 and m["pooled"]["missing"] == 1
    assert "eligible_missing" in m["pooled"] and "Nothing is filled" in (tmp_path / "r.md").read_text()
    stored = {b.session for b in load_daily(daily_store("SPY", "TRADES"))[0]}
    assert D[1] not in stored


def test_eligible_fund_day_gap_is_counted_separately():
    days = [date.fromordinal(date(2002, 1, 2).toordinal() + i) for i in range(25)]
    trades = {d: bar(d) for d in days}
    adj = {d: b for d, b in trades.items() if d != days[22]}
    st = ca.fund_stats("AAA", days, stored=lambda s, w: trades if w == "TRADES" else adj)
    assert (st.days, len(st.missing["either"]), st.eligible_missing) == (25, 1, 1)


def test_stored_fund_gets_only_missing_sessions_and_etf_files_are_untouched(tmp_path, monkeypatch):
    for w in ("TRADES", "ADJUSTED_LAST"):
        daily.save_daily(daily_store("SPY", w), "SPY", w, [bar(d) for d in D], (date(1999, 1, 1), D[-1]), NOW)
    src = Src(D)
    _cli(monkeypatch, src)
    etf_files = {p.name: p.read_bytes() for p in (etf.REPORT.parent).glob("173-etf-daily-bars.*")}
    ca.main(["--end", "2002-01-07"])
    assert "SPY" not in {c[0] for c in src.calls} and len(src.calls) == 15 * 2  # SPY fully covered: no request
    assert all(c[2] == date(1990, 1, 1) for c in src.calls)  # new funds start before launch
    assert etf_files == {p.name: p.read_bytes() for p in etf.REPORT.parent.glob("173-etf-daily-bars.*")}
    assert ca.REPORT.name == "r.md" and etf.REPORT != ca.REPORT
    import importlib
    mod = importlib.reload(ca)
    assert mod.REPORT.name == "215-cross-asset-daily-bars.md" and mod.REPORT != etf.REPORT and mod.MANIFEST != etf.MANIFEST


def test_stored_fund_extends_from_its_stored_start(monkeypatch):
    for w in ("TRADES", "ADJUSTED_LAST"):
        daily.save_daily(daily_store("SPY", w), "SPY", w, [bar(d) for d in D[:2]], (date(1999, 1, 1), D[1]), NOW)
    src = Src(D)
    _cli(monkeypatch, src)
    ca.main(["--end", "2002-01-07"])
    spy = [c for c in src.calls if c[0] == "SPY"]
    assert spy and all(c[2] == date(1999, 1, 1) and c[3] == D[-1] for c in spy)


def test_connects_on_the_paper_port_read_only(monkeypatch):
    src = Src(D)
    seen = _cli(monkeypatch, src)
    ca.main(["--end", "2002-01-07", "--port", "4002"])
    assert seen["port"] == 4002
    import ast, inspect
    from barstore import ib_source
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(ib_source))) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "connect"]
    assert calls and all(any(k.arg == "readonly" and k.value.value is True for k in c.keywords) for c in calls)
