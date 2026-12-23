# NSE integration: proposed design

Status (2026-12-24): the connection `nse.py` (N1) and the Indian Markets screen (N2) are
**built and off by default**. Routes: `/api/v2/india`, `/india/watch`, `/india/stock/{symbol}`.

## Data flow

```mermaid
flowchart LR
  subgraph Trading["Trading path (unchanged)"]
    Y[Yahoo and crypto exchanges] --> F[feeds.py] --> M[core/marketdata.py]
    M --> S[Scanner and council] --> R[Risk rules] --> G[Gateway] --> P[Paper / MT5 demo]
    M --> L[Learning and studies]
  end
  subgraph View["View-only path (new)"]
    N[NSE MCP servers] --> C[nse.py: check, label, memory only] --> A["/api/v2/india"] --> U[Indian Markets screen]
  end
```

There is no arrow between the two paths. `tests/test_nse.py` fails if any module except
the API imports `nse.py`, and `marketdata.build` refuses candles labelled `nse`.

## New module: `chronos_trader/nse.py`

- Speaks the MCP protocol with `requests`, which Chronos already has. No new package.
- Uses NSE's two public addresses. No key, and nothing taken from Claude's connector.
- Calls only a fixed list of read tools. The history server also offers `force_gc`, which
  clears NSE's own cache; Chronos must never call it.
- Asks only when a screen does. The same question goes to NSE at most once a minute for
  live figures and once an hour for end-of-day figures. At most 64 answers are kept, in
  memory only.
- `NSE_VIEW=false` by default: no request is made.
- After three failures in a row it stays quiet for five minutes. The number of answers and
  failures goes to `data_health.py`, never the figures.

## Every record carries

| Field | Example |
|---|---|
| provider | `nse.live`, `nse.eod` |
| instrument, exchange | `RELIANCE`, `NSE` |
| timestamp | NSE's own time for the figure |
| data_type | `quote`, `index`, `breadth`, `daily`, `comparison`, `corporate_actions` |
| freshness | `delayed 1-3 min`, `closing`, `old`, `unknown` |
| validation | `ok`, or what is wrong |

Freshness must use `nseTimestamp`, not `updatedAt`. NSE's server refreshes all night, so
`updatedAt` looks new while the prices are hours old.

## Checks

- Unknown symbol, missing field, repeated date, price of zero or less, high below low.
- A move of more than 20% in a day is marked "possible split or bonus" and kept out of the
  movers list. Real case, 23 December: Bosch is shown at **-94%** and, at the same time, at
  a new 52-week high in NSE's market summary, which does not adjust the earlier price. It
  had a 5-for-1 split and a 3:1 bonus that day. NSE's own quote says **+19.56%**.
- Breadth always names its group of stocks. For 23 December the two servers say 1,425 up
  of 2,651 and 1,926 up of 3,765. Both can be right, for different groups.

## Indian Markets screen

Indices, sectors, breadth, movers, most traded, 52-week highs and lows, watchlist, stock
against NIFTY 50, corporate actions, source status and last-updated time. It carries a
line saying the data is delayed, for information, and not used by Chronos for trades.
