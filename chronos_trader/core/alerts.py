"""
Alerts that ring once.

An alert has a `key`. While that key has been used, the same alert stays
silent; a caller that wants it again later puts the new situation (another
candle, another day) into the key. Alerts are stored and shown in the
dashboard; other channels can be added to `sinks`.
"""
import time

KINDS = ("candidate", "entry_confirmed", "entry_expired", "stop_near", "stop_hit",
         "target_hit", "breakeven", "trailing", "news", "market_close", "daily_limit",
         "execution_failure", "emergency_halt", "price", "position_closed", "data",
         "reconcile", "blocked", "learning", "system")


class Alerts:
    def __init__(self, store):
        self.store = store
        self.sinks = []             # callables taking the alert dict

    def ring(self, kind, key, message, severity="info", symbol="", trace_id=""):
        """True when it rang, False when it had already rung for this key."""
        if kind not in KINDS:
            raise ValueError(f"unknown alert kind {kind!r}")
        ts = time.time()
        with self.store.db() as c:
            new = c.execute(
                "INSERT OR IGNORE INTO alerts(dedupe,ts,kind,severity,symbol,message,trace_id)"
                " VALUES (?,?,?,?,?,?,?)",
                (f"{kind}:{key}", ts, kind, severity, symbol, message, trace_id)).rowcount == 1
        if new:
            for sink in self.sinks:
                try:
                    sink({"ts": ts, "kind": kind, "severity": severity, "symbol": symbol,
                          "message": message, "trace_id": trace_id})
                except Exception:
                    pass            # a broken channel must not stop trading safety
        return new

    def list(self, limit=100, unread=False):
        q = "SELECT * FROM alerts" + (" WHERE acked IS NULL" if unread else "")
        with self.store.db() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (limit,))]

    def ack(self, alert_id=None):
        with self.store.db() as c:
            if alert_id is None:
                return c.execute("UPDATE alerts SET acked=? WHERE acked IS NULL",
                                 (time.time(),)).rowcount
            return c.execute("UPDATE alerts SET acked=? WHERE id=?",
                             (time.time(), alert_id)).rowcount

    # ------------------------------------------------ your own price alerts
    def rules(self):
        return self.store.kv_get("price_rules", [])

    def add_rule(self, symbol, kind, level):
        if kind not in ("above", "below"):
            raise ValueError("kind must be above or below")
        if not level > 0:
            raise ValueError("the level must be above 0")
        rules = self.rules()
        if len(rules) >= 50:
            raise ValueError("50 price alerts is the limit")
        rule = {"id": f"{symbol}-{kind}-{level:g}-{int(time.time() * 1000)}",
                "symbol": symbol, "kind": kind, "level": level}
        self.store.kv_set("price_rules", rules + [rule])
        return rule

    def remove_rule(self, rule_id):
        self.store.kv_set("price_rules", [r for r in self.rules() if r["id"] != rule_id])

    def check_prices(self, prices):
        """Ring and remove every rule that `{symbol: price}` satisfies."""
        for r in self.rules():
            p = prices.get(r["symbol"])
            if p and (p >= r["level"] if r["kind"] == "above" else p <= r["level"]):
                self.ring("price", r["id"], f"{r['symbol']} is {r['kind']} {r['level']:g} "
                          f"(now {p:g})", "warn", r["symbol"])
                self.remove_rule(r["id"])
