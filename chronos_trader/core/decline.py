"""
Is something that used to work getting worse?

Watches the council members' forecasts and the results of each setup. It only
reports and rings an alert: no model, weight or setup is changed or switched off.

Forecasts made at the same time, and trades closed on the same day, tend to be
right or wrong together. They are counted as one block, so fifty markets falling
in one hour are not fifty proofs.

z is the size of a change measured in its own uncertainty. The screens mark 2 or
more; an alert needs 3, because many things are checked again and again.
"""
import json
import math

import numpy as np

MARK_Z, ALERT_Z = 2.0, 3.0
MIN_BLOCKS = 5               # separate blocks of time needed on each side
RECENT = 100                 # newest forecasts compared with the ones before
MIN_TRADES, RECENT_TRADES = 20, 20
SHIFT = 0.25                 # usual limit for a large population shift (PSI)


def average(values, blocks):
    """(mean, standard error, number of blocks), blocks counted as one unit."""
    v, b = np.asarray(values, float), np.asarray(blocks)
    n, names = len(v), np.unique(b)
    if n == 0:
        return 0.0, math.inf, 0
    g, m = len(names), float(v.mean())
    if g < 2:
        return m, math.inf, g
    sums = np.array([(v[b == k] - m).sum() for k in names])
    together = math.sqrt(float((sums ** 2).sum()) * g / (g - 1)) / n
    # never surer than if every value were separate
    return m, max(together, float(v.std(ddof=1)) / math.sqrt(n)), g


def ratio(gap, se):
    """The gap in units of its uncertainty; certain when there is none."""
    if abs(gap) < 1e-12:
        return 0.0
    return gap / se if se > 1e-12 else math.copysign(99.0, gap)


def change(old, old_blocks, new, new_blocks):
    """z of new minus old, or None while there is too little to compare."""
    a, sa, ga = average(old, old_blocks)
    b, sb, gb = average(new, new_blocks)
    if min(ga, gb) < MIN_BLOCKS:
        return None
    return ratio(b - a, math.hypot(sa, sb))


def _z(z):
    return max(-99.0, min(99.0, round(float(z), 2)))


# ------------------------------------------------------------- forecasts
def drift(rows):
    """Newest forecasts against the older ones, by Brier score (lower is better).
    Each row needs ts, horizon, prob and went_up, oldest first."""
    if len(rows) < 2 * RECENT:
        return None
    k = max(RECENT, len(rows) // 4)
    err = [(r["prob"] - r["went_up"]) ** 2 for r in rows]
    block = [int(r["ts"] // max(1, r["horizon"])) for r in rows]
    z = change(err[:-k], block[:-k], err[-k:], block[-k:])
    if z is None:
        return None
    return {"z": _z(z), "worse": z > MARK_Z, "alert": z > ALERT_Z, "recent": k,
            "before": round(float(np.mean(err[:-k])), 4), "now": round(float(np.mean(err[-k:])), 4)}


def shifted_inputs(features, blocks):
    """Which of the model's inputs look different from before (PSI, five bands).
    A shift is a warning to look, not proof that forecasts got worse."""
    if len(features) < 2 * RECENT:
        return None
    k, out = max(RECENT, len(features) // 4), []
    if min(len(set(blocks[:-k])), len(set(blocks[-k:]))) < MIN_BLOCKS:
        return None              # a few hours always look different from the rest
    for name in sorted({n for f in features for n in f} - {"bias"}):
        v = np.array([float(f.get(name, 0.0)) for f in features])
        old, new = v[:-k], v[-k:]
        cuts = np.unique(np.quantile(old, (0.2, 0.4, 0.6, 0.8)))
        a, b = (np.bincount(np.searchsorted(cuts, x), minlength=len(cuts) + 1) for x in (old, new))
        p, q = ((c + 0.5) / (c.sum() + 0.5 * len(c)) for c in (a, b))
        out.append((round(float(((q - p) * np.log(q / p)).sum()), 3), name))
    out.sort(reverse=True)
    return {"checked": len(out), "recent": k,
            "shifted": [{"input": n, "psi": s} for s, n in out if s > SHIFT]}


# ------------------------------------------------------------- setups
def setups(trades, study=lambda strategy: None):
    """One row per setup. `trades` need strategy, r_multiple and closed_at.
    `study(strategy)` gives its saved study result, or None."""
    by, out = {}, []
    for t in sorted(trades, key=lambda t: t["closed_at"]):
        if t["r_multiple"] is not None:
            by.setdefault(t["strategy"], []).append(t)
    for name, ts in sorted(by.items()):
        r, day = [t["r_multiple"] for t in ts], [int(t["closed_at"] // 86400) for t in ts]
        m, se, g = average(r, day)
        row = {"strategy": name, "trades": len(r), "average_r": round(m, 3), "state": "ok",
               "z": None, "alert": False, "why": "nothing unusual"}
        out.append(row)
        if len(r) < MIN_TRADES or g < MIN_BLOCKS:
            row.update(state="too few", why=f"needs {MIN_TRADES} closed trades on "
                                            f"{MIN_BLOCKS} different days")
            continue
        found = [(ratio(-m, se), "losing", f"it loses {-m:.2f}R a trade over {len(r)} trades")]
        s = study(name)
        ci = (s or {}).get("expectancy_ci95")
        if ci:
            hope = s["expectancy_r"]
            sd = math.hypot(se, (ci[1] - ci[0]) / 3.92)
            found.append((ratio(hope - m, sd), "below study", f"it makes {m:+.2f}R a trade; the "
                          f"saved study made {hope:+.2f}R"))
        if len(r) >= 2 * RECENT_TRADES:
            k = RECENT_TRADES
            z = change(r[:-k], day[:-k], r[-k:], day[-k:])
            if z is not None:
                found.append((-z, "getting worse", f"its last {k} trades made "
                              f"{np.mean(r[-k:]):+.2f}R each; before that {np.mean(r[:-k]):+.2f}R"))
        bad = [f for f in found if f[0] > MARK_Z]
        if bad:
            z, state, why = max(bad)
            row.update(state=state, z=_z(z), why=why, alert=z > ALERT_Z)
    return out


def ring(alerts, models, rows, now):
    """At most one alert a week for the same thing."""
    week, n = int(now // (7 * 86400)), 0
    for name, m in models.items():
        d = m.get("drift")
        if d and d["alert"]:
            n += alerts.ring("learning", f"model:{name}:{week}", f"The forecasts of "
                             f"{name.replace('_', ' ')} are getting worse (Brier {d['before']:.3f} "
                             f"to {d['now']:.3f}). Nothing was changed.", "warn")
    for r in rows:
        if r["alert"]:
            n += alerts.ring("learning", f"setup:{r['strategy']}:{r['state']}:{week}",
                             f"Setup {r['strategy'].replace('_', ' ')}: {r['why']}. "
                             "Nothing was changed.", "warn")
    return n


def load_features(rows):
    """(inputs, blocks of time) of stored forecasts."""
    out, blocks = [], []
    for r in rows:
        try:
            f = json.loads(r["features"] or "{}")
        except ValueError:
            continue
        if f:
            out.append(f)
            blocks.append(int(r["ts"] // max(1, r["horizon"])))
    return out, blocks
