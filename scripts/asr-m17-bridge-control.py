#!/usr/bin/env python3
"""Fail-closed configuration, control, and protocol state for ASR M17 bridges.

This module deliberately does not claim a network link when a connect command is
queued.  Only the connector may publish ``linked`` after receiving MREFD ACKN.
"""

from __future__ import annotations

import argparse
import fcntl
import importlib.util
import ipaddress
import math
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any


def provisioned_config_path() -> Path:
    if not os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
        return Path("/etc/allscan-reimagined/config.json")
    source = Path(__file__).resolve().parent / "asr-provisioning-backend.py"
    if not source.is_file():
        source = Path("/usr/local/libexec/allscan-reimagined/asr-provisioning-backend.py")
    spec = importlib.util.spec_from_file_location("asr_backend_m17_control", source)
    if not spec or not spec.loader:
        raise SystemExit("container provisioning backend unavailable")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module.map_path(Path("/"), "/etc/allscan-reimagined/config.json")

CONFIG_PATH = provisioned_config_path()
RUN_DIR = Path("/run/allscan-reimagined-m17")
DATA_DIR = Path("/var/lib/allscan-reimagined/m17")
HOST_CATALOG = DATA_DIR / "M17Hosts.json"
AUDIT_LOG = Path("/var/log/allscan-reimagined/m17/m17-bridge-control.log")
BRIDGE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
NODE_RE = re.compile(r"^[0-9]{3,10}$")
REFLECTOR_RE = re.compile(r"^M17-[A-Z0-9]{3}$")
CALLSIGN_RE = re.compile(r"^[A-Z0-9][A-Z0-9./-]{2,8}$")
HOSTNAME_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z"
)
MODULE_RE = re.compile(r"^[A-Z]$")
USERNAME_RE = re.compile(r"[^A-Za-z0-9_.@+-]")
KEEPALIVE_TIMEOUT = 30.0
CONNECT_TIMEOUT = 10.0
QUALIFICATION_MAX_AGE = 30 * 60
QUALIFICATION_LOCK = Path("/run/lock/allscan-reimagined-m17-qualification.lock")
INSTALLATIONS = Path("/var/lib/allscan-reimagined/bridge-setup/installations")


class ControlError(RuntimeError):
    pass


def require_secure_config_file(path: Path, expected_uid: int = 0) -> None:
    """Accept the protected Settings file, including its intentional web-group write bit."""
    try:
        parent = path.parent.lstat()
        info = path.lstat()
    except OSError as exc:
        raise ControlError("ASR bridge configuration does not exist.") from exc
    if stat.S_ISLNK(parent.st_mode) or not stat.S_ISDIR(parent.st_mode):
        raise ControlError("ASR configuration directory is unsafe.")
    if parent.st_uid != expected_uid or stat.S_IMODE(parent.st_mode) & 0o002:
        raise ControlError("ASR configuration directory must be owner-controlled.")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ControlError("ASR bridge configuration must be a regular file, not a link.")
    if info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) & 0o002:
        raise ControlError("ASR bridge configuration must be owner-controlled.")


def load_config(
    path: Path = CONFIG_PATH, *, expected_uid: int | None = None
) -> dict[str, Any]:
    if expected_uid is not None:
        require_secure_config_file(path, expected_uid)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ControlError("ASR bridge configuration could not be read.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("bridges", []), list):
        raise ControlError("ASR bridge configuration is invalid.")
    return payload


def validate_host(value: object, label: str) -> str:
    host = str(value or "").strip()
    if not host or any(character in host for character in "\r\n\0/\\[]@;"):
        raise ControlError(f"{label} is invalid.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not HOSTNAME_RE.fullmatch(host):
            raise ControlError(f"{label} is invalid.")
    return host


def validate_ip(value: object, label: str) -> str:
    text = str(value or "").strip()
    try:
        address = ipaddress.ip_address(text)
    except ValueError as exc:
        raise ControlError(f"{label} must be an IP address.") from exc
    if address.version != 4:
        raise ControlError(f"{label} must be an IPv4 address.")
    return str(address)


def validate_port(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise ControlError(f"{label} is invalid.")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ControlError(f"{label} is invalid.") from exc
    if not 1 <= port <= 65535:
        raise ControlError(f"{label} must be between 1 and 65535.")
    return port


def validate_callsign(value: object) -> str:
    callsign = str(value or "").strip().upper()
    if (
        not CALLSIGN_RE.fullmatch(callsign)
        or not any(character.isalpha() for character in callsign)
        or not any(character.isdigit() for character in callsign)
    ):
        raise ControlError("M17 bridge callsign is invalid.")
    return callsign


def validate_reflector(value: object) -> str:
    reflector = str(value or "").strip().upper()
    if not REFLECTOR_RE.fullmatch(reflector):
        raise ControlError("M17 reflector must use the M17-XXX designator format.")
    return reflector


def validate_module(value: object) -> str:
    module = str(value or "").strip().upper()
    if not MODULE_RE.fullmatch(module):
        raise ControlError("M17 reflector module must be one letter from A through Z.")
    return module


def validate_permission(value: object) -> str:
    permission = str(value or "").strip()
    if permission not in {"self_owned", "approved"}:
        raise ControlError("M17 bridge permission is missing or not approved.")
    return permission


def validate_target(entry: object, label: str = "M17 target") -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ControlError(f"{label} is invalid.")
    encrypted = entry.get("encrypted")
    if encrypted is not False:
        raise ControlError(f"{label} is encrypted or its encryption state is unknown.")
    return {
        "reflector": validate_reflector(entry.get("reflector")),
        "host": validate_host(entry.get("host"), f"{label} host"),
        "port": validate_port(entry.get("port"), f"{label} port"),
        "module": validate_module(entry.get("module")),
        "encrypted": False,
    }


def target_key(target: dict[str, Any]) -> tuple[str, str]:
    return str(target["reflector"]), str(target["module"])


def _runtime_path(bridge_id: str, suffix: str, value: object) -> Path:
    expected = RUN_DIR / f"{bridge_id}.{suffix}.json"
    path = Path(str(value or expected))
    if path != expected:
        raise ControlError(f"M17 {suffix} path must be {expected}.")
    return path


def _selection_path(bridge_id: str) -> Path:
    return DATA_DIR / f"{bridge_id}.destination.json"


def _fixed_target(bridge: dict[str, Any]) -> dict[str, Any]:
    return validate_target(
        {
            "reflector": bridge.get("m17Reflector"),
            "host": bridge.get("m17Host"),
            "port": bridge.get("m17Port"),
            "module": bridge.get("m17Module"),
            "encrypted": bridge.get("m17Encrypted"),
        },
        "Fixed M17 target",
    )


def validate_bridge(bridge: object, config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(bridge, dict):
        raise ControlError("M17 bridge configuration is invalid.")
    bridge_id = str(bridge.get("id", ""))
    if not BRIDGE_ID_RE.fullmatch(bridge_id):
        raise ControlError("M17 bridge ID is invalid.")
    if str(bridge.get("mode", "")).strip().lower() != "m17":
        raise ControlError("Selected bridge mode is not M17.")
    card_type = str(bridge.get("cardType", "standard"))
    if card_type not in {"standard", "m17_net"}:
        raise ControlError("Selected bridge is not an M17 Standard or Net Bridge.")
    if (card_type == "m17_net" and "netBridgeMode" in config
            and str(config.get("netBridgeMode", "")).lower() != "m17"):
        raise ControlError("M17 is not the active Net Bridge mode.")
    local_node = str(config.get("node", "")).strip()
    bridge_node = str(bridge.get("node", "")).strip()
    if not NODE_RE.fullmatch(local_node) or not NODE_RE.fullmatch(bridge_node):
        raise ControlError("M17 bridge AllStar node configuration is invalid.")
    if local_node == bridge_node:
        raise ControlError("M17 bridge node must be separate from the main AllStar node.")
    permission = validate_permission(bridge.get("bridgePermission"))
    callsign = validate_callsign(bridge.get("m17Callsign"))
    m17_bind_address = validate_ip(bridge.get("m17BindAddress"), "M17 bind address")
    m17_bind_port = validate_port(bridge.get("m17BindPort"), "M17 bind port")
    usrp_bind_address = validate_ip(
        bridge.get("m17UsrpBindAddress"), "M17 USRP bind address"
    )
    usrp_rx_port = validate_port(bridge.get("m17UsrpRxPort"), "M17 USRP receive port")
    usrp_remote_address = validate_ip(
        bridge.get("m17UsrpRemoteAddress"), "M17 USRP remote address"
    )
    usrp_tx_port = validate_port(bridge.get("m17UsrpTxPort"), "M17 USRP transmit port")
    if m17_bind_port == usrp_rx_port:
        raise ControlError("M17 and USRP receive sockets must not share a port.")

    approved: list[dict[str, Any]] = []
    raw_approved = bridge.get("approvedDestinations", [])
    if not isinstance(raw_approved, list) or len(raw_approved) > 256:
        raise ControlError("M17 approved destination list is invalid.")
    seen_targets: set[tuple[str, str]] = set()
    for raw_target in raw_approved:
        target = validate_target(raw_target, "Approved M17 destination")
        key = target_key(target)
        if key in seen_targets:
            raise ControlError("M17 approved destinations contain a duplicate reflector/module.")
        seen_targets.add(key)
        approved.append(target)

    fixed_target = None if card_type == "m17_net" else _fixed_target(bridge)
    # Net targets may be selected from the validated public catalog even when
    # no local endpoint override/default is configured.

    for other in config.get("bridges", []):
        if not isinstance(other, dict) or other is bridge:
            continue
        other_id = str(other.get("id", ""))
        if other_id == bridge_id:
            raise ControlError("M17 bridge ID overlaps another bridge.")
        shared_unified_node = (card_type == "m17_net" and bridge_node == "1999"
                               and other.get("cardType") in {"dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"})
        if str(other.get("node", "")).strip() == bridge_node and not shared_unified_node:
            raise ControlError("M17 bridge node overlaps another configured bridge.")
        local_receive_ports = {m17_bind_port, usrp_rx_port}
        for field in ("m17BindPort", "m17UsrpRxPort"):
            try:
                other_value = int(other.get(field))
            except (TypeError, ValueError):
                continue
            if other_value in local_receive_ports:
                raise ControlError("M17/USRP receive port overlaps another bridge instance.")
        if str(other.get("m17Callsign", "")).strip().upper() == callsign:
            raise ControlError("M17 callsign overlaps another configured bridge instance.")

    # The connector consumes this validated dictionary, not the raw config.
    # Preserve independent per-instance gains through the control boundary.
    gains = {}
    for key in ("digitalToAslGainDb", "aslToDigitalGainDb"):
        raw = bridge.get(key, 0.0)
        try:
            gain = float(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ControlError(f"M17 {key} must be between -20 and +12 dB.") from exc
        if isinstance(raw, bool) or not math.isfinite(gain) or not -20 <= gain <= 12:
            raise ControlError(f"M17 {key} must be between -20 and +12 dB.")
        gains[key] = gain

    return {
        "id": bridge_id,
        "mode": "m17",
        "cardType": card_type,
        "localNode": local_node,
        "node": bridge_node,
        "permission": permission,
        "callsign": callsign,
        "m17BindAddress": m17_bind_address,
        "m17BindPort": m17_bind_port,
        "usrpBindAddress": usrp_bind_address,
        "usrpRxPort": usrp_rx_port,
        "usrpRemoteAddress": usrp_remote_address,
        "usrpTxPort": usrp_tx_port,
        **gains,
        "audioQualified": bridge.get("m17AudioQualified") is True,
        "qualificationState": str(bridge.get("m17QualificationState") or "not_qualified"),
        "statePath": _runtime_path(bridge_id, "state", bridge.get("m17StatePath")),
        "commandPath": _runtime_path(bridge_id, "command", bridge.get("m17CommandPath")),
        "selectionPath": _selection_path(bridge_id),
        "fixedTarget": fixed_target,
        "approvedDestinations": approved,
    }


def bridge_config(
    bridge_id: str,
    path: Path = CONFIG_PATH,
    *,
    expected_uid: int = 0,
) -> dict[str, Any]:
    if not BRIDGE_ID_RE.fullmatch(bridge_id):
        raise ControlError("Invalid bridge ID.")
    config = load_config(path, expected_uid=expected_uid)
    matches = [
        bridge for bridge in config.get("bridges", [])
        if isinstance(bridge, dict) and bridge.get("id") == bridge_id
    ]
    if len(matches) != 1:
        raise ControlError("Configured M17 bridge was not found or is duplicated.")
    return validate_bridge(matches[0], config)


def catalog_destination(
    reflector: str, module: str, path: Path = HOST_CATALOG, *, expected_uid: int = 0
) -> dict[str, Any]:
    try:
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) & 0o022
                or info.st_size > 4 * 1024 * 1024):
            raise ControlError("M17 reflector catalog is unsafe.")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ControlError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise ControlError("M17 reflector catalog is unavailable or invalid.") from exc
    entries = payload.get("reflectors", []) if isinstance(payload, dict) else []
    if not isinstance(entries, list) or len(entries) > 4096:
        raise ControlError("M17 reflector catalog is invalid.")
    matches = [entry for entry in entries if isinstance(entry, dict)
               and str(entry.get("designator", "")).strip().upper() == reflector]
    if len(matches) != 1:
        raise ControlError("M17 reflector was not found in the installed catalog.")
    entry = matches[0]
    modules = entry.get("modules", [])
    encrypted = entry.get("encrypted", [])
    if (not isinstance(modules, list) or module not in {
            validate_module(value) for value in modules}):
        raise ControlError("M17 reflector does not advertise the requested module.")
    if isinstance(encrypted, list) and module in {
            validate_module(value) for value in encrypted}:
        raise ControlError("Encrypted M17 modules are not supported.")
    # The connector deliberately has an IPv4-only socket boundary.  Prefer the
    # catalog's validated IPv4 address so operation does not depend on DNS being
    # configured inside the Asterisk network namespace.
    host = entry.get("ipv4") or entry.get("dns")
    return {
        "reflector": reflector,
        "host": validate_host(host, "M17 catalog host"),
        "port": validate_port(entry.get("port"), "M17 catalog port"),
        "module": module,
        "encrypted": False,
    }


def catalog_destinations(path: Path = HOST_CATALOG, *, expected_uid: int = 0) -> list[dict[str, str]]:
    try:
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) & 0o022
                or info.st_size > 4 * 1024 * 1024):
            raise ControlError("M17 reflector catalog is unsafe.")
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ControlError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise ControlError("M17 reflector catalog is unavailable or invalid.") from exc
    entries = payload.get("reflectors", []) if isinstance(payload, dict) else []
    if not isinstance(entries, list) or len(entries) > 4096:
        raise ControlError("M17 reflector catalog is invalid.")
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            reflector = validate_reflector(entry.get("designator"))
            modules = entry.get("modules", [])
            encrypted = entry.get("encrypted", [])
            if not isinstance(modules, list) or not isinstance(encrypted, list):
                continue
            encrypted_modules = {validate_module(value) for value in encrypted}
            for raw_module in modules:
                module = validate_module(raw_module)
                value = f"{reflector} {module}"
                if module in encrypted_modules or value in seen:
                    continue
                seen.add(value)
                result.append({"id": value, "name": value, "value": value, "label": value})
        except ControlError:
            continue
    if not result:
        raise ControlError("M17 reflector catalog has no usable destinations.")
    return sorted(result, key=lambda item: item["value"])


def approved_destination(
    bridge: dict[str, Any], reflector: object, module: object,
    catalog_path: Path = HOST_CATALOG, *, expected_uid: int = 0,
) -> dict[str, Any]:
    requested_key = (validate_reflector(reflector), validate_module(module))
    if bridge.get("cardType") != "m17_net":
        fixed = bridge.get("fixedTarget")
        if isinstance(fixed, dict) and target_key(fixed) == requested_key:
            return fixed
        raise ControlError("Standard M17 Bridge destination is fixed in Settings.")
    for target in bridge.get("approvedDestinations", []):
        if target_key(target) == requested_key:
            return dict(target)
    # Configured targets are local endpoint overrides (for example a private
    # reflector on loopback), not an allowlist.  A different module on the same
    # reflector uses that endpoint and is still confirmed or rejected by MREFD.
    for target in bridge.get("approvedDestinations", []):
        if target["reflector"] == requested_key[0]:
            return {**target, "module": requested_key[1]}
    return catalog_destination(
        requested_key[0], requested_key[1], catalog_path, expected_uid=expected_uid
    )


def persist_destination(bridge: dict[str, Any], target: dict[str, Any]) -> None:
    atomic_json(bridge["selectionPath"], {
        "schema": 1,
        "bridgeId": bridge["id"],
        "target": validate_target(target),
    }, 0o600)


def saved_destination(
    bridge: dict[str, Any], *, expected_uid: int = 0
) -> dict[str, Any] | None:
    path = bridge["selectionPath"]
    if path.exists():
        try:
            info = path.lstat()
            if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                    or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) & 0o077):
                raise ControlError("Saved M17 destination is unsafe.")
            payload = json.loads(path.read_text(encoding="utf-8"))
        except ControlError:
            raise
        except (OSError, json.JSONDecodeError) as exc:
            raise ControlError("Saved M17 destination is invalid.") from exc
        if (not isinstance(payload, dict) or payload.get("schema") != 1
                or payload.get("bridgeId") != bridge["id"]):
            raise ControlError("Saved M17 destination is invalid.")
        return validate_target(payload.get("target"), "Saved M17 destination")


def clear_saved_destination(bridge: dict[str, Any], *, expected_uid: int = 0) -> None:
    path = bridge["selectionPath"]
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (path.is_symlink() or not path.is_file() or info.st_uid != expected_uid
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o022):
        raise ControlError("Saved M17 destination is unsafe.")
    path.unlink()
    targets = bridge.get("approvedDestinations", [])
    return dict(targets[0]) if bridge.get("cardType") == "m17_net" and targets else None


def encode_callsign(value: str) -> bytes:
    text = str(value).strip().upper()
    if not text or len(text) > 9:
        raise ControlError("M17 address is invalid.")
    alphabet = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."
    number = 0
    for character in reversed(text):
        try:
            digit = alphabet.index(character)
        except ValueError as exc:
            raise ControlError("M17 address contains an unsupported character.") from exc
        number = number * 40 + digit
    if not 0 < number < (1 << 48):
        raise ControlError("M17 address is outside the encodable range.")
    return number.to_bytes(6, "big")


def decode_callsign(value: bytes) -> str:
    if len(value) != 6:
        raise ControlError("Encoded M17 address must be six bytes.")
    alphabet = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."
    number = int.from_bytes(value, "big")
    if number == 0:
        return ""
    characters: list[str] = []
    while number and len(characters) < 9:
        number, digit = divmod(number, 40)
        characters.append(alphabet[digit])
    if number:
        raise ControlError("Encoded M17 address is outside the standard range.")
    return "".join(characters).rstrip()


def conn_packet(callsign: str, module: str) -> bytes:
    return b"CONN" + encode_callsign(callsign) + validate_module(module).encode("ascii")


def disc_packet(callsign: str) -> bytes:
    return b"DISC" + encode_callsign(callsign)


def keepalive_packet(magic: bytes, callsign: str) -> bytes:
    if magic not in {b"PING", b"PONG"}:
        raise ControlError("Unsupported M17 keepalive packet type.")
    return magic + encode_callsign(callsign)


def parse_control_packet(packet: bytes) -> dict[str, Any]:
    if len(packet) < 4:
        raise ControlError("M17 control packet is too short.")
    magic = packet[:4]
    expected_lengths = {
        b"ACKN": {4},
        b"NACK": {4},
        b"DISC": {4, 10},
        b"PING": {10},
        b"PONG": {10},
    }
    if magic not in expected_lengths or len(packet) not in expected_lengths[magic]:
        raise ControlError("Unsupported or malformed M17 control packet.")
    result: dict[str, Any] = {"magic": magic.decode("ascii")}
    if len(packet) == 10:
        result["callsign"] = decode_callsign(packet[4:10])
    return result


def initial_link_state() -> dict[str, Any]:
    return {
        "linkState": "disconnected",
        "digitalLinked": False,
        "allstarLinked": False,
        "allstarLinkState": "unlinked",
        "requestedTarget": None,
        "confirmedTarget": None,
        "requestEpoch": 0.0,
        "disconnectRequestEpoch": 0.0,
        "lastKeepaliveEpoch": 0.0,
        "reflectorCallsign": "",
        "talker": "",
        "talkerAuthenticated": False,
        "outboundActive": False,
        "talkerEpoch": 0.0,
        "streamId": 0,
        "lastError": "",
    }


class M17LinkState:
    def __init__(self, state: dict[str, Any] | None = None) -> None:
        self.state = initial_link_state()
        if isinstance(state, dict):
            for key in self.state:
                if key in state:
                    self.state[key] = state[key]

    def request(self, target: dict[str, Any], now: float | None = None) -> None:
        validated = validate_target(target)
        self.state.update({
            "linkState": "connecting",
            "digitalLinked": False,
            "requestedTarget": validated,
            "confirmedTarget": None,
            "requestEpoch": float(time.time() if now is None else now),
            "disconnectRequestEpoch": 0.0,
            "lastKeepaliveEpoch": 0.0,
            "reflectorCallsign": "",
            "talker": "",
            "talkerAuthenticated": False,
            "outboundActive": False,
            "streamId": 0,
            "lastError": "",
        })

    def disconnect(self, reason: str = "") -> None:
        self.state.update({
            "linkState": "disconnected",
            "digitalLinked": False,
            "allstarLinked": False,
            "allstarLinkState": "unlinked",
            "requestedTarget": None,
            "confirmedTarget": None,
            "requestEpoch": 0.0,
            "disconnectRequestEpoch": 0.0,
            "lastKeepaliveEpoch": 0.0,
            "reflectorCallsign": "",
            "talker": "",
            "talkerAuthenticated": False,
            "talkerEpoch": 0.0,
            "streamId": 0,
            "lastError": str(reason)[:160],
        })

    def begin_disconnect(self, now: float | None = None) -> None:
        self.state.update({
            "linkState": "disconnecting",
            "disconnectRequestEpoch": float(time.time() if now is None else now),
            "talker": "",
            "talkerAuthenticated": False,
            "talkerEpoch": float(time.time() if now is None else now),
            "streamId": 0,
            "lastError": "",
        })

    def confirm_digital_disconnect(self, reason: str = "") -> None:
        self.state.update({
            "linkState": "digital_disconnected",
            "digitalLinked": False,
            "requestedTarget": None,
            "confirmedTarget": None,
            "requestEpoch": 0.0,
            "disconnectRequestEpoch": 0.0,
            "lastKeepaliveEpoch": 0.0,
            "talker": "",
            "talkerAuthenticated": False,
            "streamId": 0,
            "lastError": str(reason)[:160],
        })

    def mark_combined_linked(self) -> None:
        if self.state.get("digitalLinked") is not True:
            raise ControlError("M17 digital link is not confirmed.")
        self.state.update({
            "linkState": "linked",
            "allstarLinked": True,
            "allstarLinkState": "linked",
            "lastError": "",
        })

    def mark_allstar_state(self, linked: bool | None) -> None:
        self.state["allstarLinked"] = linked
        self.state["allstarLinkState"] = (
            "linked" if linked is True else "unlinked" if linked is False else "unknown"
        )

    def fail_connect_allstar(self, error: str, linked: bool | None = None) -> None:
        self.mark_allstar_state(linked)
        self.state.update({
            "linkState": "failed",
            "lastError": str(error)[:160],
            "talker": "",
            "talkerAuthenticated": False,
            "streamId": 0,
        })

    def fail_disconnect(self, error: str, linked: bool | None) -> None:
        self.mark_allstar_state(linked)
        self.state.update({
            "linkState": (
                "disconnect_failed" if self.state.get("digitalLinked") else "partial_failure"
            ),
            "lastError": str(error)[:160],
        })

    def complete_failed_connect(self, error: str) -> None:
        self.state.update({
            "linkState": "failed",
            "digitalLinked": False,
            "allstarLinked": False,
            "allstarLinkState": "unlinked",
            "requestedTarget": None,
            "confirmedTarget": None,
            "requestEpoch": 0.0,
            "disconnectRequestEpoch": 0.0,
            "lastKeepaliveEpoch": 0.0,
            "lastError": str(error)[:160],
        })

    def handle_control(self, packet: bytes, now: float | None = None) -> str | None:
        event = parse_control_packet(packet)
        magic = event["magic"]
        epoch = float(time.time() if now is None else now)
        if magic == "ACKN":
            if self.state["linkState"] not in {"connecting", "disconnecting"} or not self.state["requestedTarget"]:
                raise ControlError("Unexpected M17 acknowledgement.")
            disconnecting = self.state["linkState"] == "disconnecting"
            self.state["linkState"] = "disconnecting" if disconnecting else "digital_linked"
            self.state["digitalLinked"] = True
            self.state["confirmedTarget"] = dict(self.state["requestedTarget"])
            self.state["lastKeepaliveEpoch"] = epoch
        elif magic == "NACK":
            if self.state["linkState"] != "connecting":
                raise ControlError("Unexpected M17 negative acknowledgement.")
            self.state["linkState"] = "rejected"
            self.state["digitalLinked"] = False
            self.state["confirmedTarget"] = None
            self.state["lastError"] = "Reflector rejected the connection request."
        elif magic in {"PING", "PONG"}:
            if self.state["linkState"] == "linked":
                self.state["lastKeepaliveEpoch"] = epoch
                if magic == "PING" and event.get("callsign"):
                    self.state["reflectorCallsign"] = str(event["callsign"])[:9]
            return "PONG" if magic == "PING" else None
        elif magic == "DISC":
            self.confirm_digital_disconnect("Reflector confirmed the digital disconnect.")
        return None

    def note_stream(self, source: str, stream_id: int, eot: bool, now: float | None = None) -> None:
        if self.state["linkState"] != "linked":
            return
        epoch = float(time.time() if now is None else now)
        if eot:
            if int(self.state.get("streamId", 0)) == int(stream_id):
                self.state.update({"talker": "", "talkerEpoch": epoch, "streamId": 0})
            return
        self.state.update({
            "talker": str(source)[:9],
            "talkerAuthenticated": False,
            "talkerEpoch": epoch,
            "streamId": int(stream_id) & 0xFFFF,
        })

    def tick(self, now: float | None = None) -> bool:
        epoch = float(time.time() if now is None else now)
        if (
            self.state["linkState"] == "connecting"
            and epoch - float(self.state.get("requestEpoch", 0)) > CONNECT_TIMEOUT
        ):
            self.state.update({
                "linkState": "timed_out",
                "confirmedTarget": None,
                "talker": "",
                "talkerAuthenticated": False,
                "streamId": 0,
                "lastError": "Reflector did not acknowledge the connection request.",
            })
            return True
        if (
            self.state["linkState"] == "linked"
            and epoch - float(self.state.get("lastKeepaliveEpoch", 0)) > KEEPALIVE_TIMEOUT
        ):
            self.state.update({
                "linkState": "timed_out",
                "digitalLinked": False,
                "confirmedTarget": None,
                "talker": "",
                "talkerAuthenticated": False,
                "streamId": 0,
                "lastError": "M17 keepalive timed out.",
            })
            return True
        if (
            self.state["linkState"] == "disconnecting"
            and epoch - float(self.state.get("disconnectRequestEpoch", 0)) > CONNECT_TIMEOUT
        ):
            # DISC is UDP and some otherwise healthy reflectors do not echo a
            # confirmation.  Once the bounded grace period expires, enforce
            # the requested disconnect locally and let the connector unlink
            # node 1999.  The remote has already received the DISC datagram.
            self.disconnect()
            return True
        return False


def secure_runtime_dir(path: Path = RUN_DIR) -> None:
    path.mkdir(mode=0o755, parents=True, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o022:
        raise ControlError(f"{path} must not be group/world-writable.")


def atomic_json(path: Path, payload: dict[str, Any], mode: int = 0o644) -> None:
    secure_runtime_dir(path.parent)
    if path.is_symlink():
        raise ControlError("M17 runtime path must not be a symbolic link.")
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def clean_user(value: object) -> str:
    return USERNAME_RE.sub("_", str(value or "unknown"))[:80] or "unknown"


def audit(
    bridge_id: str,
    user: object,
    action: str,
    target: dict[str, Any] | None,
    result: str,
    path: Path = AUDIT_LOG,
    *,
    expected_uid: int = 0,
) -> None:
    record = {
        "epoch": int(time.time()),
        "user": clean_user(user),
        "bridge": bridge_id,
        "action": action,
        "reflector": str((target or {}).get("reflector", "")),
        "module": str((target or {}).get("module", "")),
        "result": re.sub(r"[\r\n\0]+", " ", str(result))[:160],
    }
    try:
        path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
        parent = path.parent.lstat()
    except OSError as exc:
        raise ControlError("M17 audit directory is unavailable.") from exc
    if (
        stat.S_ISLNK(parent.st_mode)
        or not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != expected_uid
        or stat.S_IMODE(parent.st_mode) & 0o022
    ):
        raise ControlError("M17 audit directory is unsafe.")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags, 0o640)
    except OSError as exc:
        raise ControlError("M17 audit log could not be opened securely.") from exc
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != expected_uid
            or stat.S_IMODE(info.st_mode) & 0o022
        ):
            raise ControlError("M17 audit log has unsafe ownership or permissions.")
        os.fchmod(descriptor, 0o640)
        line = json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n"
        os.write(descriptor, line.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def queue_command(
    bridge: dict[str, Any], action: str, target: dict[str, Any] | None, user: object,
    *, created_ns: int | None = None
) -> dict[str, Any]:
    if action not in {"connect", "disconnect"}:
        raise ControlError("Unsupported M17 control action.")
    validate_permission(bridge.get("permission"))
    if action == "connect":
        target = validate_target(target)
    stamp = time.time_ns() if created_ns is None else created_ns
    if type(stamp) is not int or not 0 < stamp < 2**64 or abs(time.time_ns()-stamp)>5_000_000_000:
        raise ControlError("Invalid M17 command creation identity.")
    command = {
        "schema": 1,
        "commandId": f"{stamp:x}",
        "createdEpoch": stamp // 1_000_000_000,
        "createdNs": stamp,
        "bridgeId": bridge["id"],
        "action": action,
        "target": target if action == "connect" else None,
        "user": clean_user(user),
    }
    atomic_json(bridge["commandPath"], command, 0o640)
    return command


MAINTENANCE_MARKER = Path("/etc/allscan-reimagined/maintenance-writers-enrolled")
MAINTENANCE_DIR = Path("/usr/local/libexec/allscan-reimagined")


def maintenance_module(name):
    path = MAINTENANCE_DIR / name
    for item in (path, *path.parents):
        info = item.lstat()
        expected = stat.S_ISREG if item == path else stat.S_ISDIR
        if (not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or (item == path and info.st_nlink != 1)):
            raise ControlError("Untrusted M17 maintenance module.")
    return runpy.run_path(str(path))


def maintenance_enrolled():
    if not os.path.lexists(MAINTENANCE_MARKER):
        return False
    if not maintenance_module("asr-maintenance-writer.py")["enrolled"]():
        raise ControlError("M17 maintenance enrollment changed.")
    return True


M17_OBSERVE_SECONDS = 20.0


def bound_m17_control(coordinator, adapter, proof, bridge, action, target, user, boot,
                      observe_seconds=M17_OBSERVE_SECONDS):
    """Fixed queue writer: no caller-chosen command identity or replay."""
    validate_permission(bridge.get("permission"))
    if action == "connect":
        target = validate_target(target)
    elif action != "disconnect" or target is not None:
        raise ControlError("Invalid M17 maintenance action.")
    expected = None if target is None else {"reflector":target["reflector"],"module":target["module"]}
    def absent(_):
        return not os.path.lexists(bridge["commandPath"])
    def selected(_, wanted):
        if wanted is None:
            return not os.path.lexists(bridge["selectionPath"])
        return saved_destination(bridge) == target
    def prepare():
        if not absent(bridge["id"]):
            return False
        if os.path.lexists(bridge["selectionPath"]):
            if bridge["selectionPath"].is_symlink():
                return False
            saved_destination(bridge)
        state = proof["read_state"](bridge["id"])
        stamp=state.get("updatedEpoch")
        return (state.get("bridgeId")==bridge["id"] and state.get("audioReady") is True
                and type(stamp) in (int,float) and 0<=time.time()-stamp<=5
                and type(state.get("connectorStartedNs")) is int)
    queued = {}
    def send(command, stamp):
        if action == "connect":
            persist_destination(bridge,target)
        else:
            clear_saved_destination(bridge)
        record=queue_command(bridge,action,target,user,created_ns=stamp)
        if record["commandId"]!=command or record["createdNs"]!=stamp:
            raise ControlError("M17 command identity changed.")
        queued.update(record)
        audit(bridge["id"],user,action,target,"queued",AUDIT_LOG)
    def observe(ref):
        def exact(state,b,c,n,a,t):
            return (proof["verified"](state,b,c,n,a,t) and
                    (target is None or state.get("requestedTarget")==target==state.get("confirmedTarget")))
        # Bounded wait for the connector's own terminal proof within this
        # request, so the normal case does not leave host maintenance
        # unresolved. Not a background monitor; a timeout stays unresolved.
        deadline = time.monotonic() + observe_seconds
        while True:
            if adapter["completion"](ref,boot,proof["read_state"],absent,selected,exact) is True:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)
    result=adapter["submit"](coordinator,bridge["id"],action,target,boot,prepare,send,observe)
    if result["status"]=="not_started":
        raise ControlError("M17 connector not ready or previous command pending.")
    return {"ok":True,"bridgeId":bridge["id"],"queued":result["status"]!="verified",
            "commandId":queued["commandId"],"createdNs":queued["createdNs"],
            "linkState":"unchanged_until_connector_confirms" if result["status"]!="verified"
                        else ("linked" if action=="connect" else "disconnected"),
            "maintenanceStatus":result["status"],**({"target":expected} if expected else {})}


def m17_recovery_handler(reference, boot, adapter, proof, load_bridge=bridge_config):
    """Read-only reconciliation of the recorded command, never submit again."""
    expected_boot,bridge_id,command,stamp,action,wanted,digest=adapter["decode"](reference)
    if expected_boot!=boot:
        return None
    bridge=load_bridge(bridge_id)
    validate_permission(bridge.get("permission"))
    def absent(_):
        return not os.path.lexists(bridge["commandPath"])
    full_target = None if wanted is None else approved_destination(
        bridge,wanted["reflector"],wanted["module"])
    if full_target is not None and adapter["endpoint_digest"](full_target)!=digest:
        return None
    def selected(_,target):
        if target is None:
            return not os.path.lexists(bridge["selectionPath"])
        return saved_destination(bridge)==full_target
    def exact(state,b,c,n,a,t):
        if not proof["verified"](state,b,c,n,a,t):
            return False
        return (full_target is None or
                state.get("requestedTarget")==full_target==state.get("confirmedTarget"))
    return adapter["recover"](reference,boot,proof["read_state"],absent,selected,exact)


def recover_m17_maintenance(coordinator, adapter, proof, boot, load_bridge=bridge_config):
    return coordinator.recover_verified(
        {"configuration_write":lambda ref:m17_recovery_handler(ref,boot,adapter,proof,load_bridge)},
        only_kind="configuration_write",only_reference_prefix="m17:")


def require_maintenance_profile():
    if os.geteuid()!=0 or not maintenance_enrolled():
        raise ControlError("Local enrolled administrator operation required.")
    profile_path=Path("/etc/allscan-reimagined/container-provisioning.json")
    if os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE")!=str(profile_path):
        raise ControlError("Fixed Virtual provisioning profile required.")
    backend=maintenance_module("asr-provisioning-backend.py")
    profile=backend["load_profile"](profile_path)
    if (profile is None or profile.web_container!="allscan-reimagined-layered-allscan-1"
            or profile.asterisk_container!="allstarlink3"):
        raise ControlError("Unexpected maintenance profile.")
    backend["validate_active_profile"](profile)


def local_m17_recovery():
    require_maintenance_profile()
    core=maintenance_module("asr-maintenance-coordinator.py")
    adapter=maintenance_module("asr-maintenance-m17-adapter.py")
    proof=maintenance_module("asr-maintenance-m17-proof.py")
    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-","")
    return recover_m17_maintenance(core["Coordinator"](),adapter,proof,boot)


def coordinated_m17_control(bridge, action, target, user):
    require_maintenance_profile()
    core=maintenance_module("asr-maintenance-coordinator.py")
    adapter=maintenance_module("asr-maintenance-m17-adapter.py")
    proof=maintenance_module("asr-maintenance-m17-proof.py")
    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-","")
    coordinator=core["Coordinator"]()
    # Reconcile an earlier M17 change that has since been confirmed; never
    # resubmit it. An unconfirmed one keeps this request refused.
    try:
        recover_m17_maintenance(coordinator,adapter,proof,boot)
    except core["Blocked"] as exc:
        raise ControlError("The previous M17 change is still awaiting connector confirmation.") from exc
    return bound_m17_control(coordinator,adapter,proof,bridge,action,target,user,boot)


def read_public_status(bridge: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    try:
        payload = json.loads(bridge["statePath"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "ok": False,
            "bridgeId": bridge["id"],
            "linkState": "unavailable",
            "digitalLinked": False,
            "allstarLinked": None,
            "allstarLinkState": "unknown",
            "requestedTarget": None,
            "confirmedTarget": None,
            "talker": "",
            "talkerAuthenticated": False,
            "error": "M17 connector state is unavailable.",
        }
    epoch = float(time.time() if now is None else now)
    updated = float(payload.get("updatedEpoch", 0)) if isinstance(payload, dict) else 0.0
    if not isinstance(payload, dict) or epoch - updated > KEEPALIVE_TIMEOUT + 5:
        return {
            "ok": False,
            "bridgeId": bridge["id"],
            "linkState": "unavailable",
            "digitalLinked": False,
            "allstarLinked": None,
            "allstarLinkState": "unknown",
            "requestedTarget": None,
            "confirmedTarget": None,
            "talker": "",
            "talkerAuthenticated": False,
            "error": "M17 connector state is stale.",
        }
    recent_talkers = []
    for row in payload.get("recentTalkers", []) if isinstance(payload.get("recentTalkers"), list) else []:
        if not isinstance(row, dict):
            continue
        callsign = str(row.get("callsign", ""))[:9]
        source_id = max(0, int(row.get("sourceId", 0) or 0))
        event_epoch = max(0, int(row.get("eventEpoch", 0) or 0))
        if not callsign or source_id <= 0 or event_epoch <= 0:
            continue
        recent_talkers.append({
            "callsign": callsign,
            "sourceId": source_id,
            "startEpoch": max(0, int(row.get("startEpoch", 0) or 0)),
            "eventEpoch": event_epoch,
            "duration": max(0, int(row.get("duration", 0) or 0)),
        })
    return {
        "ok": True,
        "bridgeId": bridge["id"],
        "linkState": str(payload.get("linkState", "unavailable")),
        "digitalLinked": payload.get("digitalLinked") is True,
        "allstarLinked": payload.get("allstarLinked"),
        "allstarLinkState": str(payload.get("allstarLinkState", "unknown")),
        "requestedTarget": payload.get("requestedTarget"),
        "confirmedTarget": payload.get("confirmedTarget"),
        "talker": str(payload.get("talker", ""))[:9],
        "talkerAuthenticated": False,
        "inboundStartEpoch": max(0, int(payload.get("inboundStartEpoch", 0) or 0)),
        "recentTalkers": recent_talkers[:5],
        "outboundActive": payload.get("outboundActive") is True,
        "outboundActivityEpoch": payload.get("outboundActivityEpoch", 0),
        "outboundStartEpoch": payload.get("outboundStartEpoch", 0),
        "lastKeepaliveEpoch": payload.get("lastKeepaliveEpoch", 0),
        "updatedEpoch": updated,
        "error": str(payload.get("lastError", ""))[:160],
        "audioReady": payload.get("audioReady") is True,
        "inboundAudioEpoch": payload.get("inboundAudioEpoch", 0),
        "outboundAudioEpoch": payload.get("outboundAudioEpoch", 0),
    }


def atomic_preserving(path: Path, payload: dict[str, Any]) -> None:
    """Replace a protected JSON file without changing owner or mode."""
    info = path.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def qualification_bridge(config: dict[str, Any], bridge_id: str) -> dict[str, Any]:
    matches = [item for item in config.get("bridges", [])
               if isinstance(item, dict) and item.get("id") == bridge_id]
    if len(matches) != 1 or matches[0].get("mode") != "m17":
        raise ControlError("Configured M17 bridge was not found or is duplicated.")
    bridge = matches[0]
    if bridge.get("backendMode", "managed" if "bridgePermission" in bridge else "display_only") != "managed":
        raise ControlError("M17 qualification is only available for ASR-managed bridges.")
    return bridge


def qualification_service(bridge: dict[str, Any]) -> str:
    bridge_id = str(bridge.get("id", ""))
    if not BRIDGE_ID_RE.fullmatch(bridge_id):
        raise ControlError("Invalid M17 bridge ID.")
    return f"allscan-reimagined-m17-bridge@{bridge_id}.service"


def run_qualification_command(argv: list[str], label: str) -> None:
    result = subprocess.run(argv, text=True, capture_output=True, timeout=180)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-300:]
        raise ControlError(f"{label} failed{': ' + detail if detail else '.'}")


def update_installation_qualification(bridge_id: str, required: bool) -> None:
    path = INSTALLATIONS / f"{bridge_id}.json"
    if not path.is_file() or path.is_symlink():
        raise ControlError("M17 installation record is unavailable.")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("bridgeType") != "m17":
        raise ControlError("M17 installation record is invalid.")
    record["qualificationRequired"] = required
    atomic_preserving(path, record)


def qualification_start(
    bridge_id: str, path: Path = CONFIG_PATH, *, expected_uid: int = 0
) -> dict[str, Any]:
    require_secure_config_file(path, expected_uid=expected_uid)
    config = load_config(path)
    bridge = qualification_bridge(config, bridge_id)
    if bridge.get("m17AudioQualified") is True:
        return {"ok": True, "bridgeId": bridge_id, "qualificationState": "qualified", "alreadyQualified": True}
    previous_mode = str(config.get("netBridgeMode") or "")
    started = int(time.time())
    bridge.update({
        "m17AudioQualified": False,
        "m17QualificationState": "qualifying",
        "m17QualificationStartedEpoch": started,
        "m17QualificationPreviousMode": previous_mode if bridge.get("cardType") == "m17_net" else "",
    })
    bridge.pop("m17QualificationEvidence", None)
    original = load_config(path)
    atomic_preserving(path, config)
    try:
        if bridge.get("cardType") == "m17_net":
            run_qualification_command(
                ["/usr/local/sbin/allscan-reimagined-net-bridge-mode-control", "--mode", "m17"],
                "M17 Net Bridge qualification startup",
            )
        else:
            run_qualification_command(
                ["systemctl", "enable", "--now", qualification_service(bridge)],
                "M17 qualification service startup",
            )
    except Exception:
        atomic_preserving(path, original)
        raise
    return {"ok": True, "bridgeId": bridge_id, "qualificationState": "qualifying", "startedEpoch": started}


def qualification_complete(
    bridge_id: str, path: Path = CONFIG_PATH, *, expected_uid: int = 0
) -> dict[str, Any]:
    require_secure_config_file(path, expected_uid=expected_uid)
    config = load_config(path)
    raw_bridge = qualification_bridge(config, bridge_id)
    if raw_bridge.get("m17QualificationState") != "qualifying":
        raise ControlError("M17 qualification is not active for this bridge.")
    started = int(raw_bridge.get("m17QualificationStartedEpoch") or 0)
    now = int(time.time())
    if started <= 0 or now - started > QUALIFICATION_MAX_AGE:
        raise ControlError("M17 qualification evidence expired; start a new qualification session.")
    bridge = validate_bridge(raw_bridge, config)
    status = read_public_status(bridge, now=now)
    inbound = int(float(status.get("inboundAudioEpoch") or 0))
    outbound = int(float(status.get("outboundAudioEpoch") or 0))
    if not (status.get("ok") and status.get("audioReady")
            and status.get("linkState") == "linked"
            and status.get("digitalLinked") is True
            and status.get("allstarLinked") is True):
        raise ControlError("M17 reflector and AllStar links are not both confirmed.")
    if inbound < started or outbound < started:
        raise ControlError("Fresh inbound and outbound M17 audio have not both been observed.")
    raw_bridge.update({
        "m17AudioQualified": True,
        "m17QualificationState": "qualified",
        "m17QualificationCompletedEpoch": now,
        "m17QualificationEvidence": {"inboundAudioEpoch": inbound, "outboundAudioEpoch": outbound},
    })
    raw_bridge.pop("m17QualificationPreviousMode", None)
    atomic_preserving(path, config)
    try:
        update_installation_qualification(bridge_id, False)
    except Exception:
        raw_bridge["m17AudioQualified"] = False
        raw_bridge["m17QualificationState"] = "qualifying"
        atomic_preserving(path, config)
        raise
    return {"ok": True, "bridgeId": bridge_id, "qualificationState": "qualified",
            "inboundAudioEpoch": inbound, "outboundAudioEpoch": outbound}


def qualification_cancel(
    bridge_id: str, path: Path = CONFIG_PATH, *, expected_uid: int = 0
) -> dict[str, Any]:
    require_secure_config_file(path, expected_uid=expected_uid)
    config = load_config(path)
    bridge = qualification_bridge(config, bridge_id)
    if bridge.get("m17QualificationState") != "qualifying":
        raise ControlError("M17 qualification is not active for this bridge.")
    previous_mode = str(bridge.get("m17QualificationPreviousMode") or "")
    bridge.update({"m17AudioQualified": False, "m17QualificationState": "not_qualified"})
    for key in ("m17QualificationStartedEpoch", "m17QualificationPreviousMode", "m17QualificationEvidence"):
        bridge.pop(key, None)
    atomic_preserving(path, config)
    if bridge.get("cardType") == "m17_net" and previous_mode in {"dmr", "ysf", "p25", "nxdn"}:
        run_qualification_command(
            ["/usr/local/sbin/allscan-reimagined-net-bridge-mode-control", "--mode", previous_mode],
            "restoring the previous Net Bridge mode",
        )
    else:
        run_qualification_command(
            ["systemctl", "disable", "--now", qualification_service(bridge)],
            "stopping M17 qualification",
        )
    update_installation_qualification(bridge_id, True)
    return {"ok": True, "bridgeId": bridge_id, "qualificationState": "not_qualified"}


def self_test() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-m17-control-") as directory:
        root = Path(directory)
        state_path = root / "state.json"
        command_path = root / "command.json"
        audit_path = root / "audit.log"
        target = {
            "reflector": "M17-M17",
            "host": "ref.m17.example",
            "port": 17000,
            "module": "C",
            "encrypted": False,
        }
        raw_bridge = {
            "id": "primary_bridge",
            "mode": "m17",
            "node": "1996",
            "cardType": "m17_net",
            "bridgePermission": "approved",
            "m17Callsign": "N0CALL",
            "m17BindAddress": "127.0.0.1",
            "m17BindPort": 17101,
            "m17UsrpBindAddress": "127.0.0.1",
            "m17UsrpRxPort": 32101,
            "m17UsrpRemoteAddress": "127.0.0.1",
            "m17UsrpTxPort": 32102,
            "approvedDestinations": [target],
        }
        test_config = {"node": "123456", "bridges": [raw_bridge]}
        bridge = validate_bridge(raw_bridge, test_config)
        assert bridge["digitalToAslGainDb"] == bridge["aslToDigitalGainDb"] == 0
        raw_bridge.update(digitalToAslGainDb=5.0, aslToDigitalGainDb=-3.0)
        bridge = validate_bridge(raw_bridge, test_config)
        assert bridge["digitalToAslGainDb"] == 5.0
        assert bridge["aslToDigitalGainDb"] == -3.0
        for invalid in (float("nan"), float("inf"), 13, -21, True, "invalid"):
            candidate = dict(raw_bridge, digitalToAslGainDb=invalid)
            try:
                validate_bridge(candidate, {"node": "123456", "bridges": [candidate]})
            except ControlError:
                pass
            else:
                raise AssertionError("invalid M17 gain accepted")
        bridge["statePath"] = state_path
        bridge["commandPath"] = command_path
        bridge["selectionPath"] = root / "selected.json"
        assert approved_destination(bridge, "m17-m17", "c") == target
        try:
            validate_ip("::1", "test bind address")
        except ControlError:
            pass
        else:
            raise AssertionError("IPv6 was accepted for an IPv4-only socket")
        for bad_permission in (None, "", "denied", "unknown", True):
            candidate = dict(raw_bridge, bridgePermission=bad_permission)
            try:
                validate_bridge(candidate, {"node": "123456", "bridges": [candidate]})
            except ControlError:
                pass
            else:
                raise AssertionError("unapproved permission was accepted")
        assert approved_destination(bridge, "M17-M17", "D")["module"] == "D"
        catalog_path = root / "M17Hosts.json"
        catalog_path.write_text(json.dumps({"reflectors": [{
            "designator": "M17-TST", "dns": "test.m17.example", "ipv4": None,
            "modules": ["A", "B"], "encrypted": [], "port": 17000,
        }]}), encoding="utf-8")
        catalog_path.chmod(0o644)
        catalog_target = approved_destination(
            bridge, "M17-TST", "B", catalog_path, expected_uid=os.geteuid()
        )
        assert catalog_target["host"] == "test.m17.example" and catalog_target["module"] == "B"
        assert [item["value"] for item in catalog_destinations(
            catalog_path, expected_uid=os.geteuid()
        )] == ["M17-TST A", "M17-TST B"]
        no_defaults = dict(raw_bridge, approvedDestinations=[])
        no_defaults_bridge = validate_bridge(
            no_defaults, {"node": "123456", "bridges": [no_defaults]}
        )
        assert approved_destination(
            no_defaults_bridge, "M17-TST", "A", catalog_path,
            expected_uid=os.geteuid(),
        )["reflector"] == "M17-TST"
        persist_destination(bridge, catalog_target)
        assert saved_destination(bridge, expected_uid=os.geteuid()) == catalog_target
        clear_saved_destination(bridge, expected_uid=os.geteuid())
        assert saved_destination(bridge, expected_uid=os.geteuid()) is None
        for bad_reflector, bad_module in (("M17-TOOLONG", "A"), ("M17-TST", "AA"), ("M17-TST", "C")):
            try:
                approved_destination(
                    bridge, bad_reflector, bad_module, catalog_path,
                    expected_uid=os.geteuid(),
                )
            except ControlError:
                pass
            else:
                raise AssertionError("invalid or unavailable M17 destination was accepted")
        encrypted = dict(target, module="E", encrypted=True)
        candidate = dict(raw_bridge, approvedDestinations=[encrypted])
        try:
            validate_bridge(candidate, {"node": "123456", "bridges": [candidate]})
        except ControlError:
            pass
        else:
            raise AssertionError("encrypted target was accepted")

        other = dict(
            raw_bridge,
            id="other_bridge",
            node="1995",
            m17Callsign="N0CALL-M",
            m17BindPort=32101,
            m17UsrpRxPort=32103,
            m17UsrpTxPort=32104,
        )
        try:
            validate_bridge(raw_bridge, {"node": "123456", "bridges": [raw_bridge, other]})
        except ControlError:
            pass
        else:
            raise AssertionError("cross-protocol receive-port overlap was accepted")

        encoded = encode_callsign("N0CALL")
        assert decode_callsign(encoded) == "N0CALL"
        assert encode_callsign("AB1CD") == bytes.fromhex("0000009fdd51")
        assert conn_packet("N0CALL", "C")[:4] == b"CONN"
        assert len(conn_packet("N0CALL", "C")) == 11
        assert len(disc_packet("N0CALL")) == 10
        assert parse_control_packet(b"PING" + encoded)["callsign"] == "N0CALL"
        assert parse_control_packet(b"DISC")["magic"] == "DISC"
        assert parse_control_packet(b"DISC" + encoded)["callsign"] == "N0CALL"

        machine = M17LinkState()
        machine.request(target, now=100.0)
        assert machine.state["linkState"] == "connecting"
        assert machine.state["confirmedTarget"] is None
        machine.handle_control(b"ACKN", now=101.0)
        assert machine.state["linkState"] == "digital_linked"
        assert machine.state["digitalLinked"] is True
        machine.mark_combined_linked()
        assert machine.state["linkState"] == "linked"
        assert machine.state["allstarLinked"] is True
        assert machine.state["confirmedTarget"] == target
        assert machine.handle_control(b"PING" + encoded, now=102.0) == "PONG"
        assert machine.state["reflectorCallsign"] == "N0CALL"
        machine.note_stream("N0CALL", 42, False, now=103.0)
        assert machine.state["talker"] == "N0CALL"
        machine.note_stream("N0CALL", 42, True, now=104.0)
        assert machine.state["talker"] == ""
        assert machine.tick(now=133.0) is True
        assert machine.state["linkState"] == "timed_out"
        assert machine.state["confirmedTarget"] is None
        machine.request(target, now=200.0)
        machine.handle_control(b"NACK", now=201.0)
        assert machine.state["linkState"] == "rejected"
        assert machine.state["confirmedTarget"] is None

        disconnecting = M17LinkState()
        disconnecting.request(target, now=300.0)
        disconnecting.handle_control(b"ACKN", now=301.0)
        disconnecting.mark_combined_linked()
        disconnecting.begin_disconnect(now=302.0)
        assert disconnecting.tick(now=313.0) is True
        assert disconnecting.state["linkState"] == "disconnected"
        assert disconnecting.state["digitalLinked"] is False
        assert disconnecting.state["allstarLinked"] is False

        command = queue_command(bridge, "connect", target, "tester\nsecret")
        assert command["action"] == "connect"
        assert json.loads(command_path.read_text(encoding="utf-8"))["target"] == target
        audit(
            bridge["id"], "tester\nsecret", "connect", target, "queued", audit_path,
            expected_uid=os.geteuid(),
        )
        audit_record = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[0])
        assert audit_record["user"] == "tester_secret"
        assert "host" not in audit_record and "port" not in audit_record
        assert stat.S_IMODE(audit_path.stat().st_mode) == 0o640
        unsafe_audit = root / "unsafe-audit.log"
        unsafe_audit.write_text("unsafe\n", encoding="utf-8")
        unsafe_audit.chmod(0o666)
        try:
            audit(
                bridge["id"], "tester", "connect", target, "blocked", unsafe_audit,
                expected_uid=os.geteuid(),
            )
        except ControlError:
            pass
        else:
            raise AssertionError("unsafe audit-log permissions were accepted")
        status_state = dict(machine.state, updatedEpoch=300.0, audioReady=False)
        state_path.write_text(json.dumps(status_state), encoding="utf-8")
        assert read_public_status(bridge, now=301.0)["linkState"] == "rejected"
        assert read_public_status(bridge, now=400.0)["linkState"] == "unavailable"

        # Qualification is a guarded two-step workflow: starting the service
        # cannot qualify it, and completion requires fresh audio both ways.
        global RUN_DIR, INSTALLATIONS
        original_run_dir, original_installations = RUN_DIR, INSTALLATIONS
        original_runner = globals()["run_qualification_command"]
        try:
            RUN_DIR = root / "qualification-run"
            INSTALLATIONS = root / "installations"
            INSTALLATIONS.mkdir()
            qualification_raw = dict(
                raw_bridge,
                id="qualification_bridge",
                cardType="standard",
                bridgePermission="self_owned",
                node="1996",
                m17AudioQualified=False,
                m17QualificationState="not_qualified",
                m17Encrypted=False,
                m17Reflector="M17-M17",
                m17Host="ref.m17.example",
                m17Port=17000,
                m17Module="C",
            )
            qualification_config = {"node": "123456", "bridges": [qualification_raw]}
            qualification_path = root / "qualification-config.json"
            qualification_path.write_text(json.dumps(qualification_config), encoding="utf-8")
            qualification_path.chmod(0o640)
            record_path = INSTALLATIONS / "qualification_bridge.json"
            record_path.write_text(json.dumps({
                "bridgeType": "m17", "bridgeId": "qualification_bridge",
                "qualificationRequired": True,
            }), encoding="utf-8")
            record_path.chmod(0o600)
            commands = []
            globals()["run_qualification_command"] = lambda argv, label: commands.append((argv, label))
            # External bridges cannot enter the managed qualification workflow.
            legacy_config = {"node": "123456", "bridges": [dict(qualification_raw, backendMode="display_only")]}
            qualification_path.write_text(json.dumps(legacy_config), encoding="utf-8")
            before = qualification_path.read_bytes()
            for operation in (qualification_start, qualification_complete, qualification_cancel):
                try:
                    operation("qualification_bridge", qualification_path, expected_uid=os.geteuid())
                    raise AssertionError("external M17 qualification was accepted")
                except ControlError as exc:
                    assert "ASR-managed bridges" in str(exc)
            assert qualification_path.read_bytes() == before and not commands
            qualification_path.write_text(json.dumps(qualification_config), encoding="utf-8")
            started = qualification_start(
                "qualification_bridge", qualification_path, expected_uid=os.geteuid()
            )
            assert started["qualificationState"] == "qualifying"
            assert commands[-1][0][:3] == ["systemctl", "enable", "--now"]
            cancelled = qualification_cancel(
                "qualification_bridge", qualification_path, expected_uid=os.geteuid()
            )
            assert cancelled["qualificationState"] == "not_qualified"
            assert json.loads(record_path.read_text(encoding="utf-8"))["qualificationRequired"] is True
            started = qualification_start(
                "qualification_bridge", qualification_path, expected_uid=os.geteuid()
            )
            configured = json.loads(qualification_path.read_text(encoding="utf-8"))
            started_epoch = configured["bridges"][0]["m17QualificationStartedEpoch"]
            runtime_path = RUN_DIR / "qualification_bridge.state.json"
            runtime_path.parent.mkdir(parents=True)
            runtime_path.write_text(json.dumps({
                "updatedEpoch": started_epoch + 2,
                "linkState": "linked", "digitalLinked": True, "allstarLinked": True,
                "audioReady": True, "inboundAudioEpoch": started_epoch + 1,
                "outboundAudioEpoch": started_epoch + 2,
            }), encoding="utf-8")
            completed = qualification_complete(
                "qualification_bridge", qualification_path, expected_uid=os.geteuid()
            )
            assert completed["qualificationState"] == "qualified"
            assert json.loads(record_path.read_text(encoding="utf-8"))["qualificationRequired"] is False
            try:
                qualification_cancel(
                    "qualification_bridge", qualification_path, expected_uid=os.geteuid()
                )
                raise AssertionError("completed M17 qualification was revoked by cancel")
            except ControlError as exc:
                assert "not active" in str(exc)
        finally:
            RUN_DIR, INSTALLATIONS = original_run_dir, original_installations
            globals()["run_qualification_command"] = original_runner


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", default="")
    parser.add_argument("--user", default=os.environ.get("SUDO_USER") or os.environ.get("USER") or "unknown")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--recover-maintenance", action="store_true")
    subparsers = parser.add_subparsers(dest="action")
    connect_parser = subparsers.add_parser("connect")
    connect_parser.add_argument("--reflector", required=True)
    connect_parser.add_argument("--module", required=True)
    subparsers.add_parser("disconnect")
    subparsers.add_parser("status")
    subparsers.add_parser("validate")
    subparsers.add_parser("catalog")
    subparsers.add_parser("qualification-start")
    subparsers.add_parser("qualification-complete")
    subparsers.add_parser("qualification-cancel")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        print("M17 bridge control self-test passed")
        return 0
    if args.recover_maintenance:
        if args.action or args.bridge or args.self_test:
            parser.error("Recovery is a fixed local operation.")
        try:
            result=local_m17_recovery()
            print(json.dumps({"ok":True,"status":result},separators=(",",":")))
            return 0
        except (RuntimeError,OSError,ValueError) as exc:
            print(json.dumps({"ok":False,"error":str(exc)[:240]},separators=(",",":")))
            return 1
    if args.action == "catalog":
        try:
            print(json.dumps({"ok": True, "destinations": catalog_destinations()}, separators=(",", ":")))
            return 0
        except ControlError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, separators=(",", ":")))
            return 1
    if not args.bridge or not args.action:
        parser.error("--bridge and an action are required")
    if os.geteuid() != 0:
        print(json.dumps({"ok": False, "error": "M17 bridge control must run as root."}, separators=(",", ":")))
        return 1
    try:
        enrolled = maintenance_enrolled() if args.action not in ("status","validate") else False
        if args.action.startswith("qualification-"):
            if enrolled:
                raise ControlError("M17 qualification mutation is not enrolled.")
            QUALIFICATION_LOCK.parent.mkdir(parents=True, exist_ok=True)
            with QUALIFICATION_LOCK.open("w", encoding="utf-8") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                actions = {
                    "qualification-start": qualification_start,
                    "qualification-complete": qualification_complete,
                    "qualification-cancel": qualification_cancel,
                }
                print(json.dumps(actions[args.action](args.bridge), separators=(",", ":")))
            return 0
        bridge = bridge_config(args.bridge, CONFIG_PATH)
        if args.action == "validate":
            print(json.dumps({"ok": True, "bridgeId": bridge["id"], "cardType": bridge["cardType"]}))
        elif args.action == "status":
            status = read_public_status(bridge)
            status["qualificationState"] = bridge["qualificationState"]
            status["audioQualified"] = bridge["audioQualified"]
            print(json.dumps(status, separators=(",", ":")))
        elif args.action == "connect":
            target = approved_destination(bridge, args.reflector, args.module)
            if enrolled:
                print(json.dumps(coordinated_m17_control(bridge,"connect",target,args.user),separators=(",",":")))
                return 0
            persist_destination(bridge, target)
            command = queue_command(bridge, "connect", target, args.user)
            audit(bridge["id"], args.user, "connect", target, "queued", AUDIT_LOG)
            print(json.dumps({
                "ok": True,
                "bridgeId": bridge["id"],
                "queued": True,
                "commandId": command["commandId"],
                "createdNs": command["createdNs"],
                "linkState": "unchanged_until_connector_confirms",
                "target": {"reflector": target["reflector"], "module": target["module"]},
            }, separators=(",", ":")))
        elif args.action == "disconnect":
            if enrolled:
                print(json.dumps(coordinated_m17_control(bridge,"disconnect",None,args.user),separators=(",",":")))
                return 0
            clear_saved_destination(bridge)
            command = queue_command(bridge, "disconnect", None, args.user)
            audit(bridge["id"], args.user, "disconnect", None, "queued", AUDIT_LOG)
            print(json.dumps({
                "ok": True,
                "bridgeId": bridge["id"],
                "queued": True,
                "commandId": command["commandId"],
                "createdNs": command["createdNs"],
                "linkState": "unchanged_until_connector_confirms",
            }, separators=(",", ":")))
    except (RuntimeError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)[:240]}, separators=(",", ":")))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
