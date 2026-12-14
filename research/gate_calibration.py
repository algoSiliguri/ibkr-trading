"""Verdict-gate calibration (#199): can the `Daily verdict rules v2` gates pass a genuinely good trend strategy?

    uv run python -m research.gate_calibration [--out-dir docs/reports] [--histories 1000]

Synthetic data only: independent trades, one per entry day, win probability p, win +W R, loss -1R. No stored bars, no
strategy result, no broker. Each gate is applied as PRODUCT.md "Daily verdict rules v2" defines it:
sample (>= 100 trades and >= 100 entry days), edge (average >= +0.10R and 95% bootstrap CI lower bound > 0), losing
streak (longest run of losing entry days <= 12), max as-traded drawdown (<= 20R on the cumulative curve from 0).
The $0.02/share sensitivity leg has no meaning in R-only data and is not simulated.

Every trade is its own entry day, so the day-bootstrap is a plain trade bootstrap. With two-valued trades a resample's
average depends only on its win count, so it is drawn as a Binomial(n, wins/n): the same distribution, far cheaper.
"""

import argparse
import json
from pathlib import Path

import numpy as np

SEED = 199
HISTORIES = 1000
RESAMPLES = 10_000
PS = (0.25, 0.30, 0.35, 0.40)
WS = (2.5, 3.0, 4.0)
LENGTHS = (150, 300, 600)
MIN_TRADES = 100
MIN_DAYS = 100
EDGE_AVG_R = 0.10
MAX_STREAK = 12
MAX_DRAWDOWN_R = 20.0
GOOD_EXPECTANCY = 0.20
GATES = ("sample", "edge", "streak", "drawdown")


def expectancy(p: float, w: float) -> float:
    return round(p * w - (1 - p), 10)


def longest_loss_streak(wins: np.ndarray) -> np.ndarray:
    """Per history (row), the longest run of losing entry days (`wins` is a boolean matrix, False = loss)."""
    run = np.zeros(wins.shape[0], dtype=int)
    best = np.zeros(wins.shape[0], dtype=int)
    for j in range(wins.shape[1]):
        run = np.where(wins[:, j], 0, run + 1)
        best = np.maximum(best, run)
    return best


def max_drawdown(r: np.ndarray) -> np.ndarray:
    """Per history, the largest peak-to-trough fall of the cumulative net R curve, which starts at 0."""
    curve = np.concatenate([np.zeros((r.shape[0], 1)), np.cumsum(r, axis=1)], axis=1)
    return (np.maximum.accumulate(curve, axis=1) - curve).max(axis=1)


def simulate_case(p: float, w: float, n: int, histories: int = HISTORIES, seed: int = SEED,
                  resamples: int = RESAMPLES) -> dict:
    rng = np.random.default_rng([seed, round(p * 1000), round(w * 10), n])
    wins = rng.random((histories, n)) < p
    r = np.where(wins, w, -1.0)
    k = wins.sum(axis=1)
    avg = r.mean(axis=1)
    boot_k = rng.binomial(n, (k / n)[:, None], size=(histories, resamples))
    boot_avg = (boot_k * w - (n - boot_k)) / n
    ci_low = np.percentile(boot_avg, 2.5, axis=1)
    streak = longest_loss_streak(wins)
    dd = max_drawdown(r)
    passed = {
        "sample": np.full(histories, n >= MIN_TRADES and n >= MIN_DAYS),  # one trade per entry day
        "edge": (avg >= EDGE_AVG_R) & (ci_low > 0),
        "streak": streak <= MAX_STREAK,
        "drawdown": dd <= MAX_DRAWDOWN_R,
    }
    passed["all"] = np.logical_and.reduce([passed[g] for g in GATES])
    return {"passed": passed, "longest_streak": streak, "max_drawdown": dd}


def run_study(histories: int = HISTORIES, seed: int = SEED, resamples: int = RESAMPLES) -> dict:
    cases = []
    for p in PS:
        for w in WS:
            for n in LENGTHS:
                res = simulate_case(p, w, n, histories, seed, resamples)
                rates = {g: float(res["passed"][g].mean()) for g in (*GATES, "all")}
                cases.append({"p": p, "win_r": w, "trades": n, "true_expectancy_r": expectancy(p, w), "pass_rate": rates})
    flagged = [c for c in cases if c["true_expectancy_r"] >= GOOD_EXPECTANCY and c["pass_rate"]["all"] < 0.5]
    return {"histories": histories, "seed": seed, "bootstrap_resamples": resamples, "loss_r": -1.0,
            "rules": "PRODUCT.md Daily verdict rules v2", "cases": cases,
            "good_strategy_fails_majority": [{k: c[k] for k in ("p", "win_r", "trades", "true_expectancy_r")}
                                             | {"all_gates": c["pass_rate"]["all"]} for c in flagged]}


def render_markdown(rep: dict) -> str:
    L = ["# Verdict-gate calibration (#199)", "",
         f"Synthetic study, no market data: independent trades, one per entry day, loss -1R, win +W R. "
         f"{rep['histories']:,} histories per case, seed {rep['seed']}, {rep['bootstrap_resamples']:,} bootstrap resamples. "
         "Gates as in `Daily verdict rules v2`; the $0.02 sensitivity leg is not simulated (R-only data).", "",
         "| p | W (R) | trades | true expectancy (R) | sample | edge | streak | drawdown | all gates |",
         "|---|---|---|---|---|---|---|---|---|"]
    for c in rep["cases"]:
        pr = c["pass_rate"]
        L.append(f"| {c['p']:.2f} | {c['win_r']:g} | {c['trades']} | {c['true_expectancy_r']:+.3f} | "
                 + " | ".join(f"{pr[g]:.1%}" for g in (*GATES, "all")) + " |")
    L += ["", f"## Cases with true expectancy of at least +{GOOD_EXPECTANCY:.2f}R that pass all gates less than half the time", ""]
    bad = rep["good_strategy_fails_majority"]
    L += [f"- p={c['p']:.2f}, W={c['win_r']:g}R, {c['trades']} trades: expectancy {c['true_expectancy_r']:+.3f}R, "
          f"all gates {c['all_gates']:.1%}" for c in bad] or ["- None."]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "docs" / "reports")
    ap.add_argument("--histories", type=int, default=HISTORIES)
    a = ap.parse_args(argv)
    if a.histories < 1:
        ap.error("--histories must be positive")
    rep = run_study(a.histories)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "199-verdict-gate-calibration.json").write_text(json.dumps(rep, indent=2) + "\n")
    (a.out_dir / "199-verdict-gate-calibration.md").write_text(render_markdown(rep))


if __name__ == "__main__":
    main()
