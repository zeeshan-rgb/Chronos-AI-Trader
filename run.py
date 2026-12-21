#!/usr/bin/env python3
"""
Launch CHRONOS TERMINAL - our own TradingView-style trading floor.

  python run.py             -> starts the terminal at http://localhost:8000
                               (multi-chart grid, live tickers, one-click trading;
                                panes update live - NO page reloads)
  python run.py --streamlit -> (legacy) old Streamlit control center on :8501

Everything runs 100% locally. No cloud, no deployment.
"""
import sys
import threading
import time
import webbrowser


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
    if running:
        print(f"Port {config.PORT} is already in use, most likely by Chronos: opening it.")
        if "--no-browser" not in sys.argv:
            webbrowser.open(f"http://127.0.0.1:{config.PORT}")
        raise SystemExit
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
