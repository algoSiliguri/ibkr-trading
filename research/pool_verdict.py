"""Pool verdict per direction (PRODUCT.md "Decision rules"). Pure functions over pooled net R.

Order of rules: gaps above 5% of direction-days, or fewer than 100 pooled trades, give No verdict;
otherwise Edge needs the 95% CI lower bound of average net R above 0 at $0.01/share slippage and the
average above 0 at $0.02/share. Anything else is No edge, including a lower bound at exactly 0.
"""

import json
import random
from collections import defaultdict
from datetime import date
from pathlib import Path

from research.report import MIN_TRADES, RESAMPLES, SEED, _interval

POOL_FILE = Path(__file__).parent.parent / "pool" / "top10.json"
GAP_LIMIT = 0.05
SURVIVORSHIP_NOTE = ("Survivorship bias: the pool is picked from today's S&P 100 list, so it favours "
                     "companies that did well enough to stay in the index.")
SINGLE_NOTE = "pipeline check, no verdict"


def committed_pool() -> tuple[set[str], date]:
    """The committed top-10 symbols and the first day of the period they were ranked over."""
    d = json.loads(POOL_FILE.read_text())
    return {s["symbol"] for s in d["top10"]}, date.fromisoformat(d["period"][0])


def _avg(r: list[float]):
    return sum(r) / len(r) if r else None


def session_bootstrap(r: list[float], days: list, resamples: int = RESAMPLES, seed: int = SEED):
    """95% interval of average net R, resampling whole sessions (PRODUCT.md "Evidence"). `days[i]` is the session
    of trade `r[i]`; trades of different stocks on one day share a session. Each resample draws as many sessions
    as there are, with replacement, keeps all their trades and takes total net R over total trades."""
    by: dict = defaultdict(lambda: [0.0, 0])
    for x, d in zip(r, days, strict=True):
        by[d][0] += x
        by[d][1] += 1
    tot = list(by.values())
    rng = random.Random(seed)
    draws = []
    for _ in range(resamples):
        pick = rng.choices(tot, k=len(tot))
        draws.append(sum(t for t, _ in pick) / sum(n for _, n in pick))
    return _interval(draws)


def verdict(base_r: list[float], sens_r: list[float], gap_days: int, direction_days: int,
            resamples: int = RESAMPLES, days: list | None = None) -> dict:
    """`base_r` / `sens_r`: the same pooled trades' net R at $0.01 and $0.02 slippage. `days`: the session of
    each `base_r` trade; omitted, every trade is its own session (hand-made samples only)."""
    days = list(range(len(base_r))) if days is None else days
    gap_share = gap_days / direction_days if direction_days else 0.0
    out = {"trades": len(base_r), "gap_days": gap_days, "direction_days": direction_days, "gap_share": gap_share,
           "sessions": len(set(days)), "average_r": _avg(base_r), "ci_low": None, "ci_high": None, "sensitivity_average_r": _avg(sens_r)}
    if gap_share > GAP_LIMIT:
        return {**out, "verdict": "No verdict",
                "reason": f"{gap_days} of {direction_days} direction-days excluded for gaps (over 5%)"}
    if len(base_r) < MIN_TRADES:
        return {**out, "verdict": "No verdict",
                "reason": f"insufficient sample: {len(base_r)} of {MIN_TRADES} trades"}
    lo, hi = session_bootstrap(base_r, days, resamples)
    out.update(ci_low=lo, ci_high=hi)
    if lo > 0 and out["sensitivity_average_r"] > 0:
        return {**out, "verdict": "Edge", "reason": "CI lower bound above 0 and average above 0 at $0.02/share"}
    why = ("CI lower bound at or below 0" if lo <= 0
           else "average net R not above 0 at $0.02/share")
    return {**out, "verdict": "No edge", "reason": why}


def verdict_with_check(base_r, sens_r, amb_base_r, amb_sens_r, gap_days, direction_days,
                       resamples: int = RESAMPLES, days: list | None = None, amb_days: list | None = None) -> dict:
    """The verdict plus the ambiguous-bar check: rerun with every ambiguous bar counted as a target."""
    main = verdict(base_r, sens_r, gap_days, direction_days, resamples, days)
    alt = verdict(amb_base_r, amb_sens_r, gap_days, direction_days, resamples, amb_days)
    changed = alt["verdict"] != main["verdict"]
    main["decision"] = ("Pending: ambiguous bars change the verdict" if changed else main["verdict"])
    main["ambiguous_check"] = {
        "verdict": alt["verdict"], "average_r": alt["average_r"], "ci_low": alt["ci_low"], "changed": changed,
        "note": (f"verdict changes to {alt['verdict']}: fetch 1-minute bars for the ambiguous trades before deciding"
                 if changed else "verdict unchanged")}
    return main


def build_pool(runs: list[dict], resamples: int = RESAMPLES, committed: set[str] | None = None) -> dict:
    """`runs`: one dict per symbol with the single-symbol `report`, plus `sessions`, `gap_days` (per direction)
    and `r` (per direction: base, sens, amb_base, amb_sens lists of net R) and `days` (per direction: the session of
    each base and amb_base trade). Returns the pooled section:
    a verdict per direction with per-stock rows beside it. One symbol is a pipeline check with no verdict."""
    single = len(runs) == 1
    committed = committed_pool()[0] if committed is None else committed
    symbols = {r["report"]["symbol"] for r in runs}
    official = symbols == committed  # only the committed pool gives a strategy verdict
    note = SINGLE_NOTE if single else "diagnostic only, not the committed pool"
    out = {"symbols": [r["report"]["symbol"] for r in runs], "survivorship_note": SURVIVORSHIP_NOTE,
           "single_symbol": single, "single_note": note if not official else None, "official": official}
    for d in ("long", "short"):
        pooled = {k: [x for r in runs for x in r["r"][d][k]] for k in ("base", "sens", "amb_base", "amb_sens")}
        dd = {k: [x for r in runs for x in r["days"][d][k]] for k in ("base", "amb_base")}
        gaps = sum(r["gap_days"][d] for r in runs)
        days = sum(r["sessions"] for r in runs)
        v = verdict_with_check(pooled["base"], pooled["sens"], pooled["amb_base"], pooled["amb_sens"],
                               gaps, days, resamples, dd["base"], dd["amb_base"])
        if not official:  # numbers stay for diagnosis; no verdict, in any field
            v["verdict"] = v["decision"] = v["ambiguous_check"]["verdict"] = "No verdict"
            v["reason"] = note
            v["ambiguous_check"].update(changed=False, note="not applicable: " + note)
        v["per_stock"] = [{"symbol": r["report"]["symbol"], "trades": len(r["r"][d]["base"]),
                           "average_r": _avg(r["r"][d]["base"]), "sensitivity_average_r": _avg(r["r"][d]["sens"]),
                           "gap_days": r["gap_days"][d], "direction_days": r["sessions"]} for r in runs]
        out[d] = v
    return out


def build_pool_report(runs: list[dict], variant: int, variants_tried: int, resamples: int = RESAMPLES,
                      committed: set[str] | None = None) -> dict:
    """The JSON for a pool run: the pooled verdicts with per-stock rows."""
    return {"kind": "pool", "variant": variant, "variants_tried": variants_tried, "period": "development",
            "sessions": sum(r["sessions"] for r in runs), "min_trades": MIN_TRADES,
            "pool": build_pool(runs, resamples, committed)}


def _f(v, nd=3) -> str:
    return "n/a" if v is None else f"{v:.{nd}f}"


def render_pool_markdown(rep: dict) -> str:
    p = rep["pool"]
    out = [f"# Pool verdict, variant #{rep['variant']} ({rep['variants_tried']} variants tried, "
           f"{rep['period']} period)\n", f"Pool: {', '.join(p['symbols'])}. {p['survivorship_note']}\n"]
    if p["single_note"]:
        out.append(f"{p['single_note'].capitalize()}.\n")
    for d in ("long", "short"):
        v = p[d]
        c = v["ambiguous_check"]
        out.append(f"## {d.capitalize()}: {v['decision']}\n\n{v['reason']}. Trades {v['trades']} in {v['sessions']} sessions, average net R "
                   f"{_f(v['average_r'])} (95% session-bootstrap CI lower bound {_f(v['ci_low'])}), at $0.02/share "
                   f"{_f(v['sensitivity_average_r'])}. Gap days {v['gap_days']} of {v['direction_days']}. "
                   f"Ambiguous-bar check: {c['note']}.\n")
        out.append("| stock | trades | average net R | average net R at $0.02 | gap days |\n|---|---|---|---|---|")
        out += [f"| {s['symbol']} | {s['trades']} | {_f(s['average_r'])} | {_f(s['sensitivity_average_r'])} "
                f"| {s['gap_days']} of {s['direction_days']} |" for s in v["per_stock"]]
        out.append("")
    return "\n".join(out)
