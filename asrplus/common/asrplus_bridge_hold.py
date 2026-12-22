"""Make a node-list drop of an ASR bridge doorway stick (ASR #685).

ASR's fixed-bridge recovery relinks its managed bridge doorways (the Beacon
card, and bridges opted in to fixed recovery) every minute. A raw
``ilink 11`` from the node list therefore came back 20-60 seconds later.
For those doorways, connect/disconnect go through ASR's own manual-hold
control instead, which saves the hold before unlinking and clears it on
reconnect. Every other node keeps the plain native command.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
from typing import Callable

ASR_CONFIG = Path("/etc/allscan-reimagined/config.json")
RECOVERY = "/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery"
NODE_RE = re.compile(r"^[0-9]{3,10}$")
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
HELD_MESSAGE = "Bridge disconnected and held down. It stays down until someone reconnects it."
RESTORED_MESSAGE = "Bridge reconnected; automatic recovery is back on."


def managed_bridge_id(local_node: str, remote: str, config_path: Path | None = None) -> str:
    """The ASR bridge id whose doorway is ``remote`` and that recovery relinks, else ""."""
    config_path = config_path or ASR_CONFIG
    local_node, remote = str(local_node).strip(), str(remote).strip()
    if not NODE_RE.fullmatch(local_node) or not NODE_RE.fullmatch(remote) or remote == local_node:
        return ""
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(config, dict) or str(config.get("node", "")).strip() != local_node:
        return ""
    rows = [row for row in config.get("bridges", [])
            if isinstance(row, dict) and str(row.get("node", "")).strip() == remote]
    if len(rows) != 1 or rows[0].get("cardType", "standard") != "standard":
        return ""
    bridge = rows[0]
    bridge_id = str(bridge.get("id", ""))
    managed = (bridge.get("fixedBridgeRecovery") is True
               or (bridge_id == "beacon" and bridge.get("mode") == "beacon"))
    return bridge_id if managed and ID_RE.fullmatch(bridge_id) else ""


def _run(arguments: list[str]) -> tuple[int, str]:
    result = subprocess.run(arguments, capture_output=True, text=True, timeout=30, check=False)
    return result.returncode, result.stdout or ""


def bridge_hold(verb: str, bridge_id: str,
                runner: Callable[[list[str]], tuple[int, str]] = _run) -> dict:
    """Run ASR's manual-hold link control; same result shape as execute_native_link."""
    if verb not in {"connect", "disconnect"} or not ID_RE.fullmatch(bridge_id):
        return {"ok": False, "exitCode": 2, "message": "Invalid bridge hold request."}
    try:
        code, output = runner([RECOVERY, "--manual-link", verb, bridge_id])
    except (FileNotFoundError, PermissionError):
        return {"ok": False, "exitCode": 2, "message": "Bridge hold control could not be started."}
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        return {"ok": False, "exitCode": 75,
                "message": "Bridge hold result uncertain; check live status before retrying."}
    lines = [line for line in output.splitlines() if line.strip()]
    try:
        payload = json.loads(lines[-1]) if lines else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    held = verb == "disconnect"
    if code == 0 and payload.get("ok") is True and payload.get("manualDisconnect") is held:
        return {"ok": True, "exitCode": 0, "held": held,
                "message": HELD_MESSAGE if held else RESTORED_MESSAGE}
    return {"ok": False, "exitCode": 2,
            "message": str(payload.get("error") or "Bridge hold control failed.")[:200]}


def link_or_hold(action: str, local_node: str, remote: str, native: Callable[[], dict],
                 config_path: Path | None = None,
                 runner: Callable[[list[str]], tuple[int, str]] = _run) -> dict:
    """Hold-aware connect/disconnect. ``native`` runs the plain ilink command.

    A drop must always work for an admin, so if the hold control refuses
    (for example a native permanent startup link), fall back to the plain
    command and say plainly that recovery may bring the bridge back.
    """
    bridge_id = managed_bridge_id(local_node, remote, config_path) if action in {"connect", "disconnect"} else ""
    if not bridge_id:
        return native()
    held = bridge_hold(action, bridge_id, runner)
    if held["ok"] or held["exitCode"] == 75:
        return held
    result = native()
    if result.get("ok") and action == "disconnect":
        result = {**result, "message": "Disconnected, but the hold could not be saved, so automatic "
                                       "recovery may bring it back: " + held["message"]}
    return result
