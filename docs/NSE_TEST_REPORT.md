# NSE integration: checks

## Done on 2026-12-24, before any code

| Check | Result |
|---|---|
| Both servers answer a plain Python request, no key | Passed: 25 and 18 tools; first reply 4.1 s and 0.8 s, then about 0.7 s |
| Latest quotes through Claude: RELIANCE, TCS, NIFTY 50, 21 sector indices | Passed, closing figures of 23 December |
| History through Claude: RELIANCE and NIFTY 50, one month | Passed, 21 days each |
| Corporate actions, RELIANCE | Passed, including the 1:1 bonus of 2024-10-28 |
| RELIANCE daily candles, Yahoo against NSE | Identical on all 20 days both had |
| Quotes while the market is open | **Not done**: the market was closed |
| Request limits | **Unknown**: none published, not probed |

The Python check asked for the list of tools only, not for market data.

## Step N1, 2026-12-24

`tests/test_nse.py`, 23 tests, no network. They cover: off means no request; only listed
tools; answers reused, limited and asked again; server down, malformed and event-stream
answers; the pause after failures; unknown and odd symbols; repeated and unusable days;
old, delayed and closing figures; the Bosch split; breadth that does not add up; nothing
written to disk; and no trading module importing NSE data.

Tried on the real servers with a scratch data folder: sector indices, quotes (RELIANCE,
M&M, BOSCHLTD), an unknown symbol, market overview, one month of stock history, one year of
index history, corporate actions and a stock against NIFTY 50. All were correct or refused
as intended. 10 answers, 0 failures, typically 1.2 to 1.4 seconds.

## Still to do

- With the market open: delayed figures.
- The NSE holiday lists for 2028 and later, which must be added each December.

## All tests, 2026-12-24

336 tests in 15 groups. In the full run 335 passed and one skeptic test failed: the
computer slept for 13 minutes in the middle of it, so its prices went stale. That group
then passed three times in a row. The full run was not repeated.

## Step N2 and the memory fix, 2026-12-24

**341 tests in 15 groups, all pass in one run.** `test_nse` now has 27: the screen when it is
off, one missing part, watchlist and stock lookup, and the API using NSE only for this screen.

The screen was opened in a separate copy with real NSE data: all sections filled, no browser
errors. TATAMOTORS is unknown to NSE and says so. BOSCHLTD shows +19.56% with its split and
bonus, and the unadjusted chart carries a warning.

Memory, measured in a separate process: scoring 16 headlines in a new thread each time rose
from 1,370 to 1,547 MB in 16 threads before the fix, and stayed at 1,285 to 1,286 MB after.
Forecasts in new threads rose by about 1 MB each before, and stayed level after, with the same
forecast values. Not measured yet: the live app over several hours with the fix.

## Step N3 and faster screens, 2026-12-24

**345 tests in 15 groups, all pass in one run** (2 min 48 s). New: the holiday lists (16 and 10
weekdays), a holiday counts as closed, a changed history row is still found, reading does
not wait for a writer.

Middle of 5 requests, on a copy of the real database, in ms. The PC was busier in the second
run (screens that were not changed took up to 4 times longer), so the gains are not exact.

| Screen data | Before | After |
| --- | --- | --- |
| Trade Candidates | 631 | 31 |
| Overview, asked every 5 s | 273 | 67 |
| System Health | 132 | 71 |
| Orders | 139 | 104 |

The live app after the memory fix: 1,159 MB at 01:41 and 1,180 MB at 02:16, about 0.6 MB a
minute instead of 5. Too short to say whether it stops growing.
