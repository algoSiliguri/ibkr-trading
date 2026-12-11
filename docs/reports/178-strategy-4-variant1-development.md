# Strategy #4 variant #1 (registry id 4): verdict on development data (2002-01-02 to 2023-12-08)

Verdict: No edge. Deciding rule: average net R -0.096 is below +0.10.

Long only. Net R after commission and slippage ($0.01/share per side; $0.02 sensitivity). Intervals: 95% bootstrap over whole trading days, 10,000 resamples, seed 20251205. 1 variant tried. The held-out period (from 2023-12-10) was not run or used.

Every-signal results are the verdict population: every eligible signal, no position limits.

## Every-signal results

| closed trades | distinct entry days | average net R [95% CI] | average at $0.02 | win rate | average win R | average loss R | reward-to-risk | holding days |
|---|---|---|---|---|---|---|---|---|
| 1926 | 337 | -0.096 [-0.213, 0.029] | -0.113 | 52.1% | 0.568 | -0.822 | 0.691 | 3.478 |

## As-traded run (2 new entries a day, 6 open, 2 per group, lowest RSI(2) first)

| closed trades | distinct entry days | average net R [95% CI] | average at $0.02 | win rate | average win R | average loss R | reward-to-risk | max drawdown, trade by trade (R) | longest losing streak (entry days) |
|---|---|---|---|---|---|---|---|---|---|
| 589 | 361 | -0.051 [-0.136, 0.040] | -0.070 | 55.9% | 0.529 | -0.794 | 0.666 | 48.550 | 10 |

## Stress

Stress-on sessions: 1,001. Sessions excluded because today's σ is invalid: 42. Sessions excluded because fewer than 202 prior σ values are valid: 0. Partial-lookback sessions (202 to 251 valid prior values): 504.

## Skips and exclusions by reason

3,280 signals; 1,260 repeat signals while the fund's trade was open (counted, not traded).

### Skipped signals (92)

| reason | count |
|---|---|
| entry skipped: adjusted open at or above the 5-session average (target already reached) | 46 |
| entry skipped: open at or below the stop (gap over 2 ATR) | 40 |
| sizing gives under 1 share | 6 |

### Trade gaps, trade excluded (2)

| reason | count |
|---|---|
| no bar | 1 |
| target exit at the next open: no single bar with an open | 1 |

| symbol | signal day | missing session | reason |
|---|---|---|---|
| XLB | 2007-06-26 | 2007-07-02 | target exit at the next open: no single bar with an open |
| EWA | 2007-06-27 | 2007-07-02 | no bar |

### Trades still open at the end of the development window, excluded from the metrics (0)

Symbol, signal day and entry day of each are listed in the JSON report (skips.open_at_window_end).

### As-traded run, skipped signals (134)

| reason | count |
|---|---|
| entry skipped: adjusted open at or above the 5-session average (target already reached) | 79 |
| entry skipped: open at or below the stop (gap over 2 ATR) | 49 |
| sizing gives under 1 share | 6 |

### As-traded run, trade gaps, trade excluded (1)

| reason | count |
|---|---|
| no bar | 1 |

| symbol | signal day | missing session | reason |
|---|---|---|---|
| EWA | 2007-06-27 | 2007-07-02 | no bar |

As-traded run, trades still open at the end of the development window, excluded from the metrics: 0 (listed in the JSON report).

### As-traded run, trades not taken (2150)

| reason | count |
|---|---|
| as-traded: 2 new entries already taken that day | 1,844 |
| as-traded: 6 positions already open | 178 |
| as-traded: 2 positions already open in group US sectors | 65 |
| as-traded: 2 positions already open in group US broad | 35 |
| as-traded: 2 positions already open in group Europe | 20 |
| as-traded: 2 positions already open in group Asia-Pacific | 7 |
| as-traded: 2 positions already open in group Americas and regional | 1 |

### Excluded fund-days (4,366)

| reason | count |
|---|---|
| N missing or unusable bars among the 21 sessions to <date> | 2,639 |
| N missing or unusable bars among the 21 sessions to <date>; SPY stress: today's volatility is invalid: a SPY close is missing or unusable among the 21 sessions to <date> | 819 |
| SPY stress: today's volatility is invalid: a SPY close is missing or unusable among the 21 sessions to <date> | 567 |
| insufficient history: 21 sessions needed, first bar <date> | 341 |

## Survivorship (report only)

33 of 33 funds have stored bars. Unservable: 0; no bar in the last 5 sessions (closure not verified): 0. Nothing is filled in.

| fund | status |
|---|---|
| none |  |

## Data

Missing bars (either series), pooled over fund-days counted from each fund's first bar: 314 of 181,938 = 0.173% (limit 1%).

On $10M-eligible fund-days: 0 of 135,967 = 0.000%.

| fund | first bar | days | missing | rate | eligible days | eligible missing |
|---|---|---|---|---|---|---|
| DIA | 1999-01-04 | 5,523 | 1 | 0.018% | 5,503 | 0 |
| EEM | 2003-04-11 | 5,202 | 1 | 0.019% | 5,095 | 0 |
| EFA | 2001-08-17 | 5,523 | 1 | 0.018% | 5,502 | 0 |
| EWA | 1999-01-04 | 5,523 | 3 | 0.054% | 4,312 | 0 |
| EWC | 1999-01-04 | 5,523 | 4 | 0.072% | 4,333 | 0 |
| EWD | 1999-01-04 | 5,523 | 19 | 0.344% | 1,099 | 0 |
| EWG | 1999-01-04 | 5,523 | 2 | 0.036% | 4,445 | 0 |
| EWH | 1999-01-04 | 5,523 | 11 | 0.199% | 4,478 | 0 |
| EWI | 1999-01-04 | 5,523 | 25 | 0.453% | 2,773 | 0 |
| EWJ | 1999-01-04 | 5,523 | 11 | 0.199% | 5,214 | 0 |
| EWK | 1999-01-04 | 5,523 | 78 | 1.412% | 19 | 0 |
| EWL | 1999-01-04 | 5,523 | 13 | 0.235% | 2,694 | 0 |
| EWM | 1999-01-04 | 5,523 | 11 | 0.199% | 3,383 | 0 |
| EWN | 1999-01-04 | 5,523 | 33 | 0.598% | 163 | 0 |
| EWO | 1999-01-04 | 5,523 | 20 | 0.362% | 74 | 0 |
| EWP | 1999-01-04 | 5,523 | 31 | 0.561% | 3,374 | 0 |
| EWQ | 1999-01-04 | 5,523 | 11 | 0.199% | 2,964 | 0 |
| EWS | 1999-01-04 | 5,523 | 11 | 0.199% | 3,781 | 0 |
| EWU | 1999-01-04 | 5,523 | 11 | 0.199% | 4,056 | 0 |
| EWW | 1999-01-04 | 5,523 | 2 | 0.036% | 4,638 | 0 |
| IWM | 2000-05-26 | 5,523 | 2 | 0.036% | 5,483 | 0 |
| MDY | 1999-01-04 | 5,523 | 2 | 0.036% | 5,483 | 0 |
| QQQ | 1999-03-10 | 5,523 | 0 | 0.000% | 5,523 | 0 |
| SPY | 1999-01-04 | 5,523 | 2 | 0.036% | 5,483 | 0 |
| XLB | 1999-01-04 | 5,523 | 1 | 0.018% | 5,169 | 0 |
| XLE | 1999-01-04 | 5,523 | 1 | 0.018% | 5,173 | 0 |
| XLF | 1999-01-04 | 5,523 | 1 | 0.018% | 5,503 | 0 |
| XLI | 1999-01-04 | 5,523 | 1 | 0.018% | 5,080 | 0 |
| XLK | 1999-01-04 | 5,523 | 1 | 0.018% | 5,302 | 0 |
| XLP | 1999-01-04 | 5,523 | 1 | 0.018% | 4,884 | 0 |
| XLU | 1999-01-04 | 5,523 | 1 | 0.018% | 5,195 | 0 |
| XLV | 1999-01-04 | 5,523 | 1 | 0.018% | 4,910 | 0 |
| XLY | 1999-01-04 | 5,523 | 1 | 0.018% | 4,879 | 0 |

1 bars were not used (no NYSE session, unusable, or not in the fixed universe).

Caveat: IBKR documents its TRADES and ADJUSTED_LAST daily bars as split-adjusted as of the fetch date, so prices are not split-corrected here; report only, no repair.

## Verdict rules checked

| rule |
|---|
| average net R -0.096 is below +0.10 |
| 95% CI lower bound -0.213 is not above 0 |
| average net R at $0.02/share -0.113 is not above 0 |
| as-traded max drawdown 48.550R is above 20R |
