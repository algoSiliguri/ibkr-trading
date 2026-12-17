"""Strategy #5 variant #1 verdict on the development period (PRODUCT.md "Daily verdict rules v3").

    uv run python -m research.s5_verdict [--out-dir docs/reports]

Reads the stored cross-asset daily bars only; no broker connection. The held-out period is the last 36 months of
stored history: the loader asks the store only for sessions before its start, so those bars are never read, and
`analyze` refuses any that reach it. Development runs from each fund's first bar (its first 252 sessions are the
signal's warm-up and are reported as excluded days) to the last session before the held-out start. Trades still open
then are excluded from the metrics and listed. This command never records or runs the held-out run.

v3 = v2 with drawdown and losing streak reported, not pass/fail. The diagnostics the strategy file requires (block
bootstraps, exposures, years and episodes, concentration, overlap, equity-only) are reported beside the verdict and
never change it. They are computed on the every-signal run (the verdict population) unless named as-traded.
"""

import argparse
import json
from collections import defaultdict
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as NS

import pyarrow.parquet as pq

from barstore.daily import daily_store, load_daily
from barstore.report import ET
from research import cross_asset_trend as X
from research.pool_verdict import session_bootstrap
from research.pullback import _by_day, with_slippage
from research.report import RESAMPLES, SENSITIVITY_SLIPPAGE
from research.s2_verdict import EDGE_AVG_R, MISSING_BAR_LIMIT, _f, edge_failures, to_bars
from research.s2_verdict import render_html as _render_html, render_markdown as _render_markdown
from research.s4_verdict import _count, as_traded_stats, development_end, missing_bar_stats, stats
from research.trades import Costs, load_costs
from research.variants import REGISTRY_FILE, get_variant, load_registry, months_before, require_committed

VARIANT = 5
HELDOUT_MONTHS = 36
MIN_TRADES = 100
MIN_ENTRY_DAYS = 100
SEED = 20251205
GATE_FROM = date(2002, 1, 1)  # v2's missing-bar gate counts post-2002 fund-days; v3 keeps that gate
MOMENTUM_FAMILY = (3, 5)  # #211: Strategies #3 and #5
EQUITIES = tuple(sorted(X.EXPOSURES["Equities"]))
EPISODES = {"2008": lambda d: d.year == 2008, "March 2020": lambda d: (d.year, d.month) == (2020, 3),
            "2022": lambda d: d.year == 2022}
REPORT_NAME = "213-strategy-5-variant1-development"
CAVEAT = ("IBKR documents its TRADES and ADJUSTED_LAST daily bars as split-adjusted as of the fetch date, so prices "
          "are not split-corrected here; report only, no repair.")


def heldout_start_for(last_session: date) -> date:
    return months_before(last_session, HELDOUT_MONTHS)


def variants_counted(path: Path = REGISTRY_FILE) -> tuple[int, int]:
    """(variants across the product, variants in the momentum family)."""
    reg = load_registry(path).values()
    return len(reg), sum(v.strategy in MOMENTUM_FAMILY for v in reg)


# --- the verdict ---------------------------------------------------------------------------------------------------


def decide(main: dict, at: dict, data: dict) -> dict:
    """v3: the 1% missing-bar gate and the sample gate (no verdict), then the edge test on the every-signal run.
    `at` (the as-traded drawdown and streak) is reported only and never read here."""
    blocks = []
    if data["missing_bar_share"] > MISSING_BAR_LIMIT:
        blocks.append(f"data: missing bars are {data['missing_bar_share']:.3%} of fund-days pooled, over the "
                      f"{MISSING_BAR_LIMIT:.0%} limit")
    if main["trades"] < MIN_TRADES:
        blocks.append(f"insufficient sample: {main['trades']} of {MIN_TRADES} closed trades")
    if main["entry_days"] < MIN_ENTRY_DAYS:
        blocks.append(f"insufficient sample: {main['entry_days']} of {MIN_ENTRY_DAYS} distinct entry days")
    fails = edge_failures(main, None)
    if blocks:
        return {"verdict": "No verdict", "rule": blocks[0], "all_rules": blocks, "edge_rule_failures": fails,
                "edge_rule_on_data_as_is": "met" if not fails else "not met"}
    if fails:
        return {"verdict": "No edge", "rule": fails[0], "all_rules": fails, "edge_rule_failures": fails}
    return {"verdict": "Edge", "rule": f"average net R at least +{EDGE_AVG_R:.2f}, 95% trading-day CI lower bound above "
            "0, average above 0 at $0.02/share", "all_rules": [], "edge_rule_failures": []}


# --- diagnostics ---------------------------------------------------------------------------------------------------


def month_block(d: date):
    return (d.year, d.month)


def week_block(d: date):
    return tuple(d.isocalendar())[:2]


def block_intervals(trades, resamples: int = RESAMPLES) -> dict:
    """95% intervals of average net R resampling whole calendar months and whole ISO weeks of entry, beside the
    official trading-day bootstrap (same method, larger blocks)."""
    r = [float(t.net_r) for t in trades]
    out = {}
    for name, key in (("month", month_block), ("week", week_block)):
        keys = [key(t.entry_session) for t in trades]
        lo, hi = session_bootstrap(r, keys, resamples, SEED) if r else (None, None)
        out[name] = {"blocks": len(set(keys)), "ci_low": lo, "ci_high": hi}
    return out


def summary(base, sens, resamples: int = RESAMPLES) -> dict:
    """Trades, entry days, average net R with its trading-day interval, the $0.02 average and total net R."""
    s = stats(list(base), list(sens), resamples)
    keep = ("trades", "entry_days", "average_r", "ci_low", "ci_high", "average_r_at_0_02", "win_rate")
    return {**{k: s[k] for k in keep}, "total_r": float(sum(t.net_r for t in base))}


def _split(base, sens, inside):
    pairs = list(zip(base, sens, strict=True))
    a = [(b, s) for b, s in pairs if inside(b)]
    o = [(b, s) for b, s in pairs if not inside(b)]
    return [b for b, _ in a], [s for _, s in a], [b for b, _ in o], [s for _, s in o]


def by_exposure(base, sens, resamples: int = RESAMPLES) -> dict:
    out = {}
    for e in X.EXPOSURES:
        ib, is_, ob, os_ = _split(base, sens, lambda t: X.EXPOSURE[t.signal.symbol] == e)
        out[e] = {"only": summary(ib, is_, resamples), "left_out": summary(ob, os_, resamples)}
    return out


def by_period(base, sens, resamples: int = RESAMPLES) -> dict:
    """By calendar year of entry, and with each episode (by entry date) left out."""
    years = sorted({t.entry_session.year for t in base})
    out = {"years": {}, "left_out": {}}
    for y in years:
        ib, is_, _, _ = _split(base, sens, lambda t: t.entry_session.year == y)
        out["years"][str(y)] = summary(ib, is_, resamples)
    for name, inside in EPISODES.items():
        ib, _, ob, os_ = _split(base, sens, lambda t: inside(t.entry_session))
        out["left_out"][name] = {**summary(ob, os_, resamples), "trades_removed": len(ib)}
    return out


def concentration(trades, n: int = 10) -> dict:
    r = sorted((float(t.net_r) for t in trades), reverse=True)
    top = [x for x in r[:n] if x > 0]
    rest = r[len(top):]
    total = sum(r)
    return {"top_10_net_r": sum(top), "total_net_r": total, "top_10_share": sum(top) / total if total > 0 else None,
            "winners_counted": len(top),
            "average_r_without_top_10": sum(rest) / len(rest) if rest else None,
            "total_net_r_without_top_10": sum(rest)}


def _distribution_r(t) -> float:
    return float(t.dividend_per_share * t.shares / t.risk_dollars)


def distributions(trades, resamples: int = RESAMPLES) -> dict:
    """How much of net R is distributions credited over ex-dates, overall and per exposure, and the results without
    them (net R less each trade's distributions, same trading-day bootstrap). Report only: the rules credit them."""
    div = [_distribution_r(t) for t in trades]
    r = [float(t.net_r) for t in trades]
    ex = [x - y for x, y in zip(r, div)]
    lo, hi = session_bootstrap(ex, [t.entry_session for t in trades], resamples, SEED) if ex else (None, None)
    per = {}
    for e in X.EXPOSURES:
        idx = [i for i, t in enumerate(trades) if X.EXPOSURE[t.signal.symbol] == e]
        per[e] = {"trades": len(idx), "average_r": sum(r[i] for i in idx) / len(idx) if idx else None,
                  "average_r_from_distributions": sum(div[i] for i in idx) / len(idx) if idx else None}
    return {"total_r_from_distributions": sum(div), "average_r_from_distributions": sum(div) / len(div) if div else None,
            "share_of_total_net_r": sum(div) / sum(r) if r and sum(r) > 0 else None,
            "without": {"trades": len(ex), "average_r": sum(ex) / len(ex) if ex else None, "ci_low": lo, "ci_high": hi},
            "per_exposure": per}


def _held_on(t, d: date) -> bool:
    """Held at some point of session `d`: bought at its open (even if stopped out at that open), or carried into it
    and not sold at its open."""
    if t.entry_session > d or t.exit_session < d:
        return False
    return t.entry_session == d or t.exit_session > d or t.exit_time.astimezone(ET).time() > time(9, 30)


def overlap(trades, sessions, risk_per_trade: Decimal) -> dict:
    """Per session: open risk in R (shares x risk per share / risk per trade) and capital (shares x entry price)."""
    daily, risk, capital, count = [], {}, {}, {}
    for d in sessions:
        on = [t for t in trades if _held_on(t, d)]
        r = float(sum(t.shares * t.risk for t in on) / risk_per_trade) if on else 0.0
        c = float(sum(t.shares * t.entry_price for t in on)) if on else 0.0
        daily.append([str(d), r, c, len(on)])
        if on:
            risk[d], capital[d], count[d] = r, c, len(on)
    years = defaultdict(list)
    for d, r, c, n in daily:
        years[d[:4]].append((r, c))
    by_year = {y: {"sessions": len(v), "peak_open_risk_r": max(r for r, _ in v), "peak_capital": max(c for _, c in v),
                   "average_capital": sum(c for _, c in v) / len(v)} for y, v in sorted(years.items())}
    if not risk:
        return {"peak_open_risk_r": None, "peak_open_risk_day": None, "peak_capital": None, "peak_capital_day": None,
                "days_with_positions": 0, "average_capital_on_those_days": None, "peak_positions": 0,
                "by_year": by_year, "daily": daily}
    pr, pc = max(risk, key=lambda d: (risk[d], -d.toordinal())), max(capital, key=lambda d: (capital[d], -d.toordinal()))
    return {"peak_open_risk_r": risk[pr], "peak_open_risk_day": str(pr), "peak_capital": capital[pc],
            "peak_capital_day": str(pc), "days_with_positions": len(risk),
            "average_capital_on_those_days": sum(capital.values()) / len(capital), "peak_positions": max(count.values()),
            "by_year": by_year, "daily": daily}


def held_positions(run, actual, costs: Costs) -> list:
    """Every position a run held, for overlap: its closed trades, plus trades a data gap or the window's end cut off,
    held from their entry open through their last session's close (never counted in returns). Their risk per share
    and entry price follow the entry rule: the actual entry open plus slippage; risk is open minus stop, or the planned
    close minus stop when the open is at or below the stop."""
    out = list(run.trades)
    by = {s: _by_day(bars) for s, bars in actual.items()}
    for g in (*run.gaps, *run.open_at_end):
        bars = by.get(g.signal.symbol, {}).get(g.entry_session, [])
        if len(bars) != 1 or bars[0].open is None:
            continue  # no usable entry open: nothing was held
        o, s = bars[0].open, g.signal
        last = g.last_exit_session
        out.append(NS(signal=s, entry_session=g.entry_session, exit_session=last, shares=s.shares,
                      exit_time=datetime(last.year, last.month, last.day, 16, tzinfo=ET),
                      risk=o - s.stop if o > s.stop else s.close - s.stop, entry_price=o + costs.slippage_per_share))
    return out


# --- the run -------------------------------------------------------------------------------------------------------


def _key(t):
    return (t.signal.symbol, t.signal.session)


def judge(base, base_sens, taken, taken_sens, data, resamples: int = RESAMPLES):
    """Statistics of both runs and the verdict. `base`/`base_sens`: every-signal trades at $0.01 and $0.02 (same
    order), the verdict population; `taken`/`taken_sens`: the as-traded run, reported only."""
    main = {**stats(list(base), list(base_sens), resamples), **_exact_averages(base, base_sens)}
    at = {**as_traded_stats(taken),
          **{k: v for k, v in stats(list(taken), list(taken_sens), resamples).items() if k not in ("trades", "entry_days")},
          **_exact_averages(taken, taken_sens)}
    return main, at, decide(main, at, data)


def _exact_averages(base, sens) -> dict:
    """The averages the edge test reads, summed in decimals and only then turned into floats, so a total of exactly
    0 is 0 and never a rounding hair above it."""
    if not base:
        return {}
    avg = lambda ts: float(sum((t.net_r for t in ts), Decimal(0)) / len(ts))
    return {"average_r": avg(base), "average_r_at_0_02": avg(sens)}


def _runs(actual, adjusted, span, costs, resamples, data=None):
    """Scan, both runs at $0.01 and $0.02, their statistics and (with `data`) the verdict."""
    scan = X.find_signals(actual, adjusted, costs, span=span)
    sens_costs = with_slippage(costs, SENSITIVITY_SLIPPAGE)
    run = X.simulate_trades(actual, adjusted, scan.signals, costs)
    sens = {_key(t): t for t in X.simulate_trades(actual, adjusted, scan.signals, sens_costs).trades}
    taken = X.simulate_as_traded(actual, adjusted, scan.signals, costs)
    taken_sens = {_key(t): t for t in X.simulate_as_traded(actual, adjusted, scan.signals, sens_costs).trades}
    base, base_sens = list(run.trades), [sens[_key(t)] for t in run.trades]
    main, at, verdict = judge(base, base_sens, list(taken.trades), [taken_sens[_key(t)] for t in taken.trades],
                              data or {"missing_bar_share": 0.0}, resamples)
    return scan, run, taken, base, base_sens, main, at, verdict


def _gaps(gaps):
    return [{"symbol": g.signal.symbol, "signal": str(g.signal.session), "missing": str(g.missing), "reason": g.reason}
            for g in sorted(gaps, key=lambda g: (g.signal.session, g.signal.symbol))]


def _open(gaps):
    return [{"symbol": o.signal.symbol, "signal": str(o.signal.session), "entry": str(o.entry_session)}
            for o in sorted(gaps, key=lambda o: (o.signal.session, o.signal.symbol))]


def missing_data(actual, adjusted, days):
    """The 1% missing-bar gate over post-2002 fund-days (v2's population, kept by v3), each fund counted from its
    first bar; the whole development window's share is reported beside it."""
    miss = missing_bar_stats(actual, adjusted, [d for d in days if d >= GATE_FROM])
    whole = missing_bar_stats(actual, adjusted, days)
    return {"gate_from": str(GATE_FROM), "fund_days": miss["fund_days"], "missing_bar_fund_days": miss["missing"],
            "missing_bar_share": miss["missing_bar_share"], "missing_bar_limit": MISSING_BAR_LIMIT,
            "eligible_fund_days": miss["eligible_days"], "eligible_missing": miss["eligible_missing"],
            "eligible_missing_share": miss["eligible_missing_share"],
            "whole_window": {"fund_days": whole["fund_days"], "missing": whole["missing"],
                             "missing_bar_share": whole["missing_bar_share"]},
            "per_fund": {s: {k: r[k] for k in ("first_bar", "days", "missing_count", "rate", "eligible_days",
                                               "eligible_missing")} for s, r in miss["funds"].items()},
            "bars_not_used": None}, whole


def _excluded_reason(reason: str) -> str:
    return "warm-up: fewer than 253 sessions since the fund's first bar" if reason.startswith("insufficient history") \
        else reason


def analyze(actual: dict, adjusted: dict, not_servable: dict[str, str], span: tuple[date, date], heldout: date,
            costs: Costs, variants: tuple[int, int], resamples: int = RESAMPLES) -> dict:
    """The whole development-period report. `actual`/`adjusted`: stored bars, none on or after `heldout`."""
    late = [(s, b.date.astimezone(ET).date()) for bars in (actual, adjusted) for s, bs in bars.items() for b in bs
            if b.date.astimezone(ET).date() >= heldout]
    if late:
        raise ValueError(f"bars on or after the held-out start {heldout} were passed in: {late[:3]}")
    actual = {s: [b for b in bs if b.date.astimezone(ET).date() <= span[1]] for s, bs in actual.items()}
    adjusted = {s: [b for b in bs if b.date.astimezone(ET).date() <= span[1]] for s, bs in adjusted.items()}
    cal = X._calendar(actual, adjusted, extra=span)
    days = [d for d in cal.days if span[0] <= d <= span[1]]
    data, miss = missing_data(actual, adjusted, days)
    scan, run, taken, base, base_sens, main, at, verdict = _runs(actual, adjusted, span, costs, resamples, data)
    data["bars_not_used"] = len(scan.ignored)

    eq = lambda bars: {s: b for s, b in bars.items() if s in EQUITIES}
    _, eq_run, _, _, _, eq_main, eq_at, _ = _runs(eq(actual), eq(adjusted), span, costs, resamples)
    diagnostics = {
        "blocks": {"trading_day": {"blocks": main["entry_days"], "ci_low": main["ci_low"], "ci_high": main["ci_high"]},
                   **block_intervals(base, resamples)},
        "exposures": by_exposure(base, base_sens, resamples),
        "periods": by_period(base, base_sens, resamples),
        "concentration": concentration(base),
        "overlap": {"as_traded": overlap(held_positions(taken, actual, costs), days, costs.risk_per_trade),
                    "every_signal": overlap(held_positions(run, actual, costs), days, costs.risk_per_trade)},
        "distributions": distributions(base, resamples),
        "equity_only": {"symbols": list(EQUITIES), "every_signal": eq_main, "as_traded": eq_at,
                        "open_at_window_end": len(eq_run.open_at_end), "trade_gaps": len(eq_run.gaps)},
    }
    skips = {"signals": len(scan.signals), "repeat_signals": len(run.repeat_signals),
             "skipped_signals_by_reason": _count(x.reason for x in run.skipped_signals),
             "skipped_signals_total": len(run.skipped_signals),
             "trade_gaps": _gaps(run.gaps), "open_at_window_end": _open(run.open_at_end),
             "as_traded_skipped_signals_total": len(taken.skipped_signals),
             "as_traded_trade_gaps": _gaps(taken.gaps), "as_traded_open_at_window_end": _open(taken.open_at_end),
             "as_traded_refused_total": len(taken.refused), "as_traded_repeat_signals": len(taken.repeat_signals),
             "excluded_days_by_reason": _count(_excluded_reason(x.reason) for x in scan.excluded),
             "excluded_days_total": len(scan.excluded),
             "distributions_not_derivable": [[s, str(d)] for s, d in run.not_derivable],
             "distributions_within_rounding": [[s, str(d)] for s, d in run.ambiguous]}
    surv = {"funds_expected": len(X.UNIVERSE), "funds_with_bars": len(miss["funds"]),
            "unservable": dict(sorted(not_servable.items())),
            "note": "report only: an unservable fund is listed, never filled in"}
    v = {"verdict": verdict["verdict"], "decision": verdict["verdict"], "average_r": main["average_r"],
         "ci_low": main["ci_low"], "trades": main["trades"]}
    return {"kind": "pool", "strategy": 5, "variant": VARIANT, "rules": "Daily verdict rules v3",
            "variants_tried": {"product": variants[0], "momentum_family": variants[1]},
            "period": "development", "span": [str(span[0]), str(span[1])], "heldout_start": str(heldout),
            "heldout_run": False, "bootstrap": {"resamples": resamples, "seed": SEED, "confidence": 0.95},
            "pool": {"long": v, "short": {"verdict": "Not traded", "decision": "Not traded", "average_r": None,
                                          "ci_low": None, "trades": 0}},
            "verdict": verdict, "every_signal": main, "as_traded": at, "diagnostics": diagnostics, "skips": skips,
            "survivorship": surv, "data": data, "caveat": CAVEAT, "sessions": len(days)}


# --- rendering -----------------------------------------------------------------------------------------------------


def _pct(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _ci(s):
    return f"{_f(s['average_r'])} [{_f(s['ci_low'])}, {_f(s['ci_high'])}]"


def _row(name, s):
    return [name, s["trades"], s["entry_days"], _ci(s), _f(s["average_r_at_0_02"]), f"{s['total_r']:.1f}"]


SUMMARY_HEAD = ["", "trades", "entry days", "average net R [95% CI]", "average at $0.02", "total net R"]


def blocks(rep: dict) -> list:
    m, at, sk, dg, da, vd, sv = (rep[k] for k in ("every_signal", "as_traded", "skips", "diagnostics", "data",
                                                  "verdict", "survivorship"))
    bl, ex, pe, co, ov, eq, di = (dg[k] for k in ("blocks", "exposures", "periods", "concentration", "overlap",
                                                  "equity_only", "distributions"))
    vt = rep["variants_tried"]
    table = lambda d: [[k, f"{n:,}"] for k, n in d.items()] or [["none", "0"]]
    gap_rows = lambda gs: [[g["symbol"], g["signal"], g["missing"], g["reason"]] for g in gs] or [["none", "", "", ""]]
    ov_row = lambda name, o: [name, _f(o["peak_open_risk_r"]), o["peak_open_risk_day"] or "n/a",
                              o["peak_positions"], "n/a" if o["peak_capital"] is None else f"${o['peak_capital']:,.0f}",
                              o["peak_capital_day"] or "n/a",
                              "n/a" if o["average_capital_on_those_days"] is None
                              else f"${o['average_capital_on_those_days']:,.0f}", f"{o['days_with_positions']:,}"]
    out = [("h1", f"Strategy #5 variant #1 (registry id {rep['variant']}): verdict on development data "
                  f"({rep['span'][0]} to {rep['span'][1]})"),
           ("p", f"Verdict: {vd['verdict']}. Deciding rule: {vd['rule']}."),
           ("p", f"{rep['rules']}. Long only. Net R after commission and slippage ($0.01/share per side; $0.02 "
                 f"sensitivity), distributions credited. Official interval: 95% bootstrap over whole trading days, "
                 f"{rep['bootstrap']['resamples']:,} resamples, seed {rep['bootstrap']['seed']}. Variants tried: "
                 f"{vt['product']} across the product, {vt['momentum_family']} in the momentum family (Strategies #3 "
                 f"and #5). The held-out period (from {rep['heldout_start']}) was not read or run."),
           ("p", "Every-signal results are the verdict population: every eligible signal, one open trade per fund. "
                 "Drawdown and losing streak are reported, not pass/fail (v3)."),
           ("h2", "Every-signal results"),
           ("table", ["closed trades", "distinct entry days", "average net R [95% CI]", "average at $0.02", "win rate",
                      "average win R", "average loss R", "reward-to-risk", "holding days"],
            [[m["trades"], m["entry_days"], _ci(m), _f(m["average_r_at_0_02"]), _pct(m["win_rate"]),
              _f(m["average_win_r"]), _f(m["average_loss_r"]), _f(m["reward_to_risk"]), _f(m["holding_days"])]]),
           ("h2", "As-traded run (at most 2 open per exposure, ranked by 252-session return)"),
           ("table", ["closed trades", "distinct entry days", "average net R [95% CI]", "average at $0.02",
                      "win rate", "max drawdown, trade by trade (R)", "longest losing streak (entry days)"],
            [[at["trades"], at["entry_days"], _ci(at), _f(at["average_r_at_0_02"]), _pct(at["win_rate"]),
              _f(at["max_drawdown_r"]), at["longest_losing_streak"]]]),
           ("h2", "Dependence: block bootstraps (reported, not a gate)"),
           ("p", "Trades last weeks and overlap, so the trading-day interval can overstate the evidence. The same "
                 "bootstrap resampling whole calendar months and whole weeks of entry:"),
           ("table", ["resampled unit", "blocks", "95% CI of average net R"],
            [["trading days (official)", bl["trading_day"]["blocks"],
              f"[{_f(bl['trading_day']['ci_low'])}, {_f(bl['trading_day']['ci_high'])}]"],
             ["week blocks", bl["week"]["blocks"], f"[{_f(bl['week']['ci_low'])}, {_f(bl['week']['ci_high'])}]"],
             ["month blocks", bl["month"]["blocks"], f"[{_f(bl['month']['ci_low'])}, {_f(bl['month']['ci_high'])}]"]]),
           ("h2", "Per exposure"),
           ("table", SUMMARY_HEAD, [_row(e, r["only"]) for e, r in ex.items()]),
           ("h3", "Left out: each exposure removed"),
           ("table", SUMMARY_HEAD, [_row(f"without {e}", r["left_out"]) for e, r in ex.items()]),
           ("h2", "By calendar year of entry"),
           ("table", SUMMARY_HEAD, [_row(y, r) for y, r in pe["years"].items()] or [["none", 0, 0, "n/a", "n/a", "0"]]),
           ("h3", "Left out: each episode removed (by entry date)"),
           ("table", [*SUMMARY_HEAD, "trades removed"],
            [[*_row(f"without {n}", r), r["trades_removed"]] for n, r in pe["left_out"].items()]),
           ("h2", "Distributions"),
           ("p", f"Cash distributions credited over ex-dates make {di['total_r_from_distributions']:.1f}R of the total "
                 f"net R ({_pct(di['share_of_total_net_r'])}), {_f(di['average_r_from_distributions'])}R per trade. "
                 f"Without them the every-signal average is {_f(di['without']['average_r'])} "
                 f"[{_f(di['without']['ci_low'])}, {_f(di['without']['ci_high'])}] (trading-day bootstrap). A fund "
                 f"with a narrow daily range has a tight stop and more shares per $100 of risk, so its distributions "
                 f"weigh more in R. Report only: the rules credit distributions."),
           ("table", ["exposure", "trades", "average net R", "of which distributions"],
            [[e, r["trades"], _f(r["average_r"]), _f(r["average_r_from_distributions"])]
             for e, r in di["per_exposure"].items()]),
           ("h2", "Concentration"),
           ("p", f"The 10 largest winners ({co['winners_counted']} counted) made {co['top_10_net_r']:.1f}R of "
                 f"{co['total_net_r']:.1f}R total net R ({_pct(co['top_10_share'])}). Without them the rest average "
                 f"{_f(co['average_r_without_top_10'])}R per trade, {co['total_net_r_without_top_10']:.1f}R in total."),
           ("h2", "Overlap: open risk and capital"),
           ("p", "Open risk in R is shares × risk per share ÷ $100 over the positions open during a session; capital "
                 "is shares × entry price."),
           ("table", ["run", "peak open risk (R)", "on", "peak positions", "peak capital", "on",
                      "average capital, days with positions", "days with positions"],
            [ov_row("as-traded", ov["as_traded"]), ov_row("every-signal", ov["every_signal"])]),
           ("p", "Positions cut off by a data gap or by the end of the window count here while held, though not in "
                 "returns. Capital needed per session for each run is in the JSON report (diagnostics.overlap.*.daily: "
                 "session, open risk R, capital, positions). By year, as-traded:"),
           ("table", ["year", "sessions", "peak open risk (R)", "peak capital", "average capital per session"],
            [[y, r["sessions"], _f(r["peak_open_risk_r"]), f"${r['peak_capital']:,.0f}", f"${r['average_capital']:,.0f}"]
             for y, r in ov["as_traded"]["by_year"].items()] or [["none", 0, "n/a", "n/a", "n/a"]]),
           ("h2", "Equity-only comparison (same rules on SPY, IWM, EFA and EEM alone)"),
           ("table", ["run", "trades", "entry days", "average net R [95% CI]", "average at $0.02", "max drawdown (R)",
                      "longest losing streak"],
            [["every-signal", eq["every_signal"]["trades"], eq["every_signal"]["entry_days"], _ci(eq["every_signal"]),
              _f(eq["every_signal"]["average_r_at_0_02"]), "", ""],
             ["as-traded", eq["as_traded"]["trades"], eq["as_traded"]["entry_days"], _ci(eq["as_traded"]),
              _f(eq["as_traded"]["average_r_at_0_02"]), _f(eq["as_traded"]["max_drawdown_r"]),
              eq["as_traded"]["longest_losing_streak"]]]),
           ("p", f"Cross-asset every-signal for comparison: {_ci(m)} over {m['trades']} trades."),
           ("h2", "Skips and exclusions"),
           ("p", f"{sk['signals']:,} signals; {sk['repeat_signals']:,} repeat signals while the fund's trade was open "
                 f"(counted, not traded). As-traded: {sk['as_traded_refused_total']:,} refused by the exposure limit, "
                 f"{sk['as_traded_repeat_signals']:,} repeats."),
           ("h3", f"Skipped signals ({sk['skipped_signals_total']})"),
           ("table", ["reason", "count"], table(sk["skipped_signals_by_reason"])),
           ("h3", f"Trade gaps, trade excluded ({len(sk['trade_gaps'])})"),
           ("table", ["symbol", "signal day", "missing session", "reason"], gap_rows(sk["trade_gaps"])),
           ("h3", f"As-traded trade gaps ({len(sk['as_traded_trade_gaps'])})"),
           ("table", ["symbol", "signal day", "missing session", "reason"], gap_rows(sk["as_traded_trade_gaps"])),
           ("h3", f"Trades still open at the end of the development window, excluded ({len(sk['open_at_window_end'])}; "
                  f"as-traded {len(sk['as_traded_open_at_window_end'])})"),
           ("table", ["symbol", "signal day", "entry day"],
            [[o["symbol"], o["signal"], o["entry"]] for o in sk["open_at_window_end"]] or [["none", "", ""]]),
           ("h3", f"Excluded fund-days ({sk['excluded_days_total']:,})"),
           ("table", ["reason", "count"], table(sk["excluded_days_by_reason"])),
           ("p", f"Distributions that could not be derived: {len(sk['distributions_not_derivable'])}; steps within "
                 f"price rounding, credited to no trade: {len(sk['distributions_within_rounding'])} (listed in the "
                 f"JSON report)."),
           ("h2", "Survivorship (report only)"),
           ("p", f"{sv['funds_with_bars']} of {sv['funds_expected']} funds have stored bars. Unservable: "
                 f"{', '.join(f'{s} ({r})' for s, r in sv['unservable'].items()) or 'none'}."),
           ("h2", "Data"),
           ("p", f"Missing bars (either series), pooled over post-2002 development fund-days (the gate's population), "
                 f"each fund counted from its first bar: {da['missing_bar_fund_days']:,} of {da['fund_days']:,} = "
                 f"{da['missing_bar_share']:.3%} (limit {da['missing_bar_limit']:.0%}). On $10M-eligible fund-days: "
                 f"{da['eligible_missing']:,} of {da['eligible_fund_days']:,} = {da['eligible_missing_share']:.3%}. "
                 f"Whole development window: {da['whole_window']['missing']:,} of {da['whole_window']['fund_days']:,} = "
                 f"{da['whole_window']['missing_bar_share']:.3%}."),
           ("table", ["fund", "first bar", "days", "missing", "rate", "eligible days", "eligible missing"],
            [[s, r["first_bar"], f"{r['days']:,}", r["missing_count"], f"{r['rate']:.3%}", f"{r['eligible_days']:,}",
              r["eligible_missing"]] for s, r in da["per_fund"].items()]),
           ("p", f"{da['bars_not_used']} bars were not used (no NYSE session, unusable, or not in the fixed universe)."),
           ("p", f"Caveat: {rep['caveat']}"),
           ("h2", "Verdict rules checked"),
           ("table", ["rule"], [[x] for x in vd["all_rules"]] or [["none triggered"]])]
    if vd.get("edge_rule_on_data_as_is"):
        out.append(("p", f"For information only, the edge test on the data as it stands: {vd['edge_rule_on_data_as_is']}"
                         + (f" ({'; '.join(vd['edge_rule_failures'])})." if vd["edge_rule_failures"] else ".")))
    return out


def render_markdown(rep: dict) -> str:
    return _render_markdown(rep, blocks(rep))


def render_html(rep: dict) -> str:
    return _render_html(rep, blocks(rep), title="Strategy #5 verdict")


# --- the command ---------------------------------------------------------------------------------------------------


def _latest_session(store: Path) -> date | None:
    """The latest stored session, reading only the session column (no prices of the held-out period)."""
    col = pq.read_table(store, columns=["session"]).column("session").to_pylist()
    return max(col) if col else None


def load_development() -> tuple[dict, dict, dict, date]:
    """Development bars of the 16 funds: the held-out start is fixed from the latest stored session, then only
    sessions before it are read from each store."""
    stores = {s: {w: daily_store(s, w) for w in ("TRADES", "ADJUSTED_LAST") if daily_store(s, w).exists()}
              for s in X.UNIVERSE}
    latest = max((d for by in stores.values() for p in by.values() if (d := _latest_session(p))), default=None)
    if latest is None:
        raise SystemExit("REFUSED: no stored bars for any Strategy #5 fund")
    heldout = heldout_start_for(latest)
    actual, adjusted, not_servable = {}, {}, {}
    for s, by in stores.items():
        got = {w: load_daily(p, before=heldout)[0] for w, p in by.items()}
        if not any(got.values()):
            not_servable[s] = "no stored bars"
            continue
        for what, into in (("TRADES", actual), ("ADJUSTED_LAST", adjusted)):
            if got.get(what):
                into[s] = to_bars(got[what])
    return actual, adjusted, not_servable, heldout


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "docs" / "reports")
    a = p.parse_args(argv)
    if get_variant(VARIANT).strategy != 5:
        raise SystemExit(f"REFUSED: variant {VARIANT} is not a strategy #5 variant")
    require_committed(REGISTRY_FILE)
    actual, adjusted, not_servable, heldout = load_development()
    first = min(b.date.astimezone(ET).date() for bars in (*actual.values(), *adjusted.values()) for b in bars)
    rep = analyze(actual, adjusted, not_servable, (first, development_end(actual, heldout)), heldout,
                  load_costs(VARIANT), variants_counted())
    md = render_markdown(rep)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / f"{REPORT_NAME}.json").write_text(json.dumps(rep, indent=2) + "\n")
    (a.out_dir / f"{REPORT_NAME}.md").write_text(md)
    (a.out_dir / f"{REPORT_NAME}.html").write_text(render_html(rep))
    print(md)


if __name__ == "__main__":
    main()
