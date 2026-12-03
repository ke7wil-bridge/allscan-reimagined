#!/usr/bin/env python3
"""Restricted local vendor command adapter. No raw vendor output is public."""
from __future__ import annotations
import json
import fcntl
from contextlib import contextmanager
import grp
import math
import os
import re
import stat
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

STATUS = Path("/run/beacon-link/status.json")
CONFIG = Path("/etc/allscan-reimagined/config.json")
BINARY = Path("/usr/local/bin/beacon-link")
SOCKET = Path("/run/beacon-link/control.sock")

class ControlError(RuntimeError):
    pass

@contextmanager
def transport_lock(path=Path("/run/lock/allscan-reimagined-fixed-bridge/recovery.lock")):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ControlError("Unsafe Beacon transport lock.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)

def secure_json(path: Path, *, settings_config: bool = False) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        # Canonical ASR Settings config is root:web-group 0664; live
        # runtime status and the installation record remain root-only writable.
        allowed_group = False
        if settings_config and st.st_mode & 0o020:
            try:
                allowed_group = grp.getgrgid(st.st_gid).gr_name in ("www-data", "apache", "http")
            except KeyError:
                pass
        forbidden = 0o002 if allowed_group else 0o022
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & forbidden or st.st_nlink != 1:
            raise ControlError("Untrusted Beacon configuration or status.")
        raw = f.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ControlError("Beacon status exceeds safe size.")
        data = json.loads(raw)
    if not isinstance(data, dict):
        raise ControlError("Invalid Beacon status.")
    return data

def command_args(request: dict, config: dict) -> list[str]:
    if set(request) - {"bridgeId","verb","callsign","direction","gainDb"}:
        raise ControlError("Invalid Beacon request fields.")
    bridge_id = request.get("bridgeId")
    matches = [b for b in config.get("bridges", []) if isinstance(b, dict) and b.get("mode") == "beacon"]
    if len(matches) != 1 or matches[0].get("id") != bridge_id or bridge_id != "beacon" or matches[0].get("cardType","standard") != "standard":
        raise ControlError("Configured Beacon bridge not found.")
    verb = request.get("verb")
    if verb in ("connect","disconnect","bans"):
        return [verb]
    if verb == "kick":
        call = request.get("callsign")
        if not isinstance(call, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9/.-]{1,31}", call) or not re.search(r"[A-Z]",call):
            raise ControlError("Invalid exact Beacon callsign.")
        if call == str(config.get("callsign","")).upper():
            raise ControlError("Local station identity is protected.")
        return [verb,call]
    if verb == "gain":
        direction, gain = request.get("direction"), request.get("gainDb")
        if direction not in ("in","out") or type(gain) not in (int,float) or not math.isfinite(gain) or not -20 <= gain <= 12 or gain*2 != round(gain*2):
            raise ControlError("Invalid Beacon gain; use -20 to +12 dB in half-dB steps.")
        # ASR inbound means room toward AllStar; vendor calls that out.
        return ["gain", "out" if direction == "in" else "in", str(gain)]
    raise ControlError("Unsupported Beacon control.")

def vendor_call(args: list[str]) -> dict:
    st = BINARY.lstat()
    sock = SOCKET.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022 or not stat.S_ISSOCK(sock.st_mode) or sock.st_uid != 0 or sock.st_mode & 0o007:
        raise ControlError("Beacon command endpoint is unavailable or insecure.")
    result = subprocess.run([str(BINARY),"ctl",*args],capture_output=True,text=True,timeout=15,check=False)
    try:
        reply = json.loads(result.stdout)
    except ValueError:
        raise ControlError("Beacon command returned no valid acknowledgment.")
    if not isinstance(reply,dict) or result.returncode or reply.get("ok") is not True:
        if isinstance(reply,dict) and reply.get("error") == "not_allowed":
            raise ControlError("Beacon room moderation is not authorized.")
        raise ControlError("Beacon rejected the command.")
    return reply

def valid_status(config: dict, status: dict, now: float) -> bool:
    try:
        stamp = datetime.fromisoformat(status["heartbeat"].replace("Z","+00:00")).timestamp()
        return (type(status["schema"]) is int and status["schema"] == 1 and -2 <= now-stamp <= 5
                and status["runtime"]["running"] is True and status["runtime"]["name"] == "beacon-link"
                and status["bridge"]["kind"] == "allstar"
                and str(status["bridge"]["target"]) == str(config["node"]))
    except (KeyError,TypeError,ValueError,AttributeError):
        return False

def control(request: dict, *, config: dict | None = None,
            status_reader: Callable[[],dict] = lambda: secure_json(STATUS),
            caller: Callable[[list[str]],dict] = vendor_call,
            clock: Callable[[],float] = time.time,
            sleeper: Callable[[float],None] = time.sleep) -> dict:
    config = secure_json(CONFIG, settings_config=True) if config is None else config
    args = command_args(request,config)
    before = status_reader()
    if not valid_status(config,before,clock()):
        raise ControlError("Beacon status is stale or belongs to another node.")
    verb = args[0]
    if verb == "kick":
        roster = before.get("participants",{})
        if roster.get("authoritative") is not True or not any(isinstance(r,dict) and r.get("type") == "user" and r.get("this_bridge") is not True and str(r.get("callsign","")).upper() == args[1] for r in roster.get("list",[])):
            raise ControlError("Exact current Beacon participant not found.")
    reply = caller(args)
    if verb in ("connect","disconnect","gain"):
        for _ in range(10):
            sleeper(0.5)
            after = status_reader()
            if not valid_status(config,after,clock()):
                continue
            bridge = after["bridge"]
            if verb == "connect" and bridge.get("connected") is True and bridge.get("held") is False:
                break
            if verb == "disconnect" and bridge.get("connected") is False and bridge.get("held") is True:
                break
            if verb == "gain" and after.get("audio",{}).get(args[1],{}).get("gain_db") == float(args[2]):
                break
        else:
            raise ControlError("Beacon acknowledged the command, but status has not confirmed it.")
    # Native moderation is room-scoped; do not imply Global Ban or verified removal.
    if verb == "bans":
        # Beacon v1.1.2 returns "banned"; retain the earlier fixture/compatibility shape.
        rows = reply.get("banned", reply.get("bans"))
        if not isinstance(rows,list):
            raise ControlError("Beacon ban list format is not recognized.")
        bans = []
        for row in rows:
            call = row.get("callsign") if isinstance(row,dict) else row
            if isinstance(call,str) and re.fullmatch(r"[A-Z0-9][A-Z0-9/.-]{1,31}",call):
                bans.append(call)
        return {"ok":True,"bans":sorted(set(bans)),"message":"Beacon room ban list loaded."}
    return {"ok":True,"message":f"Beacon room {verb} " + ("confirmed." if verb in ("connect","disconnect","gain") else "accepted by QSO One.")}
