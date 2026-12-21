# Chronos 2.0: test report (2026-12-21)

## Automated tests

`python run_tests.py`: **150 tests, all pass**, in under a minute. They use a
temporary data folder and fake markets, and block the `requests` library that
all feeds use.

| Group | Tests | Covers |
| --- | --- | --- |
| `test_security` | 23 | Every endpoint needs a session, foreign sites and hosts, settings limits, hidden keys, kill switch, webhook |
| `test_market` | 31 | Market hours, bad data, scanner, entry confirmation, automatic paper trading, council signals |
| `test_simulation` | 22 | Exits, metrics, replay without future data, Monte Carlo with a seed, walk-forward, backtest |
| `test_orders` | 52 | Size, each risk rule on its own, fingerprints, approval, double sending, paper broker, restart, MT5 side of Chronos |
| `test_learning` | 22 | Forecast marking, promotion rules, alerts, database upgrade, dashboard endpoints |

Before the work there was one test, a self-check in `micro/`.

## Checked in the running app

Real prices from Binance and Yahoo, scratch data folder, about 15 minutes:

- All 14 new tabs and the original dashboard opened without script errors, also
  at phone width for one tab.
- A SELL on XRPUSDT was prepared, refused with a wrong fingerprint, approved,
  filled once, refused a second time, kept through a restart, closed while
  trading was halted, and written to the journal (-$9.18, of which $8.35 costs).
- Automatic paper trading opened 3 positions and blocked the others on exposure,
  reward to risk and size.
- The Streamlit app loads without errors.
- A copy of the existing `data_store` opens without changes to its balance.

## Found and fixed while testing

| Problem | Fix |
| --- | --- |
| Closing right after opening could fail | It now fetches a price |
| Checking 60 setups one by one took longer than a candle | Six markets load at once; a full pass took about 40 s |
| Stopping Chronos in the middle of a fill left the order "submitting" | Repaired at startup, never sent again |
| A 5-minute setup could never be simulated (too little history asked for) | It asks for four weeks |
| Filled price missing in the Execution Monitor | Shown |
| An alert for every weak setup | Only from score 80, or once confirmed |

## Not tested

- **The MT5 bridge program was not compiled or run.** There is no MT5 account.
- TradingView alerts from TradingView itself. Only imitation messages.
- Gemini and Groq votes: no keys are set.
- Forecast marking on live data: the first marks come after 30 minutes.
- Live partial exits, trailing stops and session closes. Automated tests only.
- Long running time, and remote access through a tunnel.
- Real money. It stays off.

## Verdict

Ready for paper trading. Not ready for real money: the bridge is untested, the
paper record is a handful of trades, and no study shows an edge after costs.
