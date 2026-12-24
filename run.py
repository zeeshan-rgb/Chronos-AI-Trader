#!/usr/bin/env python3
"""
Launch CHRONOS TERMINAL - our own TradingView-style trading floor.

  python run.py             -> starts the terminal at http://localhost:8000
                               (multi-chart grid, live tickers, one-click trading;
                                panes update live - NO page reloads)
  python run.py --streamlit -> (legacy) old Streamlit control center on :8501

Everything runs 100% locally. No cloud, no deployment.

A small watcher starts Chronos and starts it again if it crashes: 10 seconds
later, at most 5 times in 30 minutes. Ctrl+C stops both. Crash details go to
data_store/crash.log.
"""
import os
import subprocess
import sys
import threading
import time
import traceback
import webbrowser

# Maths libraries reserve memory for every processor core. Two threads are plenty
# for the small tables here and save several hundred MB per program.
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "2")

RESTART_WAIT = 10                 # seconds before a crashed Chronos starts again
MAX_CRASHES, CRASH_WINDOW = 5, 30 * 60
_log_file = None                  # kept open: faulthandler writes to it while crashing


def crash_log_path():
    from chronos_trader import config
    return config.DATA_DIR / "crash.log"


def note(text, path=None):
    """One dated entry in the crash log. Never raises."""
    try:
        path = path or crash_log_path()
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text.rstrip()}\n")
    except Exception:
        pass


def enable_crash_log(path=None):
    """Write the Python stack of every thread here if Chronos dies, also on a
    crash inside compiled code, and any error a thread does not handle."""
    import faulthandler
    global _log_file
    path = path or crash_log_path()
    try:
        if path.exists() and path.stat().st_size > 2_000_000:   # keep the end
            tail = path.read_bytes()[-500_000:]
            path.write_bytes(tail)
        _log_file = open(path, "a", encoding="utf-8")
    except OSError:
        return
    _log_file.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Chronos started, "
                    f"process {os.getpid()}\n")
    _log_file.flush()
    faulthandler.enable(file=_log_file, all_threads=True)

    def thread_error(a):
        note(f"error in thread {a.thread.name if a.thread else '?'}:\n"
             + "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)),
             path)
        threading.__excepthook__(a)
    threading.excepthook = thread_error


def may_restart(crashes, now):
    """Crash times so far -> whether to start again."""
    return sum(1 for t in crashes if now - t < CRASH_WINDOW) < MAX_CRASHES


def keep_recording(stop, running):
    """The order book recorder as a program of its own: if it fails, Chronos goes on.
    It starts again after a minute; it ends by itself when its space is used up."""
    here = os.path.dirname(os.path.abspath(__file__))
    while not stop.is_set():
        running[:] = [subprocess.Popen([sys.executable, "-m", "chronos_trader.micro.recorder"],
                                       cwd=here)]
        if stop.is_set():
            running[0].terminate()
        if running[0].wait() == 0:
            return
        stop.wait(60)


def watch(args):
    """Chronos, and beside it the order book recorder when that is switched on."""
    from chronos_trader import config
    stop, running = threading.Event(), []
    if config.MICRO_RECORD and not config.MICRO_LIVE:
        threading.Thread(target=keep_recording, args=(stop, running), daemon=True).start()
    try:
        return watch_chronos(args)
    finally:
        stop.set()
        for p in running:
            try:
                p.wait(timeout=5)           # Ctrl+C reached it too
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                p.terminate()


def watch_chronos(args):
    """Run Chronos as a child process; start it again after a crash."""
    crashes, first = [], True
    while True:
        extra = [] if first else ["--no-browser"]
        child = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--child",
                                  *args, *extra])
        try:
            code = child.wait()
        except KeyboardInterrupt:          # Ctrl+C reaches both; let Chronos finish
            try:
                child.wait(timeout=15)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                child.kill()
            print("Chronos stopped.")
            return 0
        if code == 0:
            return 0
        now = time.time()
        crashes.append(now)
        note(f"Chronos stopped unexpectedly (exit code {code:#x})")
        if not may_restart(crashes, now):
            msg = (f"Chronos crashed {MAX_CRASHES} times in {CRASH_WINDOW // 60} minutes; "
                   f"not starting it again. See {crash_log_path()}")
            note(msg)
            print(msg, flush=True)
            return 1
        print(f"\nChronos stopped unexpectedly (code {code:#x}). Starting it again in "
              f"{RESTART_WAIT} seconds. Details: {crash_log_path()}\n"
              "Auto-trade is off after a restart: tick it again in the page.", flush=True)
        try:
            time.sleep(RESTART_WAIT)
        except KeyboardInterrupt:
            return 0
        first = False


def open_browser(port):
    time.sleep(2.5)
    try:
        webbrowser.open(f"http://127.0.0.1:{port}")
    except Exception:
        pass


if __name__ == "__main__":
    if "--streamlit" in sys.argv:
        import subprocess
        subprocess.run([sys.executable, "-m", "streamlit", "run", "chronos_app.py",
                        "--server.port", "8501", "--server.address", "127.0.0.1",
                        "--browser.gatherUsageStats", "false"])
        raise SystemExit

    for out in (sys.stdout, sys.stderr):     # no console can fail on a character
        if hasattr(out, "reconfigure"):
            out.reconfigure(errors="replace")

    from chronos_trader import config
    if config.HOST not in ("127.0.0.1", "localhost", "::1") and not config.ALLOWED_HOSTS:
        raise SystemExit("CHRONOS_HOST opens Chronos to the network. Also set "
                         "CHRONOS_ALLOWED_HOSTS to the exact host names you will use, "
                         "and put it behind HTTPS. See docs/CHRONOS_RISK_AND_EXECUTION.md.")
    import socket
    with socket.socket() as probe:           # a second copy would share the same data
        probe.settimeout(1)
        running = probe.connect_ex(("127.0.0.1", config.PORT)) == 0
    child = "--child" in sys.argv
    if running and not child:
        print(f"Port {config.PORT} is already in use, most likely by Chronos: opening it.")
        if "--no-browser" not in sys.argv:
            webbrowser.open(f"http://127.0.0.1:{config.PORT}")
        raise SystemExit
    if not child and "--no-restart" not in sys.argv:
        raise SystemExit(watch([a for a in sys.argv[1:] if a != "--no-restart"]))
    enable_crash_log()
    print("=" * 60)
    print(f"  CHRONOS TERMINAL  ->  http://127.0.0.1:{config.PORT}")
    print(f"  mode: {'LIVE' if config.live_allowed() else 'PAPER'}"
          f"   auto-trade: {'on (paper)' if config.AUTO_TRADE else 'off'}")
    print("=" * 60)
    if "--no-browser" not in sys.argv:
        threading.Thread(target=open_browser, args=(config.PORT,), daemon=True).start()
    import uvicorn
    uvicorn.run("chronos_trader.server:app", host=config.HOST, port=config.PORT,
                log_level="warning", proxy_headers=False)
