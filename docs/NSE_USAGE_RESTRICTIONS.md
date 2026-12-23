# NSE data: what Chronos may and may not do with it

Read on 2026-12-24 from NSE's own pages. This is a careful reading, not legal advice.
NSE can change its terms without notice, so read them again before each new use.

## What NSE says

From the [NSE MCP page](https://www.nseindia.in/nse-mcp):

- Third-party applications and AI systems may use the MCP servers, for information
  and not for commercial purposes. The page mentions developers building apps and
  dashboards. No account or key is needed.
- The data is not meant for real-time trading, investment advice or commercial products.
- Access gives no permission to commercially exploit the data or to train or fine-tune
  AI systems, models or algorithms with it.
- NSE's Terms of Use also apply.

From the [Terms of Use](https://www.nseindia.in/static/nse-terms-of-use) (updated 2026-12-15):

- The data must not be used for gaming, **virtual trading or simulation**, "under any
  circumstances whatsoever".
- It must not be stored, copied or displayed elsewhere without written permission.
- Systematic or automated collection from the website or mobile app is banned.

## Where the two pages pull apart

The Terms are written for the website and mobile app. They ban display and automated
collection, while the MCP page invites apps and dashboards. Chronos follows the MCP page
for showing data and the stricter Terms for everything else. Only NSE can settle this:
written permission would be needed for any use marked "No" below.

## Rules for Chronos

| Use of NSE MCP data | Allowed? | Why |
|---|---|---|
| Show it on this computer, to its user, when the screen is open | Yes | Information use through the MCP |
| Keep it in memory for a short time | Yes, our reading | Needed to avoid asking NSE again and again |
| Save it to disk, the database or Git | No | Storage needs written permission |
| Background collection while nobody is looking | No | Systematic collection |
| Paper trading, including prices, stops and results | **No** | Virtual trading is banned |
| Time Machine, backtests, Research Lab | **No** | Simulation is banned |
| Council votes, scanner setups, risk checks | **No** | They decide paper trades |
| Training the ML brain, member weights, similar trades | **No** | Training is banned |
| Live or demo orders | **No** | Not meant for trading |
| Showing it to other people or selling it | **No** | Redistribution and commercial use |

## Other sources

- **Yahoo Finance** stays the source for everything Chronos does today. Its terms were
  not reviewed in this audit.
- **Upstox** is the best candidate for a properly permitted feed. Its usage policy, as
  read on 2026-12-24, allows a person's own analysis, local storage and paper trading,
  for private use only, and says no separate exchange licence is needed for that. It
  forbids redistribution. It needs an Upstox account.
- **Zerodha Kite Connect** has historical candles for Rs 500 a month, needs an account and
  a new login every day. Its data-use terms were not read.
- **Angel One SmartAPI** could not be checked: its pages did not load.
- **NSE Data & Analytics** sells licences. Its Non-Display Policy covers automated trading
  calculations. Only search extracts of that policy were seen, not the document.
