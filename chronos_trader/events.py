"""
Economic events and the markets they move.

ForexFactory covers the big currencies but not India, so the Indian dates are
listed here from the official calendars. They run out: `india_until()` says when,
and the app shows a warning before that.

  direct   the event belongs to a currency of the market, or to its commodity.
           The risk rule "news" uses only this (core/gateway.py).
  wide     a major US event, which can move every market. Shown and used by the
           skeptic; it never blocks.

INDIA_EVENTS (config.py): report = show them only (default); block = the "news"
rule also stops new trades around them; off = ignore them.
"""
import re
from datetime import datetime, timedelta, timezone

from . import config, news

IST = timezone(timedelta(hours=5, minutes=30))
RBI = "https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx?prid=62422"
MOSPI = "https://www.mospi.gov.in (advance release calendar 2026-27, November 2026 update)"
# (date, time in India, title, impact, time is official, source). Read 2026-12-23.
# Inflation comes out at 4:00 PM (the ministry's own press notes). The RBI and GDP
# times are the usual ones; the calendars do not state them.
INDIA = [
    ("2027-01-12", "16:00", "India CPI (inflation)", "High", True, MOSPI),
    ("2027-02-05", "10:00", "RBI interest rate decision", "High", False, RBI),
    ("2027-02-12", "16:00", "India CPI (inflation)", "High", True, MOSPI),
    ("2027-02-26", "16:00", "India GDP", "High", False, MOSPI),
    ("2027-03-12", "16:00", "India CPI (inflation)", "High", True, MOSPI),
]
WIDE = re.compile(r"fomc|federal funds|fed chair|non-farm employment|\bcpi\b|core pce|"
                  r"unemployment rate", re.I)
COMMODITY = {"CL=F": re.compile(r"opec|crude oil inventories", re.I),
             "NG=F": re.compile(r"natural gas storage", re.I)}


def _at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=IST).timestamp()


def india_until():
    return _at(INDIA[-1][0], INDIA[-1][1])


def _time(e):
    try:
        t = datetime.fromisoformat(str(e.get("date")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.timestamp() if t.tzinfo else None


def every(now=None):
    """All known events in one format, in order of time."""
    with news.ENGINE.lock:
        cal = list(news.ENGINE.calendar)
    out = []
    for e in cal:
        t = _time(e)
        if t is not None:
            out.append({"ts": t, "title": str(e.get("title") or "")[:80],
                        "country": str(e.get("country") or ""),
                        "impact": str(e.get("impact") or ""), "forecast": e.get("forecast"),
                        "previous": e.get("previous"), "sure_time": True,
                        "source": "ForexFactory"})
    if config.INDIA_EVENTS != "off":
        out += [{"ts": _at(d, c), "title": t, "country": "INR", "impact": i, "forecast": None,
                 "previous": None, "sure_time": sure, "source": src}
                for d, c, t, i, sure, src in INDIA]
    return sorted(out, key=lambda e: e["ts"])


def currencies(asset):
    from .core.instruments import spec_for
    s = spec_for(asset)
    return {s.quote, s.base} if asset["type"] == "forex" else {s.quote}


def relation(event, asset):
    """'direct', 'wide' or ''."""
    rule = COMMODITY.get(asset["symbol"])
    if rule and rule.search(event["title"]):
        return "direct"
    if event["impact"].lower() != "high":
        return ""
    if event["country"] in currencies(asset):
        return "direct"
    return "wide" if event["country"] == "USD" and WIDE.search(event["title"]) else ""


def _text(e, gap):
    return (f"{e['country']} {e['title'][:60]} "
            + (f"in {gap:.0f} min" if gap >= 0 else f"{-gap:.0f} min ago"))


def near(asset, now, minutes, wide=True):
    """The closest event for this market within so many minutes, as text."""
    best = None
    for e in every(now):
        gap = (e["ts"] - now) / 60
        if abs(gap) <= minutes and (rel := relation(e, asset)) and (wide or rel == "direct"):
            if best is None or abs(gap) < abs(best[1]):
                best = (e, gap)
    return _text(*best) if best else ""


def india_block(asset, now, minutes):
    """For the risk rule, and only with INDIA_EVENTS=block."""
    if config.INDIA_EVENTS != "block" or minutes <= 0 or "INR" not in currencies(asset):
        return ""
    for e in every(now):
        gap = (e["ts"] - now) / 60
        if e["country"] == "INR" and e["impact"] == "High" and abs(gap) <= minutes:
            return _text(e, gap)
    return ""


def upcoming(now, days=8, past=3600):
    """What is coming, with the markets each event moves directly."""
    out = []
    for e in every(now):
        if now - past <= e["ts"] and (e["ts"] <= now + days * 86400 or e["country"] == "INR"):
            rel = {a["symbol"]: relation(e, a) for a in config.WATCHLIST}
            direct = [s for s, r in rel.items() if r == "direct"]
            if direct or "wide" in rel.values():
                out.append(e | {"direct": direct, "wide": "wide" in rel.values(),
                                # commodity reports are shown; the rule goes by currency
                                "blocks": any(e["country"] in currencies(a)
                                              for a in config.WATCHLIST)})
    return out
