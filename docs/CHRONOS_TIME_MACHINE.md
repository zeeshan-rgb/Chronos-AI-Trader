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

## Large test (2026-12-22): 39 markets, 12 setups, three candle sizes

8 crypto pairs, 10 forex pairs, 12 stocks, 3 funds, 3 indices and 3 futures,
with the live scanner, entry, exit and cost rules. One open trade per market and
setup. Ranges resample whole days, because trades on one day move together.
The pass marks were fixed before the run. "Works" meant positive in the older
60% and again in the newest 40%, with that part's 95% range above zero.

| Candles | History | Trades | Average after costs | 95% range | Costs | Before costs (about) |
| --- | --- | --- | --- | --- | --- | --- |
| 5m | 17 to 89 days | 18,624 | -0.18R | -0.20 to -0.16 | 0.19R | +0.01R |
| 15m | 52 to 89 days | 14,356 | -0.15R | -0.17 to -0.13 | 0.17R | +0.01R |
| 1h | 208 to 728 days | 19,898 | -0.08R | -0.10 to -0.07 | 0.09R | +0.01R |

- **No setup passed on any candle size.** Most lost by more than chance explains.
- Opening range breakout was the only positive average (+0.08R on 68 trades at 5m,
  +0.09R on 100 at 15m, no trades at 1h). Both ranges include zero: not proven.
- A higher setup score did not make a setup profitable.
- Trades whose costs were over a fifth of the risk averaged -0.33R; under a
  twentieth, -0.02R to -0.03R. Lower costs shrink the loss; they do not make a profit.
- Not covered: order flow (needs live order data), and the AI council's own
  signals (its news and AI votes cannot be replayed honestly).

Since then a trade is skipped when its costs are more than 10% of its risk
(`MAX_COST_PCT_OF_RISK`). In this test that rule would have kept about 15% of
the 5m trades (average -0.06R) and about 69% of the 1h trades (-0.05R).
It makes losses smaller. It does not make the setups profitable.

## Repeatable studies (`core/research.py`)

Run in a terminal in the Chronos folder:

```powershell
.venv\Scripts\python.exe -m chronos_trader.core.research study --intervals 1h --symbols BTCUSDT,EURUSD
.venv\Scripts\python.exe -m chronos_trader.core.research list
.venv\Scripts\python.exe -m chronos_trader.core.research rerun <experiment id>
.venv\Scripts\python.exe -m chronos_trader.core.research import data_store\studies\2026-12-22_1h
```

Without `--symbols` it uses 39 markets, which takes a long time.

- **Record.** Each study saves its exact candles (named by SHA-256), the code
  version, a hash of the rule files, parameters, costs, seed, pass marks and
  results. `rerun` uses the saved candles and says whether the results match.
- **Pass marks, fixed before the run.** Positive in the older 60% and the newest
  40% of trades; the newest part has at least 30 trades and a 95% range above
  zero when whole days are resampled; still significant (5%) after Holm
  correction for every setup tried; deflated Sharpe ratio of at least 0.95.
- **Look-ahead check.** Later candles are changed and earlier decisions must stay
  the same. Tests cover the 12 setups a replay can produce, and a setup that
  peeks on purpose is caught. `order_flow` needs live order data and is not covered.
- **Ratios.** Sharpe and Sortino are per trade or per active day and are not
  annualised. Calmar needs at least 30 days of trades.

The 2026-12-22 large test above was made with earlier scripts that were not
kept. Its method is rebuilt here from the notes; its exact numbers cannot be
reproduced.

### First repeatable study (2026-12-22, 1h, 39 markets)

Experiment `exp_a22b8a5bbe2c4fe9`, code `6469354`, seed 1. 208 to 729 days of
candles per market, 19,465 trades. Its repeat from the saved candles
(`exp_aa6844d6904d4c19`) gave identical results.

- **None of the 11 setups that traded passed.** The average was -0.07R after costs
  (95% range -0.08 to -0.06, counting each trade separately). Costs were about
  0.08R, so before costs the setups roughly broke even (+0.01R).
- All 11 setups lost on average over the whole period. Only
  `momentum_continuation` was positive in the newest part (+0.03R, 95% range
  -0.06 to +0.11), and it lost in the older part.
- Opening range breakout made no 1h trades; it needs candles of 15 minutes or less.
- The market list is close to the large test above, not the same. The result agrees
  with its 1h row (-0.08R).
- The study does not apply the rules that skip trades (such as the 10% cost limit),
  position sizing or the AI council.

The candles, trades and record are on this computer only, in
`data_store/studies/2026-12-22_1h` (not in Git).

### Longer candles (2026-12-23, 4h and 1d)

`--intervals 4h,1d` works for studies. Live trading can use 1d since 2026-12-25, not 4h. Trades are
held overnight and over weekends, and stocks are not closed before the market
closes. Trades that last for days overlap, so whole weeks (4h) or four-week blocks
(1d) are resampled together instead of days. `--workers 3` studies three markets at
a time and gives the same results.

Experiment `exp_167c56e97f7a4350`, seed 1: 4h candles of about 2 years on 39
markets, 1d candles of up to 10 years on 37 markets. EURUSD and GBPUSD are missing
from 1d because the internet connection failed for a moment. Not repeated yet.

| Candles | Trades | Average after costs | 95% range | Costs |
|---|---|---|---|---|
| 1h (first study) | 19,465 | -0.07R | -0.08 to -0.06 | 0.08R |
| 4h | 11,912 | -0.04R | -0.06 to -0.02 | 0.05R |
| 1d | 9,187 | 0.00R | -0.02 to +0.02 | 0.02R |

- **None of the 21 setups passed.** Longer candles lose less, mostly because costs
  are a smaller share. 1d breaks even; it does not earn.
- `flag` came closest, positive on 1d in both parts (+0.07R and +0.11R), but its
  range reaches below zero and it is not significant after correction (Holm p = 1.0).
- On 1d, BUY trades in stocks, funds and indices gained and SELL trades lost.
  These markets rose over the ten years, and the stocks are ones that are large
  today, so this is not evidence for the setups.
- Overnight fees and dividends are left out. Fees would make results worse.

### 2, 3 and 12 hours (2026-12-28)

For studies only, like 4h: Bot TF does not offer them. Experiment
`exp_df7fb4b039d643c7`, seed 1, 39 markets. About two years; for crypto three years of
3h candles and up to nine years of 12h. None of the 32 setups passed.

| Candles | Trades | Average after costs | 95% range (blocks) | Costs | Half the trades last up to |
|---|---|---|---|---|---|
| 2h | 22,475 | -0.07R | -0.09 to -0.05 | 0.07R | 1 day |
| 3h | 18,101 | -0.05R | -0.06 to -0.03 | 0.05R | 1.5 days |
| 12h | 6,970 | -0.01R | -0.04 to +0.01 | 0.03R | 5.5 days |

- 2h and 3h lose, like 1h and 4h. 12h cannot be told apart from break-even, or from 1d
  over the same two years (-0.02R and -0.01R, ranges overlap widely).
- One 2h trade in BA had a stop almost at its entry and lost 111R, mostly costs. The live
  cost rule refuses such a trade. Without the four trades that cost over 1R, 2h is -0.06R.
- For stocks, 12h candles from hourly prices are nearly the daily candle, from two years only.
- Trades are held overnight. Overnight fees and dividends are left out.

### Weeks and months (2026-12-26)

Both are built from daily candles: weeks from Monday, calendar months from the 1st.

- **1w:** experiment `exp_e867f5b36f0c4fd3`, seed 1, about ten years on 36 markets.
  1,296 trades, average -0.00R after costs (95% -0.05 to +0.04), costs 0.01R. None of
  the 10 setups passed. Break-even, like 1d, from far fewer trades.
- **1mo:** not tested and it cannot be, so far: ten years are 120 candles and a replay
  needs more. The target check also needs 300 candles, so monthly trades keep the
  usual target. Nothing is known about whether monthly trading works.
- Overnight fees are left out, and they weigh more the longer a trade is held.

## Does moving the target help? (2026-12-25)

The 19,465 trades of the 1h study (39 markets) were replayed from the saved candles
at seven targets, with the same stop, partial exits, trailing stop and costs.

| Target | Reached | Average after costs | Against the usual, 95% range |
| --- | --- | --- | --- |
| usual, by regime | | -0.067R | |
| 1.25R | 19% | -0.065R | -0.002 to +0.004 |
| 1.5R | 16% | -0.064R | -0.000 to +0.005 |
| 2R | 11% | -0.065R | -0.002 to +0.004 |
| 3R | 4% | -0.066R | -0.003 to +0.004 |
| 5R | 1% | -0.066R | -0.003 to +0.004 |

The rule as built (`compare_targets`, 2,000 futures, only earlier candles), on 60
random trades of each market, 2,340 in all:

- It moved the target on 37% of them.
- Average -0.082R instead of -0.087R: **+0.005R a trade**, 95% range +0.0005 to
  +0.009. With $10 at risk that is about 5 cents.
- Other ways of choosing (highest average without the "clearly better" test, or the
  best target of earlier trades) gave gains that chance can explain.

**It is a very small gain and the trades still lose on average.** The target matters
little because half of the trade is sold at about 1R and the stop then follows the
price. Several ways were tried, so even this small gain may shrink. The random
sample was drawn once (seed 11). The scripts of this test were not kept.
