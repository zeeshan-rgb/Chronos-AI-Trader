# Chronos Evolution: repository audit (Phase 0)

Audited 2026-12-22 at commit `d0a4178` on branch `main`, working tree clean.
Repository root `E:\Chronos`. About 12,900 lines of Python in `chronos_trader/`
and `tests/`, 180 automated tests in 7 groups.

Every row below was checked against the source, not only against the docs.
Where a doc and the code disagree, the code wins and the row says so.

Labels: **Built** (works and has tests), **Partial** (exists but misses part
of the target), **Experimental** (runs, unproven or no real data), **Missing**.

## 1. What exists, mapped to the seven target subsystems

### A. Data intelligence

| Capability | Where | State |
| --- | --- | --- |
| Multi-asset candles, 84 markets, 7 timeframes | `feeds.py` | Built. Crypto: Binance, Binance.Vision, OKX, Kraken, Coinbase, Yahoo. Everything else: Yahoo only. |
| Provider chain with fallback | `feeds.py` `_chain` | Built, but providers are functions in one file, not adapters behind one interface. |
| Completed-candle, stale, simulated, damaged and wrong-timeframe checks | `core/marketdata.py` | Built, tested. Simulated data cannot create signals, train models or fill orders. |
| Duplicate candles | `core/marketdata.py` | Partial: duplicates are merged silently by timestamp; nothing is reported. |
| Missing candles | `core/marketdata.py` | Partial: only the median gap is checked (wrong timeframe). Holes inside a series are not counted. |
| Sessions, holidays, daylight saving | `market_hours.py` | Built for NYSE and NSE 2026-27; other exchanges use hours only. |
| Indian stocks | `config.py` | Partial: NSE through Yahoo `.NS` symbols only. No BSE, no NSE-native source. |
| Corporate actions | | Missing. Yahoo prices are adjusted by Yahoo; Chronos does not know or record it. |
| News, sentiment, economic calendar | `news.py`, `hf_models.py` (FinBERT), ForexFactory weekly JSON | Built. |
| Earnings dates (US) | `earnings.py` (Alpha Vantage) | Built. |
| Source reliability and freshness monitoring | | Partial: each candidate records its source and data age; there is no per-provider success rate or latency history. |

### B. Quant research

| Capability | Where | State |
| --- | --- | --- |
| Replay with the live exit rules, stop before target, costs | `core/timemachine.py`, `core/exits.py` | Built, tested. |
| Walk-forward | `timemachine.walk_forward` | Built: picks setups on earlier folds, scores on later ones. |
| Monte Carlo (trade bootstrap and price paths) | `timemachine.monte_carlo_trades`, `monte_carlo_path` | Built, seeded. |
| Costs: spread, commission, slippage | `core/instruments.py` | Built: fixed per asset class. Not measured from real spreads. |
| Metrics | `timemachine.metrics` | Partial: expectancy in R with bootstrap 95% CI, win rate with Wilson interval, profit factor, max drawdown in R. **No Sharpe, Sortino, Calmar**, no per-day returns. |
| Regime segmentation | `regime.py`, `timemachine.group` | Partial: results can be grouped by regime; no regime-conditional verdict. |
| Large study (39 markets, 12 setups, 3 timeframes, 52,878 trades) | `docs/CHRONOS_TIME_MACHINE.md` | Done 2026-12-22 with scratch scripts that are **not in the repository**. Result: no setup passed; every timeframe negative after costs. |
| Reproducible experiment records | `pipeline.study` stores the last result in `kv` | Partial: no dataset hash, no code version, no full parameter or cost record, only the latest study is kept. |
| Parameter optimisation | `backtest.apply_tuned_weights` | Partial: council weight tuning, accepted only if it wins on later unseen trades. No setup-parameter search. |
| Overfitting and multiple-testing control | | Missing. 12 setups x 3 timeframes x 39 markets were tested; nothing corrects for that many tries. |
| Data-leakage checks | | Partial by design (completed candles, slices end at the decision bar) but no automated test that proves it for every setup. |
| Strategy ranking and degradation monitoring | | Missing. |
| Old backtester | `backtest.py` | Kept for the council weight tuner; overlaps with the Time Machine (see section 4). |

### C. AI Council

| Capability | Where | State |
| --- | --- | --- |
| Weighted council: indicators, strategies, patterns, news, chronos ML, Gemini, Groq, Qwen, forecaster, micro, qwen_micro | `council.py` | Built. Forecaster is watch-only since 2026-12-22 (fixed a silent failure). |
| Higher-timeframe bias | `council._htf_bias` | Built. |
| LLM calls: timeout, 429 back-off, JSON parsing, hidden keys | `llm.py` | Built. No structured-output schema; no circuit breaker per provider. |
| Every forecast scored, Brier score, calibration, champion and challenger | `core/intelligence.py` | Built. 100 forecasts before a score is shown; promotion needs shared predictions and is manual. |
| Specialised agents (macro, regime, risk analyst, portfolio manager) | | Missing as agents. Regime, risk and news exist as deterministic code. |
| **Skeptic agent** | | Missing. Today the risk engine can block, but nothing argues against a trade. |
| Evidence references per vote | `council.py` reasons | Partial: plain-text reasons; no structured evidence or links. |
| Council cannot override risk | `core/risk.py`, `core/gateway.py` | Built: risk is checked at ticket and again at send; AI confidence never changes a BLOCK. |

Measured so far (live, 2026-12-22): news 55.8% right on 340 scored forecasts,
Chronos ML 57.3%, council 53.1%, Groq and Qwen 2 each. All below the 100-forecast
bar except news; nothing is proven.

### D. Institutional market intelligence

| Capability | Where | State |
| --- | --- | --- |
| Order-flow **proxy** from candles (close position, delta flips, absorption) | `strategies.order_flow`, `indicators.py`, scanner setup `order_flow` | Built, and correctly called a proxy. |
| VWAP (session) and VWAP reclaim | `indicators.py`, scanner | Built. |
| Real order book: depth, imbalance, trades, liquidations | `micro/recorder.py` (Binance websockets) | Recorder repaired on 2026-12-24 (`CHRONOS_ORDER_BOOK.md`); until then `data_store/micro/` was **empty**. The `micro` model has only seen synthetic data. |
| Volume profile, liquidity zones, sweeps, anomaly detection | | Missing. |
| Spread analysis | | Missing: spreads are fixed per asset class, not observed. |

### E. Portfolio intelligence

| Capability | Where | State |
| --- | --- | --- |
| Open risk, total exposure, position share, margin, max positions, one per symbol | `core/risk.py` | Built, tested. |
| Correlation | `core/risk.py` | Partial: **rules of thumb, not measured correlation**. Forex counts net exposure per currency; other assets count same-direction positions of the same asset class. No return correlation, no sector map. |
| Strategy correlation, risk contribution, stress tests, volatility-adjusted allocation | | Missing. |

### F. News and macro

| Capability | Where | State |
| --- | --- | --- |
| 13 RSS feeds plus Google News per asset | `news.py` | Built. Links and timestamps are kept. |
| FinBERT sentiment | `hf_models.py` | Built (optional). |
| High-impact event block | `news.high_impact_soon`, risk rule "news" | Built for ForexFactory high-impact events by currency. |
| US earnings-day block | `earnings.py` | Built. |
| Duplicate-story detection, source reliability, event-to-asset relevance beyond keywords, India macro calendar (RBI, CPI) | | Missing. |

### G. Continuous learning

| Capability | Where | State |
| --- | --- | --- |
| Forecast tracking with 6-bar horizon | `core/intelligence.py` | Built. |
| Champion and challenger, manual promotion with minimum sample | `core/intelligence.py`, `chronos_brain.py` | Built. |
| Drift detection | `intelligence` | Built in E6 (`core/decline.py`). Correction: the audit said `drift` was not computed; it was, from 200 forecasts, but it counted forecasts of the same hour as separate evidence. |
| Rollback | `core/intelligence.py` | Built in E6. It was missing at the audit. |

### Execution path (section 4 of the prompt)

| Requirement | State |
| --- | --- |
| Ingestion, analysis, strategy, council, risk, eligibility, paper execution, monitoring, journal, analytics, learning | Built as one pipeline with one `trace_id` per trade (`core/pipeline.py`). |
| AI cannot place orders | Built: orders only come from tickets that passed risk; auto trades only on paper. |
| Idempotency | Built: order fingerprint, `dedupe` key per candidate and adapter, MT5 bridge refuses an id it already tried. |
| Fees, slippage, spreads | Built with fixed estimates; trades whose costs exceed 10% of the risk are blocked. |
| Stale or invalid data blocks trading | Built (risk rule "market data"). |
| Circuit breakers | Partial: kill switch, daily and weekly loss, losing streak, cooldown, crash restart limit. No breaker for abnormal fill rates, repeated data failures or provider outages. |
| Real-money execution | Disabled: `LIVE_TRADING_ENABLED=false`, `PAPER_TRADING=true`, the bridge's `EnableLive=false`, and the bridge refuses non-demo accounts. |

### Dashboard

The main screen (`webui/index.html`) plus 15 desk sections (`webui/desk.js`):
Market Scanner, Trade Candidates, Entry Monitor, Exit Planner, Time Machine,
Risk Dashboard, Position Sizing, Order Approval, Execution Monitor, Alerts,
Strategy Analytics, AI Council Intelligence, Portfolio Performance, Trade
Journal. Missing from the target list: Strategy Research Lab, Portfolio
Intelligence, OrderFlow Intelligence, News and Macro calendar view, System
Health. Data freshness is shown per candidate, not per screen.

## 2. Broken or incomplete

1. **Experiment records** are not reproducible: the 2026-12-22 study ran from
   scratch scripts outside the repository.
2. **Order-book model** has never seen real data (recorder never run).
3. **Correlation** is approximate; two highly correlated non-forex positions
   in different asset classes are not seen as related.
4. **Duplicate and missing candles** are not reported.
5. **Drift**: corrected in E6; see the table above.
6. **Gemini** has never been tested with a real key.
7. **MT5 bridge** caps every order at 0.10 lots, so share orders are refused.
8. The 2026-12-22 live crash (access violation in `VCRUNTIME140.dll`) is
   unexplained; the crash log is now in place to catch the next one.

## 3. Architectural weaknesses

- Data providers are hard-coded functions; adding a vendor means editing
  `feeds.py` instead of registering an adapter.
- `trader.py` (1,046 lines) still holds the engine, the paper broker and much
  of the old flow beside the newer `core/` pipeline.
- Two order paths still exist: the council route in `trader.py` and the
  scanner route in `core/pipeline.py`. Both go through the same risk and
  gateway, which is what matters for safety.
- The research tooling (study across many markets) lives outside the package.

## 4. Duplicate functionality

| Overlap | Recommendation |
| --- | --- |
| `backtest.py` and `core/timemachine.py` | Keep both for now: `backtest.py` serves the council weight tuner. New research goes only into the Time Machine; move the tuner onto it later. |
| `strategies.py` engines and `core/scanner.py` setups | Different jobs (council votes vs setups). Do not add a third. |
| `memory.py` scoreboard and `core/intelligence.py` | `intelligence` is the source of truth; `memory` stays for older history. |

## 5. Performance

- The 16 GB PC often has 0.5 to 2.6 GB free. The live app uses about 2.2 GB
  (FinBERT, Chronos-Bolt, torch). A 6-worker study ran out of memory; 3 workers
  with single-thread BLAS worked.
- Free feeds are rate-limited and delayed (Yahoo about 15 minutes for some
  markets). Fine for paper trading, not for execution.
- Heavy frameworks (Qlib, FinRL) would not fit beside the running app.

## 6. Security

The 12 findings of the 2026-12-21 audit (`CHRONOS_COMPLETE_AUDIT.md`) are
fixed and covered by tests in `tests/test_security.py`. Open items:

- The user's Groq key was visible in a screenshot and should be replaced.
- S12 is fixed: the CDN chart library has a pinned version and an
  integrity hash. The page still needs the internet for charts.
- No security review yet of the new MT5 demo path under load (retries,
  unknown states).

## 7. Data quality

- Yahoo is the only source for stocks, forex, indices and futures: one point
  of failure, and its candles are sometimes late.
- Costs are estimates, not observed spreads; the cost rule depends on them.
- No record of which candles were fetched for a study, so results cannot be
  rebuilt exactly.

## 8. Testing gaps

Covered: risk rules, sizing, tickets and approvals, idempotency, kill switch,
data checks, replay, walk-forward, Monte Carlo, council scoring, LLM failures,
security, launcher restart. Not covered: database failure (locked or corrupt
file), provider outage of the whole chain, high-volatility and wide-spread
scenarios as named tests, performance tests, look-ahead tests for every
setup, the MT5 bridge code itself (MQL, tested by hand on a demo only).

## 9. External repositories

| Repository | Licence | Activity | Fit for Chronos |
| --- | --- | --- | --- |
| microsoft/qlib | MIT | Active | Ideas only: IC and rank-IC factor metrics, experiment recorder design. The package needs its own data format and a compiled build; too heavy here. |
| AI4Finance-Foundation/FinRL | MIT | Active | Not now. Reinforcement learning needs far more data and compute, and the simpler strategies have not shown an edge yet. |
| polakowo/vectorbt | Apache 2.0 **with Commons Clause** | Active | Avoid as a dependency: the clause limits selling or hosting products based on it, and it pulls in numba. Its ideas (vectorised signal grids) can be written in numpy if needed. |
| amazon-science/chronos-forecasting | Apache-2.0 | Active | Already used (Chronos-Bolt forecaster, watch-only). Keep. |
| Jakeschincariol/day-trader-skill | MIT | Active | Already adapted (rules, not code); notice in `THIRD_PARTY_NOTICES.md`. |

No new dependency is recommended for Phase 1.

## 10. What should not be changed

- The deterministic risk engine and its PASS/BLOCK record, checked at ticket
  and at send.
- Safe defaults: paper only, auto-trade off after restart, real money off.
- The ticket fingerprint and approval flow.
- The shared exit rules used live, in replay and in simulation.
- The data checks that stop simulated or stale prices from trading.
- The running 1h paper test and MT5 demo test: keep their settings fixed
  until they finish, or their results cannot be compared.

## 11. Recommended order

1. **Quant research foundation** (safe: no trading path changes). Experiment
   registry with dataset fingerprint, code version, parameters, costs and seed;
   the study tool moved into the package; Sharpe, Sortino, Calmar and daily
   returns; multiple-testing and overfitting checks; look-ahead tests.
2. **Data quality**: report duplicate and missing candles; provider health
   record; adapter interface for providers.
3. **Portfolio intelligence**: measured return correlation in the risk rule,
   sector map, stress tests.
4. **Skeptic agent** and structured evidence in the council, deterministic
   first, LLM optional.
5. **News and macro**: duplicate stories, India calendar, source reliability.
6. **Learning**: drift, rollback, strategy degradation alerts.
7. **Order book**: only after the recorder has collected real data for weeks.
8. **Dashboard**: Research Lab, Portfolio, System Health.
9. **Full validation** after the paper and demo runs finish.

Chronos has no strategy with a proven edge after costs. Each phase should make
that question easier to answer honestly, not add more signals.
