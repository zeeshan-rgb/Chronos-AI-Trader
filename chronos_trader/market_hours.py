"""
Market session engine - the bot knows the trading timings of every asset.

Times are kept in each exchange's own time zone, so daylight saving is right
all year. The US list (with early closes) and the NSE list cover 2026 and 2027;
other exchanges have no holiday list, and there the data freshness check is what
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

# Weekdays only. 2026: nseindia.in, Market Timings & Holidays. 2027: circular
# NSE/CMTR/78111 of 22 December 2026. The evening Muhurat session on Diwali
# (29 October 2027, time not announced yet) counts as closed.
NSE_HOLIDAYS = {
    "2026-01-15": "Maharashtra municipal elections", "2026-01-26": "Republic Day",
    "2026-03-03": "Holi", "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti", "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Ambedkar Jayanti", "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id", "2026-06-26": "Muharram", "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti", "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali Balipratipada", "2026-11-24": "Guru Nanak Jayanti",
    "2026-12-25": "Christmas",
    "2027-01-26": "Republic Day", "2027-03-10": "Id-Ul-Fitr", "2027-03-22": "Holi",
    "2027-03-26": "Good Friday", "2027-04-14": "Dr. Ambedkar Jayanti",
    "2027-04-15": "Shri Ram Navami", "2027-04-19": "Shri Mahavir Jayanti",
    "2027-05-17": "Bakri Id", "2027-06-16": "Muharram", "2027-10-29": "Diwali Laxmi Pujan",
}
HOLIDAYS = {"us": US_HOLIDAYS, "nse": NSE_HOLIDAYS}       # both cover HOLIDAY_YEARS
HOLIDAY_YEARS = (2026, 2027)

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
    if d.weekday() >= 5 or iso in HOLIDAYS.get(venue, ()):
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


def trades_on(asset, day):
    """Does this market trade on that date? Holidays only where there is a list."""
    venue = _venue_for(asset) if asset else "forex"
    if venue == "crypto":
        return True
    return bool(_cash_day(venue, day)) if venue in CASH else day.weekday() < 5


def _utc_day(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).date()


def days_missed(asset, bar_t, now):
    """Trading days between the daily candle that began at `bar_t` and today,
    both left out. 0 is normal, also on a Monday or after a known holiday."""
    day, end, n = _utc_day(bar_t) + timedelta(days=1), _utc_day(now), 0
    while day < end and n < 10:
        n += trades_on(asset, day)
        day += timedelta(days=1)
    return n


def after_trading_days(asset, ts, n):
    """Midnight UTC at the end of the n-th trading day from `ts` on."""
    day = _utc_day(ts)
    for _ in range(60):
        n -= trades_on(asset, day)
        day += timedelta(days=1)
        if n <= 0:
            break
    return datetime.combine(day, dtime(0), timezone.utc).timestamp()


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
    known = venue in HOLIDAYS and day.year in HOLIDAY_YEARS
    holiday = day.isoformat() in HOLIDAYS.get(venue, ())
    return {"open": is_open, "venue": label,
            "session": text if is_open else "holiday" if holiday else "closed",
            "note": text + ("" if known else " (no holiday list)"),
            "holidays_known": known}
