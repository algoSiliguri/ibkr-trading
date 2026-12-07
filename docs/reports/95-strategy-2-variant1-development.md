# Strategy #2 variant #1 (registry id 2): verdict on development data (2019-01-02 to 2025-12-03)

Verdict: No verdict. Deciding rule: data: 171 of 648 members (26.4%) have fewer than 3 Item 2.02 filings per 12 months or no CIK, over the 2% limit.

Long only. Net R after commission and slippage ($0.01/share per side; $0.02 sensitivity). Intervals: 95% bootstrap over whole sessions, 10,000 resamples, seed 20251205. 1 variant tried. The held-out period (from 2025-12-04) was not run or loaded.

Every-signal results are the verdict population: every eligible signal, no position limits.

## Every-signal results

| trades | sessions | average net R [95% CI] | average at $0.02 | win rate | average win R | average loss R | holding days |
|---|---|---|---|---|---|---|---|
| 21375 | 1238 | 0.008 [-0.031, 0.045] | 0.002 | 55.8% | 0.411 | -0.501 | 1.792 |

## As-traded run (2 new entries a day, 6 open, lowest RSI first)

| trades | max drawdown (R) | longest losing streak | worst month |
|---|---|---|---|
| 2247 | 40.969 | 11 | 2020-03 (-12.809R) |

## Skips and exclusions by reason

36,907 signals on member-days; 74 more left out because their trade could still be open on the held-out start.

### Skipped signals (15532)

| reason | count |
|---|---|
| entry day is Friday | 7,640 |
| event filter: predicted filing window overlaps the trade | 5,036 |
| event filter: filing in the last 5 sessions | 2,435 |
| entry skipped: open at or above the 5-day average (target already reached) | 324 |
| sizing gives under 1 share | 63 |
| entry skipped: open at or below the stop (gap over 2 ATR) | 34 |

### Trade gaps, trade excluded (0)

| reason | count |
|---|---|
| none | 0 |

### As-traded run, trades not taken

| reason | count |
|---|---|
| as-traded: 2 new entries already taken on <date> | 17,163 |
| as-traded: 6 positions already open on <date> | 1,965 |

### Excluded member-days (9,008)

| reason | count |
|---|---|
| excluded day: insufficient history | 7,875 |
| excluded day: missing or unusable bar in the 200-session window | 1,133 |

## Survivorship

Not servable by IBKR (mostly acquired or bankrupt): 58,049 of 877,438 member-days = 6.62% (limit 3%).

Minus-1R check: 1514 expected missing trades added at -1R (missing member-days x observed trade rate): average net R -0.058, CI lower bound -0.095, average at $0.02 -0.064; edge rule on those parts not met.

Same run on today's member list (503 symbols, all days): 22142 trades, average net R 0.008 [CI lower -0.029], average at $0.02 0.002; difference from the point-in-time run -0.000 R.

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

## Events

The event filter skipped 5036 signals by the predicted schedule and 2435 by a filing in the last 5 sessions.

Trades that ran into a filing the schedule missed (kept in the results above): 75, average net R 0.140.

| symbol | session | filing accepted | net R |
|---|---|---|---|
| AEE | 2020-02-24 | 2020-02-26T07:41:38-05:00 | 0.11 |
| AEE | 2020-02-25 | 2020-02-26T07:41:38-05:00 | 0.12 |
| AEP | 2021-07-21 | 2021-07-22T07:01:20-04:00 | 0.40 |
| ALB | 2021-01-29 | 2021-02-02T16:15:04-05:00 | 0.03 |
| APO | 2024-12-30 | 2025-01-02T16:30:24-05:00 | 0.18 |
| APO | 2024-12-31 | 2025-01-02T16:30:24-05:00 | 0.16 |
| BIIB | 2025-10-10 | 2025-10-14T16:19:10-04:00 | -0.45 |
| BIIB | 2025-10-13 | 2025-10-14T16:19:10-04:00 | -0.13 |
| BKR | 2023-10-25 | 2023-10-25T17:04:58-04:00 | 0.40 |
| BKR | 2024-07-24 | 2024-07-25T17:10:57-04:00 | 0.77 |
| BKR | 2025-01-28 | 2025-01-30T17:10:06-05:00 | 1.19 |
| BKR | 2025-01-29 | 2025-01-30T17:10:06-05:00 | 0.71 |
| BRK.B | 2020-08-17 | 2020-08-17T16:05:57-04:00 | 0.06 |
| BRO | 2024-10-28 | 2024-10-28T17:06:36-04:00 | 0.42 |
| CDNS | 2021-02-22 | 2021-02-22T16:06:20-05:00 | 0.29 |
| COF | 2021-01-26 | 2021-01-26T16:05:37-05:00 | 0.20 |
| CPAY | 2019-11-05 | 2019-11-06T16:07:27-05:00 | -0.34 |
| CSCO | 2021-08-18 | 2021-08-18T16:10:56-04:00 | 2.48 |
| DIS | 2021-05-12 | 2021-05-13T16:08:04-04:00 | -1.01 |
| DOV | 2024-10-07 | 2024-10-10T16:30:51-04:00 | 0.51 |
| DOV | 2024-10-08 | 2024-10-10T16:30:51-04:00 | 1.17 |
| DOV | 2024-10-09 | 2024-10-10T16:30:51-04:00 | 0.82 |
| DTE | 2021-02-17 | 2021-02-19T06:42:27-05:00 | -0.11 |
| EFX | 2019-05-08 | 2019-05-10T06:37:32-04:00 | -1.02 |
| EQIX | 2023-05-03 | 2023-05-03T16:07:03-04:00 | 0.89 |
| EQT | 2025-01-27 | 2025-01-30T16:15:19-05:00 | 0.73 |
| ES | 2025-10-13 | 2025-10-14T06:48:19-04:00 | 0.60 |
| EVRG | 2020-02-28 | 2020-03-02T06:06:37-05:00 | 0.61 |
| EXC | 2021-02-22 | 2021-02-24T06:57:33-05:00 | -1.02 |
| EXPE | 2021-05-05 | 2021-05-06T16:05:05-04:00 | 0.34 |
| F | 2025-07-30 | 2025-07-30T16:08:33-04:00 | 0.05 |
| FANG | 2024-01-09 | 2024-01-10T16:00:44-05:00 | 0.21 |
| FANG | 2024-01-10 | 2024-01-10T16:00:44-05:00 | 0.24 |
| FANG | 2024-08-05 | 2024-08-05T16:06:41-04:00 | -0.08 |
| FTV | 2025-02-05 | 2025-02-07T07:37:04-05:00 | -0.24 |
| GS | 2020-07-22 | 2020-07-24T07:04:33-04:00 | -0.30 |
| HLT | 2021-01-15 | 2021-01-19T08:24:15-05:00 | -0.59 |
| HLT | 2024-08-02 | 2024-08-07T06:02:17-04:00 | 0.90 |
| HLT | 2024-08-05 | 2024-08-07T06:02:17-04:00 | 0.08 |
| HON | 2023-12-08 | 2023-12-11T07:00:05-05:00 | 0.80 |
| HON | 2024-07-09 | 2024-07-10T07:01:48-04:00 | 0.61 |
| IRM | 2021-02-19 | 2021-02-24T06:12:21-05:00 | 1.25 |
| IRM | 2021-02-22 | 2021-02-24T06:12:21-05:00 | 1.14 |
| KLAC | 2019-08-05 | 2019-08-05T16:22:53-04:00 | 0.14 |
| LHX | 2019-07-01 | 2019-07-01T16:11:22-04:00 | 0.20 |
| MCO | 2024-04-30 | 2024-05-02T07:00:11-04:00 | 0.82 |
| MLM | 2024-08-05 | 2024-08-08T07:07:08-04:00 | -0.24 |
| MLM | 2024-08-06 | 2024-08-08T07:07:08-04:00 | -0.41 |
| MLM | 2024-08-07 | 2024-08-08T07:07:08-04:00 | -0.18 |
| MSCI | 2021-02-22 | 2021-02-23T08:11:28-05:00 | 0.11 |
| NOW | 2020-10-28 | 2020-10-28T16:13:43-04:00 | 0.17 |
| NVDA | 2021-02-23 | 2021-02-24T16:22:27-05:00 | -0.43 |
| OXY | 2024-07-05 | 2024-07-10T16:15:22-04:00 | 0.02 |
| PFE | 2022-04-18 | 2022-04-20T16:41:43-04:00 | -1.01 |
| PFE | 2022-04-19 | 2022-04-20T16:41:43-04:00 | -0.62 |
| PFE | 2022-04-20 | 2022-04-20T16:41:43-04:00 | -0.56 |
| REGN | 2023-10-02 | 2023-10-05T16:04:38-04:00 | 0.85 |
| REGN | 2023-10-03 | 2023-10-05T16:04:38-04:00 | 0.71 |
| SHW | 2022-01-10 | 2022-01-14T07:07:55-05:00 | -1.01 |
| SWKS | 2019-08-02 | 2019-08-07T16:19:03-04:00 | -0.18 |
| SYK | 2023-08-01 | 2023-08-03T16:12:11-04:00 | 0.64 |
| SYK | 2023-08-02 | 2023-08-03T16:12:11-04:00 | 1.15 |
| TFC | 2020-01-27 | 2020-01-30T06:09:50-05:00 | -1.14 |
| TFC | 2020-01-29 | 2020-01-30T06:09:50-05:00 | -1.04 |
| UPS | 2023-08-04 | 2023-08-08T06:07:20-04:00 | -0.22 |
| URI | 2020-10-27 | 2020-10-28T16:29:35-04:00 | 1.25 |
| URI | 2020-10-28 | 2020-10-28T16:29:35-04:00 | 0.15 |
| URI | 2025-01-29 | 2025-01-29T16:25:19-05:00 | 0.32 |
| VRTX | 2023-02-03 | 2023-02-07T16:07:17-05:00 | 0.21 |
| WAT | 2020-01-31 | 2020-02-04T07:00:43-05:00 | -0.53 |
| WAT | 2025-02-11 | 2025-02-12T06:03:07-05:00 | -1.06 |
| WELL | 2022-05-06 | 2022-05-10T16:28:50-04:00 | -0.17 |
| WELL | 2022-05-09 | 2022-05-10T16:28:50-04:00 | -0.04 |
| WELL | 2022-05-10 | 2022-05-10T16:28:50-04:00 | 0.44 |
| WYNN | 2019-05-07 | 2019-05-09T16:14:42-04:00 | -1.01 |

## Data

Missing daily bars (either series), servable members: 4,275 of 819,389 member-days = 0.522% (limit 1%).

Earnings coverage: 171 of 648 members = 26.4% (145 with no CIK in the committed table, 26 with fewer than 3 Item 2.02 filings in some 12 months of membership; limit 2%).

0 bars were not used (no NYSE session, or unusable).

Caveat: IBKR documents its TRADES daily bars as split-adjusted, so "actual" prices are as of the fetch date; splits are not undone here.

## Verdict rules checked

| rule |
|---|
| data: 171 of 648 members (26.4%) have fewer than 3 Item 2.02 filings per 12 months or no CIK, over the 2% limit |
| survivorship: 58,049 not-servable member-days are 6.62% of member-days, over the 3% limit |
| survivorship: adding the expected missing signals as -1R trades fails the edge rule |

For information only, the edge rule on the data as it stands: not met (average net R 0.008 is below +0.10; 95% CI lower bound -0.031 is not above 0; as-traded max drawdown 40.969R is above 20R).
