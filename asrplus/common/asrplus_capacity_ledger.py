"""Durable atomic admission ledger for the optional capacity limit.

The patched app_rpt asks before it accepts a link; every ordinary connection
(pending or established) holds one slot, so the limit is exact even when many
callers arrive at once. Ported from the qualified ledger the hook was built
for, with two additions: the limit can be changed in place, and the ledger can
count without refusing (enforce off).
"""
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path


CLASSES = frozenset(("ordinary", "whitelist", "infrastructure"))
STATES = frozenset(("pending", "established"))
REJECTION_WINDOW_NS = 24 * 60 * 60 * 1_000_000_000


def install_rejection_history(db):
    """Called inside a write transaction; trigger also covers existing daemon."""
    db.execute("""CREATE TABLE IF NOT EXISTS rejection_history_base (
        generation TEXT PRIMARY KEY, baseline_count INTEGER NOT NULL,
        baseline_last_ns INTEGER)""")
    db.execute("""CREATE TABLE IF NOT EXISTS rejection_history (
        generation TEXT NOT NULL, epoch_ns INTEGER NOT NULL,
        count INTEGER NOT NULL CHECK(count > 0),
        PRIMARY KEY(generation,epoch_ns))""")
    db.execute("""INSERT OR IGNORE INTO rejection_history_base
        SELECT generation,capacity_rejections,last_rejection_ns FROM counters""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS record_capacity_rejection
        AFTER UPDATE OF capacity_rejections ON counters
        WHEN NEW.capacity_rejections > OLD.capacity_rejections
        BEGIN
          INSERT INTO rejection_history VALUES(
            NEW.generation,NEW.last_rejection_ns,
            NEW.capacity_rejections-OLD.capacity_rejections)
          ON CONFLICT(generation,epoch_ns) DO UPDATE SET
            count=count+excluded.count;
        END""")


def rolling_rejections(db, generation, cumulative, now):
    # Old ledgers cannot establish a complete window until their last
    # unrecorded rejection ages out. Do not invent historical timestamps.
    base = db.execute("SELECT baseline_count,baseline_last_ns FROM "
                      "rejection_history_base WHERE generation=?", (generation,)).fetchone()
    if base is None or type(now) is not int:
        return None
    cutoff = now - REJECTION_WINDOW_NS
    total, recent, future = db.execute(
        """SELECT coalesce(sum(count),0),
                  coalesce(sum(CASE WHEN epoch_ns>? AND epoch_ns<=? THEN count ELSE 0 END),0),
                  coalesce(sum(CASE WHEN epoch_ns>? THEN count ELSE 0 END),0)
             FROM rejection_history WHERE generation=?""",
        (cutoff,now,now,generation)).fetchone()
    if base[0]+total != cumulative or future:
        return None
    if base[0] and (base[1] is None or base[1] > cutoff):
        return None
    return recent



def connect(path):
    db = sqlite3.connect(Path(path).absolute(), timeout=5, isolation_level=None)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=5000")
    return db


def open_wal_observation_anchor(path):
    """Keep WAL/SHM available for a strictly read-only mounted observer.

    Owned by the admission daemon for its serving lifetime. The connection
    cannot issue SQL writes, never holds a read transaction, and does not
    replace or pin an admission snapshot. All writes still use normal
    short-lived ledger connections. Refuse to create a missing database.
    """
    db = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=rw",
                         uri=True, timeout=5, isolation_level=None)
    try:
        db.execute("PRAGMA query_only=ON")
        if (db.execute("PRAGMA journal_mode").fetchone() != ("wal",)
                or db.execute("SELECT schema_version FROM meta WHERE id=1").fetchone() != (1,)
                or db.in_transaction):
            raise ValueError("invalid WAL observation anchor")
        return db
    except BaseException:
        db.close()
        raise


def initialize(path, *, limit=60):
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("invalid limit")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
    fd = os.open(path, flags, 0o600)
    os.close(fd)
    with closing(connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE meta (
                id INTEGER PRIMARY KEY CHECK(id=1),
                schema_version INTEGER NOT NULL CHECK(schema_version=1),
                ordinary_limit INTEGER NOT NULL CHECK(ordinary_limit>0),
                generation TEXT NOT NULL,
                sequence INTEGER NOT NULL CHECK(sequence>=0),
                observed_ns INTEGER NOT NULL CHECK(observed_ns>=0));
            CREATE TABLE admissions (
                token TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                runtime_generation TEXT NOT NULL,
                ingress TEXT NOT NULL,
                identity_digest TEXT,
                class TEXT NOT NULL CHECK(class IN
                    ('ordinary','whitelist','infrastructure')),
                state TEXT NOT NULL CHECK(state IN ('pending','established')),
                sequence INTEGER NOT NULL UNIQUE,
                created_ns INTEGER NOT NULL,
                established_ns INTEGER,
                UNIQUE(channel_id,runtime_generation));
            CREATE TABLE counters (
                generation TEXT PRIMARY KEY,
                capacity_rejections INTEGER NOT NULL CHECK(capacity_rejections>=0),
                last_rejection_ns INTEGER);
            CREATE TABLE runtime_state (
                id INTEGER PRIMARY KEY CHECK(id=1),
                runtime_generation TEXT,
                reconciled_ns INTEGER);
            INSERT INTO runtime_state VALUES(1,NULL,NULL);
            COMMIT;
        """)
        generation = os.urandom(16).hex()
        now = time.monotonic_ns()
        db.execute("INSERT INTO meta VALUES(1,1,?,?,0,?)",
                   (limit, generation, now))
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO counters VALUES(?,0,NULL)", (generation,))
        install_rejection_history(db)
        db.commit()


def migrate(path):
    """Idempotently add schema elements introduced after initial packaging."""
    with closing(connect(path)) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT schema_version FROM meta WHERE id=1").fetchone()
        if row != (1,):
            raise ValueError("invalid ledger")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_state ("
                   "id INTEGER PRIMARY KEY CHECK(id=1),runtime_generation TEXT,"
                   "reconciled_ns INTEGER)")
        db.execute("INSERT OR IGNORE INTO runtime_state VALUES(1,NULL,NULL)")
        install_rejection_history(db)
        db.commit()


def valid_text(value, maximum):
    return (type(value) is str and 0 < len(value) <= maximum
            and all(32 <= ord(char) < 127 for char in value))


def identity_digest(identity):
    import hashlib
    if identity is None:
        return None
    if not valid_text(identity, 128):
        raise ValueError("invalid identity")
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


class Ledger:
    def __init__(self, path, clock=time.time_ns):
        self.path = Path(path)
        self.clock = clock

    def _begin(self, db):
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT schema_version,ordinary_limit,generation,"
                         "sequence,observed_ns FROM meta WHERE id=1").fetchone()
        if row is None or row[0] != 1:
            raise ValueError("invalid ledger")
        now = self.clock()
        if type(now) is not int or now < row[4]:
            raise ValueError("clock rollback")
        return row, now

    def reserve(self, *, token, channel_id, runtime_generation, ingress,
                admission_class, identity=None, replace_channel_id=None,
                enforce=True):
        """Atomically reserve before setup; exact retry returns prior result."""
        if (not valid_text(token, 128) or not valid_text(channel_id, 256)
                or not valid_text(runtime_generation, 128)
                or not valid_text(ingress, 64)
                or admission_class not in CLASSES
                or (replace_channel_id is not None
                    and not valid_text(replace_channel_id, 256))):
            return {"decision": "deny", "reason": "invalid_request"}
        try:
            digest = identity_digest(identity)
            with closing(connect(self.path)) as db:
                row, now = self._begin(db)
                limit, generation, sequence = row[1], row[2], row[3]
                runtime = db.execute("SELECT runtime_generation FROM runtime_state "
                                     "WHERE id=1").fetchone()
                if runtime is None or runtime[0] != runtime_generation:
                    db.rollback()
                    return {"decision": "deny",
                            "reason": "runtime_generation_conflict"}
                existing = db.execute(
                    "SELECT token,class,state FROM admissions WHERE "
                    "channel_id=? AND runtime_generation=?",
                    (channel_id, runtime_generation)).fetchone()
                if existing:
                    db.commit()
                    if existing[0] == token and existing[1] == admission_class:
                        return {"decision": "admit", "class": existing[1],
                                "state": existing[2], "retry": True}
                    return {"decision": "deny", "reason": "channel_conflict"}
                replaced = None
                if replace_channel_id is not None:
                    replaced = db.execute(
                        "SELECT token,class,identity_digest,ingress FROM admissions WHERE "
                        "channel_id=? AND runtime_generation=?",
                        (replace_channel_id, runtime_generation)).fetchone()
                    # A live outbound retry can retain an old channel handle
                    # after complete inventory already removed that admission.
                    # In that case reserve as a NEW channel, with no capacity
                    # credit or deletion. Never replace a conflicting live row.
                    if ((replaced is None and ingress != "outbound")
                            or (replaced is not None and
                                (replaced[1] != admission_class
                                 or replaced[2] != digest
                                 or replaced[3] != ingress))):
                        db.rollback()
                        return {"decision": "deny",
                                "reason": "replacement_conflict"}
                over_limit = False
                if admission_class == "ordinary":
                    occupied = db.execute(
                        "SELECT count(*) FROM admissions WHERE class='ordinary'"
                    ).fetchone()[0]
                    effective = occupied - (1 if replaced is not None else 0)
                    if effective >= limit and enforce is not True:
                        over_limit = True
                    elif effective >= limit:
                        db.execute("UPDATE counters SET capacity_rejections="
                                   "capacity_rejections+1,last_rejection_ns=? "
                                   "WHERE generation=?", (now, generation))
                        db.execute("UPDATE meta SET observed_ns=? WHERE id=1", (now,))
                        db.commit()
                        return {"decision": "deny", "reason": "capacity",
                                "ordinary": occupied, "limit": limit}
                if replaced is not None:
                    db.execute("DELETE FROM admissions WHERE token=?",
                               (replaced[0],))
                sequence += 1
                db.execute("INSERT INTO admissions VALUES(?,?,?,?,?,?,'pending',?,?,NULL)",
                    (token, channel_id, runtime_generation, ingress, digest,
                     admission_class, sequence, now))
                db.execute("UPDATE meta SET sequence=?,observed_ns=? WHERE id=1",
                           (sequence, now))
                db.commit()
                return {"decision": "admit", "class": admission_class,
                        "state": "pending", "retry": False,
                        **({"over_limit": True} if over_limit else {})}
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            return {"decision": "deny", "reason": "state_unavailable"}

    def set_limit(self, limit):
        """Change the limit in place. Connections already in never drop."""
        if type(limit) is not int or not 1 <= limit <= 10000:
            return False
        try:
            with closing(connect(self.path)) as db:
                _, now = self._begin(db)
                db.execute("UPDATE meta SET ordinary_limit=?,observed_ns=? WHERE id=1",
                           (limit, now))
                db.commit()
                return True
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            return False

    def establish(self, *, token, channel_id, runtime_generation):
        if not all(valid_text(value, maximum) for value, maximum in (
                (token,128),(channel_id,256),(runtime_generation,128))):
            return False
        try:
            with closing(connect(self.path)) as db:
                _, now = self._begin(db)
                changed = db.execute("UPDATE admissions SET state='established',"
                    "established_ns=? WHERE token=? AND channel_id=? AND "
                    "runtime_generation=? AND state='pending'",
                    (now, token, channel_id, runtime_generation)).rowcount
                existing = db.execute("SELECT state FROM admissions WHERE token=? "
                    "AND channel_id=? AND runtime_generation=?",
                    (token, channel_id, runtime_generation)).fetchone()
                db.execute("UPDATE meta SET observed_ns=? WHERE id=1", (now,))
                db.commit()
                return changed == 1 or existing == ("established",)
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            return False

    def release(self, *, token, channel_id, runtime_generation):
        """Exact teardown cannot release a newer channel generation."""
        if not all(valid_text(value, maximum) for value, maximum in (
                (token,128),(channel_id,256),(runtime_generation,128))):
            return False
        try:
            with closing(connect(self.path)) as db:
                _, now = self._begin(db)
                changed = db.execute("DELETE FROM admissions WHERE token=? AND "
                    "channel_id=? AND runtime_generation=?",
                    (token, channel_id, runtime_generation)).rowcount
                db.execute("UPDATE meta SET observed_ns=? WHERE id=1", (now,))
                db.commit()
                return changed == 1
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            return False

    def snapshot(self):
        try:
            with closing(connect(self.path)) as db:
                db.execute("BEGIN")
                meta = db.execute("SELECT ordinary_limit,generation,sequence,"
                                  "observed_ns FROM meta WHERE id=1").fetchone()
                runtime = db.execute("SELECT runtime_generation,reconciled_ns "
                                     "FROM runtime_state WHERE id=1").fetchone()
                rows = db.execute("SELECT class,state,count(*) FROM admissions "
                                  "GROUP BY class,state").fetchall()
                rejection = db.execute("SELECT capacity_rejections,last_rejection_ns "
                    "FROM counters WHERE generation=?", (meta[1],)).fetchone()
                try:
                    recent_rejections = rolling_rejections(db, meta[1], rejection[0], self.clock())
                except sqlite3.OperationalError:
                    recent_rejections = None
                db.commit()
            counts = {name:{state:0 for state in STATES} for name in CLASSES}
            for name, state, count in rows:
                counts[name][state] = count
            return {"available": True, "ordinary_limit": meta[0],
                    "generation": meta[1], "sequence": meta[2],
                    "observed_ns": meta[3], "counts": counts,
                    "runtime_generation": runtime[0],
                    "reconciled_ns": runtime[1],
                    "capacity_rejections": rejection[0],
                    "capacity_rejections_24h": recent_rejections,
                    "last_rejection_ns": rejection[1]}
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return {"available": False}

    def inventory(self, *, runtime_generation, observed_channels):
        """Periodic live-channel inventory from the current runtime only.

        Unlike reconcile, it never fences another generation: an inventory
        from any runtime other than the last reconciled one is refused, so a
        stray or stale Asterisk process cannot release a newer runtime's slots.
        """
        if (not valid_text(runtime_generation,128)
                or type(observed_channels) not in (set,frozenset)
                or any(not valid_text(value,256) for value in observed_channels)):
            return None
        try:
            with closing(connect(self.path)) as db:
                _, now = self._begin(db)
                current = db.execute("SELECT runtime_generation FROM runtime_state "
                                     "WHERE id=1").fetchone()[0]
                if current != runtime_generation:
                    db.rollback()
                    return None
                rows = db.execute("SELECT token,channel_id FROM admissions WHERE "
                                  "runtime_generation=? AND state='established'",
                                  (runtime_generation,)).fetchall()
                missing = [(token,) for token, channel in rows
                           if channel not in observed_channels]
                if missing:
                    db.executemany("DELETE FROM admissions WHERE token=?", missing)
                db.execute("UPDATE meta SET observed_ns=? WHERE id=1", (now,))
                db.commit()
                return len(missing)
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            return None

    def reconcile(self, *, runtime_generation, complete, observed_channels):
        """Fence prior runtimes and release absent established live channels."""
        if (complete is not True or not valid_text(runtime_generation,128)
                or type(observed_channels) not in (set,frozenset)
                or any(not valid_text(value,256) for value in observed_channels)):
            return 0
        try:
            with closing(connect(self.path)) as db:
                _, now = self._begin(db)
                rows = db.execute("SELECT token,channel_id,runtime_generation,state "
                                  "FROM admissions").fetchall()
                missing = [(token,) for token, channel, generation, state in rows
                           if generation != runtime_generation
                           or (state == "established"
                               and channel not in observed_channels)]
                if missing:
                    db.executemany("DELETE FROM admissions WHERE token=?", missing)
                db.execute("UPDATE runtime_state SET runtime_generation=?,"
                           "reconciled_ns=? WHERE id=1",
                           (runtime_generation, now))
                db.execute("UPDATE meta SET observed_ns=? WHERE id=1", (now,))
                db.commit()
                return len(missing)
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            return 0
