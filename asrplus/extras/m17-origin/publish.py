#!/usr/bin/env python3
"""Send who spoke on this relay node's M17 bridge to the dashboard node.

Sends nothing unless the bridge state and ASR's own connection data agree.
Settings: /etc/asrplus/m17-origin.json (see ../README.md).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import tempfile
import threading
import time

from common import CALLSIGN, HISTORY_SECONDS, load_settings, read_trusted_json

RUN = Path("/run")
HISTORY = Path("/var/lib/asrplus-origin/publish-history.json")


def matches(event, row, current):
    start, end = event["start"], event["end"]
    begun = int(row.get("started_epoch") or 0)
    ended = int(row.get("event_epoch") or 0)
    if not start or not begun or abs(start - begun) > 2:
        return False
    return current or bool(end and ended and abs(end - ended) <= 2 and min(end, ended) > max(start, begun))


def identity(value):
    value = re.sub(r"-(?:[0-9]{1,2}|[A-Z])$", "", str(value or "").strip().upper())
    return value if CALLSIGN.fullmatch(value) else ""


def build(raw, cache, now, site):
    """The corroborated events, newest evidence only."""
    node = cache.get("current", {}).get(site["relay"], {})
    if not isinstance(node, dict) or not -1 <= now - float(cache.get("updated") or 0) <= 5:
        return []
    if raw.get("bridgeId") != "m17_" + site["bridge"] or not -1 <= now - float(raw.get("updatedEpoch") or 0) <= 4:
        return []
    links = node.get("remote_nodes", [])
    if isinstance(links, dict):
        links = list(links.values())
    established = {str(r.get("node")) for r in links
                   if isinstance(r, dict) and str(r.get("link", "")).lower() == "established"}
    if not {site["origin"], *site["requires"]} <= established:
        return []
    events = []

    def add(who, start, end, current, rows):
        who, start, end = identity(who), int(start or 0), int(end or 0)
        if not who or not 0 < start <= now + 1 or now - start > HISTORY_SECONDS:
            return
        if not current and not start < end <= now + 1:
            return
        event = {"callsign": who, "start": start, "end": end, "current": current}
        eligible = [r for r in rows if isinstance(r, dict) and matches(event, r, current)]
        if len(eligible) == 1 and str(eligible[0].get("node")) == site["origin"]:
            event["relayStart"] = int(eligible[0]["started_epoch"])
            event["relayEnd"] = 0 if current else int(eligible[0]["event_epoch"])
            events.append(event)

    talking = (raw.get("digitalLinked") is True and raw.get("allstarLinked") is True
               and raw.get("linkState") == "linked" and type(raw.get("streamId")) is int
               and raw["streamId"] > 0 and raw.get("talker")
               and -1 <= now - float(raw.get("inboundAudioEpoch") or 0) <= 2)
    if talking:
        add(raw.get("talker"), raw.get("inboundStartEpoch"), 0, True, [node.get("current_talker")])
    for row in raw.get("recentTalkers") or []:
        if isinstance(row, dict):
            add(row.get("callsign"), row.get("startEpoch"), row.get("eventEpoch"), False,
                node.get("last_talkers") or [])
    return events


def web_uid() -> list:
    try:
        return [pwd.getpwnam("www-data").pw_uid]
    except KeyError:
        return []


def state_file(site, run=RUN):
    return run / "allscan-reimagined-m17" / ("m17_%d.state.json" % int(site["bridge"]))


def cache_file(site, run=RUN):
    return run / "allscan-reimagined" / ("astapi-%d.json" % int(site["relay"]))


def write_private(path: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".publish-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def build_payload(site, now, run=RUN, history=HISTORY):
    raw = read_trusted_json(state_file(site, run), 65536)
    cache = read_trusted_json(cache_file(site, run), 131072, tuple(web_uid()))
    events = build(raw, cache, now, site)
    try:
        old = json.loads(history.read_text())
    except (OSError, ValueError):
        old = []
    kept = {(r["callsign"], r["start"], r["end"]): r for r in old
            if isinstance(r, dict) and not r.get("current") and 0 <= now - r["start"] <= HISTORY_SECONDS}
    kept.update({(r["callsign"], r["start"], r["end"]): r for r in events if not r["current"]})
    completed = sorted(kept.values(), key=lambda r: r["end"], reverse=True)[:50]
    write_private(history, json.dumps(completed).encode())
    return {"schema": 1, "origin": site["origin"], "bridge": site["bridge"], "relay": site["relay"],
            "generated": now, "events": [r for r in events if r["current"]] + completed}


def ssh_argv(ssh: dict) -> list:
    return ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + ssh["knownHostsFile"],
            "-o", "HostKeyAlias=" + ssh["hostKeyAlias"], "-o", "ClearAllForwardings=yes",
            "-o", "RequestTTY=no", "-o", "PermitLocalCommand=no", "-o", "ConnectTimeout=3",
            "-i", ssh["identityFile"], "-l", ssh["user"], "--", ssh["host"]]


def stream(site, stop, popen=subprocess.Popen, run=RUN, history=HISTORY) -> None:
    child = popen(ssh_argv(site["ssh"]), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        next_run = time.monotonic()
        while not stop.is_set():
            try:
                payload = build_payload(site, int(time.time()), run, history)
            except (OSError, ValueError, KeyError, TypeError):
                payload = None  # no fresh evidence: send nothing rather than guess
            if payload is not None:
                child.stdin.write((json.dumps(payload, separators=(",", ":")) + "\n").encode())
                child.stdin.flush()
            if child.poll() is not None:
                raise RuntimeError("receiver exited")
            next_run += 1
            stop.wait(max(0, next_run - time.monotonic()))
    finally:
        if child.stdin:
            child.stdin.close()
        child.terminate()
        child.wait(timeout=5)


def main() -> int:
    site = load_settings()
    if "ssh" not in site:
        raise SystemExit("settings have no ssh section")
    stop = threading.Event()
    while True:
        try:
            stream(site, stop)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print("m17 origin stream stopped:", type(error).__name__, flush=True)
        stop.wait(2)


if __name__ == "__main__":
    raise SystemExit(main())
