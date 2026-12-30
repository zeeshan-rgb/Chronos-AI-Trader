# Chronos 2.0: risk and execution

## Safe defaults

```
PAPER_TRADING=true
LIVE_TRADING_ENABLED=false
AUTO_TRADE=false
AUTO_ACCOUNT=paper      # or mt5: automatic trades on the MT5 DEMO account, never a real one
MT5_ENABLED=false
```

These are the values when `.env` says nothing. No screen or endpoint can change
the first two. Real money needs both `LIVE_TRADING_ENABLED=true` and
`PAPER_TRADING=false`, plus `EnableLive=true` inside MT5. **It has not been
tested. Leave it off.**

## From ticket to order

1. A setup must be confirmed on a completed candle.
2. The ticket fixes side, quantity, price range, stop, target and exit plan. It
   lasts 3 minutes. A price more than 0.35R away from the setup is refused.
3. The risk check runs. A blocked ticket cannot be approved.
4. You approve the ticket's fingerprint. Any change to the order gives another
   fingerprint, and the approval is refused.
5. At sending, price, data, news and every risk rule are checked again.
6. The order is sent once. A second click or a race cannot send it twice.
7. The fill and every later exit are stored.

The council and the setup score are not inputs of the risk check.

## Limits

| `.env` name | Default | Blocks when |
| --- | --- | --- |
| `MAX_RISK_PER_TRADE_PCT` | 1 | the loss at the stop, costs included, is higher |
| `MAX_DAILY_LOSS_PCT` | 3 | today's loss plus this trade's risk would pass it |
| `MAX_WEEKLY_LOSS_PCT` | 6 | the same for the week |
| `MAX_OPEN_RISK_PCT` | 5 | all stops together would lose more |
| `MAX_NOTIONAL_X` | 2 | total position value is above 2 times capital |
| `MAX_POSITION_PCT` | 33 | one trade is worth more than this share of capital |
| `MAX_COST_PCT_OF_RISK` | 10 | spread, slippage and fees are more than this share of the risk to the stop |
| `MIN_POSITION_VALUE` | 0.10 | the trade is worth less than this, in account money |
| `MAX_OPEN_POSITIONS` | 6 | that many are open |
| `MAX_CORRELATED_POSITIONS` | 2 | that many share a direction or a currency bet |
| `MAX_SIMILARITY` | 0.70 | only with `SIMILAR_TRADES=block`: the trade is this much alike with an open one |
| `MIN_REWARD_RISK` | 1.2 | the target is too close for the stop |
| `MAX_CONSECUTIVE_LOSSES` | 5 | that many losses in a row, until you reset it |
| `NEWS_BLACKOUT_MIN` | 15 | high-impact news for this currency is that near |

With a free Alpha Vantage key (KEYS button), new trades in a US stock are also
blocked on its earnings day and on the trading day before.

It also blocks on: closed market, stale or simulated data, one position per
symbol already open, not enough margin, a pause after a loss, no exchange rate,
and the kill switch.

A stop does not guarantee its price. Prices can jump past it.

**Halt trading** cancels waiting orders, turns auto-trade off and blocks new
orders, also after a restart. Open positions are still managed, and closing
always works.

## Automatic paper trading

Takes setups that become confirmed while it is on, score 60 or more, if the
council does not disagree and no big news is near. Same ticket, same risk
check. It can never use MT5.

## MT5 (demo account)

1. Open a **demo** account with a broker, in **USD**, and log in inside MT5.
   Chronos never needs that password.
2. In `.env` set `MT5_ENABLED=true` and restart Chronos.
3. MT5: Tools > Options > Expert Advisors > allow WebRequest for
   `http://127.0.0.1:8000`.
4. Open `mt5_bridge/ChronosBridge.mq5` in MetaEditor, compile it, attach it to
   one chart.
5. Paste the token from `data_store\bridge_token.txt` into `BridgeToken`.
6. The Execution Monitor shows "Ready, demo account".

Known limits:

- **The bridge program has not been compiled or run by the tests.** Only
  Chronos's side of the conversation is tested. Watch the first demo orders.
- MT5 positions leave only through the broker's stop or target, or your click on
  Close. Partial exits and trailing exist only on paper.
- Broker symbol names can differ; edit `MapSymbol` in the file.
- If a broker rewrites a position's comment, Chronos still finds the position by
  its MT5 position number.
- To send an order to MT5, choose **Send to: MT5 demo** in the Exit Planner.
- `LotCap` (0.10) limits every order. Shares trade in whole lots, so share orders
  are refused while it is 0.10; use currency pairs for the demo.
- A pair that MT5 is not showing yet is added, and the bridge waits up to 5 s
  for its first price. "no fresh price" names the times it saw.
- After changing the bridge file, compile it and restart MT5: a running chart
  keeps the old copy.
- An order without an answer becomes "unknown" with an alert. Check MT5 before
  you try again.

## TradingView

Webhooks need a paid TradingView plan, and TradingView must be able to reach
your computer over HTTPS on port 443, so a secure tunnel is needed.

1. Set `TV_WEBHOOK_SECRET` (16 characters or more). Without it the webhook is off.
2. Set `CHRONOS_ALLOWED_HOSTS` to your tunnel's host name.
3. Alert address: `https://your-host/webhook/tradingview`. Message:

```json
{"secret":"YOUR SECRET","id":"{{timenow}}-{{ticker}}","time":"{{timenow}}",
 "symbol":"BTCUSDT","side":"BUY","interval":"5m","price":{{close}}}
```

An alert creates a setup. It never places an order, not even with auto on.

## Access

- The server listens on this computer only. A browser here is signed in
  automatically; other programs send `Authorization: Bearer <api token>`.
- Changing requests from other websites are refused, and so are unknown host
  names.
- With `CHRONOS_ALLOWED_HOSTS` set, everyone signs in with the token from
  `data_store\api_token.txt`. Use HTTPS. Never open the port straight to the
  internet.

## Similar trades and the portfolio view (`core/portfolio.py`)

`SIMILAR_TRADES` in `.env`:

- `report` (default): after a ticket is made, Chronos writes down whether the
  trade would have been refused. The ticket and the order do not change.
- `block`: the risk check gets one more rule, "similar trades", when the ticket is
  made and again when it is sent. The older correlation rule still applies, so
  this can only be stricter. A market without enough daily prices (60 shared
  days) counts as alike.
- `off`: new trades are not looked at.

How alike two markets are is the correlation of their daily moves over about one
year. A sale of something that moves the opposite way counts as the same bet.
Markets that close at different hours look a little less alike than they are.

The stress test uses fixed example moves and a replay of the last year. Neither
is a forecast. Both ignore stops, and changes in exchange rates of the profit
itself are left out.

## Targets from the Time Machine (`core/timemachine.py`, `compare_targets`)

When a setup is confirmed, the Time Machine plays the trade out 2,000 times on
futures built from that market's past candles, once for each target (the usual
one and 1.25R to 5R). Everything else is the same: stop, partial exits, trailing
stop, costs. It picks the highest average, but the usual target stays unless
another one is better by more than two standard errors.

`TARGETS` in `.env`:

- `report` (default): writes the choice down and shows it. No trade changes.
- `auto`: sets that target on paper trades, automatic ones included.
- `fixed`: does not look.

In every setting the stop, the position size and the risk rules are the same. A
stop or target you type yourself always wins. A trade that is refused because its
usual target is too close stays refused. MT5 orders keep the usual target: MT5 has
no partial exits here, so the simulation does not describe them. With too little
history, or if the check fails, the usual target stays. The target of a trade that
is already open is never moved.

The futures do not know why the setup was chosen, so this compares targets; it does
not say whether the trade is good.

## The skeptic (`core/skeptic.py`)

It looks for reasons against a trade when a ticket is made, after the risk check.
One strong reason, or three weak ones, make it object. It never approves
anything, and a risk BLOCK stays a BLOCK.

| Looks at | Strong | Weak |
| --- | --- | --- |
| Trend | trades against it | a reversal setup against it; a very jumpy market |
| Events | | high-impact news within 2 hours; earnings near |
| Costs and reward | | costs above 60% of the limit; less than 1 to win per 1 risked after costs |
| Track record | 10 or more closed trades, clearly losing | 10 or more closed trades, losing on average |
| Saved study | | the setup clearly lost on this timeframe |
| Price data | | late, missing, damaged or conflicting candles |
| Council | expects the opposite, 50 or more sure | expects the opposite, less sure; or split |
| Timing | | price already ran 0.2R; market closes within 3 candles; 3 losses in a row |

These limits were chosen by judgement, not fitted to results. The Skeptic screen
compares trades it objected to with the others, to show whether it helps.

`SKEPTIC` in `.env`:

- `report` (default): writes the reasons down. Nothing is stopped.
- `veto`: also stops automatic trades it objects to. Your own trades are never
  stopped by it. If the skeptic itself fails, an automatic trade is refused.
- `off`: it does not look.

`SKEPTIC_AI=true` asks the Groq model for a comment after the ticket is made. It
uses part of the scanner's daily requests, sends the setup and the reasons found
(no account data), and cannot refuse a trade. If it fails, nothing changes.
Council evidence appears only when the council looked at the same market and
timeframe in the last 30 minutes.

## News and events (`events.py`, `stories.py`)

The "news" rule stops new trades within `NEWS_BLACKOUT_MIN` of a high-impact
ForexFactory event in one of the market's currencies. The calendar is asked for
once an hour and saved, so it survives a restart. If it is missing or more than a
day old, trades are **not** stopped; the News & Events screen and the skeptic say so.

`INDIA_EVENTS` in `.env`: `report` (default) shows India's dates without stopping
trades, `block` adds them to the "news" rule for rupee markets, `off` hides them.
The dates were read on 2026-12-23 from the
[RBI](https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422) and the
[statistics ministry](https://www.mospi.gov.in/uploads/documents/releaseCalender/1796812454321-ARC%202026-27%20updated%20till%20November%202026.pdf).
Both can change them. The list ends on 12 March 2027 and the screen warns 30 days
before. Inflation is published at 4:00 PM India time; the RBI (10:00 AM) and GDP
(4:00 PM) times are the usual ones, not stated in the calendars.

Major US events (Fed, inflation, jobs) also count as able to move every other
market. That is shown and given to the skeptic, and never blocks.

The new news score uses only stories from the last 48 hours about that market.
More publishers and newer stories count more. It is written down as `news_v2` in
AI Council Intelligence beside `news`, does not vote, and has no record yet.
