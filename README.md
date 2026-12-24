# CHRONOS TRADER

A local trading desk for crypto, stocks, forex, futures, indices and funds. It
scans live markets, confirms setups, sizes and checks each order, and trades on
a **paper account after you approve**. An AI Council (Chronos ML brain, plus
Groq, Qwen and Gemini if you add keys) gives a second opinion; it can never override
the risk check.

> Paper trading is the default and real-money trading is off. In the studies run
> so far the built-in rules show **no edge after costs**
> ([details](docs/CHRONOS_TIME_MACHINE.md)). Nothing here is financial advice.

## Quick start

```bash
pip install -r requirements.txt
python run.py                # http://127.0.0.1:8000
python run_tests.py          # tests (pip install -r requirements-dev.txt first)
```

On Windows you can double-click `start.bat`, or put the `bin` folder on your PATH and type `chronos start` in any terminal. If Chronos crashes it starts again by itself (details in `data_store/crash.log`). The **GUIDE** button explains every screen in plain words. No API key is needed: prices come
from Binance, OKX, Kraken, Coinbase, Yahoo Finance and Stooq. The optional AI
keys go in `.env` or behind the **KEYS** button.

## The screen

**Terminal** is the original dashboard: charts, market watch, signals, council,
news, journal, backtest. The other tabs follow a trade from idea to result:

| Tab | Shows |
| --- | --- |
| Market Scanner, Trade Candidates, Entry Monitor | Setups found, and what each still waits for |
| Exit Planner, Position Sizing | Your own stop, target or time limit; a size calculator |
| Order Approval, Execution Monitor | Tickets to approve, what happened to each order |
| Risk Dashboard, Intelligent Alerts | Limits used, blocked orders, price alerts |
| Time Machine | Replay, walk-forward and Monte Carlo on real history |
| Strategy Analytics, AI Council Intelligence | Results by strategy; how often each member was right |
| Portfolio Performance, Trade Journal | The paper account |
| Indian Markets | NSE figures to look at only; off until `NSE_VIEW=true` in `.env` |

**Halt trading** at the top right stops new orders at once.

## Documents

[Architecture](docs/CHRONOS_ARCHITECTURE.md) ·
[Risk, execution, MT5 and TradingView setup](docs/CHRONOS_RISK_AND_EXECUTION.md) ·
[Time Machine](docs/CHRONOS_TIME_MACHINE.md) ·
[Test report](docs/CHRONOS_TEST_REPORT.md) ·
[India](docs/CHRONOS_INDIA.md) ·
[Order book recording](docs/CHRONOS_ORDER_BOOK.md) (`MICRO_RECORD=true`) ·
[Audit](docs/CHRONOS_COMPLETE_AUDIT.md) ·
[Roadmap](docs/CHRONOS_IMPLEMENTATION_ROADMAP.md)

### 🤗 Optional Hugging Face AI upgrades (free, local, no API limits)

```bash
pip install -r requirements-ai.txt   # ~2GB torch CPU + ~600MB weights on first run
```

Unlocks two extra intelligence sources (bot runs fine without them):
- **FinBERT** (`ProsusAI/finbert`) — finance-tuned news sentiment replaces the keyword scorer; the NEWS vote now understands sentences ("Fed holds rates but signals cuts" = bullish).
- **Amazon Chronos-Bolt** (`amazon/chronos-bolt-small`) — Amazon's time-series foundation model becomes the **FORECASTER council member**: probabilistic forecast of the next 12 candles with prob_up + expected move, voting −100..+100 alongside the Chronos ML brain, Groq, Qwen and Gemini.

## How it works

```
                        ┌──────────────────────────┐
   Live data feeds ───► │        AI COUNCIL        │
   (Binance, Yahoo,     │  ─ Indicators  (vote)    │
    Stooq, OKX, Kraken, │  ─ Strategies  (vote)    │      Auto-trader
    Coinbase - all free │  ─ Patterns    (vote)    │ ───► entry + TP + SL
    unlimited sources)  │  ─ News sent.  (vote)    │      breakeven @1R
                        │  ─ CHRONOS ML   (vote)    │
                        │  ─ Gemini      (vote)    │      ATR trailing
   News scraping ─────► │  ─ Groq, Qwen  (vote)    │            │
   (Yahoo, CNBC,        └──────────────────────────┘            ▼
    MarketWatch,                 ▲                       closed trades feed
    Investing.com,               └────── self-training ── back into CHRONOS
    Nasdaq, CoinDesk,
    ForexFactory cal,
    EconomicTimes...)
```

- **Ask the Council**: pick any asset in the dashboard and press *ASK THE COUNCIL* — it asks Groq, Qwen, Gemini and Chronos in detail "will this go up or down", collects a −100..+100 score from **every** member (indicators, strategies, news, Chronos, Groq, Qwen, Gemini) and shows the weighted verdict + trade plan. One Groq key (KEYS button) gives both the Groq (GPT-OSS) and the Qwen vote. Groq's free plan allows few requests, so the scanner only asks about markets close to an automatic paper trade, at most 70 times a day per model, and the rest is kept for ASK. Retired model names can be changed under KEYS.
- **Market timings**: the bot knows every asset's session (crypto 24/7, forex 24/5, US cash 09:30–16:00 ET, NSE 09:15–15:30 IST, CME futures with the daily break) — it only analyzes/places trades on **OPEN** markets, skips closed ones (logged in the activity feed), and shows OPEN/CLOSED badges + a Market Timings panel.
- **Bot Activity panel**: a live narration of everything the bot does — price tick cycles, council runs, news scrapes, patterns seen, signals found, trades placed/closed, Chronos live-lessons, closed-market skips — with running counters.
- **8 strategy engines**: TrendFollowing, MeanReversion, Breakout, MACDCross, VWAPPullback, ABCD_Projection, **OrderFlow** (volume-weighted delta, absorption, wick rejection, imbalance flips) and **MathModel** (linear-regression channel + z-scores, variance-ratio regime test, momentum z-score, Fibonacci confluence).
- **Reference docs**: `GET /api/reference` describes every indicator (what it is, how it's scored, details) and every strategy engine.
- **Signals become tickets**: a setup above the confidence threshold appears in the signal deck. **PREPARE** opens an order ticket with size, price range, stop, target and risk check. Nothing is placed until you approve that ticket. With auto-trade on, confirmed setups that pass every rule are traded on paper.
- **Trade management**: stop and target at entry, part of the position taken at about 1R and 2R, stop moved to the entry after the first part, then an ATR trailing stop. Cash markets are closed before the bell. When a valid A-B-C-D projection agrees, the **D level is used as the target**.
- **Trade journal**: every closed trade is written to `data_store/trade_journal.json` and shown in the dashboard's journal table — outcome (WIN/LOSS), entry & exit price, TP, SL, PnL, R-multiple, hold time, **why it closed** (TP hit / SL hit / breakeven stop / manual) and **why it was entered** (member votes + reasons at entry). Click any row to expand the full story.
- **Live pattern recognition** (`patterns.py`) — a dedicated council member scans every asset's live chart for **triple+ candlestick sequences + ~25 chart patterns**:
  - *Candlestick (triple+ bar sequences only — singles/doubles removed as noise)*: Morning/Evening Star (+ Doji Star variants), Three White Soldiers, Three Black Crows, Upside/Downside Tasuki Gap, Side-by-Side White Lines, Rising/Falling Three Methods.
  - *Chart*: Double & Triple Top/Bottom, Head & Shoulders + Inverse, Rising/Falling Wedge, Ascending/Descending/Symmetrical Triangle, Bullish/Bearish Flag & Pennant, Rectangles, Cup & Handle, Rounding Bottom, Broadening Formation, Diamond Top/Bottom.
  - Each hit carries direction, strength (−100..+100), recency, and a note; the aggregate becomes the **PATTERNS vote** in the council, the detected list is shown in the dashboard, and every detected structure is described to the online AIs in their prompts.
- **Strategies tracked live** on every asset: Trend Following (EMA stack + ADX), Mean Reversion (RSI + Bollinger), Momentum Breakout (Donchian + volume), MACD Cross, VWAP Pullback, and the **A-B-C → D price projection**:
  - swing detector finds pivots A (start swing), B (major swing), C (pullback);
  - projects `D = (B × C) ÷ A` as a reaction/target level (Gann/Fibonacci style);
  - the level alone is *not* an automatic signal — it votes toward D as a magnet while price travels, goes neutral ("wait & watch") when price reaches D, and the council + confirmation decide the trade.
- **Chronos auto-training** (3 layers):
  1. Boots with a built-in knowledge base (market structure, indicators, strategies incl. A-B-C-D, risk management, market movement causes) encoded as model priors and injected into every LLM prompt.
  2. Trains on real historical candles of the watchlist at first start, across timeframes and horizons.
  3. Every council forecast is marked right or wrong six candles later. A **challenger** model learns from them; the voting **champion** changes only when you promote a challenger that did clearly better on 300 or more forecasts.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `GET /` | dashboard |
| `GET /api/market` | live quotes, all assets |
| `POST /api/analyze/{symbol}` | full AI-council analysis |
| `GET /api/news` | scraped headlines + high-impact economic calendar |
| `GET /api/signals` | every trade setup scanned from the live market  |
| `POST /api/place/{symbol}` | prepare an order ticket for a signal (it does not trade) |
| `POST /api/v2/orders/{id}/approve` | approve a ticket by its fingerprint |
| `/api/v2/...` | the trading desk tabs |
| `GET /api/journal` | closed-trade journal: entry/TP/SL/exit, why it closed, stats |
| `GET /api/activity` | live feed of what the bot is doing + counters + market hours |
| `GET /api/reference` | detailed description of every indicator & strategy engine |
| `GET /api/status` | balance, equity, positions, Chronos stats |
| `POST /api/settings` | auto_trade / min_confidence / risk_pct |
| `GET /mt5/commands` | the MT5 bridge collects approved orders (own token) |
| `POST /webhook/tradingview` | TradingView alerts create setups (secret needed) |

Every endpoint except the webhook and the sign-in page needs a session or the local API token.

## Notes

- MT5 and TradingView are optional and off until you set them up:
  [instructions](docs/CHRONOS_RISK_AND_EXECUTION.md). The MT5 bridge has not been compiled or tested yet; use a demo account.
- When no feed answers, charts show a clearly labelled **SIMULATED** price. It can never create a signal, train a model or fill an order.
- Ideas for the scanner, exits and Monte Carlo come from the [day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) project (MIT). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
