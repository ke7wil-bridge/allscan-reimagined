#!/usr/bin/env python3
"""Accept bounded authenticated M17-origin telemetry, one JSON row at a time."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time

from common import CALLSIGN, HISTORY_SECONDS, load_settings

ROOT = Path("/var/lib/asrplus-origin")
NAME = "evidence.json"
MAX_MESSAGE = 32768
EVENT_KEYS = {"callsign", "start", "end", "current", "relayStart", "relayEnd"}


def check_event(row, now):
    if not isinstance(row, dict) or set(row) != EVENT_KEYS:
        raise ValueError("invalid event")
    if not isinstance(row["callsign"], str) or not CALLSIGN.fullmatch(row["callsign"]):
        raise ValueError("invalid callsign")
    if type(row["current"]) is not bool or not all(
            type(row[key]) is int for key in ("start", "end", "relayStart", "relayEnd")):
        raise ValueError("invalid event types")
    if not (0 < row["start"] <= now + 2 and now - row["start"] <= HISTORY_SECONDS
            and abs(row["start"] - row["relayStart"]) <= 2):
        raise ValueError("invalid event time")
    if row["current"]:
        if row["end"] != 0 or row["relayEnd"] != 0:
            raise ValueError("invalid current event")
    elif not (row["start"] < row["end"] <= now + 2
              and row["relayStart"] < row["relayEnd"] <= now + 2
              and abs(row["end"] - row["relayEnd"]) <= 2):
        raise ValueError("invalid completed event")


def validate(raw, now, site):
    if len(raw) > MAX_MESSAGE:
        raise ValueError("message too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {
            "schema", "origin", "bridge", "relay", "generated", "events"}:
        raise ValueError("invalid envelope")
    if data["schema"] != 1 or any(data[k] != site[k] for k in ("origin", "bridge", "relay")):
        raise ValueError("invalid identity")
    if type(data["generated"]) is not int or not -2 <= now - data["generated"] <= 8:
        raise ValueError("stale message")
    if not isinstance(data["events"], list) or len(data["events"]) > 51:
        raise ValueError("invalid event list")
    for row in data["events"]:
        check_event(row, now)
    if sum(row["current"] for row in data["events"]) > 1:
        raise ValueError("multiple current events")
    return data


def store(data, root=ROOT):
    descriptor, temporary = tempfile.mkstemp(prefix=".origin-", dir=root)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(data, handle)
            os.fchmod(handle.fileno(), 0o640)  # the collector runs as root; the folder group may read
        os.replace(temporary, root / NAME)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def receive(stream, site, root=ROOT, clock=time.time, monotonic=time.monotonic):
    previous = None
    count = 0
    for raw in stream:
        arrived = monotonic()
        if previous is not None and arrived - previous < 0.1:
            raise ValueError("message rate exceeded")
        previous = arrived
        store(validate(raw.rstrip(b"\r\n"), int(clock()), site), root)
        count += 1
    return count


if __name__ == "__main__":
    try:
        receive(sys.stdin.buffer, load_settings())
    except (OSError, ValueError, TypeError, KeyError):
        raise SystemExit(2)
