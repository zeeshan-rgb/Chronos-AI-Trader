# Chronos 2.0: integration mapping

Chronos is the source of truth. New code lives in `chronos_trader/core/` and
calls the existing engines. Day Trader **rules** were adapted; its scripts were
not copied in. Its MIT notice is in `THIRD_PARTY_NOTICES.md`.

## Pipeline

```
feeds -> marketdata (completed, fresh, real?) -> scanner -> TradeCandidate
  -> news and AI Council context -> entry (completed bars) -> exit plan
  -> Time Machine -> sizing -> risk PASS/BLOCK -> ticket -> your approval
  -> gateway -> paper or MT5 -> monitoring -> journal -> analytics -> learning
```

Every step carries one `trace_id`, so a trade's whole history can be read back.

## Mapping

| Need | Existing Chronos part kept | New part | Adapted from Day Trader |
| --- | --- | --- | --- |
| Clean candles | `feeds.py` | `core/marketdata.py` | Completed-bar rule |
| Sessions, holidays | `market_hours.py` (rewritten inside, same function) | | NYSE calendar 2026-27 |
| Scanner | `indicators`, `strategies.find_swings`, `patterns`, `regime` | `core/scanner.py` | scan.py setups |
| Entry | Two-scan confirmation for auto trades | `core/entry.py` | entry.py |
| Stops and targets | Council stop rule, now one shared function | `core/exits.py` | exit.py limits |
| Position management | Profit ladder and trailing, now one shared function used live, in backtests and in simulations | `core/exits.py` | |
| Simulation | `backtest.py` | `core/timemachine.py` | timemachine.py |
| Size | Risk %, regime and streak multipliers | `core/sizing.py` | size.py "smallest limit wins" |
| Risk | Position, correlation and daily limits | `core/risk.py` | check.py |
| Orders | `PaperBroker` | `core/gateway.py` | ticket.py fingerprint |
| MT5 | EA polling bridge | token, acknowledgement, demo check | |
| TradingView | `/webhook/tradingview` | Secret, schema, replay guard; creates candidates only | |
| Alerts | Activity feed | `core/alerts.py` | alerts.py ring-once |
| Council quality | `memory.scoreboard` | `core/intelligence.py` | |
| Storage | JSON state, `chronos_memory.db` | `core/store.py` (`chronos_v2.db`, with migrations) | |

## Contracts (`core/contracts.py`, schema version 1)

TradeCandidate, EntryPlan, ExitPlan, SimulationResult, PositionSize,
RiskDecision, OrderIntent, ApprovalRecord, ExecutionResult, TradePerformance.

## API changes

Existing paths still work, with these differences:

| Endpoint | Change |
| --- | --- |
| All `/api/*` | Need the dashboard's session cookie or a token |
| `POST /api/place/{symbol}` | Returns an order ticket to approve instead of trading at once |
| `POST /api/settings` | Values are checked; no longer rewrites `.env` |
| `GET /mt5/commands` | Needs the bridge token; returns only orders approved for MT5 |
| `POST /webhook/tradingview` | Needs the secret |
| `POST /api/backtest`, `/api/apply_tuned_weights` | Weights apply only if they win on later, unseen trades |

New endpoints are under `/api/v2/`.
