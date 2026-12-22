#!/usr/bin/env python3
"""Master-side policy records: desired revision, history, what each node reports.

One file per member under /var/lib/asrplus/policy. The master signs a new
revision for every change (rollback included), keeps the last few, and decides
the badge each node shows: default, pending, applied, failed or drift.
"""

from __future__ import annotations

import fcntl
import json
from pathlib import Path
import time

import asrplus_policy
from asrplus_command_integrity import IntegrityError

STORE = Path("/var/lib/asrplus/policy")
HISTORY_LIMIT = 20
STATES = ("default", "pending", "applied", "failed", "drift")


def _path(hub: str, root: Path | None = None) -> Path:
    return (root or STORE) / f"{hub}.json"


def read(hub: str, root: Path | None = None) -> dict:
    try:
        value = json.loads(_path(hub, root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write(hub: str, record: dict, root: Path | None = None) -> None:
    asrplus_policy.atomic_write(_path(hub, root), record, 0o640)


def locked(hub: str, root: Path | None = None):
    base = root or STORE
    base.mkdir(parents=True, exist_ok=True, mode=0o750)
    handle = (base / f".{hub}.lock").open("a+")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def _issue_locked(hub: str, node: str, key: bytes, key_id: str, settings: dict, *,
          note: str = "", root: Path | None = None, now: int | None = None) -> dict:
    """Sign the next revision with exactly these settings and make it desired."""
    record = read(hub, root)
    revision = int(record.get("revision") or 0) + 1
    document = asrplus_policy.sign_policy(hub, node, key_id, revision, settings, key,
                                          now=now, note=note)
    history = (record.get("history") or []) + [{
        "revision": revision, "settings": document["settings"],
        "issuedEpoch": document["issuedEpoch"], "note": document["note"]}]
    _write(hub, record | {"revision": revision, "settings": document["settings"],
                          "document": document, "history": history[-HISTORY_LIMIT:]}, root)
    return document


def issue(hub: str, node: str, key: bytes, key_id: str, settings: dict, *,
          note: str = "", root: Path | None = None, now: int | None = None) -> dict:
    """Sign and store the next revision with exactly these settings."""
    with locked(hub, root):
        return _issue_locked(hub, node, key, key_id, settings, note=note, root=root, now=now)


def change_if_needed(hub: str, node: str, key: bytes, key_id: str, updates: dict, *,
                     root: Path | None = None, now: int | None = None) -> dict | None:
    """Atomically merge only changed settings; keep unrelated policy contents."""
    changes = asrplus_policy.validate_settings(updates)
    with locked(hub, root):
        current = read(hub, root).get("settings") or {}
        effective = asrplus_policy.effective(current)
        if all(effective.get(name) == value for name, value in changes.items()):
            return None
        return _issue_locked(hub, node, key, key_id, current | changes, note="change", root=root, now=now)


def change(hub: str, node: str, key: bytes, key_id: str, updates: dict, *,
           root: Path | None = None, now: int | None = None) -> dict:
    with locked(hub, root):
        current = read(hub, root).get("settings") or {}
        return _issue_locked(hub, node, key, key_id, current | asrplus_policy.validate_settings(updates),
                             note="change", root=root, now=now)


def rollback(hub: str, node: str, key: bytes, key_id: str, *,
             root: Path | None = None, now: int | None = None) -> dict:
    """Re-issue the previous revision's settings as a new revision."""
    record = read(hub, root)
    history = record.get("history") or []
    if len(history) < 2:
        raise IntegrityError("there is no earlier policy to go back to")
    return issue(hub, node, key, key_id, history[-2]["settings"],
                 note=f"rollback to {history[-2]['revision']}", root=root, now=now)


def reset(hub: str, node: str, key: bytes, key_id: str, *,
          root: Path | None = None, now: int | None = None) -> dict:
    return issue(hub, node, key, key_id, {}, note="defaults", root=root, now=now)


def note_reported(hub: str, reported: dict, *, root: Path | None = None) -> None:
    """Remember the policy state a node last reported (from its status)."""
    clean = {"revision": reported.get("revision") if type(reported.get("revision")) is int else 0,
             "hash": str(reported.get("hash", ""))[:64],
             "source": str(reported.get("source", "default"))[:12],
             "problem": str(reported.get("problem", ""))[:120], "epoch": int(time.time())}
    with locked(hub, root):
        _write(hub, read(hub, root) | {"reported": clean}, root)


def note_result(hub: str, revision: int, result: dict, *, root: Path | None = None) -> None:
    with locked(hub, root):
        _write(hub, read(hub, root) | {"lastResult": {
            "revision": revision, "ok": result.get("ok") is True,
            "message": str(result.get("message", ""))[:200], "epoch": int(time.time())}}, root)


def badge(record: dict) -> dict:
    """The per-node status shown on the dashboard and by `asrplus policy show`."""
    desired = int(record.get("revision") or 0)
    reported = record.get("reported") or {}
    revision = reported.get("revision") if type(reported.get("revision")) is int else 0
    document = record.get("document") or {}
    known = {item["revision"] for item in record.get("history") or []}
    state = "default"
    if reported.get("source") not in (None, "applied", "default") or reported.get("problem"):
        state = "drift"
    elif revision and revision not in known:
        state = "drift"
    elif revision == desired and revision:
        state = "applied" if reported.get("hash") == document.get("digest") else "drift"
    elif revision > desired:
        state = "drift"
    elif desired > revision:
        last = record.get("lastResult") or {}
        state = "failed" if last.get("revision") == desired and last.get("ok") is False else "pending"
    return {"state": state, "desiredRevision": desired, "appliedRevision": revision,
            "message": str((record.get("lastResult") or {}).get("message", ""))[:200]
                       if state == "failed" else str(reported.get("problem", ""))[:120]}


def summary(hubs: list[str], root: Path | None = None) -> str:
    states = {badge(read(hub, root))["state"] for hub in hubs}
    return "mixed" if len(states) > 1 else (states.pop() if states else "default")
