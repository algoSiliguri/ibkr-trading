"""Strategy #3 verdict run (PRODUCT.md "Decision rules (strategy #3 verdict)"): rules on small fixtures, expected values by hand."""

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D
from types import SimpleNamespace as NS

import exchange_calendars as xc
import pytest

import research.s3_verdict as v
from barstore.report import ET
from research.trades import load_costs
from tests.invariants.bar_builder import rebuild
from tests.invariants.bars import NEW_YORK, bar

COSTS = load_costs(3)
SESSIONS = tuple(d.date() for d in xc.get_calendar("XNYS").sessions_in_range("2024-07-01", "2025-06-30"))
T = date(2025, 6, 12)  # breakout close; entry T+1 open 100
HELDOUT = date(2025, 6, 20)
SPELLS = [("XYZ", None, None)]


def daily(s, o, h, low, c):
    return rebuild(bar(datetime.combine(s, time(), NEW_YORK), *map(D, (o, h, low, c))), volume=D(1_000_000))


def market(crash_on=None, symbol="XYZ"):
    """200 flat sessions at 100 (range 99-101), breakout close on T (range 99-104); from `crash_on` the low drops through the stop."""
    i = SESSIONS.index(T)
    actual, adjusted = [], []
    for s in SESSIONS[i - 199:]:
        if s > T and s < HELDOUT:
            low = 90 if s == crash_on else 99
            actual.append(daily(s, 100, 101, low, 100))
            adjusted.append(daily(s, 100, 101, low, 100))
        elif s <= T:
            p = 100 if s < T else 103
            a = (100, 101, 99, p) if s < T else (100, 104, 99, 103)
            actual.append(daily(s, *a))
            adjusted.append(daily(s, *a))
    return {symbol: actual}, {symbol: adjusted}


def run(actual, adjusted, spells=SPELLS, not_servable=None, span=(T, date(2025, 6, 19))):
    return v.analyze(actual, adjusted, spells, not_servable or {}, span, HELDOUT, COSTS, resamples=200)


def fake(r, session, exit_=None):
    sig = NS(session=session, symbol="S")
    x = exit_ or session
    t = datetime(x.year, x.month, x.day, 16, tzinfo=ET)
    return NS(net_r=r, signal=sig, entry_session=session, exit_session=x, exit_time=t, entry_time=t)


def ok_data(**kw):
    return {"missing_bar_share": 0.0, **kw}


def ok_surv(**kw):
    return {"not_servable_share": 0.0, "not_servable_member_days": 0, "fill_in": {"passes": True}, **kw}


GOOD = {"trades": 200, "average_r": 0.2, "ci_low": 0.05, "average_r_at_0_02": 0.1}
GOOD_AT = {"max_drawdown_r": 10.0, "longest_losing_streak": 5}


# --- the verdict rule ---------------------------------------------------------------------------------------------


def test_edge_needs_every_part_and_no_edge_names_the_first_failure():
    assert v.decide(GOOD, GOOD_AT, ok_surv(), ok_data())["verdict"] == "Edge"
    for change, text in (({"average_r": 0.09}, "below +0.10"), ({"ci_low": 0.0}, "lower bound"),
                         ({"average_r_at_0_02": 0.0}, "$0.02")):
        d = v.decide({**GOOD, **change}, GOOD_AT, ok_surv(), ok_data())
        assert d["verdict"] == "No edge" and text in d["rule"]
    for at, text in (({"max_drawdown_r": 20.5}, "drawdown"), ({"longest_losing_streak": 13}, "streak")):
        d = v.decide(GOOD, {**GOOD_AT, **at}, ok_surv(), ok_data())
        assert d["verdict"] == "No edge" and text in d["rule"]


def test_no_hard_survivorship_ceiling_only_the_fill_in_gates():
    assert v.decide(GOOD, GOOD_AT, ok_surv(not_servable_share=0.0662, not_servable_member_days=999), ok_data())["verdict"] == "Edge"
    d = v.decide(GOOD, GOOD_AT, ok_surv(fill_in={"passes": False}), ok_data())
    assert d["verdict"] == "No verdict" and "-1R" in d["rule"]


def test_missing_bars_over_one_percent_and_few_trades_give_no_verdict():
    assert v.decide(GOOD, GOOD_AT, ok_surv(), ok_data(missing_bar_share=0.01))["verdict"] == "Edge"
    d = v.decide(GOOD, GOOD_AT, ok_surv(), ok_data(missing_bar_share=0.0101))
    assert d["verdict"] == "No verdict" and "missing daily bars" in d["rule"]
    d = v.decide({**GOOD, "trades": 99}, GOOD_AT, ok_surv(), ok_data())
    assert d["verdict"] == "No verdict" and "99 of 100" in d["rule"]


def test_there_is_no_earnings_gate():
    assert not hasattr(v, "THIN_EARNINGS_LIMIT")
    assert "earnings" not in json.dumps(v.decide(GOOD, GOOD_AT, ok_surv(), ok_data()))


# --- the run on a hand-built market -------------------------------------------------------------------------------


def test_stop_trade_is_measured_by_hand():
    actual, adjusted = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    rep = run(actual, adjusted)
    m = rep["every_signal"]
    # ATR = (13 x 2 + 5) / 14 = 31/14 (T's range is 99-104), stop = 103 - 31/7, 22 shares, risk = 100 - stop per share;
    # entry 100.01 (open + $0.01), exit at the stop less $0.01, commission 2 x 0.35
    stop = D(103) - D(31) / 7
    expected = ((stop - D("0.01") - D("100.01")) * 22 - D("0.70")) / (22 * (100 - stop))
    assert m["trades"] == 1 and m["average_r"] == pytest.approx(float(expected))
    assert rep["as_traded"]["trades"] == 1
    assert rep["verdict"]["verdict"] == "No verdict" and "insufficient sample" in rep["verdict"]["rule"]


def test_slippage_sensitivity_uses_two_cents():
    actual, adjusted = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    m = run(actual, adjusted)["every_signal"]
    stop = D(103) - D(31) / 7
    expected = ((stop - D("0.02") - D("100.02")) * 22 - D("0.70")) / (22 * (100 - stop))
    assert m["average_r_at_0_02"] == pytest.approx(float(expected))


def test_trade_still_open_at_window_end_is_reported_and_left_out_of_metrics():
    actual, adjusted = market()  # never stopped
    rep = run(actual, adjusted)
    assert rep["every_signal"]["trades"] == 0
    assert [o["symbol"] for o in rep["skips"]["open_at_window_end"]] == ["XYZ"]


def test_unservable_member_days_are_listed_and_fill_in_adds_minus_one_r():
    actual, adjusted = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    spells = SPELLS + [("GONE", None, None)]
    rep = run(actual, adjusted, spells, {"GONE": "no security definition"})
    s = rep["survivorship"]
    assert s["not_servable"]["GONE"]["reason"] == "no security definition" and s["not_servable"]["GONE"]["member_days"] == 5
    assert s["fill_in"]["added_trades"] == 1  # 5 missing member-days x (1 trade / 5 evaluated member-days)
    assert s["today_list"]["symbols"] == 2


def test_missing_bar_share_is_over_servable_member_days_not_all_member_days():
    # 99 development sessions: XYZ (servable) is missing 1 of its 99 member-days; GONE (unservable) adds 99 more.
    # 1 / 99 = 1.010% of servable member-days blocks the verdict; dividing by all 198 member-days (0.505%) would not.
    actual, adjusted = market()
    last = SESSIONS[SESSIONS.index(HELDOUT) - 1]
    span = (SESSIONS[SESSIONS.index(last) - 98], last)
    gap = SESSIONS[SESSIONS.index(T) - 50]
    for bars in (actual["XYZ"], adjusted["XYZ"]):
        bars[:] = [b for b in bars if b.date.astimezone(ET).date() != gap]
    rep = run(actual, adjusted, SPELLS + [("GONE", None, None)], {"GONE": "no security definition"}, span=span)
    d = rep["data"]
    assert (d["member_days"], d["servable_member_days"], d["missing_bar_member_days"]) == (198, 99, 1)
    assert d["missing_bar_share"] == pytest.approx(1 / 99)
    assert rep["verdict"]["verdict"] == "No verdict" and rep["verdict"]["rule"].startswith("data: missing daily bars")


def test_held_out_bars_are_refused():
    actual, adjusted = market()
    actual["XYZ"].append(daily(HELDOUT, 100, 101, 99, 100))
    with pytest.raises(ValueError, match="held-out"):
        run(actual, adjusted)


def test_signal_on_last_development_day_is_left_out_not_looked_past():
    actual, adjusted = market()
    last = SESSIONS[SESSIONS.index(HELDOUT) - 1]
    i = SESSIONS.index(last)
    for bars in (actual["XYZ"], adjusted["XYZ"]):  # a breakout on the last development day itself
        bars[:] = [b for b in bars if b.date.astimezone(ET).date() < last or b.date.astimezone(ET).date() > HELDOUT]
        bars.append(daily(last, 100, 111, 99, 110))
    rep = run(actual, adjusted, span=(last, last))
    assert rep["every_signal"]["trades"] == 0
    assert rep["skips"]["signals_in_member_days"] == 1
    assert sum(rep["skips"]["skipped_signals_by_reason"].values()) == 1
    assert "entry on or after the held-out start (left out)" in rep["skips"]["skipped_signals_by_reason"]


def test_report_is_written_in_three_formats_and_names_every_required_section():
    actual, adjusted = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    rep = run(actual, adjusted)
    md, html = v.render_markdown(rep), v.render_html(rep)
    for text in ("Every-signal results", "As-traded run", "$0.02", "Unservable", "Minus-1R check", "today's member list",
                 "Verdict rules checked", "200 resamples", "Trades still open"):
        assert text in md
    assert "<title>Strategy #3 verdict</title>" in html and rep["pool"]["long"]["verdict"] == rep["verdict"]["verdict"]


def test_main_writes_three_reports(tmp_path, monkeypatch):
    import barstore.daily as bd
    import membership.build as build
    import membership.resolve as resolve
    actual, _ = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    stored = [NS(session=b.date.astimezone(ET).date(), open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume)
              for b in actual["XYZ"]]
    monkeypatch.setattr(bd, "daily_store", lambda s, w: tmp_path / f"{s}-{w}")
    monkeypatch.setattr(bd, "load_daily", lambda path: (stored, None))
    monkeypatch.setattr(v, "require_committed", lambda *a: None)
    monkeypatch.setattr(v, "heldout_start_for", lambda last: HELDOUT)
    monkeypatch.setattr(build, "read", lambda: SPELLS)
    monkeypatch.setattr(resolve, "read_contracts", lambda: {"XYZ": {"status": "servable"}})
    monkeypatch.setattr(resolve, "sessions", lambda end: list(SESSIONS))
    for w in ("TRADES", "ADJUSTED_LAST"):
        (tmp_path / f"XYZ-{w}").write_text("")
    v.main(["--out-dir", str(tmp_path / "out")])
    written = {f.suffix: f.read_text() for f in (tmp_path / "out").glob(f"{v.REPORT_NAME}.*")}
    assert set(written) == {".md", ".json", ".html"}
    rep = json.loads(written[".json"])
    assert rep["period"] == "development" and rep["heldout_run"] is False and rep["span"][1] < str(HELDOUT)
    assert rep["verdict"]["verdict"] in written[".md"]


def test_report_name_and_variant_are_strategy_3():
    assert v.REPORT_NAME == "146-strategy-3-variant1-development" and v.VARIANT == 3 and v.RESAMPLES == 10_000


def test_signal_with_missing_entry_bar_is_a_reported_skip():
    actual, adjusted = market()
    nxt = SESSIONS[SESSIONS.index(T) + 1]
    actual["XYZ"] = [b for b in actual["XYZ"] if b.date.astimezone(ET).date() != nxt]
    rep = run(actual, adjusted)
    assert rep["skips"]["skipped_signals_by_reason"] == {"entry bar missing or unusable": 1}
    assert rep["every_signal"]["trades"] == 0


def test_as_traded_fill_in_uses_the_as_traded_trade_rate():
    days = [date(2025, 1, 6) + timedelta(days=i) for i in range(100)]
    every = [fake(0.5, d) for d in days]
    taken = every[:10]  # position limits keep 10 of 100
    f = v.fill_in_both(every, every, [], taken, 10, missing_days=100, servable_days=1000, resamples=200)
    assert f["added_trades"] == 10  # 100 x 100/1000 on the every-signal run
    assert f["as_traded_added_trades"] == 1  # 100 x 10/1000 on the as-traded run, not 10
    assert f["stress_max_drawdown_r"] == pytest.approx(1.0) and f["stress_longest_losing_streak"] == 1 and f["passes"]


def test_as_traded_fill_in_fails_on_drawdown_over_20r():
    days = [date(2025, 1, 6) + timedelta(days=i) for i in range(50)]
    taken = [fake(0.5, d) for d in days]
    f = v.fill_in_both(taken, taken, [], taken, 50, missing_days=1000, servable_days=1000, resamples=200)
    assert f["as_traded_added_trades"] == 50 and not f["passes"]


def test_fill_in_counts_open_positions_in_the_observed_rate():
    days = [date(2025, 1, 6) + timedelta(days=i) for i in range(10)]
    every = [fake(0.5, d) for d in days]
    f = v.fill_in_both(every, every, [], every, 10, missing_days=100, servable_days=1000, resamples=200,
                       every_open=10)
    assert f["added_trades"] == 2  # 100 x (10 closed + 10 open) / 1000, not 1


def test_each_data_gap_trade_is_listed_and_as_traded_has_a_ci():
    actual, adjusted = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    nxt = SESSIONS[SESSIONS.index(T) + 2]
    actual["XYZ"] = [b for b in actual["XYZ"] if b.date.astimezone(ET).date() != nxt]
    rep = run(actual, adjusted)
    gaps = rep["skips"]["trade_gaps"]
    assert [(g["symbol"], g["signal"], g["missing"]) for g in gaps] == [("XYZ", str(T), str(nxt))]
    actual, adjusted = market(crash_on=SESSIONS[SESSIONS.index(T) + 3])
    at = run(actual, adjusted)["as_traded"]
    assert at["average_r"] == pytest.approx(run(actual, adjusted)["every_signal"]["average_r"])
    assert at["ci_low"] is not None and at["average_r_at_0_02"] is not None
