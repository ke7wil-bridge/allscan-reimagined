#!/usr/bin/env python3
"""Read-only provisioning plans for ASR-managed direct DMR bridges.

A Standard bridge relays one fixed talkgroup on its own private node.
A Net bridge shares node 1999 with the other Net Bridge modes and follows
the talkgroup selected through the managed Net DMR controller (TGIF only).

Each Standard bridge names a DMR network profile (#123).  Several bridges,
on the same or different networks, run side by side: each owns its node,
port block, services, credential and policy files.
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
ROOT_BASE = "/opt/allscan-reimagined-bridges"


class PlanError(RuntimeError):
    pass


@dataclass(frozen=True)
class DmrSettings:
    bridge_id: str
    callsign: str
    dmr_id: int
    talkgroup: int
    network: str = "tgif"
    master_host: str = "tgif.network"
    master_port: int = 62031
    title: str = "DMR Bridge"
    bridge_node: int | None = None
    tgif_essid: int | None = None
    timeslot: int = 2
    color_code: int = 1
    dmr_to_asl_gain_db: float = 0.0
    asl_to_dmr_gain_db: float = 0.0
    bridge_role: str = "standard"
    options: str = ""


NET_NODE = 1999
NETWORK_SCHEMA = 1

# Provider profiles (#123). BrandMeister is intentionally absent: see
# BRANDMEISTER_REFUSED.  Every listed network speaks the MMDVM
# Homebrew protocol (RPTL/RPTK/RPTC, optional RPTO options), which
# MMDVM_Bridge and the transparent ASR proxy already implement.  Profiles
# differ in defaults, ESSID handling, options support and in which client
# administration the network itself can enforce.  "native" means the
# provider's own API acts; "local" means only this node's gateway enforces;
# "unsupported" is shown as unavailable rather than claimed.
LOCAL_ONLY = {"kick": "local", "ban": "local", "roster": "local",
              "staticTalkgroups": "unsupported", "netBridge": "unsupported"}
NETWORKS: dict[str, dict[str, Any]] = {
    "tgif": {"label": "TGIF", "host": "tgif.network", "port": 62031,
             "defaultPassword": None, "options": False, "defaultEssid": 1,
             "roles": ("standard", "net"),
             "capabilities": {"kick": "native", "ban": "native", "roster": "native",
                              "staticTalkgroups": "native", "netBridge": "supported"}},
    "freedmr": {"label": "FreeDMR", "host": None, "port": 62031,
                "defaultPassword": "passw0rd", "options": True, "defaultEssid": 11,
                "roles": ("standard",), "capabilities": LOCAL_ONLY},
    "dmrplus": {"label": "DMR+ / IPSC2", "host": None, "port": 55555,
                "defaultPassword": "PASSWORD", "options": True, "defaultEssid": 12,
                "roles": ("standard",), "capabilities": LOCAL_ONLY},
    "systemx": {"label": "System X (FreeSTAR)", "host": None, "port": 62031,
                "defaultPassword": None, "options": True, "defaultEssid": 13,
                "roles": ("standard",), "capabilities": LOCAL_ONLY},
    "amcomm": {"label": "AmComm", "host": None, "port": 62031,
               "defaultPassword": None, "options": True, "defaultEssid": 14,
               "roles": ("standard",), "capabilities": LOCAL_ONLY},
    "vkdmr": {"label": "VKDMR", "host": "hot.vkdmr.com", "port": 55555,
              "defaultPassword": "PASSWORD", "options": True, "defaultEssid": 15,
              "roles": ("standard",), "capabilities": LOCAL_ONLY},
    "custom": {"label": "Custom DMR Network", "host": None, "port": 62031,
               "defaultPassword": None, "options": True, "defaultEssid": 16,
               "roles": ("standard",), "capabilities": LOCAL_ONLY},
}


# Options DMR+ and VKDMR need so a link to a talkgroup drops after 15 minutes of silence.
DEFAULT_OPTIONS = {"dmrplus": "StartRef=4000;RelinkTime=15;UserLink=1;",
                   "vkdmr": "StartRef=4000;RelinkTime=15;UserLink=1;"}


def _enable_net_bridge_adapters() -> None:
    """A network may run on the Net Bridge only when its adapter says it is complete.

    Each adapter in asr-dmr-net-networks.py lists "net" in ROLES once its
    talkgroup control works end to end; until then the network stays Standard-only.
    """
    path = HERE / "asr-dmr-net-networks.py"
    if not path.is_file():
        path = Path("/usr/local/libexec/allscan-reimagined/asr-dmr-net-networks.py")
    if not path.is_file():
        return
    spec = importlib.util.spec_from_file_location("asr_dmr_net_networks_roles", path)
    if not spec or not spec.loader:
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for key, adapter in module.ADAPTERS.items():
        if key in NETWORKS and "net" in adapter.ROLES:
            NETWORKS[key]["roles"] = tuple(adapter.ROLES)
            NETWORKS[key]["capabilities"] = dict(NETWORKS[key]["capabilities"], netBridge="supported")


_enable_net_bridge_adapters()

OPTIONS_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,23}=[A-Za-z0-9_.,:#*+-]{0,64}"
                        r"(?:;[A-Za-z][A-Za-z0-9_]{0,23}=[A-Za-z0-9_.,:#*+-]{0,64}){0,15};?")


# BrandMeister forbids bridging its talkgroups to AllStar or to any other
# network or mode, and blocks the DMR IDs that do it.  Every ASR DMR bridge
# is such a bridge, so ASR does not offer BrandMeister at all, including as
# a Custom DMR Network master.
BRANDMEISTER_REFUSED = (
    "BrandMeister does not allow bridging to AllStar or to any other network, "
    "and it can ban the DMR ID and callsign of anyone who does. ASR does not "
    "support BrandMeister. Choose another DMR network.")


def is_brandmeister_host(host: str) -> bool:
    host = str(host or "").strip().lower().rstrip(".")
    return host == "brandmeister.network" or host.endswith(".brandmeister.network")


def network_profile(network: str) -> dict[str, Any]:
    """Return the profile for a DMR network key; legacy blank means TGIF."""
    key = str(network or "tgif").strip().lower()
    if key == "brandmeister":
        raise PlanError(BRANDMEISTER_REFUSED)
    if key not in NETWORKS:
        raise PlanError(f"unsupported DMR network: {key[:24]}")
    return {"key": key, **NETWORKS[key]}


def network_label(network: str) -> str:
    return network_profile(network)["label"]


def network_capabilities(network: str) -> dict[str, str]:
    return dict(network_profile(network)["capabilities"])


def default_password(network: str) -> str:
    return network_profile(network)["defaultPassword"] or ""
NET_CARD_TYPES = {"dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"}


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise PlanError(f"cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def rooted(root: Path, logical: str) -> Path:
    return load("asr_backend_direct_dmr", "asr-provisioning-backend.py").map_path(root, logical)


def safe_regular(root: Path, logical: str) -> Path:
    path = rooted(root, logical)
    current = root.resolve()
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise PlanError(f"unsafe symbolic link in {logical}")
    if not path.is_file():
        raise PlanError(f"required ASL3 file is missing: {logical}")
    return path


def network_id(dmr_id: int, essid: int | None, network: str = "tgif") -> int:
    if dmr_id <= 999_999:
        if essid is not None:
            raise PlanError("six-digit repeater DMR IDs must not use a TGIF hotspot ESSID")
        return dmr_id
    if essid is None:
        # TGIF has always used ESSID 01 for a seven-digit ID. Every other
        # network gets its own default ESSID: the bare subscriber ID would
        # equal the Analog_Bridge subscriber ID, which that program refuses
        # to start with ("Repeater ID can not be the same as subscriber ID").
        essid = network_profile(network)["defaultEssid"]
        if essid is None:
            return dmr_id
    return dmr_id * 100 + essid


def gain_factor(db: float) -> float:
    return round(math.pow(10.0, db / 20.0), 4)


def validate(value: DmrSettings) -> DmrSettings:
    bridge_id = value.bridge_id.strip().lower()
    callsign = value.callsign.strip().upper()
    network = value.network.strip().lower()
    host = value.master_host.strip().lower()
    title = value.title.strip()
    # A network with one published server (VKDMR) fills it in when the form sent none.
    if network == "vkdmr" and (not host or host == "tgif.network"):
        host = NETWORKS["vkdmr"]["host"]
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
        raise PlanError("invalid bridge ID")
    if not re.fullmatch(r"[A-Z0-9]{3,10}", callsign) or not re.search(r"[A-Z]", callsign) or not re.search(r"[0-9]", callsign):
        raise PlanError("invalid station callsign")
    profile = network_profile(network)
    if value.bridge_role in {"standard", "net"} and value.bridge_role not in profile["roles"]:
        raise PlanError(f"the DMR Net Bridge is available only on TGIF, not {profile['label']}")
    options = str(value.options or "").strip()
    if not options and network in DEFAULT_OPTIONS:
        options = DEFAULT_OPTIONS[network]
    if options and not profile["options"]:
        raise PlanError(f"{profile['label']} does not accept MMDVM options; manage talkgroups on the network")
    if options and (len(options) > 300 or not OPTIONS_RE.fullmatch(options)):
        raise PlanError("DMR options must be KEY=VALUE pairs separated by ';' (300 characters or fewer)")
    if not isinstance(value.dmr_id, int) or not 1 <= value.dmr_id <= 9_999_999:
        raise PlanError("enter a valid 1-7 digit DMR ID")
    if type(value.talkgroup) is not int or (not (value.bridge_role == "net" and value.talkgroup == 0) and (not 1 <= value.talkgroup <= 16_777_215 or value.talkgroup == 4000)):
        raise PlanError("enter a valid fixed DMR talkgroup")
    if value.tgif_essid is not None and (not isinstance(value.tgif_essid, int) or not 1 <= value.tgif_essid <= 99):
        raise PlanError("TGIF hotspot ESSID must be 1-99")
    network_id(value.dmr_id, value.tgif_essid, network)
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?", host):
        raise PlanError("invalid DMR master hostname")
    if is_brandmeister_host(host):
        raise PlanError(BRANDMEISTER_REFUSED)
    if profile["key"] != "tgif" and host.endswith("tgif.network"):
        raise PlanError(f"enter the {profile['label']} master hostname; tgif.network is the TGIF master")
    if not isinstance(value.master_port, int) or not 1 <= value.master_port <= 65535:
        raise PlanError("invalid DMR master port")
    if value.timeslot not in (1, 2):
        raise PlanError("DMR timeslot must be 1 or 2")
    if not isinstance(value.color_code, int) or not 0 <= value.color_code <= 15:
        raise PlanError("DMR color code must be 0-15")
    for label, gain in (("DMR-to-ASL", value.dmr_to_asl_gain_db), ("ASL-to-DMR", value.asl_to_dmr_gain_db)):
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain) or not -20.0 <= gain <= 12.0:
            raise PlanError(f"{label} gain must be between -20 and +12 dB")
    if not title or len(title) > 80 or any(ch in title for ch in "\r\n\0"):
        raise PlanError("invalid bridge title")
    if value.bridge_node is not None and not 1001 <= value.bridge_node <= 1999:
        raise PlanError("private bridge node must be in 1001-1999")
    if value.bridge_role not in {"standard", "net"}:
        raise PlanError("bridge role must be standard or net")
    if value.bridge_role == "net" and value.bridge_node not in (None, NET_NODE):
        raise PlanError("the DMR Net Bridge always uses node 1999")
    return DmrSettings(bridge_id, callsign, value.dmr_id, value.talkgroup, network,
                       host, value.master_port, title, value.bridge_node,
                       value.tgif_essid, value.timeslot, value.color_code,
                       float(value.dmr_to_asl_gain_db), float(value.asl_to_dmr_gain_db),
                       value.bridge_role, options)


def bridge_network(bridge: dict[str, Any]) -> str:
    """Network key of a configured DMR bridge; entries before #123 are TGIF."""
    return str(bridge.get("dmrNetwork") or "tgif").strip().lower()


def configured_network_id(bridge: dict[str, Any]) -> str:
    """DMR ID/ESSID a configured bridge logs in with; derived for old entries."""
    raw = str(bridge.get("dmrNetworkId") or "").strip()
    if raw:
        return raw
    try:
        dmr_id = int(str(bridge.get("dmrId") or "").strip())
        essid_text = str(bridge.get("tgifEssid") or "").strip()
        essid = int(essid_text) if essid_text else None
        return str(network_id(dmr_id, essid, bridge_network(bridge)))
    except (PlanError, ValueError):
        return ""


def check_identity_collision(config: dict[str, Any], settings: DmrSettings) -> None:
    """Refuse a second session with the same DMR ID/ESSID on one master.

    A master keeps one session per repeater ID, so two ASR bridges logging in
    with the same ID would keep displacing each other.  Different networks,
    or different ESSIDs on one network, are independent.
    """
    wanted = str(network_id(settings.dmr_id, settings.tgif_essid, settings.network))
    host, port = str(settings.master_host).strip().lower(), int(settings.master_port)
    for item in config.get("bridges", []):
        if not isinstance(item, dict) or item.get("id") == settings.bridge_id:
            continue
        if str(item.get("mode") or "").lower() != "dmr" or item.get("architecture") != "direct-dvswitch":
            continue
        profile = NETWORKS.get(bridge_network(item), {})
        try:
            other_port = int(item.get("dmrMasterPort") or profile.get("port") or 0)
        except (TypeError, ValueError):
            continue
        # #611: entries saved before #123 carry no master host; use the
        # network's default master so a legacy TGIF bridge still counts.
        other_host = str(item.get("dmrMasterHost") or profile.get("host") or "").strip().lower()
        if other_host == host and other_port == port and configured_network_id(item) == wanted:
            raise PlanError(f"DMR ID/ESSID {wanted} is already used by bridge {item.get('id')} on this "
                            "network master, so the network would reject one of them (MSTNAK, missing "
                            "audio); choose a different hotspot ESSID. Common choice: 99 for a Standard "
                            "Bridge, 98 for the Net Bridge")


def port_block(bridge_id: str) -> dict[str, int]:
    base = 23000 + (zlib.crc32(bridge_id.encode()) & 0xFFFFFFFF) % 1800 * 16
    return {
        "usrp_rx": base,
        "usrp_tx": base + 1,
        "analog_rx": base + 2,
        "analog_tx": base + 3,
        "mmdvm_local": base + 4,
        "mmdvm_remote": base + 5,
        "emulator": base + 10,
    }


def plan(root: Path, settings: DmrSettings) -> dict[str, Any]:
    settings = validate(settings)
    config_path = safe_regular(root, CONFIG)
    rpt_path = safe_regular(root, RPT)
    modules_path = safe_regular(root, MODULES)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("bridges", []), list):
        raise PlanError("ASR bridges are invalid")
    core = load("asr_setup_core_direct_dmr", "asr-bridge-setup-core.py")
    facts = core.ASL3Adapter(root).detect()
    main_node = int(config["node"])
    matches = [item for item in config["bridges"] if isinstance(item, dict) and item.get("id") == settings.bridge_id]
    if len(matches) > 1 or (matches and matches[0].get("mode") != "dmr"):
        raise PlanError("bridge ID belongs to another or duplicate bridge")
    net = settings.bridge_role == "net"
    shared_net_node = net and any(
        isinstance(item, dict) and item.get("id") != settings.bridge_id
        and item.get("cardType") in NET_CARD_TYPES and str(item.get("node", "")) == str(NET_NODE)
        for item in config["bridges"])
    record_path = rooted(root, f"{STATE}/{settings.bridge_id}.json")
    if matches:
        if not record_path.is_file() or record_path.is_symlink():
            raise PlanError("cannot edit a DMR bridge without its ASR installation record")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if record.get("bridgeType") != "dmr" or record.get("architecture") != "direct-dvswitch":
            raise PlanError("installed DMR backend is not an ASR direct-DVSwitch instance")
        node = int(record["bridgeNode"])
        if (record.get("role") or "standard") != settings.bridge_role:
            raise PlanError("installed DMR bridge role is immutable; remove and reinstall to change it")
        if settings.bridge_node not in (None, node):
            raise PlanError("installed DMR bridge node is immutable; remove and reinstall to change it")
    else:
        used = set(facts.node_numbers) | {main_node}
        for bridge in config["bridges"]:
            if isinstance(bridge, dict):
                try:
                    used.add(int(bridge.get("node")))
                except (TypeError, ValueError):
                    pass
        node = NET_NODE if net else (settings.bridge_node or core.allocate_node(used))
        if node in used and not shared_net_node:
            raise PlanError("requested private node is already in use")
    # Node 1999 belongs to the unified Net Bridge. Preserve an existing
    # Standard assignment for non-renumbering edits, but never create one.
    prior = matches[0] if matches else None
    is_net = net
    legacy_standard = (prior is not None and str(prior.get("node", "")) == "1999"
                       and prior.get("cardType", "standard") == "standard")
    if not is_net and (node == 1999 or settings.bridge_node == 1999) and not (legacy_standard and node == 1999):
        raise PlanError("node 1999 is reserved for the Unified Net Bridge; choose another Standard Bridge node")
    if is_net and any(isinstance(item, dict) and str(item.get("node", "")) == "1999"
                      and item.get("cardType", "standard") == "standard"
                      for item in config.get("bridges", [])):
        raise PlanError("node 1999 is occupied by a Standard Bridge; migrate it before installing Net Bridge")
    check_identity_collision(config, settings)
    ports = port_block(settings.bridge_id)
    if net:
        ports["usrp_rx"], ports["usrp_tx"] = core.unified_net_usrp_ports()
    endpoint_guard = load("asr_bridge_endpoint_guard_asr_bridge_setup_dmr", "asr-bridge-endpoint-collisions.py")
    try:
        endpoint_guard.check_candidate(root, config, settings.bridge_id, "dmr",
                                       ports, role=settings.bridge_role)
    except ValueError as exc:
        raise PlanError(str(exc)) from exc
    base = f"{ROOT_BASE}/{settings.bridge_id}"
    services = [f"asr-dmr-vocoder-{settings.bridge_id}.service",
                f"asr-dmr-mmdvm-{settings.bridge_id}.service",
                f"asr-dmr-analog-{settings.bridge_id}.service",
                f"asr-dmr-admin-{settings.bridge_id}.service"]
    m17 = load("asr_iax_port_dmr", "asr-bridge-setup-m17.py")
    try:
        iax_port = m17.provisioning_iax_port(root)
    except (m17.InstallError, OSError, ValueError) as exc:
        raise PlanError(str(exc)) from exc
    result = {
        "iaxBindPort": iax_port,
        "schema": 1, "bridgeType": "dmr", "architecture": "direct-dvswitch",
        "settings": asdict(settings), "mainNode": main_node, "bridgeNode": node,
        "dmrNetworkId": network_id(settings.dmr_id, settings.tgif_essid, settings.network),
        "network": {"key": settings.network, "label": network_label(settings.network),
                    "capabilities": network_capabilities(settings.network)},
        "ports": ports, "gains": {"dmrToAsl": gain_factor(settings.dmr_to_asl_gain_db),
                                     "aslToDmr": gain_factor(settings.asl_to_dmr_gain_db)},
        "role": settings.bridge_role,
        "resources": {"root": base, "config": CONFIG, "rpt": RPT,
                      "modules": MODULES, "record": f"{STATE}/{settings.bridge_id}.json",
                      **({"netTarget": f"{base}/tgif-run/net-target",
                          "staticToken": f"{base}/secrets/tgif-static-token"} if net else {})},
        "services": services,
        "hostState": {"configSha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
                      "rptSha256": hashlib.sha256(rpt_path.read_bytes()).hexdigest(),
                      "modulesSha256": hashlib.sha256(modules_path.read_bytes()).hexdigest()},
    }
    result["digest"] = hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return result
