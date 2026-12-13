# Strategy #4 diagnostic: open-price skips and uncredited dividends (2002-01-02 to 2023-12-08)

Diagnostic only: the frozen verdict, strategy file and variant registry are unchanged and no result here can revive Strategy #4. The held-out period (from 2023-12-10) was not read. 3,280 signals.

Dividend method: ADJUSTED_LAST is dividend-adjusted, TRADES is not, so f = adjusted close / actual close steps down at an ex-date D. With P the session before D, the distribution per share is close_P x (1 - f_P / f_D) (actual close of P). A step under DIVIDEND_MIN_STEP of the price is rounding noise and is no distribution. A trade holds a distribution when entry_session < D <= exit_session (held at P's close). Where P or D lacks a usable bar in either series the distribution cannot be derived: it is counted and listed, never estimated.

| case | every-signal trades | every-signal avg net R | as-traded trades | as-traded avg net R | as-traded max drawdown (R) | distributions credited (every-signal / as-traded) | not derivable |
|---|---|---|---|---|---|---|---|
| frozen | 1,926 | -0.0962 | 589 | -0.0509 | 48.5498 | 0 / 0 | 0 |
| alternative entry | 2,008 | -0.0909 | 606 | -0.0467 | 47.2614 | 0 / 0 | 0 |
| dividends credited | 1,926 | -0.0901 | 589 | -0.0384 | 46.7422 | 71 / 16 | 0 |
| alternative entry and dividends credited | 2,008 | -0.0851 | 606 | -0.0346 | 45.4538 | 71 / 16 | 0 |
