# Opening Range Research

Language for researching mechanical opening range breakout and retest signals on US equities, and for journaling the owner's judgment against them. Times are America/New_York; bars are 5-minute regular-hours bars.

## Setup

**Opening range**:
The high and low of the three 5-minute bars starting 09:30, 09:35 and 09:40.
_Avoid_: OR (in prose), initial range, morning range

**Range width**:
The **Opening range** high minus its low.
_Avoid_: OR width, range size

**Skipped day**:
A session with no **Signals** possible because an **Opening range** bar is missing or the **Range width** is zero; always reported, never filled.
_Avoid_: bad day, excluded day

**Breakout**:
A bar starting at or after 09:45 that closes strictly above the **Opening range** high (long) or strictly below its low (short).
_Avoid_: break, breakout attempt

**Retest**:
A bar after the **Breakout** that comes back within 10% of the **Range width** of the broken level and closes strictly beyond it, no later than the bar closing at 11:30.
_Avoid_: pullback, retracement

**Failed breakout**:
A close back inside the **Opening range** after a **Breakout** and before a **Retest**; it ends that direction for the day.
_Avoid_: invalidation, fakeout

**Entry cut-off**:
11:30, the close of the last bar that can be a **Retest**.
_Avoid_: expiry, deadline

## Signals

**Signal**:
The first **Retest** of the day in one direction; at most one long and one short per session, recorded whatever the owner decides.
_Avoid_: setup, alert, trade idea

## Trades

**Entry**:
The open of the bar after the **Retest**; a **Signal** whose entry bar is missing, opens at or beyond the **Stop**, or sizes to under one share becomes a **Skipped signal**.
_Avoid_: fill, entry price at retest

**Skipped signal**:
A **Signal** that cannot become a **Trade**; always counted and reported.
_Avoid_: rejected signal (that is the owner's decision), dropped signal

**Stop**:
The midpoint of the **Opening range**.
_Avoid_: stop-loss level, invalidation

**Risk**:
The distance per share between **Entry** and **Stop**; one R.
_Avoid_: 1R distance, stop distance

**Target**:
**Entry** plus two **Risk** in the trade's direction.
_Avoid_: take-profit, objective

**Time exit**:
The close of the session's last regular bar, for a **Trade** that reached neither **Stop** nor **Target**.
_Avoid_: end-of-day exit, flat

**Ambiguous bar**:
A bar whose range reaches both **Stop** and **Target**; resolved as a **Stop** and counted.
_Avoid_: whipsaw bar

**Trade**:
The simulated outcome of a **Signal**, sized at $100 **Risk** and measured in **Net R**.
_Avoid_: position, fill

**Net R**:
A **Trade**'s result after commission and slippage, divided by its dollar **Risk**.
_Avoid_: R, return, PnL (in prose)

## Research

**Held-out period**:
The last 6 months of stored history, unseen while rules are developed and run once after they are frozen.
_Avoid_: test set, out-of-sample (in prose), validation set

**Variant**:
One declared set of rule parameters, recorded with a hypothesis before it runs; the baseline rules are variant #1.
_Avoid_: config, experiment, tweak

**Insufficient sample**:
A direction with fewer than 100 **Trades**; its results are shown with confidence intervals but no verdict.
_Avoid_: low N, not significant
