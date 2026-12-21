"""Bounded ASR bridge controls carried over ASRPlus's signed node channel.

ASR remains authoritative: bridge identities and modes come from ASR's own
config file, and the command is handed to the same installed helpers ASR uses.
No caller may supply a helper path or arbitrary argument.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Callable


CONFIG = Path("/etc/allscan-reimagined/config.json")
BRIDGE_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._#:/+-]{0,79}$")
CLIENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 @._#/+:-]{0,47}$")
MODES = frozenset({"dmr", "ysf", "p25", "nxdn", "m17", "zello"})
OPERATIONS = frozenset({"connect", "disconnect", "kick", "mode"})

HELPERS = {
    "dmr": "/usr/local/sbin/allscan-reimagined-bridge-control",
    "ysf": "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
    "p25": "/usr/local/sbin/allscan-reimagined-p25-bridge-control",
    "nxdn": "/usr/local/sbin/allscan-reimagined-nxdn-bridge-control",
    "m17": "/usr/local/sbin/allscan-reimagined-m17-bridge-control",
}
MODE_HELPER = "/usr/local/sbin/allscan-reimagined-net-bridge-mode-control"
KICK_HELPER = "/usr/local/sbin/allscan-reimagined-global-ban"


class BridgeControlError(ValueError):
    """A bridge request is not one of ASR's bounded controls."""


def _mode(bridge: dict) -> str:
    mode = str(bridge.get("mode", "")).lower()
    if mode in MODES:
        return mode
    card = str(bridge.get("cardType", "")).lower()
    candidate = card.removesuffix("_net")
    return candidate if candidate in MODES else ""


def load_bridges(path: Path = CONFIG) -> dict[str, dict]:
    """Return ASR's configured bridges, keyed by stable bridge id."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BridgeControlError("ASR bridge configuration is unavailable") from error
    rows = payload.get("bridges") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise BridgeControlError("ASR bridge configuration is invalid")
    result = {}
    for row in rows:
        bridge_id = str(row.get("id", "")) if isinstance(row, dict) else ""
        if BRIDGE_ID.fullmatch(bridge_id) and _mode(row):
            result[bridge_id] = row
    return result


def clean_request(command: dict) -> dict:
    """Validate the signed command's bridge-specific fields."""
    operation = str(command.get("operation", "")).lower()
    bridge_id = str(command.get("bridgeId", "")).lower()
    destination = str(command.get("destination", "")).strip()
    client = str(command.get("client", "")).strip()
    mode = str(command.get("bridgeMode", "")).lower()
    if operation not in OPERATIONS or not BRIDGE_ID.fullmatch(bridge_id):
        raise BridgeControlError("invalid bridge control request")
    if operation == "connect" and not DESTINATION.fullmatch(destination):
        raise BridgeControlError("invalid bridge destination")
    if operation != "connect" and destination:
        raise BridgeControlError("bridge destination is not allowed for this action")
    if operation == "kick" and not CLIENT.fullmatch(client):
        raise BridgeControlError("invalid bridge client identity")
    if operation != "kick" and client:
        raise BridgeControlError("bridge client is not allowed for this action")
    if operation == "mode" and mode not in MODES - {"zello"}:
        raise BridgeControlError("invalid Net Bridge mode")
    if operation != "mode" and mode:
        raise BridgeControlError("bridge mode is not allowed for this action")
    return {"operation": operation, "bridgeId": bridge_id, "destination": destination,
            "client": client, "bridgeMode": mode}


def arguments(request: dict, bridge: dict, actor: str) -> list[str]:
    """Build only documented ASR helper invocations."""
    operation, bridge_id = request["operation"], request["bridgeId"]
    mode = _mode(bridge)
    actor = re.sub(r"[^A-Za-z0-9_.@+-]", "_", actor)[:80] or "unknown"
    if operation == "mode":
        return [MODE_HELPER, "--mode", request["bridgeMode"]]
    if operation == "kick":
        return [KICK_HELPER, "kick", request["client"], mode, "--actor", actor]
    if mode == "zello":
        raise BridgeControlError("Zello link state uses ASR's AllStar link control")
    if mode == "m17":
        if operation == "disconnect":
            return [HELPERS[mode], "--bridge", bridge_id, "--user", actor, "disconnect"]
        match = re.fullmatch(r"([A-Z0-9-]{1,16})[- ]([A-Z])", request["destination"].upper())
        if not match:
            raise BridgeControlError("M17 destination must include reflector and module")
        return [HELPERS[mode], "--bridge", bridge_id, "--user", actor, "connect",
                "--reflector", match.group(1), "--module", match.group(2)]
    if mode in {"p25", "nxdn"}:
        args = [HELPERS[mode], operation, bridge_id]
        if operation == "connect":
            args.append(request["destination"])
        return args + ["--user", actor]
    flag = "--connect" if operation == "connect" else "--disconnect"
    args = [HELPERS[mode], flag, bridge_id]
    if operation == "connect":
        args.append(request["destination"])
    return args + ["--user", actor]


def execute(command: dict, *, config_path: Path = CONFIG,
            runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> dict:
    """Validate against current ASR config, then run one bounded ASR helper."""
    try:
        request = clean_request(command)
        bridges = load_bridges(config_path)
        bridge = bridges.get(request["bridgeId"])
        if bridge is None:
            raise BridgeControlError("bridge is not configured in ASR")
        argv = arguments(request, bridge, str(command.get("actor", "unknown")))
        result = runner(argv, capture_output=True, text=True, timeout=45, check=False)
        output = (result.stdout or result.stderr or "").strip()[:300]
        payload = None
        for line in reversed((result.stdout or "").splitlines()):
            try:
                candidate = json.loads(line)
            except ValueError:
                continue
            if isinstance(candidate, dict):
                payload = candidate
                break
        ok = result.returncode == 0 and (payload is None or payload.get("ok") is not False)
        return {"ok": ok, "exitCode": result.returncode,
                "message": str((payload or {}).get("message") or (payload or {}).get("error") or output)[:300]}
    except BridgeControlError as error:
        return {"ok": False, "exitCode": 2, "message": str(error)}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"ok": False, "exitCode": 75, "message": f"bridge control result is uncertain: {error}"[:300]}


__all__ = ["BridgeControlError", "clean_request", "execute", "load_bridges"]
