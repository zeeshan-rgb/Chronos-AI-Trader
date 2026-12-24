"""
MARKET RECORDER - Phase 1 of the microstructure system.

Connects to Binance's public websocket streams (no key needed) and records, per symbol:
  - order book:   depth@100ms changes on top of a REST snapshot, joined by the
                  update numbers as Binance prescribes. A missed update throws the
                  book away and starts it again from a new snapshot.
  - book EVENTS:  ADD / INC / DEC / CANCEL / EXEC per price level (EXEC when the
                  price also traded within the last second)
  - trades:       aggTrade (price, qty, aggressor side)
  - liquidations: forceOrder stream (futures)
  - funding/OI:   markPrice stream + periodic open-interest poll (futures)

Output: one JSON record per line in data_store/micro/<SYMBOL>/<YYYYMMDD_HH>.jsonl (UTC);
finished hours are compressed to .jsonl.gz. BTC and ETH together take about 0.5 GB a day.
"gap" marks a moment after which the book is unknown until the next "snap".

It runs as its own program, started by run.py when MICRO_RECORD=true, and only writes
files: nothing in Chronos trades on them. By hand:
    python -m chronos_trader.micro.recorder BTCUSDT ETHUSDT
"""
import asyncio
import gzip
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from collections import deque

try:
    import websockets
except ImportError:
    websockets = None

from .. import config

MICRO_DIR = config.DATA_DIR / "micro"
DEPTH_LEVELS = 20
SNAP_LEVELS = 200            # levels per side in a "snap" record
SNAPSHOT_EVERY = 60          # seconds between "snap" records
RESYNC_EVERY = 3600          # a fresh start from REST: old far-away levels go
OI_POLL_EVERY = 60           # seconds between open-interest polls
STATUS_EVERY = 10
QUIET = 30                   # seconds without a message: connect again
MIN_FREE_GB = 5              # stop recording rather than fill the drive
WS_BASE = "wss://stream.binance.com:9443/stream?streams="
FAPI_WS_BASE = "wss://fstream.binance.com/market/stream?streams="
REST_DEPTH = "https://api.binance.com/api/v3/depth?symbol={sym}&limit=1000"
REST_OI = "https://fapi.binance.com/fapi/v1/openInterest?symbol={sym}"


class Missed(Exception):
    """An update is missing: the book can no longer be trusted."""


class Full(Exception):
    """The space for recordings is used up."""


class BookState:
    """Local order-book mirror maintained from depth diffs."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.bids, self.asks = {}, {}          # price -> qty
        self.last_update_id = 0
        self.synced = False
        self.waiting = []                      # updates that came before the snapshot

    def load_snapshot(self, snap):
        self.bids = {float(p): float(q) for p, q in snap["bids"] if float(q) > 0}
        self.asks = {float(p): float(q) for p, q in snap["asks"] if float(q) > 0}
        self.last_update_id = snap["lastUpdateId"]
        self.synced = True

    def start(self, snap):
        """Snapshot plus the updates kept while it was on its way."""
        waiting, self.waiting = self.waiting, []
        self.load_snapshot(snap)
        for d in waiting:
            self.on_diff(d)

    def on_diff(self, d):
        """One depth message -> the changes it made."""
        if not self.synced:
            self.waiting.append(d)
            return []
        if d["u"] <= self.last_update_id:
            return []                          # already in the snapshot
        if d["U"] > self.last_update_id + 1:
            raise Missed(f"update {self.last_update_id + 1} is missing")
        self.last_update_id = d["u"]
        return self.apply_diff(d.get("b", []), d.get("a", []))

    def apply_diff(self, bids, asks):
        """Apply a diff; returns list of (side, price, old_qty, new_qty)."""
        changes = []
        for arr, side, book in ((bids, "B", self.bids), (asks, "A", self.asks)):
            for p_s, q_s in arr:
                p, q = float(p_s), float(q_s)
                old = book.get(p, 0.0)
                if q <= 0:
                    if old > 0:
                        del book[p]
                        changes.append((side, p, old, 0.0))
                else:
                    if old != q:
                        book[p] = q
                        changes.append((side, p, old, q))
        return changes

    def top(self, n=DEPTH_LEVELS):
        bids = sorted(self.bids.items(), key=lambda x: -x[0])[:n]
        asks = sorted(self.asks.items(), key=lambda x: x[0])[:n]
        return bids, asks


def compress(path):
    """hour.jsonl -> hour.jsonl.gz. The original goes only once the copy is whole."""
    gz = path.with_name(path.name + ".gz")
    if gz.exists():                            # the clock went back: keep both
        return
    tmp = path.with_name(path.name + ".tmp")
    with open(path, "rb") as a, gzip.open(tmp, "wb", 6) as b:
        shutil.copyfileobj(a, b, 1 << 20)
    os.replace(tmp, gz)
    path.unlink()


class ShardWriter:
    """Hourly-rotated newline-JSON writer per symbol."""
    one_at_a_time = threading.Lock()

    def __init__(self, symbol):
        self.symbol = symbol
        self.dir = MICRO_DIR / symbol
        self.dir.mkdir(parents=True, exist_ok=True)
        self.f = None
        self.hour = None

    def write(self, rec):
        hour = time.strftime("%Y%m%d_%H", time.gmtime(rec["t"]))
        if hour != self.hour:
            self.close()
            self.hour = hour
            path = self.dir / f"{hour}.jsonl"
            self.f = open(path, "a", encoding="utf-8")
            if path.stat().st_size:
                self.f.write("\n")             # the last line may be cut off after a crash
            self.tidy_later(path.name)
        self.f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def tidy_later(self, current):
        threading.Thread(target=self.tidy, args=(current,), daemon=True).start()

    def tidy(self, current):
        """Compress every finished hour, also those left by an earlier run."""
        with self.one_at_a_time:
            for path in sorted(self.dir.glob("*.jsonl")):
                if path.name != current:
                    try:
                        compress(path)
                    except OSError as e:
                        print(f"[recorder] {path.name} not compressed: {e}", flush=True)

    def flush(self):
        if self.f:
            self.f.flush()

    def close(self):
        if self.f:
            self.f.close()
            self.f = self.hour = None


def used_bytes():
    total = 0
    for f in MICRO_DIR.glob("*/*.jsonl*"):
        try:
            total += f.stat().st_size
        except OSError:
            pass                               # just compressed and removed
    return total


def take_lock():
    """An open file while this is the only recorder, else None. Windows and Linux
    let go of it by themselves when the program ends, also after a crash."""
    MICRO_DIR.mkdir(parents=True, exist_ok=True)
    f = open(MICRO_DIR / "recorder.lock", "a+")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


class Recorder:
    def __init__(self, symbols):
        self.symbols = [s.upper() for s in symbols]
        self.books = {s: BookState() for s in self.symbols}
        self.writers = {s: ShardWriter(s) for s in self.symbols}
        # recent trade tape per symbol for CANCEL-vs-EXECUTE attribution
        self.recent_trades = {s: deque() for s in self.symbols}
        self.stats = {s: {"events": 0, "trades": 0, "snapshots": 0, "futures": 0,
                          "restarts": 0, "last": None, "delay_ms": None}
                      for s in self.symbols}
        self.syncing = {}                      # symbol -> running task
        self.started = time.time()
        self.error = ""
        self.running = True

    # ---------------- REST helpers ---------------- #
    def _rest_json(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "ChronosMicro/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())

    def write_snap(self, sym, now):
        bids, asks = self.books[sym].top(SNAP_LEVELS)
        if self.books[sym].synced and bids and asks:
            self.writers[sym].write({"t": now, "type": "snap",
                                     "bids": [[p, q] for p, q in bids],
                                     "asks": [[p, q] for p, q in asks]})
            self.stats[sym]["snapshots"] += 1

    def restart_book(self, sym, now):
        """Forget the book and build it again while messages keep coming in."""
        self.books[sym].reset()
        self.writers[sym].write({"t": now, "type": "gap"})
        old = self.syncing.get(sym)
        if old:
            old.cancel()
        self.syncing[sym] = asyncio.create_task(self._sync(sym))

    async def _sync(self, sym):
        while self.running:
            try:
                snap = await asyncio.to_thread(self._rest_json, REST_DEPTH.format(sym=sym))
                self.books[sym].start(snap)
                if self.error.startswith("no order book"):
                    self.error = ""
                return self.write_snap(sym, time.time())
            except Missed:                     # the snapshot was older than the stream
                self.books[sym].reset()
                await asyncio.sleep(1)
            except Exception as e:
                self.error = f"no order book for {sym}: {type(e).__name__}"
                await asyncio.sleep(10)

    # ---------------- event derivation ---------------- #
    def classify_changes(self, sym, changes, ts):
        """Turn raw level changes into ADD/INC/DEC/CANCEL/EXEC. A smaller or removed
        level at a price that traded within the last second counts as EXEC."""
        tape = self.recent_trades[sym]
        while tape and tape[0][0] < ts - 1.0:
            tape.popleft()
        traded_px = {px for _, px, _ in tape}

        out = []
        for side, price, old, new in changes:
            if old == 0 and new > 0:
                ev = "ADD"
            elif new > old:
                ev = "INC"
            elif price in traded_px:
                ev = "EXEC"
            else:
                ev = "CANCEL" if new == 0 else "DEC"
            out.append({"t": ts, "type": "ev", "e": ev, "s": side,
                        "p": price, "q0": round(old, 8), "q1": round(new, 8)})
        return out

    # ---------------- messages ---------------- #
    def on_spot(self, stream, d, now):
        sym = stream.split("@")[0].upper()
        if sym not in self.books:
            return
        st = self.stats[sym]
        if "@depth" in stream:
            try:
                changes = self.books[sym].on_diff(d)
            except Missed:
                st["restarts"] += 1
                return self.restart_book(sym, now)
            for ev in self.classify_changes(sym, changes, now):
                self.writers[sym].write(ev)
                st["events"] += 1
        elif "@aggTrade" in stream:
            px, qty = float(d["p"]), float(d["q"])
            # m=True: the buyer was waiting in the book, so the seller was the aggressor
            self.writers[sym].write({"t": now, "type": "tr", "p": px, "q": qty,
                                     "m": bool(d["m"])})
            self.recent_trades[sym].append((now, px, qty))
            st["trades"] += 1
        st["last"] = now
        if "E" in d:
            st["delay_ms"] = round(now * 1000 - d["E"])

    def on_futures(self, stream, d, now):
        sym = stream.split("@")[0].upper()
        if sym not in self.writers:
            return
        if "@forceOrder" in stream:
            o = d.get("o", {})
            self.writers[sym].write({"t": now, "type": "liq", "s": o.get("S"),
                                     "p": float(o.get("ap", 0) or 0),
                                     "q": float(o.get("q", 0) or 0)})
        elif "@markPrice" in stream:
            self.writers[sym].write({"t": now, "type": "mk",
                                     "mp": float(d.get("p", 0) or 0),
                                     "fr": float(d.get("r", 0) or 0)})
        self.stats[sym]["futures"] += 1

    async def _listen(self, name, url, handle, opened=lambda now: None):
        """Stay connected and hand every message to `handle`."""
        wait = 5
        while self.running:
            try:
                async with websockets.connect(url, ping_interval=20, max_size=2 ** 22) as ws:
                    opened(time.time())
                    while self.running:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), QUIET))
                        handle(msg.get("stream", ""), msg.get("data", {}), time.time())
                        wait = 5
                        if self.error.startswith(name):
                            self.error = ""
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
                if isinstance(e, OSError) and e.errno == 28:
                    raise Full("the drive is full") from None
                self.error = f"{name}: {type(e).__name__}, trying again in {int(wait)} s"
                print(f"[recorder] {self.error}", flush=True)
                await asyncio.sleep(wait)
                wait = min(wait * 1.6, 300)

    async def spot_loop(self):
        url = WS_BASE + "/".join(f"{s.lower()}@{x}" for s in self.symbols
                                 for x in ("depth@100ms", "aggTrade"))

        def opened(now):
            print(f"[recorder] connected: {', '.join(self.symbols)}", flush=True)
            for s in self.symbols:
                self.restart_book(s, now)
        await self._listen("spot", url, self.on_spot, opened)

    async def futures_loop(self):
        """Liquidations + mark/funding from the futures stream."""
        url = FAPI_WS_BASE + "/".join(f"{s.lower()}@{x}" for s in self.symbols
                                      for x in ("forceOrder", "markPrice@1s"))
        await self._listen("futures", url, self.on_futures)

    async def oi_loop(self):
        while self.running:
            for s in self.symbols:
                try:
                    oi = await asyncio.to_thread(self._rest_json, REST_OI.format(sym=s))
                    self.writers[s].write({"t": time.time(), "type": "oi",
                                           "v": float(oi["openInterest"])})
                except (OSError, ValueError, KeyError):
                    pass                       # one missing minute
            await asyncio.sleep(OI_POLL_EVERY)

    async def clock_loop(self):
        """Regular snapshots, a fresh book every hour, the status file, the space limit."""
        snap = sync = time.time()
        while self.running:
            now = time.time()
            if now - sync > RESYNC_EVERY:
                sync = snap = now
                for s in self.symbols:
                    self.restart_book(s, now)
            elif now - snap > SNAPSHOT_EVERY:
                snap = now
                for s in self.symbols:
                    self.write_snap(s, now)
            for w in self.writers.values():
                w.flush()
            self.save_status(now)
            await asyncio.sleep(STATUS_EVERY)

    def save_status(self, now, state="recording"):
        used, free = used_bytes(), shutil.disk_usage(MICRO_DIR).free
        full = ""
        if used > config.MICRO_MAX_GB * 1e9:
            full = f"the limit of {config.MICRO_MAX_GB:g} GB is reached"
        elif free < MIN_FREE_GB * 1e9:
            full = f"less than {MIN_FREE_GB} GB is free on the drive"
        tmp = MICRO_DIR / "status.tmp"
        tmp.write_text(json.dumps({
            "ts": now, "started": self.started, "state": "full" if full else state,
            "error": full or self.error, "bytes": used, "symbols": self.stats}),
            encoding="utf-8")
        try:
            os.replace(tmp, MICRO_DIR / "status.json")
        except PermissionError:
            pass                               # someone is reading it: next time
        if full:
            raise Full(full)

    async def run(self):
        if websockets is None:
            raise RuntimeError("pip install websockets")
        lock = take_lock()
        if not lock:
            raise RuntimeError("another recorder is already running")
        tasks = [asyncio.create_task(x) for x in (
            self.spot_loop(), self.futures_loop(), self.oi_loop(), self.clock_loop())]
        try:
            await asyncio.gather(*tasks)       # ends only by an error or Ctrl+C
        except Full as e:
            print(f"[recorder] stopped: {e}. The recordings are kept.", flush=True)
        else:
            self.save_status(time.time(), "stopped")
        finally:
            for t in [*tasks, *self.syncing.values()]:
                t.cancel()
            self.stop()
            lock.close()

    def stop(self):
        self.running = False
        for w in self.writers.values():
            w.close()


def report(now=None):
    """For System Health: what the recorder last wrote about itself; None when off."""
    if not (config.MICRO_RECORD or config.MICRO_LIVE):
        return None
    now = time.time() if now is None else now
    try:
        s = json.loads((MICRO_DIR / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"state": "not running", "error": "it has not started yet", "symbols": {},
                "bytes": 0, "ts": None, "started": None}
    if s["state"] == "recording" and now - s["ts"] > 6 * STATUS_EVERY:
        s |= {"state": "not running", "error": "no sign of life"}
    elif s["state"] == "recording" and any(
            not x["last"] or now - x["last"] > 6 * STATUS_EVERY for x in s["symbols"].values()):
        s["state"] = "no data"
    return s


def main(args=None):
    symbols = [a.upper() for a in (sys.argv[1:] if args is None else args)] or config.MICRO_SYMBOLS
    if not all(re.fullmatch(r"[A-Z0-9]{4,20}", s) for s in symbols):
        raise SystemExit("symbols look like BTCUSDT")
    print(f"[recorder] recording {', '.join(symbols)} to {MICRO_DIR}", flush=True)
    try:
        asyncio.run(Recorder(symbols).run())
    except KeyboardInterrupt:
        print("[recorder] stopped", flush=True)
    except RuntimeError as e:
        raise SystemExit(f"[recorder] {e}")


if __name__ == "__main__":
    main()
