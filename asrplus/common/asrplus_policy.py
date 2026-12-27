#!/usr/bin/env python3
"""Signed per-node settings (the "policy") for ASRPlus.

The master writes one policy per member: a versioned, signed document naming
settings from a fixed registry. A member applies a policy only when its
signature, identity and revision check out, keeps the last good copy, and
reports the revision and hash it enforces. Offline nodes keep what they have.

The signature is an HMAC with the member's own command key under a domain tag
no command or acknowledgment uses, so a signed command can never pass as a
policy. Revisions only go up, so an old policy cannot be replayed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

from asrplus_command_integrity import IntegrityError, canonical_json
import asrplus_assist_format
import asrplus_exempt_list
import asrplus_favorites

PROTOCOL_VERSION = 1
MAX_REVISION = 2**31
POLICY_FILE = "/etc/asrplus/policy.json"
LAST_GOOD_FILE = "/etc/asrplus/policy.last-good.json"
AUDIT_FILE = "/var/lib/asrplus-agent/policy-audit.jsonl"

# name -> (type, minimum, maximum, default). Every setting must be enforced on
# the node itself and must be safe to change while the controller is away.
SETTINGS: dict[str, tuple[type, int, int, int]] = {
    "talkerHistoryRows": (int, 1, 25, 25),
    # The node answers status requests no more often than this (a small board
    # such as a Raspberry Pi 3B can ask the master to poll it more gently).
    "statusMinIntervalSeconds": (int, 1, 60, 1),
    # 1: this node accepts signed fleet updates from the master's Update
    # Manager. Off unless the operator includes the node.
    "fleetUpdates": (int, 0, 1, 0),
    # Optional capacity limit (off unless the operator turns it on for this
    # node). capacity: install the patched app_rpt and admission service here.
    # capacityEnforce: refuse new callers at the limit (0 = count only).
    "capacity": (int, 0, 1, 0),
    "capacityEnforce": (int, 0, 1, 0),
    "capacityLimit": (int, 1, 999, 60),
    # Optional idle disconnect, only where the capacity limit runs (off unless
    # the operator turns it on). idleMode: 0 off, 1 monitor (shows who would
    # be disconnected, never acts), 2 enforce. Each tier has its own switch:
    # at or above Percent of the limit, a station that has not transmitted
    # for Minutes may be disconnected. Rate limits: one station per
    # MinInterval seconds, at most MaxPerHour an hour.
    "idleMode": (int, 0, 2, 0),
    "idleTier1": (int, 0, 1, 0),
    "idleTier1Percent": (int, 50, 100, 90),
    "idleTier1Minutes": (int, 1, 1440, 120),
    "idleTier2": (int, 0, 1, 0),
    "idleTier2Percent": (int, 50, 100, 96),
    "idleTier2Minutes": (int, 1, 1440, 60),
    "idleMinInterval": (int, 60, 3600, 120),
    "idleMaxPerHour": (int, 1, 30, 10),
    # Optional network bans (off unless the operator turns them on). 1: this
    # node accepts signed ban, unban and ban-list commands from the master.
    "banSharing": (int, 0, 1, 0),
    "sharedFavoritesOn": (int, 0, 1, 0),
    # Optional encrypted node-settings backups. The timer checks four bounded
    # quarter-hour windows in the selected node-local hour. Off by default.
    "settingsBackup": (int, 0, 1, 0),
    "settingsBackupHour": (int, 0, 23, 3),
    "settingsBackupRetention": (int, 1, 30, 7),
    # One-shot request from the master to restore the newest local backup. The
    # node acts once per new value, and only while its backups are on.
    "settingsRestoreRequest": (int, 0, 2147483647, 0),
    # Optional schedule control (off unless the operator turns it on). 1: this
    # node accepts signed commands to pause or resume the schedules and timers
    # it lists itself, and reports their state.
    "scheduleControl": (int, 0, 1, 0),
}
# List settings: name -> (most entries, pattern of one entry). The master
# fills capacityExempt with this network's node numbers; links between them
# never use a capacity slot.
LIST_SETTINGS: dict[str, tuple[int, str]] = {
    "capacityExempt": (500, r"[0-9]{3,10}"),
    # This network's own nodes alone. A member that pinned the master's
    # Ed25519 key exempts only these from capacityExempt and takes bridges and
    # the whitelist from the signed capacityExemptList. A member without a
    # pinned key (or a master that does not send this) uses capacityExempt as is.
    "capacityNetwork": (500, r"[0-9]{3,10}"),
    # Stations idle disconnect never touches (the operator's own list).
    "idleProtected": (200, r"[0-9]{3,10}"),
}
# One small recording the network plays to a caller it refuses (raw u-law,
# 8 kHz, the master renders it). Signed with the rest of the policy; the
# node checks the hash before it uses it. None = no recording.
BLOB_SETTINGS: dict[str, int] = {"capacityRecording": 130_000}
# Optional shared custom DTMF buttons (off unless the operator turns them on).
# None: the node keeps its own ASR buttons. A list: the node shows exactly
# these buttons in ASR (up to 24, in order) and keeps its own list aside, to
# put back when sharing is turned off. Same rules as ASR's own editor.
DTMF_SETTINGS: dict[str, int] = {"sharedDtmf": 24}
# Optional ASR Assist settings for the node (off unless the operator turns them
# on). None: the node keeps its own. Never carries the cloud API key.
ASSIST_SETTINGS = frozenset({"assistSettings"})
# The network's bridges and whitelist, scoped per ingress, signed on its own
# with the master's Ed25519 key (see asrplus_exempt_list). Only its shape is
# checked here; a node uses it only after that signature verifies.
# None = no list (no exemptions beyond capacityExempt).
EXEMPT_LIST_SETTINGS = frozenset({"capacityExemptList"})
DTMF_LABEL = re.compile(r"[^,\x00-\x1f\x7f<>]{1,40}")
DTMF_COMMAND = re.compile(r"\*[0-9A-Da-d#;]{1,40}")
DEFAULTS: dict[str, Any] = {name: spec[3] for name, spec in SETTINGS.items()} | {
    name: [] for name in LIST_SETTINGS} | {name: None for name in BLOB_SETTINGS} | {
    name: None for name in DTMF_SETTINGS} | {name: None for name in ASSIST_SETTINGS} | {name: None for name in EXEMPT_LIST_SETTINGS} | {"sharedFavorites": None}


def _valid_dtmf(name: str, value: Any) -> list[dict] | None:
    if value is None:
        return None
    if type(value) is not list or len(value) > DTMF_SETTINGS[name] or any(
            type(item) is not dict or set(item) != {"label", "command"}
            or type(item["label"]) is not str or type(item["command"]) is not str
            or item["label"] != item["label"].strip() or not DTMF_LABEL.fullmatch(item["label"])
            or not DTMF_COMMAND.fullmatch(item["command"]) for item in value):
        raise IntegrityError(f"policy setting {name} must be up to {DTMF_SETTINGS[name]} named DTMF commands")
    return [{"label": item["label"], "command": item["command"]} for item in value]


def _valid_blob(name: str, value: Any) -> dict | None:
    if value is None:
        return None
    if type(value) is not dict or set(value) != {"sha256", "data"} \
            or type(value["sha256"]) is not str or type(value["data"]) is not str \
            or not re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) or len(value["data"]) > BLOB_SETTINGS[name] * 4 // 3 + 8:
        raise IntegrityError(f"policy setting {name} must be a recording with its hash")
    try:
        raw = base64.b64decode(value["data"], validate=True)
    except ValueError:
        raise IntegrityError(f"policy setting {name} is not valid data") from None
    if not 0 < len(raw) <= BLOB_SETTINGS[name] or hashlib.sha256(raw).hexdigest() != value["sha256"]:
        raise IntegrityError(f"policy setting {name} does not match its hash")
    return {"sha256": value["sha256"], "data": value["data"]}


def _valid_list(name: str, value: Any) -> list[str]:
    most, pattern = LIST_SETTINGS[name]
    if (type(value) is not list or len(value) > most
            or any(type(item) is not str or not re.fullmatch(pattern, item) for item in value)
            or value != sorted(set(value))):
        raise IntegrityError(f"policy setting {name} must be a sorted list of up to {most} node numbers")
    return list(value)


def validate_settings(settings: Any) -> dict[str, Any]:
    """Only registered settings, within their limits. Anything else is refused."""
    if not isinstance(settings, dict):
        raise IntegrityError("policy settings must be an object")
    cleaned: dict[str, Any] = {}
    for name, value in settings.items():
        if name in LIST_SETTINGS:
            cleaned[name] = _valid_list(name, value)
            continue
        if name in BLOB_SETTINGS:
            cleaned[name] = _valid_blob(name, value)
            continue
        if name in DTMF_SETTINGS:
            cleaned[name] = _valid_dtmf(name, value)
            continue
        if name in ASSIST_SETTINGS:
            try:
                cleaned[name] = None if value is None else asrplus_assist_format.check(value)
            except asrplus_assist_format.AssistError as error:
                raise IntegrityError(f"policy setting {name}: {error}") from None
            continue
        if name in EXEMPT_LIST_SETTINGS:
            try:
                cleaned[name] = asrplus_exempt_list.check_blob(value)
            except asrplus_exempt_list.ListError as error:
                raise IntegrityError(f"policy setting {name}: {error}") from None
            continue
        if name == "sharedFavorites":
            try:
                cleaned[name] = None if value is None else asrplus_favorites.validate_delivery(value)
            except asrplus_favorites.FavoritesError as error:
                raise IntegrityError(str(error)) from None
            continue
        spec = SETTINGS.get(name)
        if spec is None:
            raise IntegrityError(f"unknown policy setting: {str(name)[:40]}")
        kind, low, high, _ = spec
        if type(value) is not kind or not low <= value <= high:
            raise IntegrityError(f"policy setting {name} must be {low} to {high}")
        cleaned[name] = value
    return cleaned


def effective(settings: dict | None) -> dict[str, Any]:
    return DEFAULTS | validate_settings(settings or {})


def _body(document: dict) -> dict:
    return {key: value for key, value in document.items() if key not in {"digest", "signature"}}


def digest(document: dict) -> str:
    return hashlib.sha256(canonical_json(_body(document))).hexdigest()


def _mac(document: dict, key: bytes) -> str:
    return hmac.new(key, b"asrplus-policy-v1\0" + canonical_json(_body(document)),
                    hashlib.sha256).hexdigest()


def sign_policy(hub: str, node: str, key_id: str, revision: int, settings: dict,
                key: bytes, *, now: int | None = None, note: str = "") -> dict:
    if not 1 <= revision < MAX_REVISION:
        raise IntegrityError("policy revision is out of range")
    document = {"protocolVersion": PROTOCOL_VERSION, "hub": hub, "localNode": str(node),
                "keyId": key_id, "revision": revision,
                "issuedEpoch": int(time.time()) if now is None else int(now),
                "settings": validate_settings(settings), "note": str(note)[:80]}
    document["digest"] = digest(document)
    document["signature"] = _mac(document, key)
    return document


def verify_policy(document: Any, key: bytes, key_id: str, hub: str, node: str) -> str:
    """Return the policy hash, or raise IntegrityError."""
    if not isinstance(document, dict) or document.get("protocolVersion") != PROTOCOL_VERSION:
        raise IntegrityError("policy protocol version is invalid")
    if set(document) != {"protocolVersion", "hub", "localNode", "keyId", "revision",
                         "issuedEpoch", "settings", "note", "digest", "signature"}:
        raise IntegrityError("policy has unexpected fields")
    if document["hub"] != hub or str(document["localNode"]) != str(node):
        raise IntegrityError("policy identity mismatch")
    if document["keyId"] != key_id:
        raise IntegrityError("policy key ID mismatch")
    revision = document["revision"]
    if type(revision) is not int or not 1 <= revision < MAX_REVISION:
        raise IntegrityError("policy revision is invalid")
    if not hmac.compare_digest(str(document["digest"]), digest(document)):
        raise IntegrityError("policy digest is invalid")
    if not hmac.compare_digest(str(document["signature"]), _mac(document, key)):
        raise IntegrityError("policy signature is invalid")
    validate_settings(document["settings"])
    return document["digest"]


def _ack_mac(ack: dict, key: bytes) -> str:
    body = {name: value for name, value in ack.items() if name != "ackSignature"}
    return hmac.new(key, b"asrplus-policy-ack-v1\0" + canonical_json(body),
                    hashlib.sha256).hexdigest()


def sign_policy_ack(result: dict, hub: str, key: bytes, key_id: str) -> dict:
    ack = dict(result) | {"protocolVersion": PROTOCOL_VERSION, "hub": hub, "keyId": key_id,
                          "completedEpoch": int(time.time())}
    ack["ackSignature"] = _ack_mac(ack, key)
    return ack


def verify_policy_ack(ack: Any, key: bytes, key_id: str, hub: str) -> dict:
    if (not isinstance(ack, dict) or ack.get("protocolVersion") != PROTOCOL_VERSION
            or ack.get("hub") != hub or ack.get("keyId") != key_id):
        raise IntegrityError("policy acknowledgment identity mismatch")
    if not hmac.compare_digest(str(ack.get("ackSignature", "")), _ack_mac(ack, key)):
        raise IntegrityError("policy acknowledgment signature is invalid")
    return ack


def atomic_write(path: Path, payload: dict, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode & 0o640)  # never world-accessible, whatever the caller asks
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def audit(path: Path, event: str, ok: bool, detail: str = "", revision: int = 0) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"epoch": int(time.time()), "event": event, "ok": ok,
                                     "revision": revision, "detail": detail[:160]}) + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def load_active(key: bytes, key_id: str, hub: str, node: str, *,
                policy_path: Path, last_good_path: Path) -> dict:
    """What this node enforces right now, from verified documents only.

    Returns {revision, hash, source, settings, problem}. `source` is "applied"
    (the current file verifies), "last-good" (the current file was damaged or
    altered) or "default" (nothing verifies; built-in defaults).
    """
    problem = ""
    for source, path in (("applied", policy_path), ("last-good", last_good_path)):
        document = _read(path)
        if document is None:
            if source == "applied" and path.exists():
                problem = "policy file is unreadable"
            continue
        try:
            document_hash = verify_policy(document, key, key_id, hub, node)
        except IntegrityError as error:
            problem = problem or str(error)
            continue
        return {"revision": document["revision"], "hash": document_hash, "source": source,
                "settings": effective(document["settings"]), "problem": problem}
    return {"revision": 0, "hash": "", "source": "default", "settings": dict(DEFAULTS),
            "problem": problem}


def apply_policy(document: Any, key: bytes, key_id: str, hub: str, node: str, *,
                 policy_path: Path, last_good_path: Path, audit_path: Path) -> dict:
    """Verify and apply a policy; returns the (unsigned) result for the ack.

    Never changes the active policy unless the document is valid and newer (or
    identical to what is already applied, which just re-acknowledges).
    """
    active = load_active(key, key_id, hub, node, policy_path=policy_path,
                         last_good_path=last_good_path)
    revision = document.get("revision", 0) if isinstance(document, dict) else 0
    try:
        new_hash = verify_policy(document, key, key_id, hub, node)
        if active["source"] == "applied" and revision == active["revision"]:
            if new_hash != active["hash"]:
                raise IntegrityError("policy revision was reused with different content")
        elif revision <= active["revision"]:
            raise IntegrityError(f"policy revision {revision} is not newer than {active['revision']}")
    except IntegrityError as error:
        audit(audit_path, "policy-rejected", False, str(error), revision if type(revision) is int else 0)
        return {"ok": False, "revision": active["revision"], "hash": active["hash"],
                "message": str(error)[:200]}
    if active["source"] == "applied" and revision == active["revision"]:
        return {"ok": True, "revision": revision, "hash": new_hash, "message": "already applied"}
    # Keep the current verified policy as the fallback before replacing it.
    current = _read(policy_path)
    if active["source"] == "applied" and current is not None:
        atomic_write(last_good_path, current)
    atomic_write(policy_path, document)
    audit(audit_path, "policy-applied", True, "", revision)
    return {"ok": True, "revision": revision, "hash": new_hash, "message": "applied"}


__all__ = [
    "ASSIST_SETTINGS", "AUDIT_FILE", "BLOB_SETTINGS", "DEFAULTS", "DTMF_SETTINGS", "LAST_GOOD_FILE", "LIST_SETTINGS", "POLICY_FILE", "SETTINGS", "apply_policy",
    "digest", "effective", "load_active", "sign_policy", "sign_policy_ack", "validate_settings",
    "verify_policy", "verify_policy_ack",
]
