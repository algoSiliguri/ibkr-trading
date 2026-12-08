# Product

A personal research and signal tool for US equities. Interactive Brokers (IBKR) is the only broker.

The product finds mechanical trade signals: strategy #1 (opening range breakout and retest) and strategy #2 (pullback in an uptrend) are parked; strategy #3 (multi-week trend breakout) is in research. It tracks how every signal turns out, records the owner's accept or reject decision before the outcome is known, and measures whether that judgment beats the mechanical strategy.

## Settled decisions

- **Strategy #1:** a 15-minute opening range, with breakout and retest confirmed on 5-minute bars. Long and short are researched separately. Parked after variant #1 (see Strategy log).
- **Strategy #2:** a 2–4 day pullback in an uptrend on daily bars, long only, flat by Friday, never held through earnings (see Strategy #2 rules). Parked after variant #1 (see Strategy log).
- **Strategy #3:** a multi-week trend breakout (20-day high entry, 10-day low exit) on daily bars, long only, holding over weekends and through earnings (see Strategy #3 rules). Reuses Strategy #2's daily bar store.
- **Universe:** strategy #1 started with one liquid US stock and gave its verdict on a 10-stock pool (see Decision rules). Strategies #2 and #3 use point-in-time S&P 500 members.
- **Data:** the bar size follows the strategy: 5-minute bars for strategy #1 (1-minute bars optional, only to improve fill simulation), daily bars for strategies #2 and #3. Earnings dates come from SEC EDGAR filings for strategy #2; strategy #3 holds through earnings and does not use the EDGAR earnings filter. Use free data first. Pay for IBKR market data only after showing it is needed.
- **Broker access:** read-only. No order code exists, and nothing executes orders, during research.
- **UI:** shows signals, the journal and research results. No embedded price charts; the owner checks charts in IBKR. Research results are viewed as a self-contained HTML report rendered from a JSON report the headless engine writes; result charts (cumulative R, R distribution) are fine. A signal shows its supporting evidence, entry, stop, target, how long it stays valid, and risk, and it can be accepted or rejected in one interaction.
- **Not wanted:** TradingView, local LLM inference, or a separate frontend/backend architecture before a UI is needed.

## Research integrity

- Every eligible mechanical signal is recorded, whatever the owner decides.
- Accepts, rejects and missed signals are recorded with a timestamp before the outcome is known. They are never edited afterwards.
- Results report net expectancy after costs, realised risk-to-reward, win rate, drawdown and statistical uncertainty.
- Data is never fabricated, forward-filled or repaired silently. Gaps are reported.

## Readiness ladder

Each step needs evidence before the next one starts.

1. Historical research: valid signals from real data, then backtest results with costs.
2. Live shadow: signals generated in real time, no orders.
3. Automated paper trading for at least 2–3 months.
4. Live trading: off until independently verified and explicitly approved by the owner. Real-money execution always stays under human control.

## Strategy #1 rules (opening range breakout and retest, variant #1)

Settled with the owner on 2026-12-05. Terms are defined in `GLOSSARY.md`. Times are America/New_York; longs shown, shorts mirror.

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

## Research method

- **Held-out period:** the last 6 months (strategy #2: 12 months) of stored history are not looked at while rules are developed, and are run once after the rules are frozen. For one stock this is a sanity check; larger-N validation comes from 10–20 stocks.
- **Variant registry:** every rule variant is declared in a committed, append-only file with a one-line hypothesis before it runs. The report shows the count of variants tried.
- **Evidence:** 95% bootstrap confidence intervals on average net R per trade (10,000 resamples, fixed seed). The bootstrap resamples whole sessions, not single trades, because trades in different stocks on the same day are correlated. For each direction, the resample pool is the sessions with at least one trade in that direction, across every stock being evaluated; sessions with no trade are left out. Each resample draws that many sessions with replacement, keeps all their trades, and takes average net R as total net R over total trades. Every interval is reported with its trade count and its count of distinct sessions. The same method applies to strategy #2. Settled with the owner on 2026-12-05 (#55). A direction with fewer than 100 trades is reported as an insufficient sample, with no verdict; that triggers expanding the universe, not loosening rules.
- **Current scope:** readiness step 1 only. The journal and live shadow get their own spec.

## Decision rules (strategy #1 verdict)

Settled with the owner on 2026-12-05, before any backtest result existed. Each direction (long, short) gets its own verdict.

- **AAPL alone gives no verdict.** About 100–150 trades per direction cannot separate a modest edge from noise. The AAPL baseline only checks that the pipeline works.
- **Verdict pool:** 10 US common stocks, AAPL included: the S&P 100 constituents as published on a fixed date (list committed), ranked by average daily dollar volume (close × volume, IBKR daily bars) over the stored period, ETFs excluded. The script, its input list and the top 10 are committed before any 5-minute bars are fetched. The report notes survivorship bias (today's index list).
- **Edge:** on the pool, at $0.01/share slippage, the 95% CI lower bound of average net R is above 0, **and** average net R stays above 0 at $0.02/share. Anything else, including a positive average with a lower bound at or below 0, is **no edge**.
- **Ambiguous bars:** rerun the verdict with every ambiguous bar counted as a target. If the verdict changes, fetch 1-minute bars for those trades before deciding.
- **Gaps:** if more than 5% of direction-days are excluded for missing bars, no verdict until the gaps are explained.
- **Pass:** run the held-out period once. Average net R above 0 there sends that direction alone to step 2 (live shadow); otherwise no edge.
- **No edge:** at most 3 more variants, ever, for this strategy, each declared with a hypothesis before it runs and judged by the same rules on the same pool. If none pass, the strategy stops and this file records it as closed. A fourth variant needs a new spec.

## Strategy #2 rules (pullback in an uptrend, variant #1)

Settled with the owner on 2026-12-06 (#88). Long only. Daily bars; times America/New_York. Evidence: short-term reversal (Lehmann 1990; Jegadeesh 1990; Nagel 2012); the RSI(2) threshold is the published one (Connors and Alvarez), not tuned.

- **Universe:** S&P 500 members on each day (point-in-time, rebuilt from the dated change list), price at least $10, 20-day average dollar volume at least $50M.
- **Signal** at day T's close: close above its 200-day average, and 2-day RSI below 10.
- **Event filter, known at T only:** events are SEC 8-K Item 2.02 filings (earnings or preliminary results); only filings accepted before T's close are used. Skip the signal if a filing was accepted in the 5 sessions up to and including T (dips caused by earnings are not traded), or if a predicted event window overlaps T+1 through 1 session after the last possible exit. Predictions: each filing accepted 336–392 days before T predicts an event 364 days after it (the same quarter a year later); a company with no filing in that range uses its latest filing plus 91 days. A predicted window is the predicted date ± 5 sessions. Approved by the owner on 2026-12-06 after review (#89), replacing a filter on actual filing dates that looked ahead.
- **Events the schedule missed** (unscheduled or moved filings during an open trade) stay in the results and are reported on their own line with their trades' net R, never removed.
- **Orders fixed at T's close,** so they can be placed before the next open: stop = close − 2 × ATR(14); shares = floor(100 / (2 × ATR(14))).
- **Entry:** day T+1's open, only Monday to Thursday. Skipped and reported if that open is at or above the 5-day average (target already reached) or at or below the stop (a gap of more than 2 ATR).
- **Exits,** first to happen: stop (a day whose low reaches it; a day opening beyond it fills at its open); target (the first close above the 5-day average, exit at the next open); time stop (close of the 4th session, the entry day counted); Friday rule (close of the week's last session). The stop is checked before close-based exits.
- **Costs:** as strategy #1 (commission `max($0.35, $0.005 × shares)` per side; slippage $0.01/share per side, $0.02 sensitivity). Signals use dividend-adjusted prices; fills and per-share costs use actual prices.
- **Risk** = entry open − stop. Results in net R after costs.
- **As-traded run:** at most 2 new entries a day (lowest RSI first) and at most 6 open positions. The verdict uses every eligible signal; the as-traded run is reported beside it.

## Decision rules (strategy #2 verdict)

Settled with the owner on 2026-12-06 (#88), before any strategy #2 result existed.

- **Periods:** development January 2019 to the start of the held-out period; held-out the last 12 months of stored history.
- **Edge:** average net R at least +0.10 with the 95% session-bootstrap CI lower bound above 0 at $0.01/share, **and** average net R above 0 at $0.02/share, **and** in the as-traded run a maximum drawdown of at most 20R and a longest losing streak of at most 12 trades. Anything else is **no edge**.
- **Survivorship:** members the free data cannot serve (mostly acquired or bankrupt companies) are counted and listed. No verdict without survivorship-free data if they exceed 3% of member-days, or if adding every expected missing signal (missing member-days × the observed signal rate) as a −1R trade fails the edge rule. The same run on today's member list is reported beside it, to show the size of the bias.
- **Data:** no verdict until explained if missing daily bars exceed 1% of member-days, or more than 2% of members have fewer than 3 Item 2.02 filings per 12 months.
- **Pass:** run the held-out period once. Average net R above 0 there sends strategy #2 to step 2 (live shadow); otherwise no edge.
- **No edge:** at most 3 more variants, ever, each declared with a hypothesis before it runs and judged by the same rules. If none pass, strategy #2 stops and this file records it as closed.

## Strategy #3 rules (multi-week trend breakout, variant #1)

Settled with the owner on 2026-12-08 (#142). Long only. Daily bars; times America/New_York.

- **Universe:** S&P 500 members on each day (point-in-time, rebuilt from the dated change list), actual price at least $10, 20-session average dollar volume at least $50M.
- **Signal** at day T's close (dividend-adjusted bars): close strictly above its 200-day average and strictly above the highest high of the prior 20 sessions.
- **Weekends and earnings:** held over weekends and through earnings (no Friday exit and no earnings filter).
- **Orders fixed at T's close** (actual prices): `stop = close − 2 × ATR(14)`; `shares = floor(100 / (2 × ATR(14)))`.
- **Entry:** day T+1's open, Monday to Friday. Skipped and reported if T+1 is missing, opens at or below the stop, or sizing gives under one share.
- **Exits,** first to happen (stop checked before close-based exit): stop (a day whose low reaches it; a day opening at or below it fills at its open); Donchian exit (first close strictly below the lowest low of the prior 10 sessions on dividend-adjusted bars, exit at the next session's open). Trades still open at the end of the evaluation window are excluded from closed-trade metrics and reported.
- **Costs & sizing:** as strategies #1 and #2 (commission `max($0.35, $0.005 × shares)` per side; slippage $0.01/share per side, $0.02 sensitivity; $100 risk per trade). Signals and the 10-day low exit use dividend-adjusted prices; stops, fills and per-share costs use actual prices.
- **Risk** = entry open − stop. Results in net R after costs.
- **Gaps:** missing or unusable bars in a required lookback window exclude that day and are reported; a missing bar during an open trade excludes that trade from metrics and lists it in the report.
- **As-traded run:** at most 2 new entries a day (strongest breakout `(close − prior 20-day high) / ATR(14)` first, alphabetical symbol tie-break) and at most 6 open positions. The verdict uses every eligible signal; the as-traded run is reported beside it.

## Decision rules (strategy #3 verdict)

Settled with the owner on 2026-12-08 (#142), before any strategy #3 result existed.

- **Periods:** development January 2019 to the start of the held-out period; held-out the last 12 months of stored history.
- **Edge:** average net R at least +0.10 with the 95% session-bootstrap CI lower bound above 0 at $0.01/share, **and** average net R above 0 at $0.02/share, **and** in the as-traded run a maximum drawdown of at most 20R and a longest losing streak of at most 12 trades. Anything else is **no edge**.
- **Survivorship:** unservable member-days on free IBKR data (known 6.62% on 2019–2025 S&P 500) are counted, listed and reported beside a run on today's member list. **No hard 3% ceiling;** the survivorship gate is the worst-case fill-in check: adding every expected missing trade (missing member-days × the observed trade rate) as a −1R trade must still meet the edge rule (both every-signal and as-traded), otherwise no verdict without survivorship-free data.
- **Data:** no verdict until explained if missing daily bars among servable members exceed 1% of member-days. (No earnings-coverage gate, since strategy #3 holds through earnings.)
- **Pass:** run the held-out period once. Average net R above 0 there sends strategy #3 to step 2 (live shadow); otherwise no edge.
- **No edge:** at most 3 more variants, ever, each declared with a hypothesis before it runs and judged by the same rules. If none pass, strategy #3 stops and this file records it as closed.

## Strategy log

- **Opening range breakout and retest: parked, 2026-12-06.** Variant #1 on the 10-stock pool, development period: no edge in either direction. Long: 1,077 trades in 337 sessions, average net R -0.020 (95% CI lower bound -0.110), -0.039 at $0.02/share. Short: 959 trades in 303 sessions, average net R -0.002 (lower bound -0.103), -0.019 at $0.02/share. Ambiguous-bar check and gaps did not change either verdict. Report: `docs/reports/46-pool-variant1-development.md` (#46). The held-out period was not run.
  The remaining 3 variants are left unspent, reserved for a stocks-in-play variant (trade only on days of unusually high opening volume) on a universe broad enough for at least 100 trades per direction. The 10-stock pool is too small for it: in the development period, opening volume of at least 2x its 14-day average occurred on 5.5% of stock-days, about 50-60 trades per direction (volume only; no outcomes looked at). Resuming needs that universe and its own spec.

- **Pullback in an uptrend (strategy #2): parked, 2026-12-08.** Variant #1 on point-in-time S&P 500 daily bars, development period (2019-01-02 to 2025-12-03): **no verdict** on data coverage (26.9% of members missing SEC Item 2.02 earnings coverage vs 2% limit; 6.62% unservable member-days vs 3% limit; −1R survivorship fill-in gave -0.058R), and diagnostic numbers showed roughly zero edge — every-signal: 21,375 trades in 1,238 sessions, average net R +0.008 (95% CI [-0.031, +0.045]), +0.002 at $0.02/share; as-traded: 2,247 trades, max drawdown 40.969R (vs 20R limit), longest losing streak 11. Report: `docs/reports/95-strategy-2-variant1-development.md` (#140). The held-out period was not run; the remaining 3 variants are left unspent.

- **Multi-week trend breakout chosen as strategy #3, 2026-12-08 (#142).** Classic 20/10 Donchian breakout in an uptrend (>200-day average), holding over weekends and through earnings, reusing the existing S&P 500 daily bar store.

## Open questions for the owner

- **Account type** (cash or margin, above or below $25k): only changes how same-day stop-outs count under the pattern day trader rule in live use. Not needed for step 1.
- **SEC contact email:** only needed if SEC's filing API stops accepting a generic client name. Not needed now.
