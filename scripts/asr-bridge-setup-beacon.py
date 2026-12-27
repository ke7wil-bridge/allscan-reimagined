#!/usr/bin/env python3
"""Read-only native ASL3 provisioning preview for the external Beacon runtime.

No vendor binary is bundled, no link credential is accepted by this planner,
and no services or files are changed. Activation is a separate transaction.
"""
from __future__ import annotations

import hashlib
import glob
import importlib.util
import json
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CONFIG = "/etc/allscan-reimagined/config.json"
RPT = "/etc/asterisk/rpt.conf"
IAX = "/etc/asterisk/iax.conf"
MODULES = "/etc/asterisk/modules.conf"
RUNTIME = "/usr/local/bin/beacon-link"
VENDOR_CONFIG = "/etc/beacon-link.conf"
UNIT = "/etc/systemd/system/beacon-link.service"
PORTS = {"usrp_rx": 34001, "usrp_tx": 32001}
BEGIN = "; >>> QSO One Beacon link (added by beacon-link; remove with: beacon-link remove)"
END = "; <<< QSO One Beacon link"


class PlanError(RuntimeError):
    pass


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise PlanError("required provisioning component unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def path(root: Path, logical: str, *, required: bool = False) -> Path:
    result = root / logical.lstrip("/")
    for parent in (result, *result.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise PlanError(f"unsafe symbolic link: {logical}")
    if (result.exists() and (not result.is_file() or result.stat().st_nlink != 1)
            or required and not result.is_file()):
        raise PlanError(f"missing or unsafe file: {logical}")
    return result


# Keep the vendor-selected transport while applying the approved keying tune.
STOCK_KEYING = "duplex = 0\nhangtime = 0\nalthangtime = 0\n"
TUNED_KEYING = ("duplex = 1\nhangtime = 600\nalthangtime = 600\n"
                "; #105: hang bridges sub-second gaps so chopped bridge audio is not Beacon chatter;\n"
                "; duplex=1 would add ID/courtesy tones toward Beacon, so blank them for this node\n"
                "idtime = 0\nidrecording =\nlinkunkeyct =\nunlinkedct =\nremotect =\n")


def block(node: int, port: int, ports: dict[str, int] | None = None, *, tuned: bool = True,
          telemdynamic: str = "0") -> str:
    ports = PORTS if ports is None else ports
    keying = TUNED_KEYING if tuned else STOCK_KEYING
    return f"""{BEGIN}
[{node}](node-main)
rxchannel = USRP/127.0.0.1:{ports['usrp_rx']}:{ports['usrp_tx']}
{keying}holdofftelem = 1
telemdefault = 0
telemdynamic = {telemdynamic}
linktolink = no
nounkeyct = 1
totime = 180000

[nodes](+)
{node} = radio@127.0.0.1:{port}/{node},NONE
{END}"""


# The Connect Announcements feature (#610) may rewrite a Beacon block's
# "telemdynamic = 0" to "no", which means the same thing (#867). Treat exactly
# that one spelling as the same block; any other difference is still refused.
TELEMDYNAMIC_SPELLINGS = ("0", "no")


def present_block(rpt: str, node: int, port: int, ports: dict[str, int] | None = None, *,
                  tuned: bool = True) -> str:
    for spelling in TELEMDYNAMIC_SPELLINGS:
        candidate = block(node, port, ports, tuned=tuned, telemdynamic=spelling)
        if candidate in rpt:
            return candidate
    return block(node, port, ports, tuned=tuned)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def expanded_config(root: Path, logical: str, fingerprints: dict[str, str],
                    stack: tuple[str, ...] = ()) -> str:
    """Inventory Asterisk includes without executing directives or editing them."""
    if logical in stack or len(stack) >= 12:
        raise PlanError("recursive Asterisk configuration include")
    source = path(root, logical, required=True)
    raw = source.read_bytes()
    if len(raw) > 2_000_000 or len(fingerprints) >= 256:
        raise PlanError("Asterisk configuration inventory exceeds safe bounds")
    fingerprints[logical] = hashlib.sha256(raw).hexdigest()
    lines = []
    base = root / "etc/asterisk"
    for line in raw.decode().splitlines():
        stripped = line.strip()
        if re.match(r"(?i)^#exec\b", stripped):
            raise PlanError("dynamic Asterisk config cannot be safely inventoried")
        if not re.match(r"(?i)^#(?:try)?include\b", stripped):
            lines.append(line)
            continue
        match = re.fullmatch(r'#(tryinclude|include)\s+(?:"([^"]+)"|([^\s;]+))\s*(?:;.*)?', stripped, re.I)
        if not match:
            raise PlanError("unsupported Asterisk include syntax")
        pattern = match[2] or match[3]
        relative = Path(pattern)
        if relative.is_absolute():
            try:
                relative = relative.relative_to("/etc/asterisk")
            except ValueError as exc:
                raise PlanError("Asterisk include outside configuration directory") from exc
        if ".." in relative.parts:
            raise PlanError("unsafe Asterisk include path")
        matches = sorted(glob.glob(str(base / relative)))
        if not matches and match[1].lower() == "include":
            raise PlanError("required Asterisk include missing")
        for included in matches:
            child = "/" + Path(included).relative_to(root).as_posix()
            lines.append(expanded_config(root, child, fingerprints, stack + (logical,)))
    return "\n".join(lines) + "\n"


def configured_iax_port(text: str) -> int:
    # Only the [general] bindport governs this loopback connection.
    section = ""
    ports = []
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip()
        match = re.fullmatch(r"\[([^]]+)\]", line)
        if match:
            section = match[1].lower()
        elif section == "general" and re.match(r"(?i)^bindport\s*=", line):
            ports.append(line.split("=", 1)[1].strip())
    if len(ports) > 1 or ports and not re.fullmatch(r"[0-9]{1,5}", ports[0]):
        raise PlanError("IAX bindport is ambiguous")
    port = int(ports[0]) if ports else 4569
    if not 1 <= port <= 65535:
        raise PlanError("IAX bindport is invalid")
    return port


QA_ENABLE = "/var/lib/allscan-reimagined/bridge-setup/beacon-vendor-qa.json"
FRESH_PENDING = "/var/lib/allscan-reimagined/bridge-setup/beacon-fresh-pending.json"


def fresh_pending_record(root: Path) -> dict | None:
    marker = path(root, FRESH_PENDING)
    if not marker.exists():
        return None
    info = marker.stat()
    if (info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 65536):
        raise PlanError("Unsafe Beacon lifecycle marker; administrator review required")
    try:
        record = json.loads(marker.read_text())
    except (OSError, ValueError):
        raise PlanError("Invalid Beacon lifecycle marker; administrator review required") from None
    if isinstance(record,dict) and record.get("operation")=="install":
        if (set(record)=={"schema","operation","state"} and record["schema"]==1
                and record["state"] in ("pending","vendor-installed","activation-pending")):
            return record
        if (set(record)=={"schema","operation","state","mainNode","bridgeNode","title",
                "configBefore","configAfter","ownerAfter","configMetadata","radioState"}
                and record["schema"]==2 and record["state"]=="transport-verified"):
            if (isinstance(record["mainNode"],str) and re.fullmatch(r"[0-9]{3,10}",record["mainNode"])
                    and type(record["bridgeNode"]) is int and 1001<=record["bridgeNode"]<=1998
                    and isinstance(record["title"],str) and 0<len(record["title"])<=80
                    and all(isinstance(record[k],str) and re.fullmatch(r"[a-f0-9]{64}",record[k])
                            for k in ("configBefore","configAfter","ownerAfter"))
                    and isinstance(record["configMetadata"],list) and len(record["configMetadata"])==3
                    and all(type(v) is int and v>=0 for v in record["configMetadata"])
                    and isinstance(record["radioState"],dict)
                    and all(isinstance(k,str) and k.startswith("/etc/asterisk/")
                            and isinstance(v,str) and re.fullmatch(r"[a-f0-9]{64}",v)
                            for k,v in record["radioState"].items())):
                return record
    raise PlanError("Invalid Beacon lifecycle marker; administrator review required")


def fresh_pending_state(root: Path) -> str | None:
    record=fresh_pending_record(root)
    return record["state"] if record else None


def qa_enabled(root: Path, main_node: str) -> bool:
    try:
        flag = path(root, QA_ENABLE, required=True)
        st = flag.stat()
        return (st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o600
                and st.st_size <= 1024
                and json.loads(flag.read_text()) == {"schema": 1, "node": main_node})
    except (OSError, ValueError, PlanError):
        return False


def vendor_transport(root: Path, node: int) -> dict[str, int]:
    """Read only the vendor-selected local transport, never its link key."""
    config = path(root, VENDOR_CONFIG, required=True)
    info = config.stat()
    if (root == Path("/") and info.st_uid != 0) or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 65536:
        raise PlanError("Beacon vendor configuration is not private")
    values: dict[str, list[str]] = {name: [] for name in ("private", "usrp-listen", "usrp-peer")}
    for raw in config.read_text().splitlines():
        name, separator, value = raw.partition("=")
        if separator and name in values:
            values[name].append(value.strip())
    if values["private"] != [str(node)]:
        raise PlanError("runtime private node differs; explicit migration required")
    ports = {}
    for name, key in (("usrp-listen", "usrp_rx"), ("usrp-peer", "usrp_tx")):
        if len(values[name]) != 1:
            raise PlanError("Beacon vendor transport is ambiguous")
        match = re.fullmatch(r"127\.0\.0\.1:([0-9]{1,5})", values[name][0])
        if not match or not 1 <= int(match[1]) <= 65535:
            raise PlanError("Beacon vendor transport is not a local USRP endpoint")
        ports[key] = int(match[1])
    if ports["usrp_rx"] == ports["usrp_tx"]:
        raise PlanError("Beacon vendor transport endpoints overlap")
    return ports


def receiver_owned(pid: str, sockets: str, port: int = PORTS["usrp_rx"]) -> bool:
    receive = [line for line in sockets.splitlines() if len(line.split()) >= 5
               and line.split()[0].startswith("udp") and line.split()[4].rsplit(":",1)[-1] == str(port)]
    return (len(receive) == 1 and receive[0].split()[4] == f"127.0.0.1:{port}"
            and re.findall(r"pid=(\d+)", receive[0]) == [pid])


def verify_existing_receivers(sockets: str, beacon_pid: str, asterisk_pid: str, ports: dict[str, int] | None = None) -> None:
    """A configured endpoint is not proof that the listening process owns it.

    Existing vendor adoption may have either receiver absent while disconnected.
    Any present receiver must be the single expected loopback socket of the
    matching verified service. Do not accept wildcard, foreign, ambiguous or
    unattributed sockets merely because a matching ASR card was synthesized.
    """
    ports = PORTS if ports is None else ports
    for port, pid in ((ports["usrp_rx"], beacon_pid), (ports["usrp_tx"], asterisk_pid)):
        rows = [line for line in sockets.splitlines() if len(line.split()) >= 5
                and line.split()[0].startswith("udp")
                and line.split()[4].rsplit(":", 1)[-1] == str(port)]
        if not rows:
            continue
        if (not pid.isdecimal() or int(pid) <= 1 or len(rows) != 1
                or rows[0].split()[4] != f"127.0.0.1:{port}"
                or re.findall(r"pid=(\d+)", rows[0]) != [pid]):
            raise PlanError(f"Beacon UDP endpoint {port} has unverified socket ownership; resolve before activation")


def verified_service_pid(service: str, executable: Path) -> str:
    pid = subprocess.run(["systemctl", "show", service, "-p", "MainPID", "--value"],
                         capture_output=True, text=True, timeout=5, check=True).stdout.strip()
    if not pid.isdecimal() or int(pid) <= 1:
        return ""
    try:
        if Path("/proc", pid, "exe").resolve(strict=True) == executable.resolve(strict=True):
            return pid
    except OSError:
        pass
    return ""


def check_live_receiver_ownership(*, existing: bool, ports: dict[str, int]) -> None:
    try:
        beacon_pid = verified_service_pid("beacon-link.service", Path(RUNTIME))
        asterisk_pid = verified_service_pid("asterisk.service", Path("/usr/sbin/asterisk")) if existing else ""
        sockets = subprocess.run(["ss", "-H", "-lntup"], capture_output=True,
                                 text=True, timeout=5, check=True).stdout
        verify_existing_receivers(sockets, beacon_pid, asterisk_pid, ports)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PlanError("Cannot verify Beacon receiver socket ownership; retry before activation") from exc


def wait_for_vendor_receiver(port: int = PORTS["usrp_rx"], *, probe=None, sleep=time.sleep, attempts=20) -> None:
    """Allow the official installer service to bind its socket before activation.
    No foreign receiver is accepted; timeout leaves installation resumable.
    """
    def observe():
        pid = subprocess.run(["systemctl","show","beacon-link.service","-p","MainPID","--value"],
                             capture_output=True,text=True,timeout=5,check=True).stdout.strip()
        if not pid.isdecimal() or int(pid) <= 1 or Path("/proc",pid,"exe").resolve() != Path(RUNTIME):
            return False
        sockets = subprocess.run(["ss","-H","-lntup"],capture_output=True,text=True,timeout=5,check=True).stdout
        return receiver_owned(pid, sockets, port)
    probe = probe or observe
    for attempt in range(attempts):
        try:
            if probe():
                return
        except (OSError, subprocess.SubprocessError):
            pass
        if attempt + 1 < attempts:
            sleep(0.5)
    raise PlanError("Beacon receiver socket ownership is not verified; wait for the runtime to become ready, then check setup again.")


def plan(root: Path, request: dict[str, Any]) -> dict[str, Any]:
    if set(request) - {"bridgeNode", "title"}:
        raise PlanError("unsupported Beacon preview fields")
    raw_node = request.get("bridgeNode", 1006)
    if type(raw_node) not in (str, int) or not re.fullmatch(r"[0-9]{4}", str(raw_node)):
        raise PlanError("invalid private node")
    node = int(raw_node)
    if not 1001 <= node <= 1998:
        raise PlanError("choose a private node 1001–1998; 1999 is reserved")
    core = load("beacon_setup_core", "asr-bridge-setup-core.py")
    if root == Path("/") and core.provisioning_backend().load_profile() is not None:
        raise PlanError("Beacon container provisioning is not qualified")
    files = {logical: path(root, logical, required=True) for logical in (CONFIG, RPT, IAX, MODULES)}
    config = json.loads(files[CONFIG].read_text())
    if not isinstance(config, dict) or not isinstance(config.get("bridges", []), list):
        raise PlanError("invalid ASR configuration")
    main = str(config.get("node", ""))
    if not re.fullmatch(r"[0-9]{3,10}", main) or main == str(node):
        raise PlanError("invalid or conflicting main node")
    rpt = files[RPT].read_text()
    fingerprints = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k,p in files.items()}
    expanded_rpt = expanded_config(root, RPT, fingerprints)
    if not re.search(rf"(?m)^\s*\[{re.escape(main)}\]", expanded_rpt):
        raise PlanError("main node not present in rpt.conf")
    if not re.search(r"(?m)^\s*\[node-main\]\s*\(!\)", expanded_rpt):
        raise PlanError("vendor node-main template unavailable; review host configuration")
    port = configured_iax_port(expanded_config(root, IAX, fingerprints))
    expanded_config(root, MODULES, fingerprints)
    runtime_paths = {logical: path(root, logical) for logical in (RUNTIME, VENDOR_CONFIG, UNIT)}
    installed = all(p.is_file() for p in runtime_paths.values())
    if any(p.exists() for p in runtime_paths.values()) and not installed:
        raise PlanError("partial vendor runtime; repair before provisioning")
    ports = vendor_transport(root, node) if installed else dict(PORTS)
    expected = present_block(rpt, node, port, ports)
    stock = present_block(rpt, node, port, ports, tuned=False)
    marker_count = rpt.count(BEGIN), rpt.count(END)
    existing = marker_count == (1, 1)
    if marker_count != (0, 0) and not existing:
        raise PlanError("ambiguous existing Beacon configuration")
    # The exact stock beacon-link block is adopted and upgraded to the tuned
    # keying on apply; anything else still requires explicit migration.
    keying_upgrade = existing and expected not in rpt and stock in rpt
    if keying_upgrade:
        expected = stock
    if existing and expected not in rpt:
        raise PlanError("existing Beacon block differs; explicit migration required")
    remainder = expanded_rpt.replace(expected, "", 1) if existing else expanded_rpt
    if re.search(rf"(?m)^\s*(?:\[{node}\]|{node}\s*=)", remainder):
        raise PlanError("private node already in use")
    cards = config.get("bridges", [])
    prior = [r for r in cards if isinstance(r, dict) and (r.get("id") == "beacon" or str(r.get("mode", "")).lower() == "beacon")]
    if len(prior) > 1 or prior and (prior[0].get("id") != "beacon" or prior[0].get("mode") != "beacon" or str(prior[0].get("node")) != str(node) or not existing):
        raise PlanError("existing Beacon card requires explicit migration")
    title = request.get("title", prior[0].get("title", "Beacon") if prior else "Beacon")
    if not isinstance(title, str) or not title.strip() or len(title) > 80 or any(ord(c) < 32 for c in title):
        raise PlanError("invalid Beacon title")
    if any(isinstance(r, dict) and str(r.get("node")) == str(node) and r not in prior for r in cards):
        raise PlanError("private node belongs to another ASR bridge")
    if existing and not installed:
        raise PlanError("existing Beacon block without complete runtime")
    guard = load("beacon_endpoint_guard", "asr-bridge-endpoint-collisions.py")
    # For adoption, identify the exact pre-existing vendor block as this card.
    # The shared guard will otherwise correctly treat it as a foreign endpoint.
    guard_config = dict(config, bridges=[r for r in cards if r not in prior])
    if existing:
        guard_config["bridges"].append({"id": "beacon", "mode": "beacon", "node": str(node), "setupPorts": ports})
    # The vendor installer starts its own UDP receiver before the Asterisk
    # apply step. Attribute that single socket to the running vendor service;
    # never exempt the unallocated Asterisk receiver or foreign sockets.
    activation_pending = False
    pending_state = fresh_pending_state(root) if root == Path("/") else None
    if root == Path("/") and installed and not existing and qa_enabled(root, main):
        activation_pending = pending_state == "vendor-installed"
        if activation_pending:
            wait_for_vendor_receiver(ports["usrp_rx"])
            guard_config["bridges"].append({"id":"beacon","mode":"beacon","node":str(node),"setupPorts":{"usrp_rx":ports["usrp_rx"]}})
    # Before the vendor stage the exact endpoints are not known. The official
    # installer chooses free ports; bind and collision-check its actual result
    # on the separate activation preview.
    if installed:
        guard.check_candidate(root, guard_config, "beacon", "beacon", ports)
    if root == Path("/") and (existing or activation_pending):
        check_live_receiver_ownership(existing=existing, ports=ports)
    # Inspect both configured RX/TX endpoints independently of the shared
    # guard's own-owner exemption.
    for line in remainder.splitlines():
        match = guard.USRP_CHANNEL.search(line.split(";", 1)[0])
        if installed and match and ({int(match[2]), int(match[3])} & set(ports.values())):
            raise PlanError("Beacon USRP endpoint already configured")
    renderer = load("beacon_preview_usrp_renderer", "asr-bridge-setup-m17.py")
    modules = files[MODULES].read_text()
    module_change = renderer.ensure_usrp_module(modules).replace("ASR M17 bridge", "ASR managed bridge") != modules
    result = {"schema": 1, "bridgeType": "beacon", "bridgeId": "beacon",
              "mainNode": main, "bridgeNode": node, "title": title.strip(),
              "iaxPort": port, "ports": ports, "runtimePresent": installed,
              "adoptExisting": existing, "keyingUpgrade": keying_upgrade,
              "asteriskRestartRequired": not existing or module_change or keying_upgrade,
              "hostState": fingerprints}
    if root == Path("/") and not installed:
        result["vendorStageOnly"] = qa_enabled(root, main)
        result["vendorStageBlocked"] = not result["vendorStageOnly"]
        if result["vendorStageOnly"]:
            if node != 1977:
                raise PlanError("Use the vendor default private node 1977 for fresh Beacon QA installation.")
            result["asteriskRestartRequired"] = False
    if activation_pending:
        result["vendorActivationPending"] = True
    if pending_state is not None and not activation_pending:
        result["recoveryReviewRequired"] = True
    result["digest"] = digest(result)
    return result


def integration_files(root: Path, preview: dict[str, Any]) -> dict[str, bytes]:
    """Render proposed ASR and Asterisk config only; never write or activate."""
    current = plan(root, {"bridgeNode": preview["bridgeNode"], "title": preview["title"]})
    if current["digest"] != preview.get("digest"):
        raise PlanError("preview is stale; preview again")
    config = json.loads(path(root, CONFIG, required=True).read_text())
    cards = config.setdefault("bridges", [])
    prior = next((r for r in cards if isinstance(r, dict) and r.get("id") == "beacon"), None)
    defaults = {
        "detailTitle": "Connected Clients", "friendlyName": "",
        "gainInDb": 0, "gainOutDb": 0, "clientUrl": "", "clientUsername": "",
        "abinfoPath": "", "dvswitchScript": "", "analogConfig": "",
        "ysfGatewayConfig": "", "mmdvmConfig": "", "ysfGatewayService": "",
        "mmdvmService": "", "analogBridgeService": "", "emulatorService": "",
        "ysfHostsPath": "", "ysfCustomReflectors": [], "commandTransport": "",
    }
    # Defaults normalize a fresh or deliberately detached card; prior metadata
    # wins so ordinary re-adoption never overwrites operator customization.
    card = {**defaults, **(prior or {}), "id": "beacon", "mode": "beacon",
            "node": str(current["bridgeNode"]), "title": current["title"],
            "cardType": "standard", "backendMode": "managed",
            "bridgePermission": "self_owned", "clientSource": "auto",
            "fixedBridgeRecovery": False, "allowTune": False,
            "setupPorts": dict(current["ports"])}
    if prior is None:
        cards.append(card)
    else:
        cards[cards.index(prior)] = card
    rpt = path(root, RPT, required=True).read_text()
    if not current["adoptExisting"]:
        rpt = rpt.rstrip() + "\n\n" + block(current["bridgeNode"], current["iaxPort"], current["ports"]) + "\n"
    elif current.get("keyingUpgrade"):
        stock = present_block(rpt, current["bridgeNode"], current["iaxPort"], current["ports"], tuned=False)
        if rpt.count(stock) != 1:
            raise PlanError("stock Beacon block changed; preview again")
        spelling = "no" if "telemdynamic = no" in stock else "0"
        rpt = rpt.replace(stock, block(current["bridgeNode"], current["iaxPort"], current["ports"],
                                       telemdynamic=spelling), 1)
    m17 = load("beacon_usrp_renderer", "asr-bridge-setup-m17.py")
    modules = path(root, MODULES, required=True).read_text()
    modules = m17.ensure_usrp_module(modules).replace("ASR M17 bridge", "ASR managed bridge")
    return {CONFIG: (json.dumps(config, sort_keys=True, indent=2) + "\n").encode(),
            RPT: rpt.encode(), MODULES: modules.encode()}
