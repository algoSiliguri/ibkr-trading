# Strategy #4: ETF panic dip-buying

## Strategy #4 rules (ETF panic dip-buying, variant #1)

Settled with the owner on 2026-12-11 (#171), before any Strategy #4 result existed. Long only, daily bars, holding 1–5 sessions. Times America/New_York.

**Universe (33 funds, fixed).** No later fund is added (for example XLRE, XLC, or later country funds). The five groups are also the correlated groups for the as-traded limits.
- **US broad:** SPY, MDY, DIA, QQQ, IWM.
- **US sectors:** XLB, XLE, XLF, XLI, XLK, XLP, XLU, XLV, XLY.
- **Europe:** EWO, EWK, EWQ, EWG, EWI, EWN, EWP, EWD, EWL, EWU.
- **Asia-Pacific:** EWA, EWH, EWJ, EWM, EWS.
- **Americas and regional:** EWC, EWW, EFA, EEM.

**Data.** Free IBKR daily bars (TRADES and ADJUSTED_LAST), fetched by a separate `etf-daily-bars` run with warm-up from 1999-01-01 and its own data report. Nothing is filled. Both bar types are split-adjusted as of the fetch date (report only, no repair).

**Stress (SPY, dividend-adjusted closes).**
- Daily log return `r_t = ln(C_t / C_{t−1})`.
- Today's volatility `σ_T` is the sample standard deviation (n − 1) of `r_{T−19}..r_T`.
- Stress is on at T when at least 202 of `σ_{T−252}..σ_{T−1}` are at or below `σ_T`.
- It uses SPY closes from T−272 when all are present. A missing SPY bar never gets filled and no return is bridged across it; it can only make stress harder to trigger:
  - `σ_k` is valid only when all 21 SPY closes `k−20..k` are present and usable.
  - Stress at T needs `σ_T` valid; otherwise the day is excluded and reported.
  - Let V be the count of valid values among `σ_{T−252}..σ_{T−1}`. If V < 202 the day is excluded and reported as having fewer than 202 valid prior σ values.
  - Otherwise stress is on when at least 202 of the valid prior values are at or below `σ_T`; invalid values never count.
  - A session with 202 ≤ V < 252 is counted and reported as a partial-lookback session.

**Signal** at T's close, all of:
- Stress is on.
- The fund's Wilder RSI(2) on adjusted closes is below 10. Fixed 20-session window (21 closes, T−20..T); start from the plain average of the first 2 gains and losses, then smooth with `(prev + new) / 2`. A loss of 0 with a gain above 0 gives 100; a gain and a loss both 0 give 50 (a flat series never signals).
- The fund's 20-session average of actual close × volume over T−19..T is at least $10M.
- No trend filter.
- A missing or unusable bar anywhere in the fund's 21-session lookback excludes the day, and the day is reported.

**Orders fixed at T's close** (actual prices): ATR(14) is the simple average of the last 14 true ranges; `stop = close − 2 × ATR(14)`; `shares = floor(100 / (2 × ATR(14)))`.

**Entry** at T+1's open, any weekday. Skipped and reported if:
- T+1's actual or adjusted bar is missing or unusable;
- the actual open is at or below the stop;
- sizing gives under 1 share;
- T+1's adjusted open is at or above the adjusted 5-session average through T (both sides read directly from the adjusted series, never rescaled).

Risk = actual entry open − stop.

**Exits,** first to happen; the stop is always checked before close-based exits:
- **Stop:** a day whose low reaches it; a day opening at or below it fills at its open.
- **Target:** the first close strictly above the adjusted 5-session average; exit at the next session's open.
- **Time exit:** session 5's actual close, counting the entry day as session 1. On session 5 the stop is checked first, then the time exit fills at the close whatever the target says. No trade reaches session 6.

**Weekends.** Positions are held over weekends; there is no Friday exit.

**Positions.**
- At most one open trade per fund, in both runs. Repeat signals while a trade is open are counted.
- **As-traded limits:** at most 2 new entries a day, 6 open in total, and 2 open per group. Lowest RSI(2) goes first, alphabetical symbol tie-break.
- A trade with a data gap keeps its fund slot and its group/total slot through the close of session 5.

**Costs and price scale.** Costs as in `PRODUCT.md`: commission `max($0.35, $0.005 × shares)` per side, slippage $0.01/share (sensitivity run at $0.02). Results in net R. Signals, the target and the entry skip check use adjusted prices; stops, fills, sizing, the dollar-volume filter and per-share costs use actual prices.

**Gaps.** A missing or unusable bar in a required lookback window excludes that signal day and is reported. A missing bar during an open trade excludes that trade from metrics and lists it in the report. Nothing is filled, interpolated or dropped silently.

## Decision rules (strategy #4 verdict)

Uses `Daily verdict rules v2` in `PRODUCT.md` (settled 2026-12-11, #171, before any Strategy #4 result existed):

- **Sample:** at least 100 closed trades and at least 100 distinct entry days in the every-signal run, else `No verdict`; no minimum in the held-out run.
- **Losing streak:** by entry day in the as-traded run, at most 12 (a day is a loss when its trades' total net R is below 0).
- **Max drawdown:** at most 20R on the as-traded cumulative net R curve, trade by trade in exit order.
- **Missing bars:** `No verdict` until explained if above 1% of all post-2002 fund-days pooled over the 33 funds.
- **Survivorship:** report only; closed or unservable funds counted and listed.
- **Periods:** development 2002-01-02 to a held-out period of the last 36 months.
- **Edge, bootstrap, held-out pass rule, variant limit:** as in `v1`.

## Strategy log

- **Missing SPY bar only narrows stress, 2026-12-11 (#171, Option B).** Decided before any Strategy #4 result was computed: a gap invalidates only the σ values whose own 21-close window holds it, instead of switching stress off for 273 sessions.
- **ETF panic dip-buying chosen as strategy #4, 2026-12-11 (#171).** Variant #1: buy a liquid ETF after a sharp short-term drop while SPY volatility is under stress, hold 1–5 sessions. Replaces parked Strategy #3.
- **Parked 2026-12-11 (#171).** Development verdict: No edge. Average net R −0.096 [−0.213, +0.029], −0.113 at $0.02; as-traded 589 trades, drawdown 48.6R (limit 20R), losing streak 10 entry days; 1,926 trades on 337 entry days. Report: `docs/reports/178-strategy-4-variant1-development.md`. The held-out period was not run and the 3 remaining variants are left unspent.
