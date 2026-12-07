"""Trades: hand-worked sessions in, trades / skipped signals / gaps out, results in net R.

Unless a test says otherwise, every session uses the opening range of test_signals (high 101,
low 99, so the stop is the midpoint 100) and a long signal: breakout 09:45, retest 09:50.
The entry bar is 09:55; with an entry open of 101.50 the risk is 1.50, so:
  shares = floor(100 / 1.50) = 66, dollar risk = 66 * 1.50 = 99.00, target = 101.50 + 3.00 = 104.50,
  commission per side = max(0.35, 0.005 * 66 = 0.33) = 0.35 (the minimum), slippage 0.01/share per side,
  entry fill = 101.51.
Slots not given are a quiet bar at 102 (between stop and target).
"""

from datetime import date, datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

from barstore.bars import Bar
from tests.invariants.bar_builder import make_bar
from research.signals import find_signals
from research.trades import load_costs, simulate_trades

ET = ZoneInfo("America/New_York")
DAY = date(2025, 11, 24)  # full session, last bar 15:55
EARLY = date(2025, 11, 28)  # day after Thanksgiving, closes 13:00, last bar 12:55
COSTS = load_costs()
OR = {"09:30": ("100", "101", "99.5", "100"), "09:35": ("100", "100.5", "99", "100"),
      "09:40": ("100", "100.8", "99.6", "100")}
LONG = {"09:45": ("100.5", "101.6", "100.4", "101.5"),   # breakout: close 101.5 > 101
        "09:50": ("101.5", "101.7", "101.1", "101.4"),   # retest: low 101.1 <= 101.2, close 101.4 > 101
        "09:55": ("101.5", "101.8", "101.2", "101.6")}   # entry bar, opens 101.50
QUIET = ("102", "102", "102", "102")


def at(day: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ET)


def session(given: dict, day: date = DAY, n: int = 78, omit: tuple = (), quiet=QUIET) -> list[Bar]:
    bars = []
    for i in range(n):
        t = at(day, "09:30") + i * timedelta(minutes=5)
        key = f"{t:%H:%M}"
        if key in omit:
            continue
        o, h, l, c = (D(v) for v in {**OR, **given}.get(key, quiet))
        bars.append(make_bar(t, o, h, l, c))
    return bars


LATEST = [make_bar(at(date(2026, 6, 1), "09:30"), D(1), D(1), D(1), D(1), D(1), D(1), 1)]
# A store's latest session fixes the held-out period (6 months back); this one keeps the test sessions in development.


def run(bars, as_of=None):
    return simulate_trades(bars, find_signals(bars, as_of=as_of).signals, COSTS, as_of=as_of)


def only_trade(result):
    assert len(result.trades) == 1, result
    return result.trades[0]


def summary(t):
    return (t.direction, f"{t.entry_time:%H:%M}", t.entry_price, t.shares, t.stop, t.target,
            f"{t.exit_time:%H:%M}", t.exit_price, t.exit_reason)


def test_config_is_the_product_rules():
    assert (COSTS.risk_per_trade, COSTS.commission_per_share, COSTS.commission_min, COSTS.slippage_per_share) == (
        D("100"), D("0.005"), D("0.35"), D("0.01"))


def test_target_hit():
    t = only_trade(run(session({**LONG, "10:00": ("102", "104.6", "101.9", "104.2")})))
    assert summary(t) == ("long", "09:55", D("101.51"), 66, D("100"), D("104.50"), "10:00", D("104.49"), "target")


def test_net_r_matches_hand_calculation_with_minimum_commission_and_slippage():
    t = only_trade(run(session({**LONG, "10:00": ("102", "104.6", "101.9", "104.2")})))
    # (104.49 - 101.51) * 66 = 196.68 gross; minus 2 * 0.35 = 195.98; / 99.00 = 1.97959...
    assert t.commission == D("0.70")
    assert t.net_pnl == D("195.98")
    assert t.risk_dollars == D("99.00")
    assert round(t.net_r, 4) == D("1.9796")


def test_stop_hit_short():
    # Short: breakout 09:45 close 98.5 < 99, retest 09:50 high 98.9 >= 98.8; entry open 98.50, stop 100,
    # risk 1.50, 66 shares, target 95.50; entry fill 98.49; stop fill 100.01.
    short = {"09:45": ("99.2", "99.3", "98.4", "98.5"), "09:50": ("98.5", "98.9", "98.3", "98.6"),
             "09:55": ("98.5", "98.7", "98.2", "98.4"), "10:00": ("98.6", "100.2", "98.4", "99.9")}
    t = only_trade(run(session(short, quiet=("98", "98", "98", "98"))))
    assert summary(t) == ("short", "09:55", D("98.49"), 66, D("100"), D("95.50"), "10:00", D("100.01"), "stop")
    # (98.49 - 100.01) * 66 = -100.32; minus 0.70 = -101.02; / 99 = -1.02040...
    assert t.net_pnl == D("-101.02")
    assert round(t.net_r, 4) == D("-1.0204")


def test_time_exit_on_a_full_day():
    t = only_trade(run(session({**LONG, "15:55": ("102", "102.3", "101.9", "102.2")})))
    assert summary(t)[6:] == ("15:55", D("102.19"), "time")
    # (102.19 - 101.51) * 66 = 44.88; minus 0.70 = 44.18; / 99 = 0.44626...
    assert round(t.net_r, 4) == D("0.4463")


def test_time_exit_at_1300_on_an_early_close():
    t = only_trade(run(session({**LONG, "12:55": ("102", "102.6", "101.9", "102.5")}, day=EARLY, n=42)))
    assert summary(t)[6:] == ("12:55", D("102.49"), "time")


def test_stop_hit_on_the_entry_bar():
    t = only_trade(run(session({**LONG, "09:55": ("101.5", "101.6", "99.9", "100.2")})))
    assert summary(t)[6:] == ("09:55", D("99.99"), "stop")


def test_target_hit_on_the_entry_bar():
    t = only_trade(run(session({**LONG, "09:55": ("101.5", "104.6", "101.4", "104")})))
    assert summary(t)[6:] == ("09:55", D("104.49"), "target")


def test_ambiguous_bar_is_a_stop_and_counted():
    r = run(session({**LONG, "10:00": ("102", "104.6", "99.9", "102")}))  # reaches 100 and 104.50
    t = only_trade(r)
    assert summary(t)[6:] == ("10:00", D("99.99"), "stop")
    assert t.ambiguous is True
    assert r.ambiguous == 1


def test_bar_opening_past_the_target_that_also_reaches_the_stop_is_an_ambiguous_stop():
    r = run(session({**LONG, "10:00": ("105", "105.5", "99.8", "100.5")}))
    assert summary(only_trade(r))[6:] == ("10:00", D("99.99"), "stop")
    assert r.ambiguous == 1


def test_bar_opening_past_the_stop_that_also_reaches_the_target_is_an_ambiguous_stop_at_its_open():
    r = run(session({**LONG, "10:00": ("99.5", "104.6", "99", "104")}))
    assert summary(only_trade(r))[6:] == ("10:00", D("99.49"), "stop")
    assert r.ambiguous == 1


def test_unambiguous_trade_is_not_counted():
    r = run(session({**LONG, "10:00": ("102", "104.6", "101.9", "104.2")}))
    assert r.ambiguous == 0 and only_trade(r).ambiguous is False


def test_bar_opening_past_the_stop_fills_at_its_open():
    t = only_trade(run(session({**LONG, "10:00": ("99.5", "99.8", "99", "99.6")})))
    assert summary(t)[6:] == ("10:00", D("99.49"), "stop")


def test_bar_opening_past_the_target_fills_at_the_target():
    t = only_trade(run(session({**LONG, "10:00": ("105", "105.5", "104.8", "105.2")})))
    assert summary(t)[6:] == ("10:00", D("104.49"), "target")


def skipped(result):
    return [(s.signal.session, s.signal.direction, s.reason) for s in result.skipped_signals]


def test_missing_entry_bar_is_a_skipped_signal():
    r = run(session(LONG, omit=("09:55",)))
    assert r.trades == ()
    assert skipped(r) == [(DAY, "long", "entry bar at 09:55: missing bar")]


def test_entry_opening_at_the_stop_is_a_skipped_signal():
    r = run(session({**LONG, "09:55": ("100", "101", "99.8", "100.5")}))
    assert r.trades == ()
    assert skipped(r) == [(DAY, "long", "entry opens at or beyond the stop (open 100, stop 100)")]


def test_entry_opening_beyond_the_stop_is_a_skipped_signal():
    r = run(session({**LONG, "09:55": ("99.8", "101", "99.7", "100.5")}))
    assert skipped(r) == [(DAY, "long", "entry opens at or beyond the stop (open 99.8, stop 100)")]


def test_sizing_under_one_share_is_a_skipped_signal():
    # Range high 401, low 99: stop 250. Entry open 401.50, risk 151.50; floor(100 / 151.50) = 0 shares.
    wide = {"09:30": ("300", "401", "250", "300"), "09:35": ("300", "350", "99", "300"),
            "09:40": ("300", "360", "200", "300"),
            "09:45": ("390", "402", "380", "401.5"),      # breakout: close > 401
            "09:50": ("401.5", "402", "401", "401.4"),    # retest: low 401 <= 401 + 30.2, close > 401
            "09:55": ("401.5", "402", "401", "401.6")}
    r = run(session(wide, quiet=("402", "402", "402", "402")))
    assert r.trades == ()
    assert skipped(r) == [(DAY, "long", "sizing gives 0 shares (risk 151.5 per share, $100 per trade)")]


def test_missing_bar_during_an_open_trade_excludes_and_lists_it():
    r = run(session(LONG, omit=("10:30",)))
    assert r.trades == ()
    assert [(g.signal.session, g.signal.direction, f"{g.missing:%H:%M}", g.reason) for g in r.gaps] == [
        (DAY, "long", "10:30", "missing bar")]


def test_missing_bar_after_the_trade_has_exited_does_not_matter():
    r = run(session({**LONG, "10:00": ("102", "104.6", "101.9", "104.2")}, omit=("10:30",)))
    assert r.gaps == () and only_trade(r).exit_reason == "target"


def test_trade_still_open_when_stored_is_excluded_and_listed():
    bars = session(LONG)
    r = run(bars[:10], as_of=at(DAY, "10:17"))  # stored mid-session: 10:15 bar still forming
    assert r.trades == ()
    assert [(f"{g.missing:%H:%M}", g.reason) for g in r.gaps] == [("10:15", "bar still forming when stored")]


def test_command_prints_trades_from_the_store(tmp_path, capsys):
    from barstore.download import save_bars
    from research.backtest import main

    store = tmp_path / "AAPL_5min.parquet"
    day2 = date(2025, 11, 25)
    save_bars(store, session({**LONG, "10:00": ("102", "104.6", "101.9", "104.2")})
              + session(LONG, day=day2, omit=("09:55",)) + LATEST, fetched_at=at(day2, "17:00"))
    main(["--store", str(store), "--out-dir", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "1 trades, 1 skipped signals, 0 trade gaps, 0 ambiguous bars" in out
    assert "| 2025-11-24 | long | 09:55 | 101.51 | 100 | 104.5 | 66 | 10:00 | 104.49 | target | 1.98 |" in out
    assert "| 2025-11-25 | long | entry bar at 09:55: missing bar |" in out
