# Chronos: third-party integration and licence register

Checked 2026-12-22. "Used" means code or a model runs inside Chronos.
Repositories used only as references are listed so the decision is recorded.

## Used

| Component | Licence | How it is used | Notice |
| --- | --- | --- | --- |
| Jakeschincariol/day-trader-skill | MIT | Trading rules adapted into `core/` (scanner, entry, exits, Time Machine, sizing, risk, ticket fingerprint). No code copied wholesale. | `THIRD_PARTY_NOTICES.md` |
| amazon/chronos-bolt-small via `chronos-forecasting` | Apache-2.0 | Optional forecaster member, watch-only | `requirements-ai.txt` |
| ProsusAI/finbert via `transformers` | Apache-2.0 (library); model card licence applies | Optional news sentiment | `requirements-ai.txt` |
| torch (CPU), transformers | BSD-style, Apache-2.0 | Run the two optional models | `requirements-ai.txt` |
| FastAPI, uvicorn, pydantic, requests, numpy, pandas, tzdata | MIT / BSD / Apache-2.0 | Core app | `requirements.txt` |
| lightweight-charts 4.1.3 (CDN, pinned with integrity hash) | Apache-2.0 | Charts in the dashboard | `webui/index.html` |
| MetaTrader 5 (MetaQuotes) | Proprietary, installed by the user | Demo account through `mt5_bridge/ChronosBridge.mq5` | not bundled |

Data sources (terms of use apply, free tiers, not redistributed): Binance,
Binance.Vision, OKX, Kraken, Coinbase, Yahoo Finance, Stooq, Alpha Vantage,
ForexFactory calendar, NSE India MCP servers (view only, off by default, see
`NSE_USAGE_RESTRICTIONS.md`), the RSS feeds listed in `news.py`, Groq and Gemini APIs.

## Evaluated, not adopted

| Repository | Licence | Decision | Reason |
| --- | --- | --- | --- |
| microsoft/qlib | MIT | Ideas only | Needs its own data layer and a compiled build; too heavy beside the live app. Factor IC and the experiment-recorder pattern are worth copying as ideas in E1. |
| AI4Finance-Foundation/FinRL | MIT | Not now | Reinforcement learning needs more data and compute than this PC and the current evidence justify. |
| polakowo/vectorbt | Apache-2.0 with Commons Clause | Do not add | The clause restricts selling or hosting a product built on it; adds numba. Vectorised grids can be written with numpy. |

Adding any package requires: licence checked, maintenance checked, memory
cost measured on this PC, tests passing, and a row added here.
