import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Both can be pointed elsewhere (the tests do), so a test run never touches
# the real data or credentials.
DATA_DIR = Path(os.getenv("CHRONOS_DATA_DIR") or ROOT / "data_store")
DATA_DIR.mkdir(parents=True, exist_ok=True)
ENV_FILE = Path(os.getenv("CHRONOS_ENV_FILE") or ROOT / ".env")


def _load_env():
    env_file = ENV_FILE
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip())


_load_env()


def _flag(name, default):
    return os.getenv(name, "true" if default else "false").strip().lower() \
        in ("1", "true", "yes", "on")


def _num(name, default, lo, hi):
    """A bounded number from the environment; a bad value falls back."""
    try:
        v = float(os.getenv(name, "") or default)
    except ValueError:
        v = default
    return min(hi, max(lo, v)) if v == v else default


# ------------------------------------------------------------------ #
# SAFETY SWITCHES. Read once, here, from the environment only. No API
# endpoint, dashboard control or AI model can change the first two.
# ------------------------------------------------------------------ #
PAPER_TRADING = _flag("PAPER_TRADING", True)
LIVE_TRADING_ENABLED = _flag("LIVE_TRADING_ENABLED", False)
MT5_ENABLED = _flag("MT5_ENABLED", False)     # allow orders to the MT5 bridge


def live_allowed():
    """Real money needs BOTH switches turned on purpose."""
    return LIVE_TRADING_ENABLED and not PAPER_TRADING


# Risk limits, percent of capital unless noted. Hard ceilings are in code.
RISK_LIMITS = {
    "max_risk_per_trade_pct": _num("MAX_RISK_PER_TRADE_PCT", 1.0, 0.01, 5.0),
    "max_daily_loss_pct": _num("MAX_DAILY_LOSS_PCT", 3.0, 0.1, 20.0),
    "max_weekly_loss_pct": _num("MAX_WEEKLY_LOSS_PCT", 6.0, 0.1, 40.0),
    "max_open_risk_pct": _num("MAX_OPEN_RISK_PCT", 5.0, 0.1, 30.0),
    "max_open_positions": int(_num("MAX_OPEN_POSITIONS", 6, 1, 50)),
    "max_correlated": int(_num("MAX_CORRELATED_POSITIONS", 2, 1, 20)),
    # used only with SIMILAR_TRADES=block: 1.0 means two markets move as one
    "max_similarity": _num("MAX_SIMILARITY", 0.70, 0.30, 0.99),
    "max_notional_x": _num("MAX_NOTIONAL_X", 2.0, 0.1, 30.0),
    # one trade may not use up the money that the others need
    "max_position_pct": _num("MAX_POSITION_PCT", 33.0, 1.0, 3000.0),
    "max_cost_pct_of_risk": _num("MAX_COST_PCT_OF_RISK", 10.0, 0.1, 1000.0),
    "min_position_value": _num("MIN_POSITION_VALUE", 0.10, 0.0, 1e6),
    "min_reward_risk": _num("MIN_REWARD_RISK", 1.2, 0.1, 10.0),
    "max_consecutive_losses": int(_num("MAX_CONSECUTIVE_LOSSES", 5, 1, 50)),
    "news_blackout_min": _num("NEWS_BLACKOUT_MIN", 15, 0, 240),
}

# Trades that repeat a bet already open (core/portfolio.py):
#   report = write down what would be blocked, change nothing (default)
#   block  = refuse them        off = do not look
SIMILAR_TRADES = os.getenv("SIMILAR_TRADES", "report").strip().lower()
if SIMILAR_TRADES not in ("off", "report", "block"):
    SIMILAR_TRADES = "report"

# The target of a PAPER trade (core/timemachine.py, compare_targets):
#   report = the Time Machine writes down which target it would pick (default)
#   auto   = it sets that target        fixed = do not look
# The stop, the size and every risk rule stay as they are in all three.
TARGETS = os.getenv("TARGETS", "report").strip().lower()
if TARGETS not in ("fixed", "report", "auto"):
    TARGETS = "report"

# The skeptic (core/skeptic.py) lists reasons against each trade:
#   report = write them down, change nothing (default)
#   veto   = also stop AUTOMATIC trades it refuses        off = do not look
SKEPTIC = os.getenv("SKEPTIC", "report").strip().lower()
if SKEPTIC not in ("off", "report", "veto"):
    SKEPTIC = "report"
SKEPTIC_AI = _flag("SKEPTIC_AI", False)      # adds an AI comment; it cannot refuse

# India's rate decisions, inflation and GDP dates (events.py):
#   report = show them, stop nothing (default)
#   block  = the "news" rule also stops new trades around them        off = ignore
INDIA_EVENTS = os.getenv("INDIA_EVENTS", "report").strip().lower()
if INDIA_EVENTS not in ("off", "report", "block"):
    INDIA_EVENTS = "report"

# NSE India figures on screen (nse.py). To look at only: NSE's terms do not allow
# them in paper trading, studies or learning, so no trading code can read them.
NSE_VIEW = _flag("NSE_VIEW", False)
# How NIFTY, the sector and India VIX are doing, beside setups on Indian stocks (india.py).
# From Yahoo, information only: no vote, score or risk rule reads it.
INDIA_REPORT = _flag("INDIA_REPORT", True)

# Order book recorder (micro/recorder.py). MICRO_RECORD writes files in a program of its
# own and touches no trade. MICRO_LIVE runs it inside Chronos instead, and then the scanner
# makes "order_flow" setups from it: that changes trading, so keep it off during a test run.
MICRO_RECORD = _flag("MICRO_RECORD", False)
MICRO_LIVE = _flag("MICRO_LIVE", False)
MICRO_SYMBOLS = [s.strip().upper() for s in
                 os.getenv("MICRO_SYMBOLS", "BTCUSDT,ETHUSDT").split(",") if s.strip()]
MICRO_MAX_GB = 20.0             # recording stops here; nothing is deleted

# Network. Localhost unless a remote setup is configured on purpose.
HOST = os.getenv("CHRONOS_HOST", "127.0.0.1")
PORT = int(_num("CHRONOS_PORT", 8000, 1, 65535))
ALLOWED_HOSTS = [h.strip().lower() for h in
                 os.getenv("CHRONOS_ALLOWED_HOSTS", "").split(",") if h.strip()]

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

MT5_LOGIN = os.getenv("MT5_LOGIN", "")
MT5_PASSWORD = os.getenv("MT5_PASSWORD", "")
MT5_SERVER = os.getenv("MT5_SERVER", "")

PAPER_START_BALANCE = float(os.getenv("PAPER_START_BALANCE", "10000"))
RISK_PER_TRADE_PCT = float(os.getenv("RISK_PER_TRADE_PCT", "1.0"))
MIN_CONFIDENCE_TO_TRADE = float(os.getenv("MIN_CONFIDENCE_TO_TRADE", "35"))
AUTO_TRADE = _flag("AUTO_TRADE", False)      # pretend money only, ever
# Where automatic trades go (core/mt5_auto.py):
#   paper = the paper account inside Chronos (default)
#   mt5   = your MT5 DEMO account. A real account is always refused.
AUTO_ACCOUNT = os.getenv("AUTO_ACCOUNT", "paper").strip().lower()
if AUTO_ACCOUNT not in ("paper", "mt5"):
    AUTO_ACCOUNT = "paper"
# TRADE_CAPITAL: the amount of money you actually want to trade with
# (e.g. 1000). 0 = use the full account balance.
TRADE_CAPITAL = float(os.getenv("TRADE_CAPITAL", "0"))

# PERF_MODE: eco | balanced | max
#   eco      = laptop-friendly: slow loops, low CPU, low heat (default)
#   balanced = moderate scanning speed
#   max      = fastest scanning, high CPU (desktops / good cooling only)
PERF_MODE = os.getenv("PERF_MODE", "eco").lower()

PERF = {
    "eco":      {"price_sleep": 12, "council_sleep": 8,  "news_every": 600,
                 "cache_ttl": 15, "learn_sleep": 60, "torch_threads": 1},
    "balanced": {"price_sleep": 6,  "council_sleep": 4,  "news_every": 300,
                 "cache_ttl": 8,  "learn_sleep": 30, "torch_threads": 2},
    "max":      {"price_sleep": 4,  "council_sleep": 2,  "news_every": 240,
                 "cache_ttl": 4,  "learn_sleep": 20, "torch_threads": 0},
}.get(PERF_MODE, None) or {"price_sleep": 12, "council_sleep": 8,
                           "news_every": 600, "cache_ttl": 15,
                           "learn_sleep": 60, "torch_threads": 1}
SCAN_INTERVAL_SEC = int(os.getenv("SCAN_INTERVAL_SEC", "20"))
SIGNAL_TTL_SEC = int(os.getenv("SIGNAL_TTL_SEC", "900"))                   # signal freshness


# ------------------------------------------------------------------ #
# FULL watchlist - every major forex pair, top crypto, major US +
# Indian stocks, global indices, futures and funds.
# type: crypto | stock | forex | index | futures | fund
# ------------------------------------------------------------------ #

def _fx(base, quote):
    s = f"{base}{quote}"
    return {"symbol": s, "name": f"{base}/{quote}", "type": "forex",
            "yahoo": f"{s}=X", "stooq": s.lower()}


def _cx(sym, name):
    return {"symbol": f"{sym}USDT", "name": name, "type": "crypto",
            "yahoo": f"{sym}-USD"}


def _us(sym, name):
    return {"symbol": sym, "name": name, "type": "stock", "yahoo": sym,
            "stooq": f"{sym.lower()}.us"}


def _ns(sym, name):
    return {"symbol": sym, "name": f"{name} (NSE)", "type": "stock",
            "yahoo": f"{sym}.NS"}


WATCHLIST = [
    # ---- CRYPTO (top assets, 24/7) ----
    _cx("BTC", "Bitcoin"), _cx("ETH", "Ethereum"), _cx("SOL", "Solana"),
    _cx("BNB", "BNB"), _cx("XRP", "XRP"), _cx("ADA", "Cardano"),
    _cx("DOGE", "Dogecoin"), _cx("AVAX", "Avalanche"), _cx("DOT", "Polkadot"),
    _cx("LINK", "Chainlink"), _cx("LTC", "Litecoin"), _cx("TRX", "Tron"),

    # ---- FOREX: all 28 major/cross pairs (7 majors x each other) ----
    _fx("EUR", "USD"), _fx("GBP", "USD"), _fx("USD", "JPY"), _fx("USD", "CHF"),
    _fx("USD", "CAD"), _fx("AUD", "USD"), _fx("NZD", "USD"),
    _fx("EUR", "GBP"), _fx("EUR", "JPY"), _fx("EUR", "CHF"), _fx("EUR", "CAD"),
    _fx("EUR", "AUD"), _fx("EUR", "NZD"),
    _fx("GBP", "JPY"), _fx("GBP", "CHF"), _fx("GBP", "CAD"), _fx("GBP", "AUD"),
    _fx("GBP", "NZD"),
    _fx("AUD", "JPY"), _fx("AUD", "CHF"), _fx("AUD", "CAD"), _fx("AUD", "NZD"),
    _fx("NZD", "JPY"), _fx("NZD", "CHF"), _fx("NZD", "CAD"),
    _fx("CAD", "JPY"), _fx("CAD", "CHF"), _fx("CHF", "JPY"),
    # exotics with INR
    _fx("USD", "INR"), _fx("EUR", "INR"), _fx("GBP", "INR"),

    # ---- US STOCKS (mega caps + movers) ----
    _us("AAPL", "Apple"), _us("MSFT", "Microsoft"), _us("GOOGL", "Alphabet"),
    _us("AMZN", "Amazon"), _us("NVDA", "NVIDIA"), _us("META", "Meta"),
    _us("TSLA", "Tesla"), _us("AMD", "AMD"), _us("NFLX", "Netflix"),
    _us("INTC", "Intel"), _us("BA", "Boeing"), _us("JPM", "JPMorgan"),
    _us("V", "Visa"), _us("DIS", "Disney"), _us("KO", "Coca-Cola"),
    _us("PLTR", "Palantir"), _us("COIN", "Coinbase"), _us("UBER", "Uber"),

    # ---- INDIAN STOCKS (NSE) ----
    _ns("RELIANCE", "Reliance"), _ns("TCS", "TCS"), _ns("HDFCBANK", "HDFC Bank"),
    _ns("INFY", "Infosys"), _ns("ICICIBANK", "ICICI Bank"), _ns("SBIN", "SBI"),
    _ns("ADANIENT", "Adani Ent."),
    # Tata Motors split in two; its old symbol TATAMOTORS has no prices any more
    _ns("TMPV", "Tata Motors Cars"), _ns("TMCV", "Tata Motors Trucks"),
    _ns("BHARTIARTL", "Bharti Airtel"), _ns("LT", "Larsen & Toubro"), _ns("ITC", "ITC"),
    _ns("HINDUNILVR", "Hindustan Unilever"), _ns("KOTAKBANK", "Kotak Bank"),
    _ns("AXISBANK", "Axis Bank"), _ns("MARUTI", "Maruti Suzuki"),
    _ns("SUNPHARMA", "Sun Pharma"), _ns("BAJFINANCE", "Bajaj Finance"), _ns("NTPC", "NTPC"),
    _ns("TITAN", "Titan"), _ns("TATASTEEL", "Tata Steel"),

    # ---- INDICES ----
    {"symbol": "SPX",     "name": "S&P 500",     "type": "index", "yahoo": "^GSPC", "stooq": "^spx"},
    {"symbol": "NDX",     "name": "Nasdaq 100",  "type": "index", "yahoo": "^NDX"},
    {"symbol": "DJI",     "name": "Dow Jones",   "type": "index", "yahoo": "^DJI", "stooq": "^dji"},
    {"symbol": "NIFTY50", "name": "Nifty 50",    "type": "index", "yahoo": "^NSEI"},
    {"symbol": "BANKNIFTY","name": "Bank Nifty", "type": "index", "yahoo": "^NSEBANK"},
    {"symbol": "DAX",     "name": "DAX 40",      "type": "index", "yahoo": "^GDAXI", "stooq": "^dax"},
    {"symbol": "FTSE",    "name": "FTSE 100",    "type": "index", "yahoo": "^FTSE", "stooq": "^ftm"},
    {"symbol": "N225",    "name": "Nikkei 225",  "type": "index", "yahoo": "^N225", "stooq": "^nkx"},

    # ---- FUTURES / COMMODITIES ----
    {"symbol": "XAUUSD",  "name": "Gold",        "type": "futures", "yahoo": "GC=F", "stooq": "xauusd"},
    {"symbol": "XAGUSD",  "name": "Silver",      "type": "futures", "yahoo": "SI=F", "stooq": "xagusd"},
    {"symbol": "CL=F",    "name": "Crude Oil",   "type": "futures", "yahoo": "CL=F"},
    {"symbol": "NG=F",    "name": "Natural Gas", "type": "futures", "yahoo": "NG=F"},

    # ---- FUNDS / ETFs ----
    {"symbol": "SPY", "name": "SPY ETF", "type": "fund", "yahoo": "SPY", "stooq": "spy.us"},
    {"symbol": "QQQ", "name": "QQQ ETF", "type": "fund", "yahoo": "QQQ", "stooq": "qqq.us"},
    {"symbol": "GLD", "name": "GLD Gold ETF", "type": "fund", "yahoo": "GLD", "stooq": "gld.us"},
]
