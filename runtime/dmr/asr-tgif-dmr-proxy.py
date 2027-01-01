#!/usr/bin/env python3
"""TGIF DMR proxy for ASR-managed direct DVSwitch DMR bridges."""
import json
import fcntl
import os
import re
import select
import socket
import struct
import sys
import tempfile
import time

DMR_ID = int(os.environ.get("DMR_ID", "3224939"))
DMR_NETWORK_ID = int(os.environ.get("DMR_NETWORK_ID", str(DMR_ID)))
# Any MMDVM Homebrew master (#123); TGIF_* names are kept for existing units.
DMR_PROVIDER = os.environ.get("DMR_PROVIDER", "tgif").strip().lower() or "tgif"
TGIF_HOST = os.environ.get("TGIF_HOST", "tgif.network")
TGIF_PORT = int(os.environ.get("TGIF_PORT", "62031"))
LOCAL_PORT = int(os.environ.get("LOCAL_PORT", "62040"))
MMDVM_PORT = int(os.environ.get("MMDVM_PORT", "62033"))
TGIF_TG = int(os.environ.get("TGIF_TG", "86753"))
TARGET_FILE = os.environ.get("TGIF_TARGET_FILE", "")
BLOCKED = {int(x) for x in os.environ.get("BLOCKED_DMR_IDS", "").split(",") if x.strip().isdigit()}
HEALTH_DIR = os.environ.get("HEALTH_DIR", "")
ROSTER_FILE = os.environ.get("DMR_ROSTER_FILE", os.path.join(HEALTH_DIR, "dmr-clients.json") if HEALTH_DIR else "")
CONTROL_FILE = os.environ.get("DMR_CONTROL_FILE", os.path.join(os.path.dirname(ROSTER_FILE), "dmr-admin.json") if ROSTER_FILE else "")
EVIDENCE_FILE = os.environ.get(
    "DMR_EVIDENCE_FILE",
    os.path.join(os.path.dirname(CONTROL_FILE), "dmr-admin-enforcement.json") if CONTROL_FILE else "",
)
DYNAMIC_DISCONNECT_FILE = os.environ.get(
    "DMR_DYNAMIC_DISCONNECT_FILE",
    os.path.join(HEALTH_DIR, "dynamic-disconnect.json") if HEALTH_DIR else "",
)
ID_LOOKUP_FILE = os.environ.get("DMR_ID_LOOKUP_FILE", "")
RESOLVER_FILES = ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf")
CALLSIGN = os.environ.get("CALLSIGN", "").strip().upper()
id_lookup_cache = {"mtime": -1.0, "values": {}}
last_dropped_kick = {}


def _kick_hold_seconds():
    """A Kick refuses the station's media for a bounded hold (disconnect-hold-v1)."""
    try:
        value = int(os.environ.get("DMR_KICK_HOLD_SECONDS", "300"))
    except ValueError:
        value = 300
    return min(3600, max(30, value))


KICK_HOLD_SECONDS = _kick_hold_seconds()


def kick_active(started, epoch):
    return 0 <= epoch - int(started) < KICK_HOLD_SECONDS


def applied_kicks(policy, epoch):
    """Kick tokens this proxy is enforcing right now; the adapter's Kick proof."""
    tokens = policy.get("kick_tokens", {})
    return {str(key): tokens[str(key)] for key, started in policy.get("kicked_ids", {}).items()
            if kick_active(started, epoch) and isinstance(tokens.get(str(key)), str)
            and re.fullmatch(r"[a-f0-9]{32}", tokens[str(key)])}
last_evidence_heartbeat = 0
last_evidence_digest = ""


def callsign_for_id(source):
    if source == DMR_ID and CALLSIGN:
        return CALLSIGN
    if not ID_LOOKUP_FILE:
        return ""
    try:
        mtime = os.stat(ID_LOOKUP_FILE).st_mtime
        if mtime != id_lookup_cache["mtime"]:
            values = {}
            with open(ID_LOOKUP_FILE, "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    fields = line.strip().split()
                    if len(fields) >= 2 and fields[0].isdigit():
                        values[int(fields[0])] = fields[1].upper()
            id_lookup_cache.update({"mtime": mtime, "values": values})
        return id_lookup_cache["values"].get(int(source), "")
    except (OSError, ValueError, TypeError):
        return ""


def mark_health(name):
    if not HEALTH_DIR:
        return
    path = os.path.join(HEALTH_DIR, name + "-health")
    try:
        with open(path, "a", encoding="utf-8"):
            os.utime(path, None)
    except OSError:
        pass


def clear_health(name):
    if not HEALTH_DIR:
        return
    try:
        os.unlink(os.path.join(HEALTH_DIR, name + "-health"))
    except FileNotFoundError:
        pass
    except OSError:
        pass


def record_dynamic_disconnect(packet, now=None):
    """Record only a TG 4000 frame actually sent on an authenticated session."""
    if (not DYNAMIC_DISCONNECT_FILE or not packet.startswith(b"DMRD")
            or destination_id(packet) != 4000):
        return
    payload = {
        "schema": 1,
        "device": DMR_NETWORK_ID,
        "subscriber": DMR_ID,
        "slot": 2,
        "talkgroup": 4000,
        "transmittedEpoch": int(time.time() if now is None else now),
    }
    directory = os.path.dirname(DYNAMIC_DISCONNECT_FILE)
    os.makedirs(directory, mode=0o750, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".dynamic-disconnect.", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, DYNAMIC_DISCONNECT_FILE)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def publish_dmr_client(source, now=None):
    if not ROSTER_FILE or not source:
        return
    epoch = int(time.time() if now is None else now)
    row = {"dmrid": str(source), "id": str(source), "last_seen_epoch": epoch, "connected": True}
    callsign = callsign_for_id(source)
    if callsign:
        row["callsign"] = callsign
    prior = {}
    try:
        with open(ROSTER_FILE, "r", encoding="utf-8") as handle:
            prior = json.load(handle)
    except (OSError, ValueError):
        pass
    events = prior.get("events", []) if isinstance(prior, dict) else []
    prior_rows = prior.get("clients", []) if isinstance(prior, dict) else []
    prior_ids = {str(item.get("dmrid") or item.get("id") or "") for item in prior_rows if isinstance(item, dict)}
    prior_seen = max((int(item.get("last_seen_epoch", 0)) for item in prior_rows if isinstance(item, dict) and str(item.get("dmrid") or item.get("id") or "") == str(source)), default=0)
    # A source returning after the same 45-second expiry used by Connected Clients is a new session.
    if str(source) not in prior_ids or prior_seen <= 0 or epoch - prior_seen > 45:
        if prior_seen > 0 and epoch - prior_seen > 45:
            disconnect_epoch = prior_seen + 45
            if not any(isinstance(item, dict) and item.get("event") == "disconnect" and str(item.get("dmrid", "")) == str(source) and int(item.get("epoch", 0)) == disconnect_epoch for item in events):
                events.append({"dmrid": str(source), "callsign": row.get("callsign", ""), "event": "disconnect", "epoch": disconnect_epoch})
        events.append({"dmrid": str(source), "callsign": row.get("callsign", ""), "event": "connect", "epoch": epoch})
    events = [item for item in events if isinstance(item, dict) and epoch - int(item.get("epoch", 0)) <= 86400][-100:]
    # TX updates one session without replacing the rest of the current-membership
    # roster.  Membership expires independently in the main loop.
    rows = [item for item in prior_rows
            if isinstance(item, dict)
            and str(item.get("dmrid") or item.get("id") or "") != str(source)]
    rows.append(row)
    payload = {"clients": rows, "events": events, "_asr_meta": {"clients": {"kind": "current", "mode": "dmr"}}}
    os.makedirs(os.path.dirname(ROSTER_FILE), exist_ok=True)
    tmp = ROSTER_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"))
    os.replace(tmp, ROSTER_FILE)


def ensure_empty_roster():
    """After a boot /run is empty: publish a current, empty roster so the host
    collector sees "no clients" rather than a missing source. Never overwrites."""
    if not ROSTER_FILE:
        return
    try:
        os.makedirs(os.path.dirname(ROSTER_FILE), exist_ok=True)
        fd = os.open(ROSTER_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return  # already present (or unwritable): leave it alone
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"clients": [], "events": [], "_asr_meta": {"clients": {"kind": "current", "mode": "dmr"}}},
                  handle, separators=(",", ":"))


def remove_dmr_client(source, reason="disconnect"):
    if not ROSTER_FILE or not source:
        return
    try:
        with open(ROSTER_FILE, "r", encoding="utf-8") as handle:
            prior = json.load(handle)
    except (OSError, ValueError):
        return
    if not isinstance(prior, dict):
        return
    rows = [row for row in prior.get("clients", []) if isinstance(row, dict)]
    removed = [row for row in rows if str(row.get("dmrid") or row.get("id") or "") == str(source)]
    if not removed:
        return
    epoch = int(time.time())
    events = [item for item in prior.get("events", []) if isinstance(item, dict)]
    for row in removed:
        events.append({"dmrid": str(source), "callsign": row.get("callsign", ""), "event": "disconnect", "epoch": epoch, "reason": reason})
    prior["clients"] = [row for row in rows if row not in removed]
    prior["events"] = events[-100:]
    tmp = ROSTER_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(prior, handle, separators=(",", ":"))
    os.replace(tmp, ROSTER_FILE)


def supported_admin_policy(payload):
    """Accept only policy shapes that this packet path can enforce completely."""
    if not isinstance(payload, dict):
        return False
    if not all(isinstance(payload.get(field, []), list)
               for field in ("banned_ids", "banned_callsigns", "banned_prefixes")):
        return False
    if not all(isinstance(payload.get(field, {}), dict)
               for field in ("kicked_ids", "kick_tokens", "banned_clients")):
        return False
    if not re.fullmatch(r"[a-f0-9]{64}", str(payload.get("policy_digest", ""))):
        return False
    if any(not str(value).isdigit() or not 0 < int(value) < 2**24
           for value in payload.get("banned_ids", [])):
        return False
    if any(not str(value).isdigit() or not 0 < int(value) < 2**24
           for value in payload.get("kicked_ids", {})):
        return False
    if any(not str(value).isdigit() or not 0 < int(value) < 2**24
           for value in payload.get("kick_tokens", {})):
        return False
    identity = r"[A-Z0-9][A-Z0-9/._-]{0,14}"
    if any(not re.fullmatch(identity, str(value).strip().upper())
           for value in payload.get("banned_callsigns", [])):
        return False
    if any(not re.fullmatch(identity, str(value).strip().upper())
           for value in payload.get("banned_prefixes", [])):
        return False
    return True


def admin_policy():
    if not CONTROL_FILE:
        raise ValueError("DMR administration control is unavailable")
    with open(CONTROL_FILE, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not supported_admin_policy(payload):
        raise ValueError("DMR administration policy is unsupported")
    return payload


def write_enforcement_evidence(policy, now=None, last_kick=None):
    global last_evidence_heartbeat, last_evidence_digest
    if not EVIDENCE_FILE:
        return
    epoch = int(time.time() if now is None else now)
    previous = {}
    try:
        with open(EVIDENCE_FILE, "r", encoding="utf-8") as handle:
            previous = json.load(handle)
    except (OSError, ValueError):
        pass
    if last_kick is None and isinstance(previous, dict) \
            and previous.get("appliedPolicyDigest") == policy["policy_digest"]:
        candidate = previous.get("lastKick")
        if isinstance(candidate, dict) and policy["kick_tokens"].get(candidate.get("dmrid")) == candidate.get("token"):
            last_kick = candidate
    payload = {
        "schema": 1,
        "contract": "dmr-local-media-v1",
        "heartbeatEpoch": epoch,
        "appliedPolicyDigest": policy["policy_digest"],
        "lastKick": last_kick,
        "kickHoldSeconds": KICK_HOLD_SECONDS,
        "appliedKicks": applied_kicks(policy, epoch),
    }
    os.makedirs(os.path.dirname(EVIDENCE_FILE), mode=0o750, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".dmr-enforcement.", dir=os.path.dirname(EVIDENCE_FILE))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, EVIDENCE_FILE)
        last_evidence_heartbeat = epoch
        last_evidence_digest = policy["policy_digest"]
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh_enforcement_evidence(now=None):
    """Heartbeat only while the active packet path can enforce the full policy."""
    policy = admin_policy()
    epoch = int(time.time() if now is None else now)
    if epoch != last_evidence_heartbeat or policy["policy_digest"] != last_evidence_digest:
        write_enforcement_evidence(policy, epoch)


def admin_media_allowed(packet, direction, now=None):
    """Enforce current DMR media policy before either forwarding direction."""
    sid = source_id(packet)
    if sid is None:
        return True  # Authentication, keepalive, and other control traffic.
    epoch = int(time.time() if now is None else now)
    try:
        policy = admin_policy()
    except (OSError, ValueError, TypeError, AttributeError):
        # Invalid policy must not be reported or silently bypassed by DMR media.
        return False
    if sid in {int(value) for value in policy["banned_ids"]}:
        remove_dmr_client(sid, "ban")
        return False
    exact = {str(value).strip().upper() for value in policy["banned_callsigns"]}
    prefixes = {str(value).strip().upper() for value in policy["banned_prefixes"]}
    if exact or prefixes:
        name = callsign_for_id(sid)
        if not name or name in exact or any(name.startswith(prefix) for prefix in prefixes):
            remove_dmr_client(sid, "ban")
            return False
    key = str(sid)
    kicked = policy["kicked_ids"]
    if key not in kicked:
        last_dropped_kick.pop(key, None)
        return True
    if not kick_active(kicked[key], epoch):
        last_dropped_kick.pop(key, None)
        return True
    last_dropped_kick[key] = epoch
    remove_dmr_client(sid, "kick")
    token = policy["kick_tokens"].get(key)
    if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{32}", token):
        write_enforcement_evidence(
            policy,
            epoch,
            {"dmrid": key, "token": token, "observedEpoch": epoch, "direction": direction},
        )
    return False


def read_admin_control():
    if not CONTROL_FILE:
        return set(), {}, set(), set()
    try:
        with open(CONTROL_FILE, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return set(), {}, set(), set()
    banned = {int(value) for value in payload.get("banned_ids", []) if str(value).isdigit()}
    kicked = {}
    for key, value in payload.get("kicked_ids", {}).items():
        if str(key).isdigit():
            try:
                kicked[int(key)] = int(value)
            except (TypeError, ValueError):
                pass
    exact = {str(value).strip().upper() for value in payload.get("banned_callsigns", []) if str(value).strip()}
    prefixes = {str(value).strip().upper().rstrip("*") for value in payload.get("banned_prefixes", []) if str(value).strip().rstrip("*")}
    return banned, kicked, exact, prefixes


def write_admin_control(banned, kicked, exact=None, prefixes=None, *, changed_id=None, expected_epoch=None):
    if not CONTROL_FILE:
        return
    os.makedirs(os.path.dirname(CONTROL_FILE), exist_ok=True)
    # Share the adapter's stable lock; replacing the control inode must not
    # discard a simultaneous Global Ban policy digest or Kick token.
    lock_path = CONTROL_FILE + ".lock"
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        try:
            with open(CONTROL_FILE, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        # Keep adapter-owned policy fields and newer Kick requests intact.
        # A stale packet-processing snapshot must not overwrite another Kick.
        if changed_id is not None:
            key = str(changed_id)
            current = payload.get("kicked_ids", {})
            if not isinstance(current, dict) or current.get(key) != expected_epoch:
                return
            if changed_id in kicked:
                current[key] = int(kicked[changed_id])
            else:
                current.pop(key, None)
                tokens = payload.get("kick_tokens", {})
                if isinstance(tokens, dict): tokens.pop(key, None)
            payload["kicked_ids"] = current
        else:
            payload["kicked_ids"] = {str(key): int(value) for key, value in sorted(kicked.items())}
        fd, temporary = tempfile.mkstemp(prefix=".dmr-control.", dir=os.path.dirname(CONTROL_FILE))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"))
                handle.flush(); os.fsync(handle.fileno())
            os.chmod(temporary, 0o640)
            os.replace(temporary, CONTROL_FILE)
        finally:
            if os.path.exists(temporary): os.unlink(temporary)
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def subscriber_id_bytes():
    return struct.pack(">I", DMR_ID)


def network_id_bytes():
    return struct.pack(">I", DMR_NETWORK_ID)


def rewrite_dst(packet, dst):
    if not packet.startswith(b"DMRD") or len(packet) < 11:
        return packet
    out = bytearray(packet)
    out[8:11] = int(dst).to_bytes(3, "big")
    return bytes(out)


def source_id(packet):
    if packet.startswith(b"DMRD") and len(packet) >= 8:
        return int.from_bytes(packet[5:8], "big")
    return None


def destination_id(packet):
    if packet.startswith(b"DMRD") and len(packet) >= 11:
        return int.from_bytes(packet[8:11], "big")
    return None


def active_tgif_tg():
    if TARGET_FILE:
        try:
            raw = open(TARGET_FILE, "r", encoding="ascii").read().strip()
            value = int(raw)
            if 1 <= value <= 0xFFFFFF and value != 4000:
                return value
        except (OSError, ValueError):
            pass
        # A managed Net Bridge has no media destination until explicitly tuned.
        return None
    return TGIF_TG


def inbound_matches_active_tg(packet):
    """Relay the selected group or a private call addressed only to this subscriber."""
    if not packet.startswith(b"DMRD"):
        return True
    target = active_tgif_tg()
    if target is None:
        return False
    destination = destination_id(packet)
    return destination == target or (
        len(packet) > 15 and bool(packet[15] & 0x40) and destination == DMR_ID
    )


def rewrite_outbound_target(packet):
    """Address local DMR media to the Net Bridge's selected talkgroup.

    Only a configured TGIF_TARGET_FILE (Net Bridge) retargets traffic; a
    fixed Standard bridge forwards MMDVM_Bridge's own talkgroup unchanged.
    Disconnect TG 4000 is never rewritten."""
    if not TARGET_FILE or not packet.startswith(b"DMRD"):
        return packet
    if len(packet) < 11:
        return None
    # Disconnect writes target 4000 before it transmits, so TG 4000 must pass
    # even though 4000 is not a media destination (Beta 8.9.6.1).
    if destination_id(packet) == 4000:
        return packet
    target = active_tgif_tg()
    if target is None:
        return None
    return rewrite_dst(packet, target)


def upstream_nameservers():
    """Name servers that work inside the Asterisk container's network.

    On Docker this proxy joins that network, where the host's 127.0.0.53
    resolver cannot be reached. The service maps the upstream list over
    /etc/resolv.conf, but the kernel drops that mapping whenever the host
    rewrites its resolver files, as it does at boot. Read the current list."""
    servers = []
    for path in RESOLVER_FILES:
        try:
            with open(path, encoding="utf-8") as handle:
                servers += re.findall(r"(?m)^[ \t]*nameserver[ \t]+([0-9.]+)[ \t]*$", handle.read())
        except (OSError, UnicodeError):
            pass
    servers.append("127.0.0.11")  # Docker's own resolver
    return [server for server in dict.fromkeys(servers) if server != "127.0.0.53"][:3]


def query_address(host, server, port=53, timeout=1.0):
    """Ask one name server for an IPv4 address; None when it has no answer."""
    ident = os.urandom(2)
    name = b"".join(bytes([len(label)]) + label for label in host.rstrip(".").encode("idna").split(b".")) + b"\0"
    question = name + b"\0\1\0\1"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.connect((server, port))
        sock.send(ident + b"\1\0\0\1\0\0\0\0\0\0" + question)
        reply = sock.recv(4096)
    if (len(reply) < 12 or reply[:2] != ident or not reply[2] & 0x80 or reply[3] & 0x0F
            or reply[12:12 + len(question)].lower() != question.lower()):
        return None
    offset = 12 + len(question)
    for _ in range(int.from_bytes(reply[6:8], "big")):
        while offset < len(reply) and reply[offset] and reply[offset] < 0xC0:
            offset += reply[offset] + 1
        offset += 2 if offset < len(reply) and reply[offset] >= 0xC0 else 1
        kind, size = reply[offset:offset + 4], int.from_bytes(reply[offset + 8:offset + 10], "big")
        value = reply[offset + 10:offset + 10 + size]
        if kind == b"\0\1\0\1" and size == 4 and len(value) == 4:
            return socket.inet_ntoa(value)
        offset += 10 + size
    return None


def resolve_host(host):
    try:
        return socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
    except socket.gaierror as error:
        for server in upstream_nameservers():
            try:
                address = query_address(host, server)
            except (OSError, UnicodeError):
                continue
            if address:
                return address
        raise error


def connect_tgif():
    address = resolve_host(TGIF_HOST)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.connect((address, TGIF_PORT))
    sock.setblocking(False)
    return sock


def close_tgif(sock, reason):
    clear_health("tgif")
    print(f"TGIF DMR socket lost ({reason}); reconnecting", flush=True)
    try:
        sock.close()
    except OSError:
        pass


def validate_config():
    if not 1 <= DMR_ID <= 0xFFFFFF:
        raise ValueError("DMR_ID must fit the DMR 24-bit source-ID field")
    if not 1 <= DMR_NETWORK_ID <= 0xFFFFFFFF:
        raise ValueError("DMR_NETWORK_ID must fit the MMDVM 32-bit repeater-ID field")
    if not (TARGET_FILE and TGIF_TG == 0) and (not 1 <= TGIF_TG <= 0xFFFFFF or TGIF_TG == 4000):
        raise ValueError("TGIF_TG must be 1-16777215 and cannot be disconnect TG 4000")


def main():
    validate_config()
    local = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    local.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    local.bind(("127.0.0.1", LOCAL_PORT))
    ensure_empty_roster()

    tgif = None

    print(
        (f"TGIF DMR proxy active: TGIF={TGIF_HOST}:{TGIF_PORT} TGIF_TG={TGIF_TG}"
         if DMR_PROVIDER == "tgif" else
         f"DMR proxy active: network={DMR_PROVIDER} master={TGIF_HOST}:{TGIF_PORT} TG={TGIF_TG}")
        + f"{' (Net Bridge target file)' if TARGET_FILE else ''}",
        flush=True,
    )
    last_tgif_ping = 0.0
    last_tgif_attempt = 0.0
    tgif_authenticated = False
    tgif_login_phase = ""
    clear_health("tgif")

    while True:
        now = time.monotonic()
        try:
            refresh_enforcement_evidence()
        except (OSError, ValueError, TypeError):
            # A missing/malformed policy intentionally lets the evidence
            # heartbeat expire, disabling administrative capabilities.
            pass
        if tgif is None and now - last_tgif_attempt >= 2:
            last_tgif_attempt = now
            try:
                tgif = connect_tgif()
            except OSError as error:
                print(f"TGIF DMR reconnect failed: {error}", flush=True)

        # The pinned MMDVM_Bridge sends RPTPING every ten seconds, while TGIF's
        # master can expire an idle peer sooner after only a small amount of
        # jitter or packet loss.  Supplement its keepalive, but always proxy the
        # master's real MSTPONG back to MMDVM_Bridge below.
        if tgif is not None and tgif_authenticated and now - last_tgif_ping >= 5:
            try:
                tgif.send(b"RPTPING" + network_id_bytes())
                last_tgif_ping = now
            except OSError as error:
                close_tgif(tgif, error)
                tgif = None
                tgif_authenticated = False
                tgif_login_phase = ""

        sockets = [local]
        if tgif is not None:
            sockets.append(tgif)
        readable, _, _ = select.select(sockets, [], [], 1)
        # Traffic-derived roster fallback: expire silent clients after 10 seconds.
        # This keeps stale clients from appearing connected after the app/session is gone.
        try:
            with open(ROSTER_FILE, "r", encoding="utf-8") as handle:
                roster = json.load(handle)
            now_epoch = int(time.time())
            for row in list(roster.get("clients", [])):
                if isinstance(row, dict) and now_epoch - int(row.get("last_seen_epoch", 0)) > 10:
                    remove_dmr_client(int(row.get("dmrid") or row.get("id") or 0), "disconnect")
        except (OSError, ValueError, TypeError):
            pass
        for current in readable:
            if current is local:
                packet, address = local.recvfrom(4096)
                if address[0] == "127.0.0.1":
                    if packet.startswith(b"RPTL"):
                        tgif_authenticated = False
                        tgif_login_phase = "challenge"
                        clear_health("tgif")
                    elif packet.startswith(b"RPTK"):
                        tgif_login_phase = "confirmation"
                    elif packet.startswith(b"RPTC") and len(packet) == 302:
                        if tgif_login_phase == "await-config":
                            tgif_login_phase = "configuration"
                    # The adapter is a transparent control-plane proxy.  In
                    # particular, do not synthesize MSTPONG here: doing so masks
                    # an upstream session takeover from MMDVM_Bridge and prevents
                    # its normal timeout/re-authentication path from running.
                    if tgif is not None and admin_media_allowed(packet, "outbound"):
                        try:
                            outbound = rewrite_outbound_target(packet)
                            if outbound is not None:
                                tgif.send(outbound)
                                if tgif_authenticated:
                                    record_dynamic_disconnect(outbound)
                        except OSError as error:
                            close_tgif(tgif, error)
                            tgif = None
                            tgif_authenticated = False
                            tgif_login_phase = ""
                continue

            if current is tgif:
                try:
                    packet = tgif.recv(4096)
                except OSError as error:
                    close_tgif(tgif, error)
                    tgif = None
                    tgif_authenticated = False
                    tgif_login_phase = ""
                    continue
                if packet.startswith(b"RPTACK") and tgif_login_phase == "confirmation":
                    # A credential ACK is not admission. Sending our extra
                    # RPTPING here races the client's RPTC on strict masters.
                    tgif_login_phase = "await-config"
                    print(f"{DMR_PROVIDER.upper()} DMR credentials accepted; awaiting configuration", flush=True)
                elif packet.startswith(b"RPTACK") and tgif_login_phase == "configuration":
                    tgif_login_phase = ""
                    if not tgif_authenticated:
                        print(f"{DMR_PROVIDER.upper()} DMR session authenticated", flush=True)
                    tgif_authenticated = True
                    last_tgif_ping = time.monotonic()
                    mark_health("tgif")
                elif packet.startswith((b"MSTNAK", b"MSTCL")):
                    if tgif_login_phase == "confirmation":
                        print("TGIF authentication rejected by master", flush=True)
                    elif tgif_login_phase in ("await-config", "configuration"):
                        print("TGIF configuration rejected by master", flush=True)
                    if tgif_authenticated:
                        print("TGIF DMR session closed", flush=True)
                    tgif_authenticated = False
                    tgif_login_phase = ""
                    clear_health("tgif")
                elif tgif_authenticated and packet.startswith((b"MSTPONG", b"DMRD")):
                    mark_health("tgif")
                if not inbound_matches_active_tg(packet):
                    continue
                sid = source_id(packet)
                if sid in BLOCKED:
                    # A blocked subscriber is not an active ASR client. Remove stale
                    # roster presence immediately while retaining event history.
                    remove_dmr_client(sid, "ban")
                    print(f"Blocked inbound DMR source ID {sid}", flush=True)
                    continue
                if not admin_media_allowed(packet, "inbound"):
                    print(f"Suppressed inbound DMR source ID {sid}", flush=True)
                    continue
                if sid:
                    publish_dmr_client(sid)
                local.sendto(packet, ("127.0.0.1", MMDVM_PORT))
                continue


def self_test():
    validate_config()
    packet = bytearray(55)
    packet[0:4] = b"DMRD"
    packet[5:8] = (1234567).to_bytes(3, "big")
    packet[8:11] = TGIF_TG.to_bytes(3, "big")
    packet[11:15] = (7654321).to_bytes(4, "big")
    old_roster = globals().get("ROSTER_FILE", "")
    old_target = globals().get("TARGET_FILE", "")
    old_control = globals().get("CONTROL_FILE", "")
    old_evidence = globals().get("EVIDENCE_FILE", "")
    old_dynamic_disconnect = globals().get("DYNAMIC_DISCONNECT_FILE", "")
    try:
        with tempfile.TemporaryDirectory() as scratch:
            globals()["CONTROL_FILE"] = os.path.join(scratch, "dmr-admin.json")
            globals()["EVIDENCE_FILE"] = os.path.join(scratch, "dmr-admin-enforcement.json")
            globals()["DYNAMIC_DISCONNECT_FILE"] = os.path.join(scratch, "dynamic-disconnect.json")
            with open(globals()["CONTROL_FILE"], "w", encoding="utf-8") as handle:
                json.dump({"policy_digest": "a" * 64, "kick_tokens": {"1234567": "b" * 32},
                           "banned_ids": [1234567], "banned_callsigns": ["N7BAN"],
                           "kicked_ids": {"1234567": 100}}, handle)
            write_admin_control({1234567}, {1234567: 101}, {"N7BAN"}, set())
            with open(globals()["CONTROL_FILE"], encoding="utf-8") as handle:
                preserved = json.load(handle)
            assert preserved["policy_digest"] == "a" * 64
            assert preserved["kick_tokens"] == {"1234567": "b" * 32}
            assert preserved["banned_callsigns"] == ["N7BAN"]
            assert preserved["kicked_ids"] == {"1234567": 101}
            # A concurrent newer Kick must survive stale expiry processing.
            write_admin_control({1234567}, {}, changed_id=1234567, expected_epoch=100)
            with open(globals()["CONTROL_FILE"], encoding="utf-8") as handle:
                preserved = json.load(handle)
            assert preserved["kicked_ids"] == {"1234567": 101}
            write_admin_control({1234567}, {}, changed_id=1234567, expected_epoch=101)
            with open(globals()["CONTROL_FILE"], encoding="utf-8") as handle:
                preserved = json.load(handle)
            assert preserved["kicked_ids"] == {} and preserved["kick_tokens"] == {}
            policy = {"policy_digest": "c" * 64, "banned_ids": [],
                      "banned_callsigns": [], "banned_prefixes": [], "banned_clients": {},
                      "kicked_ids": {}, "kick_tokens": {}}
            with open(globals()["CONTROL_FILE"], "w", encoding="utf-8") as handle:
                json.dump(policy, handle)
            assert admin_media_allowed(bytes(packet), "inbound", 200)
            assert admin_media_allowed(bytes(packet), "outbound", 200)
            assert admin_media_allowed(b"RPTPING-control", "outbound", 200)
            policy["banned_ids"] = [1234567]
            with open(globals()["CONTROL_FILE"], "w", encoding="utf-8") as handle:
                json.dump(policy, handle)
            assert not admin_media_allowed(bytes(packet), "inbound", 201)
            assert not admin_media_allowed(bytes(packet), "outbound", 201)
            policy["banned_ids"] = []
            policy["kicked_ids"] = {"1234567": 202}
            policy["kick_tokens"] = {"1234567": "d" * 32}
            with open(globals()["CONTROL_FILE"], "w", encoding="utf-8") as handle:
                json.dump(policy, handle)
            assert not admin_media_allowed(bytes(packet), "inbound", 203)
            with open(globals()["EVIDENCE_FILE"], encoding="utf-8") as handle:
                evidence = json.load(handle)
            assert evidence["contract"] == "dmr-local-media-v1"
            assert evidence["lastKick"] == {"dmrid": "1234567", "token": "d" * 32,
                                             "observedEpoch": 203, "direction": "inbound"}
            assert evidence["appliedKicks"] == {"1234567": "d" * 32}
            assert evidence["kickHoldSeconds"] == KICK_HOLD_SECONDS
            assert not admin_media_allowed(bytes(packet), "outbound", 208)
            # A quiet gap must not readmit the kicked station during the hold.
            assert not admin_media_allowed(bytes(packet), "outbound", 220)
            assert not admin_media_allowed(bytes(packet), "inbound", 202 + KICK_HOLD_SECONDS - 1)
            assert admin_media_allowed(bytes(packet), "inbound", 202 + KICK_HOLD_SECONDS)
            other = bytearray(packet); other[5:8] = (7654321).to_bytes(3, "big")
            assert admin_media_allowed(bytes(other), "inbound", 208)
            policy["kicked_ids"] = {}; policy["kick_tokens"] = {}
            with open(globals()["CONTROL_FILE"], "w", encoding="utf-8") as handle:
                json.dump(policy, handle)
            refresh_enforcement_evidence(221)
            with open(globals()["EVIDENCE_FILE"], encoding="utf-8") as handle:
                evidence = json.load(handle)
            assert evidence["heartbeatEpoch"] == 221 and evidence["lastKick"] is None
            assert evidence["appliedKicks"] == {}
            with open(globals()["CONTROL_FILE"], "w", encoding="utf-8") as handle:
                handle.write("{bad")
            assert not admin_media_allowed(bytes(packet), "inbound", 222)
            globals()["ROSTER_FILE"] = os.path.join(scratch, "dmr-clients.json")
            publish_dmr_client(1234567, 100)
            publish_dmr_client(7654321, 101)
            with open(globals()["ROSTER_FILE"], "r", encoding="utf-8") as handle:
                roster = json.load(handle)
            assert {row["dmrid"] for row in roster["clients"]} == {"1234567", "7654321"}
            globals()["TARGET_FILE"] = os.path.join(scratch, "net-target")
            with open(globals()["TARGET_FILE"], "w", encoding="ascii") as handle:
                handle.write("67498\n")
            assert active_tgif_tg() == 67498
            assert inbound_matches_active_tg(bytes(packet)) is False
            packet[8:11] = (67498).to_bytes(3, "big")
            assert inbound_matches_active_tg(bytes(packet)) is True
            packet[8:11] = DMR_ID.to_bytes(3, "big")
            packet[15] = 0x40
            assert inbound_matches_active_tg(bytes(packet)) is True
            packet[15] = 0x00
            assert inbound_matches_active_tg(bytes(packet)) is False
            assert inbound_matches_active_tg(b"MSTPONG") is True
            outbound = bytearray(packet); outbound[8:11] = (86753).to_bytes(3, "big")
            assert destination_id(rewrite_outbound_target(bytes(outbound))) == 67498
            outbound[8:11] = (4000).to_bytes(3, "big")
            assert destination_id(rewrite_outbound_target(bytes(outbound))) == 4000
            assert rewrite_outbound_target(b"RPTPING-control") == b"RPTPING-control"
            with open(globals()["TARGET_FILE"], "w", encoding="ascii") as handle:
                handle.write("4000\n")
            # Managed Disconnect: the target is 4000 while the burst is sent.
            assert destination_id(rewrite_outbound_target(bytes(outbound))) == 4000
            # Disconnect, invalid and missing target all fail closed for media.
            for idle_value in ("4000", "", "invalid", "0", "16777216", None):
                target_path = globals()["TARGET_FILE"]
                if idle_value is None:
                    os.unlink(target_path)
                else:
                    with open(target_path, "w", encoding="ascii") as handle:
                        handle.write(idle_value)
                assert active_tgif_tg() is None
                for destination in (TGIF_TG, 67498, DMR_ID):
                    idle_packet = bytearray(packet)
                    idle_packet[8:11] = destination.to_bytes(3, "big")
                    idle_packet[15] = 0x40 if destination == DMR_ID else 0
                    assert not inbound_matches_active_tg(bytes(idle_packet))
                    assert rewrite_outbound_target(bytes(idle_packet)) is None
                # Media fails closed, but the TG 4000 disconnect command still
                # reaches TGIF: managed Disconnect sets target 4000 first and
                # requires the proxy's receipt for this frame.
                assert destination_id(rewrite_outbound_target(bytes(outbound))) == 4000
                assert rewrite_outbound_target(b"DMRD") is None
                assert rewrite_outbound_target(b"RPTPING-control") == b"RPTPING-control"
                assert inbound_matches_active_tg(b"MSTPONG")
            disconnect_packet = bytearray(packet)
            disconnect_packet[8:11] = (4000).to_bytes(3, "big")
            record_dynamic_disconnect(bytes(disconnect_packet), 1234567890)
            with open(globals()["DYNAMIC_DISCONNECT_FILE"], encoding="utf-8") as handle:
                receipt = json.load(handle)
            assert receipt == {
                "schema": 1, "device": DMR_NETWORK_ID, "subscriber": DMR_ID,
                "slot": 2, "talkgroup": 4000, "transmittedEpoch": 1234567890,
            }
    finally:
        globals()["ROSTER_FILE"] = old_roster
        globals()["TARGET_FILE"] = old_target
        globals()["CONTROL_FILE"] = old_control
        globals()["EVIDENCE_FILE"] = old_evidence
        globals()["DYNAMIC_DISCONNECT_FILE"] = old_dynamic_disconnect
    # Without a Net Bridge target file the fixed Standard talkgroup is untouched.
    assert rewrite_outbound_target(bytes(packet)) == bytes(packet)
    print("TGIF DMR proxy self-test: ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        self_test()
    else:
        main()
