# Enter at the next bar's open and resolve fills pessimistically

A retest is only known once its bar closes, so a trade enters at the open of the following bar, not at the retest bar's close; entering at that close would let the backtest trade on information it could not have had. With only 5-minute bars, a bar that reaches both stop and target counts as a stop, a bar opening past the stop fills at its open, and a bar opening past the target fills only at the target. These choices understate results on purpose: an edge that needs optimistic fills is not an edge.

## Considered Options

- Entry at the retest bar's close: simpler, but look-ahead.
- Resolving ambiguous bars with 1-minute data: more accurate, deferred until it matters; the ambiguous-bar count in the report shows whether it does.
