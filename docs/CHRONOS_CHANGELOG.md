# Chronos changelog

Newest first. Commits are on `main` at
https://github.com/zeeshan-rgb/Chronos-AI-Trader.

## 2026-12-23

- New file `docs/HOW_TO_TRADE.html`, a step-by-step guide: automatic and own trades,
  questions before approving, what makes a profit, and when to think about real money.
- Strategy Analytics counts each timeframe separately and shows progress towards 30
  trades. Before, 5-minute and 1h trades were added together: of 14 closed trades
  only 5 belong to the 1h run. The "getting worse" check also looks at one timeframe.
  Closed trades now store their timeframe; for older ones it is read from the order.
- Evolution Phase E8: new screens Research Lab (saved studies), Portfolio
  Intelligence (moved out of the Risk Dashboard) and System Health (memory, disk,
  background jobs, crashes). Every screen says what kind of data it shows and how
  old it is. `core/health.py`, `GET /api/v2/system`, `GET /api/v2/research`. Low
  memory rings one alert a day. No trade rule changed.
- Fix: Chronos crashed three times (02:40, 02:45, 02:53) when the PC ran out of
  memory. Scoring about 300 headlines at once took 400 MB more and kept 310 MB of
  it; 16 at a time need about 40 MB. Old prices are now removed from memory after ten
  minutes (they stayed until Chronos stopped, over 1 MB per market and timeframe), and
  the maths libraries use 2 threads. `run_tests.py` runs five groups at a time.
- System Health shows how long the PC slept since Chronos started, and does not take
  jobs that slept with it for stuck ones.
- Paper run: from about 02:46 to 02:54 open paper trades were not followed, because
  a restart loaded unfinished code. Count this gap when judging the run.
- Evolution Phase E6: `core/decline.py` checks whether council members'
  forecasts or a setup's closed trades are getting worse, once an hour, and rings
  a "learning" alert at most once a week for the same thing. A promotion can be
  undone (`POST /api/v2/intelligence/rollback`, button on the AI Council screen);
  the replaced model is kept and keeps forecasting without a vote, so the two can
  be compared. The screen also shows when the model's inputs look different from
  before. Warnings only: no setup is switched off and no trade rule changed.
- Fix: forecasts made in the same hours were counted as separate evidence. The
  "getting worse" mark and the promotion rule now count them as one block, so
  both need more hours of data than before.
- Evolution Phase E5: `stories.py` joins repeated headlines, drops old articles
  and pages that are not news, and matches stories to markets. Its score is a new
  watch-only council member (`news_v2`). `events.py` adds India's rate, inflation
  and GDP dates (`INDIA_EVENTS=report`) and links events to markets. New News &
  Events screen, `GET /api/v2/news`.
- **Fix that can change trades:** the news rule looked only at the first 10 big
  events of the week, so in a busy week later ones did not stop new trades. It now
  checks all of them. From the first start with this version, the paper and MT5
  runs may skip trades they would have taken before.
- Fix: the economic calendar is asked for once an hour instead of every few
  minutes, waits when the site refuses, and is kept across restarts.
- Evolution Phase E4: `core/skeptic.py` lists reasons against each trade with
  fixed rules, shown on the order ticket and the new Skeptic screen
  (`GET /api/v2/skeptic`). Every council member's vote is also stored as
  evidence in one format. It only reports (`SKEPTIC=report`); `veto` would stop
  automatic trades. An optional AI comment (`SKEPTIC_AI`) is off and cannot
  refuse. `research import` copies saved studies into the main database.
- Evolution Phase E3: `core/portfolio.py` measures how alike markets move from
  daily prices, shows exposure by currency, type and group, and stress-tests the
  open trades (Risk Dashboard, `GET /api/v2/portfolio`). The new "similar
  trades" rule only reports (`SIMILAR_TRADES=report`); it blocks nothing until
  it is set to `block`.
- Evolution Phase E2: `data_health.py` reports repeated, missing, damaged and
  late candles and keeps a health record per price source (success, speed, last
  error; daily totals for 7 days). New Data Health screen and
  `GET /api/v2/data_health`. Price sources now sit behind one `Provider`
  interface in `feeds.py`, in the same order as before. Studies record the
  quality of their candles. Reports only: no trade rule changed.

## 2026-12-22

- Evolution Phase E1: `core/research.py` (repeatable studies, experiment
  records, overfitting checks, look-ahead check); Sharpe, Sortino, Calmar and
  daily results in the Time Machine; database schema 2 (`experiments` table);
  the backup before a schema upgrade is now safe while Chronos is running.
  How live trades are chosen did not change. First repeatable study (39 markets,
  1h): identical on repeat, no setup passed.
- Evolution Phase 0: `CHRONOS_EVOLUTION_AUDIT.md`, evolution roadmap,
  integration register and this changelog. No code changed.
- `b76c6f5` Guide: how to run the MT5 demo.
- `4ffc348` MT5 bridge waits for the first price of a newly added pair; tested
  on a MetaQuotes demo account (CADCHF order filled, stop and target set,
  position matched).
- `87f30e6` Auto-trade uses only setups on the current Bot TF.
- `857052b` Forecaster fixed (chronos-forecasting 2.x) and made watch-only;
  Bot TF survives restarts.
- `2f0fb23` MT5 demo preparation: Send to choice in the Exit Planner;
  positions matched by MT5 position number.
- `6cbc33a` Restart after a crash, with a crash log.
- `5da5f8a` Trades whose costs exceed 10% of the risk are skipped; the
  39-market study recorded.
- `2b31988` Guide covers every screen; trades under 10 cents are skipped.

## 2026-12-21

- Chronos 2.0: security fixes, shared contracts, scanner, entry, exits, Time
  Machine, risk, sizing, gateway, alerts, council scoring, desk dashboard.
  See `CHRONOS_IMPLEMENTATION_ROADMAP.md` and `CHRONOS_TEST_REPORT.md`.
