"""
Market session engine - the bot knows the trading timings of every asset.

Times are kept in each exchange's own time zone, so daylight saving is right
all year. The US holiday and early-close list covers 2026 and 2027; other
exchanges have no holiday list, and there the data freshness check is what
stops trading on a holiday (`holidays_known` says which case applies).

The engine only ANALYZES and PLACES trades on assets whose market is OPEN.
"""
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# symbol -> venue override (defaults come from asset type)
VENUE = {
    "NIFTY50": "nse", "BANKNIFTY": "nse",
    "DAX": "xetra", "FTSE": "lse", "N225": "jp",
}

TYPE_DEFAULT = {"crypto": "crypto", "forex": "forex", "stock": "us",
                "index": "us", "futures": "futures", "fund": "us"}

# https://www.nyse.com/markets/hours-calendars (list adapted from
# day-trader-skill, MIT - see THIRD_PARTY_NOTICES.md)
US_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}
US_EARLY = {"2026-11-27", "2026-12-24", "2027-11-26"}     # 13:00 New York
US_YEARS = (2026, 2027)

# venue -> (label, zone, [(open, close), ...], description)
CASH = {
    "us": ("US market", NY, [(dtime(9, 30), dtime(16, 0))], "cash 09:30-16:00 ET"),
    "nse": ("NSE India", ZoneInfo("Asia/Kolkata"),
            [(dtime(9, 15), dtime(15, 30))], "cash 09:15-15:30 IST"),
    "xetra": ("European market", ZoneInfo("Europe/Berlin"),
              [(dtime(9, 0), dtime(17, 30))], "cash 09:00-17:30 Frankfurt"),
    "lse": ("European market", ZoneInfo("Europe/London"),
            [(dtime(8, 0), dtime(16, 30))], "cash 08:00-16:30 London"),
    "jp": ("Tokyo market", ZoneInfo("Asia/Tokyo"),
           [(dtime(9, 0), dtime(11, 30)), (dtime(12, 30), dtime(15, 30))],
           "TSE 09:00-15:30 JST"),
}


def _venue_for(asset):
    sym = asset["symbol"]
    if sym in VENUE:
        return VENUE[sym]
    # NSE stocks are declared with a .NS yahoo symbol
    if asset.get("yahoo", "").endswith(".NS"):
        return "nse"
    return TYPE_DEFAULT.get(asset["type"], "us")


def _cash_day(venue, d):
    """[(open, close)] as aware datetimes for one local date, [] if closed."""
    _, tz, hours, _ = CASH[venue]
    iso = d.isoformat()
    if d.weekday() >= 5 or (venue == "us" and iso in US_HOLIDAYS):
        return []
    if venue == "us" and iso in US_EARLY:
        hours = [(dtime(9, 30), dtime(13, 0))]
    return [(datetime.combine(d, a, tz), datetime.combine(d, b, tz)) for a, b in hours]


def session_bounds(asset, now_ts=None):
    """(open, close) unix times of the cash session around `now`, or None when
    the asset has no daily cash session or it is closed today."""
    venue = _venue_for(asset)
    if venue not in CASH:
        return None
    now = datetime.fromtimestamp(now_ts or time.time(), tz=timezone.utc)
    parts = _cash_day(venue, now.astimezone(CASH[venue][1]).date())
    return (parts[0][0].timestamp(), parts[-1][1].timestamp()) if parts else None


def market_status(asset, now_ts=None):
    """Returns {open, venue, session, note, holidays_known}."""
    now = datetime.fromtimestamp(now_ts or time.time(), tz=timezone.utc)
    venue = _venue_for(asset)

    if venue == "crypto":
        return {"open": True, "venue": "Crypto 24/7", "session": "always open",
                "note": "crypto never closes", "holidays_known": True}

    if venue in ("forex", "futures"):
        ny = now.astimezone(NY)
        wd, m = ny.weekday(), ny.hour * 60 + ny.minute
        # forex: Sun 17:00 to Fri 17:00 New York. CME: opens 18:00, with a
        # daily 17:00-18:00 break.
        opens = 17 * 60 if venue == "forex" else 18 * 60
        weekend = (wd == 4 and m >= 17 * 60) or wd == 5 or (wd == 6 and m < opens)
        brk = venue == "futures" and not weekend and 17 * 60 <= m < 18 * 60
        is_open = not weekend and not brk
        if venue == "forex":
            h = now.hour
            sess = ("Asia" if h < 7 else "London" if h < 12
                    else "London/NY overlap" if h < 16 else "New York")
            return {"open": is_open, "venue": "Forex 24/5",
                    "session": sess if is_open else "weekend",
                    "note": "Sun 17:00 - Fri 17:00 New York", "holidays_known": False}
        return {"open": is_open, "venue": "Futures (CME hours)",
                "session": "electronic session" if is_open
                else ("daily break 17-18 New York" if brk else "weekend"),
                "note": "Sun 18:00 - Fri 17:00 New York", "holidays_known": False}

    label, tz, _, text = CASH[venue]
    day = now.astimezone(tz).date()
    is_open = any(a <= now < b for a, b in _cash_day(venue, day))
    known = venue == "us" and day.year in US_YEARS
    return {"open": is_open, "venue": label,
            "session": text if is_open else "closed",
            "note": text + ("" if known else " (no holiday list)"),
            "holidays_known": known}
