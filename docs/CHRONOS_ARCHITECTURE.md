# Chronos 2.0: architecture

One local server (`python run.py`, `http://127.0.0.1:8000`), one trading
engine, one path from an idea to a trade.

```
feeds -> scanner ----\                                      /-> paper broker
                      candidate -> entry -> ticket -> YOU -+
AI council ----------/   (stored)  check    + risk   approve \-> MT5 bridge
TradingView webhook -/                      + size
                                                 |
                 time machine, alerts, council statistics, audit history
```

## Modules (`chronos_trader/core/`)

| File | Job |
| --- | --- |
| `contracts.py` | The shared records: candidate, entry and exit plans, simulation, size, risk decision, order, approval, result, performance. Versioned; NaN and unknown fields are refused. |
| `store.py` | SQLite `data_store/chronos_v2.db`: migrations with a backup first, and an event history whose rows are chained by hash. |
| `security.py` | Sessions, tokens, host and origin checks, hiding keys in logs. |
| `marketdata.py` | Turns a feed answer into completed candles plus a list of problems (stale, simulated, damaged, too short). |
| `instruments.py` | Per market: currency, step, margin, trading costs. |
| `scanner.py` | 13 kinds of setup. |
| `entry.py` | Potential, confirmed, expired, invalidated. |
| `exits.py` | The one exit rule set, used by live paper trading, the backtest and the Time Machine. |
| `sizing.py`, `risk.py` | Size, then PASS or BLOCK with every rule listed. |
| `gateway.py` | Tickets, approvals, adapters, kill switch, comparison with the broker. |
| `timemachine.py` | Replay, walk-forward, Monte Carlo. |
| `alerts.py` | Alerts that ring once. |
| `intelligence.py` | Marks every council forecast; champion and challenger. |
| `pipeline.py` | Runs the above on a timer: scan every 30 s, watch every 5 s, learn every 60 s. |

Kept from before: `council.py`, `strategies.py`, `patterns.py`, `indicators.py`,
`regime.py`, `micro/`, `news.py`, `feeds.py`, `trader.py` (engine and paper
broker), the Streamlit app and the dashboard.

`api_v2.py` serves the new sections under `/api/v2`; `webui/desk.js` draws them.

## The trace

Every candidate gets a `trace_id`. The ticket, risk decision, approval, fill
and result carry the same id. **History** on an order shows the whole chain.
The dashboard warns if a stored event was changed afterwards.

## Data on disk (`data_store/`, not in git)

| File | Holds |
| --- | --- |
| `chronos_v2.db` | Candidates, orders, approvals, alerts, forecasts, history, settings |
| `trader_state.json`, `trade_journal.json` | Paper account and journal, same format as before plus open positions |
| `chronos_memory.db` | Older trade memory and backtests |
| `chronos_brain.json`, `chronos_challenger.json` | The voting model and the one that is learning |
| `api_token.txt`, `bridge_token.txt` | Local access tokens. Keep them private. |

## What changed for existing behaviour

- **PLACE is now PREPARE.** It opens a ticket; the trade happens on approval.
  `POST /api/place/{symbol}` returns the ticket, not a trade.
- `AUTO_TRADE` is off by default and only ever trades on paper.
- Settings changed in the dashboard are stored in the database, not in `.env`.
- The champion model no longer changes by itself after each trade. The
  challenger learns; you decide on promotion.
- Simulated prices can no longer make signals, train a model or fill an order.
