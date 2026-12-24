"""
Is Chronos itself all right? Memory, disk, background jobs, crashes, storage.

Measured on this PC, never estimated: what cannot be measured is None and the
screen says so. Nothing here changes a trade; low memory only rings an alert.
"""
import ctypes
import re
import shutil
import sys
import threading
import time
from collections import deque
from pathlib import Path

from .. import config
from ..micro import recorder

MB, GB = 2 ** 20, 2 ** 30


def awake():
    """Seconds this PC has been awake since it was switched on. Sleep does not
    count, so a job that slept with the PC is not taken for a stuck one."""
    if sys.platform == "win32":
        t = ctypes.c_uint64()
        try:
            if ctypes.WinDLL("kernel32").QueryUnbiasedInterruptTime(ctypes.byref(t)):
                return t.value / 1e7
        except (OSError, AttributeError):
            pass
    return time.monotonic()                   # stands still during sleep on Linux


STARTED, STARTED_AWAKE = time.time(), awake()
LOW_MEMORY, VERY_LOW_MEMORY = 2.5 * GB, 1 * GB     # what Windows can still hand out
LOW_DISK, VERY_LOW_DISK = 10 * GB, 2 * GB
# job: (what it does, seconds of silence before it counts as stuck)
JOBS = {"prices": ("Follows prices and manages open trades", 600),
        "council": ("Asks the council about one market after another", 900),
        "news": ("Reads news and the calendar", 1800),
        "scan_once": ("Looks for setups", 1200),
        "watch": ("Checks orders, price alerts and MT5", 180),
        "learn": ("Marks forecasts and checks for decline", 600)}


class Beats:
    """Each background job reports here every time round."""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}
        self.memory = deque(maxlen=1440)      # (time, bytes used by Chronos)

    def beat(self, name, error=None):
        now = time.time()
        with self.lock:
            j = self.jobs.setdefault(name, {"last": None, "awake": None, "times": 0, "errors": 0,
                                            "last_error": None, "last_error_at": None})
            j["last"], j["awake"], j["times"] = now, awake(), j["times"] + 1
            if error:
                j.update(errors=j["errors"] + 1, last_error=str(error)[:200], last_error_at=now)

    def sample(self, mem):
        if mem and mem["chronos"]:
            with self.lock:
                self.memory.append((time.time(), mem["chronos"]))

    def report(self, up):
        """`up` is awake() now."""
        with self.lock:
            jobs = {k: dict(v) for k, v in self.jobs.items()}
        out = []
        for name, (what, quiet) in JOBS.items():
            j = jobs.get(name) or {"last": None, "times": 0, "errors": 0, "last_error": None,
                                   "last_error_at": None}
            seen = j.pop("awake", None)
            silent = up - (STARTED_AWAKE if seen is None else seen)
            out.append({"job": name, "what": what, "limit": quiet, **j,
                        "state": "stuck" if silent > quiet else "ok" if j["last"] else "starting"})
        return out


BEATS = Beats()


# --------------------------------------------------------------- measuring
def memory():
    """Bytes used by Chronos and left on the PC, or None where it cannot be
    measured (only Windows can). `left` is what Windows can still promise to
    programs, memory file included: at 0 programs crash even with free RAM."""
    if sys.platform != "win32":
        return None

    class Process(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
            (n, ctypes.c_size_t) for n in ("peak_ws", "ws", "a", "b", "c", "d", "page",
                                           "peak_page", "private")]

    class Machine(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32)] + [(n, ctypes.c_size_t) for n in (
            "commit", "limit", "peak", "ram", "ram_free", "cache", "k1", "k2", "k3", "page")] + [
            (n, ctypes.c_uint32) for n in ("handles", "processes", "threads")]
    try:
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        k.K32GetPerformanceInfo.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        p, m = Process(), Machine()
        p.cb, m.cb = ctypes.sizeof(p), ctypes.sizeof(m)
        if not (k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(p), p.cb)
                and k.K32GetPerformanceInfo(ctypes.byref(m), m.cb)):
            return None
    except (OSError, AttributeError):
        return None
    return {"chronos": p.private, "left": (m.limit - m.commit) * m.page,
            "limit": m.limit * m.page, "ram_free": m.ram_free * m.page, "ram": m.ram * m.page}


def disks():
    """Free space where the data is, and on the Windows drive (memory file)."""
    out = {}
    for path in {Path(config.DATA_DIR).resolve().anchor, Path.home().anchor}:
        try:
            u = shutil.disk_usage(path)
        except OSError:
            continue
        out[path] = {"drive": path, "free": u.free, "total": u.total}
    return sorted(out.values(), key=lambda d: d["drive"])


def crashes(path=None, keep=12):
    """Starts and crashes written by run.py, newest first. Only the dated line of
    each entry is used, never the details below it."""
    path = Path(path or Path(config.DATA_DIR) / "crash.log")
    try:
        with open(path, "rb") as f:
            f.seek(max(0, path.stat().st_size - 1_000_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    out = []
    for when, what in re.findall(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (Chronos (?:started|stopped "
                                 r"unexpectedly|crashed)[^\r\n]*|error in thread)", text, re.M):
        kind = "started" if what.startswith("Chronos started") else \
            "error" if what.startswith("error") else "crash"
        out.append({"ts": time.mktime(time.strptime(when, "%Y-%m-%d %H:%M:%S")),
                    "kind": kind, "text": what})
    return out[::-1][:keep]


# ----------------------------------------------------------------- verdict
def size(b):
    return f"{b / GB:.1f} GB" if b >= GB else f"{b / MB:.0f} MB"


def _level(value, low, very_low):
    return "bad" if value < very_low else "warn" if value < low else "ok"


def report(engine, sources=(), calendar=None, models=None, now=None, up=None):
    """Everything on the System Health screen. `checks` are ok, warn, bad or
    unknown, worst first."""
    now = time.time() if now is None else now
    up = awake() if up is None else up
    store, checks = engine.pipeline.store, []

    def check(name, state, text):
        checks.append({"name": name, "state": state, "text": text})

    mem, drives, jobs, log = memory(), disks(), BEATS.report(up), crashes()
    if mem:
        check("Memory left on this PC", _level(mem["left"], LOW_MEMORY, VERY_LOW_MEMORY),
              f"{size(mem['left'])} left. Chronos uses {size(mem['chronos'])}. When it runs out, "
              "programs crash.")
    else:
        check("Memory left on this PC", "unknown", "cannot be measured here")
    for d in drives:
        check(f"Free space on {d['drive']}", _level(d["free"], LOW_DISK, VERY_LOW_DISK),
              f"{size(d['free'])} free of {size(d['total'])}")
    stuck = [j["job"] for j in jobs if j["state"] == "stuck"]
    if not engine.running:
        check("Background jobs", "bad", "the engine is not running")
    else:
        check("Background jobs", "bad" if stuck else "ok",
              "no sign of life from: " + ", ".join(stuck) if stuck else "all are running")
    slept = max(0.0, (now - STARTED) - (up - STARTED_AWAKE))
    check("PC awake since Chronos started", "warn" if slept > 300 else "ok",
          f"it slept for {slept / 3600:.1f} hours; open paper trades were not watched then"
          if slept > 300 else "yes")
    day = [c for c in log if c["kind"] == "crash" and now - c["ts"] < 86400]
    check("Crashes in the last 24 hours", "warn" if day else "ok",
          f"{len(day)}; the newest at {time.strftime('%H:%M', time.localtime(day[0]['ts']))}"
          if day else "none")
    ok, bad = store.verify_audit(max_age=60)
    check("History", "ok" if ok else "bad", "unchanged since it was written" if ok
          else f"row {bad} was altered")
    check("Saving", "bad" if engine.save_error else "ok", engine.save_error or "works")
    failing = [s["source"] for s in sources if s["failures_in_a_row"] >= 3]
    if sources:
        check("Price sources", "bad" if len(failing) == len(sources) else "warn" if failing
              else "ok", "failing: " + ", ".join(failing) if failing else "all answered last time")
    else:
        check("Price sources", "unknown", "none has been asked yet")
    if calendar is not None:
        check("Economic calendar", "ok" if calendar["ok"] else "warn",
              f"{calendar['events']} events" if calendar["ok"]
              else calendar["error"] or "not loaded yet")
    rec = recorder.report(now)
    if rec:
        check("Order book recorder", "ok" if rec["state"] == "recording" else "warn",
              f"recording {', '.join(rec['symbols'])}; {size(rec['bytes'])} so far"
              if rec["state"] == "recording" else f"{rec['state']}: {rec['error'] or 'no answer'}")
    if config.MT5_ENABLED:
        a = engine.pipeline.gateway.adapters["mt5"].account()
        check("MT5 demo", "ok" if a["ready"] else "warn", a["why"] or "connected")
    checks.sort(key=lambda c: ("bad", "warn", "unknown", "ok").index(c["state"]))
    with BEATS.lock:
        points = list(BEATS.memory)
    step = max(1, len(points) // 240)
    try:
        db = Path(store.path).stat().st_size
    except OSError:
        db = None
    return {"ts": now, "started": STARTED, "slept": round(slept), "checks": checks, "memory": mem, "disks": drives,
            "jobs": jobs, "log": log, "database": db, "models": models or {}, "recorder": rec,
            "memory_curve": [{"t": t, "mb": round(b / MB)} for t, b in points[::step]]}


def look(alerts):
    """Once a minute: remember the memory use, and warn once a day when low."""
    mem = memory()
    BEATS.sample(mem)
    if mem and mem["left"] < VERY_LOW_MEMORY:
        return alerts.ring("system", f"memory:{time.strftime('%Y-%m-%d')}",
                           f"This PC has only {size(mem['left'])} of memory left; Chronos may crash. "
                           "Close programs you do not need and free space on the Windows drive.",
                           "warn")
    return False
