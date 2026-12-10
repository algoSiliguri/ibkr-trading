# Strategy #1: Opening range breakout and retest

- **Strategy #1:** a 15-minute opening range, with breakout and retest confirmed on 5-minute bars. Long and short are researched separately.
- **Universe:** strategy #1 started with one liquid US stock and gave its verdict on a 10-stock pool (see Decision rules).
- **Data:** 5-minute bars for strategy #1 (1-minute bars optional, only to improve fill simulation).

## Strategy #1 rules (opening range breakout and retest, variant #1)

Settled with the owner on 2026-12-05. Terms are defined below. Times are America/New_York; longs shown, shorts mirror.

- **Opening range:** bars 09:30, 09:35, 09:40. A missing bar or zero width makes it a skipped day, reported.
- **Breakout:** a bar starting at or after 09:45 with `close > range high` (strict).
- **Retest:** a later bar with `low <= range high + 0.10 * range width` and `close > range high`. The 10% tolerance is fixed, not tuned. A close back inside the range before a retest ends that direction for the day.
- **Entry cut-off:** the bar closing at 11:30 is the last that can be a retest.
- **One signal per direction per day:** the first retest.
- **Entry:** the open of the next bar, plus slippage. Skipped and reported if that bar is missing, if it opens at or beyond the stop, or if sizing gives under one share.
- **Stop:** the range midpoint. **Risk** = `abs(entry open - stop)`; no minimum is assumed.
- **Target:** entry open + 2 × risk (before slippage).
- **Time exit:** the close of the session's last regular bar (16:00, or 13:00 on early closes), plus slippage.
- **Fills:** stop and target are checked from the entry bar on. A bar reaching both counts as a stop; a bar opening beyond the stop fills at its open; a bar opening beyond the target fills at the target. Ambiguous bars are counted.
- **Costs:** commission `max($0.35, $0.005 × shares)` per side; slippage $0.01/share per side, with a $0.02 sensitivity run.
- **Sizing:** $100 risk per trade, `floor(100 / risk)` shares. Results in net R after costs.
- **Gaps:** a missing bar during a pending setup or an open trade excludes that direction-day from metrics; it is listed in the report.

## Decision rules (strategy #1 verdict)

Settled with the owner on 2026-12-05, before any backtest result existed. Each direction (long, short) gets its own verdict.

- **AAPL alone gives no verdict.** About 100–150 trades per direction cannot separate a modest edge from noise. The AAPL baseline only checks that the pipeline works.
- **Verdict pool:** 10 US common stocks, AAPL included: the S&P 100 constituents as published on a fixed date (list committed), ranked by average daily dollar volume (close × volume, IBKR daily bars) over the stored period, ETFs excluded. The script, its input list and the top 10 are committed before any 5-minute bars are fetched. The report notes survivorship bias (today's index list).
- **Edge:** on the pool, at $0.01/share slippage, the 95% CI lower bound of average net R is above 0, **and** average net R stays above 0 at $0.02/share. Anything else, including a positive average with a lower bound at or below 0, is **no edge**.
- **Ambiguous bars:** rerun the verdict with every ambiguous bar counted as a target. If the verdict changes, fetch 1-minute bars for those trades before deciding.
- **Gaps:** if more than 5% of direction-days are excluded for missing bars, no verdict until the gaps are explained.
- **Pass:** run the held-out period once. Average net R above 0 there sends that direction alone to step 2 (live shadow); otherwise no edge.
- **No edge:** at most 3 more variants, ever, for this strategy, each declared with a hypothesis before it runs and judged by the same rules on the same pool. If none pass, the strategy stops and this file records it as closed. A fourth variant needs a new spec.

## Strategy log

- **Opening range breakout and retest: parked, 2026-12-06.** Variant #1 on the 10-stock pool, development period: no edge in either direction. Long: 1,077 trades in 337 sessions, average net R -0.020 (95% CI lower bound -0.110), -0.039 at $0.02/share. Short: 959 trades in 303 sessions, average net R -0.002 (lower bound -0.103), -0.019 at $0.02/share. Ambiguous-bar check and gaps did not change either verdict. Report: `docs/reports/46-pool-variant1-development.md` (#46). The held-out period was not run.
  The remaining 3 variants are left unspent, reserved for a stocks-in-play variant (trade only on days of unusually high opening volume) on a universe broad enough for at least 100 trades per direction. The 10-stock pool is too small for it: in the development period, opening volume of at least 2x its 14-day average occurred on 5.5% of stock-days, about 50-60 trades per direction (volume only; no outcomes looked at). Resuming needs that universe and its own spec.

## Terms

- **Opening range**: The high and low of the three 5-minute bars starting 09:30, 09:35 and 09:40. _Avoid_: OR (in prose), initial range, morning range
- **Range width**: The **Opening range** high minus its low. _Avoid_: OR width, range size
- **Skipped day**: A session with no **Signals** possible because an **Opening range** bar is missing or the **Range width** is zero; always reported, never filled. _Avoid_: bad day, excluded day
- **Breakout**: A bar starting at or after 09:45 that closes strictly above the **Opening range** high (long) or strictly below its low (short). _Avoid_: break, breakout attempt
- **Retest**: A bar after the **Breakout** that comes back within 10% of the **Range width** of the broken level and closes strictly beyond it, no later than the bar closing at 11:30. _Avoid_: pullback, retracement
- **Failed breakout**: A close back inside the **Opening range** after a **Breakout** and before a **Retest**; it ends that direction for the day. _Avoid_: invalidation, fakeout
- **Entry cut-off**: 11:30, the close of the last bar that can be a **Retest**. _Avoid_: expiry, deadline
- **Signal**: The first **Retest** of the day in one direction; at most one long and one short per session, recorded whatever the owner decides. _Avoid_: setup, alert, trade idea
- **Entry**: The raw open of the bar after the **Retest** (used for **Risk** and **Target**; simulated entry fills add slippage). A **Signal** whose entry bar is missing, opens at or beyond the **Stop**, or sizes to under one share becomes a skipped signal. _Avoid_: fill, entry price at retest
- **Stop**: The midpoint of the **Opening range**. _Avoid_: stop-loss level, invalidation
- **Risk**: The distance per share between raw **Entry** open and **Stop** (`abs(entry open - stop)`); one R. _Avoid_: 1R distance, stop distance
- **Target**: Raw **Entry** open plus two **Risk** in the trade's direction (before slippage). _Avoid_: take-profit, objective
- **Time exit**: The close of the session's last regular bar, for a **Trade** that reached neither **Stop** nor **Target**. _Avoid_: end-of-day exit, flat
- **Ambiguous bar**: A bar whose range reaches both **Stop** and **Target**; resolved as a **Stop** and counted. _Avoid_: whipsaw bar
- **Trade**: The simulated outcome of a **Signal**, sized at $100 **Risk** and measured in net R. _Avoid_: position, fill
