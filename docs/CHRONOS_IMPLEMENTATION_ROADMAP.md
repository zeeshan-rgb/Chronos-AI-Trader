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

# Chronos Evolution: roadmap (from 2026-12-22)

Based on `CHRONOS_EVOLUTION_AUDIT.md`. The Chronos 2.0 phases above stay as
they are. Each evolution phase keeps the same gate: tests for new behaviour,
the whole suite passing, nothing existing broken. No phase turns on real money.

| Phase | Delivers | Builds on | Acceptance | Status |
| --- | --- | --- | --- | --- |
| E0 Audit | Audit, this roadmap, integration register, changelog | all | Documents written; suite passes | Done |
| E1 Quant research foundation | Experiment registry (dataset fingerprint, code version, parameters, costs, seed, results); study tool inside the package; Sharpe, Sortino, Calmar, daily returns; multiple-testing and overfitting checks; look-ahead tests per setup | `core/timemachine.py`, `core/store.py` | Same inputs give the same stored result; a deliberately leaky setup is caught; the 2026-12-22 study can be re-run from the repository | Done; first real-data study repeated with identical results, no setup passed. The method of the 2026-12-22 study can be re-run, but not that exact run: its scripts and candles were not kept |
| E2 Data quality | Duplicate and missing candle reports; provider health record (success, latency, last error); provider adapter interface without changing `feeds.get_*` callers | `feeds.py`, `core/marketdata.py` | Tests with duplicated, gapped and late series; existing callers unchanged | Done; reports only, no trade rule changed |
| E3 Portfolio intelligence | Measured return correlation in the correlation rule; sector map; exposure by currency and class; stress test of open positions | `core/risk.py` | Two highly correlated positions are blocked even across classes; old rule still applies as a floor | Built and tested; the block is off (`SIMILAR_TRADES=report`) until the paper and MT5 runs finish |
| E4 Skeptic and evidence | A deterministic skeptic step that lists reasons against each trade (regime, events, spread, weak history, data warnings) and can veto; structured evidence per council vote; optional LLM skeptic with timeout and fallback | `council.py`, `core/pipeline.py` | Skeptic veto blocks auto trades; it can never turn a BLOCK into PASS; provider failure leaves the decision deterministic | Built and tested; the veto is off (`SKEPTIC=report`) until the paper and MT5 runs finish |
| E5 News and macro | Duplicate story detection, source reliability, India events (RBI, CPI), event-to-asset relevance | `news.py`, `earnings.py` | Duplicates collapse; restrictions tested by time and currency | Built and tested; the new news score only watches and India events do not block (`INDIA_EVENTS=report`) until the paper and MT5 runs finish |
| E6 Learning | Drift measure, rollback of a promotion, strategy degradation alerts | `core/intelligence.py` | Drift computed on stored forecasts; rollback restores the previous champion | Built and tested; warnings only. The real forecasts do not cover enough separate hours yet for a drift answer |
| E7 Order book | Only after weeks of real recorded data: imbalance, depth, sweeps | `micro/` | Real data present; features labelled real, not proxy | Recorder built and checked against Binance; the study waits for about 4 weeks of data |
| E8 Dashboard | Research Lab, Portfolio, System Health screens; freshness on every screen | `webui/desk.js`, `api_v2.py` | Every number traced to stored data | Built; order-flow screen waits for E7 |
| E9 Full validation | Regression, history, paper and demo results, security review, release notes | all | After the 1h paper run (30 trades) and MT5 demo run | Waits for runs |

Rules for the running tests: E1 to E3 must not change live trading settings
while the 1h paper run and the MT5 demo run are going. Anything that changes
how live trades are chosen (E3, E4, E5) is switched on only after those runs
finish, or is recorded as a change in the test.
