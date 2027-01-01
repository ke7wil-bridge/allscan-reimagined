#!/usr/bin/env python3
"""Test-restore verification and restore of local encrypted settings backups.

Additive to asrplus_settings_backup: results live in small files next to the
public status file and are merged into status.json by Backup.report().
Optional, and only usable while automatic settings backups are on.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

VERIFY_FILE = "verify.json"
RESTORE_FILE = "restore.json"
HANDLED_FILE = "restore-handled.json"
SAFETY = re.compile(r"prerestore-\d{8}T\d{12}Z-[a-f0-9]{8}\.asrplus")
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} [A-Za-z0-9+:-]{1,12}")
RESULT = {"ok", "failed", "rolledback"}


def _backup():
    import asrplus_settings_backup as backup  # lazy: the engine imports this module
    return backup


def _stamp(value) -> str:
    return value if isinstance(value, str) and STAMP.fullmatch(value) else ""


def sanitize(value, kind: str) -> dict | None:
    """Bounded, credential-free projection of a verify/restore result."""
    if not isinstance(value, dict):
        return None
    result = value.get("result")
    if result not in (RESULT if kind == "restore" else {"ok", "failed"}):
        return None
    out = {"result": result, "atUtc": str(value.get("atUtc", ""))[:40],
           "atLocal": _stamp(value.get("atLocal")),
           "message": str(value.get("message", ""))[:200]}
    if kind == "restore":
        out["files"] = value.get("files") if type(value.get("files")) is int and 0 <= value["files"] <= 300 else 0
    return out


def read_results(status_path: Path) -> dict:
    out = {}
    for kind, name in (("verify", VERIFY_FILE), ("restore", RESTORE_FILE)):
        try:
            item = sanitize(json.loads(_backup().read_file(status_path.parent / name, limit=8192)), kind)
        except (OSError, ValueError):
            item = None
        if item:
            out[kind] = item
    return out


def _record(manager, kind: str, result: str, message: str, **extra) -> dict:
    backup = _backup()
    now = datetime.now(timezone.utc)
    value = {"result": result, "atUtc": now.isoformat(), "atLocal": backup.local_stamp(now, manager.zone),
             "message": message} | extra
    manager.setup()
    path = manager.status_path.parent / (VERIFY_FILE if kind == "verify" else RESTORE_FILE)
    backup.atomic(path, backup.json_bytes(value), 0o644)
    # Fold into the public status right away without disturbing its other fields.
    try:
        current = json.loads(backup.read_file(manager.status_path, limit=65536))
        if isinstance(current, dict):
            current[kind] = sanitize(value, kind)
            backup.atomic(manager.status_path, backup.json_bytes(current), 0o644)
    except (OSError, ValueError):
        pass
    return value


def verify_latest(manager) -> dict:
    """Decrypt and validate the newest backup without applying anything."""
    manager.setup()
    with manager.lock():
        settings = manager.settings()
        if not settings["enabled"]:
            return {"ok": False, "message": "Turn automatic backups on to check them."}
        copies = manager.archives()
        if not copies:
            return _record(manager, "verify", "failed", "There is no saved backup to check yet.") | {"ok": False}
        try:
            files = manager.decode(copies[0])
            if not {"etc/asterisk/rpt.conf", "etc/allscan-reimagined/config.json"} <= files.keys():
                raise ValueError("incomplete")
        except (OSError, ValueError, RuntimeError):
            return _record(manager, "verify", "failed",
                           "The newest backup could not be opened and checked.") | {"ok": False}
        return _record(manager, "verify", "ok", "The newest backup opens and checks out. Nothing was changed.") | {"ok": True}


def _safe_target(root: Path, name: str) -> Path:
    path = root / name
    base, prefix = root.base_for(name) if hasattr(root, "base_for") else (root, Path("."))
    probe = base
    for part in (Path(name).relative_to(prefix) if prefix != Path(".") else Path(name)).parts[:-1]:
        probe = probe / part
        try:
            info = probe.lstat()
        except FileNotFoundError:
            break
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Unsafe settings location")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Unsafe settings file")
    return path


def _write(path: Path, data: bytes, owner: int | None, group: int | None, mode: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".restore-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            if owner is not None and os.geteuid() == 0:
                os.fchown(stream.fileno(), owner, group)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _put(path: Path, data: bytes | None, meta):
    if data is None:
        path.unlink(missing_ok=True)
    elif meta is None:
        _write(path, data, None, None, 0o600)
    else:
        _write(path, data, meta.st_uid, meta.st_gid, stat.S_IMODE(meta.st_mode))


def restore(manager, name: str | None = None, source: Path | None = None,
            require_enabled: bool = True) -> dict:
    """Restore a retained backup (newest if no name). Saves a safety copy first
    and puts every file back if anything goes wrong. `source` is an already
    staged off-node copy (see asrplus_backup_offnode_restore); it replaces the
    retained-copy choice and is decrypted with this node's own key."""
    backup = _backup()
    manager.setup()
    with manager.lock():
        if require_enabled and not manager.settings()["enabled"]:
            return {"ok": False, "message": "Turn automatic backups on to restore settings."}
        copies = manager.archives()
        if source is not None:
            chosen = source
        elif name is None:
            if not copies:
                return _record(manager, "restore", "failed", "There is no saved backup to restore.", files=0) | {"ok": False}
            chosen = copies[0]
        else:
            if not backup.NAME.fullmatch(name) or manager.state / name not in copies:
                raise ValueError("Choose a listed backup")
            chosen = manager.state / name
        try:
            saved = manager.decode(chosen)
        except (OSError, ValueError, RuntimeError):
            return _record(manager, "restore", "failed",
                           "The backup could not be opened. Nothing was changed.", files=0) | {"ok": False}
        previous: dict[str, bytes | None] = {}
        metas: dict[str, os.stat_result | None] = {}
        applied: list[str] = []
        try:
            targets = {n: _safe_target(manager.root, n) for n in saved}
            for n, path in targets.items():
                metas[n] = path.lstat() if path.exists() else None
                previous[n] = backup.optional(path)
            # Safety copy of what is there now (kept apart from the scheduled copies).
            current = backup.collect(manager.root, require_complete=False)
            now = datetime.now(timezone.utc)
            raw = backup.payload(manager.machine(), now, current)
            encrypted = manager.crypto.encrypt_archive(raw, manager.key())
            if len(encrypted) > backup.MAX_ARCHIVE:
                raise ValueError("Safety copy too large")
            check, ok = manager.crypto.decrypt_archive(encrypted, manager.key())
            if not ok or backup.unpack(check, manager.machine()) != current:
                raise ValueError("Safety copy verification failed")
            safety = manager.state / ("prerestore-" + now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + secrets.token_hex(4) + ".asrplus")
            backup.atomic(safety, encrypted, new=True)
            for old in sorted(p for p in manager.state.iterdir() if SAFETY.fullmatch(p.name))[:-3]:
                old.unlink()
            for n in sorted(saved):
                _put(targets[n], saved[n], metas[n])
                applied.append(n)
            for n in saved:
                if backup.read_file(targets[n]) != saved[n]:
                    raise ValueError("Restored file does not match")
        except (OSError, ValueError, RuntimeError):
            try:
                for n in reversed(applied):
                    _put(manager.root / n, previous[n], metas[n])
                    if backup.optional(manager.root / n) != previous[n]:
                        raise ValueError("rollback mismatch")
            except (OSError, ValueError, RuntimeError):
                return _record(manager, "restore", "failed",
                               "Restore failed and some files may not be back as they were. "
                               "Your safety copy is kept on the node.", files=len(applied)) | {"ok": False}
            return _record(manager, "restore", "rolledback",
                           "Restore failed. Your previous settings were put back.", files=0) | {"ok": False}
        return _record(manager, "restore", "ok",
                       "Settings restored. A safety copy of the earlier settings was saved first. "
                       "Services pick up some changes only when they next reload.", files=len(saved)) | {"ok": True}


def handled_request(state: Path) -> int:
    try:
        value = json.loads(_backup().read_file(state / HANDLED_FILE, limit=256))
        return value["request"] if type(value["request"]) is int else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def apply_request(manager, request: int) -> dict | None:
    """Member side: run a signed restore request once. Returns None when nothing is due."""
    if type(request) is not int or request <= 0 or request == handled_request(manager.state):
        return None
    manager.setup()
    backup = _backup()
    try:
        backup.atomic(manager.state / HANDLED_FILE, backup.json_bytes({"request": request}))
    except OSError:
        return None
    return restore(manager)
