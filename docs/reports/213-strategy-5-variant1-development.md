# Strategy #5 variant #1 (registry id 5): verdict on development data (1993-01-29 to 2023-12-14)

Verdict: Edge. Deciding rule: average net R at least +0.10, 95% trading-day CI lower bound above 0, average above 0 at $0.02/share.

Daily verdict rules v3. Long only. Net R after commission and slippage ($0.01/share per side; $0.02 sensitivity), distributions credited. Official interval: 95% bootstrap over whole trading days, 10,000 resamples, seed 20251205. Variants tried: 5 across the product, 2 in the momentum family (Strategies #3 and #5). The held-out period (from 2023-12-15) was not read or run.

Every-signal results are the verdict population: every eligible signal, one open trade per fund. Drawdown and losing streak are reported, not pass/fail (v3).

## Every-signal results

| closed trades | distinct entry days | average net R [95% CI] | average at $0.02 | win rate | average win R | average loss R | reward-to-risk | holding days |
|---|---|---|---|---|---|---|---|---|
| 289 | 268 | 0.710 [0.338, 1.113] | 0.692 | 37.0% | 3.452 | -0.902 | 3.828 | 109.042 |

## As-traded run (at most 2 open per exposure, ranked by 252-session return)

| closed trades | distinct entry days | average net R [95% CI] | average at $0.02 | win rate | max drawdown, trade by trade (R) | longest losing streak (entry days) |
|---|---|---|---|---|---|---|
| 228 | 219 | 0.624 [0.245, 1.047] | 0.606 | 36.8% | 13.930 | 8 |

## Dependence: block bootstraps (reported, not a gate)

Trades last weeks and overlap, so the trading-day interval can overstate the evidence. The same bootstrap resampling whole calendar months and whole weeks of entry:

| resampled unit | blocks | 95% CI of average net R |
|---|---|---|
| trading days (official) | 268 | [0.338, 1.113] |
| week blocks | 232 | [0.328, 1.132] |
| month blocks | 159 | [0.338, 1.116] |

## Per exposure

|  | trades | entry days | average net R [95% CI] | average at $0.02 | total net R |
|---|---|---|---|---|---|
| Equities | 115 | 107 | 0.545 [0.081, 1.063] | 0.538 | 62.7 |
| Bonds | 77 | 72 | 1.453 [0.520, 2.520] | 1.424 | 111.9 |
| Gold | 22 | 22 | 0.217 [-0.486, 1.014] | 0.212 | 4.8 |
| Commodities | 34 | 33 | 0.147 [-0.582, 1.046] | 0.133 | 5.0 |
| Currencies | 41 | 41 | 0.508 [-0.392, 1.670] | 0.472 | 20.8 |

### Left out: each exposure removed

|  | trades | entry days | average net R [95% CI] | average at $0.02 | total net R |
|---|---|---|---|---|---|
| without Equities | 174 | 164 | 0.819 [0.304, 1.386] | 0.794 | 142.5 |
| without Bonds | 212 | 200 | 0.440 [0.088, 0.838] | 0.426 | 93.3 |
| without Gold | 267 | 248 | 0.751 [0.360, 1.179] | 0.732 | 200.5 |
| without Commodities | 255 | 236 | 0.785 [0.379, 1.216] | 0.767 | 200.2 |
| without Currencies | 248 | 231 | 0.744 [0.343, 1.181] | 0.729 | 184.4 |

## By calendar year of entry

|  | trades | entry days | average net R [95% CI] | average at $0.02 | total net R |
|---|---|---|---|---|---|
| 1994 | 2 | 2 | -1.082 [-1.128, -1.035] | -1.103 | -2.2 |
| 1995 | 2 | 2 | 5.307 [-1.034, 11.647] | 5.287 | 10.6 |
| 1996 | 2 | 2 | 1.107 [-1.014, 3.227] | 1.098 | 2.2 |
| 1997 | 2 | 2 | -0.326 [-1.011, 0.360] | -0.330 | -0.7 |
| 1998 | 4 | 4 | 0.233 [-1.011, 1.476] | 0.229 | 0.9 |
| 1999 | 1 | 1 | -1.011 [-1.011, -1.011] | -1.014 | -1.0 |
| 2000 | 2 | 2 | -1.010 [-1.012, -1.009] | -1.013 | -2.0 |
| 2001 | 1 | 1 | -1.010 [-1.010, -1.010] | -1.014 | -1.0 |
| 2002 | 1 | 1 | -0.314 [-0.314, -0.314] | -0.318 | -0.3 |
| 2003 | 4 | 4 | 3.251 [0.453, 5.949] | 3.247 | 13.0 |
| 2004 | 2 | 2 | -0.809 [-1.010, -0.609] | -0.815 | -1.6 |
| 2005 | 7 | 7 | 0.441 [-0.740, 2.094] | 0.429 | 3.1 |
| 2006 | 10 | 9 | 0.613 [-0.981, 1.827] | 0.600 | 6.1 |
| 2007 | 6 | 5 | -0.546 [-1.077, -0.073] | -0.555 | -3.3 |
| 2008 | 8 | 7 | -0.660 [-0.936, -0.277] | -0.668 | -5.3 |
| 2009 | 15 | 13 | 0.296 [-0.514, 1.429] | 0.289 | 4.4 |
| 2010 | 20 | 19 | 0.987 [-0.020, 2.047] | 0.975 | 19.7 |
| 2011 | 13 | 13 | 1.248 [-0.514, 3.343] | 1.240 | 16.2 |
| 2012 | 21 | 21 | -0.085 [-0.738, 0.764] | -0.100 | -1.8 |
| 2013 | 11 | 10 | 0.884 [-0.814, 3.126] | 0.864 | 9.7 |
| 2014 | 25 | 23 | 0.354 [-0.645, 2.008] | 0.337 | 8.9 |
| 2015 | 9 | 9 | -0.724 [-0.993, -0.340] | -0.739 | -6.5 |
| 2016 | 19 | 19 | 0.947 [-0.225, 2.363] | 0.935 | 18.0 |
| 2017 | 16 | 13 | 1.503 [0.129, 3.445] | 1.485 | 24.0 |
| 2018 | 16 | 15 | 2.677 [-0.475, 6.386] | 2.644 | 42.8 |
| 2019 | 21 | 16 | 0.984 [-0.258, 2.536] | 0.965 | 20.7 |
| 2020 | 22 | 20 | 0.414 [-0.361, 1.286] | 0.399 | 9.1 |
| 2021 | 14 | 14 | 1.312 [-0.552, 3.538] | 1.230 | 18.4 |
| 2022 | 3 | 3 | 2.369 [0.255, 4.247] | 2.364 | 7.1 |
| 2023 | 10 | 9 | -0.420 [-0.942, 0.278] | -0.441 | -4.2 |

### Left out: each episode removed (by entry date)

|  | trades | entry days | average net R [95% CI] | average at $0.02 | total net R | trades removed |
|---|---|---|---|---|---|---|
| without 2008 | 281 | 261 | 0.749 [0.376, 1.150] | 0.731 | 210.5 | 8 |
| without March 2020 | 285 | 264 | 0.735 [0.356, 1.135] | 0.718 | 209.5 | 4 |
| without 2022 | 286 | 265 | 0.693 [0.325, 1.099] | 0.675 | 198.1 | 3 |

## Distributions

Cash distributions credited over ex-dates make 104.8R of the total net R (51.1%), 0.363R per trade. Without them the every-signal average is 0.348 [0.034, 0.684] (trading-day bootstrap). A fund with a narrow daily range has a tight stop and more shares per $100 of risk, so its distributions weigh more in R. Report only: the rules credit distributions.

| exposure | trades | average net R | of which distributions |
|---|---|---|---|
| Equities | 115 | 0.545 | 0.151 |
| Bonds | 77 | 1.453 | 1.083 |
| Gold | 22 | 0.217 | 0.000 |
| Commodities | 34 | 0.147 | 0.015 |
| Currencies | 41 | 0.508 | 0.085 |

## Concentration

The 10 largest winners (10 counted) made 131.1R of 205.2R total net R (63.9%). Without them the rest average 0.266R per trade, 74.1R in total.

## Overlap: open risk and capital

Open risk in R is shares × risk per share ÷ $100 over the positions open during a session; capital is shares × entry price.

| run | peak open risk (R) | on | peak positions | peak capital | on | average capital, days with positions | days with positions |
|---|---|---|---|---|---|---|---|
| as-traded | 8.323 | 2011-04-19 | 8 | $141,314 | 2021-06-11 | $17,509 | 5,541 |
| every-signal | 12.728 | 2020-01-07 | 12 | $141,271 | 2021-06-11 | $22,715 | 5,541 |

Positions cut off by a data gap or by the end of the window count here while held, though not in returns. Capital needed per session for each run is in the JSON report (diagnostics.overlap.*.daily: session, open risk R, capital, positions). By year, as-traded:

| year | sessions | peak open risk (R) | peak capital | average capital per session |
|---|---|---|---|---|
| 1993 | 234 | 0.000 | $0 | $0 |
| 1994 | 252 | 1.232 | $5,898 | $507 |
| 1995 | 252 | 0.957 | $5,206 | $3,255 |
| 1996 | 254 | 1.097 | $3,791 | $2,455 |
| 1997 | 253 | 1.042 | $3,159 | $1,760 |
| 1998 | 252 | 1.091 | $2,164 | $1,043 |
| 1999 | 252 | 1.013 | $1,994 | $1,319 |
| 2000 | 252 | 0.980 | $2,878 | $395 |
| 2001 | 248 | 1.071 | $2,065 | $17 |
| 2002 | 252 | 1.071 | $2,065 | $481 |
| 2003 | 252 | 1.739 | $4,929 | $2,147 |
| 2004 | 252 | 2.874 | $10,008 | $2,273 |
| 2005 | 252 | 2.903 | $11,688 | $1,521 |
| 2006 | 251 | 3.823 | $23,898 | $11,388 |
| 2007 | 251 | 4.125 | $23,382 | $8,079 |
| 2008 | 253 | 2.995 | $7,536 | $1,088 |
| 2009 | 252 | 8.206 | $22,868 | $9,449 |
| 2010 | 252 | 6.664 | $26,074 | $16,309 |
| 2011 | 252 | 8.323 | $29,558 | $18,643 |
| 2012 | 250 | 5.672 | $32,342 | $22,275 |
| 2013 | 252 | 5.647 | $41,974 | $15,960 |
| 2014 | 252 | 7.087 | $42,028 | $30,092 |
| 2015 | 252 | 6.024 | $36,253 | $14,794 |
| 2016 | 252 | 6.097 | $32,097 | $19,971 |
| 2017 | 251 | 6.774 | $42,665 | $24,483 |
| 2018 | 251 | 5.748 | $52,640 | $20,810 |
| 2019 | 252 | 6.555 | $71,392 | $58,980 |
| 2020 | 253 | 7.600 | $62,107 | $45,547 |
| 2021 | 252 | 5.865 | $141,314 | $28,397 |
| 2022 | 251 | 3.822 | $21,662 | $9,974 |
| 2023 | 240 | 5.191 | $35,755 | $12,420 |

## Equity-only comparison (same rules on SPY, IWM, EFA and EEM alone)

| run | trades | entry days | average net R [95% CI] | average at $0.02 | max drawdown (R) | longest losing streak |
|---|---|---|---|---|---|---|
| every-signal | 115 | 107 | 0.545 [0.081, 1.063] | 0.538 |  |  |
| as-traded | 78 | 75 | 0.618 [0.120, 1.197] | 0.611 | 6.024 | 6 |

Cross-asset every-signal for comparison: 0.710 [0.338, 1.113] over 289 trades.

## Skips and exclusions

4,624 signals; 4,317 repeat signals while the fund's trade was open (counted, not traded). As-traded: 1,120 refused by the exposure limit, 3,256 repeats.

### Skipped signals (8)

| reason | count |
|---|---|
| sizing gives under 1 share | 7 |
| entry session beyond the development window (left out) | 1 |

### Trade gaps, trade excluded (2)

| symbol | signal day | missing session | reason |
|---|---|---|---|
| GLD | 2007-01-31 | 2007-02-08 | no bar |
| IWM | 2007-04-16 | 2007-07-02 | no bar |

### As-traded trade gaps (1)

| symbol | signal day | missing session | reason |
|---|---|---|---|
| GLD | 2007-01-31 | 2007-02-08 | no bar |

### Trades still open at the end of the development window, excluded (8; as-traded 5)

| symbol | signal day | entry day |
|---|---|---|
| GLD | 2023-10-25 | 2023-10-26 |
| SHY | 2023-10-27 | 2023-10-30 |
| SPY | 2023-11-30 | 2023-12-01 |
| LQD | 2023-12-01 | 2023-12-04 |
| AGG | 2023-12-05 | 2023-12-06 |
| EFA | 2023-12-13 | 2023-12-14 |
| IEF | 2023-12-13 | 2023-12-14 |
| TIP | 2023-12-13 | 2023-12-14 |

### Excluded fund-days (8,777)

| reason | count |
|---|---|
| N missing or unusable bars among the 253 sessions to <date> | 4,745 |
| warm-up: fewer than 253 sessions since the fund's first bar | 4,032 |

Distributions that could not be derived: 0; steps within price rounding, credited to no trade: 9140 (listed in the JSON report).

## Survivorship (report only)

16 of 16 funds have stored bars. Unservable: none.

## Data

Missing bars (either series), pooled over post-2002 development fund-days (the gate's population), each fund counted from its first bar: 85 of 69,249 = 0.123% (limit 1%). On $10M-eligible fund-days: 0 of 64,730 = 0.000%. Whole development window: 85 of 71,987 = 0.118%.

| fund | first bar | days | missing | rate | eligible days | eligible missing |
|---|---|---|---|---|---|---|
| AGG | 2003-09-26 | 5,090 | 34 | 0.668% | 4,690 | 0 |
| DBC | 2006-02-03 | 4,497 | 1 | 0.022% | 4,079 | 0 |
| EEM | 2003-04-11 | 5,206 | 1 | 0.019% | 5,099 | 0 |
| EFA | 2001-08-17 | 5,527 | 1 | 0.018% | 5,506 | 0 |
| FXE | 2005-12-12 | 4,533 | 2 | 0.044% | 3,792 | 0 |
| FXY | 2007-02-13 | 4,240 | 1 | 0.024% | 2,522 | 0 |
| GLD | 2004-11-18 | 4,801 | 2 | 0.042% | 4,742 | 0 |
| IEF | 2017-08-03 | 1,603 | 0 | 0.000% | 1,584 | 0 |
| IWM | 2000-05-26 | 5,527 | 2 | 0.036% | 5,487 | 0 |
| LQD | 2002-07-26 | 5,385 | 34 | 0.631% | 5,109 | 0 |
| SHY | 2017-08-03 | 1,603 | 0 | 0.000% | 1,584 | 0 |
| SPY | 1993-01-29 | 5,527 | 2 | 0.036% | 5,487 | 0 |
| TIP | 2003-12-05 | 5,041 | 2 | 0.040% | 4,859 | 0 |
| TLT | 2016-02-03 | 1,981 | 0 | 0.000% | 1,962 | 0 |
| USO | 2006-04-10 | 4,452 | 1 | 0.022% | 4,413 | 0 |
| UUP | 2007-02-20 | 4,236 | 2 | 0.047% | 3,815 | 0 |

0 bars were not used (no NYSE session, unusable, or not in the fixed universe).

Caveat: IBKR documents its TRADES and ADJUSTED_LAST daily bars as split-adjusted as of the fetch date, so prices are not split-corrected here; report only, no repair.

## Verdict rules checked

| rule |
|---|
| none triggered |
