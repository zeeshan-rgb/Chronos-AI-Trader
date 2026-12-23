# Chronos 2.0: test report (2026-12-21)

## Automated tests

`python run_tests.py`: **172 tests, all pass**, in under a minute. They use a
temporary data folder and fake markets, and block the `requests` library that
all feeds use.

| Group | Tests | Covers |
| --- | --- | --- |
| `test_security` | 23 | Every endpoint needs a session, foreign sites and hosts, settings limits, hidden keys, kill switch, webhook |
| `test_market` | 31 | Market hours, bad data, scanner, entry confirmation, automatic paper trading, council signals |
| `test_simulation` | 22 | Exits, metrics, replay without future data, Monte Carlo with a seed, walk-forward, backtest |
| `test_orders` | 54 | Size, each risk rule on its own, fingerprints, approval, double sending, paper broker, restart, MT5 side of Chronos |
| `test_llm` | 12 | Groq, Qwen and Gemini requests, request limits, retired models, bad replies (imitation answers) |
| `test_earnings` | 8 | Earnings dates: which days are blocked, one request a day, refusals, hidden key |
| `test_learning` | 22 | Forecast marking, promotion rules, alerts, database upgrade, dashboard endpoints |

Before the work there was one test, a self-check in `micro/`.

## Checked in the running app

Real prices from Binance and Yahoo, scratch data folder, about 15 minutes:

- All 14 new tabs and the original dashboard opened without script errors, also
  at phone width for one tab.
- A SELL on XRPUSDT was prepared, refused with a wrong fingerprint, approved,
  filled once, refused a second time, kept through a restart, closed while
  trading was halted, and written to the journal (-$9.18, of which $8.35 costs).
- Automatic paper trading opened 3 positions and blocked the others on exposure,
  reward to risk and size.
- The Streamlit app loads without errors.
- A copy of the existing `data_store` opens without changes to its balance.

## Found and fixed while testing

| Problem | Fix |
| --- | --- |
| Closing right after opening could fail | It now fetches a price |
| Checking 60 setups one by one took longer than a candle | Six markets load at once; a full pass took about 40 s |
| Stopping Chronos in the middle of a fill left the order "submitting" | Repaired at startup, never sent again |
| A 5-minute setup could never be simulated (too little history asked for) | It asks for four weeks |
| Filled price missing in the Execution Monitor | Shown |
| An alert for every weak setup | Only from score 80, or once confirmed |

## Not tested

- **The MT5 bridge program was not compiled or run.** There is no MT5 account.
- TradingView alerts from TradingView itself. Only imitation messages.
- Earnings dates with your own Alpha Vantage key. The format was checked with
  their public demo key.
- Gemini votes with a real key: none is set. Groq and Qwen were asked one real
  question on BTCUSDT and both voted; their accuracy is not known yet.
- Forecast marking on live data: the first marks come after 30 minutes.
- Live partial exits, trailing stops and session closes. Automated tests only.
- Long running time, and remote access through a tunnel.
- Real money. It stays off.

## Verdict

Ready for paper trading. Not ready for real money: the bridge is untested, the
paper record is a handful of trades, and no study shows an edge after costs.

## Evolution baseline (2026-12-22, commit `b76c6f5`)

Run before any evolution change, each group in its own process.

| Group | Tests | Result |
| --- | --- | --- |
| earnings | 8 | pass |
| learning | 24 | pass |
| llm | 12 | pass |
| market | 32 | pass |
| orders | 58 | pass |
| security | 25 | pass |
| simulation | 22 | pass |
| **Total** | **181** | **all pass** |

Checked by hand the same day: an MT5 demo order (CADCHF) filled with its stop
and target, and Chronos matched the position.

## Evolution Phase E1 (2026-12-22)

196 tests, all pass: the 181 above plus 15 in `tests/test_research.py`
(ratios by hand, Holm by hand, best of 40 random setups is not called an edge,
exact repeat from saved candles, changed candles noticed, database upgrade with
backup, look-ahead on 12 setups, a peeking setup is caught).

One older test changed: the backup test expected the file name for schema 1. It
now follows the current schema and also checks the data inside the backup.

The first 39-market study on real data (1h, 19,465 trades) was repeated from its
saved candles with identical results. No setup passed; see `CHRONOS_TIME_MACHINE.md`.

## Evolution Phase E2 (2026-12-23)

215 tests, all pass: the 196 above plus 19 in `tests/test_data.py` (repeated,
missing, damaged, out-of-order and late candles; closed markets, an early close
and a holiday are not holes; source order unchanged; failures written down
without addresses; the record survives a restart; a hole does not change the
trade check).

Checked on live prices the same day: 8 markets on 1h and 5m. The only certain
holes were two 1h Apple candles that Yahoo did not send (5 and 27 November).
Currencies showed 6 "maybe missing" candles each on 1h.

## Evolution Phase E3 (2026-12-23)

234 tests, all pass: the 215 above plus 19 in `tests/test_portfolio.py`
(similarity with known answers, gold and a gold fund blocked across types when
switched on, the old rule still applies, report mode leaves the ticket and order
unchanged, block mode checks again at sending, exposure and stress by hand).

Checked on real daily prices with a copy of the open paper trades: SELL EURCHF
and SELL GBPCHF were 77% alike; no other pair was above 26%.

## Evolution Phase E4 (2026-12-23)

`python run_tests.py`: **249 tests, all pass**. New group `test_skeptic` (15):
each reason on its own, three weak reasons object, report mode changes nothing,
a veto stops an automatic trade but not a manual one, a risk BLOCK stays a BLOCK
in every mode, a broken skeptic, the AI comment failing or answering nonsense,
one evidence format for every council member, the comparison of results, and
importing saved studies.

Checked in a separate copy with a snapshot of the real database and live Bitcoin
prices: two paper tickets were made and the ticket and Skeptic screens viewed, with no
browser errors. The open trades were removed in that copy to get past the limit
of 6.

Not tested: the AI comment with the real Groq service, and whether the skeptic's
objections predict losses. That needs 30 closed trades of each kind.

## Evolution Phase E5 (2026-12-23)

`python run_tests.py`: **270 tests, all pass**. New group `test_news` (21): the
same event becomes one story and look-alikes stay apart, old and empty pages, which
market a headline is about, events by time and currency, all events of a week,
India's dates in each mode, the calendar's hourly limit, refusals and restart, and
that `news_v2` does not change the council's verdict.

Checked on 304 real headlines: 52 were older than two days (Moneycontrol's feed
sends articles more than two years old), 26 were not news, 22 were repeats, 204
stories remained. Yahoo's news feed answers 404, CoinDesk refused (429), Koyfin
sent nothing. ForexFactory refused twice, then answered with 51 events. The screen
was viewed in a separate copy without browser errors.

Not tested: whether `news_v2` predicts better than `news`, and a real week with
more than 10 big events (this one has 4; the fix is tested with invented events).

## Evolution Phase E6 (2026-12-23)

`python run_tests.py`: **285 tests in 13 groups**. In the full run,
`test_portfolio` (1 test) and `test_research` failed while the PC was short of
memory and busy with other programs. Both passed unchanged when run again apart
from the rest, so every test has passed, but not all in one run.
New group `test_decline` (15): a real decline is found, improvement and no change
rarely raise an alarm (200 random histories each), forecasts made together count
once, each setup warning, a rollback restores exactly what voted before, two
promotions are undone in order, a damaged backup changes nothing, forecasts from
the same hours cannot allow a promotion, an alert rings once a week.

Checked on a copy of the real history: 488 marked forecasts, but from too few
separate hours, so drift says "too early" for every member. Each of the six
setups has 1 to 3 closed trades and says "too few". No alert rang. Both screens
were viewed in the copy without new browser errors; the undo section was shown with
a pretend promotion.

Not tested: a real promotion or rollback, and whether the warnings come early
enough to be useful.

## Evolution Phase E8 (2026-12-23)

`python run_tests.py`: **308 tests in 14 groups, all pass in one run**, five groups
at a time. New group `test_health` (21): memory, disk and source levels, unmeasured
values shown as unknown, stuck jobs, PC sleep not taken for a stuck job, crash log
without private details, one low-memory alert a day, study list and repeats, study
files outside the data folder are not read, news scoring in small groups, the new
routes need a login, every screen says what it shows and is in the guide.

Checked: the three new screens on the live app, no browser errors. News scores with
the real FinBERT model differ by at most 0.000001 between groups of 16 and of 48.
Bolt forecasts (175) and TLS setup (120 rounds) did not make memory grow.

Memory: each job was repeated by itself. Council (709 rounds), price loading,
simulations, database checks, 142 Yahoo requests and news reading all stayed flat.
FinBERT with 300 headlines at once rose by 400 MB and kept 310 MB; with 16 at a time
it rose by about 40 MB and gave it back. The live app, still without the price
cache fix, went from 1,249 to 1,491 MB in its first awake hour, then to 1,533 MB in
the next half hour. Not shown yet: that this explains all of the earlier 3.4 GB, and
that memory stays level over a full day awake with the cache fix. The price cache
explains only about 35 of those 284 MB (28 markets); the rest is not explained.
