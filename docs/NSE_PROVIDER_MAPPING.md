# Which source serves what

Checked 2026-12-24.

## Sources in Chronos today

All prices go through `feeds.PROVIDERS`, tried in order. `data_health.py` records
failures, speed and candle quality for each.

| Source | Serves | Used for |
|---|---|---|
| Binance, Binance.Vision, OKX, Kraken, Coinbase | Crypto | Everything |
| Yahoo Finance | All other markets, India included | Everything |
| Stooq | Daily candles for some markets | Fallback |
| SIMULATED | Any market when all sources fail | Screen only, never traded or learned from |
| MetaTrader 5 | Demo account | Demo order checks |
| ForexFactory, Alpha Vantage, RSS, official India dates | Events, earnings, news | Risk rules and context |

## Yahoo compared with NSE MCP for India

| | Yahoo | NSE MCP |
|---|---|---|
| 1-hour and shorter candles | Yes | **No** |
| Daily candles | Up to 10 years used in studies | 5 years, 3 months per request |
| Split and bonus adjustment | Not checked here | None: old prices are raw |
| Delay | Not measured | 1 to 3 minutes, says NSE |
| Whole-market breadth, movers | No | Yes, about 2,650 main stocks |
| Sector indices | 7 of 7 tried work | 21 |
| Corporate actions | Not used by Chronos | Yes |
| Index volume | Daily yes, hourly always 0 | Daily, with a gap on 2026-12-03 |
| May be used for paper trading | Terms not reviewed | **No** |

NSE MCP cannot replace Yahoo: Chronos trades on 1-hour candles, and NSE has none.

## Measured

- RELIANCE daily candles, 25 November to 22 December: open, high, low, close and volume
  identical in both sources on all 20 days.
- NIFTY 50 close on 23 December: 25,526.00 in both.
- Yahoo is late with daily closes. After midnight on 24 December the 23 December close was
  missing for RELIANCE, and the 22 and 23 December closes for NIFTY 50. Chronos leaves
  such days out.
- `TATAMOTORS.NS` no longer exists on Yahoo (HTTP 404). `TMPV.NS` and `TMCV.NS` work.

## Proposed

| Feature | Source |
|---|---|
| Scanner, council, risk, paper trades, studies, learning | Yahoo, unchanged |
| Indian Markets screen: indices, breadth, movers, 52-week, corporate actions | NSE MCP, view only |
| Charts of 1 hour and shorter | Yahoo, unchanged |
| Indian candles that may be used for paper trading | Upstox, later, if the user opens an account |

Two sources are never blended. A panel shows one source and names it. If NSE fails, the
panel says so and does not fill in Yahoo numbers.
