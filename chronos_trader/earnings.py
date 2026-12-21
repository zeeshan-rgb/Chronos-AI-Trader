"""
Company earnings dates from Alpha Vantage (free key, ALPHA_VANTAGE_KEY).

One request returns every US company for the next three months, so Chronos asks
once a day and keeps the answer on disk. The risk check uses it to refuse new
trades in a US stock on its earnings day and on the trading day before: prices
jump on results, and a stop cannot protect against a jump.

Without a key nothing is asked and nothing is blocked.
"""
import csv
import io
import json
import os
import threading
import time
from datetime import date, datetime, timedelta

import requests

from . import config, market_hours
from .core.security import redact

URL = "https://www.alphavantage.co/query"
DAILY, RETRY, TOO_OLD = 86400, 3600, 7 * 86400
WHEN = {"pre-market": "before the open", "post-market": "after the close"}


def _key():
    return os.getenv("ALPHA_VANTAGE_KEY", "").strip()


def _norm(symbol):
    return symbol.upper().replace(".", "-")


def parse(text):
    """{symbol: [[date, time of day], ...]}; raises when it is not a calendar."""
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        try:
            day = date.fromisoformat(row.get("reportDate") or "").isoformat()
        except ValueError:
            continue
        out.setdefault(_norm(row["symbol"]), []).append([day, row.get("timeOfTheDay") or ""])
    if not out:
        # refusals (bad key, daily limit) arrive as a normal page without dates
        raise RuntimeError("no dates in the answer: the key is wrong or today's "
                           "25 free requests are used up")
    return out


class Earnings:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.dates, self.fetched, self.tried, self.error = {}, 0.0, 0.0, ""
        self.loaded = None

    @staticmethod
    def _path():
        return config.DATA_DIR / "earnings.json"

    def _load(self):
        """Read the saved calendar once per data folder."""
        path = self._path()
        if self.loaded == path:
            return
        self.loaded = path
        try:
            js = json.loads(path.read_text(encoding="utf-8"))
            self.dates, self.fetched = dict(js["dates"]), float(js["fetched"])
        except (OSError, ValueError, KeyError, TypeError):
            self.dates, self.fetched = {}, 0.0

    def refresh(self, now=None):
        """Ask for the calendar when it is a day old. True if there is one."""
        if not _key():
            return False
        now = now or time.time()
        with self.lock:
            self._load()
            if now - self.fetched < DAILY or now - self.tried < RETRY:
                return self.usable(now)
            self.tried = now
        try:
            r = requests.get(URL, timeout=30, params={
                "function": "EARNINGS_CALENDAR", "horizon": "3month", "apikey": _key()})
            r.raise_for_status()
            dates = parse(r.text)
        except Exception as e:
            self.error = redact(e).replace(_key(), "[hidden]")[:160]
            return self.usable(now)
        with self.lock:
            self.dates, self.fetched, self.error = dates, now, ""
            tmp = self._path().with_suffix(".tmp")
            tmp.write_text(json.dumps({"fetched": now, "dates": dates}), encoding="utf-8")
            tmp.replace(self._path())
        return True

    def usable(self, now=None):
        return bool(self.dates) and (now or time.time()) - self.fetched < TOO_OLD

    def block(self, asset, now):
        """Reason text when this US stock reports today or next trading day."""
        if asset["type"] != "stock" or asset.get("yahoo") != asset["symbol"] or not _key():
            return ""
        with self.lock:
            self._load()
        if not self.usable(now):
            return ""
        today = datetime.fromtimestamp(now, market_hours.NY).date()
        until = today + timedelta(days=1)
        while not market_hours._cash_day("us", until) and (until - today).days < 7:
            until += timedelta(days=1)
        for day, part in self.dates.get(_norm(asset["symbol"]), []):
            if today <= date.fromisoformat(day) <= until:
                return (f"{asset['symbol']} reports earnings on {day}"
                        + (f" {WHEN[part]}" if part in WHEN else ""))
        return ""


ENGINE = Earnings()
