#!/usr/bin/env python3
"""Optional idle disconnect: free slots on a nearly full node (off by default).

Built on the capacity limit: only a node that runs the capacity limit can
use it, because the limit's ledger says exactly which connections are
ordinary stations. Two tiers, each with its own switch:

  tier 1: at or above T1 % of the limit, disconnect a station that has not
          transmitted for M1 minutes (default 90 %, 120 minutes);
  tier 2: at or above T2 % of the limit, the same after M2 minutes (default
          96 %, 60 minutes; with a limit of 60 that is 58 stations).

Idle means not transmitting: the time since the station last keyed up, or
since it connected if it never did. Stations that never transmitted go
first (longest connected), then the longest idle. One station per run, no
more often than the minimum interval and the hourly cap allow.

Modes: off, monitor (shows who would be disconnected, never acts) and
enforce. Never touched: nodes of this network, outbound links, EchoLink,
private nodes (below 2000), the operator's protected list, anyone
transmitting, and any station whose activity cannot be proved from the
node's own app_rpt activity log. Any error means no action.

A node that already runs its own idle disconnect is refused and left alone.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import time
from typing import Any

import asrplus_capacity as capacity
import asrplus_policy

CONFIG = "etc/asrplus-idle/config.json"
PAUSE = "etc/asrplus/idle-pause"
STATE_DIR = "var/lib/asrplus-idle"
STATUS = "run/asrplus-idle/status.json"
LEDGER = "var/lib/asrplus-capacity/admission.db"
ARCHIVE_DIR = "var/log/asrplus-idle"
MARK = "; ASRPlus idle disconnect: added and removed by ASRPlus. Do not edit."
ARCHIVE_FORMAT = "%Y%m%d%H%M%S%2q"
OUR_LINES = (f"archivedir=/{ARCHIVE_DIR}", "archiveaudio=no", f"archivedatefmt={ARCHIVE_FORMAT}")
TIMER = "asrplus-idle.timer"
ASTERISK = "/usr/sbin/asterisk"
# Another idle disconnect on this node (for example a site's own): any idle
# disconnect unit or any other "*-idle" settings folder. Left alone.
FOREIGN = ("etc/systemd/system/*idle-disconnect*", "etc/systemd/system/*/*idle-disconnect*",
           "etc/*-idle/config.json")
# Defer while an ASR install or rollback holds its lock. The lock file stays
# between runs, so only a held lock counts; it is checked in /proc/locks and
# never taken (ASR's installer gives up if it cannot take it at once).
BUSY = ("run/lock/allscan-reimagined-rollback.lock",)
MAX_ARCHIVE_DAYS = 14
KEEP_ARCHIVE_DAYS = 15
STATUS_FRESH = 300
HANGUP_WAIT = 30
LIVE_FRESH = 60
STATION = re.compile(r"[1-9][0-9]{3,6}")
MODES = {0: "off", 1: "monitor", 2: "enforce"}

SETTING_NAMES = ("idleMode", "idleTier1", "idleTier1Percent", "idleTier1Minutes", "idleTier2",
                 "idleTier2Percent", "idleTier2Minutes", "idleMinInterval", "idleMaxPerHour")


# ------------------------------------------------------------------ settings


def clean(settings: Any) -> dict:
    """The idle settings from a policy or the master's local file, each within its limits."""
    settings = settings if isinstance(settings, dict) else {}
    values = {}
    for name in SETTING_NAMES:
        _, low, high, default = asrplus_policy.SETTINGS[name]
        value = settings.get(name, default)
        values[name] = value if type(value) is int and low <= value <= high else default
    protected = settings.get("idleProtected")
    protected = sorted({item for item in protected if isinstance(item, str) and capacity.NODE.fullmatch(item)}) \
        if isinstance(protected, list) else []
    return {"mode": values["idleMode"],
            "tier1": {"on": values["idleTier1"], "percent": values["idleTier1Percent"],
                      "minutes": values["idleTier1Minutes"]},
            "tier2": {"on": values["idleTier2"], "percent": values["idleTier2Percent"],
                      "minutes": values["idleTier2Minutes"]},
            "minInterval": values["idleMinInterval"], "maxPerHour": values["idleMaxPerHour"],
            "protected": protected[:200]}


def tier_start(limit: int, percent: int) -> int:
    """Stations at which a tier starts: percent of the limit, rounded up."""
    return max(1, -(-limit * percent // 100))


def idle_tier(count: Any, limit: Any, config: dict) -> tuple[str, int | None]:
    """(tier name, idle seconds needed) for this many ordinary stations."""
    if type(count) is not int or count < 0 or type(limit) is not int or limit < 1:
        return "unknown", None
    for name in ("tier2", "tier1"):
        tier = config[name]
        if tier["on"] == 1 and count >= tier_start(limit, tier["percent"]):
            return name, tier["minutes"] * 60
    return "below_tiers", None


# ------------------------------------------------------------------ decisions


def is_echolink(remote: Any) -> bool:
    return isinstance(remote, str) and len(remote) == 7 and remote.startswith("3")


def is_private(remote: Any) -> bool:
    return isinstance(remote, str) and remote.isdigit() and int(remote) < 2000


def evaluate(station: dict, threshold: int | None) -> tuple[str, tuple | None]:
    """(decision, sort key). Only 'eligible' may be acted on."""
    if station.get("protected_reason"):
        return "protected_" + station["protected_reason"], None
    if station.get("activity_reliable") is not True:
        return "protected_activity_unproved", None
    if station.get("transmitting") is not False:
        return "protected_transmitting", None
    connected, last_rx = station.get("connected_seconds"), station.get("last_rx_seconds_ago")
    if type(connected) is not int or connected < 0:
        return "protected_activity_unproved", None
    if last_rx is not None and (type(last_rx) is not int or not 0 <= last_rx <= connected):
        return "protected_activity_unproved", None
    idle = connected if last_rx is None else last_rx
    station["idle_seconds"] = idle
    if threshold is None:
        return "below_tier", None
    if idle < threshold:
        return "not_idle_long_enough", None
    # Never transmitted first (longest connected), then the longest idle.
    return "eligible", ((0, -connected) if last_rx is None else (1, -idle))


def select(stations: list[dict], threshold: int | None) -> list[dict]:
    ranked = []
    for station in stations:
        decision, key = evaluate(station, threshold)
        station["decision"] = decision
        if key is not None:
            ranked.append((key, station["uniqueid"], station))
    ranked.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in ranked]


# ------------------------------------------------------------------ rpt.conf


def parse_rpt_conf(text: str) -> dict[str, tuple[list[str], dict[str, str]]]:
    """Section -> (templates, settings), last value wins. Comments dropped."""
    sections: dict[str, tuple[list[str], dict[str, str]]] = {}
    current = None
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        header = re.fullmatch(r"\[([^\]]+)\]\s*(?:\(([^)]*)\))?", line)
        if header:
            current = header[1].strip()
            templates = [item.strip() for item in (header[2] or "").split(",")
                         if item.strip() and item.strip() != "!"]
            sections.setdefault(current, ([], {}))[0][:] = templates
            continue
        if current is None or "=" not in line:
            continue
        key, _, value = line.partition("=")
        sections[current][1][key.strip().lstrip(">").strip().lower()] = value.strip()
    return sections


def node_setting(sections: dict, node: str, key: str) -> str | None:
    """A node's value: its own stanza first, then its templates (later ones win)."""
    if node not in sections:
        return None
    templates, own = sections[node]
    if key in own:
        return own[key]
    for name in reversed(templates):
        if name in sections and key in sections[name][1]:
            return sections[name][1][key]
    return None


def archive_info(text: str, node: str) -> dict:
    """Where this node's app_rpt writes its activity log, and whether ASRPlus added it."""
    lines = text.splitlines()
    ours = any(line.strip() == MARK for line in lines)
    sections = parse_rpt_conf(text)
    if node not in sections:
        return {"dir": None, "digits": None, "ours": ours,
                "problem": f"Node {node} was not found in rpt.conf."}
    directory = node_setting(sections, node, "archivedir")
    fmt = node_setting(sections, node, "archivedatefmt")
    if directory is None:
        return {"dir": None, "digits": None, "ours": ours, "problem": ""}
    digits = {None: 14, "%Y%m%d%H%M%S": 14, ARCHIVE_FORMAT: 16}.get(fmt)
    if not directory.startswith("/") or ".." in directory.split("/"):
        return {"dir": None, "digits": None, "ours": ours, "problem": "The node's archivedir is not a full path."}
    if digits is None:
        return {"dir": directory, "digits": None, "ours": ours,
                "problem": "The node's archivedatefmt is not one idle disconnect can read."}
    return {"dir": directory, "digits": digits, "ours": ours, "problem": ""}


def add_archive_lines(text: str, node: str) -> str:
    """Put the marked archive lines right under the node's own stanza header."""
    if any(line.strip() == MARK for line in text.splitlines()):
        return text
    lines = text.splitlines()
    for index, line in enumerate(lines):
        header = re.fullmatch(r"\[([^\]]+)\](?:\s*\([^)]*\))?(?:\s*;.*)?", line.strip())
        if header and header[1].strip() == node:
            return "\n".join(lines[:index + 1] + [MARK, *OUR_LINES] + lines[index + 1:]) + "\n"
    raise capacity.CapacityError(f"Node {node} was not found in rpt.conf.")


def remove_archive_lines(text: str) -> str:
    kept, block = [], 0
    for line in text.splitlines():
        if line.strip() == MARK:
            block = len(OUR_LINES)
            continue
        if block and line.strip() in OUR_LINES:
            block -= 1
            continue
        block = 0
        kept.append(line)
    return "\n".join(kept) + ("\n" if text.endswith("\n") else "")


# ------------------------------------------------------------------ evidence


def cli(env: capacity.Env, command: str) -> str:
    result = env.run(ASTERISK, "-rx", command)
    if result.returncode != 0:
        raise ValueError("asterisk command failed")
    return result.stdout


def read_ledger(path: Path) -> tuple[list[dict], int]:
    """Current admissions and the ledger's limit. Read-only: never creates a file."""
    for suffix in ("-wal", "-shm"):
        if not Path(str(path) + suffix).exists():
            raise ValueError("ledger sidecar missing")
    db = sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        db.execute("BEGIN")
        runtime = db.execute("SELECT runtime_generation FROM runtime_state WHERE id=1").fetchone()
        limit = db.execute("SELECT ordinary_limit FROM meta WHERE id=1").fetchone()
        rows = db.execute("SELECT channel_id, ingress, class, state, established_ns, runtime_generation,"
                          " identity_digest FROM admissions").fetchall()
        db.commit()
    finally:
        db.close()
    if not runtime or not runtime[0] or not limit:
        raise ValueError("ledger not reconciled")
    out = []
    for channel, ingress, kind, state, established, generation, identity in rows:
        if generation != runtime[0]:
            raise ValueError("stale ledger generation present")
        out.append({"uniqueid": channel, "ingress": ingress, "class": kind, "state": state,
                    "established_ns": established, "identity": identity})
    return out, int(limit[0])


def parse_channels(text: str) -> dict[str, dict]:
    rows: dict[str, dict] = {}
    for line in text.splitlines():
        if "!" not in line:
            continue
        fields = line.split("!")
        if len(fields) < 14:
            raise ValueError("unexpected channel format")
        uid = fields[-1]
        if uid in rows:
            raise ValueError("duplicate uniqueid")
        rows[uid] = {"channel": fields[0], "context": fields[1], "exten": fields[2], "app": fields[5],
                     "data": fields[6], "callerid": fields[7]}
    return rows


def parse_alinks(text: str) -> dict[str, bool]:
    """{remote: keyed} from RPT_ALINKS; raise if absent or malformed."""
    match = re.search(r"^\s*RPT_ALINKS=(.*)$", text, re.M)
    if not match:
        raise ValueError("RPT_ALINKS unavailable")
    parts = [part for part in match.group(1).strip().split(",") if part]
    if not parts or not parts[0].isdigit() or int(parts[0]) != len(parts) - 1:
        raise ValueError("RPT_ALINKS malformed")
    out: dict[str, bool] = {}
    for part in parts[1:]:
        if len(part) < 3 or part[-1] not in "KU":
            raise ValueError("RPT_ALINKS entry malformed")
        remote = part[:-2]
        if remote in out:
            raise ValueError("duplicate RPT_ALINKS identity")
        out[remote] = part[-1] == "K"
    return out


def archive_epoch(stamp: str, digits: int) -> float | None:
    """Archive stamps are local time; the later reading across a DST change."""
    if len(stamp) != digits or not (stamp.isascii() and stamp.isdigit()):
        return None
    base = datetime.strptime(stamp[:14], "%Y%m%d%H%M%S")
    cents = int(stamp[14:]) / 100 if digits == 16 else 0.0
    return max(time.mktime(base.timetuple()[:8] + (isdst,)) for isdst in (0, 1)) + cents


def read_archive(directory: Path, digits: int, since: float, now: float) -> dict:
    """Last key-up or unkey per remote, keys still open, and whether every day's log is there."""
    day = datetime.fromtimestamp(since).date()
    last_day = datetime.fromtimestamp(now).date()
    if (last_day - day).days >= MAX_ARCHIVE_DAYS:
        return {"complete": False, "missing": [], "last": {}, "open": {}}
    last_key: dict[str, float] = {}
    open_key: dict[str, bool] = {}
    missing = []
    while day <= last_day:
        path = directory / f"{day.year:04d}{day.month:02d}{day.day:02d}.txt"
        if path.parent != directory:
            raise ValueError("archive file outside its folder")
        try:
            with path.open(errors="replace") as handle:
                for line in handle:
                    parts = line.rstrip("\n").split(",")
                    if len(parts) < 2 or parts[1] not in ("RXKEY", "RXUNKEY", "RXUNKEY(T)"):
                        continue
                    if len(parts) < 3 or not parts[2]:
                        raise ValueError("malformed archive RX event")
                    epoch = archive_epoch(parts[0], digits)
                    if epoch is None:
                        raise ValueError("malformed archive RX timestamp")
                    remote = parts[2]
                    last_key[remote] = max(epoch, last_key.get(remote, 0))
                    open_key[remote] = parts[1] == "RXKEY"
        except FileNotFoundError:
            missing.append(path.name)
        day += timedelta(days=1)
    return {"complete": not missing, "missing": missing, "last": last_key, "open": open_key}


def asterisk_uptime(env: capacity.Env) -> int:
    match = re.search(r"System uptime:\s*(\d+)", cli(env, "core show uptime seconds"))
    if not match:
        raise ValueError("uptime unavailable")
    return int(match.group(1))


def live_count(env: capacity.Env) -> dict:
    """The admission service's own status: fresh, answering and reconciled."""
    live = capacity._read_json(env.path(capacity.LIVE_STATUS))
    if (not isinstance(live, dict) or live.get("available") is not True or live.get("reconciled") is not True
            or type(live.get("updated")) is not int or not 0 <= env.clock() - live["updated"] <= LIVE_FRESH
            or type(live.get("connected")) is not int):
        raise ValueError("admission service status unavailable")
    return live


# Whitelist scopes (from the verified exemption list) and the ledger ingresses each covers.
SCOPED_INGRESSES = {"echolink": ("echolink",), "iax": ("public", "iaxrpt", "iax-client")}
SCOPED_ENTRY = re.compile(r"[A-Z0-9][A-Z0-9/_.@:-]{0,39}")


def valid_scoped(value: Any) -> bool:
    return (isinstance(value, dict) and set(value) == set(SCOPED_INGRESSES)
            and all(isinstance(items, list) and len(items) <= 200
                    and all(isinstance(item, str) and SCOPED_ENTRY.fullmatch(item) for item in items)
                    for items in value.values()))


def scoped_digests(scoped: dict) -> set[str]:
    """Ledger identity digests of every whitelisted EchoLink and app station (as listed and in lower case)."""
    found = set()
    for scope, items in scoped.items():
        for ingress in SCOPED_INGRESSES[scope]:
            for item in items:
                for name in {item, item.lower()}:
                    found.add(hashlib.sha256(f"{ingress}:{name}".encode()).hexdigest())
    return found


def identity_matches(digest: Any, remote: str) -> bool:
    return isinstance(digest, str) and hashlib.sha256(f"native:{remote}".encode()).hexdigest() == digest


def snapshot(env: capacity.Env, config: dict) -> dict:
    now = env.clock()
    node = config["node"]
    live = live_count(env)
    admissions, ledger_limit = read_ledger(env.path(LEDGER))
    if ledger_limit != config["limit"]:
        raise ValueError("ledger limit differs from the settings")
    channels = parse_channels(cli(env, "core show channels concise"))
    keyed = parse_alinks(cli(env, f"rpt show variables {node}"))
    uptime = asterisk_uptime(env)
    protected = set(config["protected"]) | set(config["exempt"])
    # Whitelisted EchoLink and app stations: admitted in the "whitelist" class
    # (never counted, so never here), or whitelisted after they connected
    # (matched by their ledger identity). Either way never disconnected.
    whitelisted = scoped_digests(config.get("scoped") or {})
    ordinary = [item for item in admissions if item["class"] == "ordinary"]
    count = len(ordinary)
    tier, threshold = idle_tier(count, config["limit"], config)
    stations, remotes = [], {}
    for item in ordinary:
        channel = channels.get(item["uniqueid"])
        station = {"uniqueid": item["uniqueid"], "ingress": item["ingress"], "channel": None, "remote": None,
                   "connected_seconds": None, "last_rx_seconds_ago": None, "transmitting": None,
                   "activity_reliable": False, "protected_reason": None}
        stations.append(station)
        if item["state"] != "established" or type(item["established_ns"]) is not int:
            station["protected_reason"] = "not_established"
            continue
        station["connected_seconds"] = max(0, int(now - item["established_ns"] / 1e9))
        if item["identity"] in whitelisted:
            station["protected_reason"] = "whitelist"
            continue
        if item["ingress"] != "native":
            station["protected_reason"] = "outbound" if item["ingress"] == "outbound" else "not_a_node_link"
            continue
        if channel is None:
            station["protected_reason"] = "channel_missing"
            continue
        station["channel"] = channel["channel"]
        remote = channel["callerid"]
        station["remote"] = remote
        if not (channel["channel"].startswith("IAX2/") and channel["app"] == "Rpt"
                and channel["data"].split(",")[0] == node):
            station["protected_reason"] = "unexpected_channel"
        elif is_echolink(remote):
            station["protected_reason"] = "echolink"
        elif not STATION.fullmatch(remote or ""):
            station["protected_reason"] = "unverified_identity"
        elif not identity_matches(item["identity"], remote):
            station["protected_reason"] = "identity_mismatch"
        elif is_private(remote):
            station["protected_reason"] = "private_node"
        elif remote in protected:
            station["protected_reason"] = "protected_list"
        remotes.setdefault(remote, []).append(station)
    for group in remotes.values():
        if len(group) != 1:
            for station in group:
                station["protected_reason"] = station["protected_reason"] or "duplicate_remote"
    candidates = [station for station in stations if not station["protected_reason"]]
    archive = None
    if candidates:
        since = min(now - station["connected_seconds"] for station in candidates)
        archive = read_archive(Path(config["archiveDir"]) / node, config["archiveDigits"], since, now)
        for station in candidates:
            remote = station["remote"]
            # The session began under the running Asterisk, so its log covers the whole session.
            reliable = archive["complete"] and uptime >= station["connected_seconds"] and remote in keyed
            station["transmitting"] = bool(keyed.get(remote)) or bool(archive["open"].get(remote))
            last = archive["last"].get(remote)
            start = now - station["connected_seconds"]
            if last is not None and last >= start - 1:
                station["last_rx_seconds_ago"] = min(max(0, int(now - last)), station["connected_seconds"])
            station["activity_reliable"] = bool(reliable)
    ordered = select(stations, threshold)
    return {"node": node, "observed": now, "count": count, "liveCount": live["connected"],
            "limit": config["limit"], "tier": tier, "threshold": threshold, "asteriskUptime": uptime,
            "archiveComplete": None if archive is None else archive["complete"],
            "archiveMissing": None if archive is None else archive["missing"],
            "stations": stations, "ordered": [station["uniqueid"] for station in ordered]}


# ------------------------------------------------------------------ gates


def read_config(env: capacity.Env) -> dict | None:
    """The settings apply wrote: root-owned and not writable by others, or nothing."""
    try:
        descriptor = os.open(env.path(CONFIG), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(descriptor) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                return {"mode": 1, "problem": "untrusted settings file"}
            data = json.load(handle)
    except (OSError, ValueError):
        return {"mode": 1, "problem": "unreadable settings file"}
    keys = {"mode", "node", "limit", "exempt", "tier1", "tier2", "minInterval", "maxPerHour",
            "protected", "archiveDir", "archiveDigits"}
    if isinstance(data, dict) and "scoped" in data:
        if not valid_scoped(data["scoped"]):
            return {"mode": 1, "problem": "invalid settings file"}
        keys = keys | {"scoped"}
    if not isinstance(data, dict) or set(data) != keys or data["mode"] not in (1, 2) \
            or not isinstance(data["node"], str) or not capacity.NODE.fullmatch(data["node"]) \
            or data["archiveDigits"] not in (14, 16) or not isinstance(data["archiveDir"], str):
        return {"mode": 1, "problem": "invalid settings file"}
    data["minInterval"] = max(60, int(data["minInterval"]))
    data["maxPerHour"] = min(30, max(1, int(data["maxPerHour"])))
    return data


def clock_synchronized(env: capacity.Env) -> bool:
    result = env.run("timedatectl", "show", "-p", "NTPSynchronized", "--value")
    return result.returncode == 0 and result.stdout.strip() == "yes"


def lock_held(env: capacity.Env, relative: str) -> bool:
    """True while some process holds a lock on that file (read-only check)."""
    try:
        info = os.stat(env.path(relative))
    except FileNotFoundError:
        return False
    except OSError:
        return True
    device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    try:
        locks = env.path("proc/locks").read_text(encoding="ascii", errors="replace")
    except OSError:
        return True                  # cannot tell: treat as busy
    for line in locks.splitlines():
        fields = line.split()
        if "->" in fields[:2]:
            fields = fields[1:]      # a waiter, shown under the holder
        if len(fields) > 5 and fields[5] == device:
            return True
    return False


def gates(env: capacity.Env, config: dict, snap: dict) -> list[str]:
    blockers = []
    if config.get("mode") != 2:
        blockers.append("monitor_mode")
    if config.get("problem"):
        blockers.append("settings_problem")
    if env.path(PAUSE).exists():
        blockers.append("paused")
    if not clock_synchronized(env):
        blockers.append("clock_not_synchronized")
    if any(lock_held(env, path) for path in BUSY):
        blockers.append("asr_update_running")
    if snap["threshold"] is None:
        blockers.append("below_tier")
    if snap["liveCount"] != snap["count"]:
        blockers.append("ledger_and_service_differ")
    if not snap["ordered"]:
        blockers.append("no_eligible_station")
    return blockers


# ------------------------------------------------------------------ action


class Limiter:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with sqlite3.connect(path, timeout=5) as db:
            db.execute("CREATE TABLE IF NOT EXISTS actions (epoch REAL NOT NULL, uniqueid TEXT NOT NULL,"
                       " remote TEXT, outcome TEXT NOT NULL)")

    def recent(self, now: float, seconds: int = 3600) -> list[float]:
        with sqlite3.connect(self.path, timeout=5) as db:
            return [row[0] for row in db.execute(
                "SELECT epoch FROM actions WHERE epoch>? AND outcome IN ('disconnected','unverified')"
                " ORDER BY epoch DESC", (now - seconds,))]

    def allowed(self, now: float, minimum_interval: int, maximum_hourly: int) -> tuple[bool, str | None]:
        rows = self.recent(now)
        if rows and now - rows[0] < minimum_interval:
            return False, "minimum_interval"
        if len(rows) >= maximum_hourly:
            return False, "hourly_limit"
        return True, None

    def record(self, now: float, uniqueid: str, remote: str | None, outcome: str) -> None:
        with sqlite3.connect(self.path, timeout=5) as db:
            db.execute("INSERT INTO actions VALUES (?,?,?,?)", (now, uniqueid, remote, outcome))


@contextmanager
def action_lock(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield "another_run_active"
            return
        yield None
    finally:
        os.close(descriptor)


def disconnect(env: capacity.Env, snap: dict, *, rebuild, authorize, sleep=time.sleep) -> tuple[str, dict]:
    """Check again, hang up that exact channel, and confirm only it went away."""
    target_id = snap["ordered"][0]
    target = next(station for station in snap["stations"] if station["uniqueid"] == target_id)
    sleep(2)
    fresh = rebuild()
    if not fresh["ordered"] or fresh["ordered"][0] != target_id:
        return "cancelled_recheck", target
    again = next(station for station in fresh["stations"] if station["uniqueid"] == target_id)
    if again["channel"] != target["channel"] or again["remote"] != target["remote"]:
        return "cancelled_identity_changed", target
    before = parse_channels(cli(env, "core show channels concise"))
    if before.get(target_id, {}).get("channel") != target["channel"]:
        return "cancelled_channel_changed", target
    blockers = authorize(fresh)
    if blockers:
        target["recheck_blockers"] = blockers
        return "cancelled_gate_recheck", target
    others = set(before) - {target_id}
    cli(env, f"channel request hangup {target['channel']}")
    # app_rpt drops the link at once; the IAX channel itself takes about ten seconds to go.
    for _ in range(HANGUP_WAIT):
        sleep(1)
        after = parse_channels(cli(env, "core show channels concise"))
        if target_id not in after:
            target["other_channels_gone"] = sum(1 for uid in others if uid not in after)
            return "disconnected", target
    return "unverified", target


def journal(env: capacity.Env, row: dict) -> None:
    folder = env.path(STATE_DIR)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder / "actions.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def public(snap: dict, config: dict, blockers: list[str]) -> dict:
    """What the dashboard shows: counts, and in monitor mode who would go (node numbers only)."""
    decisions: dict[str, int] = {}
    for station in snap["stations"]:
        decisions[station["decision"]] = decisions.get(station["decision"], 0) + 1
    by_id = {station["uniqueid"]: station for station in snap["stations"]}
    would = [{"node": by_id[uid]["remote"], "idleMinutes": by_id[uid]["idle_seconds"] // 60,
              "neverTransmitted": by_id[uid]["last_rx_seconds_ago"] is None} for uid in snap["ordered"][:5]]
    return {"mode": MODES.get(config["mode"], "off"), "count": snap["count"], "limit": snap["limit"],
            "tier": snap["tier"], "thresholdMinutes": None if snap["threshold"] is None else snap["threshold"] // 60,
            "archiveComplete": snap["archiveComplete"], "decisions": decisions,
            "eligible": len(snap["ordered"]), "wouldDisconnect": would, "blockers": blockers}


def prune_archive(env: capacity.Env, config: dict) -> None:
    """Keep two weeks of the activity log ASRPlus asked app_rpt to write (only ours)."""
    if config.get("archiveDir") != "/" + ARCHIVE_DIR:
        return
    folder = env.path(ARCHIVE_DIR) / config["node"]
    cutoff = env.clock() - KEEP_ARCHIVE_DAYS * 86400
    try:
        for path in folder.glob("*.txt"):
            if re.fullmatch(r"\d{8}\.txt", path.name) and path.stat().st_mtime < cutoff:
                path.unlink()
    except OSError:
        pass


def final_blockers(env: capacity.Env, fresh: dict, limiter: Limiter) -> list[str]:
    config = read_config(env) or {"mode": 0}
    blockers = gates(env, config, fresh)
    if not blockers:
        ok, why = limiter.allowed(env.clock(), config["minInterval"], config["maxPerHour"])
        if not ok:
            blockers.append("rate_" + why)
    return blockers


def run_once(env: capacity.Env, *, sleep=time.sleep) -> dict:
    """One pass: look, decide, and in enforce mode disconnect at most one station."""
    config = read_config(env)
    if config is None:
        env.path(STATUS).unlink(missing_ok=True)
        return {"mode": "off"}
    row: dict = {"updated": int(env.clock()), "mode": MODES.get(config.get("mode"), "monitor"), "action": None}
    if config.get("problem"):
        row |= {"error": config["problem"], "blockers": ["settings_problem"]}
        capacity._atomic_json(env.path(STATUS), row, 0o644)
        return row
    prune_archive(env, config)
    limiter = Limiter(env.path(STATE_DIR) / "limiter.sqlite3")
    try:
        snap = snapshot(env, config)
    except Exception as error:  # any evidence problem: no action
        row |= {"error": type(error).__name__, "detail": str(error)[:120], "blockers": ["evidence_unavailable"]}
        capacity._atomic_json(env.path(STATUS), row, 0o644)
        return row
    blockers = gates(env, config, snap)
    if not blockers:
        ok, why = limiter.allowed(env.clock(), config["minInterval"], config["maxPerHour"])
        if not ok:
            blockers.append("rate_" + why)
    if not blockers:
        with action_lock(env.path(STATE_DIR) / "action.lock") as busy:
            if busy:
                blockers.append(busy)
            else:
                outcome, target = disconnect(env, snap, rebuild=lambda: snapshot(env, config),
                                             authorize=lambda fresh: final_blockers(env, fresh, limiter),
                                             sleep=sleep)
                stamp = env.clock()
                if outcome in ("disconnected", "unverified"):
                    limiter.record(stamp, target["uniqueid"], target["remote"], outcome)
                journal(env, {"epoch": stamp, "node": config["node"], "outcome": outcome,
                              "remote": target["remote"], "uniqueid": target["uniqueid"],
                              "channel": target["channel"], "tier": snap["tier"], "count": snap["count"],
                              "connected_seconds": target["connected_seconds"],
                              "idle_seconds": target.get("idle_seconds"),
                              "ever_transmitted": target["last_rx_seconds_ago"] is not None,
                              "other_channels_gone": target.get("other_channels_gone"),
                              "recheck_blockers": target.get("recheck_blockers", [])})
                row["action"] = outcome
                if outcome == "disconnected":
                    row["lastDisconnected"] = {"node": target["remote"], "at": int(stamp),
                                               "idleMinutes": (target.get("idle_seconds") or 0) // 60}
                if outcome == "cancelled_gate_recheck":
                    blockers = target["recheck_blockers"]
    row |= public(snap, config, blockers)
    row["disconnected24h"] = len(limiter.recent(env.clock(), 86400))
    previous = capacity._read_json(env.path(STATUS))
    if "lastDisconnected" not in row and isinstance(previous, dict) and isinstance(previous.get("lastDisconnected"), dict):
        row["lastDisconnected"] = previous["lastDisconnected"]
    folder = env.path(STATE_DIR)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    capacity._atomic_json(folder / "latest.json", snap | {"blockers": blockers}, 0o600)
    capacity._atomic_json(env.path(STATUS), row, 0o644)
    return row


# ------------------------------------------------------------------ apply (from capacity apply)


def foreign(env: capacity.Env) -> bool:
    ours = env.path(CONFIG)
    return any(found != ours for pattern in FOREIGN for found in env.root.glob(pattern))


def local_node(env: capacity.Env) -> str:
    if capacity.role(env) == "controller":
        value = capacity._read_json(env.path(capacity.NETWORK))
        for hub in (value.get("hubs") if isinstance(value, dict) else None) or []:
            if isinstance(hub, dict) and hub.get("controller") is True and capacity.NODE.fullmatch(str(hub.get("node", ""))):
                return str(hub["node"])
        return ""
    value = capacity._read_json(env.path(capacity.AGENT_CONFIG))
    node = str(value.get("node", "")) if isinstance(value, dict) else ""
    return node if capacity.NODE.fullmatch(node) else ""


def _turn_off(env: capacity.Env) -> None:
    if env.path(CONFIG).exists():
        env.run("systemctl", "disable", "--now", TIMER)
        env.path(CONFIG).unlink(missing_ok=True)
    env.path(STATUS).unlink(missing_ok=True)


def _remove_lines(env: capacity.Env) -> None:
    """Take the archive lines out again; app_rpt stops logging at its next restart."""
    path = env.path(capacity.RPT_CONF)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    updated = remove_archive_lines(text)
    if updated != text:
        capacity._atomic_bytes(path, updated.encode(), None)


def apply(env: capacity.Env, state: dict, want: dict) -> None:
    """Bring idle disconnect to its settings. Called by capacity apply; never restarts Asterisk."""
    idle = want.get("idle") or clean({})
    info = {"mode": idle["mode"], "problem": "", "archive": ""}
    state["idle"] = info
    if foreign(env):
        info["problem"] = "This node already has its own idle disconnect. It is left as it is."
        info["mode"] = 0
        return
    if idle["mode"] == 0 or want["capacity"] != 1 or state.get("phase") != "installed":
        _turn_off(env)
        _remove_lines(env)
        if idle["mode"] and want["capacity"] == 1:
            info["problem"] = "Waiting for the capacity limit to finish installing."
        return
    node = local_node(env)
    if not node:
        info["problem"] = "This node's number is not known yet."
        _turn_off(env)
        return
    path = env.path(capacity.RPT_CONF)
    text = path.read_text(encoding="utf-8")
    found = archive_info(text, node)
    if found["dir"] is None and not found["problem"]:
        # No activity log yet: ask app_rpt to write one (log only, no audio).
        folder = env.path(ARCHIVE_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        uid = capacity.asterisk_uid(env)
        if uid is not None:
            os.chown(folder, uid, -1)
        os.chmod(folder, 0o700)  # owned by asterisk (above); nobody else needs in
        updated = add_archive_lines(text, node)
        capacity._atomic_bytes(path, updated.encode(), None)
        capacity._mark_changed(env, state)
        found = archive_info(updated, node)
    if found["problem"]:
        info["problem"] = found["problem"]
        _turn_off(env)
        return
    info["archive"] = "asrplus" if found["ours"] else "node"
    payload = {"mode": idle["mode"], "node": node, "limit": want["limit"], "exempt": want["exempt"],
               "tier1": idle["tier1"], "tier2": idle["tier2"], "minInterval": idle["minInterval"],
               "maxPerHour": idle["maxPerHour"], "protected": idle["protected"],
               "scoped": want.get("scoped") or {scope: [] for scope in SCOPED_INGRESSES},
               "archiveDir": found["dir"], "archiveDigits": found["digits"]}
    current = capacity._read_json(env.path(CONFIG))
    if current != payload:
        capacity._atomic_json(env.path(CONFIG), payload, 0o600)
    result = env.run("systemctl", "enable", "--now", TIMER)
    if result.returncode != 0:
        info["problem"] = "The idle disconnect timer could not be started."


def status(env: capacity.Env, state: dict) -> dict | None:
    """The idle part of this node's capacity status. Reads files only."""
    info = state.get("idle") if isinstance(state.get("idle"), dict) else None
    if info is None:
        return None
    view = {"mode": MODES.get(info.get("mode"), "off"), "problem": str(info.get("problem") or "")[:200],
            "archive": info.get("archive") if info.get("archive") in {"asrplus", "node"} else "",
            "paused": env.path(PAUSE).exists(), "live": None}
    live = capacity._read_json(env.path(STATUS))
    if isinstance(live, dict) and type(live.get("updated")) is int and 0 <= env.clock() - live["updated"] <= STATUS_FRESH:
        view["live"] = live
    return view


def clean_view(value: Any) -> dict | None:
    """A member's idle status as the master keeps it: bounded, known fields only."""
    if not isinstance(value, dict):
        return None

    def number(item: Any) -> int | None:
        return item if type(item) is int and 0 <= item <= 1_000_000 else None

    def word(item: Any) -> str:
        return item if isinstance(item, str) and re.fullmatch(r"[a-z0-9_]{1,40}", item) else ""

    view = {"mode": value.get("mode") if value.get("mode") in MODES.values() else "off",
            "problem": str(value.get("problem") or "")[:200],
            "archive": value.get("archive") if value.get("archive") in {"asrplus", "node"} else "",
            "paused": value.get("paused") is True, "live": None}
    live = value.get("live")
    if isinstance(live, dict):
        would = []
        for item in live.get("wouldDisconnect") or []:
            if isinstance(item, dict) and STATION.fullmatch(str(item.get("node", ""))):
                would.append({"node": str(item["node"]), "idleMinutes": number(item.get("idleMinutes")),
                              "neverTransmitted": item.get("neverTransmitted") is True})
        last = live.get("lastDisconnected")
        updated = live.get("updated")
        view["live"] = {
            "updated": updated if type(updated) is int and 0 < updated < 4_102_444_800 else None,
            "mode": live.get("mode") if live.get("mode") in MODES.values() else "off",
            "count": number(live.get("count")), "limit": number(live.get("limit")),
            "tier": word(live.get("tier")), "thresholdMinutes": number(live.get("thresholdMinutes")),
            "eligible": number(live.get("eligible")), "disconnected24h": number(live.get("disconnected24h")),
            "blockers": [word(item) for item in (live.get("blockers") or [])[:12] if word(item)],
            "error": word(live.get("error")) if live.get("error") else "",
            "action": word(live.get("action")) if live.get("action") else "",
            "wouldDisconnect": would[:5],
            "lastDisconnected": {"node": str(last["node"]), "at": last.get("at") if type(last.get("at")) is int
                                 and 0 < last["at"] < 4_102_444_800 else None,
                                 "idleMinutes": number(last.get("idleMinutes"))}
            if isinstance(last, dict) and STATION.fullmatch(str(last.get("node", ""))) else None,
        }
    return view


__all__ = ["apply", "archive_info", "clean", "clean_view", "idle_tier", "run_once", "select", "status"]
