# Chronos 2.0: implementation roadmap

Order follows dependency: nothing that can place an order is built before the
controls that can refuse it.

| Phase | Delivers | Main files | Status |
| --- | --- | --- | --- |
| 0 Audit | Audit, mapping, this roadmap, baseline tests | `docs/` | Done |
| 1 Security | Sessions and tokens, checked input, safe defaults, kill switch, data checks | `core/security.py`, `core/store.py`, `core/marketdata.py`, `config.py` | Built, tested |
| 2 Pipeline | Shared contracts, one trace per trade | `core/contracts.py`, `core/pipeline.py` | Built, tested |
| 3 Scanner | 13 setup families on completed candles | `core/scanner.py` | Built, tested |
| 4 Entry | Potential, confirmed, triggered, expired, invalidated | `core/entry.py` | Built, tested |
| 5 Exits | One exit rule set for live, backtest and simulation | `core/exits.py` | Built, tested |
| 6 Time Machine | Replay, Monte Carlo, walk-forward, costs | `core/timemachine.py` | Built, tested |
| 7 Risk | PASS or BLOCK with every rule listed | `core/risk.py` | Built, tested |
| 8 Sizing | Size per asset class, currency and costs | `core/sizing.py`, `core/instruments.py` | Built, tested |
| 9 Gateway | Tickets, approvals, paper and MT5 adapters | `core/gateway.py` | Built, tested |
| 10 Alerts | Alerts that ring once | `core/alerts.py` | Built, tested |
| 11 Council quality | Brier score, calibration, champion and challenger | `core/intelligence.py` | Built, tested |
| 12 Dashboard | 14 sections beside the existing screen | `webui/desk.js`, `api_v2.py` | Built, tested |

## Gate for every phase

1. New behaviour has automated tests.
2. The whole suite passes.
3. Existing strategies, models, data and screens still work.

## Still open

- Compile the MT5 bridge and try it on a demo account (needs the owner's MT5).
- A longer paper-trading run: at least 30 closed trades before judging anything.
- 300 marked forecasts before the challenger model can be judged.
- Real-money trading stays off. No study so far shows an edge after costs.
