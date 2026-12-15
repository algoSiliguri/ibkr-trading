# Strategy #5: Cross-asset ETF trend following

## Strategy #5 rules (variant #1)

Settled with the owner on 2026-12-14 (#211, decision #206), before any Strategy #5 result existed. Long only, daily bars, holding weeks to months. Times America/New_York.

**Universe (16 funds, fixed, by exposure).**
- **Equities:** SPY, IWM, EFA, EEM.
- **Bonds:** SHY, IEF, TLT, TIP, AGG, LQD.
- **Gold:** GLD.
- **Commodities:** DBC, USO.
- **Currencies:** UUP, FXE, FXY.

Each fund counts from its first bar. The exposures are the correlated groups for the as-traded limit.

**Eligibility.** A fund is eligible on day T only if its 20-session average of actual close × volume through T is at least $10M. FXE and FXY stay in, gated day by day.

**Signal** at T's close on dividend-adjusted bars, both:
- the close is strictly above the highest close of the prior 100 sessions;
- the 252-session return (close T ÷ close T−252 − 1) is above 0.

**Orders fixed at T's close** (actual bars): `stop = close − 3 × ATR(20)`; `shares = floor(100 / (3 × ATR(20)))`.

**Entry** at T+1's open, whatever the open. An open at or below the stop fills and exits at that open, and is recorded as a trade. Skipped and reported only if T+1 is missing or sizing gives under 1 share. Risk per share is actual entry open − stop, or the planned close − stop (3 × ATR(20)) when T+1 opens at or below the stop (the #197 convention); dollar risk is shares × risk per share.

**Exits,** first to happen, stop checked first. No profit target, no time exit.
- **Stop:** a day whose low reaches it; a day opening at or below it fills at its open.
- **Trailing exit:** the first adjusted close strictly below the lowest adjusted close of the prior 50 sessions; exit at the next open.

**Dividends** are credited as cash per share held over each ex-date, by the #197 method.

**Costs and sizing** as in `PRODUCT.md`. Results in net R.

**Positions.**
- Both runs: at most one open trade per fund; repeat signals while it is open are counted.
- As-traded run: at most 2 open per exposure, no total cap (at most 10 positions). Candidates are ranked by 252-session return, alphabetical tie-break.

**Gaps.** A gap in a lookback window excludes that signal day. A gap while a trade is open excludes the trade from metrics and lists it. Trades still open when the window ends are listed with their reason. Nothing is filled, interpolated or dropped silently.

**Periods.** Development: each fund's first eligible session (after a 252-session warm-up) to the start of the held-out period. Held-out: the last 36 months of stored history.

## Decision rules

Uses `Daily verdict rules v3` in `PRODUCT.md`. Drawdown and losing streak are reported, not pass/fail.

**Dependence and overlap (reported beside the verdict, not gates):**
- Confidence intervals from resampling whole calendar months and whole weeks, beside the official trading-day bootstrap.
- Results per exposure, and with each exposure left out.
- Results by calendar year, and with each of 2008, March 2020 and 2022 left out.
- Concentration: share of total net R from the 10 largest winners, and the effect of losing them.
- Overlap: peak simultaneous open risk in R, and capital needed per day.
- Equity-only comparison: the same rules on SPY, IWM, EFA and EEM alone.

**Success (fixed now).** Development passes the v3 edge test, and the held-out run, done once after the rules freeze, has average net R above 0. A risk-suitability assessment then decides sizing before live shadow.

**Disproof.** The v3 edge test fails on development data, or the held-out average is not above 0. Up to 3 further variants are then allowed, each declared with a hypothesis before it runs; if none passes, Strategy #5 stops and the cross-strategy research review agreed on #196 follows.

**Why it might fail (stated before any result).** Not the published long/short futures strategy; decay in trend returns since 2012; short pre-2008 history for commodities and currencies and no pure Treasury fund before 2016; the 16 funds are about 5 economic exposures. Failure is more likely than success.

## Strategy log

- **Chosen as strategy #5, 2026-12-14 (#211).** Variant #1: 100-session high with a positive 12-month return, 50-session trailing exit, 3 ATR stop; not tuned.
