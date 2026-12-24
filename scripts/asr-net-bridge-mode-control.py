#!/usr/bin/env python3
"""Atomically select the one ASR Net Bridge backend using node 1999."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import fcntl
import importlib.util
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

HERE = Path(__file__).resolve().parent
MODES = ("dmr", "ysf", "p25", "nxdn", "m17")
NET_CARD_TYPES = {f"{mode}_net" for mode in MODES}
NODE = 1999
LOCK = Path("/run/lock/allscan-reimagined-net-bridge-mode.lock")
PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
# Direct root administration does not inherit the broker marker.  The fixed
# profile is still ownership/shape validated in main() before any helper runs.
CONTAINERIZED = bool(os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE")) or PROFILE.is_file()
SYSTEMCTL = ("/usr/local/libexec/allscan-reimagined/asr-container-systemctl.py"
             if CONTAINERIZED else "/usr/bin/systemctl")
ASTERISK = ("/usr/local/libexec/allscan-reimagined/asr-container-asterisk.py"
            if CONTAINERIZED else "/usr/sbin/asterisk")
Runner = Callable[[list[str], bool], subprocess.CompletedProcess[str]]


class ModeError(RuntimeError):
    pass


# Each DMR network is its own Net Bridge key, "dmr-<network>" (dmr-tgif,
# dmr-freedmr, ...).  The saved netBridgeMode stays "dmr" for every one of them so
# other tools keep working; the network is saved in netBridgeDmrNetwork.  The
# bare key "dmr" is the default DMR network (TGIF, or the only DMR bridge).
NETWORK_RE = re.compile(r"[a-z][a-z0-9]{1,23}")


def is_dmr(key: str) -> bool:
    return key == "dmr" or key.startswith("dmr-")


def family(key: str) -> str:
    return "dmr" if is_dmr(key) else key


class NetBridges(dict):
    """Net Bridges by key; the legacy key "dmr" resolves to the default DMR bridge."""

    def canon(self, key: str) -> str:
        key = str(key or "").lower()
        if key == "dmr":
            if "dmr-tgif" in self:
                return "dmr-tgif"
            dmr_keys = [item for item in self if is_dmr(item)]
            return dmr_keys[0] if len(dmr_keys) == 1 else key
        return key

    def __contains__(self, key):
        return dict.__contains__(self, self.canon(key))

    def __getitem__(self, key):
        return dict.__getitem__(self, self.canon(key))

    def get(self, key, default=None):
        return dict.get(self, self.canon(key), default)


def selected_key(config: dict, bridges: NetBridges) -> str:
    """The saved selection as a canonical key, or "" when it is not provisioned."""
    mode = str(config.get("netBridgeMode", "")).lower()
    if not is_dmr(mode):
        return mode if mode in bridges else ""
    network = str(config.get("netBridgeDmrNetwork") or "").lower()
    candidates = ([f"dmr-{network}"] if NETWORK_RE.fullmatch(network) else []) + [mode]
    for candidate in candidates:
        if dict.__contains__(bridges, candidate):
            return candidate
    canon = bridges.canon("dmr")
    return canon if dict.__contains__(bridges, canon) else ""


def mode_argument(value: str) -> str:
    value = str(value).lower()
    if value in MODES or (value.startswith("dmr-") and NETWORK_RE.fullmatch(value[4:])):
        return value
    raise argparse.ArgumentTypeError(f"invalid Net Bridge mode: {value[:32]}")


def requested_key(mode: str, network: str | None, bridges: NetBridges) -> str:
    mode = str(mode or "").lower()
    if mode == "dmr" and network:
        network = network.lower()
        if not NETWORK_RE.fullmatch(network):
            raise ModeError("invalid DMR network")
        return f"dmr-{network}"
    return bridges.canon(mode)


def saved_selection(updated: dict, key: str) -> None:
    updated["netBridgeMode"] = family(key)
    if is_dmr(key):
        updated["netBridgeDmrNetwork"] = key[4:]


def load(name: str, filename: str):
    path = HERE / filename
    if not path.is_file():
        path = Path("/usr/local/libexec/allscan-reimagined") / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if not spec or not spec.loader:
        raise ModeError(f"missing {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


backend = load("asr_net_mode_backend", "asr-provisioning-backend.py")
m17 = load("asr_net_mode_m17", "asr-bridge-setup-m17.py")
core = load("asr_net_mode_core", "asr-bridge-setup-core.py")


def atomic(path: Path, text: str) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), path.stat().st_mode & 0o777)
            os.fchown(handle.fileno(), path.stat().st_uid, path.stat().st_gid)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def run(argv: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, check=check, capture_output=True, text=True,
                          timeout=120)


def checked(result: subprocess.CompletedProcess[str], operation: str) -> None:
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-500:]
        raise ModeError(f"{operation} failed{': ' + detail if detail else ''}")


def net_bridges(config: dict) -> NetBridges:
    result: NetBridges = NetBridges()
    bridges = config.get("bridges")
    if not isinstance(bridges, list):
        raise ModeError("configured bridges are invalid")
    for bridge in bridges:
        if not isinstance(bridge, dict) or bridge.get("cardType") not in NET_CARD_TYPES:
            continue
        mode = str(bridge.get("mode", "")).lower()
        bridge_id = str(bridge.get("id", ""))
        if mode not in MODES or bridge.get("cardType") != f"{mode}_net":
            raise ModeError("Net Bridge mode metadata is invalid")
        key = mode
        if mode == "dmr":
            network = str(bridge.get("dmrNetwork") or "tgif").lower()
            if not NETWORK_RE.fullmatch(network):
                raise ModeError("Net Bridge DMR network is invalid")
            key = f"dmr-{network}"
        if dict.__contains__(result, key):
            raise ModeError(f"multiple {key.upper()} Net Bridges are configured")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
            raise ModeError("Net Bridge ID is invalid")
        result[key] = bridge
    return result


def shares_standard_reflector(mode: str, bridge: dict, config: dict) -> bool:
    """True when a Standard bridge on this node already uses the saved reflector.

    Joining it from node 1999 as well would put both bridges on one reflector
    while both are linked to the main node, which can loop audio.
    """
    def endpoints(item: dict) -> set[tuple[str, str]]:
        return {(kind, value) for kind, value in (
            ("destination", str(item.get("fixedDestination") or "")),
            ("address", f"{item.get('reflectorHost')}:{item.get('reflectorPort')}"
             if item.get("reflectorHost") and item.get("reflectorPort") else "")) if value}
    return any(endpoints(bridge) & endpoints(item) for item in config.get("bridges", [])
               if isinstance(item, dict) and item.get("cardType") not in NET_CARD_TYPES
               and str(item.get("mode", "")).lower() == mode)


def validate_mode_preflight(mode: str, bridge: dict) -> None:
    """Reject permanent configuration failures before disturbing the live mode."""
    if (mode == "m17" and bridge.get("m17AudioQualified") is not True
            and bridge.get("m17QualificationState") != "qualifying"):
        raise ModeError(
            "M17 audio is not qualified on this node. The current Net Bridge "
            "mode was left unchanged."
        )


def service_units(mode: str, bridge: dict) -> list[str]:
    bridge_id = re.escape(str(bridge["id"]))
    if mode == "m17":
        return [f"allscan-reimagined-m17-bridge@{bridge['id']}.service"]
    expected = {
        "gatewayService": rf"{mode}gateway-{bridge_id}\.service",
        "mmdvmService": rf"mmdvm-bridge-{bridge_id}\.service",
        "analogBridgeService": rf"analog-bridge-{bridge_id}\.service",
    }
    if mode != "p25":
        expected["emulatorService"] = rf"md380-emu-{bridge_id}\.service"
    validated: dict[str, str] = {}
    for key, pattern in expected.items():
        value = str(bridge.get(key, ""))
        if not re.fullmatch(pattern, value):
            raise ModeError(f"{mode.upper()} Net Bridge service allowlist is invalid")
        validated[key] = value
    units = ([validated["emulatorService"]] if "emulatorService" in validated else [])
    if mode in {"p25", "nxdn"}:
        units.append(f"asr-mqtt-{bridge['id']}.service")
    units.extend([validated["gatewayService"], validated["mmdvmService"],
                  validated["analogBridgeService"]])
    return units


DMR_RUNTIME_BASE = Path("/opt/allscan-reimagined-bridges")
DMR_LOGIN_ATTEMPTS = 45  # seconds; a master may hold the previous login briefly


def dmr_runtime_root(bridge: dict) -> Path:
    """Validate the direct DMR Net runtime and return its managed root."""
    bridge_id = str(bridge["id"])
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
        raise ModeError("DMR Net Bridge ID is invalid")
    root = DMR_RUNTIME_BASE / bridge_id
    target = Path(str(bridge.get("managedTargetFile", "")))
    if (bridge.get("managedNetControl") is not True
            or bridge.get("backendMode") != "managed"
            or bridge.get("architecture") != "direct-dvswitch"
            or target != root / "tgif-run" / "net-target"):
        raise ModeError("DMR Net Bridge runtime allowlist is invalid")
    return root


def dmr_units(bridge: dict) -> list[str]:
    dmr_runtime_root(bridge)
    bridge_id = str(bridge["id"])
    return [f"asr-dmr-{part}-{bridge_id}.service" for part in ("vocoder", "mmdvm", "analog", "admin")]


def runtime_argv(mode: str, bridge: dict, verb: str) -> list[list[str]]:
    if verb not in {"start", "stop", "status"}:
        raise ModeError("invalid runtime operation")
    units = dmr_units(bridge) if is_dmr(mode) else service_units(mode, bridge)
    # One unit-file transaction per backend instead of one daemon reload per
    # unit. Generated units declare After=/Requires= dependencies; systemd
    # orders their start/stop jobs within the transaction. All units are still
    # individually checked below before the next backend can start.
    if verb == "start":
        return [[SYSTEMCTL, "enable", "--now", *units]]
    if verb == "stop":
        return [[SYSTEMCTL, "disable", "--now", *reversed(units)]]
    return [[SYSTEMCTL, "is-active", "--quiet", unit] for unit in units]


def stop_backend(mode: str, bridge: dict, runner: Runner = run) -> None:
    for argv in runtime_argv(mode, bridge, "stop"):
        checked(runner(argv, False), f"stopping {mode.upper()} runtime")
    for argv in runtime_argv(mode, bridge, "status"):
        result = runner(argv, False)
        if result.returncode == 0:
            raise ModeError(f"inactive {mode.upper()} service is still running")
        if is_dmr(mode):
            # A cleanly stopped or never-loaded worker is already safe. systemd
            # returns nonzero for reset-failed when such a unit is not loaded;
            # that must not roll a valid DMR -> digital mode switch back to DMR.
            runner([SYSTEMCTL, "reset-failed", argv[-1]], False)


def start_backend(mode: str, bridge: dict, runner: Runner = run) -> None:
    for argv in runtime_argv(mode, bridge, "start"):
        checked(runner(argv, False), f"starting {mode.upper()} runtime")
    for attempt in range(20):
        ready = True
        for argv in runtime_argv(mode, bridge, "status"):
            result = runner(argv, False)
            if result.returncode:
                ready = False
        if ready:
            return
        if attempt < 19:
            time.sleep(0.5)
    raise ModeError(f"{mode.upper()} runtime readiness was not confirmed")


def disconnect_backend(mode: str, bridge: dict, profile, runner: Runner = run) -> None:
    """End both halves of the selected session before its runtime is stopped."""
    bridge_id = str(bridge["id"])
    user = "mode-switch"
    controls = {
        "dmr": [
            "/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
            "--bridge", bridge_id, "--disconnect",
        ],
        "ysf": [
            "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
            "--disconnect", bridge_id, "--user", user, "--allow-unconfirmed",
        ],
        "p25": [
            "/usr/local/sbin/allscan-reimagined-p25-bridge-control",
            "disconnect", bridge_id, "--user", user,
        ],
        "nxdn": [
            "/usr/local/sbin/allscan-reimagined-nxdn-bridge-control",
            "disconnect", bridge_id, "--user", user,
        ],
        "m17": [
            "/usr/local/sbin/allscan-reimagined-m17-bridge-control",
            "--bridge", bridge_id, "--user", user, "disconnect",
        ],
    }
    command = controls[family(mode)]
    if CONTAINERIZED and mode in {"p25", "nxdn"}:
        command = [
            "/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py",
            "--container", profile.asterisk_container,
            "--proc-root", str(profile.host_proc), "--",
            "/usr/bin/env",
            "ASR_CONTAINER_WATCH_CONFIG=/run/allscan-reimagined-bridge-rpc/config.json",
            "ASR_CONTAINER_WATCH_SECRETS=/run/allscan-reimagined-bridge-rpc/bridge-mqtt-secrets.json",
            *command,
        ]
    checked(runner(command, False), f"disconnecting {mode.upper()} session")


def prepare_backend(mode: str, runner: Runner = run) -> None:
    """Apply mode-specific managed state before changing the live transport."""
    if mode == "ysf":
        checked(runner([
            "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
            "--sync-custom-hosts",
        ], False), "applying YSF reflector catalog")


def verify_dmr_access(bridge: dict, runner: Runner = run) -> None:
    """Read-only access check. TGIF checks its API, which answers at once. The other
    networks need the bridge logged in to the master, about 10 seconds after it starts."""
    tgif = str(bridge.get("dmrNetwork") or "tgif").lower() == "tgif"
    for attempt in range(1 if tgif else DMR_LOGIN_ATTEMPTS):
        if attempt:
            time.sleep(1)
        result = runner(["/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
                         "--bridge", str(bridge["id"]), "--verify-static-access"], False)
        if not result.returncode:
            return
    checked(result, "verifying read-only DMR Static TG access" if tgif else "waiting for the DMR network login")


def connect_selected_backend(mode: str, bridge: dict, runner: Runner = run) -> None:
    """Restore the configured session after its exclusive runtime is ready."""
    if is_dmr(mode):
        destination = str(bridge.get("_rollbackDmrTarget", ""))
        if not re.fullmatch(r"[0-9]{1,8}", destination) or not 1 <= int(destination) <= 16777215 or destination == "4000":
            raise ModeError("DMR rollback requires the confirmed previous talkgroup")
        checked(runner([
            "/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
            "--bridge", str(bridge["id"]), "--connect", destination,
        ], False), "connecting DMR talkgroup")
        return
    if mode == "m17":
        reflector = str(bridge.get("m17Reflector", "")).upper()
        module = str(bridge.get("m17Module", "")).upper()
        if not re.fullmatch(r"M17-[A-Z0-9]{3}", reflector) or not re.fullmatch(r"[A-Z]", module):
            raise ModeError("M17 Net Bridge selected reflector is invalid")
        checked(runner([
            "/usr/local/sbin/allscan-reimagined-m17-bridge-control",
            "--bridge", str(bridge["id"]), "--user", "mode-switch",
            "connect", "--reflector", reflector, "--module", module,
        ], False), "connecting M17 reflector")
        return
    if mode != "ysf":
        return
    destination = str(bridge.get("fixedDestination", ""))
    if not re.fullmatch(r"[0-9]{5}", destination):
        raise ModeError("YSF Net Bridge fixed reflector is invalid")
    checked(runner([
        "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
        "--connect", str(bridge["id"]), destination,
        "--user", "mode-switch",
    ], False), "connecting YSF reflector")


def configured_ports(mode: str, bridge: dict) -> tuple[int, int]:
    try:
        if mode == "m17":
            rx, tx = int(bridge["m17UsrpRxPort"]), int(bridge["m17UsrpTxPort"])
        else:
            ports = bridge["setupPorts"]
            rx, tx = int(ports["usrp_rx"]), int(ports["usrp_tx"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ModeError(f"{mode.upper()} USRP configuration is invalid") from exc
    if not (1024 <= rx <= 65535 and 1024 <= tx <= 65535 and rx != tx):
        raise ModeError(f"{mode.upper()} USRP ports are invalid")
    return rx, tx


def selected_ports(mode: str, bridge: dict) -> tuple[int, int]:
    rx, tx = configured_ports(mode, bridge)
    expected = core.unified_net_usrp_ports()
    if (rx, tx) != expected:
        raise ModeError(
            f"{mode.upper()} Net Bridge requires shared USRP ports "
            f"{expected[0]}:{expected[1]}; reprovision the backend"
        )
    return rx, tx


def rewrite_usrp_ini(text: str, rx: int, tx: int, spaced: bool) -> str:
    section = re.search(r"(?ms)^\[USRP\]\s*$.*?(?=^\[[^]]+\]\s*$|\Z)", text)
    if not section:
        raise ModeError("backend configuration has no [USRP] section")
    block = section.group(0)
    separator = " = " if spaced else "="
    for key, value in (("RxPort", rx), ("TxPort", tx)):
        pattern = re.compile(rf"(?mi)^{key}\s*=\s*[0-9]+\s*$")
        if len(pattern.findall(block)) != 1:
            raise ModeError(f"backend configuration has invalid {key}")
        block = pattern.sub(f"{key}{separator}{value}", block)
    return text[:section.start()] + block + text[section.end():]


def refresh_watch_snapshots(profile) -> None:
    if CONTAINERIZED:
        backend.refresh_watch_snapshots(profile)


def migrate_transport(profile, runner: Runner = run) -> dict:
    """Normalize legacy per-mode USRP ports without touching live app_rpt."""
    config_path = profile.asr_config / "config.json"
    rpt_path = profile.asterisk_config / "rpt.conf"
    original_config = config_path.read_text(encoding="utf-8")
    original_rpt = rpt_path.read_text(encoding="utf-8")
    config = json.loads(original_config)
    bridges = net_bridges(config)
    if {family(key) for key in bridges} != set(MODES):
        raise ModeError("all five Net Bridge modes must be provisioned before migration")
    mode = selected_key(config, bridges)
    if mode not in bridges:
        raise ModeError("selected Net Bridge mode is invalid")
    for candidate, bridge in bridges.items():
        runtime_argv(candidate, bridge, "status")
        configured_ports(candidate, bridge)

    rx, tx = core.unified_net_usrp_ports()
    files: dict[Path, bool] = {}
    for candidate in (key for key in bridges if is_dmr(key)):
        files[dmr_runtime_root(bridges[candidate]) / "analog" / "Analog_Bridge.ini"] = False
    for candidate in ("ysf", "p25", "nxdn"):
        bridge_id = str(bridges[candidate]["id"])
        files[Path(f"/opt/Analog_Bridge_{bridge_id}/Analog_Bridge.ini")] = False
    originals: dict[Path, str] = {}
    rendered: dict[Path, str] = {}
    for path, spaced in files.items():
        if path.is_symlink() or not path.is_file():
            raise ModeError(f"unsafe or missing backend configuration: {path}")
        originals[path] = path.read_text(encoding="utf-8")
        rendered[path] = rewrite_usrp_ini(originals[path], rx, tx, spaced)

    updated = json.loads(original_config)
    for bridge in updated["bridges"]:
        if not isinstance(bridge, dict) or bridge.get("cardType") not in NET_CARD_TYPES:
            continue
        bridge["node"] = str(NODE)
        bridge.pop("linkAlias", None)
        if bridge.get("mode") == "m17":
            bridge["m17UsrpRxPort"], bridge["m17UsrpTxPort"] = rx, tx
        else:
            bridge["setupPorts"]["usrp_rx"] = rx
            bridge["setupPorts"]["usrp_tx"] = tx
    updated_bridges = net_bridges(updated)
    lifecycle = load("asr_net_migration_lifecycle", "asr-bridge-lifecycle.py")
    for candidate in (key for key in bridges if is_dmr(key)):
        registered = lifecycle.MANIFEST_ROOT / (str(bridges[candidate]["id"]) + ".json")
        if registered.exists() or registered.is_symlink():
            raise ModeError("Registered Net DMR requires administrator-reviewed transport migration")
    new_rpt = unified_rpt(original_rpt, updated_bridges, mode, m17.configured_iax_port(profile.asterisk_config, container=CONTAINERIZED))
    stopped = False
    try:
        for candidate, bridge in bridges.items():
            stop_backend(candidate, bridge, runner)
        stopped = True
        for path, value in rendered.items():
            atomic(path, value)
        atomic(rpt_path, new_rpt)
        atomic(config_path, json.dumps(updated, sort_keys=True, indent=2) + "\n")
        refresh_watch_snapshots(profile)
    except Exception:
        if stopped:
            for path, value in originals.items():
                try:
                    atomic(path, value)
                except Exception:
                    pass
            try:
                atomic(rpt_path, original_rpt)
                atomic(config_path, original_config)
                refresh_watch_snapshots(profile)
            except Exception:
                pass
        raise
    return {"ok": True, "migrated": True, "mode": family(mode), "network": mode[4:] if is_dmr(mode) else None, "node": NODE,
            "usrpRx": rx, "usrpTx": tx, "appRptRestartRequired": True}


def strip_managed(text: str, bridge_ids: list[str]) -> str:
    for bridge_id in bridge_ids:
        for prefix in ("; ASR BRIDGE SETUP ", "; ASR MANAGED BRIDGE "):
            begin = f"{prefix}BEGIN {bridge_id}"
            end = f"{prefix}END {bridge_id}"
            text = re.sub(
                rf"(?ms)^[ \t]*{re.escape(begin)}\n.*?^[ \t]*{re.escape(end)}[ \t]*$\n?",
                "", text,
            )
        text = re.sub(
            rf"(?ms)^[ \t]*; BEGIN ASR BRIDGE {re.escape(bridge_id)} [a-f0-9]{{32}}\n.*?"
            rf"^[ \t]*; END ASR BRIDGE {re.escape(bridge_id)} [a-f0-9]{{32}}[ \t]*$\n?",
            "", text,
        )
    return text


def pre_registration_doorway(text: str, mode: str, bridge: dict) -> bool:
    """Recognize the doorway that ASR's own mode switch wrote before Beta 8.9.

    Those releases replaced the installer's creation markers with setup markers
    and never updated the ownership record. Only the exact, unedited block that
    ASR renders for the selected bridge qualifies, as the sole node 1999 section.
    """
    identity = str(bridge["id"])
    begin, end = (f"{m17.MANAGED_PREFIX}{edge} {identity}" for edge in ("BEGIN", "END"))
    rendered = m17.upsert_node_section("", identity, NODE, *selected_ports(mode, bridge))
    block = rendered[rendered.index(begin):rendered.index(end) + len(end)] + "\n"
    return (text.count(begin + "\n") == 1 and text.count("\n" + block) == 1
            and len(re.findall(rf"(?m)^[ \t]*\[{NODE}\]", text)) == 1)


def installed_root(lifecycle):
    """Resolve logical ownership paths natively or through the container profile."""
    return lifecycle.container_root_map(backend) if CONTAINERIZED else lifecycle.RootMap()


def registered_dmr_transition(original: str, rendered: str, bridge: dict | None,
                              old_mode: str, mode: str, rpt_path: Path,
                              manifest_root: Path | None = None,
                              old_bridge: dict | None = None):
    """Plan a shared-doorway handoff without losing installer provenance.

    A registered inactive DMR owns a reservation, not the other mode's node
    section. A registered active DMR owns exactly its marked, hashed block.
    The caller publishes the new manifest with the transport configuration and
    restores its byte-for-byte preimage on ordinary switch failure.

    ``old_bridge`` is given only for an operator's mode change. It lets that
    change bring a doorway written before Beta 8.9 under registration.
    """
    if bridge is None:
        return rendered, None
    lifecycle = load("asr_net_mode_lifecycle", "asr-bridge-lifecycle.py")
    root = lifecycle.MANIFEST_ROOT if manifest_root is None else manifest_root
    identity = str(bridge["id"])
    path = root / f"{identity}.json"
    if not path.exists() and not path.is_symlink():
        return rendered, None  # legacy, unregistered runtime
    live = root == lifecycle.MANIFEST_ROOT
    try:
        if live:
            lifecycle.ensure_safe_state_root(root)
            pending = lifecycle.PENDING_ROOT / path.name
            if pending.exists() or pending.is_symlink():
                raise ModeError("Registered DMR deletion is pending; reconcile before switching")
        manifest = lifecycle.validate_manifest(lifecycle.read_json_regular(path, root_only=live))
        if (manifest["bridgeId"] != identity or manifest["mode"] != "dmr"
                or manifest["role"] != "net" or manifest["bridgeNode"] != str(NODE)):
            raise ModeError("Registered DMR doorway ownership is inconsistent")
        creation = manifest["creationId"]
        # Creation markers are exact, not inferred from the Settings card.
        begin = f"; BEGIN ASR BRIDGE {identity} {creation}"
        end = f"; END ASR BRIDGE {identity} {creation}"
        found = lifecycle.marked_block(rpt_path, identity, creation, require_root=live,
                                       allow_directory_owner=True)
        previous_blocks = manifest["asteriskBlocks"]
        marker_lines = re.findall(
            rf"(?m)^\s*; (?:BEGIN ASR BRIDGE|END ASR BRIDGE|ASR BRIDGE SETUP BEGIN|ASR BRIDGE SETUP END|ASR MANAGED BRIDGE BEGIN|ASR MANAGED BRIDGE END) {re.escape(identity)}(?:[ \t].*)?$",
            original)
        adopting = (old_bridge is not None and mode != old_mode and found is None
                    and len(marker_lines) == (2 if old_mode == "dmr" else 0)
                    and pre_registration_doorway(original, old_mode, old_bridge))
        if adopting:
            manifest = dict(manifest, asteriskBlocks=[])
        elif old_mode == "dmr":
            if len(previous_blocks) != 1 or found is None or len(marker_lines) != 2:
                raise ModeError("Registered DMR doorway provenance is missing; administrator reconciliation required")
            owned = "".join(found[1])
            if (original.count(begin) != 1 or original.count(end) != 1
                    or original.count(owned) != 1
                    or hashlib.sha256(owned.encode()).hexdigest() != previous_blocks[0]["sha256"]):
                raise ModeError("Registered DMR doorway checksum changed; administrator reconciliation required")
        elif previous_blocks or found is not None or marker_lines:
            raise ModeError("Inactive registered DMR has contradictory doorway ownership")
        if live and old_mode != "dmr" and mode == "dmr":
            lifecycle.verify_created_resources(manifest, installed_root(lifecycle),
                                               inactive_net_dmr=True, content_may_change=True)
        updated = dict(manifest)
        if mode == "dmr":
            temporary_begin = f"{m17.MANAGED_PREFIX}BEGIN {identity}"
            temporary_end = f"{m17.MANAGED_PREFIX}END {identity}"
            if rendered.count(temporary_begin) != 1 or rendered.count(temporary_end) != 1:
                raise ModeError("Rendered DMR doorway is ambiguous")
            rendered = rendered.replace(temporary_begin, begin, 1).replace(temporary_end, end, 1)
            match = re.search(rf"(?ms)^{re.escape(begin)}\n.*?^{re.escape(end)}\n", rendered)
            if match is None:
                raise ModeError("Rendered DMR doorway has no complete ownership block")
            block = {"path": str(lifecycle.RPT_PATH), "marker": identity,
                     "creationId": creation, "sha256": hashlib.sha256(match.group().encode()).hexdigest()}
            if old_mode == "dmr" and [block] != previous_blocks:
                raise ModeError("Rendered DMR doorway differs from registered ownership")
            updated["asteriskBlocks"] = [block]
        else:
            updated["asteriskBlocks"] = []
        lifecycle.validate_manifest(updated)
        if updated["asteriskBlocks"] == previous_blocks:
            return rendered, None
        # The manifest contains ownership metadata, not credential values.
        return rendered, (path, path.read_text(encoding="utf-8"),
                          json.dumps(updated, sort_keys=True, indent=2) + "\n")
    except (OSError, ValueError, lifecycle.LifecycleError) as exc:
        raise ModeError(f"Registered DMR doorway verification failed: {exc}") from exc


def dmr_ownership(original: str, rendered: str, bridges: NetBridges, old_key: str,
                  new_key: str, rpt_path: Path, manifest_root: Path | None = None):
    """Run the registered-doorway handoff for every DMR Net bridge.

    Each DMR bridge sees itself as "dmr" when it owns the doorway before or
    after the change, and as the other mode (or "other") when it does not.
    Returns the rendered text and one ownership update per changed manifest.
    """
    def view(key: str, bridge_key: str) -> str:
        if key == bridge_key:
            return "dmr"
        return "other" if is_dmr(key) else key
    updates = []
    old_bridge = bridges.get(old_key) if old_key else None
    for key in [item for item in bridges if is_dmr(item)]:
        rendered, ownership = registered_dmr_transition(
            original, rendered, bridges[key], view(old_key, key), view(new_key, key),
            rpt_path, manifest_root, old_bridge)
        if ownership is not None:
            updates.append(ownership)
    return rendered, updates


@contextlib.contextmanager
def ownership_lock():
    """Serialize mode/config ownership changes against deletion reconciliation."""
    lifecycle = load("asr_net_mode_lifecycle_lock", "asr-bridge-lifecycle.py")
    fd = os.open(lifecycle.LOCK_PATH, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+") as lock:
        info = os.fstat(lock.fileno())
        if info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ModeError("Bridge lifecycle lock is unsafe")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ModeError("Bridge lifecycle is busy; retry mode selection") from exc
        yield


def unified_rpt(text: str, bridges: dict[str, dict], selected_mode: str, iax_port: int = 4569) -> str:
    selected = bridges[selected_mode]
    rx, tx = selected_ports(selected_mode, selected)
    old_nodes = {str(bridge.get("node", "")) for bridge in bridges.values()}
    text = strip_managed(text, [str(bridge["id"]) for bridge in bridges.values()])
    for node in old_nodes | {str(NODE)}:
        if node.isdigit():
            text = re.sub(
                rf"(?m)^\s*{re.escape(node)}\s*=\s*radio@127\.0\.0\.1(?::(?:4569|4572|{iax_port}))?/{re.escape(node)},NONE\s*$\n?",
                "", text,
            )
    text = m17.insert_nodes_mapping(text, NODE, iax_port)
    text = m17.upsert_node_section(text, str(selected["id"]), NODE, rx, tx)
    label = f"{selected_mode.upper()} Net Bridge ({selected['id']})"
    return text.replace(f"[{NODE}] ; M17 Bridge ({selected['id']})", f"[{NODE}] ; {label}")


def disconnect_transport(config: dict, bridge_node: str, runner: Runner = run) -> None:
    main_node = str(config.get("node", ""))
    if not re.fullmatch(r"[0-9]{3,10}", main_node):
        raise ModeError("main AllStar node is invalid")
    nodes = {str(NODE), bridge_node}
    if not all(re.fullmatch(r"[0-9]{3,10}", node) for node in nodes):
        raise ModeError("configured Net Bridge node is invalid")
    for node in sorted(nodes):
        runner([ASTERISK, "-rx", f"rpt cmd {main_node} ilink 11 {node}"], False)


def parse_lstats_links(output: str) -> set[tuple[str, str]]:
    if not re.search(
        r"^NODE\s+PEER\s+RECONNECTS\s+DIRECTION\s+CONNECT TIME\s+CONNECT STATE\s*$",
        output,
        re.MULTILINE,
    ):
        raise ModeError("Asterisk direct-link status was not recognized")
    return set(
        re.findall(
            r"^([A-Za-z0-9_][A-Za-z0-9_-]*)[ \t]+\S+[ \t]+\d+[ \t]+(IN|OUT)[ \t]+",
            output,
            re.MULTILINE,
        )
    )


def transport_linked(main_node: str, runner: Runner = run) -> bool:
    result = runner([ASTERISK, "-rx", f"rpt lstats {main_node}"], False)
    checked(result, "reading permanent Net Bridge link state")
    return any(node == str(NODE) for node, _direction in parse_lstats_links(result.stdout))


def ensure_transport_link(main_node: str, runner: Runner = run) -> None:
    if not transport_linked(main_node, runner):
        checked(
            runner([ASTERISK, "-rx", f"rpt cmd {NODE} ilink 3 {main_node}"], False),
            "restoring permanent Net Bridge link",
        )
        for attempt in range(40):
            if transport_linked(main_node, runner):
                return
            if attempt < 39:
                time.sleep(0.25)
        raise ModeError("Asterisk did not restore the permanent Net Bridge link")


def validate_registered_dmr_selection(profile, bridges: dict, mode: str,
                                      manifest_root: Path | None = None) -> None:
    """Refuse restart/reset when an interrupted handoff left conflicting state."""
    if not any(is_dmr(key) for key in bridges):
        return
    lifecycle = load("asr_net_selection_lifecycle", "asr-bridge-lifecycle.py")
    root = lifecycle.MANIFEST_ROOT if manifest_root is None else manifest_root
    registered = [key for key in bridges if is_dmr(key)
                  and ((root / (str(bridges[key]["id"]) + ".json")).exists()
                       or (root / (str(bridges[key]["id"]) + ".json")).is_symlink())]
    if not registered:
        return
    rpt_path = profile.asterisk_config / "rpt.conf"
    original = rpt_path.read_text(encoding="utf-8")
    candidate = unified_rpt(original, bridges, mode,
                            m17.configured_iax_port(profile.asterisk_config, container=CONTAINERIZED))
    _, updates = dmr_ownership(original, candidate, bridges, mode, mode, rpt_path, root)
    if updates:
        raise ModeError("Registered Net DMR selection needs administrator reconciliation")


def restore_transport(profile, runner: Runner = run) -> dict:
    config = json.loads((profile.asr_config / "config.json").read_text(encoding="utf-8"))
    bridges = net_bridges(config)
    mode = selected_key(config, bridges)
    if mode not in bridges:
        raise ModeError("selected Net Bridge mode is not provisioned")
    main_node = str(config.get("node", ""))
    if not re.fullmatch(r"[0-9]{3,10}", main_node):
        raise ModeError("main AllStar node is invalid")
    validate_registered_dmr_selection(profile, bridges, mode)
    ports = selected_ports(mode, bridges[mode])
    reload_and_verify(runner, expected_ports=ports)
    start_backend(mode, bridges[mode], runner)
    if is_dmr(mode):
        status = runner(["/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
                         "--bridge", str(bridges[mode]["id"]), "--status"], False)
        checked(status, "reading DMR destination before transport recovery")
        if json.loads(status.stdout).get("digitalLinked") is not True:
            disconnect_transport(config, str(NODE), runner)
            return {"ok": True, "mode": family(mode), "network": mode[4:] if is_dmr(mode) else None, "node": NODE,
                    "bridgeId": bridges[mode]["id"], "transportLinked": False}
    ensure_transport_link(main_node, runner)
    return {"ok": True, "mode": family(mode), "network": mode[4:] if is_dmr(mode) else None, "node": NODE,
            "bridgeId": bridges[mode]["id"], "transportLinked": True}


def reset_runtime(profile, runner: Runner = run) -> dict:
    """Return the installed Net Bridge to an idle, known-good runtime state."""
    config = json.loads((profile.asr_config / "config.json").read_text(encoding="utf-8"))
    bridges = net_bridges(config)
    mode = selected_key(config, bridges)
    if mode not in bridges:
        raise ModeError("selected Net Bridge mode is not provisioned")
    main_node = str(config.get("node", ""))
    if not re.fullmatch(r"[0-9]{3,10}", main_node):
        raise ModeError("main AllStar node is invalid")
    for candidate, bridge in bridges.items():
        runtime_argv(candidate, bridge, "status")
        selected_ports(candidate, bridge)
    validate_registered_dmr_selection(profile, bridges, mode)
    ports = selected_ports(mode, bridges[mode])
    try:
        disconnect_backend(mode, bridges[mode], profile, runner)
        disconnect_transport(config, str(bridges[mode].get("node", NODE)), runner)
        for candidate, bridge in bridges.items():
            stop_backend(candidate, bridge, runner)
        prepare_backend(mode, runner)
        refresh_watch_snapshots(profile)
        reload_and_verify(runner, expected_ports=ports)
        start_backend(mode, bridges[mode], runner)
        if not is_dmr(mode):
            ensure_transport_link(main_node, runner)
    except Exception as exc:
        recovery_error = ""
        try:
            prepare_backend(mode, runner)
            refresh_watch_snapshots(profile)
            reload_and_verify(runner, expected_ports=ports)
            start_backend(mode, bridges[mode], runner)
            if not is_dmr(mode):
                ensure_transport_link(main_node, runner)
        except Exception as recovery_exc:
            recovery_error = f"; automatic recovery failed: {recovery_exc}"
        raise ModeError(f"Net Bridge reset failed: {exc}{recovery_error}") from exc
    return {"ok": True, "reset": True, "mode": family(mode), "network": mode[4:] if is_dmr(mode) else None, "node": NODE,
            "bridgeId": bridges[mode]["id"], "transportLinked": not is_dmr(mode)}


def reload_and_verify(
    runner: Runner = run, node: int = NODE,
    expected_ports: tuple[int, int] | None = None,
) -> None:
    # Every Net Bridge backend shares one permanent chan_usrp endpoint. app_rpt
    # does not recreate a soft-hung rxchannel, and `rpt restart` disrupts every
    # node, so a routine mode switch must never replace this channel.
    checked(runner([ASTERISK, "-rx", "core reload"], False),
            "reloading unified Asterisk configuration")
    if expected_ports is not None:
        expected = f"usrp/127.0.0.1:{expected_ports[0]}:{expected_ports[1]}"
        channels = runner([ASTERISK, "-rx", f"rpt show channels {node}"], False)
        checked(channels, "reading unified Asterisk channels")
        match = re.search(r"(?mi)^rxchannel\s*:\s*(usrp/127\.0\.0\.1:[0-9]{4,5}:[0-9]{4,5})\s*$",
                          channels.stdout)
        if not match:
            raise ModeError("Asterisk did not report the unified USRP receive channel")
        if match.group(1).lower() != expected:
            raise ModeError(
                f"Asterisk node {node} is using {match.group(1)}, not permanent "
                f"USRP {expected}; one app_rpt recovery restart is required"
            )
    last = ""
    for _ in range(20):
        result = runner([ASTERISK, "-rx", f"rpt stats {node}"], False)
        last = (result.stderr or result.stdout).strip()
        if result.returncode == 0 and f"NODE {node} STATISTICS" in result.stdout:
            return
        time.sleep(0.25)
    raise ModeError(f"Asterisk node {node} readiness was not confirmed: {last[-300:]}")


def complete_native_install(record: dict, config: dict, runner: Runner = run) -> dict:
    """Finish a committed missing-mode install without a destructive mode switch.

    Caller holds both setup and Net mode locks and verifies the journal outputs
    before and after this operation. Repeating this exact activation after an
    interruption is intentional; no other configured backend is changed.
    """
    if CONTAINERIZED:
        raise ModeError("Native installation completion is unavailable in containers")
    mode,identity=record["kind"],record["identity"]
    selection=record["net"]
    bridges=net_bridges(config)
    if mode == "dmr":
        mode = next((key for key, item in bridges.items()
                     if is_dmr(key) and item.get("id") == identity), mode)
    if (mode not in bridges or bridges[mode]["id"]!=identity
            or config.get("netBridgeMode")!=selection["activeMode"]
            or selection["activeMode"] not in bridges):
        raise ModeError("Net installation selection changed")
    bridge=bridges[mode]
    if str(bridge.get("node"))!=str(NODE):
        raise ModeError("Installed Net Bridge node is invalid")
    units=dmr_units(bridge) if is_dmr(mode) else service_units(mode,bridge)
    if set(units)!=set(record["services"])-{"asterisk.service"}:
        raise ModeError("Net installation service inventory changed")
    if selection["preserved"] or mode=="m17":
        # An inactive add must not reconnect even a manually disconnected
        # selected transport. Unqualified M17 is deliberately stopped.
        for unit in units:
            result=runner([SYSTEMCTL,"show","--property=ActiveState","--property=UnitFileState",unit],False)
            fields=dict(line.split("=",1) for line in result.stdout.splitlines() if "=" in line)
            if result.returncode or fields.get("ActiveState")!="inactive" or fields.get("UnitFileState") not in {"disabled","static"}:
                raise ModeError("Installed inactive Net backend is not safely stopped")
        return {"verified":True,"inactive":True,"qualificationRequired":mode=="m17"}
    if set(bridges)!={mode}:
        raise ModeError("First-mode recovery found other Net backends")
    main=str(config.get("node",""))
    if not re.fullmatch(r"[0-9]{3,10}",main) or main==str(NODE):
        raise ModeError("Net recovery main node is invalid")
    # Installers already produced the correct exclusive node 1999 doorway
    # and verified service readiness. Do not rewrite configuration, remove
    # ownership markers, disconnect a digital session, or restart radio.
    reload_and_verify(runner,expected_ports=selected_ports(mode,bridge))
    start_backend(mode,bridge,runner)
    if is_dmr(mode):
        verify_dmr_access(bridge,runner)
        disconnect_transport(config, str(NODE), runner)
        if transport_linked(main,runner):
            raise ModeError("Net DMR must remain unlinked after provisioning")
        return {"verified":True,"inactive":False,"qualificationRequired":False,"transportLinked":False}
    connect_selected_backend(mode,bridge,runner)
    ensure_transport_link(main,runner)
    if not transport_linked(main,runner):
        raise ModeError("Net installation transport readiness was not verified")
    return {"verified":True,"inactive":False,"qualificationRequired":False}


def switch_mode(mode: str, profile, runner: Runner = run, *, manifest_root: Path | None = None,
                network: str | None = None) -> dict:
    if mode not in MODES:
        raise ModeError("invalid Net Bridge mode")
    if network and mode != "dmr":
        raise ModeError("a DMR network can only be chosen with the DMR mode")
    reported = "dmr" if mode == "dmr" and not network else None
    config_path = profile.asr_config / "config.json"
    rpt_path = profile.asterisk_config / "rpt.conf"
    original_config = config_path.read_text(encoding="utf-8")
    original_rpt = rpt_path.read_text(encoding="utf-8")
    config = json.loads(original_config)
    bridges = net_bridges(config)
    mode = requested_key(mode, network, bridges)
    if mode not in bridges:
        raise ModeError(f"Net Bridge mode {mode} is not provisioned")
    mode = bridges.canon(mode)
    validate_mode_preflight(mode, bridges[mode])
    for candidate, bridge in bridges.items():
        runtime_argv(candidate, bridge, "status")
        selected_ports(candidate, bridge)
    old_mode = selected_key(config, bridges)
    if old_mode not in bridges:
        old_mode = ""
    # Snapshot the actual previous transport state, not just its configured
    # mode. A failed switch must never reconnect a user-disconnected bridge.
    previous_linked = bool(old_mode and transport_linked(str(config.get("node", "")), runner))
    rollback_bridge = dict(bridges[old_mode]) if old_mode else {}
    if previous_linked and is_dmr(old_mode):
        result = runner(["/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
                         "--bridge", str(rollback_bridge["id"]), "--status"], False)
        checked(result, "reading previous DMR destination")
        try:
            status = json.loads(result.stdout)
            target = str(status.get("currentTg", ""))
        except (ValueError, AttributeError) as exc:
            raise ModeError("previous DMR status is invalid") from exc
        if status.get("linked") is True and re.fullmatch(r"[0-9]{1,8}", target) and 1 <= int(target) <= 16777215 and target != "4000":
            rollback_bridge["_rollbackDmrTarget"] = target
        else:
            previous_linked = False
    if previous_linked and old_mode == "m17":
        result = runner(["/usr/local/sbin/allscan-reimagined-m17-bridge-control",
                         "--bridge", str(rollback_bridge["id"]), "status"], False)
        checked(result, "reading previous M17 destination")
        try:
            status = json.loads(result.stdout)
            target = status.get("confirmedTarget")
        except (ValueError, AttributeError) as exc:
            raise ModeError("previous M17 status is invalid") from exc
        if status.get("digitalLinked") is True and isinstance(target, dict):
            rollback_bridge.update(m17Reflector=target.get("reflector"), m17Module=target.get("module"))
        else:
            previous_linked = False
    new_rpt = unified_rpt(original_rpt, bridges, mode, m17.configured_iax_port(profile.asterisk_config, container=CONTAINERIZED))
    new_rpt, ownership = dmr_ownership(original_rpt, new_rpt, bridges, old_mode, mode,
                                       rpt_path, manifest_root)

    updated = json.loads(original_config)
    for bridge in updated["bridges"]:
        if isinstance(bridge, dict) and bridge.get("cardType") in NET_CARD_TYPES:
            bridge["node"] = str(NODE)
    # Publish the selected mode in the staged configuration before starting its
    # runtime.  Backends such as M17 fail closed unless they can verify that
    # they are the selected unified mode.  The original configuration remains
    # available for the rollback path until readiness is confirmed.
    saved_selection(updated, mode)
    staged_config = json.dumps(updated, sort_keys=True, indent=2) + "\n"
    timings = {}
    phase_start = time.monotonic()
    def phase(name: str) -> None:
        nonlocal phase_start
        now = time.monotonic()
        timings[name] = round(now - phase_start, 3)
        phase_start = now
    try:
        prepare_backend(mode, runner)
        # Settings writes the persistent container volume. Publish that exact
        # state before a P25/NXDN teardown reads its protected host snapshot.
        refresh_watch_snapshots(profile)
        old_node = str(bridges[old_mode].get("node", NODE)) if old_mode else str(NODE)
        if old_mode:
            disconnect_backend(old_mode, bridges[old_mode], profile, runner)
        disconnect_transport(config, old_node, runner)
        phase("prepare_and_disconnect")
        for candidate, bridge in bridges.items():
            stop_backend(candidate, bridge, runner)
        phase("stop_all_backends")
        atomic(rpt_path, new_rpt)
        atomic(config_path, staged_config)
        for item in ownership:
            atomic(item[0], item[2])
        refresh_watch_snapshots(profile)
        reload_and_verify(runner, expected_ports=selected_ports(mode, bridges[mode]))
        phase("configuration_and_transport")
        start_backend(mode, bridges[mode], runner)
        phase("start_backend")
        # Selecting an already-qualified M17 mode is not an instruction to
        # connect its saved reflector. Only explicit qualification may do so.
        qualification_active = (mode == "m17"
                                and bridges[mode].get("m17AudioQualified") is not True
                                and bridges[mode].get("m17QualificationState") == "qualifying")
        if is_dmr(mode):
            verify_dmr_access(bridges[mode],runner)
        shared_ysf = mode == "ysf" and shares_standard_reflector(mode, bridges[mode], config)
        if (not is_dmr(mode) and mode != "m17" and not shared_ysf) or qualification_active:
            connect_selected_backend(mode, bridges[mode], runner)
            ensure_transport_link(str(updated.get("node", "")), runner)
        else:
            disconnect_transport(updated, str(NODE), runner)
        saved_selection(updated, mode)
        atomic(config_path, json.dumps(updated, sort_keys=True, indent=2) + "\n")
        refresh_watch_snapshots(profile)
        phase("complete_selection")
    except Exception as exc:
        for candidate, bridge in bridges.items():
            try:
                stop_backend(candidate, bridge, runner)
            except Exception:
                pass
        rollback_error = ""
        try:
            atomic(rpt_path, original_rpt)
            atomic(config_path, original_config)
            for item in ownership:
                atomic(item[0], item[1])
            refresh_watch_snapshots(profile)
            rollback_node = int(bridges[old_mode]["node"]) if old_mode else NODE
            rollback_ports = selected_ports(old_mode, bridges[old_mode]) if old_mode else None
            reload_and_verify(runner, rollback_node, rollback_ports)
            if old_mode:
                start_backend(old_mode, bridges[old_mode], runner)
                if previous_linked and not (old_mode == "ysf" and shares_standard_reflector(
                        old_mode, bridges[old_mode], config)):
                    connect_selected_backend(old_mode, rollback_bridge, runner)
                    ensure_transport_link(str(config.get("node", "")), runner)
                else:
                    disconnect_transport(config, str(NODE), runner)
        except Exception as rollback_exc:
            rollback_error = f"; rollback left all Net Bridge runtimes stopped: {rollback_exc}"
        raise ModeError(f"Net Bridge mode switch failed: {exc}{rollback_error}") from exc
    return {"ok": True, "mode": reported or (mode if is_dmr(mode) else family(mode)), "family": family(mode),
            "network": mode[4:] if is_dmr(mode) else None,
            "previousMode": old_mode or None,
            "previousNetwork": old_mode[4:] if is_dmr(old_mode) else None,
            "node": NODE, "bridgeId": bridges[mode]["id"], "ready": True,
            "phaseSeconds": timings}


def main() -> int:
    parser = argparse.ArgumentParser()
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--mode", type=mode_argument,
                           help="ysf, p25, nxdn, m17, dmr (default DMR network) or dmr-<network>")
    parser.add_argument("--network", help="DMR network key (with --mode dmr)")
    operation.add_argument("--migrate-transport", action="store_true")
    operation.add_argument("--restore-transport", action="store_true")
    operation.add_argument("--reset-runtime", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.mode is not None and args.mode.startswith("dmr-"):
        if args.network:
            parser.error("give the DMR network once: --mode dmr-<network>")
        args.mode, args.network = "dmr", args.mode[4:]
    if CONTAINERIZED:
        # Unlike broker-launched requests, direct root administration does not
        # inherit the broker marker.  The fixed profile remains fully validated.
        profile = backend.load_profile(PROFILE)
        if profile is None:
            raise SystemExit("container profile unavailable")
        backend.validate_active_profile(profile)
        os.environ[backend.PROFILE_ENV] = str(PROFILE)
    else:
        for path in (Path("/etc/allscan-reimagined"), Path("/etc/asterisk")):
            if path.is_symlink() or not path.is_dir():
                raise SystemExit(f"native configuration directory is unsafe: {path}")
        profile = SimpleNamespace(
            asr_config=Path("/etc/allscan-reimagined"),
            asterisk_config=Path("/etc/asterisk"),
        )
    config = json.loads((profile.asr_config / "config.json").read_text())
    bridges = net_bridges(config)
    if args.network and args.mode != "dmr":
        raise SystemExit("--network is only valid with --mode dmr")
    requested = (requested_key(args.mode, args.network, bridges)
                 if args.mode is not None else None)
    if requested is not None and requested not in bridges:
        raise SystemExit(f"Net Bridge mode {requested} is not provisioned")
    if requested is not None:
        requested = bridges.canon(requested)
    if args.dry_run:
        if args.migrate_transport:
            rx, tx = core.unified_net_usrp_ports()
            print(json.dumps({"ok": True, "migrate": True, "usrpRx": rx,
                              "usrpTx": tx}))
            return 0
        if args.restore_transport:
            mode = selected_key(config, bridges)
            if mode not in bridges:
                raise SystemExit("selected Net Bridge mode is not provisioned")
            rx, tx = selected_ports(mode, bridges[mode])
            print(json.dumps({"ok": True, "restore": True, "mode": family(mode), "network": mode[4:] if is_dmr(mode) else None,
                              "node": NODE, "bridgeId": bridges[mode]["id"],
                              "usrpRx": rx, "usrpTx": tx}))
            return 0
        if args.reset_runtime:
            mode = selected_key(config, bridges)
            if mode not in bridges:
                raise SystemExit("selected Net Bridge mode is not provisioned")
            rx, tx = selected_ports(mode, bridges[mode])
            print(json.dumps({"ok": True, "reset": True, "mode": family(mode), "network": mode[4:] if is_dmr(mode) else None,
                              "node": NODE, "bridgeId": bridges[mode]["id"],
                              "usrpRx": rx, "usrpTx": tx}))
            return 0
        rx, tx = selected_ports(requested, bridges[requested])
        print(json.dumps({"ok": True, "mode": requested, "family": family(requested), "node": NODE,
                          "network": requested[4:] if is_dmr(requested) else None,
                          "bridgeId": bridges[requested]["id"],
                          "usrpRx": rx, "usrpTx": tx}))
        return 0
    marker=Path("/etc/asr-maintenance/maintenance-writers-enrolled")
    try:
        if os.path.lexists(marker):
            if not CONTAINERIZED or profile.web_container!="allscan-reimagined-layered-allscan-1" or profile.asterisk_container!="allstarlink3":
                raise ModeError("Net Bridge maintenance enrollment requires Virtual")
            path=Path("/usr/local/libexec/allscan-reimagined/asr-maintenance-writer.py")
            for item in (path,*path.parents):
                info=item.lstat()
                expected=stat.S_ISREG if item==path else stat.S_ISDIR
                if not expected(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022:
                    raise ModeError("Untrusted maintenance writer")
            writer=runpy.run_path(str(path))
            if not writer["enrolled"]() or not args.mode:
                raise ModeError("Direct Net Bridge migration/reset is not enrolled")
            current=selected_key(config,bridges)
            def execute():
                # Revalidate the selected mode while holding admission.
                fresh=json.loads((profile.asr_config/"config.json").read_text())
                if selected_key(fresh,net_bridges(fresh))!=current:
                    raise ModeError("Net Bridge selection changed; retry")
                outcome=mutate(args,profile)
                # The maintenance writer knows the four protocol families only.
                return dict(outcome,mode=outcome.get("family",outcome.get("mode")))
            result=writer["run_net_mode"](writer["trusted_core"](),family(current),args.mode,execute)
            if args.network:
                result["mode"]=f"dmr-{args.network}"
        else:
            result=mutate(args,profile)
    except (RuntimeError,OSError,ValueError,subprocess.SubprocessError) as exc:
        print(json.dumps({"ok":False,"error":str(exc)[:240]}))
        return 1
    print(json.dumps(result))
    return 0


def mutate(args,profile):
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    info = os.fstat(descriptor)
    if info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
        os.close(descriptor)
        raise SystemExit("Net Bridge mode lock is unsafe")
    with os.fdopen(descriptor, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if not CONTAINERIZED:
                journal=load("asr_native_net_mode_guard","asr-native-install-journal.py")
                if journal.pending():
                    raise ModeError("Native bridge installation requires administrator reconciliation before mode changes")
            if args.migrate_transport:
                with ownership_lock():
                    result = migrate_transport(profile)
            elif args.restore_transport:
                with ownership_lock():
                    result = restore_transport(profile)
            elif args.reset_runtime:
                with ownership_lock():
                    result = reset_runtime(profile)
            else:
                with ownership_lock():
                    result = switch_mode(args.mode, profile, network=args.network)
        except (ModeError, OSError, ValueError, subprocess.SubprocessError):
            raise
    return result


if __name__ == "__main__":
    raise SystemExit(main())
