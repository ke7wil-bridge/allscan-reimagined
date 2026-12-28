#!/usr/bin/env python3
"""Live updates: on by default (the operator can switch them off), master only, read-only.

Without them the master learns who is talking or linked on a member when it next
asks for that member's status (every two seconds at best). With them on, the master
also keeps one extra, read-only connection open to each member over the same
pinned SSH key. The member sends its talker list the moment it changes, and
once a second as a heartbeat, so the dashboard follows a talker within a
fraction of a second instead of waiting for the next status request.

The talker list travels this way, and one full status the moment the links or the
current talker change or a connect/disconnect command has just run. Commands and
settings still use signed requests, and the dashboard falls back to status
requests on its own if the live connection drops. Nothing here changes a node.

Member side: `stream` (called from the agent's `talkers-stream` request).
Master side: `master_frame` (check and clean one received frame) and the
on/off switch in /etc/asrplus/fast-talkers.json.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import asrplus_capacity as capacity
import asrplus_capacity_network as capnet

SETTINGS = "etc/asrplus/fast-talkers.json"
SETTINGS_PATH = Path("/" + SETTINGS)
FAST_ROOT = Path("/var/lib/asrplus/fast-talkers")
HEARTBEAT_SECONDS = 1.0
POLL_SECONDS = 0.1
MAX_STREAM_SECONDS = 600       # the master simply reconnects
MAX_SKEW_SECONDS = 5           # member clock may run this far ahead of the master's
MAX_FRAME_BYTES = 256 * 1024
MAX_STATUS_BYTES = 1024 * 1024
STATUS_MIN_SECONDS = 0.5   # at most two full statuses a second, even in a busy net
LINK_BURST_STEP = 0.2      # that close together (they are built one at a time, so never faster than the node can)
LINK_BURST_SECONDS = 5.0   # after a link command, keep sending the status until the link has settled
HARD_STOP_SECONDS = MAX_STREAM_SECONDS + 30  # a stuck feed is killed even if a write blocks
REFUSE_MARKER = Path("/etc/asrplus/no-fast-feed")  # a member can always opt out by creating this
NODE = re.compile(r"[0-9]{3,10}")
SNAPSHOT_KEYS = ("current_talker", "last_talkers", "talker_source_epoch", "talker_authority",
                 "talker_sequence")


class FastError(capacity.CapacityError):
    pass


def is_on(path: Path | None = None) -> bool:
    """On unless the operator switched it off. A file that cannot be read means off."""
    try:
        value = json.loads((path or SETTINGS_PATH).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return True  # never changed by the operator: the default
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get("on") is True


def enabled(env: capnet.Env) -> bool:
    return is_on(env.path(SETTINGS))


def save(env: capnet.Env, *, on: Any, actor: str = "") -> dict:
    if type(on) is not bool:
        raise FastError("Live updates must be on or off.")
    capnet.network(env)  # refuses on a node that is not part of a network
    capacity._atomic_json(env.path(SETTINGS), {"on": on, "changedBy": str(actor)[:80],
                                               "changedAt": int(env.clock())}, 0o600)
    return overview(env) | {"message": "Live updates are on. The dashboard follows talkers and links as they change."
                            if on else "Live updates are off. The dashboard uses the normal status requests."}


def overview(env: capnet.Env) -> dict:
    net = capnet.network(env)
    on = enabled(env)
    now = int(env.clock())
    nodes = []
    for hub in net.members():
        frame = _read(env.path("var/lib/asrplus/fast-talkers") / f"{hub.id}.json")
        seen = frame.get("observed_epoch_ms")
        age = now - seen // 1000 if type(seen) is int and seen > 0 else None
        nodes.append({"id": hub.id, "name": hub.label,
                      "live": bool(on and age is not None and 0 <= age <= 4)})
    return {"ok": True, "on": on, "nodes": nodes}


def _read(path: Path) -> dict:
    value = capacity._read_json(path)
    return value if isinstance(value, dict) else {}


# --- member side -----------------------------------------------------------------

def snapshot_frame(raw: Any, node: str, now_ms: int) -> dict:
    """One frame from the member's talker watcher file; unavailable if it is missing or stale."""
    frame = {"schema": 1, "node": node, "observed_epoch_ms": now_ms,
             "snapshot": {"talker_authority": "unavailable"}}
    if not isinstance(raw, dict) or raw.get("healthy") is not True or raw.get("talker_authority") != "asr":
        return frame
    try:
        if not -2 <= now_ms // 1000 - int(float(raw["updated_epoch"])) <= 12:
            return frame
    except (KeyError, TypeError, ValueError, OverflowError):
        return frame
    kept = {key: raw[key] for key in SNAPSHOT_KEYS if key in raw}
    if not isinstance(kept.get("current_talker"), dict) or not isinstance(kept.get("last_talkers"), list):
        return frame
    kept["last_talkers"] = kept["last_talkers"][:25]
    kept["talker_authority"] = "asr"
    frame["snapshot"] = kept
    return frame


def link_signature(cache_path: Path, node: str) -> str:
    """Who is linked to this node, from ASR's own live cache (ignores clocks and counters)."""
    try:
        local = json.loads(cache_path.read_text(encoding="utf-8"))["current"][node]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return links_of(local) if isinstance(local, dict) and "remote_nodes" in local else ""


def links_of(local: dict) -> str:
    """The same signature from one node's entry in ASR's cache."""
    rows = local.get("remote_nodes")
    pairs = rows.items() if isinstance(rows, dict) else enumerate(rows) if isinstance(rows, list) else ()
    kept = sorted((str(row.get("node", index)), str(row.get("direction", "")), str(row.get("mode", "")),
                   str(row.get("link", row.get("state", "")))) for index, row in pairs if isinstance(row, dict))
    return json.dumps(kept)


def watcher_links(path: Path) -> str:
    """The link signature the talker watcher keeps (a Docker node's ASR cache is inside a container)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("links", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def link_burst(event: Path, now: float, step: float = LINK_BURST_STEP) -> str:
    """Changes every `step` seconds for a few seconds after a link command, then goes quiet.

    ASR's cache can lag behind Asterisk, and a new link takes a moment to come up. Each change
    makes the feed send one fresh full status, read from Asterisk itself.
    """
    try:
        changed = event.stat().st_mtime
    except OSError:
        return ""
    age = now - changed
    return f"{changed}:{int(age / step)}" if 0 <= age < LINK_BURST_SECONDS else ""


def stream(path: Path, node: str, *, clock: Callable[[], float] = time.time,
           sleep: Callable[[float], None] = time.sleep, seconds: float = MAX_STREAM_SECONDS,
           links: Callable[[], str] | None = None, status: Callable[[], dict] | None = None,
           hurry: Callable[[], bool] | None = None,
           ) -> Iterator[str]:
    """Yield one JSON line when the talker file changes, and at least once a second.

    With `links` and `status`, also yield a full status frame (the same status a
    status request returns) when the set of links or the current talker changes,
    at most twice a second, so the node tables follow without waiting for the
    next status request. While `hurry` says a link command has just run, they may
    follow each other faster.
    """
    started = clock()
    last_sent, last_key = 0.0, None
    last_status, status_key = 0.0, None
    build = {"thread": None, "line": None}  # the status is built beside the loop, never in its way

    def build_status():
        try:
            line = json.dumps({"schema": 1, "kind": "status", "node": node, "status": status()},
                              sort_keys=True)
        except Exception:  # a status that cannot be built now is simply skipped
            line = ""
        build["line"] = line if len(line) <= MAX_STATUS_BYTES else ""

    while clock() - started < seconds:
        if build["thread"] is not None and not build["thread"].is_alive():
            build["thread"] = None
            if build["line"]:
                yield build["line"]
            build["line"] = None
        now = clock()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
        frame = snapshot_frame(raw, node, int(now * 1000))
        key = json.dumps(frame["snapshot"], sort_keys=True)
        if key != last_key or now - last_sent >= HEARTBEAT_SECONDS:
            line = json.dumps(frame, sort_keys=True)
            if len(line) <= MAX_FRAME_BYTES:
                yield line
            last_key, last_sent = key, now
        if (links is not None and status is not None and build["thread"] is None
                and now - last_status >= (POLL_SECONDS if hurry and hurry() else STATUS_MIN_SECONDS)):
            wanted = json.dumps([links(), frame["snapshot"].get("current_talker")], sort_keys=True)
            if status_key is None:
                status_key = wanted  # the master's normal requests already cover the start
            elif wanted != status_key:
                last_status, status_key = now, wanted
                build["thread"] = threading.Thread(target=build_status, daemon=True)
                build["thread"].start()
        sleep(POLL_SECONDS)


# --- master side -----------------------------------------------------------------

def status_payload(frame: Any, node: str) -> dict | None:
    """The status inside a status frame for this node, or None when `frame` is not one."""
    if not isinstance(frame, dict) or frame.get("kind") != "status":
        return None
    if (set(frame) != {"schema", "kind", "node", "status"} or frame["schema"] != 1
            or frame["node"] != node or not isinstance(frame["status"], dict)):
        raise ValueError("status frame is not valid")
    return frame["status"]


def master_frame(line: str | dict, node: str, now_ms: int, previous_ms: int,
                 clean: Callable[[Any, bool, int, bool], dict]) -> dict:
    """Check one received line and return the frame the dashboard collector reads.

    `clean(row, current, generated, source_fresh)` is the master's usual talker
    cleaning (the same one the status requests go through), so a live talker row
    looks exactly like one from a status request. Raises ValueError for a frame
    that must not be used.
    """
    if isinstance(line, str) and len(line) > MAX_FRAME_BYTES:
        raise ValueError("frame too large")
    frame = json.loads(line) if isinstance(line, str) else line
    if (not isinstance(frame, dict) or set(frame) != {"schema", "node", "observed_epoch_ms", "snapshot"}
            or frame["schema"] != 1 or frame["node"] != node or not NODE.fullmatch(node)
            or not isinstance(frame["snapshot"], dict) or set(frame["snapshot"]) - set(SNAPSHOT_KEYS)):
        raise ValueError("frame is not valid")
    if now_ms <= previous_ms:
        raise ValueError("frame arrived out of order")
    # The frame's own clock is never trusted; the master stamps when it arrived.
    snapshot = frame["snapshot"]
    out = {"schema": 1, "node": node, "observed_epoch_ms": now_ms, "talker_source_epoch": 0,
           "talker_authority": "unavailable", "current_talker": {}, "last_talkers": [],
           "timing": {"receiver_received_epoch_ms": now_ms}}
    if snapshot.get("talker_authority") != "asr":
        return out
    source = snapshot.get("talker_source_epoch")
    if type(source) not in (int, float) or not 0 < source <= 253402300799:
        return out
    source = int(source)
    generated = now_ms // 1000
    if source - generated > MAX_SKEW_SECONDS or generated - source > 15:
        return out
    source = min(source, generated)
    current, history = snapshot.get("current_talker"), snapshot.get("last_talkers")
    if not isinstance(current, dict) or not isinstance(history, list):
        return out
    fresh = generated - source <= 10
    out["talker_authority"], out["talker_source_epoch"] = "asr", source
    out["current_talker"] = clean(current, True, generated, fresh)
    out["last_talkers"] = [row for row in (clean(item, False, generated, fresh) for item in history[:25]) if row]
    sequence = snapshot.get("talker_sequence")
    if type(sequence) is int and 0 <= sequence < 2**53:
        out["timing"]["talker_sequence"] = sequence
    return out
