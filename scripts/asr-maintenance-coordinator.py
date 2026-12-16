"""Host maintenance admission core (ASR #568; not yet an installed service).

Only trusted local adapters may call this module. No command execution, remote
authority, or automatic replay of a partially executed operation.
"""
import contextlib
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid

OPERATIONS = frozenset(("install", "rollback", "backup", "live_capture",
                        "system_maintenance", "reboot", "configuration_write"))
APPLICATION_ID = 0x4153524D
MAX_RECEIPTS = 100000


class Blocked(RuntimeError):
    """Admission denied; caller must preserve its existing failure/defer behavior."""


def _secure(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or (not directory and info.st_nlink != 1)):
        raise Blocked("Maintenance records have unsafe permissions or ownership.")


def _request_id(value):
    if not isinstance(value, str):
        raise Blocked("Invalid maintenance request identity.")
    try:
        if str(uuid.UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise Blocked("Invalid maintenance request identity.")


class Coordinator:
    def __init__(self, directory="/var/lib/asr-maintenance"):
        self.directory = Path(directory)
        self.lock = self.directory / "guard.lock"
        self.database = self.directory / "operations.sqlite3"

    def initialize(self):
        """Explicit provisioning only. Never recreate a missing journal in place."""
        self.directory.mkdir(mode=0o700)
        for path in (self.lock, self.database):
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        with contextlib.closing(sqlite3.connect(str(self.database))) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                BEGIN IMMEDIATE;
                PRAGMA application_id=1095979597;
                PRAGMA user_version=2;
                CREATE TABLE operations(
                    request_id TEXT PRIMARY KEY NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('install','rollback','backup',
                      'live_capture','system_maintenance','reboot','configuration_write')),
                    state TEXT NOT NULL CHECK(state IN ('prepared','running','succeeded','aborted','recovered')),
                    reference TEXT NOT NULL DEFAULT '',
                    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    changed TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE UNIQUE INDEX one_active ON operations((1))
                    WHERE state IN ('prepared','running');
                COMMIT;
            """)
        fd = os.open(self.directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        fd = os.open(self.directory.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def _guard(self, *, read_only=False):
        try:
            _secure(self.directory, directory=True)
            _secure(self.lock)
            _secure(self.database)
            fd = os.open(self.lock, (os.O_RDONLY if read_only else os.O_RDWR) | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as exc:
            raise Blocked("Maintenance records unavailable; administrator review required.") from exc
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Blocked("Another maintenance operation is in progress.") from exc
            except OSError as exc:
                raise Blocked("Maintenance lock unavailable; administrator review required.") from exc
            yield
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def _connect(self, *, read_only=False):
        try:
            with contextlib.closing(sqlite3.connect(
                    self.database.absolute().as_uri() + ("?mode=ro" if read_only else "?mode=rw"), uri=True,
                    timeout=0, isolation_level=None)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                if read_only:
                    db.execute("PRAGMA query_only=ON")
                else:
                    db.execute("PRAGMA synchronous=FULL")
                if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                        or db.execute("PRAGMA user_version").fetchone()[0] != 2):
                    raise Blocked("Maintenance records are not recognized.")
                yield db
        except sqlite3.Error as exc:
            raise Blocked("Maintenance records cannot be verified; administrator review required.") from exc

    @staticmethod
    def _active(db):
        rows = db.execute("SELECT request_id,kind,state FROM operations "
                          "WHERE state IN ('prepared','running') LIMIT 2").fetchall()
        if len(rows) > 1:
            raise Blocked("Conflicting maintenance records; administrator review required.")
        return rows[0] if rows else None

    def status(self):
        """Read-only logical status; never clears a pending operation."""
        try:
            with self._guard(read_only=True), self._connect(read_only=True) as db:
                row = self._active(db)
                if row:
                    return {"state": "recovery_required", "operation": row[1],
                            "message": ("An interrupted operation needs verification before maintenance "
                                        "can continue." if row[2] == "running" else
                                        "An operation stopped before starting; safe cancellation is available.")}
                if db.execute("SELECT count(*) FROM operations").fetchone()[0] >= MAX_RECEIPTS:
                    return {"state": "blocked", "message": "Maintenance history is full; administrator review required."}
                return {"state": "ready", "message": "No maintenance operation is pending."}
        except Blocked as exc:
            return {"state": "busy" if str(exc) == "Another maintenance operation is in progress."
                    else "blocked", "message": str(exc)}

    @contextlib.contextmanager
    def routine_exclusion(self):
        """Exclude only existing idempotent, state-reconciled routine repair.

        Not an admission API for installs, backups, configuration writes, or
        other multi-step transactions. No history rows per monitoring tick.
        Existing repair checks and recovery behavior must stay in place.
        """
        with self._guard(), self._connect(read_only=True) as db:
            if self._active(db):
                raise Blocked("Maintenance recovery is pending; routine repair deferred.")
            if db.execute("SELECT count(*) FROM operations").fetchone()[0] >= MAX_RECEIPTS:
                raise Blocked("Maintenance history is full; administrator review required.")
            yield

    @contextlib.contextmanager
    def admit(self, kind, request_id, *, reference=""):
        """Hold host exclusion for the full operation; commit intent before work."""
        if not isinstance(kind, str) or kind not in OPERATIONS:
            raise Blocked("Unsupported maintenance operation.")
        _request_id(request_id)
        limit = 192 if isinstance(reference,str) and reference.startswith("m17:") else 128
        if not isinstance(reference, str) or len(reference)>limit or not re.fullmatch(r"[A-Za-z0-9:._-]*", reference):
            raise Blocked("Invalid maintenance operation reference.")
        with self._guard(), self._connect() as db:
            row = self._active(db)
            if row and row[2] == "running":
                raise Blocked("An interrupted operation needs verification before maintenance can continue.")
            if row:
                # The contract prohibits any side effect before start() commits.
                db.execute("UPDATE operations SET state='aborted',changed=CURRENT_TIMESTAMP "
                           "WHERE request_id=? AND state='prepared'", (row[0],))
            if db.execute("SELECT 1 FROM operations WHERE request_id=?", (request_id,)).fetchone():
                raise Blocked("This maintenance request was already recorded; it will not run again.")
            if db.execute("SELECT count(*) FROM operations").fetchone()[0] >= MAX_RECEIPTS:
                raise Blocked("Maintenance history is full; administrator review required.")
            db.execute("INSERT INTO operations(request_id,kind,state,reference) VALUES (?,?,'prepared',?)",
                       (request_id, kind, reference))
            operation = Operation(db, request_id)
            try:
                yield operation
            finally:
                operation.closed = True
                # Do not infer completion from a clean context exit. A running
                # record stays durable even after the guard is released.


    def recover_verified(self, handlers, *, only_kind=None, only_reference_prefix=None):
        """Run only a locally configured proof/recovery handler under exclusion.

        Each trusted handler is selected by recorded operation kind, receives
        its exact durable reference, and returns "succeeded" or "recovered"
        only after independent verification. Never expose handlers to clients.
        """
        if only_kind is not None and only_kind not in OPERATIONS:
            raise Blocked("Unsupported maintenance recovery operation.")
        if only_reference_prefix is not None and (not isinstance(only_reference_prefix,str)
                or not re.fullmatch(r"[A-Za-z0-9:._-]{1,64}",only_reference_prefix)):
            raise Blocked("Invalid maintenance recovery scope.")
        with self._guard(), self._connect() as db:
            row = self._active(db)
            if not row:
                return "nothing_pending"
            rid, kind, state = row
            if only_kind is not None and kind != only_kind:
                return "other_pending"
            reference = db.execute("SELECT reference FROM operations WHERE request_id=?",
                                   (rid,)).fetchone()[0]
            if only_reference_prefix is not None and not reference.startswith(only_reference_prefix):
                return "other_pending"
            if state == "prepared":
                db.execute("UPDATE operations SET state='aborted',changed=CURRENT_TIMESTAMP "
                           "WHERE request_id=? AND state='prepared'", (rid,))
                return "aborted"
            handler = handlers.get(kind)
            if handler is None or not reference:
                raise Blocked("No verified recovery procedure is available for this operation.")
            try:
                outcome = handler(reference)
            except Exception as exc:
                raise Blocked("Recovery could not be verified; maintenance remains blocked.") from exc
            if outcome not in ("succeeded", "recovered"):
                raise Blocked("Recovery could not be verified; maintenance remains blocked.")
            changed = db.execute("UPDATE operations SET state=?,changed=CURRENT_TIMESTAMP "
                                 "WHERE request_id=? AND state='running'", (outcome, rid)).rowcount
            if changed != 1:
                raise Blocked("Recovery result could not be recorded.")
            return outcome

    def receipt(self, request_id):
        """Trusted local caller can reconcile a lost acknowledgement."""
        _request_id(request_id)
        with self._guard(), self._connect() as db:
            row = db.execute("SELECT kind,state,reference FROM operations WHERE request_id=?",
                             (request_id,)).fetchone()
            return dict(zip(("kind", "state", "reference"), row)) if row else None


class Operation:
    def __init__(self, db, request_id):
        self.db = db
        self.request_id = request_id
        self.pid = os.getpid()
        self.closed = False

    def _transition(self, previous, following):
        if self.closed or self.pid != os.getpid():
            raise Blocked("Maintenance authority is no longer valid.")
        try:
            changed = self.db.execute("UPDATE operations SET state=?,changed=CURRENT_TIMESTAMP "
                                      "WHERE request_id=? AND state=?",
                                      (following, self.request_id, previous)).rowcount
        except sqlite3.Error as exc:
            raise Blocked("Maintenance transition could not be recorded.") from exc
        if changed != 1:
            raise Blocked("Invalid maintenance transition.")

    def start(self):
        """Must return successfully before any side effect is attempted."""
        self._transition("prepared", "running")

    def finish_verified(self):
        """Trusted adapter only, after its operation-specific completion proof."""
        self._transition("running", "succeeded")

    def finish_recovered(self):
        """Trusted adapter only, after verified safe recovery."""
        self._transition("running", "recovered")

    def cancel_before_start(self):
        self._transition("prepared", "aborted")
