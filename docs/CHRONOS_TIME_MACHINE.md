# Chronos 2.0: Time Machine

It answers "how would these rules have done?" It does not predict.

| Study | What it does | Needs |
| --- | --- | --- |
| Replay | Runs the scanner candle by candle on past data and trades it with the live exit rules | 30 trades |
| Walk-forward | Picks strategies on the past only, then judges them on the next stretch, four times | 30 unseen trades |
| Trade-order Monte Carlo | Draws the replayed results in 10,000 random orders | 30 trades |
| Path Monte Carlo | Builds thousands of futures for one setup from past candles | 20 days of history |

With less data the result says "not enough data". Simulated prices are refused.

## Rules it follows

- A signal uses completed candles; the entry is the next candle's open.
- When one candle touches both stop and target, the stop counts.
- A price that opens beyond the stop fills at that worse price.
- Every trade pays spread, slippage and fees (`core/instruments.py`).
- The same seed gives the same answer. Seed, runs and assumptions are stored.
- You can add missed winners and extra cost to see how fragile a result is.

## What it cannot show

- Moves that never happened in the history.
- Losing streaks caused by a changing market; random order hides them.
- Whether a setup's signal has skill (path runs). They only compare the plan's
  shape with normal movement.
- Funding, overnight interest, dividends and order queues.
- Costs are estimates. Your broker's may be higher.

## First results (2026-12-21, 15 or 5 minute candles, about 2,500 each)

| Market | Trades | Average per trade | 95% range |
| --- | --- | --- | --- |
| BTCUSDT 15m | 114 | -0.17R | -0.32R to -0.00R |
| AAPL 5m | 79 | -0.13R | includes zero |
| EURUSD 15m | 101 | -0.06R | includes zero |

On EURUSD the strategies chosen by walk-forward averaged -0.33R on 30 unseen
trades. BTCUSDT and AAPL had too few unseen trades to judge.

**None of the three shows an edge after costs.** This is a small sample of
markets and dates, but it is no reason to trade real money.
