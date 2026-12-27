#!/usr/bin/env python3
"""Control the managed DMR Net Bridge and its private AllStar transport."""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import math
import os
import re
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

PROFILE_ENV = "ASR_CONTAINER_PROVISIONING_PROFILE"
DEFAULT_PROVISIONING_PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
if (not os.environ.get(PROFILE_ENV) and os.geteuid() == 0
        and DEFAULT_PROVISIONING_PROFILE.is_file()):
    os.environ[PROFILE_ENV] = str(DEFAULT_PROVISIONING_PROFILE)
CONTAINERIZED = bool(os.environ.get(PROFILE_ENV))
ASTERISK = Path("/usr/local/libexec/allscan-reimagined/asr-container-asterisk.py"
                 if CONTAINERIZED else "/usr/sbin/asterisk")
SYSTEMCTL = "/usr/bin/systemctl"
LOCK = Path("/run/lock/allscan-reimagined-managed-dmr-net-control.lock")
UNIFIED_NODE = "1999"
UNIFIED_USRP = (52000, 52001)
TGIF_STATIC_API = "https://api.tgif.network/v1/static-talkgroups"
DISCONNECT_TG = 4000
USRP_HEADER = struct.Struct("!4s7I")
USRP_DISCONNECT_AUDIO = b"".join(
    struct.pack("<h", round(1200 * math.sin(2 * math.pi * 800 * sample / 8000)))
    for sample in range(160)
)
Runner = Callable


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


STATIC_OPENER = urllib.request.build_opener(NoRedirectHandler())


class ControlError(RuntimeError):
    pass


class StaticDeviceNotReady(ControlError):
    """TGIF explicitly rejected an operation because the device is not ready."""


def provisioning_backend(name: str):
    source = Path(__file__).resolve().parent / "asr-provisioning-backend.py"
    if not source.is_file():
        source = Path("/usr/local/libexec/allscan-reimagined/asr-provisioning-backend.py")
    spec = importlib.util.spec_from_file_location(name, source)
    if not spec or not spec.loader:
        raise ControlError("container provisioning backend unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def network_adapter(bridge: dict):
    """None for TGIF (handled in this file); the adapter for any other DMR network."""
    network = str(bridge.get("dmrNetwork") or "tgif").strip().lower()
    if network == "tgif":
        return None
    source = Path(__file__).resolve().parent / "asr-dmr-net-networks.py"
    if not source.is_file():
        source = Path("/usr/local/libexec/allscan-reimagined/asr-dmr-net-networks.py")
    spec = importlib.util.spec_from_file_location("asr_dmr_net_networks", source)
    if not spec or not spec.loader:
        raise ControlError("DMR network adapters are unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.adapter_for(network, sys.modules[__name__])


def config_path() -> Path:
    if not os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
        return Path("/etc/allscan-reimagined/config.json")
    return provisioning_backend("asr_backend_dmr_control").map_path(
        Path("/"), "/etc/allscan-reimagined/config.json"
    )


RUNTIME_BASE = "/opt/allscan-reimagined-bridges"


def runtime_root() -> Path:
    if not os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
        return Path(RUNTIME_BASE)
    return provisioning_backend("asr_backend_dmr_runtime").map_path(Path("/"), RUNTIME_BASE)


CONFIG = config_path()
ROOT = runtime_root()
RUNTIME_DIR = Path("/run")


def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)


def load_config(path: Path = CONFIG) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ControlError("managed DMR configuration is unavailable") from exc
    if not isinstance(value, dict):
        raise ControlError("managed DMR configuration is invalid")
    return value


def bridge_config(bridge_id: str, path: Path = CONFIG) -> tuple[dict, dict]:
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
        raise ControlError("invalid bridge ID")
    config = load_config(path)
    for bridge in config.get("bridges", []):
        if (isinstance(bridge, dict) and bridge.get("id") == bridge_id
                and bridge.get("cardType") == "dmr_net"
                and bridge.get("mode") == "dmr"
                and bridge.get("backendMode") == "managed"
                and bridge.get("managedNetControl") is True):
            break
    else:
        raise ControlError("managed DMR Net Bridge not found")
    local_node = str(config.get("node", ""))
    if not re.fullmatch(r"[0-9]{3,10}", local_node):
        raise ControlError("main AllStar node is invalid")
    if str(bridge.get("node", "")) != UNIFIED_NODE:
        raise ControlError("managed DMR Net Bridge is not assigned to node 1999")
    try:
        ports = bridge["setupPorts"]
        usrp = int(ports["usrp_rx"]), int(ports["usrp_tx"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ControlError("managed DMR USRP configuration is invalid") from exc
    if usrp != UNIFIED_USRP:
        raise ControlError("managed DMR transport is not on the unified USRP endpoint")
    return config, bridge


def target_path(bridge: dict, root: Path = ROOT) -> Path:
    bridge_id = str(bridge.get("id") or "")
    logical = Path(RUNTIME_BASE) / bridge_id / "tgif-run" / "net-target"
    if Path(str(bridge.get("managedTargetFile") or logical)) != logical:
        raise ControlError("invalid managed target path")
    path = root / bridge_id / "tgif-run" / "net-target"
    for parent in (root, root / bridge_id, path.parent):
        if parent.is_symlink():
            raise ControlError("unsafe managed target path")
    if path.exists():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ControlError("unsafe managed target file")
    return path


def static_token_path(bridge: dict, root: Path | None = None) -> Path:
    root = ROOT if root is None else root
    bridge_id = str(bridge.get("id") or "")
    logical = Path(RUNTIME_BASE) / bridge_id / "secrets" / "tgif-static-token"
    configured = Path(str(bridge.get("tgifStaticTokenPath") or logical))
    if configured != logical:
        raise ControlError("invalid TGIF Static TG token path")
    path = root / bridge_id / "secrets" / "tgif-static-token"
    for parent in (root, root / bridge_id, path.parent):
        if parent.is_symlink():
            raise ControlError("unsafe TGIF Static TG token path")
    if path.exists():
        info = path.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_mode & 0o077):
            raise ControlError("unsafe TGIF Static TG token file")
    return path


def read_static_token(path: Path) -> str:
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise ControlError(
            "TGIF Static TG API token is not configured for this Net Bridge"
        ) from exc
    if not token:
        raise ControlError("TGIF Static TG API token is not configured for this Net Bridge")
    if (not 16 <= len(token) <= 4096
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)):
        raise ControlError("TGIF Static TG API token is invalid")
    return token


def write_static_token(path: Path, token: str) -> None:
    token = token.strip()
    if (not 16 <= len(token) <= 4096
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)):
        raise ControlError("TGIF Static TG API token is invalid")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".tgif-static-token.", dir=path.parent)
    try:
        os.write(descriptor, (token + "\n").encode())
        os.fchmod(descriptor, 0o600)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)


def dmr_network_id(bridge: dict) -> int:
    raw = str(bridge.get("dmrNetworkId") or "").strip()
    if not raw:
        base = str(bridge.get("dmrId") or "").strip()
        if re.fullmatch(r"[1-9][0-9]{5,6}", base):
            raw = str(int(base) * 100 + 4)
    if not re.fullmatch(r"[1-9][0-9]{5,8}", raw):
        raise ControlError("TGIF device DMR ID/ESSID is unavailable; reinstall the DMR Net Bridge")
    return int(raw)


def verified_dmr_network_id(bridge: dict) -> int:
    """Refuse remote mutations for an inconsistent configured hotspot identity."""
    device = dmr_network_id(bridge)
    base = str(bridge.get("dmrId") or "").strip()
    essid = str(bridge.get("tgifEssid") or "").strip()
    if essid:
        if not re.fullmatch(r"[1-9][0-9]{6}", base) or not essid.isdigit() or not 1 <= int(essid) <= 99:
            raise ControlError("Invalid configured TGIF DMR ID/ESSID; repair bridge identity")
        if device != int(base) * 100 + int(essid):
            raise ControlError("Configured TGIF DMR ID/ESSID does not match network ID; repair bridge identity")
    return device


def tgif_static_request(bridge: dict, token_path: Path, method: str = "GET",
                        talkgroup: int | None = None) -> dict:
    token = read_static_token(token_path)
    device = verified_dmr_network_id(bridge)
    body = None
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "AllScan-Reimagined Net Bridge",
    }
    if method in {"POST", "DELETE"}:
        body = json.dumps({"slot": 2, "talkgroup": talkgroup}, separators=(",", ":")).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"{TGIF_STATIC_API}/{device}", data=body, headers=headers, method=method,
    )
    try:
        with STATIC_OPENER.open(request, timeout=12) as response:
            payload = json.loads(response.read(8192).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read(4096).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {}
        request_id = str(payload.get("request_id") or "").strip()
        detail = f" (request {request_id})" if request_id else ""
        messages = {
            401: "TGIF rejected the Static TG API token",
            403: "TGIF denied this token for the configured DMR ID/ESSID",
            409: "TGIF reports the DMR bridge device is offline or Static TG is disabled",
            422: "TGIF rejected this talkgroup or timeslot",
            429: "TGIF rate limited the Static TG request; try again later",
            503: "TGIF Static TG service is temporarily unavailable",
        }
        error_type = StaticDeviceNotReady if exc.code == 409 else ControlError
        raise error_type(messages.get(exc.code, f"TGIF Static TG request failed ({exc.code})") + detail) from exc
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise ControlError("TGIF Static TG service could not be read") from exc
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ControlError("TGIF Static TG service returned an invalid response")
    if int(payload.get("device") or 0) != device:
        raise ControlError("TGIF Static TG response named the wrong DMR device")
    return payload


def static_membership_confirmed(payload: dict, talkgroup: int) -> bool:
    return any(
        isinstance(item, dict)
        and int(item.get("slot") or 0) == 2
        and int(item.get("talkgroup") or 0) == talkgroup
        for item in payload.get("memberships", [])
    )


def verify_static_access(bridge: dict, token_path: Path) -> None:
    """Verify device-scoped access without selecting or changing a talkgroup."""
    deadline = time.monotonic() + 25
    while True:
        try:
            state = tgif_static_request(bridge, token_path)
            if not bool(state.get("enabled")) or not bool(state.get("supports_ts2")):
                raise ControlError("TGIF Static TG is not enabled for timeslot 2 on this bridge device")
            return
        except StaticDeviceNotReady:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(2, remaining))


def set_static_membership(bridge: dict, token_path: Path, talkgroup: int) -> None:
    # A running MMDVM service is not proof of TGIF login. Allow bounded
    # propagation time for explicit offline responses, and re-read membership
    # before retrying a write. Authentication and other failures fail closed.
    deadline = time.monotonic() + 25
    while True:
        try:
            state = tgif_static_request(bridge, token_path)
            if not bool(state.get("enabled")) or not bool(state.get("supports_ts2")):
                raise ControlError("TGIF Static TG is not enabled for timeslot 2 on this bridge device")
            if not static_membership_confirmed(state, talkgroup):
                tgif_static_request(bridge, token_path, "POST", talkgroup)
                state = tgif_static_request(bridge, token_path)
            if not static_membership_confirmed(state, talkgroup):
                raise ControlError("TGIF did not confirm the requested Static TG membership")
            return
        except StaticDeviceNotReady:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(2, remaining))


def remove_static_membership(bridge: dict, token_path: Path, talkgroup: int) -> None:
    tgif_static_request(bridge, token_path, "DELETE", talkgroup)
    state = tgif_static_request(bridge, token_path)
    if static_membership_confirmed(state, talkgroup):
        raise ControlError("TGIF did not remove the Static TG membership")


def read_target(path: Path) -> int | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    try:
        talkgroup = int(value)
    except ValueError:
        return None
    return talkgroup if 1 <= talkgroup <= 16777215 and talkgroup != 4000 else None


def write_target(path: Path, talkgroup: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".net-target.", dir=path.parent)
    try:
        os.write(descriptor, f"{talkgroup}\n".encode())
        os.fchmod(descriptor, 0o644)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)


def dynamic_disconnect_path(bridge: dict) -> Path:
    bridge_id = str(bridge.get("id") or "")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
        raise ControlError("invalid DMR bridge ID")
    return RUNTIME_DIR / f"asr-direct-dmr-{bridge_id}" / "dynamic-disconnect.json"


def analog_config_path(bridge: dict, root: Path | None = None) -> Path:
    root = ROOT if root is None else root
    bridge_id = str(bridge.get("id") or "")
    path = root / bridge_id / "analog" / "Analog_Bridge.ini"
    for parent in (root, root / bridge_id, path.parent):
        if parent.is_symlink():
            raise ControlError("unsafe managed Analog Bridge path")
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise ControlError("managed Analog Bridge configuration is unavailable") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ControlError("unsafe managed Analog Bridge configuration")
    return path


def analog_talkgroup(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ControlError("managed Analog Bridge configuration could not be read") from exc
    match = re.search(r"(?mi)^\s*txTg\s*=\s*(\d+)\b", text)
    if not match:
        return None
    value = int(match.group(1))
    return value if 1 <= value <= 16777215 and value != DISCONNECT_TG else None


def managed_ports(bridge: dict) -> tuple[int, int]:
    try:
        ports = bridge["setupPorts"]
        control_port = int(ports["analog_rx"])
        usrp_port = int(ports["usrp_rx"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ControlError("managed DMR disconnect ports are unavailable") from exc
    if not (1024 <= control_port <= 65535 and usrp_port == UNIFIED_USRP[0]):
        raise ControlError("managed DMR disconnect ports are invalid")
    return control_port, usrp_port


def send_tune(port: int, talkgroup: int) -> None:
    command = f"txTg={talkgroup}".encode("ascii")
    payload = struct.pack("BB", 0x05, len(command)) + command
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
            control.sendto(payload, ("127.0.0.1", port))
    except OSError as exc:
        raise ControlError("Analog Bridge tune command could not be sent") from exc


def usrp_packet(sequence: int, keyed: bool) -> bytes:
    return USRP_HEADER.pack(
        b"USRP", sequence & 0xffffffff, 0, int(keyed), 0, 0, 0, 0,
    ) + (USRP_DISCONNECT_AUDIO if keyed else b"")


def send_disconnect_burst(port: int) -> None:
    """Key TG 4000 for Analog Bridge's supported minimum transmit interval."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as media:
            for sequence in range(130):
                media.sendto(usrp_packet(sequence, True), ("127.0.0.1", port))
                time.sleep(0.02)
            media.sendto(usrp_packet(130, False), ("127.0.0.1", port))
    except OSError as exc:
        raise ControlError("DMR TG 4000 key-up could not be sent") from exc


def emit_dynamic_disconnect(control_port: int, usrp_port: int, restore_tg: int | None) -> None:
    """Run the packet emission inside the Asterisk network namespace."""
    prefix = provisioning_backend("asr_backend_dmr_disconnect").network_prefix() if CONTAINERIZED else []
    command = [
        *prefix, sys.executable, str(Path(__file__).resolve()),
        "--emit-dynamic-disconnect", str(control_port), str(usrp_port),
        str(restore_tg or 0),
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ControlError("DMR TG 4000 packet emission failed") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-300:]
        raise ControlError(
            "DMR TG 4000 packet emission failed" + (f": {detail}" if detail else "")
        )


def dynamic_disconnect_confirmed(path: Path, bridge: dict, started: int) -> bool:
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_mode & 0o027):
            return False
        payload = json.loads(path.read_text(encoding="utf-8"))
        return (
            isinstance(payload, dict) and payload.get("schema") == 1
            and int(payload.get("device") or 0) == verified_dmr_network_id(bridge)
            and int(payload.get("subscriber") or 0) == int(bridge.get("dmrId") or 0)
            and int(payload.get("slot") or 0) == 2
            and int(payload.get("talkgroup") or 0) == DISCONNECT_TG
            and int(payload.get("transmittedEpoch") or 0) >= started
        )
    except (OSError, ValueError, TypeError, ControlError):
        return False


def signal_dynamic_disconnect(bridge: dict, target: Path) -> None:
    """Transmit TG 4000 without closing the authenticated TGIF session."""
    verified_dmr_network_id(bridge)
    analog = analog_config_path(bridge)
    restore_tg = analog_talkgroup(analog)
    control_port, usrp_port = managed_ports(bridge)
    receipt = dynamic_disconnect_path(bridge)
    try:
        info = receipt.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ControlError("unsafe TGIF dynamic disconnect receipt")
        receipt.unlink()
    except FileNotFoundError:
        pass
    started = int(time.time())
    write_target(target, DISCONNECT_TG)
    emit_dynamic_disconnect(control_port, usrp_port, restore_tg)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if dynamic_disconnect_confirmed(receipt, bridge, started):
            return
        time.sleep(0.1)
    try:
        connected = time.time() - receipt.with_name("tgif-health").lstat().st_mtime < 15
    except OSError:
        connected = False
    if not connected:
        raise ControlError("DMR is not connected to TGIF, so the disconnect could not be confirmed. "
                           "Check the node's internet connection and try again")
    raise ControlError("TGIF dynamic disconnect transmission was not confirmed")


def dynamic_pending_path(target: Path) -> Path:
    return target.with_name("dynamic-disconnect-pending.json")


def write_dynamic_pending(path: Path) -> None:
    payload = {"schema": 1, "requestedEpoch": int(time.time())}
    descriptor, temporary = tempfile.mkstemp(prefix=".dynamic-disconnect-pending.", dir=path.parent)
    try:
        os.write(descriptor, (json.dumps(payload, separators=(",", ":")) + "\n").encode())
        os.fchmod(descriptor, 0o600)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)


def confirmation_path(target: Path) -> Path:
    return target.with_name("static-membership.json")


def review_path(target: Path) -> Path:
    return target.with_name("disconnect-review")


def confirmed_membership_tg(path: Path, bridge: dict) -> int | None:
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("schema") != 1:
            return None
        tg = int(payload.get("talkgroup") or 0)
        if (int(payload.get("device") or 0) == dmr_network_id(bridge)
                and int(payload.get("slot") or 0) == 2
                and 1 <= tg <= 16777215 and tg != 4000
                and int(payload.get("confirmedEpoch") or 0) > 0):
            return tg
    except (OSError, ValueError, TypeError, ControlError):
        pass
    return None


def read_confirmation(path: Path, bridge: dict, talkgroup: int | None) -> bool:
    return talkgroup is not None and confirmed_membership_tg(path, bridge) == talkgroup


def write_confirmation(path: Path, bridge: dict, talkgroup: int) -> None:
    payload = {
        "schema": 1, "device": dmr_network_id(bridge), "slot": 2,
        "talkgroup": talkgroup, "confirmedEpoch": int(time.time()),
    }
    descriptor, temporary = tempfile.mkstemp(prefix=".static-membership.", dir=path.parent)
    try:
        os.write(descriptor, (json.dumps(payload, separators=(",", ":")) + "\n").encode())
        os.fchmod(descriptor, 0o600)
        os.close(descriptor)
        descriptor = -1
        os.replace(temporary, path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)


def parse_lstats(output: str) -> set[tuple[str, str]]:
    if not re.search(
        r"^NODE\s+PEER\s+RECONNECTS\s+DIRECTION\s+CONNECT TIME\s+CONNECT STATE\s*$",
        output, re.MULTILINE,
    ):
        raise ControlError("Asterisk direct-link status was not recognized")
    return set(re.findall(
        r"^([A-Za-z0-9_][A-Za-z0-9_-]*)[ \t]+\S+[ \t]+\d+[ \t]+(IN|OUT)"
        r"[ \t]+\S+[ \t]+ESTABLISHED[ \t]*$",
        output, re.MULTILINE,
    ))


def checked_output(argv: list[str], label: str, runner: Runner = run) -> str:
    try:
        result = runner(argv)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ControlError(f"{label} could not be read") from exc
    if result.returncode or not result.stdout.strip():
        detail = (result.stderr or result.stdout).strip()[-300:]
        raise ControlError(f"{label} returned an error{': ' + detail if detail else ''}")
    return result.stdout


def direct_linked(local_node: str, runner: Runner = run) -> bool:
    output = checked_output(
        [str(ASTERISK), "-rx", f"rpt lstats {local_node}"],
        "Asterisk direct-link status", runner,
    )
    return any(node == UNIFIED_NODE for node, _direction in parse_lstats(output))


def set_direct_link(local_node: str, linked: bool, runner: Runner = run) -> None:
    if direct_linked(local_node, runner) == linked:
        return
    # Establish the private bridge from its own side.  A remote network may
    # advertise the same private node number in its transitive node list; in
    # that case app_rpt rejects local_node -> bridge_node as REMALREADY even
    # though there is no direct link.  The reverse local IAX connection is the
    # same transport and is not blocked by that unrelated advertisement.
    source, target = ((UNIFIED_NODE, local_node) if linked
                      else (local_node, UNIFIED_NODE))
    result = runner([
        str(ASTERISK), "-rx",
        f"rpt cmd {source} ilink {'3' if linked else '11'} {target}",
    ])
    if result.returncode:
        raise ControlError("Asterisk bridge-link command returned an error")
    for _ in range(40):
        if direct_linked(local_node, runner) == linked:
            return
        time.sleep(0.25)
    raise ControlError(
        f"Asterisk did not confirm the bridge-node {'link' if linked else 'unlink'}"
    )


def verify_owner(config: dict, bridge: dict, runner: Runner = run,
                 require_runtime: bool = True) -> None:
    if str(config.get("netBridgeMode", "")).lower() != "dmr":
        raise ControlError("DMR is not the selected Unified Net Bridge owner")
    channels = checked_output(
        [str(ASTERISK), "-rx", f"rpt show channels {UNIFIED_NODE}"],
        "Asterisk unified channel status", runner,
    )
    expected = f"usrp/127.0.0.1:{UNIFIED_USRP[0]}:{UNIFIED_USRP[1]}"
    match = re.search(r"(?mi)^rxchannel\s*:\s*(usrp/\S+)\s*$", channels)
    if not match or match.group(1).lower() != expected:
        raise ControlError("Asterisk node 1999 does not own the unified DMR USRP endpoint")
    # The direct DVSwitch/TGIF runtime runs as host units on native and
    # container-backed installs alike.
    if require_runtime and any(runner([SYSTEMCTL, "is-active", "--quiet", unit]).returncode
           for unit in runtime_units(str(bridge["id"]))):
        raise ControlError("managed DMR runtime is not ready")


def require_no_pending_retirement(bridge_id: str, root: Path = Path("/var/lib/allscan-reimagined/bridge-deletion-queue")) -> None:
    path = root / f"{bridge_id}.json"
    if path.is_symlink():
        raise ControlError("DMR retirement intent is unsafe")
    try:
        intent = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        raise ControlError("DMR retirement intent is unreadable") from exc
    raise ControlError("DMR retirement is pending; retry removal or reconcile the deletion intent")


def verify_retirement_ready(config: dict, bridge: dict, path: Path, runner: Runner = run) -> None:
    # A stopped DMR runtime holds no TGIF login, so it never blocks removal
    # (#612).  What could keep traffic flowing is still checked: a recorded or
    # unconfirmed talkgroup, the AllStar link, and TGIF static memberships.
    verify_owner(config, bridge, runner, require_runtime=False)
    if (path.exists() or path.is_symlink() or confirmation_path(path).exists()
            or confirmation_path(path).is_symlink() or review_path(path).exists()
            or review_path(path).is_symlink() or dynamic_pending_path(path).exists()
            or dynamic_pending_path(path).is_symlink() or direct_linked(str(config["node"]), runner)):
        raise ControlError("Disconnect Net DMR before removing its managed resources")
    if network_adapter(bridge) is not None:
        return  # Other DMR networks have no TGIF static memberships to check.
    state = tgif_static_request(bridge, static_token_path(bridge))
    if state.get("memberships") != []:
        raise ControlError("TGIF still has static memberships; clear the device membership before retirement")


def runtime_units(bridge_id: str) -> tuple[str, ...]:
    return tuple(f"asr-dmr-{part}-{bridge_id}.service"
                 for part in ("vocoder", "mmdvm", "analog", "admin"))


def status_payload(config: dict, bridge: dict, path: Path, runner: Runner = run) -> dict:
    talkgroup = read_target(path)
    owner_ready = False
    owner_error = ""
    try:
        verify_owner(config, bridge, runner)
        owner_ready = True
    except ControlError as exc:
        owner_error = str(exc)
    try:
        allstar_linked = direct_linked(str(config["node"]), runner)
    except ControlError as exc:
        allstar_linked = False
        owner_error = owner_error or str(exc)
    token_ready = False
    try:
        read_static_token(static_token_path(bridge))
        token_ready = True
    except ControlError as exc:
        owner_error = owner_error or str(exc)
    confirmation = confirmation_path(path)
    static_confirmed = read_confirmation(confirmation, bridge, talkgroup)
    remote_disconnect_pending = (
        (talkgroup is None and confirmation.exists())
        or review_path(path).exists()
        or dynamic_pending_path(path).exists() or dynamic_pending_path(path).is_symlink()
    )
    if remote_disconnect_pending:
        owner_error = owner_error or "TGIF disconnect is not confirmed; retry Disconnect"
    try:
        verified_dmr_network_id(bridge)
    except ControlError as exc:
        owner_ready = False
        owner_error = owner_error or str(exc)
    digital_linked = talkgroup is not None and owner_ready and token_ready and static_confirmed
    linked = digital_linked and allstar_linked
    result = {
        "ok": True, "bridgeId": bridge["id"],
        "currentTg": str(talkgroup or ""), "linked": linked,
        "digitalLinked": digital_linked, "allstarLinked": allstar_linked,
        "ready": owner_ready, "staticControlConfigured": token_ready,
        "staticMembershipConfirmed": static_confirmed,
        "remoteDisconnectPending": remote_disconnect_pending,
    }
    if owner_error:
        result["error"] = owner_error
    return result


def connect(config: dict, bridge: dict, path: Path, talkgroup: int,
            runner: Runner = run) -> dict:
    verify_owner(config, bridge, runner)
    token_path = static_token_path(bridge)
    read_static_token(token_path)
    verified_dmr_network_id(bridge)
    old_talkgroup = read_target(path)
    if (review_path(path).exists() or dynamic_pending_path(path).exists()
            or dynamic_pending_path(path).is_symlink()
            or (old_talkgroup is None and confirmation_path(path).exists())):
        raise ControlError("Previous TGIF disconnect is not confirmed; retry Disconnect before connecting")
    old_confirmed = read_confirmation(confirmation_path(path), bridge, old_talkgroup)
    if old_talkgroup is not None and not old_confirmed:
        raise ControlError("Current TGIF membership ownership is not confirmed; reconcile Disconnect before connecting")
    set_static_membership(bridge, token_path, talkgroup)
    old_removed = False
    try:
        if old_talkgroup is not None and old_talkgroup != talkgroup:
            remove_static_membership(bridge, token_path, old_talkgroup)
            old_removed = True
        write_target(path, talkgroup)
        write_confirmation(confirmation_path(path), bridge, talkgroup)
        set_direct_link(str(config["node"]), True, runner)
    except Exception:
        try:
            # A same-target reconnect did not select a different membership.
            # Preserve the existing confirmed membership on local link failure.
            if old_talkgroup != talkgroup:
                remove_static_membership(bridge, token_path, talkgroup)
            if old_talkgroup is not None and old_removed:
                set_static_membership(bridge, token_path, old_talkgroup)
        except ControlError:
            pass
        if old_talkgroup is None:
            path.unlink(missing_ok=True)
        else:
            write_target(path, old_talkgroup)
            if old_confirmed:
                write_confirmation(confirmation_path(path), bridge, old_talkgroup)
            else:
                confirmation_path(path).unlink(missing_ok=True)
        raise
    result = status_payload(config, bridge, path, runner)
    if not result["linked"]:
        raise ControlError("managed DMR target and AllStar transport were not both confirmed")
    return result


def disconnect(config: dict, bridge: dict, path: Path, runner: Runner = run) -> dict:
    # Always attempt both halves so a damaged backend cannot leave node 1999 linked.
    talkgroup = read_target(path)
    errors = []
    token_path = static_token_path(bridge)
    confirmation = confirmation_path(path)
    owned_tg = confirmed_membership_tg(confirmation, bridge)
    dynamic_pending = dynamic_pending_path(path)
    write_dynamic_pending(dynamic_pending)
    try:
        verify_owner(config, bridge, runner)
        signal_dynamic_disconnect(bridge, path)
        dynamic_pending.unlink(missing_ok=True)
    except ControlError as exc:
        errors.append(exc)
    # Quarantine media first. Keep ownership evidence until remote removal is
    # confirmed, even when the local target was lost or a previous call failed.
    if review_path(path).exists():
        errors.append(ControlError("TGIF disconnect requires ownership review"))
    elif talkgroup is not None and owned_tg != talkgroup:
        # Preserve the unresolved target separately from the live media target.
        write_target(review_path(path), talkgroup)
        errors.append(ControlError("TGIF membership ownership is not confirmed; remote cleanup requires review"))
    elif confirmation.exists() and owned_tg is None:
        errors.append(ControlError("TGIF membership ownership evidence is invalid; remote cleanup requires review"))
    path.unlink(missing_ok=True)
    if owned_tg is not None:
        try:
            verified_dmr_network_id(bridge)
            if not token_path.exists():
                raise ControlError("TGIF Static TG token is missing; disconnect is not confirmed")
            remove_static_membership(bridge, token_path, owned_tg)
        except ControlError as exc:
            errors.append(exc)
        else:
            confirmation.unlink(missing_ok=True)
    set_direct_link(str(config["node"]), False, runner)
    result = status_payload(config, bridge, path, runner)
    if result["allstarLinked"] or result["currentTg"]:
        raise ControlError("managed DMR disconnect was not confirmed")
    result.update({"linked": False, "digitalLinked": False})
    if errors:
        raise ControlError("; ".join(dict.fromkeys(str(error) for error in errors)))
    return result


def native_static_token_maintenance(bridge_id: str, token: str | None) -> dict | None:
    """Use the same durable ownership update as the Settings credential form.

    An explicit clear retains an empty, registered private file; no live
    credential remains, and subsequent replacement can verify provenance.
    Legacy and container-owned layouts keep their existing operation.
    """
    if CONTAINERIZED:
        return None
    source = Path(__file__).resolve().parent / "asr-bridge-setup-helper.py"
    if not source.is_file():
        source = Path("/usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py")
    spec = importlib.util.spec_from_file_location("asr_dmr_token_maintenance", source)
    if not spec or not spec.loader:
        raise ControlError("DMR credential maintenance helper unavailable")
    helper = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = helper
    spec.loader.exec_module(helper)
    if helper.container_recovery_context():
        return None
    helper.require_root()
    # Lock order matches the native Settings helper, before the controller
    # lock is otherwise taken by main().
    with helper.setup_lock(), helper.native_net_lock(), helper.setup_lock(LOCK), helper.setup_lock(Path("/run/lock/allscan-reimagined-bridge-lifecycle.lock")):
        _, bridge = bridge_config(bridge_id)
        target = target_path(bridge)
        token_path = static_token_path(bridge)
        if token is None and (read_target(target) is not None or confirmation_path(target).exists()
                              or review_path(target).exists() or dynamic_pending_path(target).exists()
                              or dynamic_pending_path(target).is_symlink()):
            raise ControlError("disconnect the DMR Net Bridge before removing its Static TG token")
        value = "" if token is None else token.strip()
        if token is not None and (not 16 <= len(value) <= 4096 or any(ord(ch) < 33 or ord(ch) > 126 for ch in value)):
            raise ControlError("TGIF Static TG API token is invalid")
        logical = Path(RUNTIME_BASE) / bridge_id / "secrets/tgif-static-token"
        try:
            registered = helper.rotate_registered_dmr_secrets(Path("/"), bridge_id,
                [(logical, value + "\n" if value else "", 0o600)])
        except Exception as exc:
            raise ControlError("Registered DMR token maintenance failed; review local recovery state") from exc
        if not registered:
            return None
        return {"ok":True,"bridgeId":bridge_id,"staticControlConfigured":bool(value)}


MAINTENANCE_WRITER_MARKER = Path("/etc/asr-maintenance/maintenance-writers-enrolled")
MAINTENANCE_WRITER = Path("/usr/local/libexec/allscan-reimagined/asr-maintenance-writer.py")


def _admit_managed_dmr_mutation(action: str, bridge_id: str, execute, precheck=None):
    # The writer is installed in libexec, never beside the renamed sbin control.
    if not os.path.lexists(MAINTENANCE_WRITER_MARKER):
        return execute()
    try:
        spec = importlib.util.spec_from_file_location(
            "asr_maintenance_writer_hook", MAINTENANCE_WRITER,
        )
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if mod.enrolled():
                return mod.run_digital_bridge(mod.trusted_core(), "dmr", action, bridge_id, execute, precheck)
    except ControlError:
        raise
    except Exception as exc:
        raise ControlError(str(exc)) from exc
    return execute()


def main() -> int:
    if sys.argv[1:2] == ["--emit-dynamic-disconnect"]:
        if os.geteuid() != 0 or len(sys.argv) != 5:
            print("dynamic disconnect emitter requires root and exact ports", file=sys.stderr)
            return 1
        try:
            control_port, usrp_port, restore_tg = map(int, sys.argv[2:])
            if (not (1024 <= control_port <= 65535 and usrp_port == UNIFIED_USRP[0])
                    or not 0 <= restore_tg <= 16777215 or restore_tg == DISCONNECT_TG):
                raise ValueError("invalid managed DMR disconnect ports")
            try:
                send_tune(control_port, DISCONNECT_TG)
                send_disconnect_burst(usrp_port)
            finally:
                if restore_tg:
                    send_tune(control_port, restore_tg)
            return 0
        except (ControlError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridge", required=True)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--connect")
    operation.add_argument("--disconnect", action="store_true")
    operation.add_argument("--status", action="store_true")
    operation.add_argument("--verify-static-access", action="store_true")
    operation.add_argument("--set-static-token", action="store_true")
    operation.add_argument("--clear-static-token", action="store_true")
    args = parser.parse_args()
    try:
        config, bridge = bridge_config(args.bridge)
        path = target_path(bridge)
        token_path = static_token_path(bridge)
        if args.connect is not None:
            if not re.fullmatch(r"\d{1,8}", args.connect):
                raise ControlError("invalid talkgroup")
            talkgroup = int(args.connect)
            if not 1 <= talkgroup <= 16777215 or talkgroup == 4000:
                raise ControlError("invalid talkgroup")
        replacement_token = sys.stdin.readline() if args.set_static_token else None
        if args.set_static_token or args.clear_static_token:
            result = native_static_token_maintenance(args.bridge, replacement_token)
            if result is not None:
                print(json.dumps(result, separators=(",", ":")))
                return 0
        with LOCK.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            # Reload after acquiring the control lock: a queued retirement may
            # have removed this card while the operation was waiting.
            config, bridge = bridge_config(args.bridge)
            path = target_path(bridge)
            token_path = static_token_path(bridge)
            adapter = network_adapter(bridge)
            if adapter is not None and (args.set_static_token or args.clear_static_token):
                raise ControlError(f"{adapter.LABEL} does not use a Static TG token")
            if args.connect is not None:
                def _run_connect():
                    require_no_pending_retirement(args.bridge)
                    if adapter is not None:
                        return adapter.connect(config, bridge, path, talkgroup, run)
                    return connect(config, bridge, path, talkgroup)
                result = _admit_managed_dmr_mutation("connect", args.bridge, _run_connect,
                                                     lambda: require_no_pending_retirement(args.bridge))
            elif args.disconnect:
                result = _admit_managed_dmr_mutation(
                    "disconnect", args.bridge,
                    lambda: adapter.disconnect(config, bridge, path, run) if adapter is not None
                    else disconnect(config, bridge, path))
            elif args.verify_static_access:
                verify_owner(config, bridge)
                if adapter is not None:
                    adapter.verify_access(config, bridge, run)
                else:
                    verify_static_access(bridge, token_path)
                result = {"ok": True, "bridgeId": bridge["id"], "staticAccessVerified": True}
            elif args.set_static_token:
                def _run_set_token():
                    write_static_token(token_path, replacement_token)
                    # Preserve confirmed membership evidence for cleanup retries.
                    return {"ok": True, "bridgeId": bridge["id"], "staticControlConfigured": True}
                result = _admit_managed_dmr_mutation("set-static-token", args.bridge, _run_set_token)
            elif args.clear_static_token:
                def _require_disconnected():
                    if (read_target(path) is not None or confirmation_path(path).exists()
                            or review_path(path).exists() or dynamic_pending_path(path).exists()
                            or dynamic_pending_path(path).is_symlink()):
                        raise ControlError("confirm DMR Net Bridge disconnect before removing its Static TG token")
                def _run_clear_token():
                    _require_disconnected()
                    token_path.unlink(missing_ok=True)
                    return {"ok": True, "bridgeId": bridge["id"], "staticControlConfigured": False}
                result = _admit_managed_dmr_mutation("clear-static-token", args.bridge, _run_clear_token,
                                                     _require_disconnected)
            else:
                result = (adapter.status(config, bridge, path, run) if adapter is not None
                          else status_payload(config, bridge, path))
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (ControlError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
