# Chronos changelog

Newest first. Commits are on `main` at
https://github.com/zeeshan-rgb/Chronos-AI-Trader.

## 2027-01-02

- A close that the broker refuses (a shut market has no prices) is asked again once a minute
  after three quick tries, not every three seconds, and an alert says so once.

## 2026-12-31

- Shorter menu: the everyday screens are shown, and the other 14 are under "More". Nothing was
  removed, and links to every screen still work.
- The CHART button in the market list opens the chart. It only looked like a button; only the
  market's name could be clicked.
- With `AUTO_ACCOUNT=mt5` the Terminal's small journal and the marks on the charts show the
  finished MT5 trades, not the old paper ones.

## 2026-12-30

- Automatic trades can go to the MT5 demo account: `AUTO_ACCOUNT=mt5` in `.env` (default
  `paper`). Same setups, checks, risk rules and sizes as on paper (sized for $10,000, not for
  the whole demo account). `core/mt5_auto.py` follows them with the paper exit rules on the
  broker's price: partial closes, a tighter stop, early exits. A real account is refused by
  Chronos, twice, and by the bridge. Markets the broker does not offer are skipped. Orders
  you approve yourself are sent and left alone as before.
- With `AUTO_ACCOUNT=mt5` the screens follow that account too: the top bar, risk limits,
  position sizing, strategy results, journal, portfolio and profit. The paper account
  is switched off then: every new paper order is refused, and it is shown only until its last
  trade closes. Its records stay in the database.
- A broker's market with the same name but another product (INFY in New York, DAX as a fund)
  is never traded automatically.
- ChronosBridge 2.20 (needed for the above): reports the broker's markets and prices, closes
  a part, only ever tightens a stop, and finds a trade whose comment the broker rewrote.
  Orders that are not currencies are now capped by value (`ValueCap`, 5,000) instead of
  0.10 lots, which was too small for shares.

- Portfolio Performance shows the current price of every open trade, next to its entry. MT5
  reports a trade's profit but not its price, so that price is worked out from the profit.

- Much less processor use. Every price download read the whole list of trusted certificates
  from disk again; `chronos_trader/net.py` reads it once. A download takes about 21 ms of
  processor time instead of 592 ms (20 markets), and is checked as strictly as before. The
  price and setup rounds keep a minimum pace (a minute in eco mode, and 40 seconds), so
  the price sources are not asked more often. Prices, setups, stops and orders are the same.

- Portfolio Performance also shows the MT5 demo account: equity, profit, open positions with
  stop and target, and finished trades. It stands below the paper account and is never added
  to it. When MT5 does not answer, the screen says so.

## 2026-12-28

- Studies can use 2h, 3h and 12h candles, besides 4h. Bot TF does not offer them, and the
  running paper test stays on 1d. 2h and 3h lost after costs and 12h was about break-even:
  see CHRONOS_TIME_MACHINE.md.

## 2026-12-26

- Bot TF 1 week and 1 month, also on the charts. Setups come from finished weeks or
  months, open trades are followed on hourly candles, and an order needs an open market
  with a fresh hourly price. The running paper test stays on 1d. 1w broke even in the
  study and 1mo could not be tested: see CHRONOS_TIME_MACHINE.md.

## 2026-12-25

- Bot TF 1d. Setups come from completed daily candles, one per trading date. Open trades are
  followed on hourly candles, so a stop inside a day is seen when it happens. Shares are kept
  overnight, a setup lives for four trading days, and it is confirmed only while its market is
  open. Markets without a holiday list (all but US, India and crypto) also need a fresh hourly
  price. Financing costs of trades held overnight are not counted in the paper results.
- `python -m chronos_trader.fresh_start --interval 1d` starts the paper test over. Old results
  move, whole, to `data_store/archive/`; nothing is deleted. Used on 2026-12-25: the 1h run
  ended with 19 closed paper trades, a balance of $10,009.06 and 5 open trades at +$27.37.
  The new test starts at $10,000 on 1d, with automatic targets from its first trade.

- Targets from the Time Machine: for each confirmed setup it plays the trade out 2,000 times
  per target and picks the best one, or keeps the usual target when none is clearly better.
  `TARGETS=report` (default) only shows it, `auto` sets it on paper trades, `fixed` switches
  it off. The stop, size and risk rules do not change, and open trades are not touched.
  Replayed on past 1h trades it made almost no difference: see CHRONOS_TIME_MACHINE.md.
  Switched on (`auto`) in the running paper test on 2026-12-25 at 16:46 IST, after 10 closed
  1h trades: a change of method partway through, to keep in mind when judging the 30.

- Profit & Loss screen: total profit made, total loss and the result, for today, this week,
  this month and all time, and by market. Paper and MT5 demo money are separate and never
  added together. Finished trades without a known result are counted and named, not guessed.
  Report only: it does not change trades (`core/money.py`, `/api/v2/money`).

## 2026-12-24

- MT5 results: the profit or loss of a finished MT5 trade was only in the audit history and
  on no screen. It is now kept with the order and shown in Execution Monitor, with the total,
  and named in the alert. It stays out of the paper results. Bridge 2.10 also reports trades
  that were open over a weekend, the exit price and why the trade closed; before, a trade opened
  in one week and closed in the next had no result.

- N4: India beside the international markets, in the same screens. Market Scanner, Trade
  Candidates, Entry Monitor and Exit Planner have All markets / India / International
  buttons. Setups on Indian shares show whether NIFTY 50 and their sector agree, with India
  VIX, from Yahoo's daily prices. Information only; it is saved with each new setup so it
  can be checked against results later (`CHRONOS_INDIA.md`).
- **A change in the paper run:** 12 more NSE shares, and Tata Motors as TMPV and TMCV, because
  its old symbol has no prices since the company split. 97 markets instead of 84.

- E7, recording: the order book recorder works for the first time. Its web address was
  wrong, so Binance refused every connection; the futures address had moved; and missed
  updates went unnoticed. It now joins updates by their numbers, starts again after a
  hole, compresses finished hours and stops at 20 GB. `MICRO_RECORD=true` makes `run.py`
  start it as a program of its own, shown in System Health. Before, that setting ran it
  inside Chronos, where it would also have made trade setups; that is now `MICRO_LIVE`.

- NSE holidays for 2026 and 2027 (`market_hours.py`), from NSE's website and circular
  NSE/CMTR/78111. Indian markets now count as closed on a holiday, instead of open with
  stale prices that were refused. This applies to paper trading too.
- Faster screens. Looking something up no longer locks the database (`Store.read`);
  Trade Candidates makes 2 lookups instead of 121; the history check is done in full once a minute
  and continued in between, instead of in full twice every 5 seconds; the terminal gets
  only the two analysis values it shows; charts nobody can see are not reloaded.

- Memory growth fixed (`hf_models.py`). torch keeps memory for every thread that ran a
  model, and each council check could start a new news thread that ran FinBERT: about
  11 MB each time, 5 MB a minute. Both models now run in one lasting thread. A headline
  already scored is not scored again, which also saves about 30 seconds of work per
  news refresh.
- New Indian Markets screen with NSE India figures (`nse.py`, `/api/v2/india`): indices,
  sectors, breadth, movers, 52-week marks, and one stock with its history, splits and
  comparison with NIFTY 50. Off until `NSE_VIEW=true`. For viewing only: NSE's terms ban
  virtual trading with its data, so tests stop trading code from using it. Five `NSE_*`
  documents.
- Studies can use 4h and 1d candles (`core/research.py`, `core/timemachine.py`):
  trades held for days, judged in blocks of weeks, several markets at a time with
  `--workers`. Live trading cannot use them and 1h results are unchanged. Result:
  none of 21 setups passed; 4h lost 0.04R a trade, 1d broke even.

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
- `d0a4178` Guide: how to run the MT5 demo.
- `f3138a6` MT5 bridge waits for the first price of a newly added pair; tested
  on a MetaQuotes demo account (CADCHF order filled, stop and target set,
  position matched).
- `0a0a2a4` Auto-trade uses only setups on the current Bot TF.
- `7160361` Forecaster fixed (chronos-forecasting 2.x) and made watch-only;
  Bot TF survives restarts.
- `108b36d` MT5 demo preparation: Send to choice in the Exit Planner;
  positions matched by MT5 position number.
- `90ad42c` Restart after a crash, with a crash log.
- `a8ef7ec` Trades whose costs exceed 10% of the risk are skipped; the
  39-market study recorded.
- `b8290b7` Guide covers every screen; trades under 10 cents are skipped.

## 2026-12-21

- Chronos 2.0: security fixes, shared contracts, scanner, entry, exits, Time
  Machine, risk, sizing, gateway, alerts, council scoring, desk dashboard.
  See `CHRONOS_IMPLEMENTATION_ROADMAP.md` and `CHRONOS_TEST_REPORT.md`.
