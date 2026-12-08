# Strategy #3 variant #1 (registry id 3): verdict on development data (2019-01-02 to 2025-12-03)

Verdict: No verdict. Deciding rule: survivorship: adding the expected missing trades as -1R trades fails the edge rule.

Long only. Net R after commission and slippage ($0.01/share per side; $0.02 sensitivity). Intervals: 95% bootstrap over whole sessions, 10,000 resamples, seed 20251205. 1 variant tried. The held-out period (from 2025-12-04) was not run or used.

Every-signal results are the verdict population: every eligible signal, no position limits.

## Every-signal results

| trades | sessions | average net R [95% CI] | average at $0.02 | win rate | average win R | average loss R | holding days |
|---|---|---|---|---|---|---|---|
| 46056 | 1645 | 0.056 [0.010, 0.103] | 0.049 | 33.9% | 1.888 | -0.883 | 30.545 |

## As-traded run (2 new entries a day, 6 open, strongest breakout first)

| trades | average net R [95% CI] | average at $0.02 | max drawdown (R) | longest losing streak | worst month |
|---|---|---|---|---|---|
| 465 | -0.047 [-0.176, 0.086] | -0.053 | 45.041 | 17 | 2020-03 (-10.744R) |

## Skips and exclusions by reason

46,779 signals on member-days.

### Skipped signals (314)

| reason | count |
|---|---|
| entry skipped: open at or below the stop (gap over 2 ATR) | 136 |
| sizing gives under 1 share | 115 |
| entry on or after the held-out start (left out) | 63 |

### Trade gaps, trade excluded (1)

| reason | count |
|---|---|
| trade gap: actual bar missing or unusable while the trade was open | 1 |

| symbol | signal day | missing session | reason |
|---|---|---|---|
| SLG | 2021-01-13 | 2021-01-21 | actual bar: no bar |

### Trades still open at the end of the development window, excluded from the metrics (408)

Symbol, signal day and entry day of each are listed in the JSON report (skips.open_at_window_end).

### As-traded run, trades not taken

| reason | count |
|---|---|
| as-traded: 6 positions already open on <date> | 44,533 |
| as-traded: 2 new entries already taken on <date> | 1,461 |

### Excluded member-days (9,008)

| reason | count |
|---|---|
| excluded day: missing or unusable bar in a required lookback window | 9,008 |

## Survivorship

Unservable on free IBKR data (mostly acquired or bankrupt): 58,049 of 877,438 member-days = 6.62%. No hard ceiling; the gate is the worst-case check below.

Minus-1R check: 3292 expected missing trades added at -1R (missing member-days x observed trade rate, 49348 trades in 1645 sessions; as-traded: 33 added at its own rate): every-signal average net R -0.015, CI lower bound -0.057, average at $0.02 -0.021; as-traded drawdown 74.752R, losing streak 19; edge rule not met.

Same run on today's member list (503 symbols, all days): 48933 trades in 1654 sessions, average net R 0.118 [CI lower 0.071], average at $0.02 0.111; difference from the point-in-time run 0.062 R.

| symbol | member-days | reason |
|---|---|---|
| ABMD | 1002 | acquired: IBKR has no contract for ABMD |
| AES | 1741 | unknown: IBKR has no contract for AES |
| AGN | 342 | acquired: IBKR has no contract for AGN |
| ALXN | 642 | acquired: IBKR has no contract for ALXN |
| ANSS | 1644 | acquired: IBKR's ANSS is 'LEVERAGE SHARE 1X SH ANT ETF', not 'Ansys' (reused ticker) |
| APC | 152 | acquired: IBKR's APC is 'ARKO PETROLEUM CORP', not 'Anadarko Petroleum' (reused ticker) |
| ATVI | 1207 | acquired: IBKR has no contract for ATVI |
| AVB | 1741 | acquired: IBKR has no contract for AVB |
| CELG | 225 | acquired: IBKR has no contract for CELG |
| CERN | 865 | acquired: IBKR has no contract for CERN |
| CMA | 1377 | unknown: IBKR has no contract for CMA |
| CTLT | 1071 | acquired: IBKR has no contract for CTLT |
| CTRA | 1741 | acquired: IBKR has no contract for CTRA |
| CTXS | 945 | acquired: IBKR has no contract for CTXS |
| CXO | 517 | acquired: IBKR has no contract for CXO |
| DAY | 1057 | acquired: IBKR has no contract for DAY |
| DFS | 1603 | acquired: IBKR has no contract for DFS |
| DISCA | 825 | acquired: IBKR has no contract for DISCA |
| DISCK | 825 | acquired: IBKR has no contract for DISCK |
| DISH | 1123 | unknown: IBKR has no contract for DISH |
| DRE | 945 | acquired: IBKR has no contract for DRE |
| EA | 1741 | acquired: IBKR has no contract for EA |
| ETFC | 445 | acquired: IBKR has no contract for ETFC |
| FL | 152 | unknown: IBKR has no contract for FL |
| FLIR | 596 | acquired: IBKR has no contract for FLIR |
| FRC | 1092 | delisted: IBKR has no contract for FRC |
| HBI | 748 | unknown: IBKR has no contract for HBI |
| HES | 1647 | acquired: IBKR has no contract for HES |
| HFC | 610 | unknown: IBKR has no contract for HFC |
| HOLX | 1741 | acquired: IBKR has no contract for HOLX |
| INFO | 797 | acquired: IBKR's INFO is 'HARBOR PANAGORA DYC LCC ETF', not 'IHS Markit' (reused ticker) |
| IPG | 1737 | acquired: IBKR has no contract for IPG |
| JNPR | 1637 | acquired: IBKR has no contract for JNPR |
| JWN | 370 | unknown: IBKR has no contract for JWN |
| K | 1741 | acquired: IBKR has no contract for K |
| KSU | 744 | acquired: IBKR has no contract for KSU |
| KVUE | 571 | acquired: IBKR has no contract for KVUE |
| LEG | 748 | unknown: IBKR has no contract for LEG |
| LLL | 124 | acquired: IBKR has no contract for LLL |
| MRO | 1486 | acquired: IBKR has no contract for MRO |
| MXIM | 670 | acquired: IBKR has no contract for MXIM |
| NBL | 448 | acquired: IBKR has no contract for NBL |
| NFX | 31 | acquired: IBKR's NFX is 'CORGI NFLX 2X DAILY ETF', not 'Newfield Exploration' (reused ticker) |
| NLSN | 952 | acquired: IBKR has no contract for NLSN |
| PBCT | 820 | acquired: IBKR has no contract for PBCT |
| PXD | 1346 | acquired: IBKR has no contract for PXD |
| QRVO | 1504 | unknown: IBKR has no contract for QRVO |
| RHT | 133 | acquired: IBKR has no contract for RHT |
| RTN | 317 | acquired: IBKR has no contract for RTN |
| SEE | 1249 | unknown: IBKR has no contract for SEE |
| SIVB | 1057 | delisted: IBKR has no contract for SIVB |
| STI | 236 | acquired: IBKR's STI is 'SOLIDION TECHNOLOGY INC', not 'SunTrust Banks' (reused ticker) |
| TECH | 1071 | unknown: IBKR has no contract for TECH |
| TFCF | 53 | unknown: IBKR has no contract for TFCF |
| TFCFA | 53 | unknown: IBKR has no contract for TFCFA |
| TIF | 508 | acquired: IBKR has no contract for TIF |
| TSS | 182 | acquired: IBKR has no contract for TSS |
| TWTR | 966 | acquired: IBKR has no contract for TWTR |
| VAR | 578 | acquired: IBKR has no contract for VAR |
| VIAB | 234 | acquired: IBKR has no contract for VIAB |
| WBA | 1673 | acquired: IBKR has no contract for WBA |
| WBD | 916 | acquired: IBKR has no contract for WBD |
| WCG | 269 | acquired: IBKR has no contract for WCG |
| WRK | 1386 | unknown: IBKR has no contract for WRK |
| XEC | 293 | acquired: IBKR has no contract for XEC |
| XLNX | 787 | acquired: IBKR has no contract for XLNX |

## Data

Missing daily bars (either series), servable members: 4,275 of 819,389 member-days = 0.522% (limit 1%).

0 bars were not used (no NYSE session, or unusable).

Caveat: IBKR documents its TRADES daily bars as split-adjusted, so "actual" prices are as of the fetch date; splits are not undone here.

## Verdict rules checked

| rule |
|---|
| survivorship: adding the expected missing trades as -1R trades fails the edge rule |

For information only, the edge rule on the data as it stands: not met (average net R 0.056 is below +0.10; as-traded max drawdown 45.041R is above 20R; as-traded longest losing streak 17 is above 12).
