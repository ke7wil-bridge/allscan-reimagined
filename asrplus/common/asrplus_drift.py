#!/usr/bin/env python3
"""Config drift guard, on the master: optional, off by default.

Watches a short list of settings files on the master and tells you through the
Alerts channels when one of them changes without being approved: different
contents, different owner or permissions, or gone. Each file's approved state
is remembered when it is added; "Accept current files" approves what is there
now. It only reads the files. It never changes, restores or reapplies one.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any

import asrplus_capacity_network as capnet

MAX_FILES = 20
PATH = re.compile(r"/(?:etc|opt|usr/local/etc)/[A-Za-z0-9._@+/-]{1,200}")
SUGGESTED = ["/etc/asterisk/rpt.conf", "/etc/asterisk/extensions.conf", "/etc/asterisk/manager.conf",
             "/etc/allscan-reimagined/config.json"]
DEFAULTS = {"on": False, "files": list(SUGGESTED)}


class DriftError(ValueError):
    pass


def clean_files(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_FILES:
        raise DriftError(f"Watch up to {MAX_FILES} files.")
    seen: list[str] = []
    for item in value:
        text = str(item).strip()
        if not PATH.fullmatch(text) or ".." in text.split("/") or "//" in text or text.endswith("/"):
            raise DriftError("Files must be full paths under /etc or /opt, for example /etc/asterisk/rpt.conf.")
        if text not in seen:
            seen.append(text)
    return seen


def clean(change: Any, current: dict) -> dict:
    if not isinstance(change, dict) or set(change) - set(DEFAULTS):
        raise DriftError("Invalid config drift settings.")
    merged = current | change
    if type(merged["on"]) is not bool:
        raise DriftError("The drift guard must be on or off.")
    merged["files"] = clean_files(merged["files"])
    return merged


def normalize(saved: Any) -> dict:
    saved = saved if isinstance(saved, dict) else {}
    try:
        files = clean_files(saved["files"]) if "files" in saved else list(SUGGESTED)
    except DriftError:
        files = list(SUGGESTED)
    return {"on": saved.get("on") is True, "files": files}


def fingerprint(env: capnet.Env, path: str) -> str:
    """One short string for a file's contents, owner and permissions; 'missing' if it is not a file."""
    real = env.path(path.lstrip("/"))
    try:
        info = real.stat()
        if not real.is_file():
            return "missing"
        digest = hashlib.sha256()
        with open(real, "rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    return f"{digest.hexdigest()[:16]}:{info.st_uid}:{info.st_gid}:{info.st_mode & 0o7777:o}"


def capture(env: capnet.Env, settings: dict, state: dict, everything: bool = False) -> None:
    """Approve files that have no approved state yet (or all of them) and forget files no longer watched."""
    baseline = state.setdefault("drift", {})
    watched = settings["drift"]["files"]
    for path in [path for path in baseline if path not in watched]:
        del baseline[path]
    for path in watched:
        if everything or path not in baseline:
            baseline[path] = fingerprint(env, path)


def _what(old: str, new: str) -> str:
    if new == "missing":
        return "was removed"
    if new == "unreadable":
        return "can no longer be read"
    if old == "missing":
        return "appeared"
    before, after = old.split(":"), new.split(":")
    if before[0] != after[0]:
        return "changed"
    return "has different permissions or owner"


def problems(env: capnet.Env, settings: dict, state: dict | None) -> dict:
    """One condition per watched file that no longer matches its approved state."""
    drift = settings.get("drift") or DEFAULTS
    baseline = ((state or {}).get("drift") or {})
    if not drift["on"]:
        return {}
    active = {}
    for path in drift["files"]:
        approved = baseline.get(path)
        if not isinstance(approved, str):
            continue  # not approved yet: the next pass records it
        now = fingerprint(env, path)
        if now != approved:
            active["drift:" + path] = {"kind": "drift", "urgent": False,
                                       "text": f"{path} {_what(approved, now)} since it was approved. "
                                               f"If that was on purpose, choose Accept current files."}
    return active
