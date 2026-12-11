"""Strategy #4 ETF daily bars: fixed universe, 1999 warm-up, gap counts overall and on $10M-eligible days (#173)."""

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from barstore import daily, etf_daily_run as etf
from barstore.daily import load_daily
from tests.invariants.bar_builder import make_daily_bar, rebuild

REAL_SESSIONS = etf.sessions
NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
D = [date(2001, 12, 27), date(2001, 12, 28), date(2002, 1, 2), date(2002, 1, 3), date(2002, 1, 4), date(2002, 1, 7)]


def bar(d, close="10", volume="100"):
    c = Decimal(close)
    return make_daily_bar(d, c, c, c, c, Decimal(volume))


class Src:
    port = 4002

    def __init__(self, days, skip=(), dead=()):
        self.errors, self.calls, self.days, self.skip, self.dead = [], [], days, set(skip), set(dead)

    def accounts(self):
        return ["DU1"]

    def qualify(self, symbol):
        pass

    def fetch_daily_bars(self, symbol, what, start, end):
        self.calls.append((symbol, what, start, end))
        if symbol in self.dead:
            self.errors.append("200: No security definition has been found")
            return []
        return [bar(d) for d in self.days if start <= d <= end and (symbol, d) not in self.skip]


@pytest.fixture(autouse=True)
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("IBKR_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(etf, "REPORT", tmp_path / "r.md")
    monkeypatch.setattr(etf, "MANIFEST", tmp_path / "r.manifest.json")
    monkeypatch.setattr(etf, "sessions", lambda start, end: [d for d in D if start <= d <= end])
    monkeypatch.setattr(etf, "last_closed_session", lambda now: D[-1])
    monkeypatch.setattr(etf.time, "sleep", lambda s: None)


def _cli(monkeypatch, src):
    src.con_ids, src.close = {}, lambda: None
    monkeypatch.setattr(etf.ib_source, "IBSource", lambda port, cid: src)
    monkeypatch.setattr(daily, "PACE", 0.0)


def test_universe_is_the_33_fixed_funds():
    assert len(etf.FUNDS) == 33 and len(set(etf.FUNDS)) == 33
    assert {len(g) for g in etf.UNIVERSE.values()} == {5, 9, 10, 4}
    assert {"SPY", "XLY", "EWU", "EEM", "EFA", "EWS"} <= set(etf.FUNDS) and not {"XLRE", "XLC"} & set(etf.FUNDS)


def test_fetches_both_series_for_exactly_the_33_funds_from_the_1999_warmup(tmp_path, monkeypatch):
    src = Src(D)
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    assert {c[0] for c in src.calls} == set(etf.FUNDS) and len(src.calls) == 66
    assert {c[1] for c in src.calls} == {"TRADES", "ADJUSTED_LAST"}
    assert all(c[2] == date(1999, 1, 1) and c[3] == date(2002, 1, 7) for c in src.calls)
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert m["pooled"]["missing"] == 0 and m["bars_from"] == "1999-01-01"


def test_rerun_with_nothing_new_makes_no_request(monkeypatch):
    src = Src(D)
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    n = len(src.calls)
    etf.main(["--end", "2002-01-07"])
    assert len(src.calls) == n


def test_gaps_are_counted_from_2002_per_fund_and_pooled(tmp_path, monkeypatch):
    src = Src(D, skip=[("SPY", date(2001, 12, 28)), ("SPY", date(2002, 1, 3)), ("XLE", date(2002, 1, 4))])
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert m["per_fund"]["SPY"]["missing"] == 1  # the 2001 gap is warm-up, not counted
    assert m["per_fund"]["SPY"]["missing_sessions"] == ["2002-01-03"]
    assert m["pooled"]["fund_days"] == 33 * 4 and m["pooled"]["missing"] == 2
    assert m["pooled"]["missing_rate"] == pytest.approx(2 / 132) and m["within_gap_limit"] is False
    text = (tmp_path / "r.md").read_text()
    assert "2002-01-03" in text and "2002-01-04" in text and "split-adjusted as of the fetch date" in text
    assert "Nothing is filled" in text
    assert load_daily(daily.daily_store("SPY", "TRADES"))[0][1:] and \
        date(2002, 1, 3) not in {b.session for b in load_daily(daily.daily_store("SPY", "TRADES"))[0]}


PRE = [date.fromordinal(date(2001, 12, 27).toordinal() - i) for i in range(19, 0, -1)]  # 19 sessions of history
LONG = PRE + D  # the 20-session window needs 19 sessions before the first counted day


def _stats(volume_by_day, missing=(), adj_missing=()):
    trades = {d: bar(d, "10", volume_by_day[d]) for d in LONG if d not in missing}
    adj = {d: b for d, b in trades.items() if d not in adj_missing}
    return etf.fund_stats("AAA", LONG, stored=lambda s, w: trades if w == "TRADES" else adj)


def test_eligibility_boundary_is_exactly_10_million_dollars():
    exactly = _stats({d: "1000000" for d in LONG})  # 10 x 1,000,000 = $10,000,000
    below = _stats({d: "999999" for d in LONG})
    assert (exactly.eligible_days, below.eligible_days) == (4, 0)


def test_missing_rate_on_eligible_days_only_counts_eligible_fund_days():
    s = _stats({d: "1000000" for d in LONG}, adj_missing={date(2002, 1, 3)})
    assert (s.days, len(s.missing["either"]), s.eligible_days, s.eligible_missing) == (4, 1, 4, 1)
    thin = _stats({d: "10" for d in LONG}, adj_missing={date(2002, 1, 3)})
    assert (len(thin.missing["either"]), thin.eligible_days, thin.eligible_missing) == (1, 0, 0)


def test_incomplete_liquidity_window_is_unknown_not_eligible():
    # 19 absent sessions + one $10M day would average $10M over fewer than 20 sessions: must not qualify
    s = _stats({d: "1000000" for d in LONG}, missing=set(LONG[:-1]) - {D[2]})
    assert s.eligible_days == 0 and s.eligibility_unknown_days == s.days == 4
    gap = _stats({d: "1000000" for d in LONG}, missing={date(2002, 1, 3)})  # TRADES gap inside later windows
    assert gap.eligible_days == 1 and gap.eligibility_unknown_days == 3  # only 2002-01-02 has a full window


def test_unusable_bars_count_as_missing(monkeypatch):
    no_open, no_vol = rebuild(bar(D[2]), open=None), rebuild(bar(D[3]), volume=None)
    assert not etf._usable(no_open, "ADJUSTED_LAST") and not etf._usable(no_open, "TRADES")
    assert not etf._usable(no_vol, "TRADES") and etf._usable(no_vol, "ADJUSTED_LAST")
    assert etf._usable(bar(D[2]), "TRADES")


def test_real_calendar_covers_the_full_history():
    days = REAL_SESSIONS(date(1999, 1, 1), date(2026, 12, 4))
    assert days[0] == date(1999, 1, 4) and days[-1] == date(2026, 12, 4) and len(days) > 6900
    assert date(2002, 1, 2) in days and date(2001, 9, 10) in days and date(2001, 9, 11) not in days


def test_universe_is_exactly_the_approved_list():
    approved = ("SPY MDY DIA QQQ IWM XLB XLE XLF XLI XLK XLP XLU XLV XLY EWO EWK EWQ EWG EWI EWN EWP EWD EWL EWU "
                "EWA EWH EWJ EWM EWS EWC EWW EFA EEM").split()
    assert etf.FUNDS == sorted(approved) and len(approved) == 33


def test_first_and_last_bar_are_bounded_to_the_pinned_period():
    late = date(2002, 1, 8)
    trades = {d: bar(d) for d in D + [late]}
    st = etf.fund_stats("AAA", D, stored=lambda s, w: trades)
    assert st.last_bar == D[-1] and not st.missing["either"]


def test_timeout_or_report_only_is_unverified_not_closed_or_unservable():
    st = etf.FundStats("AAA")
    st.last_bar = None
    etf.mark_problems([st], [etf.SymbolRun("AAA", error="timeout")], D)
    assert st.problem.startswith("unverified") and "timeout" in st.problem
    st.problem = None
    etf.mark_problems([st], [], D)
    assert st.problem.startswith("unverified") and "report only" in st.problem
    old = etf.FundStats("BBB")
    old.last_bar = D[0]
    etf.mark_problems([old], [etf.SymbolRun("BBB", error="timeout")], D)
    assert old.problem.startswith("unverified") and "closed" in old.problem and not old.problem.startswith("closed")


def test_out_of_range_bars_are_reported(tmp_path, monkeypatch):
    src = Src(D + [date(2002, 1, 8)])
    src.fetch_daily_bars = lambda symbol, what, start, end: [bar(d) for d in src.days]  # IBKR ignores --end
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert m["out_of_range_bars_not_stored"] and "outside the requested range" in (tmp_path / "r.md").read_text()


def test_eligibility_window_is_the_20_sessions_ending_at_t():
    days = [date.fromordinal(date(2002, 1, 2).toordinal() - 19 + i) for i in range(40)]  # 19 warm-up + 21 counted
    vols = {d: Decimal(0) for d in days}
    vols[days[19]] = Decimal(200_000_000)  # one huge day: mean over 20 sessions = $10M exactly while it is in the window
    trades = {d: make_daily_bar(d, Decimal(1), Decimal(1), Decimal(1), Decimal(1), vols[d]) for d in days}
    s = etf.fund_stats("AAA", days, stored=lambda sym, w: trades)
    # days[19..38] have it in their window (T-19..T); days[39] does not
    assert (s.days, s.eligible_days) == (21, 20)


def test_unservable_fund_is_listed_with_its_reason_and_counted_missing(tmp_path, monkeypatch):
    src = Src(D, dead=["EWO"])
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert "200:" in m["problem_funds"]["EWO"] and m["per_fund"]["EWO"]["missing"] == 4
    assert "EWO: unservable" in (tmp_path / "r.md").read_text()


def test_closed_fund_is_listed_with_its_last_bar(tmp_path, monkeypatch):
    src = Src(D, skip=[("EWK", d) for d in D[3:]])
    monkeypatch.setattr(etf, "CLOSED_AFTER", 2)  # the toy calendar has only 6 sessions
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    m = json.loads((tmp_path / "r.manifest.json").read_text())
    assert m["problem_funds"]["EWK"].startswith("closed: last bar 2002-01-02")


def test_sp500_series_and_report_are_left_untouched(tmp_path, monkeypatch):
    sp = tmp_path / "AAPL_daily_trades.parquet"
    daily.save_daily(sp, "AAPL", "TRADES", [bar(D[2])], (D[0], D[-1]), NOW)
    before = sp.read_bytes()
    real = etf.Path(etf.__file__).resolve().parent.parent / "docs" / "reports"
    snap = {p.name: p.read_bytes() for p in real.glob("93-daily-bars.*")}
    src = Src(D)
    _cli(monkeypatch, src)
    etf.main(["--end", "2002-01-07"])
    assert sp.read_bytes() == before and "AAPL" not in {c[0] for c in src.calls}
    assert snap and snap == {p.name: p.read_bytes() for p in real.glob("93-daily-bars.*")}
    assert etf.REPORT.name != "93-daily-bars.md"


def test_report_files_are_this_issues_own():
    import importlib
    mod = importlib.reload(etf)
    assert mod.REPORT.name == "173-etf-daily-bars.md" and mod.MANIFEST.name == "173-etf-daily-bars.manifest.json"


def test_end_must_be_a_closed_session():
    with pytest.raises(SystemExit, match="not a closed session"):
        etf.main(["--end", "2002-01-08", "--report"])
