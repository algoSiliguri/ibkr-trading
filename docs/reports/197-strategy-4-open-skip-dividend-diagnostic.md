# Strategy #4 diagnostic: open-price skips and uncredited dividends (2002-01-02 to 2023-12-08)

Diagnostic only: the frozen verdict, strategy file and variant registry are unchanged and no result here can revive Strategy #4. The held-out period (from 2023-12-10) was not read. 3,155 signals.

Dividend method: ADJUSTED_LAST is dividend-adjusted, TRADES is not, so f = adjusted close / actual close steps down at an ex-date D. With P the session before D, the distribution per share is close_P x (1 - f_P / f_D) (actual close of P). Prices are stored to the cent, so each of the four prices carries up to half a cent of rounding: a step no larger than the sum of those four relative errors (0.005 / price) is within rounding and cannot be told from a distribution. It is credited to no trade; it is counted as ambiguous (most are plain rounding noise), never silently dropped. A trade holds a distribution when entry_session < D <= exit_session (held at P's close). Where P or D lacks a usable bar in either series the distribution cannot be derived: it is counted and listed, never estimated.

| case | every-signal trades | every-signal avg net R | as-traded trades | as-traded avg net R | as-traded max drawdown (R) | distributions credited (every-signal / as-traded) | not derivable | ambiguous (within rounding) | trade gaps (every-signal / as-traded) |
|---|---|---|---|---|---|---|---|---|---|
| frozen | 1,853 | -0.0992 | 588 | -0.0519 | 49.6823 | 0 / 0 | 0 | 0 | 2 / 1 |
| alternative entry | 1,932 | -0.0938 | 605 | -0.0477 | 48.0449 | 0 / 0 | 0 | 0 | 2 / 1 |
| dividends credited | 1,853 | -0.0933 | 588 | -0.0394 | 47.8747 | 62 / 16 | 0 | 2213 | 2 / 1 |
| alternative entry and dividends credited | 1,932 | -0.0881 | 605 | -0.0356 | 46.2372 | 62 / 16 | 0 | 2241 | 2 / 1 |

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (frozen, every-signal):

- XLB signal 2007-06-26, missing 2007-07-02 (target exit at the next open: no single bar with an open), held 2007-06-27 to 2007-07-03
- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (frozen, as-traded):

- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (alternative entry, every-signal):

- XLB signal 2007-06-26, missing 2007-07-02 (target exit at the next open: no single bar with an open), held 2007-06-27 to 2007-07-03
- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (alternative entry, as-traded):

- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (dividends credited, every-signal):

- XLB signal 2007-06-26, missing 2007-07-02 (target exit at the next open: no single bar with an open), held 2007-06-27 to 2007-07-03
- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (dividends credited, as-traded):

- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (alternative entry and dividends credited, every-signal):

- XLB signal 2007-06-26, missing 2007-07-02 (target exit at the next open: no single bar with an open), held 2007-06-27 to 2007-07-03
- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05

Trades excluded from the results (a data gap while open, or still open when the development data ends), so their distributions cannot be checked (alternative entry and dividends credited, as-traded):

- EWA signal 2007-06-27, missing 2007-07-02 (no bar), held 2007-06-28 to 2007-07-05
