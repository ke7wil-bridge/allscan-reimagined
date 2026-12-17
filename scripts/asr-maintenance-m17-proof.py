"""Read-only exact M17 command completion predicate for future admission.

This is deliberately not an admission or auto-recovery route. Queue
consumption is necessary, but only a fresh matching terminal protocol
state establishes successful completion. A discarded command, prior
process, or partial link cannot clear a durable operation.
"""
import math
import os
from pathlib import Path
import re
import stat
import time
import json

BRIDGE = re.compile(r"[a-z][a-z0-9_-]{1,31}")
COMMAND = re.compile(r"[a-f0-9]{1,32}")
RUNTIME = Path("/run/allscan-reimagined-m17")


def verified(state, bridge, command, created_ns, action, target, *, now=None):
    now = time.time() if now is None else now
    if (not isinstance(state, dict) or not isinstance(bridge,str) or not BRIDGE.fullmatch(bridge)
            or not isinstance(command,str) or not COMMAND.fullmatch(command)
            or type(created_ns) is not int or created_ns <= 0
            or action not in ("connect","disconnect")):
        return False
    receipt = state.get("commandReceipt")
    if receipt != {"commandId":command,"createdNs":created_ns,"action":action,"disposition":"consumed"}:
        return False
    updated = state.get("updatedEpoch")
    started = state.get("connectorStartedNs")
    if (state.get("schema") != 1 or state.get("bridgeId") != bridge
            or state.get("audioReady") is not True
            or type(started) is not int or not 0 < started < created_ns
            or type(updated) not in (int,float) or not math.isfinite(updated)
            or not 0 <= now-updated <= 5
            or updated*1e9 < created_ns):
        return False
    if action == "disconnect":
        return (target is None and state.get("linkState") == "disconnected"
                and state.get("digitalLinked") is False and state.get("allstarLinked") is False
                and state.get("requestedTarget") is None and state.get("confirmedTarget") is None)
    if not isinstance(target,dict) or set(target) != {"reflector","module"}:
        return False
    def matches(value):
        return isinstance(value,dict) and all(value.get(key)==val for key,val in target.items())
    return (state.get("linkState") == "linked" and state.get("digitalLinked") is True
            and state.get("allstarLinked") is True and matches(state.get("requestedTarget"))
            and matches(state.get("confirmedTarget")))


def read_state(bridge):
    if not isinstance(bridge,str) or not BRIDGE.fullmatch(bridge):
        raise ValueError("Invalid M17 bridge")
    for directory in (RUNTIME,*RUNTIME.parents):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Untrusted M17 runtime directory")
    path = RUNTIME / (bridge+".state.json")
    fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or info.st_nlink != 1 or info.st_size > 65536):
            raise PermissionError("Untrusted M17 runtime state")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized M17 runtime state")
    return json.loads(raw)
