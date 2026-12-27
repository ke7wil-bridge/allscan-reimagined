"""Local ASR Favorites storage: locked CAS, durable recovery and read-back.

The only writable data are ASR's canonical general list and its corresponding
metadata entry. Use the existing ASR manager parser, lock and atomic writer.
Never replace an uncertain or unsupported snapshot.
"""
from __future__ import annotations

import base64
import fcntl
import json
import os
from pathlib import Path
import runpy
import stat
from typing import Any

import asrplus_favorites as fav
import asrplus_favorites_format as fmt

MANAGER = Path("/usr/local/sbin/allscan-reimagined-favorites-manager")
INI = Path("etc/allscan/favorites.ini")
METADATA = Path("etc/allscan/favorites-user.json")
LOCK = Path("run/allscan-reimagined/favorites.lock")
JOURNAL = Path("var/lib/asrplus/favorites-transaction.json")


REQUIRED = ("atomic_write", "encode_ini_value", "open_lock", "read_recovery_file", "recovery_entries")


def _require(manager: dict) -> dict:
    # An older ASR lacks helpers this sync needs: say so plainly instead of
    # failing the member's whole status with a raw KeyError.
    if any(name not in manager for name in REQUIRED):
        raise fav.FavoritesError("This node's ASR is too old for shared Favorites. Update ASR on it.")
    return manager


def _installed_manager() -> dict:
    info = MANAGER.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or
            info.st_mode & 0o022):
        raise fav.FavoritesError("ASR Favorites manager is not trusted.")
    return _require(runpy.run_path(str(MANAGER)))


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _read(manager: dict, path: Path, optional: bool = False) -> tuple:
    try:
        return manager["read_recovery_file"](path)
    except FileNotFoundError:
        if optional and not path.is_symlink():
            return None, None
        raise


def _metadata(old: bytes | None, rows: list[dict]) -> bytes:
    state = json.loads(old) if old is not None else {"version": 1, "files": {}}
    entry = state["files"].setdefault("favorites.ini", {})
    # Preserve unrelated file entries, local bookkeeping and stale metadata
    # for nodes not shared. For current nodes, explicitly set shared fields.
    props = entry.setdefault("nodes", {})
    for row in rows:
        current = props.setdefault(row["node"], {})
        for field in ("description", "color"):
            if row[field]:
                current[field] = row[field]
            else:
                current.pop(field, None)
        if not current:
            props.pop(row["node"], None)
    entry["order"] = [row["node"] for row in rows]
    return (json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def _save_journal(path: Path, before: tuple, after: tuple) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    def encoded(pair):
        return [base64.b64encode(item).decode("ascii") if item is not None else None for item in pair]
    # Exclusive, root-only journal. If a previous transaction was interrupted,
    # refuse to touch either file until an administrator reviews the backup.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"before": encoded(before), "after": encoded(after)}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    _fsync_dir(path.parent)


class Storage:
    def __init__(self, root: Path, local_node: str, manager: dict | None = None):
        self.root = root
        self.node = local_node
        self.manager = _require(manager) if manager is not None else _installed_manager()
        self.ini, self.metadata = root / INI, root / METADATA
        self.lock, self.journal = root / LOCK, root / JOURNAL

    def _locked(self):
        return os.fdopen(self.manager["open_lock"](self.lock), "rb")

    def _raw(self) -> tuple:
        return (_read(self.manager, self.ini), _read(self.manager, self.metadata, True))

    def _snapshot(self, raw: tuple) -> list[dict]:
        return fmt.read_snapshot(raw[0][0], raw[1][0], self.node, self.manager["recovery_entries"])

    def _check_journal(self) -> None:
        if self.journal.exists() or self.journal.is_symlink():
            raise fav.FavoritesError("A previous Favorites transaction needs recovery review; files were not changed.")

    def read(self) -> list[dict]:
        with self._locked() as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            self._check_journal()
            return self._snapshot(self._raw())

    def compare_and_apply(self, enabled: bool, update: Any) -> dict:
        if enabled is False:
            return {"status": "off"}
        with self._locked() as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            self._check_journal()
            raw = self._raw()
            decision = fav.compare_update(enabled, self._snapshot(raw), update)
            if decision["status"] != "apply":
                return decision
            rows = decision["desired"]
            before = tuple(item[0] for item in raw)
            after = (fmt.render_ini(rows, self.manager["encode_ini_value"]).encode(),
                     _metadata(before[1], rows))
            # Round-trip all staged bytes before any write.
            staged = fmt.read_snapshot(after[0], after[1], self.node, self.manager["recovery_entries"])
            if fav.fingerprint(staged) != fav.fingerprint(rows):
                raise fav.FavoritesError("Favorites changes would not round-trip.")
            _save_journal(self.journal, before, after)
            # Use the same ownership-preserving atomic writer as ASR.
            # On unexpected I/O failure leave the durable before/after journal
            # intact and refuse further sync, rather than guessing what changed.
            directory = self.ini.parent.stat()
            for path, old, data in zip((self.ini, self.metadata), raw, after):
                self.manager["atomic_write"](path, data.decode("utf-8"), old[1],
                                            default_owner=(directory.st_uid, directory.st_gid))
            actual = fav.fingerprint(self._snapshot(self._raw()))
            confirmation = fav.confirm_update(rows, {"observed": actual})
            if confirmation["status"] != "in sync":
                raise fav.FavoritesError("Favorites read-back did not match; recovery review required.")
            self.journal.unlink()
            _fsync_dir(self.journal.parent)
            return confirmation
