#!/usr/bin/env python3
"""Read-only ASL3 provisioning plans for isolated P25, NXDN, YSF and D-Star bridges.

No host mutation belongs in this module. The installer must re-plan under the
privileged lock and compare the preview digest before applying any changes.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import sys
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CONFIG = "/etc/allscan-reimagined/config.json"
RPT = "/etc/asterisk/rpt.conf"
MODULES = "/etc/asterisk/modules.conf"
STATE = "/var/lib/allscan-reimagined/bridge-setup/installations"
MODES = {"p25": "P25Gateway", "nxdn": "NXDNGateway", "ysf": "YSFGateway",
         "dstar": "DStarGateway"}
# D-Star reflector families and the standard UDP port DStarGateway uses for
# each. DStarGateway host files carry no port, so the port is not a choice.
DSTAR_PROTOCOL_PORTS = {"XRF": 30001, "XLX": 30051, "DCS": 30051, "REF": 20001}
# DStarGateway always listens on these fixed UDP ports (DExtra, its first
# outgoing DExtra link, D-Plus and DCS), so one host runs one D-Star bridge.
DSTAR_FIXED_UDP_PORTS = (30001, 30002, 20001, 30051)
AMBE_DEVICE_RE = re.compile(r"/dev/serial/by-id/[A-Za-z0-9_.:+-]{1,200}")
AMBE_SPEEDS = ("auto", "460800", "230400")

class PlanError(RuntimeError):
    pass

@dataclass(frozen=True)
class DigitalSettings:
    mode: str
    bridge_id: str
    callsign: str
    digital_id: int
    destination: int
    reflector_host: str
    reflector_port: int
    title: str = ""
    bridge_node: int | None = None
    bridge_role: str = "standard"
    reflector_name: str = ""
    nxdn_id: int | None = None
    digital_to_asl_gain_db: float = 0.0
    asl_to_digital_gain_db: float = 0.0
    # D-Star only: this bridge's own module letter, the reflector module to
    # link, and the USB AMBE stick that does the audio coding.
    dstar_module: str = ""
    reflector_module: str = ""
    ambe_device: str = ""
    ambe_speed: str = "auto"


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise PlanError(f"cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def validate_dstar(value: DigitalSettings) -> DigitalSettings:
    """D-Star has callsign/module/reflector settings instead of numeric IDs."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", value.bridge_id):
        raise PlanError("invalid bridge ID")
    callsign = value.callsign.upper().strip()
    if (not re.fullmatch(r"[A-Z0-9]{3,7}", callsign) or not re.search(r"[A-Z]", callsign)
            or not re.search(r"[0-9]", callsign)):
        raise PlanError("enter your callsign (3 to 7 letters and digits) for D-Star")
    module = value.dstar_module.upper().strip() or "B"
    if not re.fullmatch(r"[A-FH-Z]", module):
        raise PlanError("the bridge module must be one letter (G is reserved for gateways)")
    reflector = value.reflector_name.upper().strip()
    if not re.fullmatch(r"(?:XRF|XLX|DCS|REF)[0-9A-Z]{3}", reflector):
        raise PlanError("enter a D-Star reflector such as XLX307, XRF757, DCS006 or REF030")
    target = value.reflector_module.upper().strip()
    if not re.fullmatch(r"[A-Z]", target):
        raise PlanError("enter the reflector module as one letter, such as C")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", value.reflector_host):
        raise PlanError("invalid reflector host")
    port = DSTAR_PROTOCOL_PORTS[reflector[:3]]
    if value.reflector_port not in (0, port):
        raise PlanError(f"{reflector[:3]} reflectors use port {port}")
    if not AMBE_DEVICE_RE.fullmatch(value.ambe_device) or ".." in value.ambe_device:
        raise PlanError("choose the USB AMBE stick from the list")
    if value.ambe_speed not in AMBE_SPEEDS:
        raise PlanError("AMBE stick speed must be Auto, 460800 or 230400")
    for direction, gain in (("Digital-to-ASL", value.digital_to_asl_gain_db),
                            ("ASL-to-digital", value.asl_to_digital_gain_db)):
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain) or not -20 <= gain <= 12:
            raise PlanError(f"{direction} gain must be between -20 and +12 dB")
    if not isinstance(value.title, str) or len(value.title) > 80 or any(ch in value.title for ch in "\r\n\0"):
        raise PlanError("invalid bridge title")
    if value.bridge_role != "standard":
        raise PlanError("D-Star bridges are Standard bridges; Net Bridge does not include D-Star")
    if value.bridge_node is not None and (not isinstance(value.bridge_node, int) or not 1001 <= value.bridge_node <= 1999):
        raise PlanError("private bridge node must be in 1001-1999")
    return DigitalSettings(**{
        **asdict(value), "callsign": callsign, "dstar_module": module,
        "reflector_name": reflector, "reflector_module": target,
        "reflector_port": port, "digital_id": 0, "destination": 0, "nxdn_id": None,
    })


def validate(value: DigitalSettings) -> DigitalSettings:
    if value.mode not in MODES:
        raise PlanError("unsupported digital mode")
    if value.mode == "dstar":
        return validate_dstar(value)
    if value.dstar_module or value.reflector_module or value.ambe_device:
        raise PlanError("D-Star settings are only valid for D-Star bridges")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", value.bridge_id):
        raise PlanError("invalid bridge ID")
    callsign = value.callsign.upper().strip()
    if not re.fullmatch(r"[A-Z0-9]{3,10}", callsign) or not re.search(r"[A-Z]", callsign) or not re.search(r"[0-9]", callsign):
        raise PlanError("invalid station callsign")
    if not isinstance(value.digital_id, int) or not 1 <= value.digital_id <= 9_999_999:
        raise PlanError("enter a valid 1-7 digit digital ID")
    if not isinstance(value.destination, int) or not 11 <= value.destination <= 65534:
        raise PlanError("destination is outside the supported range")
    reserved = set(range(1, 11)) | {20, 9999}
    if value.mode == "p25":
        reserved |= {10999}
    if value.destination in reserved:
        raise PlanError("destination is reserved")
    if value.mode == "ysf" and value.destination < 10000:
        raise PlanError("YSF destination must have five digits")
    for direction, gain in (("Digital-to-ASL", value.digital_to_asl_gain_db),
                            ("ASL-to-digital", value.asl_to_digital_gain_db)):
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain) or not -20 <= gain <= 12:
            raise PlanError(f"{direction} gain must be between -20 and +12 dB")
    nxdn_id = value.nxdn_id
    if value.mode == "nxdn":
        nxdn_id = nxdn_id if nxdn_id is not None else value.destination
        if not isinstance(nxdn_id, int) or not 1 <= nxdn_id <= 65535:
            raise PlanError("NXDN identity is outside the supported range")
    elif nxdn_id is not None:
        raise PlanError("NXDN identity is only valid for NXDN bridges")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", value.reflector_host):
        raise PlanError("invalid reflector host")
    if not isinstance(value.reflector_port, int) or not 1 <= value.reflector_port <= 65535:
        raise PlanError("invalid reflector port")
    reflector_name = value.reflector_name.strip()
    if value.mode == "ysf" and reflector_name and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,79}", reflector_name):
        raise PlanError("invalid YSF reflector name")
    if not isinstance(value.title, str) or len(value.title) > 80 or any(ch in value.title for ch in "\r\n\0"):
        raise PlanError("invalid bridge title")
    if value.bridge_role not in {"standard", "net"}:
        raise PlanError("bridge role must be standard or net")
    if value.bridge_node is not None and (not isinstance(value.bridge_node, int) or not 1001 <= value.bridge_node <= 1999):
        raise PlanError("private bridge node must be in 1001-1999")
    return DigitalSettings(**{
        **asdict(value), "callsign": callsign, "nxdn_id": nxdn_id,
        "reflector_name": reflector_name,
    })


def rooted(root: Path, logical: str) -> Path:
    return load("asr_backend_digital", "asr-provisioning-backend.py").map_path(root, logical)


def safe_regular(root: Path, logical: str) -> Path:
    path = rooted(root, logical)
    current = root.resolve()
    for component in path.relative_to(root).parts:
        current = current / component
        if current.is_symlink():
            raise PlanError(f"unsafe symbolic link in {logical}")
    if not path.is_file():
        raise PlanError(f"required ASL3 file is missing: {logical}")
    return path


def port_block(bridge_id: str) -> dict[str, int]:
    # 16 adjacent ports per instance; the plan includes every receiver.
    base = 23000 + (zlib.crc32(bridge_id.encode()) & 0xffffffff) % 1800 * 16
    return dict(zip(("usrp_rx", "usrp_tx", "analog_rx", "analog_tx",
                     "mmdvm_rx", "mmdvm_tx", "gateway_rx", "gateway_tx",
                     "network", "remote", "emulator", "mqtt"),
                    range(base, base + 12)))


def udp_tables(root: Path) -> list[Path]:
    """The /proc UDP tables of the network the D-Star services will join.

    Native installs use the host's own tables. Docker installs run every
    bridge service inside the Asterisk container's network namespace, so its
    fixed D-Star ports must be free there, not on the host.
    """
    backend = load("asr_backend_dstar_udp", "asr-provisioning-backend.py")
    profile = backend.load_profile() if root == Path("/") else None
    if profile is None:
        return [root / "proc/net/udp", root / "proc/net/udp6"]
    try:
        state = backend.docker_inspect(profile.asterisk_container)["State"]
        pid = int(state["Pid"])
    except (backend.BackendError, OSError, KeyError, TypeError, ValueError) as exc:
        raise PlanError("the Asterisk container is not running; start it and try again") from exc
    if state.get("Running") is not True or pid < 2:
        raise PlanError("the Asterisk container is not running; start it and try again")
    return [profile.host_proc / str(pid) / "net/udp", profile.host_proc / str(pid) / "net/udp6"]


def udp_ports_in_use(root: Path, tables: list[Path] | None = None) -> set[int]:
    """Local UDP ports with a bound socket, from /proc (IPv4 and IPv6)."""
    used: set[int] = set()
    for path in (tables if tables is not None else udp_tables(root)):
        try:
            lines = path.read_text(encoding="ascii").splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 1 and ":" in fields[1]:
                used.add(int(fields[1].rsplit(":", 1)[1], 16))
    return used


def check_dstar(root: Path, config: dict[str, Any], settings: DigitalSettings) -> None:
    others = [item for item in config.get("bridges", [])
              if isinstance(item, dict) and item.get("id") != settings.bridge_id]
    if any(str(item.get("mode", "")).lower() == "dstar" for item in others):
        raise PlanError("this node already has a D-Star bridge; one D-Star bridge per node is supported")
    for item in others:
        if str(item.get("ambeDevice") or "") == settings.ambe_device:
            raise PlanError(f"this AMBE stick already serves bridge {item.get('id')}; one stick serves one bridge")
    # Docker installs run this check on the host too (through the ASR host
    # service), where the stick is plugged in and the D-Star services run.
    device = root / settings.ambe_device.lstrip("/")
    if root == Path("/") and not device.exists():
        raise PlanError("the USB AMBE stick is not plugged in; plug it in and try again")
    record = root / f"{STATE}/{settings.bridge_id}.json".lstrip("/")
    if not record.is_file():
        busy = sorted(set(DSTAR_FIXED_UDP_PORTS) & udp_ports_in_use(root))
        if busy:
            raise PlanError("other D-Star software already uses UDP port(s) "
                            + ", ".join(map(str, busy)) + "; stop it before adding this bridge")


def plan(root: Path, settings: DigitalSettings) -> dict[str, Any]:
    settings = validate(settings)
    config_path = safe_regular(root, CONFIG)
    rpt_path = safe_regular(root, RPT)
    modules_path = safe_regular(root, MODULES)
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PlanError("ASR configuration is invalid") from exc
    if not isinstance(config, dict) or not isinstance(config.get("bridges", []), list):
        raise PlanError("ASR bridges are invalid")
    core = load("asr_setup_core_digital", "asr-bridge-setup-core.py")
    source = load("asr_runtime_sources_digital", "asr-bridge-runtime-sources.py")
    facts = core.ASL3Adapter(root).detect()
    if root == Path("/"):
        if not facts.systemd:
            raise PlanError("managed digital bridges require systemd")
        if not load("asr_backend_digital_module", "asr-provisioning-backend.py").asterisk_module_available():
            raise PlanError("Asterisk chan_usrp module is not installed")
    if settings.mode == "dstar":
        check_dstar(root, config, settings)
    runtime = source.describe(settings.mode)
    try:
        main_node = int(config["node"])
    except (KeyError, ValueError, TypeError) as exc:
        raise PlanError("main AllStar node is missing") from exc
    matches = [bridge for bridge in config["bridges"]
               if isinstance(bridge, dict) and bridge.get("id") == settings.bridge_id]
    shared_net_node = (settings.bridge_role == "net"
                       and any(isinstance(item, dict)
                               and item.get("id") != settings.bridge_id
                               and item.get("cardType") in {"dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"}
                               and str(item.get("node", "")) == "1999"
                               for item in config["bridges"]))
    if len(matches) > 1 or (matches and matches[0].get("mode") != settings.mode):
        raise PlanError("bridge ID belongs to another or duplicate bridge")
    record_path = rooted(root, f"{STATE}/{settings.bridge_id}.json")
    if matches:
        if not record_path.is_file() or record_path.is_symlink():
            raise PlanError("cannot change an unowned bridge instance")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if record.get("bridgeType") != settings.mode:
            raise PlanError("installation ownership record does not match")
        try:
            node = 1999 if settings.bridge_role == "net" else int(matches[0]["node"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PlanError("existing bridge node is invalid") from exc
        if record.get("bridgeNode") != node and not (
                settings.bridge_role == "net" and node == 1999
                and record.get("bridgeType") == settings.mode):
            raise PlanError("existing bridge node differs from installation record")
    else:
        used = set(facts.node_numbers) | {main_node}
        for bridge in config["bridges"]:
            if isinstance(bridge, dict):
                try:
                    used.add(int(bridge.get("node")))
                except (ValueError, TypeError):
                    pass
        node = 1999 if settings.bridge_role == "net" else (settings.bridge_node or core.allocate_node(used))
        if node in used and not shared_net_node:
            raise PlanError("requested private node is already in use")
    # Node 1999 belongs to the unified Net Bridge. Preserve an existing
    # Standard assignment for non-renumbering edits, but never create one.
    prior = matches[0] if matches else None
    is_net = settings.bridge_role == "net"
    legacy_standard = (prior is not None and str(prior.get("node", "")) == "1999"
                       and prior.get("cardType", "standard") == "standard")
    if not is_net and (node == 1999 or settings.bridge_node == 1999) and not (legacy_standard and node == 1999):
        raise PlanError("node 1999 is reserved for the Unified Net Bridge; choose another Standard Bridge node")
    if is_net and any(isinstance(item, dict) and str(item.get("node", "")) == "1999"
                      and item.get("cardType", "standard") == "standard"
                      for item in config.get("bridges", [])):
        raise PlanError("node 1999 is occupied by a Standard Bridge; migrate it before installing Net Bridge")
    ports = port_block(settings.bridge_id)
    if settings.bridge_role == "net":
        ports["usrp_rx"], ports["usrp_tx"] = core.unified_net_usrp_ports()
    endpoint_guard = load("asr_bridge_endpoint_guard_asr_bridge_setup_digital", "asr-bridge-endpoint-collisions.py")
    try:
        endpoint_guard.check_candidate(root, config, settings.bridge_id, settings.mode,
                                       ports, role=settings.bridge_role)
    except ValueError as exc:
        raise PlanError(str(exc)) from exc
    gateway = MODES[settings.mode]
    instance = settings.bridge_id
    resources = {
        "gateway": (f"/opt/{gateway}_{instance}/dstargateway.cfg" if settings.mode == "dstar"
                    else f"/opt/{gateway}_{instance}/{gateway}.ini"),
        "analog": f"/opt/Analog_Bridge_{instance}/Analog_Bridge.ini",
        "mmdvm": f"/opt/MMDVM_Bridge_{instance}/MMDVM_Bridge.ini",
        "logMarker": f"/var/log/mmdvm/.asr-{instance}",
        "config": CONFIG, "rpt": RPT, "modules": MODULES,
    }
    if settings.mode == "dstar":
        resources["ambeServer"] = f"/opt/{gateway}_{instance}/asr-ambe-usb-server.py"
    elif settings.mode != "p25":
        resources["emulator"] = f"/opt/md380-emu_{instance}/md380-emu"
    if settings.mode in {"p25", "nxdn"}:
        resources.update({
            "mqttConfig": f"/etc/mosquitto/asr-{instance}.conf",
            "mqttPasswords": f"/etc/mosquitto/asr-{instance}.passwords",
            "mqttAcl": f"/etc/mosquitto/asr-{instance}.acl",
        })
    services = [f"{settings.mode}gateway-{instance}.service",
                f"mmdvm-bridge-{instance}.service",
                f"analog-bridge-{instance}.service"]
    if settings.mode == "dstar":
        # Same position as the software vocoder: the stick's AMBE server.
        services.append(f"asr-ambe-{instance}.service")
    elif settings.mode != "p25":
        services.append(f"md380-emu-{instance}.service")
    if settings.mode in {"p25", "nxdn"}:
        services.append(f"asr-mqtt-{instance}.service")
    for path in (*resources.values(), *(f"/etc/systemd/system/{name}" for name in services)):
        candidate = rooted(root, path)
        if candidate.is_symlink():
            raise PlanError(f"unsafe resource link: {path}")
        if candidate.exists() and not matches and path not in (CONFIG, RPT, MODULES):
            raise PlanError(f"unmanaged bridge resource already exists: {path}")
    sources = {"gateway": runtime["gateway"], "binaryArtifacts": runtime["binaryArtifacts"],
               "softwareVocoder": runtime["softwareVocoder"]}
    m17 = load("asr_iax_port_digital", "asr-bridge-setup-m17.py")
    try:
        iax_port = m17.provisioning_iax_port(root)
    except (m17.InstallError, OSError, ValueError) as exc:
        raise PlanError(str(exc)) from exc
    result = {
        "iaxBindPort": iax_port,
        "schema": 1, "bridgeType": settings.mode, "settings": asdict(settings),
        "mainNode": main_node, "bridgeNode": node, "ports": ports,
        "resources": resources, "services": services, "sources": sources,
        "hostState": {
            "configSha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
            "rptSha256": hashlib.sha256(rpt_path.read_bytes()).hexdigest(),
            "modulesSha256": hashlib.sha256(modules_path.read_bytes()).hexdigest(),
        },
    }
    result["digest"] = hashlib.sha256(
        json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return result
