#!/usr/bin/env python3
"""Run every test group at the same time:  python run_tests.py

Uses a temporary data folder and no network; .env and data_store stay untouched.
"""
import pathlib
import re
import subprocess
import sys

here = pathlib.Path(__file__).parent
groups = sorted(p.stem for p in (here / "tests").glob("test_*.py"))
runs = [(g, subprocess.Popen([sys.executable, "-W", "ignore", "-m", "unittest", f"tests.{g}"],
                             cwd=here, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace")) for g in groups]
bad = total = 0
for g, p in runs:
    out = p.communicate()[0]
    n = re.search(r"Ran (\d+) test", out)
    total += int(n[1]) if n else 0
    print(f"{'ok  ' if p.returncode == 0 else 'FAIL'} {g}: {n[1] if n else 0} tests")
    if p.returncode:
        bad += 1
        print(out[-6000:])
print(f"{total} tests, {bad} group(s) failed")
raise SystemExit(bool(bad))
