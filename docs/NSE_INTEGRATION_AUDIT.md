# NSE integration audit (Phase 1 and 2)

2026-12-24, written before any code. Steps N1, N2 and N3 were built later that day. See also
[usage restrictions](NSE_USAGE_RESTRICTIONS.md), [provider mapping](NSE_PROVIDER_MAPPING.md),
[design](NSE_DATA_ARCHITECTURE.md) and [checks](NSE_TEST_REPORT.md).

## Result

1. **Chronos can connect to NSE's servers itself.** They are public and need no key. A plain
   Python request from this computer worked.
2. **NSE's terms ban the data from virtual trading and simulation.** So it cannot feed paper
   trades, the council, the scanner, studies or learning.
3. **It can be a view-only Indian Markets screen.**
4. **It could not replace Yahoo anyway:** it has no 1-hour candles.

## What Chronos already has for India

| Area | Today |
|---|---|
| Markets | 8 stocks, NIFTY 50, BANK NIFTY and three rupee currency pairs (`config.py`) |
| Prices | Yahoo through `feeds.py` |
| Scanner and council | Already cover these markets, with the same rules as all others |
| Costs | Rupee pricing and conversion in `core/instruments.py` |
| Hours | 09:15 to 15:30 India time in `market_hours.py`, **no holiday list** |
| Events and news | Official India dates (`events.py`, report only); Indian news feeds |
| Storage | SQLite for candidates, orders and results; candles are cached in memory and saved to disk only by studies |
| Execution | Risk rules, then approval, then paper or MT5 demo. Live trading is off |

## Problems found

| Problem | Effect | Proposed fix |
|---|---|---|
| Tata Motors was split up; its Yahoo symbol is gone | Chronos has no real price for it, shows simulated data and does not trade it | Replace the symbol after the paper run, since it adds a market |
| No NSE holiday list | On 25 December (Christmas) Chronos treats NSE as open. The stale-price check is what stops trades | Done in N3, for 2026 and 2027 |
| Yahoo's Indian daily closes arrive late | Daily correlation uses slightly older prices | Accept; noted |

## The requested phases against NSE's terms

| Phase | Verdict |
|---|---|
| 3 Multi-provider engine | NSE goes in a separate view-only module, not into `feeds.PROVIDERS` |
| 4 Indian market module | Yes, all 12 items, view only |
| 5 AI Council | Not with NSE data: council votes decide paper trades. Possible with Yahoo or Upstox |
| 6 Scanner | Not with NSE data, same reason. Indian stocks are already scanned with Yahoo |
| 7 Dashboard | Yes |
| 8 Safety | Met by keeping the two paths apart |
| 9 Testing | Yes, plus a test that the trading code cannot reach NSE data |

## Risks

- NSE changes its terms, or blocks or changes the servers: the screen is off by default
  and nothing else depends on it.
- No request limit is published: Chronos stays at one refresh a minute, only while open.
- Unadjusted prices mislead: large moves are flagged.
- Work during the paper run changes the test: N1 and N2 cannot; N4 waits.

## Plan

| Step | Work | Files |
|---|---|---|
| **N1** (done) | NSE client, checks, labels, separation test | new `nse.py`, `tests/test_nse.py`; `config.py`, `README.md` |
| **N2** (done) | Indian Markets screen | `api_v2.py`, `webui/index.html`, `webui/desk.js`, `webui/desk.css` |
| **N3** (done) | NSE holiday list | `market_hours.py`, tests |
| **N4** | Report and symbols built 2026-12-24 at the user's request, council left out (`CHRONOS_INDIA.md`). Plan was: Tata Motors symbol; Indian market context for the council from Yahoo, report only first | `config.py`, `council.py`, `core/scanner.py` |
| **N5** | Optional: Upstox candles, if the user opens an account | `feeds.py`, `config.py` |

Each step is tested, shown and approved before the next.
