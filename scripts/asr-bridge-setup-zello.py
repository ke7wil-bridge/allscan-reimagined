#!/usr/bin/env python3
"""Read-only planning and host rendering for ASR-managed Zello."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import sys
import urllib.parse
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CONFIG = "/etc/allscan-reimagined/config.json"
RPT = "/etc/asterisk/rpt.conf"
MODULES = "/etc/asterisk/modules.conf"
STATE = "/var/lib/allscan-reimagined/bridge-setup/installations"
ROOT = "/opt/allscan-reimagined-bridges/zello"

class PlanError(RuntimeError):
    pass

@dataclass(frozen=True)
class ZelloSettings:
    bridge_id: str
    username: str
    channel: str
    issuer: str
    ws_endpoint: str = "wss://zello.io/ws"
    title: str = "Zello Bridge"
    bridge_node: int | None = None
    zello_to_asl_gain_db: float = 0.0
    asl_to_zello_gain_db: float = 0.0

def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise PlanError(f"cannot load {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

_BACKEND = None

def provisioning_backend():
    global _BACKEND
    if _BACKEND is None:
        _BACKEND = load("asr_provisioning_backend_zello", "asr-provisioning-backend.py")
    return _BACKEND

def rooted(root: Path, logical: str) -> Path:
    # Docker nodes keep the ASR config and the Asterisk config in mounted host
    # directories; the provisioning backend maps those logical paths. Native
    # nodes (no profile) and fixture roots resolve exactly as before.
    if root == Path("/"):
        return provisioning_backend().map_path(root, logical)
    return root / logical.lstrip("/")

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

def port_block(bridge_id: str) -> dict[str, int]:
    base = 63000 + (zlib.crc32(bridge_id.encode()) & 0xffffffff) % 900
    return {"usrp_rx": base, "usrp_tx": base + 1}

def validate(value: ZelloSettings) -> ZelloSettings:
    bridge_id = value.bridge_id.strip().lower()
    username = value.username.strip()
    channel = value.channel.strip()
    issuer = value.issuer.strip()
    endpoint = value.ws_endpoint.strip()
    title = value.title.strip()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
        raise PlanError("invalid bridge ID")
    for label, item, maximum in (("Zello username", username, 80), ("Zello channel", channel, 120),
                                 ("Zello issuer", issuer, 160), ("bridge title", title, 80)):
        if not item or len(item) > maximum or any(ch in item for ch in "\r\n\0"):
            raise PlanError(f"invalid {label}")
    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme != "wss" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise PlanError("Zello WebSocket endpoint must be a wss:// URL")
    if value.bridge_node is not None and not 1001 <= value.bridge_node <= 1999:
        raise PlanError("private bridge node must be in 1001-1999")
    for label, gain in (("Zello-to-ASL gain", value.zello_to_asl_gain_db),
                        ("ASL-to-Zello gain", value.asl_to_zello_gain_db)):
        if isinstance(gain, bool) or not isinstance(gain, (int, float)) or not math.isfinite(gain) or not -20 <= gain <= 12:
            raise PlanError(f"{label} must be between -20 and +12 dB")
    return ZelloSettings(bridge_id, username, channel, issuer, endpoint, title,
                         value.bridge_node, float(value.zello_to_asl_gain_db),
                         float(value.asl_to_zello_gain_db))

def chan_usrp_present(root: Path, *, runner=None) -> bool:
    """Native: the module file on this host. Docker node: inside the Asterisk container."""
    import subprocess
    profile = provisioning_backend().load_profile() if root == Path("/") else None
    if profile is not None:
        run = runner or subprocess.run
        result = run(["/usr/bin/docker", "exec", profile.asterisk_container, "find", "/usr/lib",
                      "-maxdepth", "5", "-path", "*/asterisk/modules/chan_usrp.so"],
                     capture_output=True, text=True, timeout=30, check=False)
        return result.returncode == 0 and "chan_usrp.so" in result.stdout
    modules = list((root / "usr/lib").glob("asterisk/modules/chan_usrp.so"))
    modules += list((root / "usr/lib").glob("*/asterisk/modules/chan_usrp.so"))
    return bool(modules)

def stock_web_dir(root: Path) -> str:
    for logical in ("/var/www/html/allscan", "/srv/http/allscan"):
        if rooted(root, logical).is_dir():
            return logical
    if root == Path("/"):
        if provisioning_backend().load_profile() is not None:
            # Docker node: the stock web directory lives in the web container
            # and the isolated Zello install does not use it.
            return "/var/www/html/allscan"
        raise PlanError("stock AllScan web directory was not detected")
    logical = "/var/www/html/allscan"
    rooted(root, logical).mkdir(parents=True, exist_ok=True)
    return logical

def plan(root: Path, settings: ZelloSettings, *, require_compose: bool = True) -> dict[str, Any]:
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
    core = load("asr_setup_core_zello", "asr-bridge-setup-core.py")
    facts = core.ASL3Adapter(root).detect()
    if root == Path("/"):
        if not facts.systemd:
            raise PlanError("Zello setup requires systemd")
        if not facts.docker:
            raise PlanError("Zello setup requires Docker")
        if require_compose and not facts.docker_compose:
            raise PlanError("Zello setup requires Docker with the Compose plugin")
        if not chan_usrp_present(root):
            raise PlanError("Asterisk chan_usrp module is not installed")
    try:
        main_node = int(config["node"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PlanError("main AllStar node is missing") from exc
    matches = [b for b in config["bridges"] if isinstance(b, dict) and b.get("id") == settings.bridge_id]
    record_path = rooted(root, f"{STATE}/{settings.bridge_id}.json")
    if len(matches) > 1 or (matches and str(matches[0].get("mode", "")).lower() != "zello"):
        raise PlanError("bridge ID belongs to another or duplicate bridge")
    if matches:
        if not record_path.is_file() or record_path.is_symlink():
            raise PlanError("cannot change an unowned Zello bridge")
        try:
            node = int(matches[0]["node"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PlanError("existing Zello bridge node is invalid") from exc
    else:
        used = set(facts.node_numbers) | {main_node}
        for bridge in config["bridges"]:
            if isinstance(bridge, dict):
                try:
                    used.add(int(bridge.get("node")))
                except (TypeError, ValueError):
                    pass
        node = settings.bridge_node or core.allocate_node(used)
        if node in used:
            raise PlanError("requested private node is already in use")
    # Node 1999 belongs to the unified Net Bridge. Preserve an existing
    # Standard assignment for non-renumbering edits, but never create one.
    prior = matches[0] if matches else None
    is_net = False
    legacy_standard = (prior is not None and str(prior.get("node", "")) == "1999"
                       and prior.get("cardType", "standard") == "standard")
    if not is_net and (node == 1999 or settings.bridge_node == 1999) and not (legacy_standard and node == 1999):
        raise PlanError("node 1999 is reserved for the Unified Net Bridge; choose another Standard Bridge node")
    ports = port_block(settings.bridge_id)
    endpoint_guard = load("asr_bridge_endpoint_guard_zello", "asr-bridge-endpoint-collisions.py")
    try:
        endpoint_guard.check_candidate(root, config, settings.bridge_id, "zello", ports)
    except ValueError as exc:
        raise PlanError(str(exc)) from exc
    resources = {
        "root": ROOT,
        "compose": f"{ROOT}/compose.yml",
        "credentials": f"{ROOT}/secrets/zello.json",
        "privateKey": f"{ROOT}/secrets/zello.key",
        "runtime": f"{ROOT}/runtime",
        "stockWeb": stock_web_dir(root),
        "config": CONFIG,
        "rpt": RPT,
        "modules": MODULES,
    }
    m17 = load("asr_iax_port_zello", "asr-bridge-setup-m17.py")
    try:
        iax_port = m17.provisioning_iax_port(root)
    except (m17.InstallError, OSError, ValueError) as exc:
        raise PlanError(str(exc)) from exc
    result = {
        "iaxBindPort": iax_port,
        "schema": 1, "bridgeType": "zello", "settings": asdict(settings),
        "mainNode": main_node, "bridgeNode": node, "ports": ports,
        "resources": resources, "image": "allscan-reimagined/zello:managed",
        "hostState": {
            "configSha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
            "rptSha256": hashlib.sha256(rpt_path.read_bytes()).hexdigest(),
            "modulesSha256": hashlib.sha256(modules_path.read_bytes()).hexdigest(),
        },
    }
    result["digest"] = hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return result

def integration_files(root: Path, plan: dict[str, Any]) -> dict[str, tuple[bytes, int]]:
    config_path = safe_regular(root, CONFIG)
    rpt_path = safe_regular(root, RPT)
    modules_path = safe_regular(root, MODULES)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    settings, node, ports = plan["settings"], plan["bridgeNode"], plan["ports"]
    entry = {
        "id": settings["bridge_id"], "mode": "zello", "node": str(node),
        "title": settings["title"], "detailTitle": "Recent Talkers",
        "friendlyName": settings["title"], "clientSource": "auto",
        "clientUrl": "", "clientUsername": "", "cardType": "standard",
        "backendMode": "managed", "bridgePermission": "self_owned",
        # Fresh installs keep node 1010-style links across reboots, like other
        # standard bridges; a reinstall below preserves an explicit prior choice.
        "fixedBridgeRecovery": True, "allowTune": False,
        "instance": settings["bridge_id"], "setupPorts": ports,
        "zelloChannel": settings["channel"], "liveAudioVerified": False,
        "zelloToAslGainDb": settings["zello_to_asl_gain_db"],
        "aslToZelloGainDb": settings["asl_to_zello_gain_db"],
    }
    bridges = config.setdefault("bridges", [])
    matches = [i for i, item in enumerate(bridges)
               if isinstance(item, dict) and item.get("id") == settings["bridge_id"]]
    if len(matches) > 1:
        raise PlanError("duplicate bridge identity")
    if matches:
        previous = bridges[matches[0]]
        if (True and previous.get("cardType", "standard") == "standard"
                and str(previous.get("node", "")) == str(entry.get("node", ""))):
            for key in ("fixedBridgeRecovery", "manualDisconnect"):
                if isinstance(previous.get(key), bool):
                    entry[key] = previous[key]
        bridges[matches[0]] = entry
    else:
        bridges.append(entry)
    m17 = load("asr_setup_m17_zello", "asr-bridge-setup-m17.py")
    rpt = m17.insert_nodes_mapping(rpt_path.read_text(encoding="utf-8"), node, m17.checked_iax_port(root, plan["iaxBindPort"]))
    rpt = m17.upsert_node_section(rpt, settings["bridge_id"], node, ports["usrp_rx"], ports["usrp_tx"])
    rpt = rpt.replace(f"[{node}] ; M17 Bridge ({settings['bridge_id']})",
                      f"[{node}] ; Zello Bridge ({settings['bridge_id']})")
    modules = m17.ensure_usrp_module(modules_path.read_text(encoding="utf-8")).replace(
        "ASR M17 bridge", "ASR managed bridge")
    return {
        CONFIG: ((json.dumps(config, sort_keys=True, indent=2) + "\n").encode(),
                 config_path.stat().st_mode & 0o777),
        RPT: (rpt.encode(), rpt_path.stat().st_mode & 0o777),
        MODULES: (modules.encode(), modules_path.stat().st_mode & 0o777),
    }
