"""
What one unit of each asset is: currency, step sizes, margin and costs.

The cost figures are cautious retail assumptions, not quotes from a broker.
Costs are in basis points (1 bp = 0.01 % of price).
"""
import math
import time
from dataclasses import dataclass

from .. import config, feeds

ACCOUNT_CCY = "USD"

# type: (quantity step, margin rate, spread bp, commission bp per side, slippage bp per fill)
_TYPE = {
    "crypto":  (0.000001, 1.00, 2.0, 10.0, 2.0),
    "forex":   (1000.0, 1 / 30, 1.0, 0.3, 0.5),
    "stock":   (1.0, 1.00, 2.0, 0.5, 2.0),
    "fund":    (1.0, 1.00, 1.5, 0.5, 1.5),
    "index":   (0.01, 0.05, 2.0, 0.0, 1.5),
    "futures": (0.1, 0.10, 3.0, 0.5, 2.0),
}
_QUOTE = {"NIFTY50": "INR", "BANKNIFTY": "INR", "DAX": "EUR", "FTSE": "GBP",
          "N225": "JPY"}
_BY_USD = {"EUR", "GBP", "AUD", "NZD"}        # quoted as XXXUSD
_BY_CCY = {"JPY", "CHF", "CAD", "INR"}        # quoted as USDXXX


@dataclass(frozen=True)
class Spec:
    symbol: str
    asset_type: str
    base: str
    quote: str
    qty_step: float
    margin_rate: float
    spread_bp: float
    commission_bp: float
    slippage_bp: float

    def round_qty(self, qty):
        n = math.floor(qty / self.qty_step + 1e-9)
        return round(n * self.qty_step, 8)

    def fill_price(self, price, is_buy):
        """What a market order really gets: half the spread plus slippage,
        always against you."""
        adj = (self.spread_bp / 2 + self.slippage_bp) / 1e4
        return price * (1 + adj if is_buy else 1 - adj)

    def commission(self, price, qty):
        return price * qty * self.commission_bp / 1e4

    @property
    def round_trip_bp(self):
        return self.spread_bp + 2 * self.slippage_bp + 2 * self.commission_bp


def spec_for(asset):
    sym, typ = asset["symbol"], asset["type"]
    step, margin, spread, comm, slip = _TYPE.get(typ, _TYPE["stock"])
    base, quote = sym, "USD"
    if typ == "forex":
        base, quote = sym[:3], sym[3:6]
    elif (asset.get("yahoo") or "").endswith(".NS"):
        quote, comm = "INR", 3.0
    elif sym in _QUOTE:
        quote = _QUOTE[sym]
    return Spec(sym, typ, base, quote, step, margin, spread, comm, slip)


def asset_of(symbol):
    return next((a for a in config.WATCHLIST if a["symbol"] == symbol), None)


def fx_to_account(ccy, now=None):
    """Account-currency value of 1 unit of `ccy`, or None when no real rate is
    available. A rate may be up to four days old (weekends, holidays)."""
    if ccy == ACCOUNT_CCY:
        return 1.0
    pair = f"{ccy}USD" if ccy in _BY_USD else f"USD{ccy}" if ccy in _BY_CCY else None
    asset = asset_of(pair) if pair else None
    if not asset:
        return None
    candles, source = feeds.get_candles(asset, "1h", 60)
    now = time.time() if now is None else now
    if source == "SIMULATED" or not candles or now - candles[-1]["t"] > 4 * 86400:
        return None
    px = candles[-1]["c"]
    if not px or px <= 0:
        return None
    return px if ccy in _BY_USD else 1.0 / px
