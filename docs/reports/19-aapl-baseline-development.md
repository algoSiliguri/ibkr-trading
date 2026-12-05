# AAPL report, variant #1 (1 variant tried, development period)

374 sessions. Net R after commission and slippage. Intervals: 95% bootstrap, 10,000 resamples, seed 20251205. A direction with fewer than 100 trades is an Insufficient sample: no verdict.

## Baseline: slippage $0.01/share per side

| direction | trades | expectancy R [95% CI] | win rate [95% CI] | reward-to-risk [95% CI] | max drawdown R [95% CI] | sample | verdict |
|---|---|---|---|---|---|---|---|
| long | 117 | 0.08 [-0.13, 0.30] | 47.0% [38.5%, 55.6%] | 1.33 [1.09, 1.58] | 11.38 [4.35, 20.94] | Sufficient | inconclusive |
| short | 86 | 0.01 [-0.24, 0.27] | 43.0% [32.6%, 53.5%] | 1.35 [1.07, 1.66] | 11.47 [4.60, 21.42] | Insufficient sample | none |

Skipped days 0, skipped signals 0, ambiguous bars 0, gaps 0.

## Sensitivity: slippage $0.02/share per side

| direction | trades | expectancy R [95% CI] | win rate [95% CI] | reward-to-risk [95% CI] | max drawdown R [95% CI] | sample | verdict |
|---|---|---|---|---|---|---|---|
| long | 117 | 0.07 [-0.14, 0.28] | 47.0% [38.5%, 55.6%] | 1.29 [1.07, 1.54] | 11.88 [4.48, 22.18] | Sufficient | inconclusive |
| short | 86 | -0.00 [-0.25, 0.26] | 43.0% [32.6%, 53.5%] | 1.32 [1.04, 1.62] | 12.16 [4.74, 22.33] | Insufficient sample | none |

Skipped days 0, skipped signals 0, ambiguous bars 0, gaps 0.

