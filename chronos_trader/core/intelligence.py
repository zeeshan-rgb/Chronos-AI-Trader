"""
How good are the council's votes, really?

Every model's vote is written down when it is made and scored later against
the real candle at the end of its horizon. From that come accuracy, Brier
score, calibration, drift and agreement.

The model that votes (the champion) does not change by itself. A copy (the
challenger) learns from resolved predictions and is scored on predictions it
made BEFORE learning from them. It replaces the champion only when you say so,
and only when the evidence allows it.
"""
import json
import math
import shutil
import time

import numpy as np

from .. import chronos_brain, config
from . import marketdata
from .contracts import new_id
from .instruments import asset_of
from .marketdata import STEP
from .timemachine import wilson

HORIZON_BARS = 6
MIN_N = 100                 # below this a score is shown as "not enough data"
PROMOTE_N = 300
CHALLENGER_PATH = config.DATA_DIR / "chronos_challenger.json"


class Intelligence:
    def __init__(self, store):
        self.store = store
        if not CHALLENGER_PATH.exists() and chronos_brain.BRAIN_PATH.exists():
            shutil.copy2(chronos_brain.BRAIN_PATH, CHALLENGER_PATH)
        self.challenger = chronos_brain.ChronosBrain(CHALLENGER_PATH)

    # ------------------------------------------------------------- record
    def record(self, verdict):
        """Write down every vote of one council verdict (real data only)."""
        if not (verdict.get("data") or {}).get("ok"):
            return False
        sym, iv = verdict["symbol"], verdict["interval"]
        now, v = time.time(), verdict["verdict"]
        horizon = HORIZON_BARS * STEP[iv]
        probs = {}
        for name, m in verdict["members"].items():
            if m.get("score") is not None and not (m.get("detail") or {}).get("reused"):
                probs[name] = (m["score"], (m["score"] + 100) / 200)
        det = (verdict["members"].get("chronos") or {}).get("detail") or {}
        if "prob_up" in det:
            probs["chronos"] = (probs["chronos"][0], float(det["prob_up"]))
        feats = verdict.get("features") or {}
        if feats:
            probs["chronos_challenger"] = self.challenger.predict(feats)
        up = v["direction"] == "UP"
        probs["council"] = (v["confidence"] * (1 if up else -1),
                            0.5 + (0.5 if up else -0.5) * v["confidence"] / 100)
        regime = (v.get("regime") or {}).get("name", "")
        group = new_id("pred")
        with self.store.db() as c:
            if c.execute("SELECT 1 FROM predictions WHERE symbol=? AND interval=? AND "
                         "resolved IS NULL LIMIT 1", (sym, iv)).fetchone():
                return False           # one open question per market: no overlap
            c.executemany(
                "INSERT INTO predictions(ts,symbol,interval,regime,model,score,prob,price,"
                "horizon,group_id,features) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(now, sym, iv, regime, n, s, min(0.99, max(0.01, p)), verdict["price"],
                  horizon, group, json.dumps(feats) if n == "council" else None)
                 for n, (s, p) in probs.items()])
        return True

    # ------------------------------------------------------------ resolve
    def resolve(self, now=None, load=marketdata.load):
        """Score every prediction whose horizon has passed. Returns the lessons."""
        now = time.time() if now is None else now
        with self.store.db() as c:
            due = [dict(r) for r in c.execute(
                "SELECT group_id, symbol, interval, ts, horizon, price, prob, features FROM "
                "predictions WHERE resolved IS NULL AND model='council' AND ts+horizon<=?",
                (now,))]
        lessons = []
        for g in due:
            asset, step = asset_of(g["symbol"]), STEP[g["interval"]]
            end = g["ts"] + g["horizon"]
            bar = None
            if asset:
                snap = load(asset, g["interval"], 300, now)
                if not snap.simulated:
                    bar = next((b for b in snap.bars if end <= b["t"] + step <= end + step), None)
            if bar is None:
                if now - end < 2 * 86400 and asset:
                    continue            # the market may be closed or the feed down
                self._store_result(g["group_id"], now, None, None)
                continue
            move = bar["c"] / g["price"] - 1
            went_up = None if move == 0 else move > 0
            self._store_result(g["group_id"], now, went_up, move * 100)
            if went_up is not None:
                feats = json.loads(g["features"] or "{}")
                if feats:
                    self.challenger.feedback(feats, went_up, g["prob"] >= 0.5)
                lessons.append({"symbol": g["symbol"], "up": went_up, "move_pct": move * 100,
                                "said_up": g["prob"] >= 0.5})
        return lessons

    def _store_result(self, group, now, went_up, move):
        with self.store.db() as c:
            c.execute("UPDATE predictions SET resolved=?, went_up=?, move_pct=? WHERE group_id=?",
                      (now, None if went_up is None else int(went_up), move, group))

    def _rows(self, model=None):
        q = ("SELECT model, prob, went_up, regime, group_id, ts FROM predictions "
             "WHERE went_up IS NOT NULL")
        with self.store.db() as c:
            return [dict(r) for r in c.execute(
                q + (" AND model=?" if model else "") + " ORDER BY ts",
                (model,) if model else ())]

    # ------------------------------------------------------------- report
    def report(self):
        by, groups = {}, {}
        for r in self._rows():
            by.setdefault(r["model"], []).append(r)
            groups.setdefault(r["group_id"], {})[r["model"]] = r
        with self.store.db() as c:
            waiting = c.execute("SELECT COUNT(DISTINCT group_id) FROM predictions WHERE "
                                "resolved IS NULL").fetchone()[0]
        return {"models": {m: self._score(v) for m, v in sorted(by.items())},
                "agreement": self._agreement(groups), "resolved": len(groups),
                "waiting": waiting, "min_n": MIN_N,
                "horizon": f"{HORIZON_BARS} candles", "champion": self.compare(groups)}

    @staticmethod
    def _score(rows):
        p = np.array([r["prob"] for r in rows])
        y = np.array([r["went_up"] for r in rows], float)
        n, hit = len(p), (p >= 0.5) == (y > 0.5)
        base = y.mean()
        brier = float(((p - y) ** 2).mean())
        ref = float(base * (1 - base))
        bins = []
        for lo in np.arange(0, 1, 0.1):
            k = (p >= lo) & (p < lo + 0.1)
            if k.any():
                bins.append({"said": round(float(p[k].mean()), 3),
                             "happened": round(float(y[k].mean()), 3), "n": int(k.sum())})
        out = {"n": n, "accuracy": round(float(hit.mean()), 4),
               "accuracy_ci95": wilson(int(hit.sum()), n), "brier": round(brier, 4),
               "brier_of_base_rate": round(ref, 4),
               "skill": round(1 - brier / ref, 4) if ref > 0 else None,
               "log_loss": round(float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean()), 4),
               "calibration": bins,
               "calibration_error": round(sum(b["n"] * abs(b["said"] - b["happened"])
                                              for b in bins) / n, 4),
               "enough_data": n >= MIN_N, "drift": None, "regimes": {}}
        if n >= 200:
            e = (p - y) ** 2
            old, new = e[:-100], e[-100:]
            z = (new.mean() - old.mean()) / math.sqrt(
                old.var(ddof=1) / len(old) + new.var(ddof=1) / 100 + 1e-12)
            out["drift"] = {"z": round(float(z), 2), "worse": bool(z > 2)}
        for reg in {r["regime"] for r in rows if r["regime"]}:
            k = np.array([r["regime"] == reg for r in rows])
            out["regimes"][reg] = {"n": int(k.sum()), "accuracy": round(float(hit[k].mean()), 4)}
        return out

    @staticmethod
    def _agreement(groups):
        out = {"strong": [0, 0], "split": [0, 0]}
        for g in groups.values():
            c = g.get("council")
            votes = [r["prob"] >= 0.5 for m, r in g.items()
                     if m not in ("council", "chronos_challenger")]
            if not c or len(votes) < 2:
                continue
            up = c["prob"] >= 0.5
            key = "strong" if votes.count(up) / len(votes) >= 0.8 else "split"
            out[key][0] += 1
            out[key][1] += int(up == bool(c["went_up"]))
        return {k: {"n": n, "accuracy": round(h / n, 4) if n else None}
                for k, (n, h) in out.items()}

    # ---------------------------------------------- champion and challenger
    def compare(self, groups=None):
        if groups is None:
            groups = {}
            for r in self._rows():
                groups.setdefault(r["group_id"], {})[r["model"]] = r
        since = self.store.kv_get("champion_since", 0)
        diff, y, ch = [], [], []
        for g in groups.values():
            a, b = g.get("chronos"), g.get("chronos_challenger")
            if a and b and a["ts"] >= since:
                w = a["went_up"]
                diff.append((a["prob"] - w) ** 2 - (b["prob"] - w) ** 2)
                y.append(w)
                ch.append((b["prob"] - w) ** 2)
        n = len(diff)
        out = {"n": n, "needed": PROMOTE_N, "improvement": None, "ci95": None,
               "can_promote": False, "why": f"{n} of {PROMOTE_N} shared predictions so far"}
        if n < 2:
            return out
        d = np.array(diff)
        se = d.std(ddof=1) / math.sqrt(n)
        lo, hi = d.mean() - 1.96 * se, d.mean() + 1.96 * se
        out.update(improvement=round(float(d.mean()), 5), ci95=[round(lo, 5), round(hi, 5)])
        if n >= PROMOTE_N:
            base = np.mean(y) * (1 - np.mean(y))
            if lo <= 0:
                out["why"] = "the challenger is not clearly better"
            elif np.mean(ch) >= base:
                out["why"] = "better than the champion, but no better than guessing"
            else:
                out.update(can_promote=True, why="better on predictions made before learning")
        return out

    def promote(self):
        """Owner action. Refused unless the evidence allows it."""
        c = self.compare()
        if not c["can_promote"]:
            return False, c["why"]
        champ = chronos_brain.BRAIN_PATH
        if champ.exists():
            shutil.copy2(champ, champ.with_suffix(f".{int(time.time())}.bak.json"))
        b = chronos_brain.BRAIN
        with b.lock:
            b.w = dict(self.challenger.w)
            b.samples_trained = self.challenger.samples_trained
        b.save()
        self.store.kv_set("champion_since", time.time())
        self.store.event("system", "learning", "challenger promoted to champion", c)
        return True, "the challenger now votes; the old model was kept as a backup"
