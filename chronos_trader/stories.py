"""
Headlines turned into stories.

The feeds repeat each other, mix in pages that are not news, and some serve old
articles. This keeps recent, real headlines, joins the ones about the same
event, and says which markets a story is about.

The score made here is WATCHED, not used: the council writes it down as
"news_v2" beside the old news score, so the two can be compared on real results
before either is changed. Reading headlines is not proof of a price move.
"""
import re
from functools import lru_cache

MAX_AGE = 48 * 3600          # older articles are not news
HALF_LIFE = 12 * 3600        # a story counts half after this long
ALIKE = 0.5                  # share of words two headlines have in common
ALIKE_NUMBER = 0.3           # enough when they also share a telling number

# pages about a share, not reports of something that happened
NOT_NEWS = re.compile(r"\b(share|stock) price\b.*\b(live|today|chart|quote|news)\b"
                      r"|\btranscripts?\b|\bhalf yearly results\b|\bstock price, chart\b", re.I)
SMALL = set("a an and are as at be by for from has have in into is it its of on or that the "
            "this to was were will with after amid over says said why how what".split())
OPPOSITE = [("positive", "negative"), ("above", "below"), ("up", "down"), ("rise", "fall"),
            ("rises", "falls"), ("gains", "losses"), ("higher", "lower"), ("buy", "sell"),
            ("beats", "misses"), ("bullish", "bearish"), ("highs", "lows"), ("high", "low")]
# numbers that are part of a name say nothing about the event
NAMED = re.compile(r"\b(s&p|nifty|nasdaq|russell|dax|ftse|nikkei|kospi)[ -]?\d+|\b\d+-(?:dma|day|week)s?\b",
                   re.I)
# feeds that belong to one publisher do not confirm each other
OWNER = {"NSE-ET Feed": "The Economic Times", "EconomicTimes": "The Economic Times",
         "CNBC Markets": "CNBC", "CNBC Finance": "CNBC", "Bloomberg.com": "Bloomberg",
         "StockAnalysis": "StockAnalysis", "Investing.com": "Investing.com",
         "LiveMint": "Mint", "Livemint": "Mint", "mint": "Mint", "Yahoo Finance": "Yahoo"}

# (words, sign, weight). Sign -1: good news for it is bad for this market.
CCY = {"USD": "dollar|greenback|usd", "EUR": "euro|eur|ecb", "GBP": "pound|sterling|gbp",
       "JPY": "yen|jpy", "CHF": "franc|chf", "CAD": "loonie|cad",
       "AUD": "aussie|aud", "NZD": "kiwi|nzd",
       "INR": "rupee|inr"}
US, INDIA = r"wall street|s&p 500|nasdaq|dow jones|us stocks|u\.s\. stocks", \
    "sensex|nifty|indian (?:stock )?markets?|dalal street"
NAMES = {
    "BTCUSDT": "bitcoin|btc", "ETHUSDT": "ethereum|ether|eth", "SOLUSDT": "solana",
    "BNBUSDT": "bnb|binance coin", "XRPUSDT": "xrp", "ADAUSDT": "cardano",
    "DOGEUSDT": "dogecoin", "AVAXUSDT": "avalanche|avax", "DOTUSDT": "polkadot",
    "LINKUSDT": "chainlink", "LTCUSDT": "litecoin", "TRXUSDT": "tron",
    "GOOGL": "alphabet|google", "META": "meta platforms|facebook|meta's",
    "V": "visa inc|visa's|visa shares", "KO": "coca-cola", "BA": "boeing",
    "DIS": "disney", "JPM": "jpmorgan|jp morgan", "SBIN": "sbi|state bank of india",
    "TMPV": "tata motors|jaguar land rover|jlr|tmpv", "TMCV": "tata motors|tmcv",
    "BHARTIARTL": "airtel", "LT": "larsen (?:&|and) toubro|l&t", "ITC": "itc",
    "HINDUNILVR": "hindustan unilever|hul", "KOTAKBANK": "kotak bank|kotak mahindra bank",
    "AXISBANK": "axis bank", "MARUTI": "maruti", "SUNPHARMA": "sun pharma(?:ceutical)?",
    "BAJFINANCE": "bajaj finance", "NTPC": "ntpc", "TITAN": "titan company|titan shares",
    "TATASTEEL": "tata steel", "ADANIENT": "adani", "HDFCBANK": "hdfc bank",
    "ICICIBANK": "icici bank", "TCS": "tcs|tata consultancy", "INFY": "infosys",
    "RELIANCE": "reliance industries|reliance jio|reliance retail|ril|ambani",
    "UBER": "uber", "AMD": "amd", "INTC": "intel", "COIN": "coinbase",
    "SPX": "s&p 500|wall street|us stocks", "SPY": "s&p 500|wall street|us stocks", "NDX": "nasdaq 100|nasdaq",
    "QQQ": "nasdaq 100|nasdaq", "DJI": "dow jones|the dow", "NIFTY50": "nifty|sensex",
    "BANKNIFTY": "bank nifty|nifty bank|indian banks", "DAX": "dax|german stocks",
    "FTSE": "ftse|uk stocks", "N225": "nikkei|japanese stocks",
    "XAUUSD": "gold|bullion", "GLD": "gold|bullion", "XAGUSD": "silver",
    "CL=F": "crude|oil prices?|oil|brent|wti|opec", "NG=F": "natural gas|natgas"}


OTHER_DOLLARS = [(re.compile(n + " dollar", re.I), c) for n, c in (
    ("canadian", "cad"), ("australian", "aud"), ("new zealand", "nzd"),
    ("hong kong", ""), ("singapore", ""), ("taiwan", ""))]


def _find(words):
    return re.compile(r"(?<![\w&])(?:" + words + r")(?![\w])", re.I)


ANY_CCY = [_find(w) for w in CCY.values()]
_cache = {}


def terms(asset):
    """[(pattern, sign, weight)] of what a headline must mention."""
    sym = asset["symbol"]
    if sym not in _cache:
        kind = asset["type"]
        if kind == "forex":
            t = [(CCY[sym[:3]], 1, 1.0), (CCY[sym[3:6]], -1, 1.0)]
        else:
            t = [(NAMES.get(sym) or re.escape(asset["name"].lower()), 1, 1.0)]
            if kind == "crypto":
                t.append(("crypto|cryptocurrenc(?:y|ies)|digital assets?", 1, 0.4))
            elif kind == "stock":
                t.append((INDIA if (asset.get("yahoo") or "").endswith(".NS") else US, 1, 0.3))
        _cache[sym] = [(_find(w), s, k) for w, s, k in t]
    return _cache[sym]


def about(title, asset):
    """(sign, weight), or None when the headline is not about this market."""
    if asset["type"] == "forex":        # "Canadian dollar" is not the US dollar
        for name, code in OTHER_DOLLARS:
            title = name.sub(code, title)
    hits = [(m.start(), sign, w) for p, sign, w in terms(asset) if (m := p.search(title))]
    if not hits:
        return None
    if asset["type"] == "forex":
        # "Rupee falls against dollar": the first currency is the one that moved,
        # and when it is not in this pair the headline says nothing about it
        first = min(m.start() for p in ANY_CCY if (m := p.search(title)))
        return min(hits)[1:] if min(hits)[0] == first else None
    return max(hits, key=lambda h: h[2])[1:]


# ------------------------------------------------------------- same story?
@lru_cache(maxsize=4000)
def words(title):
    return frozenset(w for w in re.findall(r"[a-z]+|\d+(?:[.,]\d+)*", NAMED.sub(
        lambda m: m[1] or "average", title).lower().replace(",", ""))
            if w not in SMALL and (len(w) > 1 or w.isdigit()))


def _numbers(w):
    return {x for x in w if x[0].isdigit() and not re.fullmatch(r"(19|20)\d\d", x)}


def same(a, b):
    """Are two headlines from DIFFERENT publishers about one event?"""
    x, y = words(a), words(b)
    if not x or not y:
        return False
    if x == y:
        return True
    p, q = _numbers(x), _numbers(y)
    if p and q and not p & q:
        return False
    if any((u in x and v in y and u not in y) or (v in x and u in y and v not in y)
           for u, v in OPPOSITE):
        return False
    j = len(x & y) / len(x | y)
    telling = any(len(n.replace(".", "")) >= 3 for n in p & q)
    return j >= ALIKE or (telling and j >= ALIKE_NUMBER)


def _when(item):
    return item.get("published") or item["ts"]


def usable(item, now):
    """'' when it is recent news, else why it is left out."""
    if NOT_NEWS.search(item["title"]):
        return "not news"
    t = item.get("published")
    if t and now - t > MAX_AGE:
        return "too old"
    if t and t - now > 3600:
        return "date in the future"
    return ""


def group(items, now):
    """(stories, counts). One story per event, newest first."""
    left, out = {"not news": 0, "too old": 0, "date in the future": 0, "repeated": 0}, []
    for it in sorted(items, key=_when):
        why = usable(it, now)
        if why:
            left[why] += 1
            continue
        pub = OWNER.get(it.get("publisher") or it["source"], it.get("publisher") or it["source"])
        for s in out:
            if words(it["title"]) == words(s["title"]) or (
                    pub not in s["publishers"] and same(it["title"], s["title"])):
                left["repeated"] += 1
                if pub not in s["publishers"]:
                    s["publishers"].append(pub)
                s["_all"].append(it["sentiment"])
                break
        else:
            out.append({"title": it["title"], "link": it.get("link", ""), "ts": _when(it),
                        "dated": bool(it.get("published")), "publishers": [pub],
                        "_all": [it["sentiment"]]})
    for s in out:
        a = s.pop("_all")
        s["sentiment"] = round(sum(a) / len(a), 3)
    return out[::-1], {"headlines": len(items), "stories": len(out)} | left


# ------------------------------------------------------------- the score
def score(stories, asset, now):
    """(-100..100 or None, stories about it). None: nothing to say, no guess."""
    num, den, used = 0.0, 0.5, []        # 0.5: one small story is not certainty
    for s in stories:
        hit = about(s["title"], asset)
        if not hit:
            continue
        sign, w = hit
        w *= 0.5 ** (max(0.0, now - s["ts"]) / HALF_LIFE)
        w *= min(2.0, 1 + 0.25 * (len(s["publishers"]) - 1))
        num += w * sign * s["sentiment"]
        den += w
        used.append(s)
    return (round(max(-100.0, min(100.0, 200 * num / den)), 1), used) if used else (None, [])


def markets(title, assets):
    """Markets a headline names directly."""
    return [a["symbol"] for a in assets if (about(title, a) or (0, 0))[1] >= 1.0]
