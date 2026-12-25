"""
How good are the council's votes, really?

Every model's vote is written down when it is made and scored later against
the real candle at the end of its horizon. From that come accuracy, Brier
score, calibration, drift and agreement.

The model that votes (the champion) does not change by itself. A copy (the
challenger) learns from resolved predictions and is scored on predictions it
made BEFORE learning from them. It replaces the champion only when you say so,
and only when the evidence allows it.

After a promotion the old champion keeps forecasting beside the new one, without
a vote, so its record shows whether the change helped. rollback() puts it back.
"""
import json
import math
import shutil
import time
from pathlib import Path

import numpy as np

from .. import chronos_brain, config
from . import decline, marketdata
from .contracts import new_id
from .instruments import asset_of
from .marketdata import STEP
from .timemachine import wilson

HORIZON_BARS = 6
MIN_N = 100                 # below this a score is shown as "not enough data"
PROMOTE_N = 300
NOT_VOTING = {"council", "chronos_challenger", "chronos_previous", "forecaster", "news_v2"}
CHALLENGER_PATH = config.DATA_DIR / "chronos_challenger.json"


class Intelligence:
    def __init__(self, store):
        self.store = store
        if not CHALLENGER_PATH.exists() and chronos_brain.BRAIN_PATH.exists():
            shutil.copy2(chronos_brain.BRAIN_PATH, CHALLENGER_PATH)
        self.challenger = chronos_brain.ChronosBrain(CHALLENGER_PATH)
        self.previous = self._previous()
        self._inputs = (None, None)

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
            old = self.previous
            if old:
                probs["chronos_previous"] = old.predict(feats)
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
            wait = 5 * step if g["interval"] == "1d" else step      # weekends and holidays
            bar = None
            if asset:
                snap = load(asset, g["interval"], 300, now)
                if not snap.simulated:
                    bar = next((b for b in snap.bars if end <= b["t"] + step <= end + wait), None)
            if bar is None:
                if now - end < max(2 * 86400, wait) and asset:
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
        q = ("SELECT model, prob, went_up, regime, group_id, ts, horizon FROM predictions "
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
                "horizon": f"{HORIZON_BARS} candles", "champion": self.compare(groups),
                "inputs": self.inputs(len(groups)), "rollback": self.rollback_state(groups)}

    def inputs(self, resolved):
        """Shifts in what the models are fed; worked out again only when new
        forecasts were marked."""
        if self._inputs[0] != resolved:
            with self.store.db() as c:
                rows = c.execute("SELECT ts, horizon, features FROM predictions WHERE model='council' AND "
                                 "went_up IS NOT NULL ORDER BY ts DESC LIMIT 2000").fetchall()
            self._inputs = (resolved, decline.shifted_inputs(
                *decline.load_features(rows[::-1])))
        return self._inputs[1]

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
               "enough_data": n >= MIN_N, "drift": decline.drift(rows), "regimes": {}}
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
                     if m not in NOT_VOTING]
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
        diff, y, ch, block = [], [], [], []
        for g in groups.values():
            a, b = g.get("chronos"), g.get("chronos_challenger")
            if a and b and a["ts"] >= since:
                w = a["went_up"]
                diff.append((a["prob"] - w) ** 2 - (b["prob"] - w) ** 2)
                y.append(w)
                ch.append((b["prob"] - w) ** 2)
                block.append(int(a["ts"] // max(1, a["horizon"])))
        n = len(diff)
        out = {"n": n, "needed": PROMOTE_N, "improvement": None, "ci95": None,
               "can_promote": False, "why": f"{n} of {PROMOTE_N} shared predictions so far"}
        if n < 2:
            return out
        d = np.array(diff)
        # forecasts made in the same hours are one piece of evidence, not many
        _, se, blocks = decline.average(diff, block)
        if blocks < decline.MIN_BLOCKS:
            if n >= PROMOTE_N:
                out["why"] = "all shared forecasts come from the same few hours"
            return out
        lo, hi = float(d.mean() - 1.96 * se), float(d.mean() + 1.96 * se)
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
        now, b = time.time(), chronos_brain.BRAIN
        old = self._keep_champion(now)
        with b.lock:
            b.w = dict(self.challenger.w)
            b.samples_trained = self.challenger.samples_trained
        b.save()
        self.store.kv_set("champion_since", now)
        self.store.kv_set("promotions", self._promotions() + [{"at": now, "previous": old}])
        self.previous = self._previous()
        self.store.event("system", "learning", "challenger promoted to champion", c)
        return True, "the challenger now votes; the old model was kept as a backup"

    # ------------------------------------------------------------ rollback
    @staticmethod
    def _keep_champion(now):
        """Save the voting model beside itself; returns the file name."""
        b = chronos_brain.BRAIN
        b.save()                              # the file must be what votes now
        path = chronos_brain.BRAIN_PATH
        kept = path.with_suffix(f".{int(now * 1000)}.bak.json")
        shutil.copy2(path, kept)
        return kept.name

    def _promotions(self):
        return self.store.kv_get("promotions", [])

    def _previous(self):
        """The model the last promotion replaced, or None when it cannot be used."""
        done = self._promotions()
        if not done:
            return None
        path = chronos_brain.BRAIN_PATH.parent / Path(str(done[-1].get("previous"))).name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            w = data["w"]
            ok = data["features"] == chronos_brain.FEATURES and set(w) >= set(data["features"]) \
                and all(math.isfinite(float(x)) for x in w.values())
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not ok:
            return None
        old = chronos_brain.ChronosBrain(path)
        old.w = {k: float(w[k]) for k in chronos_brain.FEATURES}      # exactly as saved
        return old

    def rollback_state(self, groups):
        done = self._promotions()
        if not done:
            return {"possible": False, "why": "the challenger was never promoted", "n": 0}
        usable = self._previous() is not None
        out = {"possible": usable, "promoted_at": done[-1]["at"], "n": 0,
               "why": "" if usable else "the saved old model is missing or damaged",
               "gain": None, "z": None}
        gain, block = [], []
        for g in groups.values():
            a, b = g.get("chronos"), g.get("chronos_previous")
            if a and b and a["ts"] >= done[-1]["at"]:
                w = a["went_up"]
                gain.append((b["prob"] - w) ** 2 - (a["prob"] - w) ** 2)
                block.append(int(a["ts"] // max(1, a["horizon"])))
        out["n"] = len(gain)
        mean, se, blocks = decline.average(gain, block)
        if len(gain) >= MIN_N and blocks >= decline.MIN_BLOCKS:
            out.update(gain=round(mean, 5), z=decline._z(decline.ratio(mean, se)))
        return out

    def rollback(self):
        """Owner action: the model from before the last promotion votes again."""
        done, old = self._promotions(), self._previous()
        if not done:
            return False, "the challenger was never promoted"
        if old is None:
            return False, "the saved old model is missing or damaged; nothing was changed"
        now, b = time.time(), chronos_brain.BRAIN
        kept = self._keep_champion(now)       # the one being replaced is kept too
        with b.lock:
            for k in ("w", "samples_trained", "live_feedback", "correct", "total_scored"):
                v = getattr(old, k)
                setattr(b, k, dict(v) if k == "w" else v)
        b.save()
        self.store.kv_set("champion_since", now)
        self.store.kv_set("promotions", done[:-1])
        self.previous = self._previous()
        self.store.event("system", "learning", "promotion undone: the previous champion votes again",
                         {"restored": done[-1]["previous"], "kept": kept})
        return True, "the previous model votes again; the replaced one was kept as a backup"
