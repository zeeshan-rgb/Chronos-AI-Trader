"""
Start paper trading again from the beginning.

    .venv\\Scripts\\python.exe -m chronos_trader.fresh_start --interval 1d

Nothing is deleted. The old results move, whole, to data_store/archive/<time>/
and Chronos begins with an empty record and the starting balance. Studies,
settings, keys, recordings and what the models learned from prices stay.
Stop Chronos first. To go back, stop Chronos and move the files back.
"""
import argparse
import socket
import sqlite3
import time
from contextlib import closing

from . import config, feeds
from .core.store import Store

DB = "chronos_v2.db"
# results of trades; everything else in the folder stays where it is
FILES = (DB, "trader_state.json", "trade_journal.json", "chronos_memory.db")
KEEP = ("settings", "feed_health", "mt5_sync")
BUSY = ("approved", "submitting", "queued", "sent")


def _running(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_over(interval=None, now=None):
    """Move the old results away and prepare an empty record. Returns the folder."""
    if interval and interval not in feeds.VALID_INTERVALS:
        raise ValueError(f"unknown timeframe {interval!r}")
    data = config.DATA_DIR
    old = data / DB
    if not old.exists():
        raise ValueError("there is nothing to start over from")
    with closing(sqlite3.connect(old, timeout=5)) as c:
        marks = ",".join("?" * len(BUSY))
        if c.execute(f"SELECT 1 FROM orders WHERE state IN ({marks})", BUSY).fetchone():
            raise ValueError("an order is on its way; wait until it is finished")
        if c.execute("SELECT 1 FROM orders WHERE adapter='mt5' AND state='filled'").fetchone():
            raise ValueError("an MT5 trade is open; close it first")
        # everything in the one file, so that moving it moves it all
        if c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError("another program is using the database")
    away = data / "archive" / time.strftime("%Y-%m-%d_%H%M%S", time.localtime(now))
    away.mkdir(parents=True)
    moved = []
    try:
        for name in FILES:
            if (data / name).exists():
                (data / name).rename(away / name)
                moved.append(name)
        new = Store(old)
        with closing(sqlite3.connect(away / DB)) as src, new.db() as c:
            c.executemany("INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?)",
                          src.execute("SELECT * FROM experiments").fetchall())
            kept = {k: src.execute("SELECT v, ts FROM kv WHERE k=?", (k,)).fetchone() for k in KEEP}
            c.executemany("INSERT INTO kv(k,v,ts) VALUES (?,?,?)",
                          [(k, *v) for k, v in kept.items() if v])
        if interval:
            new.kv_set("settings", (new.kv_get("settings") or {}) | {"interval": interval})
        new.event("system", "fresh start", "paper trading starts again from the beginning",
                  {"old_results": away.name, "interval": interval,
                   "balance": config.PAPER_START_BALANCE})
    except BaseException:
        for tail in ("", "-wal", "-shm"):
            if DB in moved:
                (data / (DB + tail)).unlink(missing_ok=True)      # the unfinished new one
        for name in moved:
            (away / name).rename(data / name)
        raise
    return away


def main():
    p = argparse.ArgumentParser(description="Start paper trading again from the beginning.")
    p.add_argument("--interval", choices=feeds.VALID_INTERVALS)
    p.add_argument("--port", type=int, default=8000)
    a = p.parse_args()
    if _running(a.port):
        raise SystemExit("Chronos is running. Stop it first (Ctrl+C in its window).")
    try:
        print(f"Started over. The old results are in {start_over(a.interval)}")
    except ValueError as e:
        raise SystemExit(f"Nothing was changed: {e}") from None


if __name__ == "__main__":
    main()
