# Product

A personal research and signal tool for US equities. Interactive Brokers (IBKR) is the only broker.

The product finds mechanical trade signals, tracks how every signal turns out, records the owner's accept or reject decision before the outcome is known, and measures whether that judgment beats the mechanical strategy.

## Settled decisions

- **Data:** match bar size to the strategy; use free data first and pay for IBKR market data only after showing it is needed.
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

## Research method

- **Shared costs & sizing:** commission `max($0.35, $0.005 × shares)` per side; slippage $0.01/share per side, with a $0.02/share sensitivity run; $100 risk budget per trade (exact share formula defined per strategy); results in **net R** after costs.
- **Held-out period:** the last 6 months (intraday strategy #1) or last 12 months (daily strategies #2 and #3) of stored history are not looked at while rules are developed, and are run once after the rules are frozen. Held-out runs are recorded in `research/heldout_runs.toml`.
- **Variant registry:** every rule variant is declared in committed, append-only `research/variants.toml` with a one-line hypothesis before it runs. The report shows the count of variants tried.
- **Evidence:** 95% bootstrap confidence intervals on average net R per trade (10,000 resamples, fixed seed). The bootstrap resamples whole sessions, not single trades, because trades in different stocks on the same day are correlated. Across strategies (#1, #2, #3), the resample pool is the sessions with at least one trade (per direction when researched separately); sessions with no trade are left out. Each resample draws that many sessions with replacement, keeps all their trades, and takes average net R as total net R over total trades. Every interval is reported with its trade count and its count of distinct sessions. A population with fewer than 100 trades is reported as an insufficient sample, with **no verdict**; that triggers expanding the universe, not loosening rules.
- **Current scope:** readiness step 1 only. The journal and live shadow get their own spec.

## Daily verdict rules v1 (frozen)

Settled for daily strategies (#2 and #3) before any results existed. **v1 is never edited**; if a future strategy needs a different bar, define a new `v2` rather than mutating `v1`.

**Key terms (defined once):**
- **Every-signal vs as-traded:** *every-signal* is the verdict population containing every eligible signal with no position cap; *as-traded* applies daily new-entry and max-open position caps and is reported beside it.
- **Net R:** a trade's result after commission and slippage, divided by its dollar risk.
- **Skipped signal vs rejected signal:** a *skipped signal* is a mechanical signal that cannot become a trade (for example, opening past the stop or sizing under 1 share), always counted and reported; a *rejected signal* is the owner's pre-outcome decision not to trade a valid signal.
- **Unservable member-day vs missing bar:** an *unservable member-day* belongs to a historical index constituent the free data source cannot serve (for example, acquired or delisted); a *missing bar* is an absent or unusable bar for a servable symbol.
- **No verdict vs no edge:** *no verdict* means a data, survivorship, or sample gate prevented judging the strategy; *no edge* means sufficient clean data ran and failed the edge rule.

**Rules:**
- **Periods:** development January 2019 to the start of the held-out period; held-out the last 12 months of stored history.
- **Edge:** average net R at least +0.10 with the 95% session-bootstrap CI lower bound above 0 at $0.01/share, **and** average net R above 0 at $0.02/share, **and** in the as-traded run a maximum drawdown of at most 20R and a longest losing streak of at most 12 trades. Anything else is **no edge**.
- **Pass:** run the held-out period once. Average net R above 0 there sends the strategy to step 2 (live shadow); otherwise **no edge**.
- **No edge:** at most 3 more variants, ever, for that strategy, each declared with a hypothesis before it runs and judged by the same rules. If none pass, the strategy stops and its strategy file records it as closed.

## Daily verdict rules v2

Settled for Strategy #4 (#171) on 2026-12-11, before any Strategy #4 result existed. Same as `Daily verdict rules v1` (key terms included) except:

- **Sample:** at least 100 closed trades **and** at least 100 distinct entry days in the every-signal run; otherwise insufficient sample and **no verdict**. The as-traded run reports its counts with no separate gate. The held-out run has no minimum.
- **Losing streak:** counted by entry day in the as-traded run, at most 12. An entry day is a loss when its trades' total net R is below 0.
- **Max drawdown:** at most 20R on the actual as-traded cumulative net R curve, trade by trade in exit order, never merged by day.
- **Missing bars:** **no verdict** until explained if missing bars exceed 1% of all post-2002 fund-days pooled across the universe. Per-fund rates and the $10M-eligible rate are reported.
- **Survivorship:** report only. Closed or unservable funds are counted and listed, with no fill-in.
- **Periods:** development 2002-01-02 to the start of the held-out period; held-out the last 36 months of stored history.
- **Unchanged from v1:** the edge test (average net R at least +0.10 with the 95% trading-day bootstrap CI lower bound above 0 at $0.01/share, and average above 0 at $0.02/share), the bootstrap method, the held-out pass rule (average above 0), and at most 3 more variants.

## Daily verdict rules v3

Settled for Strategy #5 (#211, decision #206) on 2026-12-14, before any Strategy #5 result existed. `v1` and `v2` stay frozen. Same as `Daily verdict rules v2` (key terms included) except that losing streak and max drawdown are no longer pass/fail.

- **Unchanged from v2:** the edge test (average net R at least +0.10 with the 95% trading-day bootstrap CI lower bound above 0 at $0.01/share, and average above 0 at $0.02/share), the sample gate (at least 100 closed trades and at least 100 distinct entry days in the every-signal run, else **no verdict**), the 1% missing-bar gate, the held-out rule (run once; average net R above 0) and the limit of 3 more variants.
- **Reported, not pass/fail:** the as-traded run's maximum drawdown and longest losing streak by entry day.
- **Risk-suitability assessment:** before live shadow, a separate assessment covers drawdown, recovery time, simultaneous open risk, capital needed, stressed losses and as-traded profitability. Sizing allows for losses worse than history shows. It is required before live shadow, and is not part of the verdict.
- **Periods:** development from each fund's first eligible session to the start of the held-out period; held-out the last 36 months of stored history.

## Strategies

| Strategy | Status | Spec | Latest verdict report |
|---|---|---|---|
| #1 Opening range breakout and retest | Parked | `docs/strategies/01-orb-retest.md` | `docs/reports/46-pool-variant1-development.md` |
| #2 Pullback in an uptrend | Parked | `docs/strategies/02-pullback.md` | `docs/reports/95-strategy-2-variant1-development.md` |
| #3 Multi-week trend breakout | Parked | `docs/strategies/03-trend-breakout.md` | `docs/reports/146-strategy-3-variant1-development.md` |
| #4 ETF panic dip-buying | Parked | `docs/strategies/04-etf-dip.md` | `docs/reports/178-strategy-4-variant1-development.md` |
| #5 Cross-asset ETF trend following | Active | `docs/strategies/05-cross-asset-trend.md` | none yet |

## Open questions for the owner

- **Account type** (cash or margin, above or below $25k): only changes how same-day stop-outs count under the pattern day trader rule in live use. Not needed for step 1.
- **SEC contact email:** only needed if SEC's filing API stops accepting a generic client name. Not needed now.
