# Product

A personal intraday research and signal tool for US equities. Interactive Brokers (IBKR) is the only broker.

The product finds mechanical opening range breakout and retest signals. It tracks how every signal turns out, records the owner's accept or reject decision before the outcome is known, and measures whether that judgment beats the mechanical strategy.

## Settled decisions

- **Strategy:** a 15-minute opening range, with breakout and retest confirmed on 5-minute bars. Long and short are researched separately. Parked after variant #1 (see Strategy log); the next strategy is an open question.
- **Universe:** start with one liquid US stock to build the pipeline. The verdict uses a 10-stock pool (see Decision rules).
- **Data:** 5-minute bars are required. 1-minute bars are optional and only improve fill simulation. Use free data first. Pay for IBKR market data only after showing it is needed.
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

## Strategy rules (baseline, variant #1)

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

- **Held-out period:** the last 6 months of stored history are not looked at while rules are developed, and are run once after the rules are frozen. For one stock this is a sanity check; larger-N validation comes from 10–20 stocks.
- **Variant registry:** every rule variant is declared in a committed, append-only file with a one-line hypothesis before it runs. The report shows the count of variants tried.
- **Evidence:** 95% bootstrap confidence intervals on average net R per trade (10,000 resamples, fixed seed). The bootstrap resamples whole sessions, not single trades, because trades in different stocks on the same day are correlated. For each direction, the resample pool is the sessions with at least one trade in that direction, across every stock being evaluated; sessions with no trade are left out. Each resample draws that many sessions with replacement, keeps all their trades, and takes average net R as total net R over total trades. Every interval is reported with its trade count and its count of distinct sessions. Settled with the owner on 2026-12-05 (#55). A direction with fewer than 100 trades is reported as an insufficient sample, with no verdict; that triggers expanding the universe, not loosening rules.
- **Current scope:** readiness step 1 only. The journal and live shadow get their own spec.

## Decision rules (step 1 verdict)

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

## Open questions for the owner

- **Strategy #2.** Which strategy replaces the parked one, decided after the owner states holding period (intraday or multi-day), the hours they can watch the market, account constraints and how discretionary the review should be. Until then no strategy work starts.
