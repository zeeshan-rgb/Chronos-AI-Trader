"""
Research studies that can be repeated exactly.

A study runs the live scanner, entry, exit and cost rules (the Time Machine)
over many markets and candle sizes, and judges every setup on candle size
against pass marks fixed BEFORE the run. Everything needed to repeat it is
kept:

  datasets     the exact candles, saved under data_store/research/datasets/
               and named by their SHA-256, so a changed file is noticed
  experiment   one row in the `experiments` table: code version, a hash of
               the rule files, parameters, costs, seed, pass marks, results
  trades       every simulated trade, gzip JSON beside the datasets

`rerun(id)` repeats a study from its saved candles and says whether the
results came out identical.

Overfitting: each setup and candle size is one hypothesis. Its p-value comes
from a bootstrap that resamples whole days (trades on one day move together),
and the p-values of all hypotheses in the study are corrected together
(Holm). The deflated Sharpe ratio asks the same question a second way: is the
best Sharpe better than the best of N tries would be by luck?

Run from a terminal (no server needed):
    python -m chronos_trader.core.research study --intervals 1h --symbols BTCUSDT,EURUSD
    python -m chronos_trader.core.research list
    python -m chronos_trader.core.research show <experiment id>
    python -m chronos_trader.core.research rerun <experiment id>
"""
import argparse
import gzip
import hashlib
import json
import math
import subprocess
import time
from pathlib import Path
from statistics import NormalDist

import numpy as np

from .. import config, data_health
from . import timemachine as tm
from .contracts import new_id
from .instruments import asset_of, spec_for
from .marketdata import REAL_SOURCES, STEP, STUDY_HOURS, _sound

SCHEMA = 1
ROOT = Path(__file__).resolve().parents[2]

# Files whose content decides a study's result. Their hash is the "rules
# version": two studies with the same hash and the same datasets must agree.
RULE_FILES = [
    "chronos_trader/core/research.py", "chronos_trader/core/timemachine.py",
    "chronos_trader/core/scanner.py", "chronos_trader/core/entry.py",
    "chronos_trader/core/exits.py", "chronos_trader/core/instruments.py",
    "chronos_trader/core/marketdata.py", "chronos_trader/regime.py",
    "chronos_trader/indicators.py", "chronos_trader/strategies.py",
    "chronos_trader/patterns.py", "chronos_trader/market_hours.py",
]

# Fixed before any run. Changing them makes a new kind of study, not a re-run.
PASS_MARKS = {
    "older_share": 0.6,          # older 60% of trades (by entry time) vs newest 40%
    "min_newest_trades": 30,     # fewer and the newest part says too little
    "bootstrap_runs": 2000,      # day-clustered bootstrap draws
    "alpha": 0.05,               # after Holm correction across all hypotheses
    "dsr_min": 0.95,             # deflated Sharpe ratio needed
}

# Trades that overlap are not separate evidence, so whole blocks of days are
# resampled together. Longer candles mean longer trades and longer blocks.
BLOCK_DAYS = {"2h": 7, "3h": 7, "4h": 7, "12h": 14, "1d": 28, "1w": 84, "1mo": 364}

# Close to the 2026-12-22 study (8 crypto, 10 forex, 12 stocks, 3 funds,
# 3 indices, 3 futures). That run's exact list was not saved; this one is.
BASELINE_UNIVERSE = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "AVAXUSDT",
    "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "EURGBP",
    "EURJPY", "EURCHF",
    "AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "META", "TSLA", "AMD", "NFLX", "INTC", "BA", "JPM",
    "SPY", "QQQ", "GLD", "SPX", "NDX", "DJI", "XAUUSD", "XAGUSD", "CL=F",
]


# ------------------------------------------------------------- versions
def rules_hash():
    h = hashlib.sha256()
    for f in RULE_FILES:
        p = ROOT / f
        h.update(f.encode())
        h.update(p.read_bytes().replace(b"\r\n", b"\n") if p.exists() else b"missing")
    return h.hexdigest()[:16]


def code_version():
    """Git commit, plus "+changes" when a rule file differs from it."""
    try:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--"]
                               + RULE_FILES, capture_output=True, text=True,
                               timeout=10).stdout.strip()
        return (head or "unknown") + ("+changes" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown"


# ------------------------------------------------------------- datasets
def _dir(*parts):
    d = Path(config.DATA_DIR, "research", *parts)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _rows(bars):
    return [[b["t"], b["o"], b["h"], b["l"], b["c"], b.get("v", 0)] for b in bars]


def fingerprint(bars):
    """SHA-256 of the candles exactly as used (time, open, high, low, close, volume)."""
    raw = json.dumps(_rows(bars), separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def save_dataset(symbol, interval, source, bars):
    fp = fingerprint(bars)
    did = "ds_" + fp[:20]
    meta = {"id": did, "sha256": fp, "symbol": symbol, "interval": interval,
            "source": source, "candles": len(bars), "start": bars[0]["t"] if bars else None,
            "end": bars[-1]["t"] if bars else None, "saved": time.time()}
    path = _dir("datasets") / f"{did}.json.gz"
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump({"meta": meta, "bars": _rows(bars)}, f, separators=(",", ":"))
        tmp.replace(path)
    return meta


def load_dataset(did):
    """(meta, candles). Refuses a file whose candles no longer match its name."""
    with gzip.open(_dir("datasets") / f"{did}.json.gz", "rt", encoding="utf-8") as f:
        d = json.load(f)
    bars = [dict(zip("tohlcv", r)) for r in d["bars"]]
    if fingerprint(bars) != d["meta"]["sha256"]:
        raise ValueError(f"dataset {did} was changed after it was saved")
    return d["meta"], bars


# ------------------------------------------------------------- statistics
def _day(t):
    return int(t // 86400)


def day_bootstrap(trades, runs=2000, seed=1, block=1):
    """Averages of R when whole blocks of `block` days are drawn with replacement."""
    by = {}
    for t in trades:
        by.setdefault(_day(t["opened"]) // block, []).append(t["r"])
    days = list(by.values())
    if len(days) < 5:           # too few days to say anything about a range
        return np.array([])
    sums = np.array([sum(v) for v in days])
    counts = np.array([len(v) for v in days])
    pick = np.random.default_rng(seed).integers(0, len(days), (runs, len(days)))
    return sums[pick].sum(axis=1) / counts[pick].sum(axis=1)


def holm(pvalues):
    """Holm-adjusted p-values, same order as given."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    out, running = [0.0] * m, 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvalues[i]))
        out[i] = running
    return out


def deflated_sharpe(rs, trial_sharpes):
    """Bailey and Lopez de Prado (2014). The chance that the true Sharpe of
    `rs` is above zero, after allowing for picking the best of
    len(trial_sharpes) tries and for skewed, fat-tailed results."""
    a = np.asarray(rs, float)
    n, trials = len(a), [s for s in trial_sharpes if s is not None]
    if n < 3 or len(trials) < 2 or a.std(ddof=1) <= 0:
        return None
    sr = a.mean() / a.std(ddof=1)
    z = (a - a.mean()) / a.std(ddof=0)
    skew, kurt = float((z ** 3).mean()), float((z ** 4).mean())
    nd, gamma, N = NormalDist(), 0.5772156649, len(trials)
    sd = float(np.std(trials, ddof=1))
    sr0 = sd * ((1 - gamma) * nd.inv_cdf(1 - 1 / N) + gamma * nd.inv_cdf(1 - 1 / (N * math.e)))
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if denom <= 0:
        return None
    return {"sharpe_per_trade": round(sr, 4), "luck_benchmark": round(sr0, 4),
            "dsr": round(nd.cdf((sr - sr0) * math.sqrt(n - 1) / math.sqrt(denom)), 4),
            "trials": N}


def judge(trades, marks=PASS_MARKS, seed=1, block=1):
    """One hypothesis: older part, newest part, day-clustered range and p-value."""
    ts = sorted(trades, key=lambda t: t["opened"])
    cut = int(len(ts) * marks["older_share"])
    old, new = ts[:cut], ts[cut:]
    out = {"trades": len(ts), "older": tm.metrics([t["r"] for t in old]),
           "newest": tm.metrics([t["r"] for t in new]),
           "all": tm.metrics([t["r"] for t in ts]) | {"by_day": tm.time_metrics(ts)},
           "split_at": new[0]["opened"] if new else None}
    boot = day_bootstrap(new, marks["bootstrap_runs"], seed, block)
    if len(new) >= 2 and len(boot):
        out["newest_ci95_days"] = [round(float(np.percentile(boot, 2.5)), 4),
                                   round(float(np.percentile(boot, 97.5)), 4)]
        out["p_value"] = round(float(((boot <= 0).sum() + 1) / (len(boot) + 1)), 5)
    else:
        out["newest_ci95_days"], out["p_value"] = None, 1.0
    return out


# ------------------------------------------------------------- the study
def _trade_row(asset, interval, t):
    spec = spec_for(asset)
    risk = abs(t["entry"] - t["stop"])
    cost_r = spec.round_trip_bp / 1e4 * t["entry"] / risk if risk else None
    return {"symbol": asset["symbol"], "interval": interval, "strategy": t["strategy"],
            "side": t["side"], "regime": t["regime"], "score": t["score"],
            "opened": t["opened"], "closed": t["closed"], "r": t["r"], "reason": t["reason"],
            "cost_r": round(cost_r, 4) if cost_r is not None else None}


def _costs(asset):
    s = spec_for(asset)
    return {"spread_bp": s.spread_bp, "slippage_bp": s.slippage_bp,
            "commission_bp": s.commission_bp, "round_trip_bp": s.round_trip_bp}


def _long_history(asset, interval, bars):
    """2h to 12h candles, which the live feed does not serve, and 1d."""
    from .. import feeds
    hours = STUDY_HOURS.get(interval)
    if asset["type"] == "crypto" and interval != "3h":      # Binance has no 3h
        for name, host in (("binance", "https://api.binance.com"),
                           ("binance.vision", "https://data-api.binance.vision")):
            try:
                return feeds._binance_pages(asset["symbol"], interval, bars, host)[-bars:], name
            except Exception:
                continue
        return [], "none"
    if interval == "1d":
        return feeds._yahoo(asset["yahoo"], "1d", bars, "10y"), "yahoo"
    rows, source = feeds.get_history(asset, "1h", bars * hours)
    return feeds._resample(rows, hours, 3600)[-bars:], source


def _fetch(asset, interval, bars):
    from .. import feeds
    get = _long_history if interval in STUDY_HOURS or interval == "1d" else feeds.get_history
    rows, source = get(asset, interval, bars)
    if interval in tm.SWING:        # as the live scanner does with damaged candles
        rows = [b for b in rows if _sound(b)]
    now = time.time()
    return [b for b in rows if b["t"] + STEP[interval] <= now], source


def _one_market(job):
    """The simulated trades of one market and candle size."""
    asset, iv, rows, source = job
    found = tm.find_trades(asset, rows, iv, source)
    mine = []
    for s in sorted({t["strategy"] for t in found}):
        mine += tm.one_at_a_time(found, {s})     # one open trade per market and setup
    return [_trade_row(asset, iv, t) for t in mine]


def _each_market(jobs, workers):
    """Results in the order of `jobs`, whatever finishes first."""
    if workers <= 1:
        yield from map(_one_market, jobs)
        return
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(workers) as pool:
        yield from pool.map(_one_market, jobs)


def run_study(symbols=None, intervals=("1h",), bars=3000, *, name="", seed=1,
              datasets=None, store=None, progress=print, marks=None, rerun_of=None,
              workers=1):
    """Run, judge and store a study. `datasets` ({"SYMBOL|interval": id}) makes
    it use saved candles instead of fetching new ones."""
    from .store import get_store
    store = store or get_store()
    marks = dict(marks or PASS_MARKS)
    symbols = list(symbols or BASELINE_UNIVERSE)
    started = time.time()
    used, skipped, trades, jobs = [], [], [], []
    for iv in intervals:
        for sym in symbols:
            asset = asset_of(sym)
            if not asset:
                skipped.append({"symbol": sym, "interval": iv, "why": "not on the watchlist"})
                continue
            key = f"{sym}|{iv}"
            if datasets is not None:
                if key not in datasets:
                    continue
                meta, rows = load_dataset(datasets[key])
                source = meta["source"]
            else:
                try:
                    rows, source = _fetch(asset, iv, bars)
                except Exception as e:      # one bad market must not stop the study
                    skipped.append({"symbol": sym, "interval": iv, "why": f"fetch failed: {e}"})
                    continue
                if source not in REAL_SOURCES or not rows:
                    skipped.append({"symbol": sym, "interval": iv,
                                    "why": f"no real history (source: {source})"})
                    continue
                meta = save_dataset(sym, iv, source, rows)
            bad = tm._check(rows, source)
            if bad:
                skipped.append({"symbol": sym, "interval": iv, "why": bad})
                continue
            quality = data_health.inspect(asset, rows, STEP[iv], now=rows[-1]["t"] + STEP[iv])
            used.append(meta | {"costs": _costs(asset), "quality": {
                k: quality[k] for k in ("duplicates", "conflicting", "damaged", "off_schedule",
                                        "missing", "maybe_missing")}})
            jobs.append((asset, iv, rows, source))
    for (asset, iv, rows, source), mine in zip(jobs, _each_market(jobs, workers)):
        trades += mine
        progress(f"{iv} {asset['symbol']}: {len(rows)} candles from {source}, {len(mine)} trades")

    hyps = []
    for iv in intervals:
        for s in sorted({t["strategy"] for t in trades if t["interval"] == iv}):
            group = [t for t in trades if t["interval"] == iv and t["strategy"] == s]
            hyps.append({"interval": iv, "strategy": s}
                        | judge(group, marks, seed, BLOCK_DAYS.get(iv, 1)))
    adj = holm([h["p_value"] for h in hyps])
    sharpes = [h["all"].get("sharpe_per_trade") for h in hyps]
    for h, p in zip(hyps, adj):
        group = [t["r"] for t in trades if t["interval"] == h["interval"]
                 and t["strategy"] == h["strategy"]]
        h["p_holm"] = round(p, 5)
        h["deflated_sharpe"] = deflated_sharpe(group, sharpes)
        o, n = h["older"].get("expectancy_r"), h["newest"].get("expectancy_r")
        ci = h["newest_ci95_days"]
        h["checks"] = {
            "older_positive": bool(o is not None and o > 0),
            "newest_positive": bool(n is not None and n > 0),
            "newest_range_above_zero": bool(ci and ci[0] > 0),
            "enough_newest_trades": h["newest"].get("trades", 0) >= marks["min_newest_trades"],
            "significant_after_holm": p < marks["alpha"],
            "deflated_sharpe_ok": bool(h["deflated_sharpe"]
                                       and h["deflated_sharpe"]["dsr"] >= marks["dsr_min"]),
        }
        h["passes"] = all(h["checks"].values())
        h["decay_r"] = round(n - o, 4) if o is not None and n is not None else None

    by_interval = {}
    for iv in intervals:
        g = [t for t in trades if t["interval"] == iv]
        costs = [t["cost_r"] for t in g if t["cost_r"] is not None]
        by_interval[iv] = tm.metrics([t["r"] for t in g]) | {
            "by_day": tm.time_metrics(g),
            "avg_cost_r": round(float(np.mean(costs)), 4) if costs else None,
            "markets": len({t["symbol"] for t in g})}
    passing = [f"{h['strategy']} {h['interval']}" for h in hyps if h["passes"]]
    results = {"by_interval": by_interval, "hypotheses": hyps, "passing": passing}
    rec = {
        "id": new_id("exp"), "schema": SCHEMA, "kind": "study", "name": name,
        "created": time.time(), "code_version": code_version(), "rules_hash": rules_hash(),
        "seed": seed, "pass_marks": marks, "assumptions": tm.ASSUMPTIONS
        + (tm.SWING_ASSUMPTIONS if tm.SWING & set(intervals) else []),
        "parameters": {"symbols": symbols, "intervals": list(intervals), "bars": bars,
                       "one_open_trade_per": "market and setup",
                       "warmup_candles": tm.WARMUP,
                       "block_days": {iv: BLOCK_DAYS.get(iv, 1) for iv in intervals}},
        "datasets": used, "skipped": skipped, "results": results,
        "results_sha256": hashlib.sha256(json.dumps(results, sort_keys=True).encode())
        .hexdigest(),
        "verdict": (f"{len(passing)} of {len(hyps)} setups passed: " + ", ".join(passing))
        if passing else f"none of {len(hyps)} setups passed",
        "rerun_of": rerun_of, "seconds": round(time.time() - started, 1),
    }
    path = _dir("experiments") / f"{rec['id']}.trades.json.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(trades, f, separators=(",", ":"))
    rec["trades_file"] = path.name
    store.add_experiment(rec)
    store.event(rec["id"], "research", rec["verdict"],
                {"code_version": rec["code_version"], "rules_hash": rec["rules_hash"]})
    return rec


def rerun(eid, store=None, progress=print, workers=1):
    """Repeat a study on its saved candles; report whether results match."""
    from .store import get_store
    store = store or get_store()
    old = store.experiment(eid)
    if not old:
        raise KeyError(f"no experiment {eid}")
    ds = {f"{d['symbol']}|{d['interval']}": d["id"] for d in old["datasets"]}
    p = old["parameters"]
    new = run_study(p["symbols"], p["intervals"], p["bars"], name=old["name"],
                    seed=old["seed"], datasets=ds, store=store, progress=progress,
                    marks=old["pass_marks"], rerun_of=eid, workers=workers)
    same = new["results_sha256"] == old["results_sha256"]
    note = {"identical": same, "same_rules": new["rules_hash"] == old["rules_hash"]}
    if not same and note["same_rules"]:
        note["warning"] = "same rules and candles gave different results: investigate"
    elif not same:
        note["warning"] = "the rule files changed since the original run"
    return new | {"comparison": note}


def import_studies(folder, store=None):
    """Copy the records of studies kept in another data folder. Nothing already
    here is changed; candles and trades stay in that folder."""
    from .store import Store, get_store
    path = Path(folder) / "chronos_v2.db"
    if not path.is_file():
        raise FileNotFoundError(f"no chronos_v2.db in {folder}")
    store, src, new = store or get_store(), Store(path), []
    for e in reversed(src.experiments(1000)):
        if not store.experiment(e["id"]):
            new.append(store.add_experiment(src.experiment(e["id"])
                                            | {"imported_from": str(folder)}))
    return new


# ------------------------------------------------------------- dashboard
def catalogue(store, limit=50):
    """Saved studies, newest first, and whether a repeat gave the same result."""
    out, sums = [], {}
    for row in store.experiments(limit):
        rec = store.experiment(row["id"])
        sums[rec["id"]] = rec["results_sha256"]
        out.append({k: rec.get(k) for k in ("id", "name", "created", "verdict", "code_version",
                                            "rules_hash", "seed", "rerun_of", "seconds")}
                   | {"markets": len({d["symbol"] for d in rec["datasets"]}),
                      "same_rules_now": rec["rules_hash"] == rules_hash(),
                      "trades": sum(m.get("trades", 0)
                                    for m in rec["results"]["by_interval"].values())})
    for r in out:
        of = r["rerun_of"]
        r["repeat_matches"] = None if of not in sums else sums[of] == sums[r["id"]]
    return out


def _trades_file(rec):
    """The saved trades of a study, only when they lie in the data folder."""
    home, name = Path(config.DATA_DIR).resolve(), Path(str(rec.get("trades_file"))).name
    folders = [home]
    if rec.get("imported_from"):
        folders.append(Path(rec["imported_from"]).resolve())
    for f in folders:
        path = f / "research" / "experiments" / name
        if f.is_relative_to(home) and path.is_file():
            return path
    return None


def curve(rec, points=240):
    """All simulated trades added up by closing time, in R, or [] without the file.
    Trades of many markets overlap, so this is not what one account would earn."""
    path = _trades_file(rec)
    if not path:
        return []
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            done = sorted((t["closed"], t["r"]) for t in json.load(f))
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        return []
    if not done:
        return []
    total = np.cumsum([r for _, r in done])
    keep = sorted({int(i) for i in np.linspace(0, len(done) - 1, min(points, len(done)))})
    return [{"t": done[i][0], "r": round(float(total[i]), 2)} for i in keep]


def details(eid, store):
    """One study for the Research Lab: every number is from the saved record."""
    rec = store.experiment(eid)
    if not rec:
        return None
    ds = rec["datasets"]
    keep = ("id", "name", "created", "verdict", "code_version", "rules_hash", "seed", "rerun_of",
            "seconds", "pass_marks", "assumptions", "parameters", "skipped", "results_sha256")
    return {k: rec.get(k) for k in keep} | {
        "by_interval": rec["results"]["by_interval"],
        "setups": sorted(({k: h.get(k) for k in (
            "interval", "strategy", "trades", "older", "newest", "newest_ci95_days", "p_holm",
            "deflated_sharpe", "decay_r", "checks", "passes")} for h in
            rec["results"]["hypotheses"]), key=lambda h: -(h["newest"].get("expectancy_r") or -99)),
        "data": [{k: d.get(k) for k in ("symbol", "interval", "source", "candles", "start", "end",
                                        "id", "costs")} for d in ds],
        "from": min((d["start"] for d in ds), default=None),
        "to": max((d["end"] for d in ds), default=None),
        "same_rules_now": rec["rules_hash"] == rules_hash(), "curve": curve(rec)}


# ------------------------------------------------------------- look-ahead
def _bend(bars, cut, k):
    """The same candles, with every price from `cut` on multiplied by k."""
    return bars[:cut] + [dict(b, o=b["o"] * k, h=b["h"] * k, l=b["l"] * k, c=b["c"] * k)
                         for b in bars[cut:]]


def _decisions(asset, bars, interval, source, cut):
    return {(t["signal_i"], t["strategy"], t["side"], t["entry_i"], round(t["entry"], 10),
             round(t["stop"], 10), round(t["target"], 10))
            for t in tm.find_trades(asset, bars, interval, source) if t["entry_i"] < cut}


def lookahead_check(asset, bars, interval, source, spots=20):
    """Change the candles after some moment and run the Time Machine again.
    Decisions made before it (signal, side, entry candle, stop, target) must
    stay the same; any that moves has seen the future.

    One moment two thirds of the way in, with everything before it compared,
    finds setups that look far ahead. `spots` more moments, compared closely
    with prices bent up and then down, find those that peek a candle or two."""
    n, before, after = len(bars), 15, 8
    cut = tm.WARMUP + (n - tm.WARMUP) * 2 // 3
    jobs = [(0, n, cut, (1.8,))]
    lo, hi = tm.WARMUP + before, n - after
    for c in sorted({int(x) for x in np.linspace(lo, hi, spots)}) if spots and hi > lo else []:
        jobs.append((c - lo, c + after, c, (1.2, 0.8)))
    compared, seen, by = 0, set(), {}
    for start, end, c, bends in jobs:
        part, at = bars[start:end], c - start
        real = _decisions(asset, part, interval, source, at)
        compared += len(real)
        seen |= {k[1] for k in real}
        for k in bends:
            for d in real ^ _decisions(asset, _bend(part, at, k), interval, source, at):
                by[d[1]] = by.get(d[1], 0) + 1
    return {"ok": not by, "moments": len(jobs), "decisions_compared": compared,
            "strategies_seen": sorted(seen), "mismatches_by_strategy": by}


# ------------------------------------------------------------- terminal
def _summary(rec):
    lines = [f"{rec['id']}  {rec['name'] or ''}  rules {rec['rules_hash']}  "
             f"code {rec['code_version']}  seed {rec['seed']}", rec["verdict"]]
    for iv, m in rec["results"]["by_interval"].items():
        lines.append(f"  {iv}: {m.get('trades', 0)} trades on {m.get('markets', 0)} markets, "
                     f"average {m.get('expectancy_r')}R after costs "
                     f"(95% {m.get('expectancy_ci95')}), costs about {m.get('avg_cost_r')}R")
    for h in sorted(rec["results"]["hypotheses"], key=lambda h: h["p_value"])[:8]:
        d = h.get("deflated_sharpe") or {}
        lines.append(f"    {h['interval']:>4} {h['strategy']:<22} n={h['trades']:<5} "
                     f"old {h['older'].get('expectancy_r')} new {h['newest'].get('expectancy_r')} "
                     f"p={h['p_value']} holm={h['p_holm']} dsr={d.get('dsr')} "
                     f"{'PASS' if h['passes'] else '-'}")
    if rec.get("comparison"):
        lines.append(f"  compared with {rec['rerun_of']}: {rec['comparison']}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m chronos_trader.core.research")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("study")
    s.add_argument("--symbols", default="", help="comma list; default: the baseline 39")
    s.add_argument("--intervals", default="1h")
    s.add_argument("--bars", type=int, default=3000)
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--name", default="")
    s.add_argument("--workers", type=int, default=1, help="markets studied at the same time")
    sub.add_parser("list")
    for c in ("show", "rerun"):
        x = sub.add_parser(c)
        x.add_argument("id")
        if c == "rerun":
            x.add_argument("--workers", type=int, default=1)
    sub.add_parser("import").add_argument("folder")
    a = ap.parse_args(argv)
    if a.cmd == "study":
        rec = run_study([x for x in a.symbols.split(",") if x] or None,
                        [x for x in a.intervals.split(",") if x], a.bars,
                        name=a.name, seed=a.seed, workers=a.workers)
        print(_summary(rec))
    elif a.cmd == "rerun":
        print(_summary(rerun(a.id, workers=a.workers)))
    elif a.cmd == "import":
        new = import_studies(a.folder)
        print(f"{len(new)} studies added" + (": " + ", ".join(new) if new else ""))
    elif a.cmd == "show":
        from .store import get_store
        rec = get_store().experiment(a.id)
        print(_summary(rec) if rec else f"no experiment {a.id}")
    else:
        from .store import get_store
        for r in get_store().experiments():
            print(f"{r['id']}  {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['created']))}"
                  f"  {r['code_version']}  {r['verdict']}")


if __name__ == "__main__":
    main()
