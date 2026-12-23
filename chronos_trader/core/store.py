"""
Durable storage for the trading core (SQLite, data_store/chronos_v2.db).

- Schema changes are numbered migrations; the file is backed up before an
  upgrade of an existing database.
- `events` is append-only and hash-chained, so a changed or removed audit row
  can be detected.
"""
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager

from .. import config

MIGRATIONS = [
    """
    CREATE TABLE objects (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, trace_id TEXT NOT NULL,
        symbol TEXT, status TEXT, created REAL, updated REAL, body TEXT NOT NULL);
    CREATE INDEX idx_obj_kind ON objects(kind, updated);
    CREATE INDEX idx_obj_trace ON objects(trace_id);
    CREATE TABLE events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
        trace_id TEXT NOT NULL, stage TEXT NOT NULL, message TEXT NOT NULL,
        data TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL);
    CREATE INDEX idx_ev_trace ON events(trace_id);
    CREATE TABLE orders (
        id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, dedupe TEXT NOT NULL UNIQUE,
        fingerprint TEXT NOT NULL, adapter TEXT NOT NULL, symbol TEXT NOT NULL,
        state TEXT NOT NULL, created REAL, updated REAL, body TEXT NOT NULL);
    CREATE INDEX idx_ord_state ON orders(state);
    CREATE TABLE approvals (
        id TEXT PRIMARY KEY, order_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        approver TEXT NOT NULL, created REAL, expires REAL, used_at REAL,
        voided_at REAL);
    CREATE INDEX idx_appr_order ON approvals(order_id);
    CREATE TABLE positions (id TEXT PRIMARY KEY, body TEXT NOT NULL);
    CREATE TABLE alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, dedupe TEXT NOT NULL UNIQUE,
        ts REAL, kind TEXT, severity TEXT, symbol TEXT, message TEXT,
        trace_id TEXT, acked REAL);
    CREATE TABLE predictions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, symbol TEXT,
        interval TEXT, regime TEXT, model TEXT, score REAL, prob REAL,
        price REAL, horizon REAL, group_id TEXT, features TEXT,
        resolved REAL, went_up INTEGER, move_pct REAL);
    CREATE INDEX idx_pred_model ON predictions(model, resolved);
    CREATE TABLE receipts (key TEXT PRIMARY KEY, ts REAL);
    CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT, ts REAL);
    """,
    # 2: research experiments (core/research.py), one row per study, never edited
    """
    CREATE TABLE experiments (
        id TEXT PRIMARY KEY, created REAL NOT NULL, kind TEXT NOT NULL,
        name TEXT, code_version TEXT, rules_hash TEXT, seed INTEGER,
        verdict TEXT, body TEXT NOT NULL);
    CREATE INDEX idx_exp_created ON experiments(created);
    """,
]


class Store:
    def __init__(self, path=None):
        self.path = str(path or config.DATA_DIR / "chronos_v2.db")
        self.lock = threading.RLock()
        self._audited = None            # (when, last row, its hash) of the last full check
        self._migrate()

    @contextmanager
    def db(self):
        with self.lock:
            conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    @contextmanager
    def read(self):
        """For looking only: does not wait for a writer, nor make one wait."""
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")           # one moment in time for all its queries
            yield conn
        finally:
            conn.close()

    def _version(self, c):
        return c.execute("PRAGMA user_version").fetchone()[0]

    def _migrate(self):
        conn = sqlite3.connect(self.path, timeout=15)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            have = self._version(conn)
            if have > len(MIGRATIONS):
                raise RuntimeError(f"{self.path} was written by a newer Chronos "
                                   f"(schema {have}); not touching it")
            if 0 < have < len(MIGRATIONS):
                # SQLite's own backup: whole even if another process is writing
                bak = sqlite3.connect(f"{self.path}.v{have}.bak")
                try:
                    conn.backup(bak)
                finally:
                    bak.close()
            for n in range(have, len(MIGRATIONS)):
                conn.executescript(
                    f"BEGIN;{MIGRATIONS[n]};PRAGMA user_version={n + 1};COMMIT;")
        finally:
            conn.close()

    # ------------------------------------------------ audit trail
    def event(self, trace_id, stage, message, data=None):
        body = json.dumps(data or {}, sort_keys=True, default=str)
        ts = time.time()
        with self.db() as c:
            row = c.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row["hash"] if row else ""
            h = self._hash(prev, ts, trace_id, stage, message, body)
            c.execute("INSERT INTO events(ts,trace_id,stage,message,data,prev,hash) "
                      "VALUES (?,?,?,?,?,?,?)", (ts, trace_id, stage, message, body, prev, h))

    @staticmethod
    def _hash(*parts):
        return hashlib.sha256("\x1f".join(repr(p) for p in parts).encode()).hexdigest()

    def verify_audit(self, max_age=0):
        """(ok, first bad row number or None). With `max_age`, a full check that
        passed less than that many seconds ago is trusted for the rows it covered,
        and only the rows added since are checked."""
        done, now = self._audited, time.monotonic()
        if not (done and now - done[0] < max_age):
            done = (now, 0, "")
        when, seq, prev = done
        with self.read() as c:
            for r in c.execute("SELECT * FROM events WHERE seq > ? ORDER BY seq", (seq,)):
                if r["prev"] != prev or r["hash"] != self._hash(
                        prev, r["ts"], r["trace_id"], r["stage"], r["message"], r["data"]):
                    self._audited = None
                    return False, r["seq"]
                seq, prev = r["seq"], r["hash"]
        self._audited = (when, seq, prev)
        return True, None

    def history(self, trace_id):
        with self.read() as c:
            ev = [dict(r) for r in c.execute(
                "SELECT ts,stage,message,data FROM events WHERE trace_id=? ORDER BY seq",
                (trace_id,))]
            ob = [dict(r) for r in c.execute(
                "SELECT id,kind,status,updated,body FROM objects WHERE trace_id=? ORDER BY created",
                (trace_id,))]
        for e in ev:
            e["data"] = json.loads(e["data"])
        for o in ob:
            o["body"] = json.loads(o["body"])
        return {"trace_id": trace_id, "events": ev, "objects": ob}

    def events_of(self, stage, limit=20):
        """The newest audit rows of one stage, newest first."""
        with self.read() as c:
            rows = c.execute("SELECT ts,trace_id,message,data FROM events WHERE stage=? "
                             "ORDER BY seq DESC LIMIT ?", (stage, limit)).fetchall()
        return [dict(r) | {"data": json.loads(r["data"])} for r in rows]

    # ------------------------------------------------ contracts
    def put(self, obj, kind, status="", symbol="", oid=None):
        oid = oid or getattr(obj, "id", None) or f"{kind}:{obj.trace_id}"
        body = obj.model_dump_json()
        now = time.time()
        with self.db() as c:
            c.execute(
                "INSERT INTO objects VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE "
                "SET status=excluded.status, updated=excluded.updated, body=excluded.body",
                (oid, kind, obj.trace_id, symbol or getattr(obj, "symbol", ""),
                 status, now, now, body))
        return oid

    def get(self, oid):
        with self.read() as c:
            r = c.execute("SELECT body FROM objects WHERE id=?", (oid,)).fetchone()
        return json.loads(r["body"]) if r else None

    def get_many(self, oids):
        """{id: body} of those that exist, in one look."""
        oids = list(oids)
        with self.read() as c:
            rows = [r for i in range(0, len(oids), 500) for r in c.execute(
                f"SELECT id,body FROM objects WHERE id IN ({','.join('?' * len(oids[i:i + 500]))})",
                oids[i:i + 500])]
        return {r["id"]: json.loads(r["body"]) for r in rows}

    def list(self, kind, status=None, limit=100):
        q, a = "SELECT body FROM objects WHERE kind=?", [kind]
        if status:
            q += " AND status=?"
            a.append(status)
        with self.read() as c:
            rows = c.execute(q + " ORDER BY updated DESC LIMIT ?", a + [limit]).fetchall()
        return [json.loads(r["body"]) for r in rows]

    # ------------------------------------------------ small values
    def kv_get(self, k, default=None):
        with self.read() as c:
            r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def kv_set(self, k, v):
        with self.db() as c:
            c.execute("INSERT INTO kv VALUES (?,?,?) ON CONFLICT(k) DO UPDATE SET "
                      "v=excluded.v, ts=excluded.ts", (k, json.dumps(v), time.time()))

    def claim(self, key, keep_sec=86400):
        """True only for the first caller with this key (replay protection)."""
        with self.db() as c:
            c.execute("DELETE FROM receipts WHERE ts < ?", (time.time() - keep_sec,))
            return c.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)",
                             (key, time.time())).rowcount == 1

    # ------------------------------------------------ research experiments
    def add_experiment(self, rec):
        """Store one finished experiment. Records are never changed later; a
        re-run is a new record that names the one it repeats."""
        with self.db() as c:
            c.execute("INSERT INTO experiments VALUES (?,?,?,?,?,?,?,?,?)",
                      (rec["id"], rec["created"], rec["kind"], rec.get("name", ""),
                       rec["code_version"], rec["rules_hash"], rec.get("seed"),
                       rec.get("verdict", ""), json.dumps(rec, sort_keys=True)))
        return rec["id"]

    def experiment(self, eid):
        with self.read() as c:
            r = c.execute("SELECT body FROM experiments WHERE id=?", (eid,)).fetchone()
        return json.loads(r["body"]) if r else None

    def experiments(self, limit=50):
        with self.read() as c:
            rows = c.execute("SELECT id,created,kind,name,code_version,rules_hash,seed,"
                             "verdict FROM experiments ORDER BY created DESC LIMIT ?",
                             (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------ open positions
    def save_positions(self, positions):
        with self.db() as c:
            c.execute("DELETE FROM positions")
            c.executemany("INSERT INTO positions VALUES (?,?)",
                          [(k, json.dumps(v)) for k, v in positions.items()])

    def load_positions(self):
        with self.db() as c:
            return {r["id"]: json.loads(r["body"])
                    for r in c.execute("SELECT * FROM positions")}


_store = None
_guard = threading.Lock()


def get_store():
    global _store
    with _guard:
        if _store is None:
            _store = Store()
        return _store
