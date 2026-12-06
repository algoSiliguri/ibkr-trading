"""Per-direction metrics with bootstrap intervals, as a JSON-ready dict and a Markdown summary.

Pure functions over a signal scan and trade runs. Metrics are on per-trade Net R; a direction-day
lost to a gap is not a trade and is listed, not counted. The sensitivity run repeats the trades
at $0.02/share slippage (PRODUCT.md "Strategy rules").
"""

import math
import random
from dataclasses import replace
from decimal import Decimal

from research.signals import SignalScan
from research.trades import Costs, Trade, TradeRun, simulate_trades

MIN_TRADES = 100  # fewer is an Insufficient sample (PRODUCT.md "Research method")
RESAMPLES = 10_000
SEED = 20251205
SENSITIVITY_SLIPPAGE = Decimal("0.02")
METRICS = ("expectancy_r", "win_rate", "reward_to_risk", "max_drawdown_r")


def metrics(r: list[float]) -> dict:
    """Expectancy, win rate, realised reward-to-risk (average win / average loss) and maximum drawdown
    (largest fall of cumulative R from a peak, the start counting as a peak), all in R."""
    n = len(r)
    if n == 0:
        return {"trades": 0, **dict.fromkeys(METRICS)}
    wins, losses = [x for x in r if x > 0], [x for x in r if x < 0]
    cum = peak = dd = 0.0
    for x in r:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    rr = (sum(wins) / len(wins)) / (-sum(losses) / len(losses)) if wins and losses else None
    return {"trades": n, "expectancy_r": sum(r) / n, "win_rate": len(wins) / n, "reward_to_risk": rr,
            "max_drawdown_r": dd}


def bootstrap(r: list[float], resamples: int = RESAMPLES, seed: int = SEED, days: list | None = None) -> dict:
    """95% percentile interval per metric. Expectancy, win rate and reward-to-risk resample whole sessions
    (`days[i]` is the session of trade `r[i]`; omitted, every trade is its own session), keeping all their
    trades; maximum drawdown resamples circular blocks of sqrt(n) trades."""
    rng = random.Random(seed)
    n = len(r)
    by: dict = {}
    for i, x in enumerate(r):
        by.setdefault(i if days is None else days[i], []).append(x)
    groups = list(by.values())
    block = max(1, math.isqrt(n))  # drawdown depends on order: resample contiguous blocks to keep loss streaks
    draws = {k: [] for k in METRICS}
    for _ in range(resamples):
        iid = metrics([x for g in rng.choices(groups, k=len(groups)) for x in g])
        starts = [rng.randrange(n) for _ in range(-(-n // block))]
        blocked = [r[(s + j) % n] for s in starts for j in range(block)][:n]
        m = {**iid, "max_drawdown_r": metrics(blocked)["max_drawdown_r"]}
        for k in METRICS:
            draws[k].append(m[k])
    # A metric undefined in more than 2.5% of resamples (e.g. no losing trade drawn) has no honest interval.
    return {k: _interval([x for x in v if x is not None]) if sum(x is None for x in v) <= 0.025 * resamples
            else None for k, v in draws.items()}


def _interval(v: list[float]):
    if not v:
        return None
    v = sorted(v)
    return v[int(0.025 * (len(v) - 1))], v[int(round(0.975 * (len(v) - 1)))]


def _direction(trades: list, resamples: int) -> dict:
    r = [float(t.net_r) for t in trades]
    m = metrics(r)
    days = [t.signal.session for t in trades]
    ci = bootstrap(r, resamples, days=days) if r else dict.fromkeys(METRICS)
    out = {"trades": m["trades"], "sessions": len(set(days))}
    for k in METRICS:
        out[k] = m[k]
        out[f"{k}_ci"] = list(ci[k]) if ci[k] else None
    out["expectancy_ci"] = out["expectancy_r_ci"]  # the headline interval
    if len(r) < MIN_TRADES:
        out["sample"], out["verdict"] = "Insufficient sample", None
    else:
        lo, hi = out["expectancy_r_ci"]
        out["sample"] = "Sufficient"
        out["verdict"] = "positive" if lo > 0 else "negative" if hi < 0 else "inconclusive"
    return out


def _row(t: Trade) -> dict:
    p = lambda d: f"{d.normalize():f}"
    return {"session": str(t.signal.session), "direction": t.direction, "entry_time": t.entry_time.isoformat(),
            "entry_price": p(t.entry_price), "stop": p(t.stop), "target": p(t.target), "shares": t.shares,
            "exit_time": t.exit_time.isoformat(), "exit_price": p(t.exit_price), "exit_reason": t.exit_reason,
            "ambiguous": t.ambiguous, "net_r": float(t.net_r)}


def _section(scan, run: TradeRun, slippage: Decimal, resamples: int) -> dict:
    ordered = sorted(run.trades, key=lambda t: t.entry_time)
    gaps = [{"session": str(g.session), "direction": g.direction, "breakout": g.breakout.isoformat(),
             "missing": g.missing.isoformat(), "reason": g.reason, "stage": "setup"} for g in scan.gaps]
    gaps += [{"session": str(g.signal.session), "direction": g.signal.direction,
              "breakout": g.signal.breakout.isoformat(), "missing": g.missing.isoformat(), "reason": g.reason,
              "stage": "open trade"} for g in run.gaps]
    skipped_days = [{"session": str(d.session), "reason": d.reason} for d in scan.skipped_days]
    skipped = [{"session": str(s.signal.session), "direction": s.signal.direction, "reason": s.reason}
               for s in run.skipped_signals]
    ambiguous = [_row(t) for t in ordered if t.ambiguous]
    return {"slippage_per_share": f"{slippage.normalize():f}",
            "long": _direction([t for t in ordered if t.direction == "long"], resamples),
            "short": _direction([t for t in ordered if t.direction == "short"], resamples),
            "trade_rows": [_row(t) for t in ordered], "skipped_days": skipped_days, "skipped_signals": skipped,
            "ambiguous_bars": ambiguous, "gaps": gaps,
            "counts": {"skipped_days": len(skipped_days), "skipped_signals": len(skipped),
                       "ambiguous_bars": len(ambiguous), "gaps": len(gaps)}}


def build_report(symbol: str, scan: SignalScan, base: TradeRun, sens: TradeRun, sessions: int,
                 slippage: tuple[Decimal, Decimal] = (Decimal("0.01"), SENSITIVITY_SLIPPAGE),
                 resamples: int = RESAMPLES, variant: int = 1, variants_tried: int = 1,
                 period: str = "development") -> dict:
    """`base` and `sens` are the same signals simulated at the two slippages (see `simulate_both`)."""
    return {"symbol": symbol, "variant": variant, "variants_tried": variants_tried,
            "period": period, "sessions": sessions, "min_trades": MIN_TRADES,
            "bootstrap": {"resamples": resamples, "seed": SEED, "confidence": 0.95},
            "baseline": _section(scan, base, slippage[0], resamples),
            "sensitivity": _section(scan, sens, slippage[1], resamples)}


def simulate_both(bars, scan: SignalScan, costs: Costs, as_of=None) -> tuple[TradeRun, TradeRun]:
    return (simulate_trades(bars, scan.signals, costs, as_of=as_of),
            simulate_trades(bars, scan.signals, replace(costs, slippage_per_share=SENSITIVITY_SLIPPAGE),
                            as_of=as_of))


def render_markdown(rep: dict) -> str:
    out = [f"# {rep['symbol']} report, variant #{rep['variant']} "
           f"({rep['variants_tried']} variant{'s' if rep['variants_tried'] != 1 else ''} tried, {rep['period']} period)\n",
           f"{rep['sessions']} sessions. Net R after commission and slippage. Intervals: 95% bootstrap (whole sessions; maximum drawdown: blocks of trades), "
           f"{rep['bootstrap']['resamples']:,} resamples, seed {rep['bootstrap']['seed']}. "
           f"A direction with fewer than {rep['min_trades']} trades is an Insufficient sample: no verdict.\n"]
    for key, title in (("baseline", "Baseline"), ("sensitivity", "Sensitivity")):
        run = rep[key]
        out.append(f"## {title}: slippage ${Decimal(run['slippage_per_share']):.2f}/share per side\n")
        out.append("| direction | trades | sessions | expectancy R [95% CI] | win rate [95% CI] | reward-to-risk [95% CI] "
                   "| max drawdown R [95% CI] | sample | verdict |\n|---|---|---|---|---|---|---|---|---|")
        for d in ("long", "short"):
            m = run[d]
            cell = lambda k, pct=False: _cell(m[k], m[f"{k}_ci"], pct)
            out.append(f"| {d} | {m['trades']} | {m['sessions']} | {cell('expectancy_r')} | {cell('win_rate', True)} "
                       f"| {cell('reward_to_risk')} | {cell('max_drawdown_r')} | {m['sample']} "
                       f"| {m['verdict'] or 'none'} |")
        c = run["counts"]
        out.append(f"\nSkipped days {c['skipped_days']}, skipped signals {c['skipped_signals']}, "
                   f"ambiguous bars {c['ambiguous_bars']}, gaps {c['gaps']}.\n")
    if "pool" in rep:
        from research.pool_verdict import render_pool_markdown
        out.append(render_pool_markdown({**rep, "pool": rep["pool"]}))
    return "\n".join(out)


def _cell(v, ci, pct=False) -> str:
    if v is None:
        return "n/a"
    f = (lambda x: f"{100 * x:.1f}%") if pct else (lambda x: f"{x:.2f}")
    return f"{f(v)} [{f(ci[0])}, {f(ci[1])}]" if ci else f(v)
