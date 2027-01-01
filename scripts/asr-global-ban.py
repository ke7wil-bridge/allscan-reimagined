#!/usr/bin/env python3
"""ASR Global Ban: one callsign policy enforced across every ASR bridge.

The policy is stored under /var/lib/allscan-reimagined/admin. Native bridge
adapters (DMR, YSF, P25, NXDN, M17) reconcile it through the standalone
administration helper, AllStar/EchoLink through the ASL ban helper, and
Zello reads it directly. Zello Kick suppresses the current or next stream.
"""
import argparse
import fcntl
import importlib.util
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

GLOBAL_BAN_ROOT = Path(os.environ.get("ASR_GLOBAL_BAN_ROOT", "/var/lib/allscan-reimagined/admin"))
BLACKLIST = str(GLOBAL_BAN_ROOT / "global-bans.list")
TIMED_BANS = str(GLOBAL_BAN_ROOT / "asr-timed-bans.json")
AUDIT_LOG = str(GLOBAL_BAN_ROOT / "asr-admin-audit.jsonl")
ADMIN_LOCK = str(GLOBAL_BAN_ROOT / ".asr-global-ban.lock")
CONFIG = "/etc/allscan-reimagined/config.json"
ZELLO_TALKERS = "/var/www/html/allscan/zello-talkers.json"
# The isolated Zello runtime publishes one snapshot instead of that file: its own
# directory on a native node, the shared status directory on a Docker node.
ZELLO_SNAPSHOTS = ("/opt/allscan-reimagined-bridges/zello/dashboard/external-dashboard.json",
                   "/run/allscan-reimagined-bridge-control/zello-dashboard.json")
ZELLO_KICKS = str(GLOBAL_BAN_ROOT / "asr-zello-kicks.json")
ZELLO_EXACT_BANS = str(GLOBAL_BAN_ROOT / "asr-zello-exact-bans.json")
STANDALONE_ADMIN_HELPER = "/usr/local/sbin/allscan-reimagined-standalone-admin"
ASL_BAN_HELPER = "/usr/local/sbin/allscan-reimagined-asl-ban"
TGIF_SESSION_HELPER = os.environ.get("ASR_TGIF_SESSION_HELPER", "/usr/local/sbin/allscan-reimagined-tgif-user-session")
BAN_DURATIONS = {"15m": 15 * 60, "1h": 60 * 60, "1w": 7 * 24 * 60 * 60, "30d": 30 * 24 * 60 * 60, "permanent": 0}
RULE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_./-]{0,14}\*?$")
RADIO_CALL = re.compile(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}")
ALIAS_MARKER = "# ASR-ZELLO-ALIAS "
PROTECTED_IDENTITIES = {"RFCKRD0", "YSF-LIVE", "KF0WSS"}


def normalize(value: str) -> str:
    rule = value.strip().upper()
    if not RULE_RE.fullmatch(rule):
        raise ValueError("Global Ban rule must be an identity/prefix using A-Z, 0-9, _, /, . or -, with optional trailing *.")
    return rule


# Zello Kick is an exact identity in the existing JSON session store,
# not a global policy token. Encode whitespace across the sudo boundary.
ZELLO_KICK_TOKEN_PREFIX = "ZELLO_EXACT_HEX_"
ZELLO_NAME_RE = re.compile(r"^[A-Z0-9 @._#/+:-]{1,48}$")


def decode_zello_kick_identity(value):
    if value.startswith(ZELLO_KICK_TOKEN_PREFIX):
        encoded = value[len(ZELLO_KICK_TOKEN_PREFIX):]
        if not re.fullmatch(r"[A-F0-9]{2,96}", encoded) or len(encoded) % 2:
            raise ValueError("Invalid encoded Zello identity.")
        try:
            name = bytes.fromhex(encoded).decode("ascii")
        except (ValueError, UnicodeError) as exc:
            raise ValueError("Invalid encoded Zello identity.") from exc
        if name != name.strip().upper() or not ZELLO_NAME_RE.fullmatch(name):
            raise ValueError("Invalid exact Zello identity.")
        return name
    name = normalize(value)
    if name.endswith("*"):
        raise ValueError("Kick requires one exact callsign, not a prefix.")
    return name


def protected_identities():
    identities = set(PROTECTED_IDENTITIES)
    try:
        with open(CONFIG, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return identities
    if not isinstance(payload, dict):
        return identities
    local_callsign = str(payload.get("callsign") or "").strip().upper()
    if re.fullmatch(r"[A-Z0-9][A-Z0-9_./-]{0,14}", local_callsign):
        identities.add(local_callsign)
    for value in payload.get("filteredStations", []):
        identity = str(value).strip().upper()
        if re.fullmatch(r"[A-Z0-9][A-Z0-9_./-]{0,14}", identity):
            identities.add(identity)
    # The node's own AllStar number, its bridge nodes and the shared Net
    # Bridge node are infrastructure, never ban targets. A prefix rule that
    # would cover any of them (for example 6749* or 1*) is refused too.
    nodes = [payload.get("node"), "1999"]
    nodes += [bridge.get("node") for bridge in payload.get("bridges", []) if isinstance(bridge, dict)]
    for value in nodes:
        node = str(value or "").strip()
        if re.fullmatch(r"[0-9]{3,10}", node):
            identities.add(node)
    return identities


def protected_identity_for_rule(rule):
    prefix = rule[:-1] if rule.endswith("*") else rule
    return next((identity for identity in sorted(protected_identities()) if identity == rule or (rule.endswith("*") and identity.startswith(prefix))), "")


def assert_ban_allowed(rule):
    identity = protected_identity_for_rule(rule)
    if identity:
        raise ValueError(f"{identity} is a protected ASR service/probe identity and cannot be globally banned.")


@contextmanager
def admin_lock():
    directory = os.path.dirname(ADMIN_LOCK)
    if not os.path.isdir(directory):
        raise RuntimeError("ASR Global Ban storage is unavailable.")
    descriptor = os.open(ADMIN_LOCK, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def reconcile_standalone_bans(actor="system"):
    if not os.path.isfile(STANDALONE_ADMIN_HELPER) or not os.access(STANDALONE_ADMIN_HELPER, os.X_OK):
        # Never report successful global enforcement when a configured native
        # bridge has no policy reconciliation helper installed.
        with open(CONFIG, "r", encoding="utf-8") as handle:
            config = json.load(handle)
        native = any(
            isinstance(bridge, dict)
            and str(bridge.get("mode") or bridge.get("type") or bridge.get("id") or "").lower().startswith(("dmr", "ysf", "p25", "nxdn", "m17", "dstar"))
            for bridge in config.get("bridges", [])
        )
        if native:
            raise RuntimeError("Native ASR Global Ban enforcement helper is unavailable.")
        return {"verified": False, "applied": [], "skipped": [], "unavailable": True}
    try:
        completed = subprocess.run(
            [STANDALONE_ADMIN_HELPER, "reconcile-all", "--actor", actor],
            check=False, capture_output=True, text=True, timeout=75,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Standalone bridge Global Ban reconciliation failed.") from exc
    payload = None
    for line in reversed(completed.stdout.splitlines()):
        try:
            candidate = json.loads(line)
        except ValueError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
            break
    if completed.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is not True:
        raise RuntimeError(str((payload or {}).get("error") or "Standalone bridge Global Ban reconciliation failed."))
    if payload.get("verified") is not True:
        # A bridge with no ban-capable native adapter (for example a wizard
        # YSF/P25/NXDN bridge without a native-admin proxy) is reported as
        # skipped. That is partial enforcement, not a reconciliation failure:
        # return it so global_enforcement_verified() reports
        # partial_pending_enforcement instead of failing list/ban/expire (#129).
        skipped = payload.get("skipped")
        if not isinstance(skipped, list) or not skipped:
            raise RuntimeError(str(payload.get("error") or "Standalone bridge Global Ban reconciliation failed."))
    return payload


def reconcile_beacon_bans(rules):
    """Return explicit pending status, never certify an unavailable room."""
    state_path = GLOBAL_BAN_ROOT / "beacon-global-bans.json"
    try:
        config = json.loads(Path(CONFIG).read_text())
        cards = [b for b in config.get("bridges", []) if isinstance(b, dict) and b.get("mode") == "beacon"]
        if not cards and not state_path.exists() and not state_path.is_symlink():
            return {"status": "not-configured", "verified": True}
        if len(cards) != 1 or cards[0].get("id") != "beacon":
            raise ValueError("Beacon room configuration unavailable")
        def load(name):
            path = Path("/usr/local/libexec/allscan-reimagined") / (name + ".py")
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        ctl = load("asr-beacon-control")
        adapter = load("asr-beacon-global-ban")
        config = ctl.secure_json(Path(CONFIG), settings_config=True)
        def current_status():
            status = ctl.secure_json(ctl.STATUS)
            if not ctl.valid_status(config, status, time.time()) or status["bridge"].get("connected") is not True:
                raise ValueError("Beacon room unavailable")
            room = status["bridge"].get("room")
            identity = room.get("id") if isinstance(room, dict) else None
            if type(identity) not in (int, str) or not str(identity):
                raise ValueError("Beacon room identity unavailable")
            return str(identity), status
        room, snapshot = current_status()
        def guard():
            if current_status()[0] != room:
                raise ValueError("Beacon room changed")
        participants = None
        roster = snapshot.get("participants", {})
        if isinstance(roster, dict) and roster.get("authoritative") is True and isinstance(roster.get("list"), list):
            from datetime import datetime
            try:
                age = time.time() - datetime.fromisoformat(roster["checked_at"].replace("Z", "+00:00")).timestamp()
                if -2 <= age <= 75:
                    participants = {r["callsign"] for r in roster["list"] if isinstance(r, dict)
                                    and r.get("type") == "user" and r.get("this_bridge") is not True
                                    and isinstance(r.get("callsign"), str) and adapter.ROOM_CALL.fullmatch(r["callsign"])}
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
        return adapter.reconcile(state_path, room, rules, protected_identities(), ctl.vendor_call, guard, participants)
    except Exception:
        # Vendor messages may contain private identifiers. Do not forward them.
        return {"status": "pending", "verified": False,
                "error": "Beacon room enforcement or ownership could not be verified."}


def reconcile_global_backends(rules, actor="system"):
    standalone = reconcile_standalone_bans(actor)
    beacon = reconcile_beacon_bans(rules)
    if beacon.get("verified") is not True:
        standalone = dict(standalone)
        standalone["skipped"] = sorted(set(standalone.get("skipped") or []) | {"beacon"})
        standalone["verified"] = False
    standalone["beacon"] = beacon
    return standalone


def global_enforcement_verified(asl, standalone):
    """Never certify a global operation when a native adapter was skipped."""
    return (asl.get("status") == "applied"
            and not ((asl.get("applied") or {}).get("unmappedGlobalRules"))
            and standalone.get("verified") is True
            and not standalone.get("skipped")
            and not standalone.get("failures")
            and not standalone.get("unavailable"))


def reconcile_asl_bans():
    if not os.path.isfile(ASL_BAN_HELPER) or not os.access(ASL_BAN_HELPER, os.X_OK):
        return {"status": "unavailable", "error": "AllStar/EchoLink adapter is unavailable."}
    try:
        result = subprocess.run([ASL_BAN_HELPER, "sync"], capture_output=True, text=True, timeout=25)
        payload = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return {"status": "failed", "error": "AllStar/EchoLink ban reconciliation did not complete."}
    if not isinstance(payload, dict):
        return {"status": "failed", "error": "AllStar/EchoLink ban reconciliation returned invalid output."}
    if result.returncode != 0 or payload.get("ok") is not True:
        return {"status": "failed", "error": str(payload.get("error") or "AllStar/EchoLink ban reconciliation failed.")[:180]}
    applied = payload.get("applied") if isinstance(payload.get("applied"), dict) else {}
    pending = payload.get("applied", {}).get("pending", {}) if applied else {}
    if isinstance(pending, dict) and pending.get("echolink"):
        return {"status": "failed", "error": str(pending["echolink"])[:180], **payload}
    status = "partial" if applied.get("unmappedGlobalRules") else "applied"
    return {"status": status, **payload}


def refresh_connected_clients():
    """Refresh the bridge cards' connected lists now instead of in ~20 s."""
    try:
        subprocess.run(["systemctl", "start", "--no-block", "allscan-reimagined-bridge-clients.service"],
                       capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def reconcile_tgif_bans(force=False):
    """Mirror callsign bans onto the signed-in TGIF talkgroup's access list.

    TGIF is a separate network: its result is reported on its own and never
    changes whether ASR's own enforcement is verified.
    """
    if not os.path.isfile(TGIF_SESSION_HELPER) or not os.access(TGIF_SESSION_HELPER, os.X_OK):
        return {"status": "unavailable", "error": "TGIF session helper is unavailable."}
    command = [TGIF_SESSION_HELPER, "ban-sync", "node"] + (["--force"] if force else [])
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"status": "failed", "reason": "timeout", "error": "TGIF ban sync timed out."}
    except OSError:
        return {"status": "failed", "reason": "launch_failed", "error": "TGIF ban sync could not start."}
    payload = None
    for line in reversed(completed.stdout.splitlines()):
        try:
            candidate = json.loads(line)
        except ValueError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
            break
    if not isinstance(payload, dict):
        return {"status": "failed", "reason": "invalid_output", "exitStatus": completed.returncode,
                "error": "TGIF ban sync returned no result."}
    if payload.get("configured") is False:
        return {"status": "not-configured", "error": str(payload.get("error") or "")[:180]}
    keep = {key: payload[key] for key in ("talkgroup", "rules", "added", "removed", "noDmrId", "errors", "cached") if key in payload}
    status = "applied" if (completed.returncode == 0 and payload.get("configured") is True
                           and payload.get("ok") is True and payload.get("verified") is True) else "failed"
    if status == "failed":
        reason = payload.get("reason")
        return {"status": status, "reason": reason if reason in ("timeout", "sync_unverified") else "sync_unverified",
                "exitStatus": completed.returncode, "error": "TGIF ban synchronization could not be verified."}
    return {"status": status, **keep}


# Called under the Global Ban lock. Timer retries are independent of local
# policy expiration; an explicit administrator action always bypasses backoff.
OUTAGE_STATE = GLOBAL_BAN_ROOT / "global-ban-outages.json"
ALERT_AFTER = 300
ALERT_REPEAT = 900


def read_outages():
    try:
        state = json.loads(OUTAGE_STATE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise RuntimeError("Global Ban outage state is invalid.")
    return state


def write_outages(state):
    fd, tmp = tempfile.mkstemp(prefix=".global-ban-outages.", dir=GLOBAL_BAN_ROOT)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        os.replace(tmp, OUTAGE_STATE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def expiration_reconciliation(rules, actor, zello_error, now=None):
    now = int(time.time()) if now is None else now
    previous = read_outages()
    current = {}
    try:
        standalone = reconcile_global_backends(rules, actor)
    except (OSError, RuntimeError, ValueError):
        # The helper itself may fail before returning per-adapter results.
        # Continue other independent backends, but escalate this immediately.
        standalone = {"verified": False, "applied": [], "skipped": [],
                      "failures": {"helper": {"reason": "helper_unverified", "transient": False}},
                      "beacon": reconcile_beacon_bans(rules)}
    asl = reconcile_asl_bans()
    prior_tgif = previous.get("tgif", {})
    if now < int(prior_tgif.get("retryAt", 0)):
        tgif = {"status": "pending", "reason": "retry_backoff",
                "retryAt": prior_tgif["retryAt"]}
        current["tgif"] = prior_tgif
    else:
        tgif = reconcile_tgif_bans()
        if tgif.get("status") == "failed" or (prior_tgif and tgif.get("status") in {"unavailable", "not-configured"}):
            count = min(int(prior_tgif.get("attempts", 0)) + 1, 10)
            current["tgif"] = {**prior_tgif, "attempts": count,
                               "retryAt": now + min(300, 30 * 2 ** (count - 1))}
    failures = standalone.get("failures") or {}
    if standalone.get("unavailable") and "native:helper" in previous:
        current["native:helper"] = {"immediate": True}
    for bridge, failure in failures.items():
        current["native:" + bridge] = {"immediate": not failure.get("transient")}
    # A skipped adapter or a failed parent helper is not recovery evidence.
    # Only a positive per-adapter acknowledgment clears an adapter outage.
    acknowledged = {item.get("bridgeId") for item in standalone.get("applied", [])
                    if isinstance(item, dict)}
    for key in previous:
        if (key.startswith("native:") and key != "native:helper"
                and key not in current and key[7:] not in acknowledged):
            current[key] = {"immediate": previous[key].get("immediate", False)}
    if standalone.get("beacon", {}).get("verified") is False:
        current["beacon"] = {"immediate": False}
    if asl.get("status") in {"failed", "unavailable"}:
        current["asl"] = {"immediate": True}
    if zello_error:
        current["zello"] = {"immediate": True}

    alert = []
    for target, record in current.items():
        prior = previous.get(target, {})
        first = min(now, int(prior.get("firstFailure", now)))
        last = int(prior.get("lastAlert", 0))
        record.update(firstFailure=first, lastAlert=last)
        if (record.get("immediate") and not prior.get("immediate")) or (
                (record.get("immediate") or now - first >= ALERT_AFTER) and
                (not last or now - last >= ALERT_REPEAT)):
            alert.append(target)
            record["lastAlert"] = now
    write_outages(current)
    return standalone, asl, tgif, {"pending": sorted(current), "alert": sorted(alert),
                                  "recovered": sorted(target for target in set(previous) - set(current)
                                                      if target != "tgif" or tgif.get("status") == "applied")}


def read_rules():
    if not os.path.isfile(BLACKLIST):
        return []
    rules = []
    with open(BLACKLIST, "r", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            token = re.split(r"[\s,]+", line, maxsplit=1)[0].upper()
            if RULE_RE.fullmatch(token) and token not in rules:
                rules.append(token)
    return rules


def read_zello_aliases():
    """Admin-confirmed exact aliases, atomically stored with the canonical rules."""
    aliases = {}
    try:
        lines = Path(BLACKLIST).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return aliases
    for line in lines:
        if not line.startswith(ALIAS_MARKER):
            continue
        match = re.fullmatch(r"# ASR-ZELLO-ALIAS ([A-F0-9]{2,96}) ([A-Z0-9]+)", line)
        if not match or not RADIO_CALL.fullmatch(match[2]):
            raise ValueError("Invalid Zello alias policy.")
        name = decode_zello_kick_identity(ZELLO_KICK_TOKEN_PREFIX + match[1])
        if name in aliases:
            raise ValueError("Duplicate Zello alias policy.")
        aliases[name] = match[2]
    return aliases


def confirmed_zello_alias(aliases, token, callsign):
    if not token.startswith(ZELLO_KICK_TOKEN_PREFIX) or not RADIO_CALL.fullmatch(callsign):
        raise ValueError("An exact Zello username and confirmed radio callsign are required.")
    name = decode_zello_kick_identity(token)
    assert_ban_allowed(callsign)
    assert_ban_allowed(name)
    if name in aliases and aliases[name] != callsign:
        raise ValueError("Zello identity already has a different confirmed callsign; review the existing ban first.")
    if name != callsign and (name in read_rules() or name in active_zello_exact_bans(read_zello_exact_bans())):
        raise ValueError("Remove the existing independent Zello ban before linking this identity.")
    return {**aliases, name: callsign}


def write_rules(rules, aliases=None):
    aliases = read_zello_aliases() if aliases is None else aliases
    # A linkage is scoped to its canonical ban; expiry/unban removes it
    # in the same atomic publication as the canonical callsign.
    aliases = {name: call for name, call in aliases.items() if call in rules}
    directory = os.path.dirname(BLACKLIST)
    if not os.path.isdir(directory):
        raise RuntimeError("ASR Global Ban storage is unavailable.")
    fd, tmp = tempfile.mkstemp(prefix=".global-bans.", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("# Managed by AllScan Reimagined Global Ban\n")
            for name, call in sorted(aliases.items()):
                handle.write(ALIAS_MARKER + name.encode("ascii").hex().upper() + " " + call + "\n")
            for rule in sorted(set(rules)):
                handle.write(rule + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, BLACKLIST)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_timed_bans():
    try:
        with open(TIMED_BANS, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise RuntimeError("Timed-ban state is unreadable.")
    if not isinstance(payload, dict):
        raise RuntimeError("Timed-ban state is unreadable.")
    records = {}
    try:
        for rule, value in payload.items():
            normalized_rule = str(rule).upper()
            if not RULE_RE.fullmatch(normalized_rule) or not isinstance(value, dict):
                raise ValueError
            if set(value) != {"createdAt", "expiresAt"}:
                raise ValueError
            created = int(value["createdAt"])
            expires = int(value["expiresAt"])
            if created < 0 or expires <= 0 or (created > 0 and expires <= created):
                raise ValueError
            records[normalized_rule] = {"createdAt": created, "expiresAt": expires}
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("Timed-ban state is unreadable.")
    return records


def write_timed_bans(records):
    directory = os.path.dirname(TIMED_BANS)
    if not os.path.isdir(directory):
        raise RuntimeError("ASR Global Ban storage is unavailable.")
    fd, tmp = tempfile.mkstemp(prefix=".asr-timed-bans.", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(records, handle, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, TIMED_BANS)
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_audit_events(limit=100):
    try:
        with open(AUDIT_LOG, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except FileNotFoundError:
        return []
    except OSError:
        raise RuntimeError("Administration audit history is unavailable.")
    events = []
    for line in lines[-max(1, min(int(limit), 250)):]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("timestamp"), int) and event.get("action"):
            events.append(event)
    return events


def append_audit_event(action, actor="system", **details):
    if action not in {"kick", "ban", "unban", "expire"}:
        raise ValueError("Unsupported administration audit event.")
    directory = os.path.dirname(AUDIT_LOG)
    if not os.path.isdir(directory):
        raise RuntimeError("ASR Global Ban storage is unavailable.")
    clean_actor = re.sub(r"[^A-Za-z0-9_.@+-]", "_", str(actor or "system"))[:80] or "system"
    record = {"timestamp": int(time.time()), "action": action, "actor": clean_actor}
    record.update({key: value for key, value in details.items() if value not in (None, "")})
    descriptor = os.open(AUDIT_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
    try:
        os.write(descriptor, (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def set_ban_expiration(timed, rule, duration, now=None):
    if duration not in BAN_DURATIONS:
        raise ValueError("Ban duration must be 15m, 1h, 1w, 30d or permanent.")
    current = int(time.time()) if now is None else int(now)
    records = dict(timed)
    if BAN_DURATIONS[duration] > 0:
        records[rule] = {"createdAt": current, "expiresAt": current + BAN_DURATIONS[duration]}
    else:
        records.pop(rule, None)
    return records


def ban_payload(rules, timed, now=None):
    current = int(time.time()) if now is None else int(now)
    return [
        {
            "rule": rule,
            "createdAt": int(timed.get(rule, {}).get("createdAt") or 0),
            "expiresAt": int(timed.get(rule, {}).get("expiresAt") or 0),
            "remainingSeconds": max(0, int(timed.get(rule, {}).get("expiresAt") or 0) - current) if rule in timed else 0,
        }
        for rule in sorted(set(rules))
    ]


# #319: independent exact-name policy storage. Never send these keys to
# radio adapters or store them as whitespace-delimited callsign rules.
# Never claim cross-protocol enforcement for an unmapped Zello identity.
def normalize_zello_exact_ban(value):
    name = str(value).strip().upper()
    if not ZELLO_NAME_RE.fullmatch(name) or RADIO_CALL.fullmatch(name):
        raise ValueError("Expected a Zello username, not an exact radio callsign.")
    assert_ban_allowed(name)
    return name


def read_zello_exact_bans():
    try:
        with open(ZELLO_EXACT_BANS, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RuntimeError("Exact Zello ban policy is unreadable.") from exc
    if not isinstance(payload, dict) or payload.get("schema") != 1 or not isinstance(payload.get("rules"), dict):
        raise RuntimeError("Exact Zello ban policy is unreadable.")
    rules = payload["rules"]
    for name, record in rules.items():
        if (name != name.strip().upper() or not ZELLO_NAME_RE.fullmatch(name)
                or RADIO_CALL.fullmatch(name) or not isinstance(record, dict)
                or set(record) != {"createdAt", "expiresAt"}
                or type(record["createdAt"]) is not int or type(record["expiresAt"]) is not int
                or record["createdAt"] < 0 or record["expiresAt"] < 0
                or (record["expiresAt"] and record["expiresAt"] <= record["createdAt"])):
            raise RuntimeError("Exact Zello ban policy is unreadable.")
    return rules


def write_zello_exact_bans(rules):
    directory = os.path.dirname(ZELLO_EXACT_BANS)
    fd, tmp = tempfile.mkstemp(prefix=".asr-zello-exact-bans.", dir=directory, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "rules": rules}, handle, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, ZELLO_EXACT_BANS)
        directory_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def change_zello_exact_ban(rules, verb, value, duration="permanent", now=None):
    """Pure mutation: caller owns admin lock, audit and commit."""
    name = normalize_zello_exact_ban(value)
    records = dict(rules)
    current = int(time.time()) if now is None else int(now)
    if verb == "ban":
        if duration not in BAN_DURATIONS:
            raise ValueError("Invalid ban duration.")
        seconds = BAN_DURATIONS[duration]
        records[name] = {"createdAt": current, "expiresAt": current + seconds if seconds else 0}
    elif verb == "unban":
        records.pop(name, None)
    else:
        raise ValueError("Invalid exact Zello ban action.")
    return records


def active_zello_exact_bans(rules, now=None):
    current = int(time.time()) if now is None else int(now)
    return {name: record for name, record in rules.items()
            if not record["expiresAt"] or record["expiresAt"] > current}


def zello_exact_ban_payload(rules, now=None):
    current = int(time.time()) if now is None else int(now)
    return [{**record, "rule": name, "scope": "zello-only",
             "remainingSeconds": max(0, record["expiresAt"] - current) if record["expiresAt"] else 0,
             "verified": False}
            for name, record in sorted(active_zello_exact_bans(rules, current).items())]


def expire_zello_exact_bans(actor="system"):
    rules = read_zello_exact_bans()
    active = active_zello_exact_bans(rules)
    expired = sorted(set(rules) - set(active))
    if expired:
        write_zello_exact_bans(active)
        for name in expired:
            append_audit_event("expire", actor, rule=name, protocol="ZELLO", scope="zello-only")
    return active


def execute_zello_exact_ban(verb, token=None, duration="permanent", actor="system"):
    """Caller holds the same lock as the shared global administration helper."""
    if verb == "list":
        rules = read_zello_exact_bans()
    elif verb in {"ban", "unban"}:
        if not token or not token.startswith(ZELLO_KICK_TOKEN_PREFIX):
            raise ValueError("An encoded exact Zello identity is required.")
        name = normalize_zello_exact_ban(decode_zello_kick_identity(token))
        rules = change_zello_exact_ban(read_zello_exact_bans(), verb, name, duration)
        write_zello_exact_bans(rules)
        if read_zello_exact_bans() != rules:
            raise RuntimeError("Exact Zello ban policy write could not be verified.")
        append_audit_event(verb, actor, rule=name, protocol="ZELLO", scope="zello-only",
                           expiresAt=rules.get(name, {}).get("expiresAt"))
    else:
        raise ValueError("Invalid exact Zello ban action.")
    return dict(ok=True, scope="zello-only", verified=False,
                enforcement="saved_policy_runtime_unverified",
                bans=zello_exact_ban_payload(rules),
                serverEpoch=int(time.time()))


def isolated_zello():
    try:
        bridges = json.loads(Path(CONFIG).read_text()).get("bridges")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(bridges, list) and any(
        isinstance(bridge, dict) and bridge.get("id") == "zello"
        and bridge.get("zelloRuntimeProfile") == "external-isolated-v1" for bridge in bridges)


def zello_talkers():
    """Return the talker feed the dashboard shows and when it was written."""
    if not isolated_zello():
        with open(ZELLO_TALKERS, "r", encoding="utf-8") as handle:
            return json.load(handle), os.path.getmtime(ZELLO_TALKERS), False
    for path in ZELLO_SNAPSHOTS:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            continue
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            info, parent = os.fstat(handle.fileno()), os.lstat(os.path.dirname(path))
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != parent.st_uid
                    or (info.st_mode | parent.st_mode) & 0o022 or info.st_size > 2 * 1024 * 1024):
                continue
            snapshot = json.load(handle)
        if (isinstance(snapshot, dict) and snapshot.get("schema") == 1
                and isinstance(snapshot.get("talkers"), dict)
                and isinstance(snapshot.get("sampleEpoch"), (int, float))):
            return snapshot["talkers"], snapshot["sampleEpoch"], True
    raise OSError("no isolated Zello snapshot")


def write_zello_kick(callsign, actor="system"):
    """Mute a recent Zello talker on this bridge for one minute (#134)."""
    try:
        talkers, updated, isolated = zello_talkers()
    except (OSError, ValueError) as exc:
        raise RuntimeError("Zello current-talker state is unavailable.") from exc
    now = int(time.time())
    target = callsign.strip().upper()
    current = str(talkers.get("current_user") or "").strip().upper()
    current_active = bool(talkers.get("active")) and abs(now - updated) <= 30 and current == target
    recent = False
    for row in talkers.get("recent_users", []) or []:
        if isinstance(row, dict):
            name = str(row.get("callsign") or row.get("name") or row.get("username") or "").strip().upper()
            try:
                epoch = int(row.get("last_tx_epoch") or row.get("last_seen_epoch") or row.get("timestamp") or 0)
            except (TypeError, ValueError):
                epoch = 0
        else:
            name = str(row).strip().upper()
            epoch = 0
        if name != target:
            continue
        recent = (epoch <= 0 and abs(now - updated) <= 43200) or (epoch > 0 and 0 <= now - epoch <= 43200)
        if recent:
            break
    if not current_active and not recent:
        raise RuntimeError("Zello identity is not in recent activity.")

    directory = os.path.dirname(ZELLO_KICKS)
    if not os.path.isdir(directory):
        raise RuntimeError("ASR Zello administration storage is unavailable.")
    lock = os.open(ZELLO_KICKS + ".lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        payload = {"schema": 1, "sessions": {}}
        try:
            with open(ZELLO_KICKS, "r", encoding="utf-8") as handle:
                prior = json.load(handle)
            if isinstance(prior, dict) and prior.get("schema") == 1 and isinstance(prior.get("sessions"), dict):
                payload = prior
        except (OSError, ValueError):
            pass
        payload["sessions"] = {
            str(name).upper(): value for name, value in payload["sessions"].items()
            if isinstance(value, dict) and now - int(value.get("createdAt") or 0) <= 300
        }
        payload["sessions"][target] = {"createdAt": now, "actor": str(actor)[:80]}
        fd, tmp = tempfile.mkstemp(prefix=".asr-zello-kicks.", dir=directory, text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o644)
            os.replace(tmp, ZELLO_KICKS)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)

    # Clear the exported active flag only when the selected identity owns the
    # live stream. An idle Kick remains armed for that identity's next stream.
    # The isolated runtime rewrites its own snapshot several times a second.
    if current_active and not isolated:
        talkers["active"] = False
        talkers["current_user"] = ""
        fd, tmp = tempfile.mkstemp(prefix=".zello-talkers.", dir=os.path.dirname(ZELLO_TALKERS), text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(talkers, handle, separators=(",", ":"))
            os.chmod(tmp, 0o644)
            os.replace(tmp, ZELLO_TALKERS)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    append_audit_event("kick", actor, callsign=target, protocol="ZELLO", removed=1)
    emit(ok=True, action="kick", callsign=target, protocol="ZELLO",
         audit=read_audit_events(), verified=True, removed=1,
         enforcement="zello-mute-hold-v1", expiresSeconds=60, quietSeconds=0)


def emit(**payload):
    print(json.dumps(payload, separators=(",", ":")))


def expire_timed_bans(rules, timed):
    now = int(time.time())
    expired = sorted(
        rule for rule, record in timed.items()
        if int(record.get("expiresAt") or 0) <= now
    )
    for rule in expired:
        rules = [item for item in rules if item != rule]
        timed.pop(rule, None)
        write_rules(rules)
        write_timed_bans(timed)
        append_audit_event("expire", "system", rule=rule)

    # Metadata for a manually removed rule must never recreate that rule.
    stale = [rule for rule in timed if rule not in rules]
    if stale:
        for rule in stale:
            timed.pop(rule, None)
        write_timed_bans(timed)
    return rules, timed, expired


ASRPLUS_CONTROL = os.environ.get("ASRPLUS_CONTROL", "/usr/local/sbin/asrplus-control")


def fan_out_to_hubs(verb, kind, value, duration="", actor="system"):
    """#291: on MasterHub, every ban/unban is also queued to every other hub.

    Returns None where no hub fan-out exists (remote hubs, or a ban that a
    fan-out already delivered), else the per-hub queue result."""
    if os.environ.get("ASRPLUS_NO_FANOUT") == "1" or not os.access(ASRPLUS_CONTROL, os.X_OK):
        return None
    request = {"action": "fanout", "verb": verb, "kind": kind, "value": value,
               "duration": duration if verb == "ban" else "", "actor": str(actor)[:80]}
    try:
        result = subprocess.run([ASRPLUS_CONTROL], input=json.dumps(request), capture_output=True,
                                text=True, timeout=60, check=False)
        payload = json.loads(result.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return {"ok": False, "error": "Hub fan-out did not complete.", "hubs": {}}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "Hub fan-out returned an invalid result.", "hubs": {}}
    return {"ok": result.returncode == 0 and payload.get("ok") is True,
            "error": str(payload.get("error") or "")[:200], "hubs": payload.get("hubs") or {}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["list", "ban", "unban", "kick", "expire", "zello-ban", "zello-unban", "zello-ban-list"])
    parser.add_argument("rule", nargs="?")
    parser.add_argument("protocol", nargs="?")
    parser.add_argument("--actor", default="system")
    parser.add_argument("--zello-name", default="")
    args = parser.parse_args()

    if args.zello_name and args.action != "ban":
        raise ValueError("Zello linkage is only valid for a confirmed Global Ban.")
    if args.action in {"zello-ban", "zello-unban", "zello-ban-list"}:
        verb = {"zello-ban": "ban", "zello-unban": "unban", "zello-ban-list": "list"}[args.action]
        if (verb == "list" and (args.rule is not None or args.protocol is not None)
                or verb == "unban" and args.protocol is not None
                or verb == "ban" and args.protocol not in BAN_DURATIONS):
            raise ValueError("Invalid exact Zello ban arguments.")
        emit(**execute_zello_exact_ban(verb, args.rule, args.protocol or "permanent", args.actor))
        return
    zello_expiry_error = None
    if args.action == "expire":
        try:
            expire_zello_exact_bans(args.actor)
        except (OSError, RuntimeError, ValueError) as exc:
            zello_expiry_error = str(exc)
    if args.action == "kick":
        # Native bridge Kick is per bridge (standalone administration helper).
        # Only Zello, which has no remote disconnect, is kicked here.
        if not args.rule or (args.protocol or "").strip().upper() != "ZELLO":
            raise ValueError("Kick requires CALLSIGN ZELLO; other bridges use their own Kick.")
        callsign = decode_zello_kick_identity(args.rule)
        write_zello_kick(callsign, args.actor)
        return
    rules = read_rules()
    timed = read_timed_bans()
    rules, timed, expired = expire_timed_bans(rules, timed)
    if args.action in {"expire", "list"}:
        if args.action == "expire":
            standalone, asl, tgif, outages = expiration_reconciliation(rules, args.actor, zello_expiry_error)
        else:
            standalone = reconcile_global_backends(rules, args.actor)
            asl = reconcile_asl_bans()
        verified = global_enforcement_verified(asl, standalone) and not zello_expiry_error
        enforcement = "immediate_global" if verified else "partial_pending_enforcement"
        if args.action == "expire":
            emit(ok=True, asl=asl, verified=verified, enforcement=enforcement, action="expire", expired=expired, zelloExactExpiryError=zello_expiry_error, rules=sorted(set(rules)),
                 bans=ban_payload(rules, timed), standalone=standalone, tgif=tgif, outages=outages,
                 serverEpoch=int(time.time()))
            if outages["alert"]:
                raise SystemExit(1)
        else:
            emit(ok=True, asl=asl, verified=verified, enforcement=enforcement, rules=sorted(set(rules)), bans=ban_payload(rules, timed), zelloAliases=read_zello_aliases(),
                 audit=read_audit_events(), standalone=standalone, serverEpoch=int(time.time()), reloadSeconds=30)
        return
    if not args.rule:
        raise ValueError("A Global Ban rule is required.")
    rule = normalize(args.rule)
    now = int(time.time())
    aliases = read_zello_aliases()
    if args.action == "ban":
        assert_ban_allowed(rule)
        if args.zello_name:
            config = json.loads(Path(CONFIG).read_text())
            if not any(b.get("id") == "zello" and b.get("zelloRuntimeProfile") == "external-isolated-v1"
                       for b in config.get("bridges", []) if isinstance(b, dict)):
                raise ValueError("Confirmed Zello linkage requires the isolated ASR Zello profile.")
            aliases = confirmed_zello_alias(aliases, args.zello_name, rule)
        duration = (args.protocol or "permanent").strip().lower()
        if rule not in rules:
            rules.append(rule)
        timed = set_ban_expiration(timed, rule, duration, now)
    else:
        duration = ""
        rules = [item for item in rules if item != rule]
        timed.pop(rule, None)
    write_rules(rules, aliases)
    write_timed_bans(timed)
    expected = sorted(set(rules))
    if read_rules() != expected:
        raise RuntimeError("Global Ban list write could not be verified.")
    standalone = reconcile_global_backends(rules, args.actor)
    asl = reconcile_asl_bans()
    verified = global_enforcement_verified(asl, standalone)
    refresh_connected_clients()
    tgif = reconcile_tgif_bans(force=True)
    # Exact callsigns go to every hub; prefix rules (N0*) stay on this hub.
    hub_fanout = (fan_out_to_hubs(args.action, "allstar-call", rule, duration, args.actor)
                  if re.fullmatch(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}", rule) else None)
    if hub_fanout is not None and not hub_fanout["ok"]:
        verified = False
    common = dict(ok=True, asl=asl, tgif=tgif, action=args.action, rule=rule, rules=expected,
                  bans=ban_payload(expected, timed, now), zelloAliases=read_zello_aliases(), audit=None, standalone=standalone,
                  hubFanout=hub_fanout, serverEpoch=now, verified=verified,
                  enforcement="immediate_global" if verified else "partial_pending_enforcement",
                  reloadSeconds=30)
    if args.action == "ban":
        removed = int(asl.get("applied", {}).get("removed", 0)) if isinstance(asl.get("applied"), dict) else 0
        expires_at = int(timed.get(rule, {}).get("expiresAt") or 0)
        append_audit_event("ban", args.actor, rule=rule, duration=duration, expiresAt=expires_at, removed=removed,
                           zelloAlias=decode_zello_kick_identity(args.zello_name) if args.zello_name else None)
        common.update(duration=duration, expiresAt=expires_at, removed=removed)
    else:
        append_audit_event("unban", args.actor, rule=rule)
    common["audit"] = read_audit_events()
    emit(**common)


if __name__ == "__main__":
    try:
        with admin_lock():
            main()
    except Exception as exc:
        emit(ok=False, error=str(exc))
        raise SystemExit(1)
