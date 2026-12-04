# Product

A personal intraday research and signal tool for US equities. Interactive Brokers (IBKR) is the only broker.

The product finds mechanical opening range breakout and retest signals. It tracks how every signal turns out, records the owner's accept or reject decision before the outcome is known, and measures whether that judgment beats the mechanical strategy.

## Settled decisions

- **Strategy:** a 15-minute opening range, with breakout and retest confirmed on 5-minute bars. Long and short are researched separately.
- **Universe:** start with one liquid US stock. Later, about 10–20 highly liquid US stocks.
- **Data:** 5-minute bars are required. 1-minute bars are optional and only improve fill simulation. Use free data first. Pay for IBKR market data only after showing it is needed.
- **Broker access:** read-only. No order code exists, and nothing executes orders, during research.
- **UI:** shows signals, the journal and research results. No embedded charts; the owner checks charts in IBKR. A signal shows its supporting evidence, entry, stop, target, how long it stays valid, and risk, and it can be accepted or rejected in one interaction.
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

## Open questions for the owner

Strategy details not yet decided. Do not guess these in code; ask.

- The exact retest definition: touch, close back inside, or a tolerance band.
- Stop and target rules, and how long a signal stays valid (the cut-off time).
- At most one signal per direction per day?
