#!/usr/bin/env python3
"""Run every test group, five at a time:  python run_tests.py

Uses a temporary data folder and no network; .env and data_store stay untouched.
"""
import os
import pathlib
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

# Maths libraries reserve memory for every processor core. Two threads are plenty
# for the small tables here and save several hundred MB per program.
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "2")

here = pathlib.Path(__file__).parent
groups = sorted((p.stem for p in (here / "tests").glob("test_*.py")),
                key=lambda g: (g != "test_research", g))     # the slowest starts first
AT_ONCE = 5                       # more than this can use up the memory of a 16 GB PC


def run(group):
    return subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", f"tests.{group}"],
                          cwd=here, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace")


bad = total = 0
with ThreadPoolExecutor(AT_ONCE) as pool:
    for g, p in zip(groups, pool.map(run, groups)):
        out = p.stdout
        n = re.search(r"Ran (\d+) test", out)
        total += int(n[1]) if n else 0
        print(f"{'ok  ' if p.returncode == 0 else 'FAIL'} {g}: {n[1] if n else 0} tests", flush=True)
        if p.returncode:
            bad += 1
            print(out[-6000:])
print(f"{total} tests, {bad} group(s) failed")
raise SystemExit(bool(bad))
