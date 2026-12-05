# Lock a held-out period and count every variant tried

The last 6 months of stored history stay unseen while rules are developed and are run once, after the rules are frozen, with the result reported whatever it shows. Every rule variant is declared in an append-only, committed registry with a one-line hypothesis before it runs, and the report shows how many have been tried. Without both, each rule change quietly fits noise, and a good backtest becomes the best of many random draws with no way to tell.

## Consequences

Looking at the held-out period early cannot be undone: once seen, it is no longer held out. Removing a failed variant from the registry is not allowed, because the count is the point.
