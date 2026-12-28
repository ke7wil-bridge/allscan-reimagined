#!/usr/bin/env python3
"""Evidence-based activity and connectivity for configured Standard Bridges."""

from __future__ import annotations

import calendar
import configparser
import csv
import copy
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
import pwd
from pathlib import Path
import re
import stat
import sys
import subprocess
import tempfile
import threading
import time
from typing import Any


CONFIG_PATH = Path("/etc/allscan-reimagined/config.json")
ASTAPI_CACHE_DIR = Path("/run/allscan-reimagined")
MMDVM_LOG_DIR = Path("/var/log/mmdvm")
STANDARD_RUN_DIR = Path("/run/allscan-reimagined-standard-bridge-status")
STANDARD_STATUS_PATH = STANDARD_RUN_DIR / "bridge-live.json"
HOST_DMR_ACTIVITY_PATH = Path("/run/allscan-reimagined-bridge-control/standard-dmr-activity.json")
HOST_DMR_ACTIVITY_LIMIT = 256
HOST_PROVISIONING_PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
HOST_ZELLO_DASHBOARD_PATH = Path("/run/allscan-reimagined-bridge-control/zello-dashboard.json")
HOST_ZELLO_PUBLISH_INTERVAL = 0.25
BEACON_STATUS_PATH = Path("/run/beacon-link/status.json")
BEACON_EVENTS_PATH = Path("/var/log/beacon-link/events.jsonl")
BEACON_EVENT_TAIL_BYTES = 512 * 1024
_beacon_event_cache: dict[str, tuple] = {}
BEACON_HEARTBEAT_MAX_AGE = 5
CONTAINER_SERVICE_STATUS = Path("/usr/local/sbin/allscan-reimagined-service-status")
HOST_CLIENT_ROSTER_DIR = Path("/run/allscan-reimagined-bridge-clients-host")
MANAGED_CLIENT_ROSTER_PATH = Path("/var/www/html/asr/asr-connected-clients.json")
TGIF_SESSION_SNAPSHOT_PATH = Path("/run/allscan-reimagined/tgif-users/snapshots/node.json")
TGIF_FEED_NOTICE = "TGIF connect/disconnect events need the TGIF feed; it isn't signed in."
M17_BRIDGE_INI_PATH = Path("/etc/m17/usrp2m17.ini")
BRIDGE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
NODE_RE = re.compile(r"^[0-9]{3,10}$")
MMDVM_LOG_NAME_RE = re.compile(
    r"^MMDVM_Bridge[A-Za-z0-9_-]*(?:-\d{4}-\d{2}-\d{2})?\.log$"
)
MMDVM_LOG_STEM_RE = re.compile(r"^MMDVM_Bridge[A-Za-z0-9_-]+$")
STANDARD_LOG_STEMS = frozenset({"MMDVM_Bridge", "MMDVM_Bridge_YSF"})
LINE_PREFIX = (
    r"^[MIWEF]:\s+(\d{4}-\d{2}-\d{2})\s+"
    r"(\d{2}:\d{2}:\d{2})(?:\.\d+)?\s+"
)
DMR_SOURCE_RE = re.compile(
    LINE_PREFIX
    + r"DMR Slot ([12]),\s+received network (?:voice header|late entry) "
    r"from\s+(.+?)\s+to TG\s+\d+\b",
    re.IGNORECASE,
)
DMR_END_RE = re.compile(
    LINE_PREFIX
    + r"DMR Slot ([12]),\s+(?:received network end of voice transmission|"
    r"network watchdog has expired)\b.*$",
    re.IGNORECASE,
)
DMR_TX_ON_RE = re.compile(LINE_PREFIX + r"DMR,\s+TX state\s*=\s*ON\b", re.IGNORECASE)
DMR_TX_OFF_RE = re.compile(
    LINE_PREFIX
    + r"DMR,\s+TX state\s*=\s*OFF\b"
    r"(?:,\s+DMR frame count was\s+\d+\s+frames?)?\s*$",
    re.IGNORECASE,
)
YSF_SOURCE_RE = re.compile(
    LINE_PREFIX
    + r"YSF,\s+received network (?:data|voice) from\s+"
    r"([A-Za-z0-9/ -]{1,20}?)\s+to\s+.*$",
    re.IGNORECASE,
)
YSF_END_RE = re.compile(
    LINE_PREFIX
    + r"YSF,\s+(?:received network end of transmission|"
    r"network watchdog has expired)\b.*$",
    re.IGNORECASE,
)
YSF_TX_ON_RE = re.compile(LINE_PREFIX + r"YSF,\s+TX state\s*=\s*ON\b", re.IGNORECASE)
YSF_TX_OFF_RE = re.compile(
    LINE_PREFIX
    + r"YSF,\s+TX state\s*=\s*OFF\b"
    r"(?:,\s+YSF frame count was\s+\d+\s+frames?)?\s*$",
    re.IGNORECASE,
)
P25_SOURCE_RE = re.compile(LINE_PREFIX + r"P25,\s+received network transmission from\s+(.+?)\s+to TG\s+\d+\b.*$", re.I)
P25_END_RE = re.compile(LINE_PREFIX + r"P25,\s+network end of transmission\b.*$", re.I)
NXDN_SOURCE_RE = re.compile(LINE_PREFIX + r"NXDN,\s+received network transmission from\s+(.+?)\s+to TG\s+\d+\b.*$", re.I)
NXDN_END_RE = re.compile(LINE_PREFIX + r"NXDN,\s+received network end of transmission\b.*$", re.I)
# D-Star: MMDVM_Bridge logs only its own TX edges; DStarGateway's Headers.log
# (UTC) names each network caller; Links.log holds the current link.
DSTAR_TX_ON_RE = re.compile(LINE_PREFIX + r"D-Star,\s+TX state\s*=\s*ON\b.*$", re.I)
DSTAR_TX_OFF_RE = re.compile(LINE_PREFIX + r"D-Star,\s+TX state\s*=\s*OFF\b.*$", re.I)
DSTAR_SOURCE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2}):\s+(?:DCS|DExtra|DPlus|G2)\s+header\s+-\s+"
    r"My:\s+([A-Z0-9]{3,8})\s*/[A-Z0-9 ]{0,4}\s+Your:.*$", re.I)
DSTAR_END_RE = re.compile(
    LINE_PREFIX + r"D-Star,\s+received network end of transmission,\s+([0-9]+(?:\.[0-9]+)?)\s+seconds\b.*$", re.I)
DSTAR_LINK_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}:\s+(DCS|DExtra|DPlus)\s+link\s+-\s+Type:\s+Repeater\s+"
    r"Rptr:\s+[A-Z0-9 ]{1,8}\s+Refl:\s+([A-Z0-9]{3,7})\s+([A-Z])\s+Dir:\s+Outgoing\s*$", re.I)
DSTAR_LOG_DIR_RE = re.compile(r"/var/log/mmdvm/DStarGateway_[a-z0-9][a-z0-9_-]{0,31}")
DSTAR_PROTOCOL_LABELS = {"dcs": "DCS", "dextra": "DExtra", "dplus": "DPlus"}
# A private xlxd reflector writes its linked nodes to an XML report; that is a
# verified client roster. Public reflectors share none, so the path is opt-in.
DSTAR_ROSTER_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]{1,200}\.xml")
DSTAR_ROSTER_MAX_AGE_SECONDS = 30
DSTAR_RPTR_RE = re.compile(r"Rptr:\s+([A-Z0-9 ]{1,8}?)\s+Refl:", re.I)
DSTAR_ROSTER_NODES_RE = re.compile(r"<[^<>\n]*linked nodes>(.*?)</[^<>\n]*linked nodes>", re.S)
DSTAR_ROSTER_NODE_RE = re.compile(r"<NODE>(.*?)</NODE>", re.S)
NXDN_RF_HEADER_RE = re.compile(LINE_PREFIX + r"NXDN,\s+received RF header from\s+.+?\s+to TG\s+\d+\b.*$", re.I)
NXDN_RF_END_RE = re.compile(LINE_PREFIX + r"NXDN,\s+received RF end of transmission\b.*$", re.I)
M17_START_RE = re.compile(LINE_PREFIX + r"USRP voice received as first frame\s*$", re.I)
M17_INBOUND_END_RE = re.compile(LINE_PREFIX + r"M17 received end of voice transmission,\s*([0-9.]+) seconds\s*$", re.I)
M17_END_RE = re.compile(LINE_PREFIX + r"USRP received end of voice transmission,\s*([0-9.]+) seconds\s*$", re.I)
KEYED_SAMPLE_GRACE_SECONDS = 3.0
# A YSF stream from the node's own callsign is bridge loopback only when it
# starts this close to the bridge's own TX ON edge (in either order). Log
# times have one-second resolution, so a sub-second gap can read as 2 s.
YSF_LOOPBACK_WINDOW_SECONDS = 3
ACTIVE_STATE_MAX_AGE_SECONDS = 300
BRIDGE_RECENT_MAX_AGE_SECONDS = 86400
CLIENT_ROSTER_MAX_AGE_SECONDS = 45
# Beacon v1.1.2 refreshes the authoritative participant snapshot every 60 s.
# Allow 15 s scheduling margin, but still require a fresh heartbeat and link.
BEACON_ROSTER_MAX_AGE_SECONDS = 75
ASTAPI_MAX_AGE_SECONDS = 5.0
MAX_JSON_BYTES = 2 * 1024 * 1024
INITIAL_TAIL_BYTES = 262_144
WATCH_INTERVAL = 0.75
SERVICE_CHECK_INTERVAL = 5.0
# A status read that fails says nothing about the bridge. Keep the last known
# result this long before the card reports that its status can't be read.
SERVICE_UNCHECKED_GRACE = 60.0
SERVICE_UNCHECKED = " service status could not be checked."
SERVICE_READ_FAILED = " is not active or could not be checked."
UNIT_RE = re.compile(r"^[A-Za-z0-9_.@:-]+\.service$")


RADIO_ID_PATH = Path("/var/lib/mmdvm/DMRIds.dat")
NXDN_ID_PATH = Path("/etc/netoholics/nxdn/NXDN.csv")
P25_ID_PATH = Path("/etc/netoholics/p25-reflector/DMRIds.dat")
RADIOID_REFRESH_ROOT = Path("/var/lib/asr/radioid")
RADIO_ID_MAX_BYTES = 64 * 1024 * 1024
_radio_id_cache: dict[tuple, str] = {}
_CALLSIGN_RE = re.compile(r"(?=[A-Z0-9/]*[A-Z])[A-Z0-9]{1,4}[0-9][A-Z]{1,7}(?:/[A-Z0-9]{1,8})?")


def digital_radio_id_callsign(mode: str, radio_id: str, path: Path | None = None) -> str:
    """Resolve only an exact, unambiguous ID in the protocol's local directory.

    The cache includes directory identity and modification time, including
    negative lookups. No network access, cross-protocol guessing, or
    directory redistribution takes place here.
    """
    mode = mode.lower()
    paths = {"dmr": RADIO_ID_PATH, "nxdn": NXDN_ID_PATH, "p25": P25_ID_PATH}
    if mode not in paths or not re.fullmatch(r"[0-9]{1,8}", radio_id):
        return ""
    source_id = int(radio_id)
    if not 0 < source_id <= (65535 if mode == "nxdn" else 16777215):
        return ""
    if path is None:
        path = paths[mode]
        if mode in ("dmr", "nxdn"):
            refreshed = RADIOID_REFRESH_ROOT / ("DMRIds.dat" if mode == "dmr" else "NXDN.csv")
            try:
                refreshed.lstat()
                path = refreshed
            except FileNotFoundError:
                pass
            except OSError:
                return ""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) & 0o022 or info.st_size > RADIO_ID_MAX_BYTES):
            return ""
        key = (mode, str(path), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size, source_id)
        if key in _radio_id_cache:
            return _radio_id_cache[key]
        matches = set()
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            if mode == "nxdn":
                rows = ((row.get("RADIO_ID", ""), row.get("CALLSIGN", ""))
                        for row in csv.DictReader(handle))
            else:
                rows = (fields[:2] for line in handle
                        if len(fields := line.strip().replace(";", " ").replace(",", " ").split()) >= 2)
            for raw_id, raw_call in rows:
                raw_id = str(raw_id or "").strip()
                if not raw_id.isascii() or not raw_id.isdecimal() or int(raw_id) != source_id:
                    continue
                call = str(raw_call or "").strip().upper()
                if _CALLSIGN_RE.fullmatch(call):
                    matches.add(call)
        result = next(iter(matches)) if len(matches) == 1 else ""
        if len(_radio_id_cache) >= 4096:
            _radio_id_cache.clear()
        _radio_id_cache[key] = result
        return result
    except (OSError, ValueError, csv.Error):
        return ""


def radio_id_callsign(radio_id: str, path: Path | None = None) -> str:
    """Compatibility entry point for existing DMR callers."""
    return digital_radio_id_callsign("dmr", radio_id, path)


def resolve_digital_identity(mode: str, identity: str) -> str:
    """Preserve observed callers; resolve only numeric protocol identities."""
    value = str(identity or "").strip()
    if value.isascii() and value.isdecimal():
        return digital_radio_id_callsign(mode, value) or value
    return value


def clean_caller(value: str, limit: int = 120) -> str:
    caller = re.sub(r"\s+", " ", str(value or "")).strip()
    return caller[:limit] if caller and caller != "-" else ""


def match_epoch(match: re.Match[str], fallback: int) -> int:
    try:
        return int(
            calendar.timegm(
                time.strptime(f"{match.group(1)} {match.group(2)}", "%Y-%m-%d %H:%M:%S")
            )
        )
    except (OverflowError, ValueError):
        return fallback


def initial_activity_state() -> dict[str, Any]:
    return {
        "observed": False,
        "role": "idle",
        "current_user": "",
        "last_user": "-",
        "last_source_user": "",
        "last_source_epoch": 0,
        "active_start_epoch": 0,
        "activity_epoch": 0,
        "last_event_epoch": 0,
        "source_slot": 0,
        "source_observed_at": 0.0,
        "network_relay": False,
        "relay_user": "",
        "reflector": "",
        "module": "",
        "link_protocol": "",
        "linked": None,
        "online": None,
        "recent_users": [],
        "tx_events": [],
        "linked_clients": [],
        "client_snapshot": None,
        "client_events": [],
        "client_snapshot_version": 0,
        "client_snapshot_source": "",
    }

BRIDGE_LINK_LABEL = "ALLSTAR LINK"


def note_bridge_link_event(state: dict[str, Any], linked: bool | None, now: int) -> None:
    """Record the card's own AllStar link going up or down.

    DMR networks without a per-user feed have no connect/disconnect rows, so the
    card's link to this node is the only honest connect/disconnect evidence.
    Unknown evidence and the first sighting never make an event.
    """
    events = [row for row in state.get("link_events", []) if isinstance(row, dict)
              and 0 < int(row.get("epoch", 0) or 0) <= now
              and now - int(row.get("epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS]
    if isinstance(linked, bool):
        previous = state.get("link_seen")
        if isinstance(previous, bool) and previous != linked:
            events.append({"callsign": BRIDGE_LINK_LABEL, "event": "connect" if linked else "disconnect",
                           "epoch": now, "source": "bridge_link"})
        state["link_seen"] = linked
    events.sort(key=lambda row: int(row.get("epoch", 0) or 0), reverse=True)
    state["link_events"] = events[:20]
    if events:
        merged = [row for row in state.get("client_events", []) if isinstance(row, dict)
                  and row.get("source") != "bridge_link"] + events
        merged.sort(key=lambda row: int(row.get("epoch", 0) or 0), reverse=True)
        state["client_events"] = merged[:100]



def reconcile_client_snapshot(state: dict[str, Any], clients: list[str] | None, now: int, source: str = "native") -> None:
    """Record evidenced roster changes; unknown snapshots never imply disconnects."""
    if clients is None:
        return
    current = sorted({clean_caller(client, 120).upper() for client in clients if clean_caller(client, 120)})
    previous = state.get("client_snapshot")
    prior_source = state.get("client_snapshot_source", "")
    state["client_snapshot_source"] = source
    state["client_snapshot"] = current
    state["client_events"] = [row for row in state.get("client_events", [])
                              if isinstance(row, dict) and row.get("source") != "baseline_observation"]
    baseline_version = int(state.get("client_snapshot_version", 0) or 0)
    if baseline_version < 1 or (prior_source != source and (prior_source or source == "host")):
        # A first roster is current state, not evidence of when anyone connected.
        state["client_snapshot_version"] = 1
        return
    if not isinstance(previous, list):
        return
    old = set(previous)
    new = set(current)
    events = [row for row in state.get("client_events", []) if isinstance(row, dict)
              and 0 < int(row.get("epoch", 0) or 0) <= now
              and now - int(row.get("epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS]
    events.extend({"callsign": name, "event": kind, "epoch": now}
                  for kind, names in (("disconnect", old - new), ("connect", new - old))
                  for name in sorted(names))
    events.sort(key=lambda row: int(row.get("epoch", 0) or 0), reverse=True)
    state["client_events"] = events[:100]


def _roster_identity(row: object, config: dict[str, Any]) -> str:
    """Return a public client identity, excluding infrastructure and service rows."""
    if not isinstance(row, dict):
        return ""
    if row.get("connected") is False or row.get("active") is False or row.get("current") is False:
        return ""
    classification = " ".join(
        str(row.get(key, "")).strip().lower()
        for key in ("role", "kind", "type", "source", "mode", "protocol")
    )
    classification_tokens = set(re.split(r"[^a-z]+", classification))
    if any(marker in classification_tokens for marker in (
        "relay", "service", "infrastructure", "allstar", "asl", "usrp",
    )):
        return ""
    if any(row.get(key) is True for key in ("relay", "service", "is_relay", "is_service")):
        return ""
    identity = ""
    for key in ("callsign", "call", "station", "username", "name", "display_name", "displayName", "user"):
        identity = clean_caller(str(row.get(key, "")), 120).upper()
        if identity:
            break
    if not identity:
        return ""
    identity = re.sub(r"\s+[A-Z]$", "", identity).strip()
    if not identity:
        return ""
    service_identities = {"RFCKRD0", "YSF-LIVE", "KF0WSS", "SRVPROB", "M7TEST"}
    # Probe servers append letters to SRVPROB (SRVPROBA...); match the family.
    service_prefixes = ("SRVPROB",)
    if identity in service_identities or identity.startswith(service_prefixes):
        return ""
    filtered = set()
    for value in config.get("filteredStations", []) if isinstance(config.get("filteredStations"), list) else []:
        candidate = clean_caller(str(value), 120).upper()
        if candidate:
            filtered.add(candidate)
    return "" if config.get("filterServiceStations", True) is not False and identity in filtered else identity


def authoritative_client_snapshots(
    config: dict[str, Any],
    now: int,
    path: Path = MANAGED_CLIENT_ROSTER_PATH,
) -> dict[str, list[str]]:
    """Read only fresh, explicitly current rosters from the managed collector."""
    try:
        before = path.lstat()
    except OSError:
        return {}
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_nlink != 1
        or (os.geteuid() == 0 and before.st_uid != 0)
        or stat.S_IMODE(before.st_mode) & 0o002
        or before.st_size > MAX_JSON_BYTES
        or before.st_mtime > now + 300
        or now - before.st_mtime > CLIENT_ROSTER_MAX_AGE_SECONDS
    ):
        return {}
    payload = _safe_json(
        path,
        required_uid=0 if os.geteuid() == 0 else None,
        forbidden_write_mask=0o002,
    )
    try:
        after = path.lstat()
    except OSError:
        return {}
    if payload is None or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) != (
        after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size
    ):
        return {}
    metadata = payload.get("_asr_meta")
    if not isinstance(metadata, dict):
        return {}
    snapshots: dict[str, list[str]] = {}
    for bridge in all_configured_standard_bridges(config):
        bridge_id = str(bridge.get("id", ""))
        mode = str(bridge.get("mode", "")).lower()
        rows = payload.get(bridge_id)
        meta = metadata.get(bridge_id)
        if (
            not isinstance(rows, list)
            or not isinstance(meta, dict)
            or str(meta.get("kind", "")).lower() != "current"
            or str(meta.get("mode", "")).lower() != mode
        ):
            continue
        snapshots[bridge_id] = sorted({
            identity for row in rows if (identity := _roster_identity(row, config))
        })
    return snapshots


def host_client_snapshots(config: dict[str, Any], now: int,
                          directory: Path = HOST_CLIENT_ROSTER_DIR) -> dict[str, list[str]]:
    """Consume existing read-only host roster snapshots; absence is unknown."""
    try:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            return {}
    except OSError:
        return {}
    result = {}
    for bridge in all_configured_standard_bridges(config):
        identity, mode = str(bridge.get("id", "")), str(bridge.get("mode", "")).lower()
        if not BRIDGE_ID_RE.fullmatch(identity):
            continue
        payload = _safe_json(directory / (identity + ".json"), required_uid=0)
        if not payload or payload.get("schema") != 1 or payload.get("bridgeId") != identity or payload.get("mode") != mode:
            continue
        updated = payload.get("updatedEpoch")
        if type(updated) is not int or not 0 <= now - updated <= CLIENT_ROSTER_MAX_AGE_SECONDS:
            continue
        rows = payload.get("clients")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            continue
        result[identity] = sorted({name for row in rows if (name := _roster_identity(row, config))})
    return result


def tgif_session_activity(
    now: int, path: Path = TGIF_SESSION_SNAPSHOT_PATH,
) -> dict[str, Any] | None:
    """Read TGIF's explicit transition journal; absence enables roster fallback."""
    payload = _safe_json(
        path,
        required_uid=0 if os.geteuid() == 0 else None,
        forbidden_write_mask=0o022,
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        return None
    events = []
    for row in payload["events"]:
        if not isinstance(row, dict) or row.get("event") not in ("connect", "disconnect"):
            continue
        epoch = int(row.get("epoch", 0) or 0)
        callsign = clean_caller(row.get("callsign", ""), 20)
        dmrid = str(row.get("dmrid", "")).strip()
        event_id = str(row.get("event_id", "")).strip()
        if (not callsign or not re.fullmatch(r"[1-9][0-9]{0,9}", dmrid)
                or not re.fullmatch(r"node:[1-9][0-9]{0,19}", event_id)
                or epoch <= 0 or epoch > now + 300 or now - epoch > BRIDGE_RECENT_MAX_AGE_SECONDS):
            continue
        events.append({
            "event_id": event_id,
            "sequence": int(row.get("sequence", 0) or 0),
            "callsign": callsign,
            "dmrid": dmrid,
            "event": row["event"],
            "epoch": epoch,
            "source": "tgif_event_journal",
        })
    events.sort(key=lambda row: (int(row["sequence"]), int(row["epoch"])), reverse=True)
    clients = []
    client_ids = []
    for row in payload.get("clients", []) if isinstance(payload.get("clients"), list) else []:
        if isinstance(row, dict):
            identity = clean_caller(row.get("callsign", ""), 20).upper()
            if identity:
                clients.append(identity)
                client_ids.append({"callsign": identity, "dmrid": str(row.get("dmrid", "")).strip()})
    return {"events": events[:200], "clients": sorted(set(clients)), "client_ids": client_ids,
            "talkgroup": str(payload.get("talkgroup", "")).strip()}


def own_tgif_session_id(bridge: dict[str, Any]) -> str:
    """DMR ID plus ESSID that TGIF sees for this bridge's own session."""
    dmr_id = str(bridge.get("dmrId", "")).strip()
    essid = str(bridge.get("tgifEssid", "")).strip()
    return dmr_id + essid.zfill(2) if dmr_id.isdigit() and essid.isdigit() else ""


TGIF_TALKGROUP_NOTICE = "TGIF users shown here are only those on this bridge's own talkgroup."


def feed_matches_bridge_talkgroup(activity: dict[str, Any], bridge: dict[str, Any]) -> bool:
    """The TGIF user feed belongs to one talkgroup; a bridge on another one must not show it."""
    wanted = str(bridge.get("fixedDestination", "")).strip()
    return not wanted or str(activity.get("talkgroup", "")).strip() == wanted


def without_own_session(activity: dict[str, Any], own_id: str) -> dict[str, Any]:
    """A bridge that is not linked must not list its own TGIF session as a client."""
    if not own_id:
        return activity
    return {
        "events": [row for row in activity.get("events", []) if str(row.get("dmrid", "")) != own_id],
        "clients": sorted({row["callsign"] for row in activity.get("client_ids", [])
                           if row.get("dmrid") != own_id}),
        "client_ids": [row for row in activity.get("client_ids", []) if row.get("dmrid") != own_id],
    }


def current_tgif_session_activity(now: int, path: Path = TGIF_SESSION_SNAPSHOT_PATH) -> dict[str, Any] | None:
    """TGIF session activity only while TGIF's own feed is signed in and fresh.

    Docker nodes take other bridges' rosters from the host, but the TGIF roster
    lives in the container. A signed-out or stale TGIF snapshot must not be read
    as "nobody is connected", so it yields None and the previous roster stands.
    """
    payload = _safe_json(path, required_uid=0 if os.geteuid() == 0 else None, forbidden_write_mask=0o022)
    if (not isinstance(payload, dict) or payload.get("ok") is not True or payload.get("stale")
            or payload.get("reauthRequired")):
        return None
    updated = payload.get("updatedEpoch")
    if type(updated) is not int or not 0 <= now - updated <= 90:
        return None
    return tgif_session_activity(now, path)


def merge_tgif_session_activity(state: dict[str, Any], activity: dict[str, Any]) -> None:
    """Replace snapshot-derived DMR events with the authoritative TGIF journal."""
    retained = [row for row in state.get("client_events", [])
                if isinstance(row, dict) and row.get("source") == "tgif_event_journal"]
    by_id = {str(row.get("event_id", "")): dict(row) for row in retained if row.get("event_id")}
    for row in activity.get("events", []):
        if isinstance(row, dict) and row.get("event_id"):
            by_id[str(row["event_id"])] = dict(row)
    events = list(by_id.values())
    events.sort(key=lambda row: (int(row.get("sequence", 0) or 0), int(row.get("epoch", 0) or 0)), reverse=True)
    state["client_events"] = events[:100]
    state["client_snapshot_source"] = "tgif"
    state["client_snapshot"] = list(activity.get("clients", []))
    state["client_snapshot_version"] = 1


def record_transmission(
    state: dict[str, Any], callsign: str, start_epoch: int, event_epoch: int,
    now: int, duration: float | None = None, direction: str = "",
    source_protocol: str = "",
) -> None:
    """Retain one completed transmission without duplicating restart replay."""
    identity = clean_caller(callsign, 120)
    started = max(0, int(start_epoch))
    ended = max(0, int(event_epoch))
    if ended <= 0:
        return
    elapsed = max(0.0, float(ended - started) if duration is None else float(duration))
    event = {
        "callsign": identity,
        "identity_available": bool(identity),
        "event": "transmit",
        "epoch": ended,
        "start_epoch": started or ended,
        "duration_seconds": elapsed,
        "direction": direction if direction in ("incoming", "outgoing") else "",
        "source_protocol": re.sub(r"[^A-Za-z0-9]", "", source_protocol).upper()[:8],
    }
    retained = [
        item for item in state.get("tx_events", [])
        if isinstance(item, dict)
        and now - int(item.get("epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS
        and not (
            int(item.get("epoch", 0) or 0) == ended
            and int(item.get("start_epoch", 0) or 0) == event["start_epoch"]
            and clean_caller(item.get("callsign", ""), 120) == identity
        )
    ]
    retained.append(event)
    retained.sort(key=lambda item: int(item.get("epoch", 0) or 0), reverse=True)
    state["tx_events"] = retained[:100]
    if identity and direction == "incoming":
        recent = [
            item for item in state.get("recent_users", [])
            if isinstance(item, dict)
            and clean_caller(item.get("callsign", ""), 120).upper() != identity.upper()
            and now - int(item.get("last_tx_epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS
        ]
        state["recent_users"] = ([{"callsign": identity, "last_tx_epoch": ended}] + recent)[:50]
        state.update({
            "last_user": identity,
            "last_source_user": identity,
            "last_source_epoch": ended,
        })


def watchdog_event(line: str, mode: str, now: int) -> tuple[int, int] | None:
    """Return anchored watchdog evidence as (epoch, DMR slot or zero)."""
    end_pattern = {
        "dmr": DMR_END_RE,
        "ysf": YSF_END_RE,
    }.get(mode)
    match = end_pattern.fullmatch(line.rstrip("\r\n")) if end_pattern else None
    if match is None or "network watchdog has expired" not in line.lower():
        return None
    return match_epoch(match, now), int(match.group(3)) if mode == "dmr" else 0


def apply_activity_line(
    state: dict[str, Any],
    line: str,
    mode: str,
    now: int,
    local_identities: frozenset[str] = frozenset(),
    relay_identity: str = "",
    dstar_end: bool = False,
) -> None:
    """Apply only chronological, mode-scoped MMDVM evidence to a live state."""
    text = line.rstrip("\r\n")
    if mode == "dmr":
        source = DMR_SOURCE_RE.fullmatch(text)
        end = DMR_END_RE.fullmatch(text)
        tx_on = DMR_TX_ON_RE.fullmatch(text)
        tx_off = DMR_TX_OFF_RE.fullmatch(text)
    elif mode == "ysf":
        source = YSF_SOURCE_RE.fullmatch(text)
        end = YSF_END_RE.fullmatch(text)
        tx_on = YSF_TX_ON_RE.fullmatch(text)
        tx_off = YSF_TX_OFF_RE.fullmatch(text)
    elif mode == "dstar":
        source = DSTAR_SOURCE_RE.fullmatch(text)
        # Only the Docker host snapshot supplies ordered end rows; native
        # logs reach this parser through two unordered paths.
        end = DSTAR_END_RE.fullmatch(text) if dstar_end else None
        tx_on = DSTAR_TX_ON_RE.fullmatch(text)
        tx_off = DSTAR_TX_OFF_RE.fullmatch(text)
    elif mode in ("p25", "nxdn"):
        source = (P25_SOURCE_RE if mode == "p25" else NXDN_SOURCE_RE).fullmatch(text)
        end = (P25_END_RE if mode == "p25" else NXDN_END_RE).fullmatch(text)
        tx_on = re.fullmatch(LINE_PREFIX + rf"{mode.upper()},\s+TX state\s*=\s*ON\b", text, re.I)
        tx_off = re.fullmatch(LINE_PREFIX + rf"{mode.upper()},\s+TX state\s*=\s*OFF\b", text, re.I)
    else:
        return
    # NXDN RF headers are generated on the local RF/USRP-facing leg.
    # They must not be mistaken for inbound NXDN-network talkers.
    rf_header = NXDN_RF_HEADER_RE.fullmatch(text) if mode == "nxdn" else None
    rf_end = NXDN_RF_END_RE.fullmatch(text) if mode == "nxdn" else None
    if rf_header is not None:
        tx_on = rf_header
    if rf_end is not None:
        tx_off = rf_end
    match = source or end or tx_on or tx_off
    if match is None:
        return
    epoch = match_epoch(match, now)
    if epoch < int(state.get("last_event_epoch", 0) or 0):
        return

    if source is not None:
        caller_group = 4 if mode == "dmr" else 3
        caller = clean_caller(source.group(caller_group), 20 if mode == "ysf" else 120)
        caller = resolve_digital_identity(mode, caller)

        # The node callsign is bridge loopback only while this bridge is
        # transmitting; otherwise it is the owner's own radio and a real talker.
        # A TX ON whose OFF was never logged must not hide the owner's radio
        # for the whole stale-state window: loopback starts right after TX ON
        # and repeats with every frame, so each line must follow the last.
        relay_epoch = int(state.get("active_start_epoch", 0) or 0)
        local_caller = mode == "ysf" and caller.upper() in local_identities
        local_relay = (local_caller and state.get("role") == "relay"
                       and 0 <= epoch - relay_epoch <= YSF_LOOPBACK_WINDOW_SECONDS)
        new_stream = state.get("role") != "source" or state.get("current_user") != caller
        if not local_relay and new_stream:
            state["source_stream_epoch"] = epoch
            # Loopback can be logged just before the TX ON that caused it.
            # Keep what Last Talker was so that TX ON can undo this start.
            state["loopback_undo"] = {
                key: state.get(key) for key in ("last_user", "last_source_user", "last_source_epoch")
            } if local_caller else None
        state.update({
            "observed": True,
            "role": "relay" if local_relay else "source",
            "current_user": "" if local_relay else caller,
            # Repeated network headers for one source are activity, not a
            # new transmission. Keep the actual stream start for completion.
            "active_start_epoch": int(state.get("source_stream_epoch") or epoch)
                if mode in ("ysf", "p25", "nxdn", "dstar") and not local_relay else epoch,
            "activity_epoch": epoch,
            "last_event_epoch": epoch,
            "source_slot": int(source.group(3)) if mode == "dmr" else 0,
            "source_observed_at": float(now),
            "network_relay": local_relay,
        })
        if not local_relay and caller:
            state.update({
                "last_user": caller,
                "last_source_user": caller,
                "last_source_epoch": epoch,
            })
        return

    if end is not None:
        end_slot = int(end.group(3)) if mode == "dmr" else 0
        source_slot = int(state.get("source_slot", 0) or 0)
        active_epoch = int(state.get("active_start_epoch", 0) or 0)
        same_stream = (
            state.get("role") == "source" or bool(state.get("network_relay"))
        ) and (mode != "dmr" or source_slot == 0 or source_slot == end_slot)
        source_user = clean_caller(state.get("current_user", ""), 120)
        if mode == "dstar" and not same_stream:
            # AllStar's keyed sample can idle the card before the gateway logs
            # the end row. The header's caller still owns that transmission.
            last_epoch = int(state.get("last_source_epoch", 0) or 0)
            if 0 <= epoch - last_epoch <= 300:
                source_user = clean_caller(state.get("last_source_user", ""), 120)
                if source_user:
                    same_stream = True
                    active_epoch = last_epoch
        if same_stream and epoch >= active_epoch:
            state.update({
                "role": "idle",
                "current_user": "",
                "active_start_epoch": 0,
                "source_slot": 0,
                "network_relay": False,
            })
            if source_user:
                reported_duration = re.search(
                    r",\s*([0-9]+(?:\.[0-9]+)?)\s+seconds\b", text, re.IGNORECASE
                )
                duration = float(reported_duration.group(1)) if reported_duration else max(0, epoch - active_epoch)
                # A DMR registration/keepalive can emit a 0.1s pseudo-stream.
                if mode != "dmr" or duration >= 1:
                    record_transmission(state, source_user, active_epoch, epoch, now,
                                        duration, "incoming", mode)
        state.update({"observed": True, "activity_epoch": epoch, "last_event_epoch": epoch})
        return

    if tx_on is not None:
        # A local protocol TX edge proves relayed activity, but ASTAPI's
        # current caller is an AllStar identity and cannot identify a digital
        # source. Preserve the event without fabricating a protocol talker.
        undo = state.pop("loopback_undo", None)
        echo_first = (
            mode == "ysf" and isinstance(undo, dict) and state.get("role") == "source"
            and str(state.get("current_user", "")).upper() in local_identities
            and 0 <= epoch - int(state.get("source_stream_epoch", 0) or 0) <= YSF_LOOPBACK_WINDOW_SECONDS
        )
        if echo_first:
            # The node-callsign stream that just started was this bridge's
            # own loopback, logged before its TX ON. It was never a talker.
            state.update(undo)
        state.update({
            "observed": True,
            "role": "relay",
            "current_user": "",
            "active_start_epoch": epoch,
            "activity_epoch": epoch,
            "last_event_epoch": epoch,
            "source_slot": 0,
            "network_relay": echo_first,
            "relay_user": "",
        })
        return

    if tx_off is not None:
        if state.get("role") == "relay":
            active_epoch = int(state.get("active_start_epoch", 0) or 0)
            if active_epoch and epoch >= active_epoch:
                record_transmission(
                    state, "", active_epoch, epoch, now,
                    direction="outgoing", source_protocol=mode,
                )
            state.update({
                "role": "idle",
                "current_user": "",
                "active_start_epoch": 0,
                "network_relay": False,
                "relay_user": "",
            })
        state.update({"observed": True, "activity_epoch": epoch, "last_event_epoch": epoch})


def apply_m17_activity(state: dict[str, Any], line: str, now: int, bridge_call: str = "",
                       bridge_identity: str = "") -> None:
    """Track M17 network-origin events separately from outgoing USRP relay."""
    text = line.rstrip("\r\n")
    start = M17_START_RE.fullmatch(text)
    end = M17_END_RE.fullmatch(text)
    inbound_end = M17_INBOUND_END_RE.fullmatch(text)
    match = start or end or inbound_end
    if not match:
        return
    event_epoch = match_epoch(match, now)
    if event_epoch < int(state.get("last_event_epoch", 0) or 0):
        return
    if start:
        if state.get("role") == "source":
            return
        state.update({"observed": True, "role": "relay", "active_start_epoch": event_epoch,
                      "activity_epoch": event_epoch, "last_event_epoch": event_epoch})
    elif end:
        if state.get("role") == "source":
            return
        started = int(state.get("active_start_epoch", 0) or 0)
        if started and event_epoch >= started:
            record_transmission(state, "", started, event_epoch, now,
                                float(end.group(3)), "outgoing", "m17")
        state.update({"observed": True, "role": "idle", "current_user": "",
                      "active_start_epoch": 0, "activity_epoch": event_epoch,
                      "last_event_epoch": event_epoch})
    else:
        # The reflector's own stream open (journal) names this stream's caller
        # and its close records the over. LastHeardTime is only a +/-2 s guess
        # and can name a different station, so it must not override it.
        if state.get("role") == "source" and state.get("current_user"):
            return
        # Reflector Users.LastHeardTime is end-of-stream evidence. Match only
        # a unique, recent stream; never infer identity from connected clients.
        duration = float(inbound_end.group(3))
        identity = ""
        try:
            reflector = json.loads(Path("/var/log/m17/mrefd.json").read_text())
            users = reflector.get("Users", []) if isinstance(reflector, dict) else []
            matches = [str(u.get("Source", "")).strip().upper().replace(" ", "-")
                       for u in users if isinstance(u, dict)
                       and abs(int(u.get("LastHeardTime", 0)) - event_epoch) <= 2
                       and re.fullmatch(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}(?:-[A-Z0-9]{1,3})?",
                                        str(u.get("Source", "")).strip().upper().replace(" ", "-"))]
            # Only a single unambiguous stream identifies the caller; with no
            # match (or several) there is nothing to compare, so never index.
            if len(set(matches)) == 1:
                is_bridge = (matches[0] == bridge_identity if bridge_identity else
                             bool(bridge_call) and (matches[0] == bridge_call or matches[0].startswith(bridge_call + "-")))
                if not is_bridge:
                    identity = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", matches[0])
        except (OSError, ValueError, TypeError):
            pass
        if identity:
            started = max(0, event_epoch - max(1, int(duration)))
            record_transmission(state, identity, started, event_epoch, now,
                                duration, "incoming", "m17")
        state.update({"observed": True, "role": "idle", "current_user": "",
                      "active_start_epoch": 0, "activity_epoch": event_epoch,
                      "last_event_epoch": event_epoch})


M17_OPEN_JOURNAL_RE = re.compile(
    r"^(\d+\.\d+) .*?mrefd\[\d+\]: Opening stream on module [A-Z] from client (.+?) with id 0x[0-9a-f]+ by user (.+)$", re.I)
M17_CLOSE_JOURNAL_RE = re.compile(
    r"^(\d+\.\d+) .*?mrefd\[\d+\]: Closing stream on module [A-Z]\s*$", re.I)


def apply_m17_journal(state: dict[str, Any], line: str, now: int, bridge_call: str = "",
                      bridge_identity: str = "") -> None:
    """Use authoritative reflector stream open/close for live source identity."""
    opened = M17_OPEN_JOURNAL_RE.fullmatch(line)
    closed = M17_CLOSE_JOURNAL_RE.fullmatch(line)
    if not (opened or closed):
        return
    match = opened or closed
    epoch = int(float(match.group(1)))
    if now - epoch > 20 or epoch > now + 2:
        return
    if epoch < int(state.get("last_event_epoch", 0) or 0):
        return
    if opened:
        if bridge_identity and bridge_identity in (m17_identity(opened.group(2)), m17_identity(opened.group(3))):
            return  # The bridge relaying AllStar audio into the reflector (#134).
        caller = opened.group(3).strip().upper().replace(" ", "-")
        caller = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", caller)
        if not bridge_identity and bridge_call and (caller == bridge_call or caller.startswith(bridge_call + "-")):
            return  # Reflector bridge loopback is not a remote M17 station.
        if not re.fullmatch(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}(?:-[A-Z0-9]{1,3})?", caller):
            return
        state.update({"observed": True, "role": "source", "current_user": caller,
                      "active_start_epoch": epoch, "activity_epoch": epoch,
                      "last_event_epoch": epoch, "source_observed_at": float(now)})
    elif state.get("role") == "source":
        caller = str(state.get("current_user") or "")
        started = int(state.get("active_start_epoch") or 0)
        if caller and started and epoch >= started:
            record_transmission(state, caller, started, epoch, now,
                                float(epoch - started), "incoming", "m17")
        state.update({"role": "idle", "current_user": "", "active_start_epoch": 0,
                      "activity_epoch": epoch, "last_event_epoch": epoch})


def reconcile_keyed_source(
    state: dict[str, Any],
    keyed: bool | None,
    now: float,
    grace: float = KEYED_SAMPLE_GRACE_SECONDS,
) -> None:
    """Clear only on explicit keyed NO after a short observation grace."""
    if state.get("role") != "source" or keyed is not False:
        return
    observed_at = float(state.get("source_observed_at", 0.0) or 0.0)
    if observed_at <= 0 or now - observed_at < grace:
        return
    state.update({
        "role": "idle",
        "current_user": "",
        "active_start_epoch": 0,
        "source_slot": 0,
        "network_relay": False,
        "activity_epoch": max(int(state.get("activity_epoch", 0) or 0), int(now)),
    })


def _safe_json(
    path: Path,
    max_bytes: int = MAX_JSON_BYTES,
    required_uid: int | None = None,
    forbidden_write_mask: int = 0o022,
) -> dict[str, Any] | None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        details = os.fstat(descriptor)
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (required_uid is not None and details.st_uid != required_uid)
            or stat.S_IMODE(details.st_mode) & forbidden_write_mask
            or details.st_size > max_bytes
        ):
            return None
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(descriptor)
    if len(raw) > max_bytes:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _safe_text(path: Path, max_bytes: int = MAX_JSON_BYTES) -> tuple[str, os.stat_result] | None:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        details = os.fstat(descriptor)
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (os.geteuid() == 0 and details.st_uid != 0)
            or stat.S_IMODE(details.st_mode) & 0o022
            or details.st_size > max_bytes
        ):
            return None
        raw = os.read(descriptor, max_bytes + 1)
    finally:
        os.close(descriptor)
    if len(raw) > max_bytes:
        return None
    try:
        return raw.decode("utf-8", errors="replace"), details
    except UnicodeError:
        return None


def confirmed_transport_links(local_node: str, bridge_nodes: set[str]) -> dict[str, bool | None]:
    """Compatibility API for previously installed native transport samplers.

    Query the local Asterisk socket directly; failed or malformed evidence is
    unknown, never a fabricated disconnect.
    """
    unknown = dict.fromkeys(bridge_nodes)
    if not NODE_RE.fullmatch(local_node) or any(not NODE_RE.fullmatch(n) for n in bridge_nodes):
        return unknown
    try:
        r = subprocess.run(["/usr/sbin/asterisk", "-rx", f"rpt lstats {local_node}"],
                           cwd="/", capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return unknown
    if r.returncode != 0:
        return unknown
    lines = [line.strip() for line in r.stdout.splitlines() if line.strip()]
    warning = "Unable to open socket for seeding global EID. You will have to set it manually."
    if lines and lines[0] == warning:
        lines.pop(0)
    if len(lines) < 2 or lines[0].split() != ["NODE", "PEER", "RECONNECTS", "DIRECTION", "CONNECT", "TIME", "CONNECT", "STATE"] or not lines[1].startswith("----"):
        return unknown
    seen = {}
    for line in lines[2:]:
        match = re.fullmatch(r"(\w+)\s+(?:(\S+)\s+)?(\d+)\s+(IN|OUT)\s+(\d+:\d{2}:\d{2}:\d+)\s+(.+)", line)
        if not match or match[1] in seen:
            return unknown
        seen[match[1]] = match[6] == "ESTABLISHED"
    return {node: seen.get(node, False) for node in bridge_nodes}


def astapi_bridge_evidence(
    local_node: str,
    bridge_nodes: set[str],
    now: float | None = None,
    cache_dir: Path = ASTAPI_CACHE_DIR,
) -> dict[str, Any]:
    """Read fresh per-node link/key evidence and the active non-bridge caller."""
    result: dict[str, Any] = {
        "keyed": {node: None for node in bridge_nodes},
        "connected": {node: None for node in bridge_nodes},
        "caller": "",
        "caller_node": "",
        "caller_started_epoch": 0,
    }
    if not NODE_RE.fullmatch(local_node):
        return result
    payload = _safe_json(cache_dir / f"astapi-{local_node}.json")
    current_time = time.time() if now is None else now
    try:
        updated = float(payload.get("updated", 0)) if payload is not None else 0.0
    except (TypeError, ValueError):
        return result
    if updated <= 0 or updated > current_time + 5 or current_time - updated > ASTAPI_MAX_AGE_SECONDS:
        return result
    current = payload.get("current")
    local = current.get(local_node) if isinstance(current, dict) else None
    rows = local.get("remote_nodes") if isinstance(local, dict) else None
    if not isinstance(rows, list):
        return result
    result["connected"] = {node: False for node in bridge_nodes}
    for row in rows:
        if not isinstance(row, dict):
            continue
        node = str(row.get("node", ""))
        if node not in result["keyed"]:
            continue
        result["connected"][node] = str(row.get("link", "")).strip().lower() == "established"
        keyed = str(row.get("keyed", "")).strip().lower()
        if keyed == "yes":
            result["keyed"][node] = True
        elif keyed == "no":
            result["keyed"][node] = False
    talker = local.get("current_talker") if isinstance(local, dict) else None
    if isinstance(talker, dict):
        caller_node = str(talker.get("node", "")).strip()
        caller = clean_caller(str(talker.get("info", "")), 120)
        # A bridge transport number is routing metadata, not a talker identity.
        if caller_node not in bridge_nodes and re.search(r"[A-Za-z]", caller):
            result.update({
                "caller": caller,
                "caller_node": caller_node,
                "caller_started_epoch": max(0, int(talker.get("started_epoch", 0) or 0)),
            })
    return result


def astapi_key_states(
    local_node: str,
    bridge_nodes: set[str],
    now: float | None = None,
    cache_dir: Path = ASTAPI_CACHE_DIR,
) -> dict[str, bool | None]:
    """Compatibility wrapper for callers that need only keyed evidence."""
    return astapi_bridge_evidence(local_node, bridge_nodes, now, cache_dir)["keyed"]


def all_configured_standard_bridges(config: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    configured = config.get("bridges")
    if not isinstance(configured, list):
        return rows
    for bridge in configured:
        if not isinstance(bridge, dict) or bridge.get("cardType", "standard") != "standard":
            continue
        bridge_id = str(bridge.get("id", ""))
        mode = str(bridge.get("mode", bridge_id)).strip().lower()
        compact = re.sub(r"[^a-z0-9]", "", mode)
        mode = (
            "dmr" if compact.startswith("dmr")
            else "ysf" if compact.startswith("ysf")
            else "p25" if compact.startswith("p25")
            else "nxdn" if compact.startswith("nxdn")
            else "dstar" if compact.startswith("dstar")
            else ""
        )
        # Every supported standard digital card requires an explicit status
        # entry, including protocols whose activity arrives by per-card logs.
        if (
            bridge_id not in seen
            and BRIDGE_ID_RE.fullmatch(bridge_id)
            and NODE_RE.fullmatch(str(bridge.get("node", "")))
            and (mode or compact.startswith(("p25", "nxdn", "m17")))
        ):
            rows.append(bridge)
            seen.add(bridge_id)
    return rows


def zello_link_bridges(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Zello cards (built by asr-api.php) whose AllStar link we can track."""
    rows = []
    for bridge in config.get("bridges", []) if isinstance(config.get("bridges"), list) else []:
        if (isinstance(bridge, dict) and bridge.get("cardType", "standard") == "standard"
                and re.sub(r"[^a-z0-9]", "", str(bridge.get("mode", "")).lower()).startswith("zello")
                and BRIDGE_ID_RE.fullmatch(str(bridge.get("id", "")))
                and NODE_RE.fullmatch(str(bridge.get("node", "")))):
            rows.append(bridge)
    return rows


def configured_standard_bridges(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    by_mode: dict[str, list[dict[str, Any]]] = {m: [] for m in ("dmr", "ysf", "p25", "nxdn", "dstar")}
    for bridge in all_configured_standard_bridges(config):
        bridge_id = str(bridge.get("id", ""))
        mode = str(bridge.get("mode", bridge_id)).strip().lower()
        compact = re.sub(r"[^a-z0-9]", "", mode)
        mode = (
            "dmr" if compact.startswith("dmr")
            else "ysf" if compact.startswith("ysf")
            else "p25" if compact.startswith("p25")
            else "nxdn" if compact.startswith("nxdn")
            else "dstar" if compact.startswith("dstar")
            else ""
        )
        if mode in by_mode:
            by_mode[mode].append(bridge)
    # Without an explicit per-card log path, one card per mode is the only
    # unambiguous generic mapping. Multiple same-mode cards retain their feed.
    return {mode: rows[0] for mode, rows in by_mode.items() if len(rows) == 1}


def bridge_protocol(bridge: dict[str, Any]) -> str:
    compact = re.sub(r"[^a-z0-9]", "", str(bridge.get("mode", bridge.get("id", ""))).strip().lower())
    for mode in ("dmr", "ysf", "p25", "nxdn", "dstar"):
        if compact.startswith(mode):
            return mode
    return ""


def managed_log_bridges(config: dict[str, Any]) -> dict[str, tuple[dict[str, Any], str]]:
    """Map each managed card's own MMDVM log stem to that card.

    A managed card logs as MMDVM_Bridge_<card id>, so the stem identifies the
    card even when several cards share a protocol (several DMR networks, #123).
    The one-card-per-mode rule applies only to generic, unnamed logs.
    """
    mapped: dict[str, tuple[dict[str, Any], str]] = {}
    for bridge in all_configured_standard_bridges(config):
        mode = bridge_protocol(bridge)
        if mode and str(bridge.get("backendMode", "")) == "managed":
            mapped[f"MMDVM_Bridge_{bridge['id']}"] = (bridge, mode)
    return mapped


def configured_net_log_stems(config: dict[str, Any]) -> frozenset[str]:
    """Return only MMDVM log stems explicitly named by DMR/YSF Net cards."""
    stems: set[str] = set()
    configured = config.get("bridges")
    if not isinstance(configured, list):
        return frozenset()
    for bridge in configured:
        if not isinstance(bridge, dict):
            continue
        card_type = str(bridge.get("cardType", ""))
        source = (
            str(bridge.get("dvswitchScript", ""))
            if card_type == "dmr_net"
            else (str(bridge.get("mmdvmConfig", "")) if card_type == "ysf_net" else "")
        )
        if not source:
            continue
        source_path = Path(source)
        expected_name = "dvswitch.sh" if card_type == "dmr_net" else "MMDVM_Bridge.ini"
        stem = source_path.parent.name
        if (
            source_path.name == expected_name
            and source_path.parent.parent == Path("/opt")
            and MMDVM_LOG_STEM_RE.fullmatch(stem)
        ):
            stems.add(stem)
            if card_type == "ysf_net":
                configured_root = mmdvm_ini_log_root(source_path)
                if configured_root:
                    stems.add(configured_root)
    return frozenset(stems)


def log_belongs_to_stem(name: str, stem: str) -> bool:
    return name == f"{stem}.log" or (name.startswith(f"{stem}-") and name.endswith(".log"))


def read_trusted_ini(path: Path) -> configparser.RawConfigParser | None:
    """Parse a small root-owned ini without following links."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        details = os.fstat(descriptor)
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_nlink != 1
            or (os.geteuid() == 0 and details.st_uid != 0)
            or stat.S_IMODE(details.st_mode) & 0o022
            or details.st_size > 256 * 1024
        ):
            return None
        chunks: list[bytes] = []
        remaining = 256 * 1024 + 1
        while remaining > 0:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(descriptor)
    raw = b"".join(chunks)
    if len(raw) > 256 * 1024:
        return None
    parser = configparser.RawConfigParser(
        inline_comment_prefixes=(";", "#"), strict=False
    )
    try:
        parser.read_string(raw.decode("utf-8"))
    except (UnicodeError, configparser.Error):
        return None
    return parser


def mmdvm_ini_log_root(path: Path) -> str:
    """Read a YSF Net card's validated MMDVM FileRoot without following links."""
    parser = read_trusted_ini(path)
    if parser is None:
        return ""
    try:
        log_path = parser.get("Log", "FilePath").strip()
        log_root = parser.get("Log", "FileRoot").strip()
    except configparser.Error:
        return ""
    return log_root if log_path == "/var/log/mmdvm" and MMDVM_LOG_STEM_RE.fullmatch(log_root) else ""


def m17_identity(value: object) -> str:
    """Compare M17 client names whatever their module separator (space or dash)."""
    return re.sub(r"[\s-]+", "-", str(value or "").strip().upper())


def m17_bridge_identity(bridge: dict[str, Any], ini_path: Path | None = None) -> str:
    """The callsign this M17 bridge itself uses on the reflector (#134).

    The bridge relays AllStar audio into the reflector under this callsign, so
    a reflector stream from it is outgoing relay, never a remote M17 talker.
    """
    configured = m17_identity(bridge.get("m17Callsign"))
    if configured:
        return configured
    if bridge.get("activityLogDirectory") != "/var/log/m17" or bridge.get("activityLogStem") != "USRP2M17":
        return ""
    parser = read_trusted_ini(ini_path or M17_BRIDGE_INI_PATH)
    if parser is None:
        return ""
    try:
        return m17_identity(parser.get("M17 Network", "Callsign"))
    except configparser.Error:
        return ""


class MmdvmFollower:
    def __init__(self, log_dir: Path = MMDVM_LOG_DIR) -> None:
        self.log_dir = log_dir
        self.cursors: dict[str, tuple[int, int]] = {}

    def read_lines(
        self,
        excluded_stems: frozenset[str] = frozenset(),
        allowed_stems: frozenset[str] = STANDARD_LOG_STEMS,
        tag_stem: bool = False,
    ) -> list[str]:
        try:
            try:
                bridge_account = pwd.getpwnam("asr-bridge")
                permitted_owners = {0, bridge_account.pw_uid}
                bridge_gid: int | None = bridge_account.pw_gid
            except KeyError:
                permitted_owners = {0}
                bridge_gid = None
            directory = self.log_dir.lstat()
            # The direct DMR installer makes the shared log directory
            # root:asr-bridge 0775 so the bridge services can write it. That
            # group is already trusted for these logs; any other group or
            # world write still makes the directory unsafe to follow.
            group_write_ok = (
                bridge_gid is not None and directory.st_uid == 0 and directory.st_gid == bridge_gid
            )
            if (
                not stat.S_ISDIR(directory.st_mode)
                or stat.S_IMODE(directory.st_mode) & 0o002
                or (stat.S_IMODE(directory.st_mode) & 0o020 and not group_write_ok)
                or (os.geteuid() == 0 and directory.st_uid not in permitted_owners)
            ):
                return []
            candidates = sorted(
                (
                    path
                    for path in self.log_dir.glob("MMDVM_Bridge*.log")
                    if MMDVM_LOG_NAME_RE.fullmatch(path.name)
                    and any(log_belongs_to_stem(path.name, stem) for stem in allowed_stems)
                    and not any(log_belongs_to_stem(path.name, stem) for stem in excluded_stems)
                    and not path.is_symlink()
                    and stat.S_ISREG(path.lstat().st_mode)
                    and path.lstat().st_nlink == 1
                    and not stat.S_IMODE(path.lstat().st_mode) & 0o022
                ),
                key=lambda path: path.lstat().st_mtime_ns,
                reverse=True,
            )[:12]
        except OSError:
            return []
        output: list[str] = []
        live_paths = {str(path) for path in candidates}
        for path in reversed(candidates):
            try:
                flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(path, flags)
                details = os.fstat(descriptor)
                if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1 or stat.S_IMODE(details.st_mode) & 0o022:
                    os.close(descriptor)
                    continue
                old_inode, old_offset = self.cursors.get(str(path), (0, 0))
                changed = old_inode != int(details.st_ino) or int(details.st_size) < old_offset
                offset = max(0, int(details.st_size) - INITIAL_TAIL_BYTES) if changed or old_inode == 0 else old_offset
                with os.fdopen(descriptor, "r", encoding="utf-8", errors="replace") as handle:
                    handle.seek(offset)
                    if offset and (changed or old_inode == 0):
                        handle.readline()
                    rows = handle.readlines()
                    if tag_stem:
                        stem = re.sub(r"-\d{4}-\d{2}-\d{2}\.log$|\.log$", "", path.name)
                        output.extend(stem + "\t" + row for row in rows)
                    else:
                        output.extend(rows)
                    self.cursors[str(path)] = (int(details.st_ino), handle.tell())
            except OSError:
                continue
        for stale in set(self.cursors) - live_paths:
            self.cursors.pop(stale, None)
        return output


def parse_service_properties(text: str) -> dict[str, str]:
    return {key: value for line in text.splitlines() if "=" in line for key, value in [line.split("=", 1)]}


def service_status_invocation(unit: str) -> tuple[list[str], Any]:
    """Select native systemctl or the least-privilege container host client."""
    command = [
        "systemctl", "show", unit, "--no-pager",
        "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestampMonotonic",
    ]
    drop_privileges = None
    if CONTAINER_SERVICE_STATUS.is_file():
        command[0] = str(CONTAINER_SERVICE_STATUS)
        if os.geteuid() == 0:
            account = pwd.getpwnam("www-data")

            # subprocess credential options are safe from a worker thread;
            # preexec_fn is not safe in a multithreaded collector.
            drop_privileges = {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
    return command, drop_privileges


def parse_service_batch(text: str, units: list[str]) -> dict[str, dict[str, str]]:
    """Accept exactly one complete, identity-bound record per requested unit."""
    expected = set(units)
    rows: dict[str, dict[str, str]] = {}
    keys = {"Id", "ActiveState", "NRestarts", "ActiveEnterTimestampMonotonic"}
    for block in re.split(r"\n\s*\n", text.strip()):
        row: dict[str, str] = {}
        for line in block.splitlines():
            key, sep, value = line.partition("=")
            if not sep or key not in keys or key in row:
                raise ValueError("invalid service batch field")
            row[key] = value
        unit = row.get("Id", "")
        if (set(row) != keys or unit not in expected or unit in rows
                or not row["ActiveState"]
                or not re.fullmatch(r"[0-9]+", row["NRestarts"])
                or not re.fullmatch(r"[0-9]+", row["ActiveEnterTimestampMonotonic"])):
            raise ValueError("invalid service batch record")
        rows[unit] = row
    if set(rows) != expected:
        raise ValueError("incomplete service batch")
    return rows


def container_service_batch(units: list[str]) -> dict[str, dict[str, str]] | None:
    command, drop_privileges = service_status_invocation(units[0])
    result = subprocess.run(
        [command[0], "show-batch", *units], text=True, capture_output=True,
        timeout=3, **(drop_privileges or {}),
    )
    if result.returncode != 0:
        # A legacy broker explicitly rejects the new argument shape. Retain
        # compatibility during a mixed-version update/rollback by using the
        # original, independently authorized single-unit reads. Never retry
        # on timeout, malformed successful output, or other broker failures.
        try:
            error = json.loads(result.stderr)
        except (ValueError, TypeError):
            error = None
        if result.returncode == 1 and error == {
            "ok": False, "error": "broker control arguments are not allowed",
        }:
            return None
        raise ValueError("service batch unavailable")
    return parse_service_batch(result.stdout, units)


def services_unchecked(issues: list[str]) -> bool:
    """True when every issue is a failed read, so no fault has been proven."""
    return bool(issues) and all(issue.endswith((SERVICE_UNCHECKED, SERVICE_READ_FAILED)) for issue in issues)


def bridge_service_health(config: dict[str, Any], bridge_id: str) -> tuple[list[str], list[str]]:
    mapping = config.get("bridgeHealthServices") if isinstance(config.get("bridgeHealthServices"), dict) else {}
    configured = mapping.get(bridge_id)
    units = [str(unit).strip() for unit in configured] if isinstance(configured, list) else []
    if not units:
        # Direct ASR-managed bridges store their actual systemd unit names on
        # the bridge itself, not in the legacy bridgeHealthServices mapping.
        configured_bridges = config.get("bridges")
        if not isinstance(configured_bridges, list):
            configured_bridges = []
        bridge = next((item for item in configured_bridges
                       if isinstance(item, dict) and item.get("id") == bridge_id), {})
        if bridge.get("backendMode") == "managed":
            fields = ("gatewayService", "ysfGatewayService", "vocoderService", "mmdvmService",
                      "analogBridgeService", "emulatorService", "adminService",
                      "mqttService", "ambeService")
            units = [str(bridge[key]).strip() for key in fields if bridge.get(key)]
            # Older saves blanked the MMDVM and Analog Bridge names of a direct DMR bridge. Its four
            # units are named from one pattern, so find them from the vocoder name and watch them anyway.
            vocoder = re.fullmatch(r"asr-dmr-vocoder-([A-Za-z0-9_-]+)\.service", str(bridge.get("vocoderService") or ""))
            if vocoder:
                for key, label in (("mmdvmService", "mmdvm"), ("analogBridgeService", "analog")):
                    if not bridge.get(key):
                        units.append(f"asr-dmr-{label}-{vocoder.group(1)}.service")
    units = list(dict.fromkeys(unit for unit in units if UNIT_RE.fullmatch(unit)))[:8]
    issues = []
    active_epochs: dict[str, int] = {}
    batch = None
    if len(units) > 1 and CONTAINER_SERVICE_STATUS.is_file():
        try:
            batch = container_service_batch(units)
        except (KeyError, OSError, ValueError, subprocess.TimeoutExpired):
            return units, [unit + SERVICE_UNCHECKED for unit in units]
    for unit in units:
        if batch is not None:
            details = batch[unit]
            returncode = 0
        else:
            try:
                command, drop_privileges = service_status_invocation(unit)
                result = subprocess.run(
                    command, text=True, capture_output=True, timeout=3,
                    **(drop_privileges or {}),
                )
            except (KeyError, OSError, subprocess.TimeoutExpired):
                issues.append(unit + SERVICE_UNCHECKED)
                continue
            details = parse_service_properties(result.stdout)
            returncode = result.returncode
        if returncode != 0 or not details.get("ActiveState"):
            issues.append(unit + SERVICE_READ_FAILED)
            continue
        if details["ActiveState"] != "active":
            issues.append(unit + " is not active.")
            continue
        try:
            restarts = int(details.get("NRestarts", "0") or 0)
            epoch = int(details.get("ActiveEnterTimestampMonotonic", "0") or 0)
        except ValueError:
            issues.append(unit + " returned invalid service status.")
            continue
        if restarts > 0:
            issues.append(unit + " restarted unexpectedly; repair the full bridge chain.")
        active_epochs[unit] = epoch
    valid_epochs = [epoch for epoch in active_epochs.values() if epoch > 0]
    # A partial chain restart is actionable while it is fresh. Persistent
    # start-time skew is normal after maintenance and must not leave a healthy
    # bridge OFFLINE indefinitely.
    newest_epoch = max(valid_epochs, default=0)
    recent_restart_cutoff = int(time.monotonic() * 1_000_000) - 300_000_000
    if (not issues and len(valid_epochs) > 1
            and newest_epoch >= recent_restart_cutoff
            and newest_epoch - min(valid_epochs) > 30_000_000):
        newest = max(active_epochs, key=active_epochs.get)
        issues.append(newest + " restarted without its companion bridge services; repair the full bridge chain.")
    return units, issues


def bridge_autopatch_active(node: str) -> bool | None:
    """Return confirmed bridge autopatch state; command failure is unknown."""
    if not NODE_RE.fullmatch(node):
        return None
    try:
        result = subprocess.run(
            ["/usr/sbin/asterisk", "-rx", f"rpt show variables {node}"],
            cwd="/", text=True, capture_output=True, timeout=3, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    match = re.search(r"(?im)^\s*RPT_AUTOPATCHUP\s*=\s*([01])\s*$", result.stdout)
    return match.group(1) == "1" if match else None


def confirmed_legacy_m17_state(bridge: dict[str, Any], now: int,
                               ini_path: Path = M17_BRIDGE_INI_PATH,
                               report_path: Path = Path("/var/log/m17/mrefd.json"),
                               report_uid: int | None = None) -> dict[str, Any]:
    """Confirm the fixed local reflector link using its own current client list.

    This is deliberately limited to the existing display-only USRP2M17
    integration. Managed connectors must use their own runtime state.
    """
    if (bridge.get("backendMode") != "display_only" or
            bridge.get("activityLogDirectory") != "/var/log/m17" or
            bridge.get("activityLogStem") != "USRP2M17"):
        return {}
    parser = read_trusted_ini(ini_path)
    if parser is None:
        return {}
    try:
        section = parser["M17 Network"]
        identity = m17_identity(section["Callsign"])
        if section["Address"].strip() != "127.0.0.1":
            return {}
        target, module = section["Name"].strip().upper().rsplit(None, 1)
        if not identity or not re.fullmatch(r"M17-[A-Z0-9]{3}", target) or not re.fullmatch(r"[A-Z]", module):
            return {}
        if report_uid is None:
            report_uid = pwd.getpwnam("m17").pw_uid
        fd = os.open(report_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != report_uid
                    or st.st_mode & 0o022 or st.st_size > MAX_JSON_BYTES
                    or not -1 <= now - st.st_mtime <= 30):
                return {}
            raw = handle.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            return {}
        data = json.loads(raw)
    except (OSError, KeyError, ValueError, TypeError, configparser.Error):
        return {}
    if not isinstance(data, dict) or data.get("Callsign") != target or not isinstance(data.get("Clients"), list):
        return {}
    matches = [row for row in data["Clients"] if isinstance(row, dict)
               and m17_identity(row.get("Callsign")) == identity]
    if len(matches) != 1:
        return {}
    client = matches[0]
    if (client.get("Module") != module or client.get("Protocol") != "M17"
            or client.get("IP") != "127.0.0.1" or client.get("ListenOnly") is not False):
        return {}
    return {"online": True, "linked": True, "reflector": target, "module": module}


def managed_m17_bridge(bridge: dict[str, Any]) -> bool:
    return str(bridge.get("mode", "")).lower() == "m17" and bridge.get("backendMode") == "managed"


def managed_m17_activity(bridge: dict[str, Any], state: dict[str, Any], now: int,
                         runtime_dir: Path = Path("/run/allscan-reimagined-m17"),
                         *, expected_uid: int = 0) -> None:
    """Project native connector ingress, not legacy reflector logs or TX guesses.

    The connected peer supplies a claimed source callsign; this is transport
    evidence, not cryptographic station authentication.
    """
    state.update(role="idle", current_user="", active_start_epoch=0,
                 network_relay=False, relay_user="", source_slot=0)
    bridge_id = str(bridge.get("id", ""))
    if not BRIDGE_ID_RE.fullmatch(bridge_id):
        return
    try:
        directory = runtime_dir.lstat()
    except OSError:
        return
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != expected_uid
            or directory.st_mode & 0o022):
        return
    data = _safe_json(runtime_dir / (bridge_id + ".state.json"), required_uid=expected_uid)
    if not data or type(data.get("schema")) is not int or data["schema"] != 1 or data.get("bridgeId") != bridge_id:
        return

    def timestamp(value: object) -> float:
        if type(value) not in (int, float) or not math.isfinite(value):
            return 0.0
        return float(value)

    updated = timestamp(data.get("updatedEpoch"))
    if not 0 < updated <= now + 1 or now - updated > 5:
        return

    def call(value: object) -> str:
        if not isinstance(value, str):
            return ""
        raw = m17_identity(value)
        # Do not hide a distinct station using the same base callsign.
        if raw == m17_bridge_identity(bridge):
            return ""
        normalized = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", raw)
        return normalized if re.fullmatch(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}", normalized) else ""

    # recentTalkers contains only completed inbound streams from AudioBridgeCore.
    # Retain exact connector intervals, including an end in the same second.
    events = data.get("recentTalkers")
    valid = []
    if isinstance(events, list):
        for event in events[:5]:
            if not isinstance(event, dict):
                continue
            identity = call(event.get("callsign"))
            start, end = event.get("startEpoch"), event.get("eventEpoch")
            stream = event.get("sourceId")
            duration = event.get("duration")
            if (not identity or type(start) is not int or type(end) is not int
                    or not 0 < start <= end <= now or now-end > BRIDGE_RECENT_MAX_AGE_SECONDS
                    or type(stream) is not int or not 0 < stream <= 65535
                    or type(duration) is not int or duration < 0
                    or abs(duration - (end-start)) > 1):
                continue
            valid.append((end, start, identity, duration))
    for end, start, identity, duration in sorted(valid):
        # Do not let replay of an older five-event window regress Last Talker.
        previous = (state.get("last_user"), state.get("last_source_user"),
                    state.get("last_source_epoch", 0))
        newer_recent = next((row for row in state.get("recent_users", [])
                             if row.get("callsign") == identity and row.get("last_tx_epoch", 0) > end), None)
        record_transmission(state, identity, start, end, now, duration, "incoming", "m17")
        if newer_recent is not None:
            state["recent_users"] = [newer_recent if row.get("callsign") == identity else row
                                     for row in state["recent_users"]]
        if end < previous[2]:
            state.update(last_user=previous[0], last_source_user=previous[1],
                         last_source_epoch=previous[2])
    state["recent_users"].sort(key=lambda row: row["last_tx_epoch"], reverse=True)

    if (data.get("digitalLinked") is not True or data.get("allstarLinked") is not True
            or data.get("audioReady") is not True or data.get("linkState") != "linked"):
        return
    if data.get("outboundActive") is True:
        state.update(role="relay", active_start_epoch=int(timestamp(data.get("outboundStartEpoch"))),
                     activity_epoch=now)
        return
    if data.get("outboundActive") is not False:
        return
    identity = call(data.get("talker"))
    start = timestamp(data.get("inboundStartEpoch"))
    seen = timestamp(data.get("talkerEpoch"))
    stream = data.get("streamId")
    if (identity and type(stream) is int and 0 < stream <= 65535
            and 0 < start <= seen <= now + 1 and now-seen <= 3
            and now-start <= ACTIVE_STATE_MAX_AGE_SECONDS):
        state.update(role="source", current_user=identity, active_start_epoch=int(start),
                     activity_epoch=int(seen), observed=True)


def dstar_stick_issue(bridge: dict[str, Any], now: int) -> str:
    """The USB AMBE stick server's own plain-language status, when not ready."""
    path = str(bridge.get("ambeStatusPath", ""))
    if not re.fullmatch(r"/run/asr-ambe-[a-z0-9][a-z0-9_-]{0,31}/status\.json", path):
        return ""
    data = _safe_json(Path(path), 16384)
    if not isinstance(data, dict) or data.get("schema") != 1:
        return ""
    updated = data.get("updatedAt")
    if not isinstance(updated, (int, float)) or updated > now + 10:
        return ""
    state, message = data.get("state"), data.get("message")
    if state == "ready" or not isinstance(message, str):
        return ""
    if state == "starting" and now - updated <= 30:
        return ""
    return clean_caller(message, 200)


def dstar_roster_clients(bridge: dict[str, Any], module: str, own_call: str, now: int) -> list[str] | None:
    """Stations the reflector reports linked to our module, excluding this gateway.

    None means unknown (no roster configured, unreadable or stale), never empty.
    """
    path_text = str(bridge.get("dstarRosterFile", ""))
    if not DSTAR_ROSTER_PATH_RE.fullmatch(path_text) or ".." in path_text:
        return None
    path = Path(path_text)
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 262144 or info.st_mode & 0o002
                or info.st_mtime > now + 300 or now - info.st_mtime > DSTAR_ROSTER_MAX_AGE_SECONDS):
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = DSTAR_ROSTER_NODES_RE.search(text)
    if not section or not module:
        return None
    own = " ".join(own_call.upper().split())
    clients: set[str] = set()
    for block in DSTAR_ROSTER_NODE_RE.findall(section.group(1)):
        fields = {k.lower(): " ".join(v.split()) for k, v in re.findall(r"<([A-Za-z]+)>([^<]*)</\1>", block)}
        call = fields.get("callsign", "").upper()
        if (fields.get("linkedmodule", "").upper() == module and call and call != own
                and re.fullmatch(r"[A-Z0-9][A-Z0-9 /-]{1,19}", call)):
            # A D-Star client is its callsign; the trailing letter is its module suffix.
            head, _, tail = call.rpartition(" ")
            clients.add(head.rstrip() if head.strip() and len(tail) == 1 and tail.isalpha() else call)
    return sorted(clients)


def dstar_log_evidence(bridge: dict[str, Any], cursor: dict[str, Any], now: int) -> dict[str, Any]:
    """Read DStarGateway's Links.log link and new recent Headers.log caller rows."""
    evidence: dict[str, Any] = {"linked": None, "reflector": "", "module": "", "link_protocol": "", "headers": [],
                                "clients": None}
    directory = str(bridge.get("dstarLogDirectory", ""))
    if not DSTAR_LOG_DIR_RE.fullmatch(directory):
        return evidence
    try:
        text = Path(directory, "Links.log").read_text(encoding="utf-8", errors="replace")[:8192]
        links = [m for row in text.splitlines() if (m := DSTAR_LINK_RE.fullmatch(row.strip()))]
        if links:
            protocol, reflector, module = links[-1].groups()
            link_time = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})", [r.strip() for r in text.splitlines() if DSTAR_LINK_RE.fullmatch(r.strip())][-1])
            evidence["link_epoch"] = match_epoch(link_time, 0) if link_time else 0
            evidence.update({"linked": True, "reflector": reflector.upper(), "module": module.upper(),
                             "link_protocol": DSTAR_PROTOCOL_LABELS[protocol.lower()]})
            rptr = DSTAR_RPTR_RE.search(links[-1].string)
            evidence["clients"] = dstar_roster_clients(bridge, module.upper(), rptr.group(1) if rptr else "", now)
        else:
            evidence["linked"] = False
    except OSError:
        pass
    headers = Path(directory, "Headers.log")
    try:
        st = headers.lstat()
        if stat.S_ISREG(st.st_mode):
            inode, offset = cursor.get("dstar_headers") or (0, 0)
            if inode != st.st_ino or offset > st.st_size:
                offset = max(0, st.st_size - 16384)
            with headers.open(encoding="utf-8", errors="replace") as handle:
                handle.seek(offset)
                if offset and inode != st.st_ino:
                    handle.readline()
                rows = handle.readlines()[-200:]
                cursor["dstar_headers"] = [st.st_ino, handle.tell()]
            for row in rows:
                text = row.rstrip("\r\n")
                match = DSTAR_SOURCE_RE.fullmatch(text)
                if match and len(text) <= 512 and now - match_epoch(match, 0) <= ACTIVE_STATE_MAX_AGE_SECONDS:
                    evidence["headers"].append(text)
    except OSError:
        pass
    return evidence


def clean_host_dstar_evidence(value: object, now: int) -> dict[str, Any] | None:
    """Accept only the canonical fields a host D-Star snapshot may carry."""
    if not isinstance(value, dict):
        return None
    linked, reflector, module = value.get("linked"), value.get("reflector"), value.get("module")
    protocol, issues, headers = value.get("link_protocol"), value.get("issues"), value.get("headers")
    ends = value.get("ends", [])
    if (linked not in (True, False, None)
            or not isinstance(reflector, str) or not re.fullmatch(r"(?:[A-Z0-9]{3,7})?", reflector)
            or not isinstance(module, str) or not re.fullmatch(r"[A-Z]?", module)
            or protocol not in ("", *DSTAR_PROTOCOL_LABELS.values())
            or not isinstance(issues, list) or len(issues) > 2
            or not isinstance(headers, list) or len(headers) > HOST_DMR_ACTIVITY_LIMIT
            or not isinstance(ends, list) or len(ends) > HOST_DMR_ACTIVITY_LIMIT):
        return None
    end_rows = [row for row in ends if isinstance(row, str) and len(row) <= 512
                and (m := DSTAR_END_RE.fullmatch(row)) and now - match_epoch(m, 0) <= ACTIVE_STATE_MAX_AGE_SECONDS]
    link_epoch = value.get("link_epoch", 0)
    if type(link_epoch) is not int or not 0 <= link_epoch <= now + 2:
        link_epoch = 0
    clients = value.get("clients")
    if clients is not None:
        if (not isinstance(clients, list) or len(clients) > 100
                or any(not isinstance(c, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9 /-]{1,19}", c) for c in clients)):
            return None
        clients = sorted(set(clients))
    rows = []
    for row in headers:
        match = DSTAR_SOURCE_RE.fullmatch(row) if isinstance(row, str) and len(row) <= 512 else None
        if match and now - match_epoch(match, 0) <= ACTIVE_STATE_MAX_AGE_SECONDS:
            rows.append(row)
    return {"linked": linked, "reflector": reflector, "module": module, "link_protocol": protocol,
            "issues": [clean_caller(issue, 200) for issue in issues if isinstance(issue, str) and clean_caller(issue, 200)],
            "headers": rows, "ends": end_rows, "link_epoch": link_epoch, "clients": clients}


def dstar_card_state(bridge: dict[str, Any], state: dict[str, Any], now: int,
                     local_identities: frozenset[str] = frozenset(),
                     host: dict[str, Any] | None = None) -> list[str]:
    """Apply D-Star link, caller and stick evidence; return health issues.

    A Docker web container cannot read the host's gateway logs or stick
    status, so the host publisher's sanitized snapshot is used there.
    """
    if host is None:
        evidence = dstar_log_evidence(bridge, state, now)
        rows = evidence["headers"]
        issue = dstar_stick_issue(bridge, now)
        issues = [issue] if issue else []
    else:
        evidence = host
        seen = set(state.get("dstar_host_seen") or [])
        merged = list(host["headers"]) + list(host.get("ends", []))
        rows = [row for row in merged if row not in seen]
        state["dstar_host_seen"] = merged
        rows.sort(key=lambda row: match_epoch(
            DSTAR_SOURCE_RE.fullmatch(row) or DSTAR_END_RE.fullmatch(row), 0))
        issues = list(host["issues"])
    state.update({key: evidence[key] for key in ("linked", "reflector", "module", "link_protocol")})
    if evidence.get("linked") and isinstance(evidence.get("clients"), list):
        reconcile_client_snapshot(state, evidence["clients"], now, "xlx")
    elif state.get("client_snapshot_source") == "xlx":
        # Roster lost (unlinked, stale or unreadable): unknown, not "all left".
        state["client_snapshot"] = None
    # The gateway logs only its own link to the reflector, never other clients.
    link_epoch = int(evidence.get("link_epoch", 0) or 0)
    if evidence.get("linked") and link_epoch > 0 and now - link_epoch <= BRIDGE_RECENT_MAX_AGE_SECONDS:
        name = f"{evidence['reflector']} {evidence['module']}".strip()
        events = [e for e in state.get("client_events", []) if isinstance(e, dict)]
        if not any(e.get("callsign") == name and e.get("epoch") == link_epoch for e in events):
            events.append({"callsign": name, "event": "connect", "epoch": link_epoch})
            events.sort(key=lambda e: int(e.get("epoch", 0) or 0), reverse=True)
            state["client_events"] = events[:100]
    for row in rows:
        apply_activity_line(state, row, "dstar", now, local_identities, dstar_end=host is not None)
    return issues


def confirmed_m17_state(bridge: dict[str, Any], now: int, runtime_dir: Path = Path("/run/allscan-reimagined-m17")) -> dict[str, Any]:
    """Use fresh authoritative M17 runtime evidence, never infer from systemd."""
    bridge_id = str(bridge.get("id", ""))
    if not BRIDGE_ID_RE.fullmatch(bridge_id):
        return {}
    path = runtime_dir / (bridge_id + ".state.json")
    try:
        if path.stat().st_size > MAX_JSON_BYTES:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    if not isinstance(data, dict) or data.get("bridgeId") != bridge_id:
        return {}
    updated = data.get("updatedEpoch")
    if not isinstance(updated, (int, float)) or updated > now + 10 or now - updated > 30:
        return {}
    if data.get("digitalLinked") is True and data.get("linkState") == "linked":
        return {"online": True, "linked": True,
                "reflector": (data.get("confirmedTarget") or {}).get("reflector", ""),
                "module": (data.get("confirmedTarget") or {}).get("module", "")}
    if data.get("digitalLinked") is False and data.get("linkState") in ("disconnected", "offline"):
        return {"online": False, "linked": False}
    return {}


def public_entry(bridge: dict[str, Any], state: dict[str, Any], units: list[str] | None = None, service_issues: list[str] | None = None) -> dict[str, Any]:
    role = str(state.get("role", "idle"))
    caller = clean_caller(str(state.get("current_user", "")), 120) if role == "source" else ""
    mode = str(bridge.get("mode", "")).lower()
    if mode in ("dmr", "nxdn", "p25"):
        # Resolve the presentation copy, not the underlying event record.
        state = copy.deepcopy(state)
        caller = resolve_digital_identity(mode, caller)
        for key in ("last_user", "last_source_user"):
            state[key] = resolve_digital_identity(mode, str(state.get(key) or ""))
        for key in ("tx_events", "recent_users"):
            for row in state.get(key, []):
                if isinstance(row, dict) and row.get("callsign") and row.get("direction", "incoming") == "incoming":
                    row["callsign"] = resolve_digital_identity(mode, str(row["callsign"]))
    if mode == "m17":
        caller = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", caller)
        for key in ("last_user", "last_source_user"):
            state[key] = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", str(state.get(key) or ""))
        for row in state.get("tx_events", []):
            if isinstance(row, dict) and row.get("callsign"):
                row["callsign"] = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", str(row["callsign"]))
        for row in state.get("recent_users", []):
            if isinstance(row, dict) and row.get("callsign"):
                row["callsign"] = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", str(row["callsign"]))
    online = state.get("online")
    linked = state.get("linked")
    units = units or []
    service_issues = list(service_issues or [])
    if state.get("invalid_autopatch") is True:
        service_issues.append("Bridge autopatch state is invalid; transport TX is suppressed.")
    warning = service_issues[0] if service_issues else ""
    # Only a proven fault is OFFLINE with a Repair button. Services that merely
    # could not be read get a warning: repairing a healthy bridge would drop it.
    unchecked_only = services_unchecked(service_issues)
    health_severity = ("warning" if unchecked_only else "offline") if service_issues else None
    health_issues: list[str] = service_issues
    return {
        "active": role != "idle",
        "role": role,
        "state": "TX ACTIVE" if role == "source" else ("RELAY" if role == "relay" else "Idle"),
        "node": str(bridge.get("node", "")),
        "title": clean_caller(str(bridge.get("title", "Bridge")), 80) or "Bridge",
        "active_start_epoch": int(state.get("active_start_epoch", 0) or 0) if role != "idle" else 0,
        "activity_epoch": int(state.get("activity_epoch", 0) or 0),
        "last_time_epoch": int(state.get("activity_epoch", 0) or 0),
        "current_user": caller,
        "caller": caller,
        "last_user": clean_caller(str(state.get("last_user", "")), 120) or "-",
        "last_source_user": clean_caller(str(state.get("last_source_user", "")), 120),
        "last_source_epoch": int(state.get("last_source_epoch", 0) or 0),
        "warning": warning,
        "health_severity": health_severity,
        "health_issues": health_issues,
        "repair_available": bool(units) and not unchecked_only,
        "online": online,
        "linked": linked,
        "node_linked": state.get("link_seen") if isinstance(state.get("link_seen"), bool) else None,
        "reflector": clean_caller(str(state.get("reflector", "")), 8).upper(),
        "module": clean_caller(str(state.get("module", "")), 1).upper(),
        "link_protocol": clean_caller(str(state.get("link_protocol", "")), 20),
        "recent_users": list(state.get("recent_users", [])),
        "tx_events": list(state.get("tx_events", [])),
        "client_events": list(state.get("client_events", [])),
        "client_snapshot_version": int(state.get("client_snapshot_version", 0) or 0),
        "client_snapshot_source": state.get("client_snapshot_source", ""),
        # Internal restart baseline. The public API sanitizer intentionally
        # omits this field while the root-owned collector can restore it.
        "client_snapshot": list(state.get("client_snapshot", []))
        if isinstance(state.get("client_snapshot"), list) else None,
        "linked_clients": list(state.get("linked_clients", [])),
    }


def beacon_epoch(value: object) -> int:
    """Convert vendor UTC timestamps (including nanoseconds), not local time."""
    if not isinstance(value, str) or not value.endswith("Z"):
        return 0
    try:
        return max(0, int(datetime.fromisoformat(value[:-1] + "+00:00").timestamp()))
    except (ValueError, OverflowError, OSError):
        return 0


def configured_beacon_bridge(config: dict[str, Any]) -> dict[str, Any] | None:
    """The vendor runtime exposes one local room/transport per host."""
    rows = config.get("bridges")
    if not isinstance(rows, list):
        return None
    cards = [r for r in rows if isinstance(r, dict)]
    candidates = [r for r in cards if str(r.get("mode", "")).lower() == "beacon"]
    if len(candidates) != 1:
        return None
    card = candidates[0]
    node, bridge_id = str(card.get("node", "")), str(card.get("id", ""))
    if (card.get("cardType", "standard") != "standard"
            or not NODE_RE.fullmatch(node) or node == str(config.get("node", ""))
            or not BRIDGE_ID_RE.fullmatch(bridge_id)
            or any(r is not card and (str(r.get("id", "")) == bridge_id
                                     or str(r.get("node", "")) == node) for r in cards)):
        return None
    return card


def beacon_event_rows(path: Path = BEACON_EVENTS_PATH) -> list[dict[str, Any]]:
    """Bounded root-owned event tail; reuse unchanged files between polls."""
    rows = []
    for source in (path.with_name(path.name + ".1"), path):
        try:
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_nlink != 1
                    or st.st_mode & 0o022):
                continue
            token = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
            cached = _beacon_event_cache.get(str(source))
            if cached and cached[0] == token:
                rows.extend(cached[1])
                continue
            offset = max(0, st.st_size - BEACON_EVENT_TAIL_BYTES)
            os.lseek(fd, offset, os.SEEK_SET)
            raw = os.read(fd, BEACON_EVENT_TAIL_BYTES)
            lines = raw.splitlines()
            if offset:
                lines = lines[1:]
            events = []
            for line in lines:
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict):
                    events.append(event)
            _beacon_event_cache[str(source)] = (token, events)
            rows.extend(events)
        except OSError:
            continue
        finally:
            os.close(fd)
    return rows


def beacon_recent_activity(state: dict[str, Any], events: list[dict[str, Any]],
                           session_epoch: int, now: int) -> None:
    """Only actual incoming overs and real participant edges, not reconnect snapshots.

    Vendor event records do not carry room IDs; constrain replay to the current
    connection so an unrelated previous room cannot contaminate the card.
    """
    if not session_epoch:
        return
    seen = set()
    clients = []
    for row in sorted(events, key=lambda r: str(r.get("t", ""))):
        if type(row.get("schema")) is not int or row["schema"] != 1:
            continue
        stamp = beacon_epoch(row.get("t"))
        if not max(session_epoch, now - BRIDGE_RECENT_MAX_AGE_SECONDS) <= stamp <= now:
            continue
        kind = row.get("type")
        if kind == "keyup" and row.get("direction") == "beacon_to_link":
            duration = row.get("duration_seconds")
            start = beacon_epoch(row.get("started_at"))
            if type(duration) not in (int, float) or not math.isfinite(duration) or not 0 < duration <= 86400 or not session_epoch <= start <= stamp:
                continue
            call = row.get("talker")
            call = call.upper() if isinstance(call, str) and re.fullmatch(r"[A-Za-z0-9/ -]{1,32}", call) and re.search(r"[A-Za-z]", call) else ""
            record_transmission(state, call, start, stamp, now, duration, "incoming", "BEACON")
            continue
        if kind not in ("participant_joined", "participant_left") or row.get("participant_type") != "user":
            continue
        call = row.get("callsign")
        if not isinstance(call, str) or not re.fullmatch(r"[A-Za-z0-9/ -]{1,32}", call) or not re.search(r"[A-Za-z]", call):
            continue
        if kind == "participant_joined":
            joined = beacon_epoch(row.get("joined_at"))
            # Initial room enumeration uses null joined_at, not a live join.
            if not session_epoch <= joined <= stamp or stamp - joined > 2:
                continue
        else:
            # Bulk teardown emits synthetic departures with a reason, no duration.
            duration = row.get("connected_seconds")
            if row.get("reason") or type(duration) not in (int, float) or not math.isfinite(duration) or duration < 0:
                continue
        event = "connect" if kind == "participant_joined" else "disconnect"
        token = (call.upper(), event, stamp)
        if token in seen:
            continue
        seen.add(token)
        clients.append({"callsign": token[0], "event": event, "epoch": stamp})
    state["client_events"] = sorted(clients, key=lambda r: r["epoch"], reverse=True)[:100]


def beacon_status_entry(bridge: dict[str, Any], local_node: str, now: int,
                        transport: bool | None, payload: dict[str, Any] | None,
                        events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Translate schema 1 into a bounded ASR status entry without exposing raw data."""
    def obj(value: object) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def identity(value: object) -> str:
        return clean_caller(value, 32).upper() if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9/ -]{1,32}", value) and re.search(r"[A-Za-z]", value) else ""

    def fresh(value: object, age: int = BEACON_HEARTBEAT_MAX_AGE) -> bool:
        stamp = beacon_epoch(value)
        return stamp > 0 and -2 <= now - stamp <= age

    state = initial_activity_state()
    data = obj(payload)
    runtime = obj(data.get("runtime"))
    remote = obj(data.get("bridge"))
    known = (type(data.get("schema")) is int and data["schema"] == 1
             and fresh(data.get("heartbeat"))
             and runtime.get("name") == "beacon-link"
             and remote.get("kind") == "allstar"
             and str(remote.get("target", "")) == local_node)
    running = runtime.get("running") is True if known else None
    linked = remote.get("connected") if known and running and isinstance(remote.get("connected"), bool) else False if known and not running else None
    online = False if not known or running is False or linked is False or transport is False else True if linked is True and transport is True else None
    state.update({"online": online, "linked": linked, "link_protocol": "Beacon"})
    tx = obj(data.get("transmission"))
    if online is True and tx.get("active") is True:
        direction = tx.get("direction")
        started = beacon_epoch(obj(tx.get("current")).get("started_at") or tx.get("started_at"))
        if direction in ("beacon_to_link", "link_to_beacon") and (not started or 0 <= now - started <= ACTIVE_STATE_MAX_AGE_SECONDS):
            source = direction == "beacon_to_link"
            state.update({"role": "source" if source else "relay",
                          "current_user": identity(tx.get("talker")) if source else "",
                          "active_start_epoch": started, "activity_epoch": started})
    if known and running:
        talkers = data.get("talkers")
        candidates = []
        for row in talkers if isinstance(talkers, list) else []:
            row = obj(row)
            call = identity(row.get("talker"))
            stamp = beacon_epoch(row.get("last_at"))
            if row.get("direction") == "beacon_to_link" and call and fresh(row.get("last_at"), BRIDGE_RECENT_MAX_AGE_SECONDS):
                candidates.append((stamp, call))
        if candidates:
            stamp, call = max(candidates)
            state.update({"last_user": call, "last_source_user": call, "last_source_epoch": stamp})
    if known and running and linked is True:
        beacon_recent_activity(state, events or [], beacon_epoch(remote.get("connected_at")), now)
    entry = public_entry(bridge, state)
    participants = obj(data.get("participants"))
    roster = []
    seen_calls = set()
    authoritative = known and running is True and linked is True and participants.get("authoritative") is True and fresh(participants.get("checked_at"), BEACON_ROSTER_MAX_AGE_SECONDS)
    rows = participants.get("list")
    if authoritative and isinstance(rows, list):
        for row in rows:
            row = obj(row)
            call = identity(row.get("callsign"))
            if row.get("type") != "user" or row.get("this_bridge") is True or not call:
                continue
            if call in seen_calls:
                continue
            seen_calls.add(call)
            joined = beacon_epoch(row.get("joined_at"))
            roster.append({"callsign": call, "joined_epoch": joined if 0 < joined <= now else None})
    else:
        authoritative = False
    # Beacon labels directions from the room perspective: in is AllStar
    # toward Beacon; out is Beacon toward AllStar (ASR inbound).
    audio = obj(data.get("audio"))
    def amplitude(value: object) -> float | None:
        if type(value) not in (int, float) or not math.isfinite(value):
            return None
        return 10 ** (max(-120.0, min(0.0, float(value))) / 20.0)
    meter = {}
    if online is True:
        for vendor, asr in (("out", "inbound"), ("in", "outbound")):
            side = obj(audio.get(vendor))
            for metric, field in (("peak", "peak_dbfs"), ("rms", "level_dbfs")):
                level = amplitude(side.get(field))
                if level is not None:
                    meter[asr + metric] = level
    def gain(side: str) -> float | None:
        value = obj(audio.get(side)).get("gain_db")
        return float(value) if known and running and type(value) in (int, float) and math.isfinite(value) and -20 <= value <= 12 else None
    entry.update({"beacon_control_ready": known and running is True,
                  "beacon_held": remote.get("held") is True if known and running else None,
                  "beacon_moderation": obj(data.get("moderation")).get("available") if known and running else None,
                  "beacon_gain_in": gain("out"), "beacon_gain_out": gain("in"),
                  "audio_meter": meter or None,
                  "transport_linked": transport, "runtime_running": running,
                  "room_name": clean_caller(obj(remote.get("room")).get("name"), 80) if known else "",
                  "roster_authoritative": authoritative,
                  "participant_count": len(roster) if authoritative else None,
                  "beacon_participants": roster})
    return entry


def standard_live_payload(
    config: dict[str, Any],
    states: dict[str, dict[str, Any]],
    lines: list[str],
    now: int,
    cache_dir: Path = ASTAPI_CACHE_DIR,
    tagged_lines: list[str] | None = None,
    external_lines: list[str] | None = None,
    m17_lines: list[str] | None = None,
    m17_journal_lines: list[str] | None = None,
    client_snapshots: dict[str, list[str]] | None = None,
    dmr_session_activity: dict[str, Any] | None = None,
    health_snapshot: dict[str, Any] | None = None,
    client_snapshot_source: str = "native",
    dstar_host: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    bridges = configured_standard_bridges(config)
    # Every configured card needs an Idle/health entry, even when multiple
    # cards share a protocol and generic MMDVM logs cannot identify a card.
    visible = {str(bridge["id"]): bridge for bridge in all_configured_standard_bridges(config)}
    managed_logs = managed_log_bridges(config)
    unambiguous_ids = {str(bridge["id"]) for bridge in bridges.values()}
    unambiguous_ids |= {str(bridge["id"]) for bridge, _mode in managed_logs.values()}
    # ASTAPI identifies each transport by node, independently of protocol.
    # A shared node cannot safely attribute a keyed event to one card.
    node_counts: dict[str, int] = {}
    for bridge in visible.values():
        node = str(bridge["node"])
        node_counts[node] = node_counts.get(node, 0) + 1
    bridge_nodes = {str(bridge["node"]) for bridge in visible.values()}
    zello_cards = zello_link_bridges(config)
    bridge_nodes |= {str(bridge["node"]) for bridge in zello_cards}
    astapi = astapi_bridge_evidence(
        str(config.get("node", "")), bridge_nodes, now, cache_dir
    )
    keys = astapi["keyed"]
    connected = astapi["connected"]
    relay_identity = str(astapi.get("caller", ""))
    local_call = clean_caller(str(config.get("callsign", "")), 20).upper()
    local_identities = frozenset(value for value in (local_call, f"{local_call}-RPT" if local_call else "") if value)
    for line in lines:
        for mode in ("dmr", "ysf"):
            bridge = bridges.get(mode)
            if bridge is not None and str(bridge.get("backendMode", "")) == "managed":
                continue
            if bridge is None:
                continue
            apply_activity_line(
                states.setdefault(str(bridge["id"]), initial_activity_state()),
                line,
                mode,
                now,
                local_identities,
                relay_identity,
            )
    for tagged in tagged_lines or []:
        stem, sep, message = tagged.partition("\t")
        if not sep:
            continue
        # The managed per-card log stem is unambiguous; never route a
        # similarly formatted message from another bridge to this card.
        owner = managed_logs.get(stem)
        if owner is not None:
            bridge, mode = owner
            apply_activity_line(
                states.setdefault(str(bridge["id"]), initial_activity_state()),
                message, mode, now, local_identities, relay_identity,
            )
    for tagged in external_lines or []:
        bridge_id, sep, message = tagged.partition("\t")
        bridge = visible.get(bridge_id)
        if sep and bridge is not None:
            mode = str(bridge.get("mode", "")).lower()
            if mode in ("dmr", "ysf", "p25", "nxdn", "dstar"):
                apply_activity_line(
                    states.setdefault(bridge_id, initial_activity_state()),
                    message, mode, now, local_identities, relay_identity,
                )
    for tagged in m17_lines or []:
        bridge_id, sep, message = tagged.partition("\t")
        if (sep and bridge_id in visible and str(visible[bridge_id].get("mode", "")).lower() == "m17"
                and not managed_m17_bridge(visible[bridge_id])):
            apply_m17_activity(states.setdefault(bridge_id, initial_activity_state()), message, now, local_call,
                               m17_bridge_identity(visible[bridge_id]))
    for tagged in m17_journal_lines or []:
        bridge_id, sep, message = tagged.partition("\t")
        if (sep and bridge_id in visible and str(visible[bridge_id].get("mode", "")).lower() == "m17"
                and not managed_m17_bridge(visible[bridge_id])):
            apply_m17_journal(states.setdefault(bridge_id, initial_activity_state()), message, now, local_call,
                              m17_bridge_identity(visible[bridge_id]))
    health_cache = states.setdefault("__service_health__", {})
    for bridge_id, bridge in visible.items():
        if bridge_id not in unambiguous_ids and str(bridge.get("mode", "")).lower() != "m17":
            # Do not retain or invent activity for an ambiguously routed card.
            previous = states.get(bridge_id) if isinstance(states.get(bridge_id), dict) else {}
            states[bridge_id] = initial_activity_state()
            states[bridge_id]["client_snapshot"] = (
                previous.get("client_snapshot") if isinstance(previous.get("client_snapshot"), list) else None
            )
            states[bridge_id]["client_snapshot_version"] = int(previous.get("client_snapshot_version", 0) or 0)
            states[bridge_id]["client_snapshot_source"] = previous.get("client_snapshot_source", "")
            states[bridge_id]["client_events"] = (
                previous.get("client_events") if isinstance(previous.get("client_events"), list) else []
            )
        state = states.setdefault(bridge_id, initial_activity_state())
        if str(bridge.get("mode", "")).lower() == "m17" and local_call and not m17_bridge_identity(bridge):
            def is_bridge_identity(value: object) -> bool:
                identity = str(value or "").upper().replace(" ", "-")
                return identity == local_call or identity.startswith(local_call + "-")
            for key in ("last_user", "last_source_user", "current_user"):
                if is_bridge_identity(state.get(key)):
                    state[key] = ""
            state["tx_events"] = [event for event in state.get("tx_events", [])
                                  if isinstance(event, dict) and not is_bridge_identity(event.get("callsign"))]
            state["recent_users"] = [row for row in state.get("recent_users", [])
                                     if isinstance(row, dict) and not is_bridge_identity(row.get("callsign"))]
            if state.get("role") == "source" and not state.get("current_user"):
                state["role"] = "idle"
                state["active_start_epoch"] = 0
        mode = str(bridge.get("mode", "")).lower()
        # The TGIF session journal describes the TGIF talkgroup only; other
        # DMR networks keep their own gateway roster (#123).
        dmr_network = str(bridge.get("dmrNetwork") or "tgif").strip().lower()
        if mode == "dmr" and dmr_network == "tgif":
            # Plain-English hint for the card when TGIF's own feed is not running.
            state["client_feed_notice"] = "" if dmr_session_activity is not None else TGIF_FEED_NOTICE
        feed = dmr_session_activity if mode == "dmr" and dmr_network == "tgif" else None
        if feed is not None and not feed_matches_bridge_talkgroup(feed, bridge):
            # Sessions on another talkgroup belong to other nodes, not to this bridge.
            feed = None
            state["client_events"] = [row for row in state.get("client_events", [])
                                      if isinstance(row, dict) and row.get("source") != "tgif_event_journal"]
        if feed is not None:
            if connected.get(str(bridge["node"])) is False:
                feed = without_own_session(feed, own_tgif_session_id(bridge))
            merge_tgif_session_activity(state, feed)
        elif (client_snapshots is not None and bridge_id in client_snapshots
              and not (mode == "dmr" and dmr_network == "tgif" and client_snapshot_source == "host")):
            # On Docker the host has no TGIF roster; its empty list is not
            # evidence that TGIF clients left, so it must not make events.
            reconcile_client_snapshot(state, client_snapshots[bridge_id], now, client_snapshot_source)
        if mode in ("dmr", "zello") or (mode == "dstar" and state.get("client_snapshot_source") != "xlx"):
            # No per-user feed: the card's own AllStar link is the only honest
            # connect/disconnect evidence (#777). XLX D-Star keeps its roster.
            note_bridge_link_event(state, connected.get(str(bridge["node"])), now)
        active_start = int(state.get("active_start_epoch", 0) or 0)
        if (
            state.get("role") != "idle"
            and active_start > 0
            and now - active_start > ACTIVE_STATE_MAX_AGE_SECONDS
        ):
            # A missing EOT must not pin a card active forever. The five-minute
            # safety window preserves the verified 60-120 second transmissions.
            state.update({
                "role": "idle", "current_user": "", "active_start_epoch": 0,
                "source_slot": 0, "network_relay": False, "relay_user": "",
            })
        state["client_events"] = [
            item for item in state.get("client_events", [])
            if isinstance(item, dict)
            and 0 < int(item.get("epoch", 0) or 0) <= now + 300
            and now - int(item.get("epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS
        ][:100]
        state["tx_events"] = [
            item for item in state.get("tx_events", [])
            if isinstance(item, dict)
            and int(item.get("epoch", 0) or 0) > 0
            and now - int(item.get("epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS
        ]
        state["recent_users"] = [
            item for item in state.get("recent_users", [])
            if isinstance(item, dict)
            and int(item.get("last_tx_epoch", 0) or 0) > 0
            and now - int(item.get("last_tx_epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS
        ]
        if (
            int(state.get("last_source_epoch", 0) or 0) <= 0
            or now - int(state.get("last_source_epoch", 0) or 0) > BRIDGE_RECENT_MAX_AGE_SECONDS
        ):
            state["last_user"] = "-"
            state["last_source_user"] = ""
            state["last_source_epoch"] = 0

    entries: dict[str, dict[str, Any]] = {}
    for bridge_id, bridge in visible.items():
        state = states.setdefault(bridge_id, initial_activity_state())
        node = str(bridge["node"])
        # A stale or unavailable ASTAPI sample is unknown, not evidence that a
        # formerly connected bridge remains online.
        state["online"] = connected.get(node) if isinstance(connected.get(node), bool) else None
        keyed = keys.get(node) if node_counts[node] == 1 else None
        if keyed is True and now - int(state.get("autopatch_checked_epoch", 0) or 0) >= 2:
            confirmed_autopatch = bridge_autopatch_active(node)
            state["autopatch_checked_epoch"] = now
            if isinstance(confirmed_autopatch, bool):
                state["invalid_autopatch"] = confirmed_autopatch
        elif keyed is False:
            state["invalid_autopatch"] = False
        if state.get("invalid_autopatch") is True:
            keyed = False
            state.update({"role": "idle", "current_user": "", "active_start_epoch": 0,
                          "source_slot": 0, "network_relay": False, "relay_user": ""})
        if keyed is True and state.get("role") == "idle" and str(bridge.get("mode", "")).lower() != "m17":
            # A fresh, explicit keyed sample is proof of transport TX;
            # do not invent a caller or a network-side RELAY event.
            state.update({"role": "source", "current_user": "",
                          "active_start_epoch": now, "activity_epoch": now,
                          "source_observed_at": now, "observed": True})
        if bridge_id in unambiguous_ids or node_counts[node] == 1:
            if str(bridge.get("mode", "")).lower() != "m17":
                reconcile_keyed_source(state, keyed, now)
        cached = health_cache.get(bridge_id) if isinstance(health_cache.get(bridge_id), dict) else {}
        if health_snapshot is not None:
            cached = health_snapshot.get(bridge_id, {})
        elif now - int(cached.get("epoch", 0) or 0) >= SERVICE_CHECK_INTERVAL:
            units, issues = bridge_service_health(config, bridge_id)
            cached = {"epoch": now, "units": units, "issues": issues}
            health_cache[bridge_id] = cached
        if str(bridge.get("mode", "")).lower() == "m17":
            # Never carry forward a formerly confirmed link after telemetry expires.
            state.update({"online": None, "linked": None, "reflector": "", "module": ""})
            runtime = confirmed_m17_state(bridge, now)
            if not runtime:
                runtime = confirmed_legacy_m17_state(bridge, now)
            state.update(runtime)
            if managed_m17_bridge(bridge):
                managed_m17_activity(bridge, state, now)
        dstar_issues: list[str] = []
        if str(bridge.get("mode", "")).lower() == "dstar":
            dstar_issues = dstar_card_state(bridge, state, now, local_identities,
                                            None if dstar_host is None else dstar_host.get(bridge_id))
        # Publish explicit Idle even before the first log event. Otherwise
        # configured standard bridges disappear from the live-status feed.
        entries[bridge_id] = public_entry(bridge, state, list(cached.get("units", [])),
                                          dstar_issues + list(cached.get("issues", [])))
    for bridge in zello_cards:
        # Zello's card is built by asr-api.php; only its own link up/down is
        # published here, as CONN/DISC rows for Recent Activity (#777).
        zstate = states.setdefault(str(bridge["id"]), initial_activity_state())
        note_bridge_link_event(zstate, connected.get(str(bridge["node"])), now)
        zstate["client_events"] = [
            row for row in zstate.get("client_events", []) if isinstance(row, dict)
            and 0 < int(row.get("epoch", 0) or 0) <= now + 300
            and now - int(row.get("epoch", 0) or 0) <= BRIDGE_RECENT_MAX_AGE_SECONDS][:100]
        entries[str(bridge["id"])] = {"client_events": list(zstate["client_events"])}
    valid_ids = set(visible) | {str(bridge["id"]) for bridge in zello_cards}
    for bridge_id in set(states) - valid_ids - {"__service_health__"}:
        states.pop(bridge_id, None)
    for bridge_id in set(health_cache) - valid_ids:
        health_cache.pop(bridge_id, None)
    beacon = configured_beacon_bridge(config)
    if beacon is not None:
        local_node = str(config.get("node", ""))
        node = str(beacon["node"])
        evidence = astapi_bridge_evidence(local_node, {node}, now, cache_dir)
        entries[str(beacon["id"])] = beacon_status_entry(
            beacon, local_node, now, evidence["connected"].get(node),
            _safe_json(BEACON_STATUS_PATH, required_uid=0), beacon_event_rows(),
        )
    return {"updated_epoch": now, "bridges": entries}


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, mode=0o755, exist_ok=True)
    directory = path.parent.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or stat.S_IMODE(directory.st_mode) & 0o022
        or (os.geteuid() == 0 and directory.st_uid != 0)
    ):
        raise OSError(f"Unsafe status directory: {path.parent}")
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def restore_standard_states(path: Path, now: int | None = None) -> dict[str, dict[str, Any]]:
    """Restore retained history after collector restart; never restore a live PTT edge."""
    def epoch(value: object) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    payload = _safe_json(path)
    entries = payload.get("bridges") if isinstance(payload, dict) else None
    if not isinstance(entries, dict):
        return {}
    current = int(time.time()) if now is None else int(now)
    states: dict[str, dict[str, Any]] = {}
    for bridge_id, entry in entries.items():
        if not BRIDGE_ID_RE.fullmatch(str(bridge_id)) or not isinstance(entry, dict):
            continue
        recent_users = entry.get("recent_users") if isinstance(entry.get("recent_users"), list) else []
        tx_events = entry.get("tx_events") if isinstance(entry.get("tx_events"), list) else []
        client_events = entry.get("client_events") if isinstance(entry.get("client_events"), list) else []
        linked_clients = entry.get("linked_clients") if isinstance(entry.get("linked_clients"), list) else []
        client_snapshot = entry.get("client_snapshot") if isinstance(entry.get("client_snapshot"), list) else None
        state = initial_activity_state()
        state.update({
            "last_user": clean_caller(entry.get("last_user", "-"), 120) or "-",
            "last_source_user": clean_caller(entry.get("last_source_user", ""), 120),
            "last_source_epoch": epoch(entry.get("last_source_epoch", 0)),
            "activity_epoch": epoch(entry.get("activity_epoch", 0)),
            "online": entry.get("online") if isinstance(entry.get("online"), bool) else None,
            "linked": entry.get("linked") if isinstance(entry.get("linked"), bool) else None,
            "reflector": clean_caller(entry.get("reflector", ""), 8),
            "module": clean_caller(entry.get("module", ""), 1),
            "link_protocol": clean_caller(entry.get("link_protocol", ""), 20),
            "recent_users": [
                row for row in recent_users
                if isinstance(row, dict)
                and 0 < epoch(row.get("last_tx_epoch", 0)) <= current + 300
                and current - epoch(row.get("last_tx_epoch", 0)) <= BRIDGE_RECENT_MAX_AGE_SECONDS
            ][:50],
            "tx_events": [
                row for row in tx_events
                if isinstance(row, dict)
                and 0 < epoch(row.get("epoch", 0)) <= current + 300
                and current - epoch(row.get("epoch", 0)) <= BRIDGE_RECENT_MAX_AGE_SECONDS
            ][:100],
            "client_events": [
                row for row in client_events
                if isinstance(row, dict)
                and 0 < epoch(row.get("epoch", 0)) <= current + 300
                and current - epoch(row.get("epoch", 0)) <= BRIDGE_RECENT_MAX_AGE_SECONDS
            ][:100],
            "client_snapshot_version": epoch(entry.get("client_snapshot_version", 0)),
            "client_snapshot_source": str(entry.get("client_snapshot_source", "")),
            "client_snapshot": sorted({
                clean_caller(row, 120).upper() for row in client_snapshot or []
                if isinstance(row, str) and clean_caller(row, 120)
            }) if client_snapshot is not None else None,
            "linked_clients": [
                row for row in linked_clients if isinstance(row, dict)
            ][:100],
        })
        states[str(bridge_id)] = state
    return states


def card_activity_sources(
    sources: dict[str, Any], configured: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Add each card's own activityLogDirectory/activityLogStem.

    A managed card is skipped by the shared untagged log path, so without an
    explicit source its talkers never reach the card (Beta 8.5.1: YSF on the
    plain MMDVM_Bridge log showed no Talking/Last Talker). An explicit
    bridgeActivityLogs entry still wins; a log already claimed by another
    card is never shared.
    """
    merged = dict(sources)
    claimed = {
        (str(item.get("directory")), str(item.get("stem")))
        for item in sources.values() if isinstance(item, dict)
    }
    for bridge_id, bridge in configured.items():
        if bridge_id in merged or str(bridge.get("mode", "")).lower() not in ("dmr", "ysf", "p25", "nxdn"):
            continue
        directory, stem = bridge.get("activityLogDirectory"), bridge.get("activityLogStem")
        if not isinstance(directory, str) or not isinstance(stem, str) or (directory, stem) in claimed:
            continue
        merged[bridge_id] = {"directory": directory, "stem": stem}
        claimed.add((directory, stem))
    return merged


def managed_dmr_stems(config: dict[str, Any]) -> frozenset[str]:
    return frozenset(f"MMDVM_Bridge_{b['id']}" for b in configured_standard_bridges(config).values()
                     if b.get("mode") == "dmr" and b.get("backendMode") == "managed"
                     and b.get("architecture") == "direct-dvswitch")


def managed_host_activity_modes(config: dict[str, Any]) -> dict[str, str]:
    # Keep the existing schema-1 DMR feed path and unit for mixed-version
    # upgrades. Extend only the unambiguous managed Standard per-card logs.
    return {f"MMDVM_Bridge_{b['id']}": mode
            for mode, b in configured_standard_bridges(config).items()
            if b.get("mode") == mode and b.get("backendMode") == "managed"
            and b.get("architecture") == "direct-dvswitch"
            and mode in ("dmr", "ysf", "p25", "nxdn")}


def sanitize_host_activity_line(line: str, mode: str, now: int, *, resolve_id: bool = True) -> str:
    if mode == "dmr":
        return sanitize_host_dmr_line(line, now, resolve_id=resolve_id)
    # Canonicalize only parser-recognized voice transitions. In particular,
    # discard arbitrary destination strings, debug dumps, and log suffixes.
    patterns = {"ysf": (YSF_SOURCE_RE, YSF_END_RE),
                "p25": (P25_SOURCE_RE, P25_END_RE),
                "nxdn": (NXDN_SOURCE_RE, NXDN_END_RE)}
    if mode not in patterns:
        return ""
    text = line.rstrip("\r\n")
    if len(text) > 512:
        return ""
    source, end = (regex.fullmatch(text) for regex in patterns[mode])
    tx_on = re.fullmatch(LINE_PREFIX + rf"{mode.upper()},\s+TX state\s*=\s*ON\b", text, re.I)
    tx_off = (YSF_TX_OFF_RE.fullmatch(text) if mode == "ysf" else
              re.fullmatch(LINE_PREFIX + rf"{mode.upper()},\s+TX state\s*=\s*OFF\b", text, re.I))
    # Native NXDN RF headers are outgoing evidence, not network callers.
    if mode == "nxdn":
        tx_on = tx_on or NXDN_RF_HEADER_RE.fullmatch(text)
        tx_off = tx_off or NXDN_RF_END_RE.fullmatch(text)
    match = source or end or tx_on or tx_off
    if match is None:
        return ""
    epoch = match_epoch(match, 0)
    if not 0 < epoch <= now + 2 or now - epoch > BRIDGE_RECENT_MAX_AGE_SECONDS:
        return ""
    timestamp = re.match(r"^[MIWEF]:\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+", text)
    if not timestamp:
        return ""
    prefix = f"M: {timestamp.group(1)} {mode.upper()}, "
    if source:
        caller = clean_caller(source.group(3), 120).upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9 /-]{0,19}", caller):
            return ""
        if mode == "ysf":
            return prefix + f"received network data from {caller} to ALL"
        tg = re.search(r" to TG (\d{1,10})\b", text, re.I)
        return prefix + f"received network transmission from {caller} to TG {tg.group(1)}" if tg else ""
    if end:
        duration = re.search(r",\s*(\d+(?:\.\d+)?) seconds\b", text, re.I)
        ending = ("network watchdog has expired" if "network watchdog has expired" in text.lower()
                  else {"ysf": "received network end of transmission",
                        "p25": "network end of transmission",
                        "nxdn": "received network end of transmission"}[mode])
        return prefix + ending + (f", {duration.group(1)} seconds" if duration else "")
    return prefix + ("TX state = ON" if tx_on else "TX state = OFF")


def sanitize_host_dmr_line(line: str, now: int, *, resolve_id: bool = True) -> str:
    # Export only voice state transitions, never raw MMDVM logs or credentials.
    text = line.rstrip("\r\n")
    match = next((m for regex in (DMR_SOURCE_RE, DMR_END_RE, DMR_TX_ON_RE, DMR_TX_OFF_RE)
                  if (m := regex.fullmatch(text))), None)
    if match is None or len(text) > 512:
        return ""
    epoch = match_epoch(match, 0)
    if not 0 < epoch <= now + 2 or now - epoch > BRIDGE_RECENT_MAX_AGE_SECONDS:
        return ""
    timestamp = re.match(r"^[MIWEF]:\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+", text)
    if not timestamp:
        return ""
    prefix = f"M: {timestamp.group(1)} "
    source = DMR_SOURCE_RE.fullmatch(text)
    if source:
        caller = clean_caller(source.group(4), 20).upper()
        if resolve_id and caller.isdecimal():
            caller = radio_id_callsign(caller) or caller
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9 /-]{1,19}", caller):
            return ""
        tg = re.search(r" to TG (\d+)\b", text, re.I)
        return prefix + f"DMR Slot {source.group(3)}, received network voice header from {caller} to TG {tg.group(1)}" if tg else ""
    end = DMR_END_RE.fullmatch(text)
    if end:
        duration = re.search(r",\s*(\d+(?:\.\d+)?) seconds\b", text, re.I)
        return prefix + f"DMR Slot {end.group(3)}, received network end of voice transmission" + (f", {duration.group(1)} seconds" if duration else "")
    return prefix + ("DMR, TX state = ON" if DMR_TX_ON_RE.fullmatch(text) else "DMR, TX state = OFF")


def publish_host_dmr_activity(config_path: Path, output: Path = HOST_DMR_ACTIVITY_PATH,
                              log_dir: Path = MMDVM_LOG_DIR, once: bool = False) -> None:
    follower = MmdvmFollower(log_dir)
    dstar_follower = MmdvmFollower(log_dir)
    events: dict[str, list[str]] = {}
    dstar_cursors: dict[str, dict[str, Any]] = {}
    dstar_headers: dict[str, list[str]] = {}
    dstar_ends: dict[str, list[str]] = {}
    while True:
        config = _safe_json(config_path, required_uid=0, forbidden_write_mask=0o002) or {}
        modes = managed_host_activity_modes(config)
        stems = frozenset(modes)
        now = int(time.time())
        for stem in set(events) - stems:
            del events[stem]
        for stem in stems:
            events.setdefault(stem, [])
        for row in follower.read_lines(allowed_stems=stems, tag_stem=True):
            stem, _, line = row.partition("\t")
            if stem not in stems:
                continue
            clean = sanitize_host_activity_line(line, modes[stem], now)
            if clean:
                rows = events.setdefault(stem, [])
                if not rows or rows[-1] != clean:
                    rows.append(clean)
                    del rows[:-HOST_DMR_ACTIVITY_LIMIT]
        # The Docker web container cannot read host D-Star gateway logs or
        # the AMBE stick status; publish only their canonical evidence.
        dstar: dict[str, dict[str, Any]] = {}
        dstar_ids = [str(b["id"]) for b in all_configured_standard_bridges(config)
                     if str(b.get("mode", "")).lower() == "dstar"]
        for row in (dstar_follower.read_lines(
                allowed_stems=frozenset(f"MMDVM_Bridge_{i}" for i in dstar_ids), tag_stem=True)
                if dstar_ids else []):
            stem, _, line = row.partition("\t")
            match = DSTAR_END_RE.fullmatch(line.rstrip("\r\n")) if len(line) <= 512 else None
            if match is None:
                continue
            ts = re.match(r"^[MIWEF]:\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})", line)
            bridge_id = stem[len("MMDVM_Bridge_"):]
            if ts and bridge_id in dstar_ids:
                end_rows = dstar_ends.setdefault(bridge_id, [])
                canonical = f"M: {ts.group(1)} D-Star, received network end of transmission, {float(match.group(3)):.1f} seconds"
                if not end_rows or end_rows[-1] != canonical:
                    end_rows.append(canonical)
                    del end_rows[:-HOST_DMR_ACTIVITY_LIMIT]
        for bridge in all_configured_standard_bridges(config):
            bridge_id = str(bridge["id"])
            if str(bridge.get("mode", "")).lower() != "dstar":
                continue
            evidence = dstar_log_evidence(bridge, dstar_cursors.setdefault(bridge_id, {}), now)
            rows = dstar_headers.setdefault(bridge_id, [])
            rows.extend(row for row in evidence.pop("headers") if row not in rows)
            rows[:] = [row for row in rows[-HOST_DMR_ACTIVITY_LIMIT:]
                       if (match := DSTAR_SOURCE_RE.fullmatch(row))
                       and now - match_epoch(match, 0) <= ACTIVE_STATE_MAX_AGE_SECONDS]
            issue = dstar_stick_issue(bridge, now)
            ends = dstar_ends.setdefault(bridge_id, [])
            ends[:] = [row for row in ends[-HOST_DMR_ACTIVITY_LIMIT:]
                       if (m := DSTAR_END_RE.fullmatch(row))
                       and now - match_epoch(m, 0) <= ACTIVE_STATE_MAX_AGE_SECONDS]
            dstar[bridge_id] = {**evidence, "issues": [issue] if issue else [], "headers": list(rows),
                                "ends": list(ends)}
        for bridge_id in set(dstar_cursors) - set(dstar):
            dstar_cursors.pop(bridge_id, None)
            dstar_headers.pop(bridge_id, None)
            dstar_ends.pop(bridge_id, None)
        atomic_json(output, {"schema": 1, "updated_epoch": now, "node": str(config.get("node", "")),
                             "events": events, "dstar": dstar})
        if once:
            return
        time.sleep(WATCH_INTERVAL)


def host_dmr_activity(config: dict[str, Any], now: int, seen: dict[str, set[str]],
                      path: Path = HOST_DMR_ACTIVITY_PATH,
                      available: set[str] | None = None) -> list[str]:
    try:
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_mode & 0o022 or (os.geteuid() == 0 and directory.st_uid != 0):
            return []
    except OSError:
        return []
    payload = _safe_json(path, required_uid=0, max_bytes=512 * 1024)
    if not isinstance(payload, dict) or payload.get("schema") != 1 or payload.get("node") != str(config.get("node", "")):
        return []
    updated = payload.get("updated_epoch")
    if type(updated) is not int or not 0 <= now - updated <= 5:
        return []
    events = payload.get("events")
    if not isinstance(events, dict):
        return []
    result = []
    modes = managed_host_activity_modes(config)
    stems = frozenset(modes)
    for stem in set(seen) - stems:
        del seen[stem]
    for stem in stems:
        rows = events.get(stem)
        if not isinstance(rows, list) or len(rows) > HOST_DMR_ACTIVITY_LIMIT:
            continue
        if available is not None:
            available.add(stem)
        previous = seen.get(stem, set())
        accepted = set()
        for line in rows:
            if not isinstance(line, str) or sanitize_host_activity_line(line, modes[stem], now, resolve_id=False) != line:
                continue
            if line not in previous and line not in accepted:
                result.append(stem + "\t" + line)
            accepted.add(line)
        seen[stem] = accepted
    return result


def host_dstar_evidence(config: dict[str, Any], now: int,
                        path: Path = HOST_DMR_ACTIVITY_PATH) -> dict[str, dict[str, Any]]:
    """Fresh, validated host D-Star snapshots for configured D-Star cards."""
    try:
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_mode & 0o022 or (os.geteuid() == 0 and directory.st_uid != 0):
            return {}
    except OSError:
        return {}
    payload = _safe_json(path, required_uid=0, max_bytes=512 * 1024)
    if not isinstance(payload, dict) or payload.get("schema") != 1 or payload.get("node") != str(config.get("node", "")):
        return {}
    updated = payload.get("updated_epoch")
    if type(updated) is not int or not 0 <= now - updated <= 5 or not isinstance(payload.get("dstar"), dict):
        return {}
    result = {}
    for bridge in all_configured_standard_bridges(config):
        bridge_id = str(bridge["id"])
        if str(bridge.get("mode", "")).lower() == "dstar":
            clean = clean_host_dstar_evidence(payload["dstar"].get(bridge_id), now)
            if clean is not None:
                result[bridge_id] = clean
    return result


def collect_service_health(config: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    snapshot = {}
    for bridge in all_configured_standard_bridges(config):
        bridge_id = str(bridge["id"])
        units, issues = bridge_service_health(config, bridge_id)
        entry = {"epoch": int(time.time()), "units": units, "issues": issues}
        if services_unchecked(issues):
            last = (previous or {}).get(bridge_id, {})
            since = last.get("unchecked_since", time.monotonic())
            entry["unchecked_since"] = since
            if time.monotonic() - since < SERVICE_UNCHECKED_GRACE:
                entry["issues"] = list(last.get("issues", []))
        snapshot[bridge_id] = entry
    return snapshot


def host_zello_dashboard_source(profile_path: Path = HOST_PROVISIONING_PROFILE) -> Path:
    profile = _safe_json(profile_path, required_uid=0) or {}
    root = profile.get("runtimeHostRoot")
    if not isinstance(root, str) or not root.startswith("/") or ".." in Path(root).parts:
        root = "/opt/allscan-reimagined-bridges"
    return Path(root) / "zello/dashboard/external-dashboard.json"


def publish_host_zello_dashboard(source: Path, output: Path = HOST_ZELLO_DASHBOARD_PATH) -> bool:
    """Hand the isolated Zello snapshot to the Docker web container as a file.

    The page reads it several times a second. Going through the host broker for
    each read starts a chain of processes and uses up the broker's few slots, so
    unrelated bridge status reads were refused.
    """
    payload = None
    try:
        directory = source.parent.lstat()
        if stat.S_ISDIR(directory.st_mode) and not directory.st_mode & 0o022:
            payload = _safe_json(source, required_uid=directory.st_uid)
    except OSError:
        pass
    if payload is None or payload.get("schema") != 1:
        # Zello was removed, or its file can't be trusted: publish nothing.
        output.unlink(missing_ok=True)
        return False
    atomic_json(output, payload)
    return True


def watch_host_zello_dashboard() -> None:
    failed = False
    while True:
        try:
            publish_host_zello_dashboard(host_zello_dashboard_source())
            failed = False
        except OSError as exc:
            if not failed:
                print(f"Zello dashboard publish failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            failed = True
        time.sleep(HOST_ZELLO_PUBLISH_INTERVAL)


def watch_standard_status(
    config_path: Path = CONFIG_PATH,
    status_path: Path = STANDARD_STATUS_PATH,
    log_dir: Path = MMDVM_LOG_DIR,
    client_roster_path: Path = MANAGED_CLIENT_ROSTER_PATH,
    once: bool = False,
    *, docker_host_activity: bool | None = None,
) -> None:
    if docker_host_activity is None:
        docker_host_activity = Path("/.dockerenv").exists()
    follower = MmdvmFollower(log_dir)
    managed_follower = MmdvmFollower(log_dir)
    host_dmr_seen: dict[str, set[str]] = {}
    external_followers: dict[str, MmdvmFollower] = {}
    m17_offsets: dict[str, tuple[int, int]] = {}
    m17_journal_seen: set[str] = set()
    m17_journal_poll = 0
    states = restore_standard_states(status_path)
    # A slow health sweep (host RPC or native systemctl) must never block
    # live activity on either installation type.
    health_pool = ThreadPoolExecutor(max_workers=1) if not once else None
    health_future = None
    health_config = None
    health_snapshot: dict[str, Any] = {}
    next_health = 0.0
    last_good_config: dict[str, Any] = {}
    while True:
        # Settings intentionally maintains config.json as root:<web-group>
        # 0664. Its root ownership and single-link regular-file contract make
        # that bounded group write acceptable; world write remains forbidden.
        loaded = _safe_json(
            config_path,
            required_uid=0 if os.geteuid() == 0 else None,
            forbidden_write_mask=0o002,
        )
        if loaded is not None:
            last_good_config = loaded
        elif not config_path.exists():
            last_good_config = {}
        # A Settings write briefly leaves config.json owned by the web user
        # until reapply restores root ownership. Keep the last config that
        # passed the checks instead of dropping every Standard Bridge card.
        config = last_good_config
        now = int(time.time())
        if health_pool is not None:
            if health_future is not None and health_future.done():
                if health_config == config:
                    try:
                        health_snapshot = health_future.result()
                    except Exception as exc:
                        # Health is auxiliary; never stop live activity because
                        # a completed health sweep failed. Do not reuse a stale
                        # health snapshot or log arbitrary exception contents.
                        print(f"Standard bridge health sweep failed: {type(exc).__name__}",
                              file=sys.stderr, flush=True)
                        health_snapshot = {}
                health_future = None
                next_health = time.monotonic() + SERVICE_CHECK_INTERVAL
            if health_config != config:
                health_snapshot = {}
                next_health = 0.0
            if health_future is None and time.monotonic() >= next_health:
                health_config = config
                health_future = health_pool.submit(collect_service_health, config, health_snapshot)
        host_stems: set[str] = set()
        host_lines = host_dmr_activity(config, now, host_dmr_seen, available=host_stems) if docker_host_activity else []
        external_lines: list[str] = []
        sources = config.get("bridgeActivityLogs", {})
        configured = {str(b["id"]): b for b in all_configured_standard_bridges(config)}
        sources = card_activity_sources(sources if isinstance(sources, dict) else {}, configured)
        if isinstance(sources, dict):
            for bridge_id, location in sources.items():
                if bridge_id not in configured or not isinstance(location, dict):
                    continue
                directory, stem = location.get("directory"), location.get("stem")
                if not isinstance(directory, str) or not isinstance(stem, str):
                    continue
                if directory == "/var/log/mmdvm" and stem == f"MMDVM_Bridge_{bridge_id}" and stem in host_stems:
                    continue
                if not ((directory == "/var/log/mmdvm" or
                         re.fullmatch(r"/var/log/netoholics/[a-z0-9_-]+", directory)) and
                        (MMDVM_LOG_STEM_RE.fullmatch(stem) or stem == "MMDVM_Bridge")):
                    continue
                follower_key = directory + "/" + stem
                follower_instance = external_followers.setdefault(follower_key, MmdvmFollower(Path(directory)))
                for row in follower_instance.read_lines(allowed_stems=frozenset({stem})):
                    external_lines.append(bridge_id + "\t" + row)
        m17_lines: list[str] = []
        for bridge in all_configured_standard_bridges(config):
            if str(bridge.get("mode", "")).lower() != "m17":
                continue
            if bridge.get("activityLogDirectory") != "/var/log/m17" or bridge.get("activityLogStem") != "USRP2M17":
                continue
            paths = sorted(Path("/var/log/m17").glob("USRP2M17-????-??-??.log"))[-2:]
            for path in paths:
                try:
                    st = path.lstat()
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o022:
                        continue
                    inode, offset = m17_offsets.get(str(path), (0, 0))
                    if inode != st.st_ino or offset > st.st_size:
                        offset = max(0, st.st_size - INITIAL_TAIL_BYTES)
                    with path.open(encoding="utf-8", errors="replace") as handle:
                        handle.seek(offset)
                        if offset and inode != st.st_ino:
                            handle.readline()
                        m17_lines.extend(str(bridge["id"]) + "\t" + row for row in handle.readlines())
                        m17_offsets[str(path)] = (st.st_ino, handle.tell())
                except OSError:
                    continue
        m17_journal_lines: list[str] = []
        if any(str(b.get("mode", "")).lower() == "m17" for b in configured.values()) and now >= m17_journal_poll:
            m17_journal_poll = now + 1
            try:
                result = subprocess.run(
                    ["journalctl", "-u", "m17-reflector.service", "--since", f"@{now-15}",
                     "-o", "short-unix", "--no-pager", "-q"],
                    capture_output=True, text=True, timeout=1.5, check=False)
                if result.returncode == 0:
                    rows = result.stdout.splitlines()[-120:]
                    for row in rows:
                        if row not in m17_journal_seen and (M17_OPEN_JOURNAL_RE.fullmatch(row) or M17_CLOSE_JOURNAL_RE.fullmatch(row)):
                            m17_journal_lines.extend(str(b["id"]) + "\t" + row for b in configured.values()
                                                     if str(b.get("mode", "")).lower() == "m17")
                    m17_journal_seen = set(rows)
            except (OSError, subprocess.TimeoutExpired):
                pass
        # A deployed read-only host roster feed is authoritative for local
        # Docker reflectors. Do not switch to unrelated/empty TGIF snapshots
        # when a host source is temporarily unavailable.
        use_host_roster = docker_host_activity and HOST_CLIENT_ROSTER_DIR.is_dir()
        snapshots = host_client_snapshots(config, now) if use_host_roster else authoritative_client_snapshots(config, now, client_roster_path)
        atomic_json(status_path, standard_live_payload(
            config,
            states,
            follower.read_lines(configured_net_log_stems(config)),
            now,
            external_lines=external_lines,
            m17_lines=m17_lines,
            m17_journal_lines=m17_journal_lines,
            tagged_lines=host_lines + managed_follower.read_lines(
                allowed_stems=frozenset(
                    stem for stem in managed_log_bridges(config) if stem not in host_stems
                ),
                tag_stem=True,
            ),
            client_snapshots=snapshots,
            client_snapshot_source="host" if use_host_roster else "native",
            dmr_session_activity=current_tgif_session_activity(now) if use_host_roster else tgif_session_activity(now),
            health_snapshot=health_snapshot if health_pool is not None else None,
            dstar_host=host_dstar_evidence(config, now) if docker_host_activity else None,
        ))
        if once:
            return
        time.sleep(WATCH_INTERVAL)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--publish-host-dmr-activity", type=Path, metavar="CONFIG")
    args = parser.parse_args()
    if args.publish_host_dmr_activity is not None:
        if not args.once:
            threading.Thread(target=watch_host_zello_dashboard, daemon=True).start()
        publish_host_dmr_activity(args.publish_host_dmr_activity, once=args.once)
        raise SystemExit(0)
    if not args.watch and not args.once:
        parser.error("select --watch or --once")
    watch_standard_status(once=args.once)
