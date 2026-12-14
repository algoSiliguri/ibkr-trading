"""Strategy #4 diagnostic (#197): the two conventions on small fixtures, expected values worked out by hand."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

import research.s4_diagnostic as dg
from research.etf_dip import simulate_trades
from tests.pullback_market import bar
from tests.test_etf_dip import COSTS, FUND, T, World


def scaled(w, upto, factor):
    """Dividend-adjust the fund's adjusted bars on sessions up to `upto` (relative to T) by `factor`."""
    w.adjusted[FUND] = [bar(b.date.date(), *(b.open * factor, b.high * factor, b.low * factor, b.close * factor),
                            b.volume) if b.date.date() <= w.day(upto) else b for b in w.adjusted[FUND]]
    return w


def test_open_below_the_stop_is_skipped_when_frozen_and_entered_at_the_open_under_the_alternative():
    w = World(after={1: (75, 80, 75, 79)})  # stop is 75.714: the open is below it
    s = w.signal()
    frozen = simulate_trades(w.actual, w.adjusted, [s], COSTS)
    assert not frozen.trades and "at or below the stop" in frozen.skipped_signals[0].reason
    alt = simulate_trades(w.actual, w.adjusted, [s], COSTS, enter_at_any_open=True)
    (t,) = alt.trades
    assert (t.entry_session, t.entry_price, t.exit_reason, t.exit_session) == (w.day(1), D("75.01"), "stop", w.day(1))
    assert t.exit_price == D("74.99")  # the stop rule fills at the open when it opens below the stop
    assert t.risk == s.close - s.stop  # open - stop is negative: the planned risk is used


def test_alternative_entry_still_skips_under_one_share_and_ignores_the_adjusted_open_skip():
    w = World(after={1: (84, 85, 83, 84)}, adj_history_shift=-10)  # adjusted open above the adjusted average
    assert not w.run().trades
    assert len(simulate_trades(w.actual, w.adjusted, [w.signal()], COSTS, enter_at_any_open=True).trades) == 1
    small = World(fund_rows={r: (100, 150, 50, 100) for r in range(-13, -1)})
    assert not simulate_trades(small.actual, small.adjusted, [small.signal()], COSTS, enter_at_any_open=True).trades


def test_dividend_is_credited_per_share_held_over_the_ex_date_and_not_to_a_trade_that_exits_before_it():
    held = scaled(World(), 2, D("0.99"))  # ex-date is session 3; session 2 closes at 82, so 82 x 0.01 = 0.82 a share
    (t,) = held_trades(held)
    assert t.exit_session >= held.day(3) and t.shares == 15
    paid, credits, unknown, ambiguous = dg.credit_dividends([t], held.actual, held.adjusted)
    assert [(s, d, a) for s, d, a in credits] == [(FUND, held.day(3), D("0.82"))] and unknown == []
    assert paid[0].dividend_per_share == D("0.82")
    assert paid[0].net_pnl == t.net_pnl + D("0.82") * 15

    early = scaled(World(), 7, D("0.99"))  # ex-date is session 8: after this trade's exit
    (u,) = held_trades(early)
    assert u.exit_session < early.day(8)
    paid, credits, unknown, ambiguous = dg.credit_dividends([u], early.actual, early.adjusted)
    assert credits == [] and paid[0].dividend_per_share == 0 and paid[0].net_pnl == u.net_pnl


def test_a_distribution_over_a_missing_bar_is_listed_not_estimated():
    w = scaled(World(), 2, D("0.99"))
    (t,) = held_trades(w)
    w.adjusted[FUND] = [b for b in w.adjusted[FUND] if b.date.date() != w.day(3)]
    paid, credits, unknown, ambiguous = dg.credit_dividends([t], w.actual, w.adjusted)
    assert credits == [] and (FUND, w.day(3)) in unknown and paid[0].dividend_per_share == 0


def held_trades(w):
    return w.run().trades


def test_a_window_reaching_the_held_out_start_is_refused():
    w = World()
    with pytest.raises(ValueError, match="held-out"):
        dg.analyze(w.actual, w.adjusted, (T, T + timedelta(days=1)), T + timedelta(days=1), COSTS)
    with pytest.raises(ValueError, match="on or after the held-out start"):
        dg.analyze(w.actual, w.adjusted, (T, T), w.day(1), COSTS)  # bars after day 1 are passed in


def test_report_has_the_four_cases_with_counts_drawdown_and_distributions():
    w = scaled(World(), 2, D("0.99"))
    rep = dg.analyze(w.actual, w.adjusted, (T, w.day(11)), w.day(11) + timedelta(days=30), COSTS)
    assert list(rep["cases"]) == ["frozen", "alternative entry", "dividends credited",
                                  "alternative entry and dividends credited"]
    frozen, divs = rep["cases"]["frozen"], rep["cases"]["dividends credited"]
    assert frozen["every_signal"]["trades"] == 1 and frozen["distributions_credited"] == 0
    assert divs["distributions_credited"] == 1 and divs["distributions_credited_as_traded"] == 1
    assert divs["every_signal"]["average_net_r"] > frozen["every_signal"]["average_net_r"]
    assert "max_drawdown_r" in divs["as_traded"] and divs["distributions_not_derivable"] == []
    assert divs["distributions_ambiguous"] == 0
    assert "Dividend method" in dg.render_markdown(rep) and "| frozen |" in dg.render_markdown(rep)


def test_a_small_distribution_above_price_rounding_is_credited_and_one_within_it_is_counted_ambiguous():
    w = scaled(World(), 2, D("0.9996"))  # $0.04 on a ~$82 close: step 0.0005, above rounding (4 x 0.005 / 82)
    (t,) = held_trades(w)
    paid, credits, unknown, ambiguous = dg.credit_dividends([t], w.actual, w.adjusted)
    assert len(credits) == 1 and ambiguous == [] and paid[0].dividend_per_share > 0
    w = scaled(World(), 2, D("0.99999"))  # step 0.00001: within rounding of the stored prices
    (t,) = held_trades(w)
    paid, credits, unknown, ambiguous = dg.credit_dividends([t], w.actual, w.adjusted)
    assert credits == [] and ambiguous == [(FUND, w.day(3))] and paid[0].dividend_per_share == 0


def test_a_trade_lost_to_a_data_gap_is_reported_in_both_populations():
    w = scaled(World(fund_gap=(3,)), 2, D("0.99"))
    rep = dg.analyze(w.actual, w.adjusted, (T, w.day(11)), w.day(11) + timedelta(days=30), COSTS)
    c = rep["cases"]["dividends credited"]
    for pop in ("every_signal", "as_traded"):
        (g,) = c[pop]["trade_gaps"]
        assert g["symbol"] == FUND and g["missing"] == str(w.day(3))
    assert "data gap while open" in dg.render_markdown(rep)



def test_a_trade_still_open_when_the_development_data_ends_is_reported_in_both_populations():
    w = scaled(World(), 2, D("0.99"))
    rep = dg.analyze(w.actual, w.adjusted, (T, w.day(3)), w.day(11) + timedelta(days=30), COSTS)
    for case in rep["cases"].values():
        for pop in ("every_signal", "as_traded"):
            assert case[pop]["trades"] == 0
            (g,) = case[pop]["trade_gaps"]
            assert g["symbol"] == FUND and g["reason"] == dg.E.OPEN_AT_END
    assert "still open when the development data ends" in dg.render_markdown(rep)

def test_loading_reads_no_session_on_or_after_the_frozen_held_out_start(monkeypatch):
    import barstore.daily as daily
    from barstore.daily import daily_store, save_daily
    from tests.invariants.bar_builder import make_daily_bar
    from datetime import datetime, timezone

    held = date(2023, 12, 10)
    sessions = [held - timedelta(days=2), held + timedelta(days=1), held + timedelta(days=5)]
    bars = [make_daily_bar(d, D("1"), D("1"), D("1"), D("1"), D("1")) for d in sessions]
    for what in ("TRADES", "ADJUSTED_LAST"):
        save_daily(daily_store(dg.E.UNIVERSE[0], what), dg.E.UNIVERSE[0], what, bars,
                   (sessions[0], sessions[-1]), datetime(2024, 1, 1, tzinfo=timezone.utc))
    built = []

    real = daily.DailyBar

    def spy(**kw):
        built.append(kw["session"])
        return real(**kw)

    monkeypatch.setattr(daily, "DailyBar", spy)
    actual, adjusted = dg.load_development(held)
    assert built and max(built) < held
    assert [b.date.date() for b in actual[dg.E.UNIVERSE[0]]] == [sessions[0]]


def test_the_held_out_start_is_the_one_frozen_in_the_178_report():
    assert dg.frozen_heldout() == date(2023, 12, 10)
