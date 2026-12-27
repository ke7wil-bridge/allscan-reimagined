"""Bounded ASR bridge controls carried over ASRPlus's signed node channel.

ASR remains authoritative: bridge identities and modes come from ASR's own
config file, and the command is handed to the same installed helpers ASR uses.
No caller may supply a helper path or arbitrary argument.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from typing import Callable, Optional


CONFIG = Path("/etc/allscan-reimagined/config.json")
BRIDGE_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._#:/+-]{0,79}$")
CLIENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 @._#/+:-]{0,47}$")
CLIENT_ID = re.compile(r"^[0-9]{1,9}$")
# ASR's standalone Kick identity (asr-api.php asr_standalone_kick_command).
NATIVE_IDENTITY = re.compile(r"^[A-Z0-9][A-Z0-9_./-]{0,14}$")
YSF_ID = re.compile(r"^[0-9]{5}$")
MODES = frozenset({"dmr", "ysf", "p25", "nxdn", "m17", "dstar", "zello"})
# D-Star is kick-only: it has no Net Bridge mode or link helper in ASR.
NET_MODES = MODES - {"zello", "dstar"}
NET_CARD_TYPES = frozenset({"dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"})
OPERATIONS = frozenset({"connect", "disconnect", "kick", "mode"})

HELPERS = {
    "dmr": "/usr/local/sbin/allscan-reimagined-bridge-control",
    "ysf": "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
    "p25": "/usr/local/sbin/allscan-reimagined-p25-bridge-control",
    "nxdn": "/usr/local/sbin/allscan-reimagined-nxdn-bridge-control",
    "m17": "/usr/local/sbin/allscan-reimagined-m17-bridge-control",
}
MANAGED_DMR_HELPER = "/usr/local/sbin/allscan-reimagined-managed-dmr-net-control"
MODE_HELPER = "/usr/local/sbin/allscan-reimagined-net-bridge-mode-control"
# Zello has no remote disconnect: ASR kicks it through the Global Ban helper.
ZELLO_KICK_HELPER = "/usr/local/sbin/allscan-reimagined-global-ban"
GLOBAL_BAN_ROOT = Path("/var/lib/allscan-reimagined/admin")
# Every other bridge is kicked through its own standalone administration adapter.
STANDALONE_KICK_HELPER = "/usr/local/sbin/allscan-reimagined-standalone-admin"
STANDALONE_ROOT = Path("/run/asr-standalone-admin")
STANDALONE_MODES = frozenset({"dmr", "ysf", "p25", "nxdn", "m17", "dstar"})
YSF_RUNTIME = Path("/run/allscan-reimagined-ysf-bridge-control")
MANIFEST_FRESH_SECONDS = 30
STEP_TIMEOUT = 45
# One request can switch the Net Bridge mode and then connect: two helper runs.
MAX_SECONDS = 2 * STEP_TIMEOUT + 10


class BridgeControlError(ValueError):
    """A bridge request is not one of ASR's bounded controls."""


# ASR's own Net Bridge keys: each DMR network is "dmr-<network>" (same pattern as
# scripts/asr-net-bridge-mode-control.py). ASRPlus takes the choices from ASR's
# provisioned bridge cards, never from a list of its own.
NETWORK_RE = re.compile(r"[a-z][a-z0-9]{1,23}")


def net_key(bridge: dict) -> str:
    """ASR's Net Bridge key for a card: dmr-<network> for DMR networks, else the mode."""
    mode = _mode(bridge)
    if mode == "dmr" and str(bridge.get("cardType", "")) == "dmr_net":
        network = str(bridge.get("dmrNetwork") or "tgif").lower()
        return f"dmr-{network}" if NETWORK_RE.fullmatch(network) else "dmr"
    return mode


def active_key(config: dict) -> str:
    """The saved Net Bridge selection as ASR's key (netBridgeMode + netBridgeDmrNetwork)."""
    mode = str(config.get("netBridgeMode", "")).lower()
    if mode == "dmr":
        network = str(config.get("netBridgeDmrNetwork") or "tgif").lower()
        return f"dmr-{network}" if NETWORK_RE.fullmatch(network) else "dmr"
    return mode


def valid_net_key(value: str) -> bool:
    return value in NET_MODES or (value.startswith("dmr-") and bool(NETWORK_RE.fullmatch(value[4:])))


def _mode(bridge: dict) -> str:
    mode = str(bridge.get("mode", "")).lower()
    if mode in MODES:
        return mode
    card = str(bridge.get("cardType", "")).lower()
    candidate = card.removesuffix("_net")
    return candidate if candidate in MODES else ""


def _read_config(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BridgeControlError("ASR bridge configuration is unavailable") from error
    if not isinstance(payload, dict):
        raise BridgeControlError("ASR bridge configuration is invalid")
    return payload


def _bridges(payload: dict) -> dict[str, dict]:
    rows = payload.get("bridges")
    if not isinstance(rows, list):
        raise BridgeControlError("ASR bridge configuration is invalid")
    result = {}
    for row in rows:
        bridge_id = str(row.get("id", "")) if isinstance(row, dict) else ""
        if BRIDGE_ID.fullmatch(bridge_id) and _mode(row):
            result[bridge_id] = row
    return result


def load_bridges(path: Path = CONFIG) -> dict[str, dict]:
    """Return ASR's configured bridges, keyed by stable bridge id."""
    return _bridges(_read_config(path))


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _kick_terms(manifest: dict) -> bool:
    contract = manifest.get("kickContract")
    if contract in {"disconnect-until-reconnect", "local-media-block-until-reconnect"}:
        return manifest.get("kickAllowsImmediateReconnect") is True
    hold = manifest.get("kickHoldSeconds")
    return (contract == "disconnect-hold-v1" and manifest.get("kickAllowsImmediateReconnect") is False
            and type(hold) is int and 30 <= hold <= 3600)


def _standalone_manifest_allows_kick(root: Path, bridge_id: str, mode: str, now: float) -> bool:
    """Mirror asr-api.php asr_runtime_client_admin(): fresh, root-owned, kick-capable."""
    try:
        resolved_root = root.resolve(strict=True)
        path = root / bridge_id / "capabilities.json"
        details = path.lstat()
        if (not stat.S_ISREG(details.st_mode) or details.st_uid != 0 or details.st_mode & 0o022
                or details.st_size < 2 or details.st_size > 65536
                or resolved_root not in path.resolve(strict=True).parents
                or abs(now - details.st_mtime) > MANIFEST_FRESH_SECONDS):
            return False
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(manifest, dict):
        return False
    heartbeat = manifest.get("heartbeatEpoch")
    return (manifest.get("schema") == 1 and manifest.get("bridgeId") == bridge_id
            and manifest.get("mode") == mode and manifest.get("healthy") is True
            and type(heartbeat) is int and heartbeat > 0 and abs(now - heartbeat) <= MANIFEST_FRESH_SECONDS
            and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", str(manifest.get("adapter", ""))) is not None
            and manifest.get("kickClient") is True
            and manifest.get("enforcementEvidence") == "relay-observed-v1"
            and manifest.get("kickRequiresCurrentSession") is True
            and _kick_terms(manifest))


def kick_supported(bridge: dict, *, now: Optional[float] = None,
                   standalone_root: Path = STANDALONE_ROOT,
                   global_ban_root: Path = GLOBAL_BAN_ROOT,
                   executable: Callable[[str], bool] = _executable) -> bool:
    """True only where ASR itself shows Kick for this bridge card."""
    mode = _mode(bridge)
    card_type = str(bridge.get("cardType", "standard"))
    bridge_id = str(bridge.get("id", ""))
    if card_type != "standard" or not BRIDGE_ID.fullmatch(bridge_id):
        return False
    if mode == "zello":
        return (executable(ZELLO_KICK_HELPER)
                and (global_ban_root / "global-bans.list").is_file()
                and (global_ban_root / "asr-timed-bans.json").is_file())
    if mode not in STANDALONE_MODES or not executable(STANDALONE_KICK_HELPER):
        return False
    return _standalone_manifest_allows_kick(
        standalone_root, bridge_id, mode, time.time() if now is None else now)


def clean_request(command: dict) -> dict:
    """Validate the signed command's bridge-specific fields."""
    operation = str(command.get("operation", "")).lower()
    bridge_id = str(command.get("bridgeId", "")).lower()
    destination = str(command.get("destination", "")).strip()
    client = str(command.get("client", "")).strip()
    client_id = str(command.get("clientId", "")).strip()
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
    if client_id and (operation != "kick" or not CLIENT_ID.fullmatch(client_id) or int(client_id) < 1):
        raise BridgeControlError("invalid bridge client ID")
    if operation == "mode" and not valid_net_key(mode):
        raise BridgeControlError("invalid Net Bridge mode")
    if operation != "mode" and mode:
        raise BridgeControlError("bridge mode is not allowed for this action")
    return {"operation": operation, "bridgeId": bridge_id, "destination": destination,
            "client": client, "clientId": client_id, "bridgeMode": mode}


def _ysf_destination(bridge_id: str, destination: str, runtime: Path) -> str:
    """ASR's YSF helper takes a five-digit ID; resolve an exact unique name like asr-api.php."""
    if YSF_ID.fullmatch(destination):
        return destination
    try:
        payload = json.loads((runtime / f"destinations-{bridge_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BridgeControlError("YSF reflector list is not ready on this node") from error
    rows = payload.get("destinations") if isinstance(payload, dict) and payload.get("bridgeId") == bridge_id else None
    matches = {str(row.get("id")) for row in rows if isinstance(row, dict)
               and YSF_ID.fullmatch(str(row.get("id", "")))
               and str(row.get("name", "")).strip().casefold() == destination.casefold()} if isinstance(rows, list) else set()
    if not matches:
        raise BridgeControlError("YSF reflector name or ID was not found")
    if len(matches) > 1:
        raise BridgeControlError("more than one YSF reflector uses that name; use its five-digit ID")
    return matches.pop()


def _kick_argv(request: dict, bridge: dict, actor: str) -> tuple[list[str], str]:
    bridge_id, mode = request["bridgeId"], _mode(bridge)
    identity = request["client"].upper()
    if mode == "zello":
        target = (identity if NATIVE_IDENTITY.fullmatch(identity)
                  else "ZELLO_EXACT_HEX_" + identity.encode("utf-8").hex().upper())
        return [ZELLO_KICK_HELPER, "kick", target, "ZELLO", "--actor", actor], "zello-kick"
    if mode == "dmr":
        identity = re.sub(r"\s+[A-Z]$", "", identity).strip()
    if not NATIVE_IDENTITY.fullmatch(identity):
        raise BridgeControlError("invalid bridge client identity")
    argv = [STANDALONE_KICK_HELPER, "kick", bridge_id, identity, "--actor", actor]
    if mode == "dmr":
        if not request["clientId"]:
            raise BridgeControlError("a current DMR client ID is required")
        argv += ["--client-id", request["clientId"]]
    elif request["clientId"]:
        raise BridgeControlError("bridge client ID is only used for DMR")
    return argv, "standalone-kick"


def _link_argv(request: dict, bridge: dict, actor: str, ysf_runtime: Path) -> list[str]:
    operation, bridge_id = request["operation"], request["bridgeId"]
    mode = _mode(bridge)
    if mode == "zello":
        raise BridgeControlError("Zello link state uses ASR's AllStar link control")
    if str(bridge.get("cardType", "standard")) not in NET_CARD_TYPES:
        raise BridgeControlError("only Net Bridge cards are tuned remotely")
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
    if mode == "dmr" and bridge.get("managedNetControl"):
        # Same managed helper asr-api.php uses for a managed DMR Net Bridge.
        args = [MANAGED_DMR_HELPER, "--bridge", bridge_id]
        return args + (["--connect", request["destination"]] if operation == "connect" else ["--disconnect"])
    flag = "--connect" if operation == "connect" else "--disconnect"
    args = [HELPERS[mode], flag, bridge_id]
    if operation == "connect":
        args.append(_ysf_destination(bridge_id, request["destination"], ysf_runtime)
                    if mode == "ysf" else request["destination"])
    return args + ["--user", actor]


def plan(request: dict, bridge: dict, actor: str, *, active_mode: str = "",
         ysf_runtime: Path = YSF_RUNTIME) -> list[tuple[list[str], str]]:
    """The ordered ASR helper runs for one request; each step is (argv, check)."""
    actor = re.sub(r"[^A-Za-z0-9_.@+-]", "_", actor)[:80] or "unknown"
    operation = request["operation"]
    if operation == "mode":
        return [([MODE_HELPER, "--mode", request["bridgeMode"]], "mode")]
    if operation == "kick":
        return [_kick_argv(request, bridge, actor)]
    steps = []
    mode = _mode(bridge)
    if (operation == "connect" and str(bridge.get("cardType", "")) in NET_CARD_TYPES
            and active_mode != net_key(bridge)):
        # Node 1999 carries one mode at a time: switch first, as asr-api.php does.
        steps.append(([MODE_HELPER, "--mode", net_key(bridge)], "mode"))
    steps.append((_link_argv(request, bridge, actor, ysf_runtime), "link"))
    return steps


def arguments(request: dict, bridge: dict, actor: str) -> list[str]:
    """The final helper invocation for a request (the step that does the action)."""
    return plan(request, bridge, actor, active_mode=net_key(bridge))[-1][0]


def _payload(stdout: str) -> Optional[dict]:
    for line in reversed((stdout or "").splitlines()):
        try:
            candidate = json.loads(line)
        except ValueError:
            continue
        if isinstance(candidate, dict):
            return candidate
    return None


def _step_ok(result: subprocess.CompletedProcess, payload: Optional[dict], check: str) -> bool:
    if result.returncode != 0:
        return False
    if check == "standalone-kick":
        # ASR only reports a Kick done when the adapter verified the removal.
        return (isinstance(payload, dict) and payload.get("ok") is True
                and payload.get("verified") is True and type(payload.get("removed")) is int
                and payload["removed"] >= 1)
    if check == "zello-kick":
        return isinstance(payload, dict) and payload.get("ok") is True
    return payload is None or payload.get("ok") is not False


def execute(command: dict, *, config_path: Path = CONFIG, ysf_runtime: Path = YSF_RUNTIME,
            runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> dict:
    """Validate against current ASR config, then run ASR's own bounded helpers."""
    try:
        request = clean_request(command)
        config = _read_config(config_path)
        bridge = _bridges(config).get(request["bridgeId"])
        if bridge is None:
            raise BridgeControlError("bridge is not configured in ASR")
        if request["operation"] == "mode" and request["bridgeMode"] not in {
                net_key(row) for row in _bridges(config).values()
                if str(row.get("cardType", "")) in NET_CARD_TYPES}:
            raise BridgeControlError("that Net Bridge mode is not installed in ASR on this node")
        if request["operation"] == "kick" and not kick_supported(bridge):
            raise BridgeControlError("ASR has no verified Kick for this bridge")
        steps = plan(request, bridge, str(command.get("actor", "unknown")),
                     active_mode=active_key(config), ysf_runtime=ysf_runtime)
        message = ""
        for index, (argv, check) in enumerate(steps):
            result = runner(argv, capture_output=True, text=True, timeout=STEP_TIMEOUT, check=False)
            payload = _payload(result.stdout)
            output = (result.stdout or result.stderr or "").strip()[:300]
            message = str((payload or {}).get("message") or (payload or {}).get("error") or output)[:300]
            if not _step_ok(result, payload, check):
                if index < len(steps) - 1:
                    message = f"Net Bridge mode switch failed; not connected: {message}"[:300]
                return {"ok": False, "exitCode": result.returncode or 1, "message": message}
        return {"ok": True, "exitCode": 0, "message": message}
    except BridgeControlError as error:
        return {"ok": False, "exitCode": 2, "message": str(error)}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"ok": False, "exitCode": 75, "message": f"bridge control result is uncertain: {error}"[:300]}


__all__ = ["BridgeControlError", "MAX_SECONDS", "clean_request", "execute", "kick_supported",
           "load_bridges", "plan", "net_key", "active_key", "valid_net_key"]
