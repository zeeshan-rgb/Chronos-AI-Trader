# Chronos: complete audit (Phase 0)

Audited 2026-12-21 at commit `3d95860`, before any Chronos 2.0 change.
Reference: `Jakeschincariol/day-trader-skill` at commit `3d0f4ef` (MIT).

The Day Trader pack was read from its public repository. It is **not**
installed as a Claude Code plugin on this machine.

## 1. What already works

| Area | Module | State |
| --- | --- | --- |
| Candles, 84 assets, 7 timeframes | `feeds.py` | Works, with free sources and a fallback chain |
| Indicators (RSI, MACD, EMA, Bollinger, ATR, ADX, VWAP, Supertrend) | `indicators.py` | Works |
| 8 strategy engines | `strategies.py` | Works |
| Candlestick and chart patterns | `patterns.py` | Works |
| Market regime | `regime.py` | Works, 6 regimes |
| News, sentiment, economic calendar | `news.py`, `hf_models.py` | Works; FinBERT is optional |
| AI Council (weighted vote) | `council.py` | Works; Gemini and Groq need keys |
| ML brain (logistic regression) | `chronos_brain.py` | Works; recorded accuracy 48.8 %, no better than chance |
| Paper broker, profit ladder, trailing stop | `trader.py` | Works |
| Backtest | `backtest.py` | Runs, but its results are optimistic (section 3) |
| Trade memory | `memory.py` | Works (SQLite) |
| Order-book model | `micro/` | Works on synthetic data; needs recorded data to be useful |
| Dashboard | `webui/index.html` | Works |
| MT5 Expert Advisor | `mt5_bridge/ChronosBridge.mq5` | Present, not safe to use (section 2) |

## 2. Security findings

| # | Severity | Finding |
| --- | --- | --- |
| S1 | Critical | No authentication on any endpoint, while `run.py` listens on `0.0.0.0`. Anyone on the network could place or close trades, change risk and write credentials. |
| S2 | Critical | `POST /api/vault` writes any value into `.env`. A line break in a value injects other settings. |
| S3 | Critical | `AUTO_TRADE` defaults to **true** in code. |
| S4 | Critical | Every paper trade was also queued for MT5. An EA with `EnableLive=true` would have mirrored paper trades with real money. |
| S5 | High | The EA has no token, no order id and no duplicate protection, takes its lot size from *confidence* rather than the calculated size, and can read the neighbouring order's fields. |
| S6 | High | `/webhook/tradingview` ignores `TV_WEBHOOK_SECRET`. |
| S7 | High | The Gemini key travels in the URL, and network errors containing that URL are returned by the API. |
| S8 | High | News headlines are put into the dashboard as raw HTML, so a hostile headline could run script. |
| S9 | Medium | No Host or Origin check, so a website open in the browser could call the local API. |
| S10 | Medium | `/api/settings` accepts any number, including negative or huge risk. |
| S11 | Medium | `GET /mt5/commands` changes state and marks orders delivered with no acknowledgement. |
| S12 | Medium | The chart library loads from a CDN without an integrity hash. |

## 3. Trading and data findings

| # | Severity | Finding |
| --- | --- | --- |
| D1 | Critical | Simulated candles can create signals, trades and training samples. |
| D2 | Critical | Quotes are stamped with the fetch time, so stale prices look fresh. |
| D3 | Critical | Profit and size ignore the quote currency. 1 yen or 1 rupee counts as 1 dollar for USDJPY, NSE stocks, DAX, N225 and others. |
| D4 | High | The Stooq fallback returns **daily** candles for any requested timeframe. |
| D5 | High | Signals use the unfinished last candle, so they can appear and vanish. |
| D6 | High | Most risk limits apply to automatic trades only. Manual clicks skip the correlation cap, cooldown and daily loss limit. |
| D7 | High | Open positions, day loss and loss streak are lost on restart. |
| D8 | High | `place_trade` checks and opens in separate steps, so two fast clicks can open two positions. |
| D9 | High | No spread, slippage or commission in paper trading or the backtest. |
| D10 | High | The backtest takes profits before checking the stop inside one bar, uses a brain trained on the same data, drops the last open trade, and leaves banked partials out of R. |
| D11 | High | The dashboard's RUN button applied weights tuned on the same trades they were scored on. |
| D12 | High | Single trade outcomes changed the live model immediately. |
| D13 | Medium | US, EU and Tokyo hours ignore daylight saving, so US hours are an hour out in winter. No holiday list. |
| D14 | Medium | 2m and 10m candles are grouped by position rather than by clock. |
| D15 | Medium | Confidence is a hand-made score but is shown as a percentage, like a probability. |
| D16 | Medium | An expired pullback order entered at market, chasing a price that never came back. |
| D17 | Medium | Confidence could raise risk to 1.5 times the user's setting. |
| D18 | Low | Simulator seeds differ on each start; `VWAP` is a rolling 100 bars, not the session's. |

## 4. Day Trader pack: what is worth reusing

| Skill | Worth adapting | Not taken |
| --- | --- | --- |
| scanner | "First close above" rules, opening range, flag, reclaim and oversold bounce; completed bars only | US-stock universe download, its own Yahoo client |
| entry | Completed-bar trigger, time window, expiry, late-entry note | Watch loop, files on disk |
| exit | Stop rounded away from entry, minimum stop width, flat-by time, early closes | Long-only limit, 2-decimal prices |
| timemachine | Same-time-of-day bar resampling, stop checked before target, seeded runs, break-even verdict | Pure-Python loops, 5-minute US stocks only |
| budget | Smallest of several size limits; zero size is a refusal | Portfolio weights mode |
| risk | Reasoned PASS/BLOCK; exits never blocked by entry limits; NYSE calendar | Alpaca order format |
| broker | Order fingerprint, approval tied to one exact order | Chat-based approval, Alpaca tool |
| alerts | Alerts that ring once | Its own quote client |
| news, analyst, pelosi | Nothing now; Chronos already has news | SEC and congress readers (possible later) |

## 5. Duplicates to avoid

- Scanning, news, quotes, RSI and ATR exist in both. Chronos's versions stay.
- Stop placement was written twice inside Chronos (`council.py`, `backtest.py`).
- Position management was written twice (`trader.py`, `backtest.py`) with
  different rules, so a backtest did not describe what live trading does.

## 6. Dependencies

No new runtime package is needed. Tests use Python's own `unittest` plus
FastAPI's test client. `tzdata` is needed for time zones on Windows; it is
already installed (through pandas) and is now listed explicitly.

## 7. Baseline tests

| Suite | Result |
| --- | --- |
| Chronos | No automated tests existed. `micro/test_synthetic.py` passes. |
| Day Trader | 315 run, 314 pass. 1 fails because the test's fixed date is now over 60 days old. |

## 8. Main risks

1. No strategy has shown an edge. The new tools can show that honestly; they do not create one.
2. Free feeds are delayed and unofficial. They suit paper trading, not live execution.
3. The MT5 EA cannot be compiled or run here, so it needs a demo-account test.
