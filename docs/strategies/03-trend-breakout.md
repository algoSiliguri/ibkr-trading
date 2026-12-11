# Strategy #3: Multi-week trend breakout

## Strategy #3 rules (multi-week trend breakout, variant #1)

Settled with the owner on 2026-12-08 (#142). Long only. Daily bars; times America/New_York.

- **Universe:** S&P 500 members on each day (point-in-time, rebuilt from the dated change list), actual price at least $10, 20-session average dollar volume at least $50M.
- **Signal** at day T's close (dividend-adjusted bars): close strictly above its 200-day average and strictly above the highest high of the prior 20 sessions.
- **Weekends and earnings:** held over weekends and through earnings (no Friday exit and no earnings filter).
- **Orders fixed at T's close** (actual prices): `stop = close − 2 × ATR(14)`; `shares = floor(100 / (2 × ATR(14)))`.
- **Entry:** day T+1's open, Monday to Friday. Skipped and reported if T+1 is missing, opens at or below the stop, or sizing gives under one share.
- **Exits,** first to happen (stop checked before close-based exit): stop (a day whose low reaches it; a day opening at or below it fills at its open); Donchian exit (first close strictly below the lowest low of the prior 10 sessions on dividend-adjusted bars, exit at the next session's open). Trades still open at the end of the evaluation window are excluded from closed-trade metrics and reported.
- **Costs & sizing:** as in `PRODUCT.md`. Signals and the 10-day low exit use dividend-adjusted prices; stops, fills and per-share costs use actual prices.
- **Risk** = entry open − stop. Results in net R after costs.
- **Gaps:** missing or unusable bars in a required lookback window exclude that day and are reported; a missing bar during an open trade excludes that trade from metrics and lists it in the report.
- **As-traded run:** at most 2 new entries a day (strongest breakout `(close − prior 20-day high) / ATR(14)` first, alphabetical symbol tie-break) and at most 6 open positions. The verdict uses every eligible signal; the as-traded run is reported beside it.

## Decision rules (strategy #3 verdict)

Uses `Daily verdict rules v1` in `PRODUCT.md` plus these differences (settled with the owner on 2026-12-08 (#142), before any strategy #3 result existed):

- **Survivorship:** unservable member-days on free IBKR data (known 6.62% on 2019–2025 S&P 500) are counted, listed and reported beside a run on today's member list. **No hard 3% ceiling;** the survivorship gate is the worst-case fill-in check: adding every expected missing trade (missing member-days × the observed trade rate) as a −1R trade must still meet the edge rule (both every-signal and as-traded), otherwise no verdict without survivorship-free data.
- **Data:** no verdict until explained if missing daily bars among servable members exceed 1% of member-days. (No earnings-coverage gate, since strategy #3 holds through earnings.)

## Strategy log

- **Multi-week trend breakout chosen as strategy #3, 2026-12-08 (#142).** Classic 20/10 Donchian breakout in an uptrend (>200-day average), holding over weekends and through earnings, reusing the existing S&P 500 daily bar store. Variant #1 development report (`docs/reports/146-strategy-3-variant1-development.md`, PR #158) returned `No verdict` on survivorship fill-in; the held-out period was not run and the remaining 3 variants are left unspent.
- **Strategy #3 parked, 2026-12-11 (#171).** No verdict on survivorship fill-in; the remaining variants are left unspent. Strategy #4 replaces it as the active strategy.
