"""
Credentials vault - one place for every key/ID the bot needs.

Stored in .env (gitignored, stays on YOUR machine only).
The Streamlit Settings page reads/writes through this module.

SECURITY NOTES
- Never put your TradingView (or any) website password into a bot.
  TradingView has NO official trading API: bots cannot place orders into
  TradingView Paper Trading. Use the webhook/alerts bridge, or trade through
  MT5 / a real exchange with API keys (which never reveal your password).
- Exchange API keys should be created WITHOUT withdrawal permission.
"""
import os
import re
import threading

from . import config

ENV_PATH = config.ENV_FILE
MASK = "\u2022"
_lock = threading.Lock()

# field key -> (section, label, secret?, help)
FIELDS = {
    # AI models
    "GEMINI_API_KEY":  ("AI Models", "Gemini API key", True,
                        "aistudio.google.com/apikey"),
    "GROQ_API_KEY":    ("AI Models", "Groq API key (Groq + Qwen votes)", True,
                        "one key gives both votes: console.groq.com/keys"),
    "GROQ_MODEL":      ("AI Models", "Groq model name", False, "empty = openai/gpt-oss-120b"),
    "QWEN_MODEL":      ("AI Models", "Qwen model name", False, "empty = qwen/qwen3.8-27b"),
    "GEMINI_MODEL":    ("AI Models", "Gemini model name", False, "empty = gemini-3.8-flash"),
    "ALPHA_VANTAGE_KEY": ("Company news", "Alpha Vantage key (earnings dates)", True,
                          "free, blocks stock trades around results: "
                          "www.alphavantage.co/support/#api-key"),
    # MT5
    "MT5_LOGIN":       ("MetaTrader 5", "MT5 account login (number)", False,
                        "not needed: you log in inside MT5 itself"),
    "MT5_PASSWORD":    ("MetaTrader 5", "MT5 password", True,
                        "not needed: leave empty and log in inside MT5 itself"),
    "MT5_SERVER":      ("MetaTrader 5", "MT5 broker server", False,
                        "e.g. Exness-MT5Trial / ICMarketsSC-Demo"),
    # Exchanges (real execution routes)
    "BINANCE_API_KEY":    ("Binance", "Binance API key", True,
                           "create WITHOUT withdrawal permission"),
    "BINANCE_API_SECRET": ("Binance", "Binance API secret", True, ""),
    "BYBIT_API_KEY":      ("Bybit", "Bybit API key", True, ""),
    "BYBIT_API_SECRET":   ("Bybit", "Bybit API secret", True, ""),
    # TradingView bridge
    "TV_WEBHOOK_SECRET": ("TradingView", "Webhook secret (16+ characters)", True,
                          "the webhook stays off without it; alerts create "
                          "candidates and never place orders"),
    # Your own trained Qwen order-book brain (served locally via Ollama)
    "TRADING_BRAIN_URL":   ("Qwen Brain", "Ollama URL", False,
                            "e.g. http://localhost:11434 after 'ollama create micro-chronos'"),
    "TRADING_BRAIN_MODEL": ("Qwen Brain", "Ollama model name", False,
                            "default micro-chronos"),
    # Bot settings
    "PAPER_START_BALANCE":     ("Bot", "Paper starting balance", False, ""),
    "RISK_PER_TRADE_PCT":      ("Bot", "Risk per trade %", False, ""),
    "MIN_CONFIDENCE_TO_TRADE": ("Bot", "Min confidence %", False, ""),
    "AUTO_TRADE":              ("Bot", "Auto-trade on PAPER (true/false)", False,
                                "used at the next start"),
}


def read_env():
    """Read .env into a dict (raw)."""
    out = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def _check(key, value):
    if key in FIELDS and len(value) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        # a line break in a value would add settings of its own to .env
        raise ValueError(f"{key}: line breaks and control characters are not allowed")
    if value and key in ("RISK_PER_TRADE_PCT", "MIN_CONFIDENCE_TO_TRADE",
                         "PAPER_START_BALANCE"):
        lo, hi = {"RISK_PER_TRADE_PCT": (0.01, 5), "MIN_CONFIDENCE_TO_TRADE": (0, 96),
                  "PAPER_START_BALANCE": (1, 1e9)}[key]
        try:
            ok = lo <= float(value) <= hi
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f"{key}: must be a number from {lo:g} to {hi:g}")
    if key == "AUTO_TRADE" and value.lower() not in ("", "true", "false"):
        raise ValueError("AUTO_TRADE: must be true or false")
    if key in ("GROQ_MODEL", "QWEN_MODEL", "GEMINI_MODEL") and not re.fullmatch(r"[\w./:-]*", value):
        raise ValueError(f"{key}: not a model name")
    if key == "TRADING_BRAIN_URL" and value and not value.startswith(("http://", "https://")):
        raise ValueError("TRADING_BRAIN_URL: must start with http:// or https://")


def write_env(updates: dict):
    """Merge updates into .env, preserving comments/unknown keys."""
    updates = {k: str(v) for k, v in updates.items()}
    for k, v in updates.items():
        _check(k, v)
    with _lock:
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
        seen, new_lines = set(), []
        for line in lines:
            stripped = line.strip()
            k = stripped.partition("=")[0].strip()
            if stripped and not stripped.startswith("#") and "=" in stripped and k in updates:
                if k not in seen:
                    new_lines.append(f"{k}={updates[k]}")
                    seen.add(k)
                continue
            new_lines.append(line)
        new_lines += [f"{k}={v}" for k, v in updates.items() if k not in seen]
        tmp = ENV_PATH.with_name(ENV_PATH.name + ".tmp")
        tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        tmp.replace(ENV_PATH)
    # apply into the running process too
    for k, v in updates.items():
        os.environ[k] = v
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        if k in updates:
            setattr(config, k, updates[k])


def masked(value: str):
    """Only shows THAT a value is set, never part of it."""
    return MASK * 12 if value else ""
