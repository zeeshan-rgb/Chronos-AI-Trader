# India beside the international markets (N4)

Status (2026-12-24): **built and tested**. Information only.

There is no separate trading section for India. The buttons All markets / India /
International in Market Scanner, Trade Candidates, Entry Monitor and Exit Planner choose what
those screens show. They do not change what Chronos trades: that is still the tick list on the
Terminal. Order Approval always shows every waiting order.

## The report (`chronos_trader/india.py`)

For a setup on an NSE share or index it reads four things from Yahoo's daily prices: NIFTY 50,
the share's sector index, India VIX and the share itself.

- **Rising**: the price is above its 20-day average, and that average is above the one of five
  days earlier. **Falling** is the reverse. Anything else has no clear direction.
- **Against**: NIFTY 50 moves against the trade, or moved 1% or more against it on the day, or
  has no direction while the sector is against it.
- **Agrees**: NIFTY 50 moves with the trade and the sector is not against it.
- **Mixed**: everything else, also when the sector has no prices yet. **Unknown**: no recent
  NIFTY 50 prices.

These limits were chosen by hand and are **not tested against results**. No vote, score, risk
rule or order reads the report. A test checks that a setup keeps the same score and plan whatever
it says. NSE's own figures are not used here (`NSE_USAGE_RESTRICTIONS.md`). `INDIA_REPORT=false`
in `.env` switches it off.

## A change in the paper run

Added: TMPV and TMCV (instead of TATAMOTORS), BHARTIARTL, LT, ITC, HINDUNILVR, KOTAKBANK,
AXISBANK, MARUTI, SUNPHARMA, BAJFINANCE, NTPC, TITAN, TATASTEEL. They started with the
restart on 2026-12-24 at 18:45 IST. The limits stay the same (6 open positions, 2 shares in the same
direction), so an Indian trade can take the place of another one. Judge the run by market.

These companies were chosen because they are large **today**. Past results on them look better
than they would have been (survivorship bias), so a study on this list must say so.

## Not built

- The AI council does not get this report. That would change its votes, so it waits for the end
  of the paper run and for proof that the report is right more often than not.

All tests on 2026-12-24: 374 in 17 groups, all pass, 14 of them for this report.
