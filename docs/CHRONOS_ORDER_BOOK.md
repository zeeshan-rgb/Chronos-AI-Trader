# Order book recording (E7)

Status (2026-12-24): the recorder is **built and tested**. The study is **planned**, for when
about 4 weeks of data exist. Nothing trades on this data.

## What it does

`micro/recorder.py` listens to Binance's public streams for BTCUSDT and ETHUSDT and writes
every change of the order book, every trade, liquidations, the funding rate and open
interest to `data_store/micro/<SYMBOL>/`, one file per hour (UTC), compressed when the hour
is over. No key or account is needed.

It is a program of its own. `run.py` starts it, starts it again if it fails, and ends it
together with Chronos. If it crashes, Chronos goes on.

| Setting in `.env` | Meaning |
| --- | --- |
| `MICRO_RECORD=true` | Record. Changes no trade |
| `MICRO_SYMBOLS=BTCUSDT,ETHUSDT` | Which markets |
| `MICRO_LIVE=true` | Runs it inside Chronos and lets the scanner make `order_flow` setups. **Keep this off** during the paper and MT5 runs |

It stops at 20 GB, or when less than 5 GB is free, and deletes nothing.

## Measured on 2026-12-24

- Compared with Binance's own order book at the same update number: 40 of 40 price levels
  and quantities identical, six times out of six in one minute.
- About 0.47 GB a day for both markets together, from a one-minute sample. Busy days take more.
- 25 MB of memory and about 7% of one processor core.

## Limits

- When the laptop sleeps or is off, there is a hole. It is marked, and nothing is filled in.
- A smaller level counts as filled when that price traded within the last second. This is a
  good guess, not a fact from Binance.
- Times are this PC's clock when the message arrived.

## Before the study

- `labeler.py` uses targets of 0.12% to 0.15%. Trading costs on Binance for a normal account can be
  larger than that, so a model could be right and still lose. The targets must include costs.
- `labeler.py` and `train_micro.py` read everything into memory. That is too much for 4 weeks
  and must be done in parts first.
- The study must follow the rules of E1: older and newer halves, checks against luck.

All tests on 2026-12-24: 360 in 16 groups, all pass, 15 of them for the recorder. A separate
copy of Chronos was started with recording on: both programs ran, and Ctrl+C ended both.
