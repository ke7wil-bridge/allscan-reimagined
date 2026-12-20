"""Kick and Global Ban enforcement inside ASR's own bridge path (#708).

ASR cannot assume it owns the reflector a YSF, P25, NXDN, M17 or D-Star bridge talks
to: on Docker nodes it is often the owner's own container, and many nodes use
a public reflector. So, like the DMR relay, ASR enforces Kick and Ban where it
does own the traffic: between the gateway (or the M17 connector) and the
AllStar side of the bridge. A kicked station's audio is refused there for a
bounded hold, and a banned station's audio is refused until the ban ends.

This module is the shared administration half: it answers the standalone
administration helper's requests, publishes the capability manifest the web
API reads, keeps the applied Global Ban policy across restarts, and answers
``blocked()`` for the packet path. It never touches the reflector itself.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Iterable

ADAPTER = "asr-bridge-path-filter"
KICK_CONTRACT = "disconnect-hold-v1"
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
IDENTITY_RE = re.compile(r"^[A-Z0-9][A-Z0-9_.\/-]{0,14}$")
NONCE_RE = re.compile(r"^[a-f0-9]{32}$")
DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
SUFFIX_RE = re.compile(r"[-/][A-Z0-9]{1,4}$")
SUPPORTED = {"ysf", "p25", "nxdn", "m17", "dstar"}
# Paths may be moved only for the self-test; the units never set these.
RUNTIME_ROOT = Path(os.environ.get("ASR_KICK_RUNTIME_ROOT", "/run/asr-standalone-admin"))
STATE_ROOT = Path(os.environ.get("ASR_KICK_STATE_ROOT", "/var/lib/asr-kick-filter"))
# The rosters the dashboard shows. A Kick must name a station that is
# connected now, so the adapter checks the same lists the card was drawn from.
HOST_ROSTER_DIR = Path(os.environ.get("ASR_KICK_HOST_ROSTER_DIR", "/run/allscan-reimagined-bridge-clients-host"))
MANAGED_ROSTER = Path(os.environ.get("ASR_KICK_MANAGED_ROSTER", "/var/www/html/asr/asr-connected-clients.json"))
ROSTER_MAX_AGE = 90
HEARD_SECONDS = 120
# D-Star reflectors share no roster: its card lists stations heard in the last
# 30 minutes, so any of those may be kicked.
HEARD_SECONDS_BY_MODE = {"dstar": 1800}


def kick_hold_seconds() -> int:
    """Same 60 s default and 30..3600 s bounds as the native reflector proxy."""
    try:
        value = int(os.environ.get("ASR_KICK_HOLD_SECONDS", "60"))
    except ValueError:
        value = 60
    return max(30, min(3600, value))


def normalize(raw: Any) -> str:
    value = raw.decode("ascii", "ignore") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    value = value.replace("\0", " ").strip().upper()
    parts = value.rsplit(None, 1)
    if len(parts) == 2 and len(parts[1]) == 1 and parts[1].isalpha():
        value = parts[0].rstrip()  # "KE7WIL B": a D-Star/M17 module letter
    return value if IDENTITY_RE.fullmatch(value) else ""


def base_identity(identity: str) -> str:
    """KE7WIL-02 (M17 module/SSID) and KE7WIL/P belong to callsign KE7WIL."""
    return SUFFIX_RE.sub("", identity) or identity


def rule_matches(identity: str, rules: Iterable[str]) -> bool:
    candidates = {identity, base_identity(identity)}
    for rule in rules:
        if rule.endswith("*"):
            if any(item.startswith(rule[:-1]) for item in candidates):
                return True
        elif rule in candidates:
            return True
    return False


def active_rules(policy: dict[str, Any], now: float | None = None) -> list[str]:
    """Permanent rules plus timed bans that have not expired yet."""
    now = int(time.time() if now is None else now)
    rules = [str(value).strip().upper() for value in policy.get("rules", [])]
    timed = policy.get("timedBans", {})
    if isinstance(timed, dict):
        for identity, details in timed.items():
            expiry = details.get("expiresAt", details.get("expires", 0)) if isinstance(details, dict) else details
            try:
                if int(expiry) > now:
                    rules.append(str(identity).strip().upper())
            except (TypeError, ValueError):
                continue
    valid = set()
    for rule in rules:
        body = rule[:-1] if rule.endswith("*") else rule
        if body and IDENTITY_RE.fullmatch(body):
            valid.add(rule)
    return sorted(valid)


def atomic_json(path: Path, payload: Any, mode: int = 0o640) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".asr-kick-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _roster_identities(bridge_id: str, now: float, host_dir: Path, managed: Path) -> set[str]:
    found: set[str] = set()
    for path, key in ((host_dir / f"{bridge_id}.json", "clients"), (managed, bridge_id)):
        try:
            info = path.stat()
            if now - info.st_mtime > ROSTER_MAX_AGE or info.st_size > 2 * 1024 * 1024:
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        rows = payload.get(key) if isinstance(payload, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("connected") is False:
                continue
            for field in ("callsign", "identity", "name"):
                if (identity := normalize(row.get(field, ""))):
                    found.add(base_identity(identity))
                    break
    return found


class KickAdmin:
    """Administration adapter for one bridge; call ``poll()`` often."""

    def __init__(self, bridge_id: str, mode: str, *, runtime_root: Path = RUNTIME_ROOT,
                 state_root: Path = STATE_ROOT, host_roster_dir: Path = HOST_ROSTER_DIR,
                 managed_roster: Path = MANAGED_ROSTER, hold_seconds: int | None = None) -> None:
        if not ID_RE.fullmatch(bridge_id):
            raise ValueError("Invalid ASR bridge identifier.")
        if mode not in SUPPORTED:
            raise ValueError("Unsupported bridge protocol for the bridge-path filter.")
        self.bridge_id, self.mode = bridge_id, mode
        self.runtime = runtime_root / bridge_id
        self.state_path = state_root / bridge_id / "policy.json"
        self.host_roster_dir, self.managed_roster = host_roster_dir, managed_roster
        self.hold = hold_seconds or kick_hold_seconds()
        self.kicked: dict[str, float] = {}
        self.heard: dict[str, float] = {}
        self.policy: dict[str, Any] = {}
        self.rules: list[str] = []
        self.rules_epoch = 0
        self.last_manifest = 0.0
        self.dropped = 0
        # systemd creates this directory (RuntimeDirectoryMode=0755); the web
        # API reads the manifest in it, as it does every adapter's.
        self.runtime.mkdir(parents=True, exist_ok=True, mode=0o755)
        self.state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._load_policy()

    # -- policy ---------------------------------------------------------
    def _load_policy(self) -> None:
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            return
        if isinstance(payload, dict) and DIGEST_RE.fullmatch(str(payload.get("digest", ""))):
            self.policy = payload
            self._refresh_rules(force=True)

    def _refresh_rules(self, now: float | None = None, force: bool = False) -> None:
        now = time.time() if now is None else now
        if force or int(now) != self.rules_epoch:
            self.rules = active_rules(self.policy, now) if self.policy else []
            self.rules_epoch = int(now)

    def apply_policy(self, policy: Any) -> str:
        if not isinstance(policy, dict) or not DIGEST_RE.fullmatch(str(policy.get("digest", ""))):
            raise ValueError("Global ban policy digest is invalid.")
        rules = policy.get("rules", [])
        timed = policy.get("timedBans", {})
        if not isinstance(rules, list) or not isinstance(timed, dict):
            raise ValueError("Global ban policy is invalid.")
        self.policy = {"rules": [str(rule) for rule in rules], "timedBans": timed,
                       "digest": str(policy["digest"])}
        atomic_json(self.state_path, self.policy, 0o600)
        self._refresh_rules(force=True)
        return self.policy["digest"]

    @property
    def digest(self) -> str:
        return str(self.policy.get("digest", ""))

    # -- packet path ----------------------------------------------------
    def kick_held(self, identity: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        key = base_identity(identity)
        until = self.kicked.get(key, 0.0)
        if until and until <= now:
            self.kicked.pop(key, None)
            return False
        return bool(until)

    def blocked(self, identities: Iterable[str], now: float | None = None) -> str:
        """'kick' or 'ban' when any identity of this frame is refused, else ''."""
        now = time.time() if now is None else now
        self._refresh_rules(now)
        reason = ""
        for identity in identities:
            if not identity:
                continue
            self.heard[base_identity(identity)] = now
            if self.kick_held(identity, now):
                reason = "kick"
            elif not reason and self.rules and rule_matches(identity, self.rules):
                reason = "ban"
        if reason:
            self.dropped += 1
        return reason

    # -- administration -------------------------------------------------
    def current(self, identity: str, now: float) -> bool:
        key = base_identity(identity)
        window = HEARD_SECONDS_BY_MODE.get(self.mode, HEARD_SECONDS)
        if now - self.heard.get(key, -window - 1) <= window:
            return True
        return key in _roster_identities(self.bridge_id, now, self.host_roster_dir, self.managed_roster)

    def kick(self, identity: str, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        identity = normalize(identity)
        if not identity:
            raise ValueError("Invalid bridge client identity.")
        if not self.current(identity, now):
            raise ValueError("Client was no longer connected or could not be kicked.")
        self.kicked[base_identity(identity)] = now + self.hold
        return {"identity": identity, "removed": 1, "enforcement": KICK_CONTRACT,
                "holdSeconds": self.hold}

    def applied_kicks(self, now: float | None = None) -> dict[str, int]:
        now = time.time() if now is None else now
        return {key: int(until) for key, until in sorted(self.kicked.items()) if until > now}

    def handle_requests(self) -> None:
        for path in sorted(self.runtime.glob("request-*.json")):
            response, nonce = None, ""
            try:
                request = json.loads(path.read_text(encoding="utf-8"))
                nonce = str(request["nonce"])
                if not NONCE_RE.fullmatch(nonce) or path.name != f"request-{nonce}.json":
                    raise ValueError("Invalid request nonce.")
                action = request.get("action")
                if (request.get("schema") != 1 or request.get("bridgeId") != self.bridge_id
                        or request.get("mode") != self.mode):
                    raise ValueError("Request targets another bridge.")
                response = {"schema": 1, "nonce": nonce, "bridgeId": self.bridge_id,
                            "mode": self.mode, "action": action, "ok": False, "verified": False}
                if action == "reconcile":
                    digest = self.apply_policy(request.get("policy"))
                    response.update(ok=True, verified=True, appliedPolicyDigest=digest, removed=0)
                elif action == "kick":
                    response.update(ok=True, verified=True, **self.kick(str(request.get("identity", ""))))
                else:
                    raise ValueError("Unsupported bridge administrative action.")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                if isinstance(response, dict) and NONCE_RE.fullmatch(nonce):
                    response["error"] = str(exc)
                else:
                    path.unlink(missing_ok=True)
                    continue
            atomic_json(self.runtime / f"result-{nonce}.json", response)
            path.unlink(missing_ok=True)

    def manifest(self, healthy: bool, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        policy_ready = healthy and bool(DIGEST_RE.fullmatch(self.digest))
        return {
            "schema": 1, "bridgeId": self.bridge_id, "mode": self.mode,
            "adapter": ADAPTER, "heartbeatEpoch": int(now),
            "enforcementEvidence": "relay-observed-v1", "enforcementPoint": "bridge-path",
            "healthy": bool(healthy), "listClients": False,
            "kickClient": bool(healthy), "kickContract": KICK_CONTRACT,
            "kickRequiresCurrentSession": True, "kickAllowsImmediateReconnect": False,
            "kickHoldSeconds": self.hold, "appliedKicks": self.applied_kicks(now),
            "banClient": policy_ready, "unbanClient": policy_ready, "listBans": policy_ready,
            "banContract": "global-timed-v1", "appliedPolicyDigest": self.digest,
            "droppedFrames": self.dropped,
        }

    def poll(self, healthy: bool = True, now: float | None = None) -> None:
        self.handle_requests()
        now = time.time() if now is None else now
        cutoff = now - HEARD_SECONDS_BY_MODE.get(self.mode, HEARD_SECONDS)
        if len(self.heard) > 256:
            self.heard = {key: seen for key, seen in self.heard.items() if seen >= cutoff}
        if now - self.last_manifest >= 1 or now < self.last_manifest:
            atomic_json(self.runtime / "capabilities.json", self.manifest(healthy, now), 0o644)
            self.last_manifest = now
