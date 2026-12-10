# Strategy #2: Pullback in an uptrend

## Strategy #2 rules (pullback in an uptrend, variant #1)

Settled with the owner on 2026-12-06 (#88). Long only. Daily bars; times America/New_York. Evidence: short-term reversal (Lehmann 1990; Jegadeesh 1990; Nagel 2012); the RSI(2) threshold is the published one (Connors and Alvarez), not tuned.

- **Universe:** S&P 500 members on each day (point-in-time, rebuilt from the dated change list), price at least $10, 20-day average dollar volume at least $50M.
- **Signal** at day T's close: close above its 200-day average, and 2-day RSI below 10.
- **Event filter, known at T only:** events are SEC 8-K Item 2.02 filings (earnings or preliminary results); only filings accepted before T's close are used. Skip the signal if a filing was accepted in the 5 sessions up to and including T (dips caused by earnings are not traded), or if a predicted event window overlaps T+1 through 1 session after the last possible exit. Predictions: each filing accepted 336–392 days before T predicts an event 364 days after it (the same quarter a year later); a company with no filing in that range uses its latest filing plus 91 days. A predicted window is the predicted date ± 5 sessions. Approved by the owner on 2026-12-06 after review (#89), replacing a filter on actual filing dates that looked ahead.
- **Events the schedule missed** (unscheduled or moved filings during an open trade) stay in the results and are reported on their own line with their trades' net R, never removed.
- **Orders fixed at T's close,** so they can be placed before the next open: stop = close − 2 × ATR(14); shares = floor(100 / (2 × ATR(14))).
- **Entry:** day T+1's open, only Monday to Thursday. Skipped and reported if that open is at or above the 5-day average (target already reached) or at or below the stop (a gap of more than 2 ATR).
- **Exits,** first to happen: stop (a day whose low reaches it; a day opening beyond it fills at its open); target (the first close above the 5-day average, exit at the next open); time stop (close of the 4th session, the entry day counted); Friday rule (close of the week's last session). The stop is checked before close-based exits.
- **Costs:** as in `PRODUCT.md`. Signals use dividend-adjusted prices; fills and per-share costs use actual prices.
- **Risk** = entry open − stop. Results in net R after costs.
- **As-traded run:** at most 2 new entries a day (lowest RSI first) and at most 6 open positions. The verdict uses every eligible signal; the as-traded run is reported beside it.

## Decision rules (strategy #2 verdict)

Uses `Daily verdict rules v1` in `PRODUCT.md` plus these differences (settled with the owner on 2026-12-06 (#88), before any strategy #2 result existed):

- **Survivorship:** members the free data cannot serve (mostly acquired or bankrupt companies) are counted and listed. No verdict without survivorship-free data if they exceed 3% of member-days, or if adding every expected missing signal (missing member-days × the observed signal rate) as a −1R trade fails the edge rule. The same run on today's member list is reported beside it, to show the size of the bias.
- **Data:** no verdict until explained if missing daily bars exceed 1% of member-days, or more than 2% of members have fewer than 3 Item 2.02 filings per 12 months.

## Strategy log

- **Pullback in an uptrend (strategy #2): parked, 2026-12-08.** Variant #1 on point-in-time S&P 500 daily bars, development period (2019-01-02 to 2025-12-03): **no verdict** on data coverage (26.9% of members missing SEC Item 2.02 earnings coverage vs 2% limit; 6.62% unservable member-days vs 3% limit; −1R survivorship fill-in gave -0.058R), and diagnostic numbers showed roughly zero edge — every-signal: 21,375 trades in 1,238 sessions, average net R +0.008 (95% CI [-0.031, +0.045]), +0.002 at $0.02/share; as-traded: 2,247 trades, max drawdown 40.969R (vs 20R limit), longest losing streak 11. Report: `docs/reports/95-strategy-2-variant1-development.md` (#140). The held-out period was not run; the remaining 3 variants are left unspent.
