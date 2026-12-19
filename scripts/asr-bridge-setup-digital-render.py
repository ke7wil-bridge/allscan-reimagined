#!/usr/bin/env python3
"""Render isolated bridge configuration from a verified pinned runtime stage.

Pure renderer: no file writes, subprocesses or host mutation. The transactional
installer owns safe creation, rollback and service management.
"""
from __future__ import annotations

import json
import importlib.util
import re
import shlex
import sys
from pathlib import Path
from typing import Any

class RenderError(RuntimeError):
    pass


def provisioning_backend():
    path = Path(__file__).resolve().parent / "asr-provisioning-backend.py"
    spec = importlib.util.spec_from_file_location("asr_backend_digital_render", path)
    if not spec or not spec.loader:
        raise RenderError("provisioning backend module is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def set_ini(text: str, section: str, values: dict[str, object]) -> str:
    """Replace unique upstream settings while preserving other upstream fields."""
    lines = text.splitlines()
    active = ""
    found: set[str] = set()
    wanted = {key.casefold(): key for key in values}
    result = []
    section_seen = False
    for line in lines:
        header = re.fullmatch(r"\s*\[([^]]+)\]\s*", line)
        if header:
            if active.casefold() == section.casefold():
                for key in values:
                    if key.casefold() not in found:
                        result.append(f"{key}={values[key]}")
                        found.add(key.casefold())
            active = header.group(1)
            section_seen |= active.casefold() == section.casefold()
        if active.casefold() == section.casefold():
            match = re.match(r"^\s*([^=;#\s]+)\s*=", line)
            if match and match.group(1).casefold() in wanted:
                key = match.group(1).casefold()
                if key in found:
                    continue
                line = f"{wanted[key]}={values[wanted[key]]}"
                found.add(key)
        result.append(line)
    if not section_seen:
        raise RenderError(f"upstream template lacks [{section}]")
    if active.casefold() == section.casefold():
        for key in values:
            if key.casefold() not in found:
                result.append(f"{key}={values[key]}")
    return "\n".join(result).rstrip() + "\n"


def template(stage: Path, name: str) -> str:
    path = stage / name
    if path.is_symlink() or not path.is_file():
        raise RenderError(f"verified runtime lacks {name}")
    return path.read_text(encoding="utf-8")


def dstar_gateway_root(plan: dict[str, Any]) -> str:
    return f"/opt/DStarGateway_{plan['settings']['bridge_id']}"


def dstar_gateway_cfg(plan: dict[str, Any], remote_password: str) -> str:
    """DStarGateway settings for one private repeater module.

    ircDDB, APRS, the XLX host download and the D-Plus dongle server stay off:
    the bridge links only to the reflector the operator entered, from a
    private host file, and never shares the node's position or callsign
    beyond that reflector.
    """
    settings, ports = plan["settings"], plan["ports"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", remote_password or ""):
        raise RenderError("a generated remote-control password is required")
    root = dstar_gateway_root(plan)
    callsign = settings["callsign"]
    reflector = f"{settings['reflector_name']} {settings['reflector_module']}"
    dplus = settings["reflector_name"].startswith("REF")
    return f"""# Managed by AllScan Reimagined for bridge {settings['bridge_id']}.
[Gateway]
type=hotspot
callsign={callsign}
address=0.0.0.0
hbAddress=127.0.0.1
hbPort={ports['gateway_rx']}
language=english_us

[ircddb_1]
enabled=false

[ircddb_2]
enabled=false

[ircddb_3]
enabled=false

[ircddb_4]
enabled=false

[Repeater_1]
enabled=true
band={settings['dstar_module']}
callsign={callsign}
address=127.0.0.1
port={ports['gateway_tx']}
type=hb
reflector={reflector}
reflectorAtStartup=true
reflectorReconnect=fixed

[Repeater_2]
enabled=false

[Repeater_3]
enabled=false

[Repeater_4]
enabled=false

[APRS]
enabled=false

[Log]
path=/var/log/mmdvm/DStarGateway_{settings['bridge_id']}/
fileRoot=DStarGateway_{settings['bridge_id']}
fileRotate=false
fileLevel=info
displayLevel=warning

[Paths]
data={root}/data/

[DExtra]
enabled=true
maxDongles=1

[DPlus]
enabled={'true' if dplus else 'false'}
maxDongles=1
login={callsign}

[DCS]
enabled=true

[XLX]
enabled=false

[DRats]
enabled=false

[Remote]
enabled=true
port={ports['remote']}
password={remote_password}

[AccessControl]
whiteList=
blackList=
restrictList=

[Daemon]
daemon=false
"""


def gateway_ini(plan: dict[str, Any], stage: Path,
                mqtt_user: str = "", mqtt_password: str = "") -> str:
    mode = plan["bridgeType"]
    if mode == "dstar":
        return dstar_gateway_cfg(plan, mqtt_password)
    settings, ports = plan["settings"], plan["ports"]
    name = {"p25": "P25Gateway", "nxdn": "NXDNGateway", "ysf": "YSFGateway"}[mode]
    content = template(stage, f"{name}.ini")
    general = {"Callsign": settings["callsign"], "RptAddress": "127.0.0.1",
               "RptPort": ports["gateway_tx"], "LocalPort": ports["gateway_rx"],
               "Daemon": 0}
    if mode == "ysf":
        general.update({"Id": settings["digital_id"], "LocalAddress": "127.0.0.1", "Suffix": "ASR"})
    content = set_ini(content, "General", general)
    content = set_ini(content, "Log", {
        # YSFGateway records the reflector's CONNECT Reply at level 1. The
        # control path tails this file to verify the requested link, so YSF
        # must retain that level in its file log.
        "DisplayLevel": 1, "FileLevel": 1 if mode == "ysf" else 2,
        "FilePath": "/var/log/mmdvm",
        "FileRoot": f"{name}_{settings['bridge_id']}",
    })
    content = set_ini(content, "Remote Commands", {"Enable": 1, "Port": ports["remote"]})
    if mode == "p25":
        # Voice prompts are not part of the headless ASR bridge audio path.
        content = set_ini(content, "Voice", {"Enabled": 0})
    if mode in {"p25", "nxdn"}:
        if not mqtt_user or not mqtt_password or any(c in mqtt_user + mqtt_password for c in "\r\n\0"):
            raise RenderError("authenticated gateway MQTT settings are required")
        mqtt = {
            "Address": "127.0.0.1", "Port": ports["mqtt"], "Auth": 1,
            "Username": mqtt_user, "Password": mqtt_password,
            "Name": f"{mode}_{settings['bridge_id']}",
        }
        if mode == "p25":
            mqtt["Enabled"] = 1
        content = set_ini(content, "MQTT", mqtt)
        network = {
            "Port": ports["network"],
            "HostsFile1": f"/opt/{name}_{settings['bridge_id']}/{name}Hosts.json",
            "HostsFile2": f"/opt/{name}_{settings['bridge_id']}/private-hosts.txt",
            "ReloadTime": 60,
        }
        if mode == "p25":
            if settings.get("bridge_role") == "net":
                # Net Bridge destinations are explicit operator sessions and
                # must remain disconnected across startup/recovery.
                network.update({"Startup": 0, "Static": 0, "RFHangTime": 0})
            else:
                # Startup selects the fixed reflector after a restart without
                # making it static, so manual Disconnect remains authoritative.
                network.update({
                    "Startup": settings["destination"], "Static": "", "RFHangTime": 0,
                })
        else:
            network["Static"] = (0 if settings.get("bridge_role") == "net"
                                 else settings["destination"])
        content = set_ini(content, "Network", network)
    else:
        startup = (
            "" if settings.get("bridge_role") == "net"
            else str(settings.get("reflector_name") or f"{settings['callsign']}-ASR")
        )
        content = set_ini(content, "Network", {
            "Startup": startup, "InactivityTimeout": 0,
        })
        content = set_ini(content, "YSF Network", {
            "Enable": 1, "Port": ports["network"],
            "Hosts": f"/var/lib/mmdvm/ASR-{settings['bridge_id']}-YSFHosts.txt",
        })
        content = set_ini(content, "FCS Network", {"Enable": 0})
    return content


def analog_ini(plan: dict[str, Any]) -> str:
    mode, settings, ports = plan["bridgeType"], plan["settings"], plan["ports"]
    codec = {"p25": "P25", "nxdn": "NXDN", "ysf": "YSFN", "dstar": "DSTAR"}[mode]
    emulator = mode not in {"p25", "dstar"}
    # D-Star: the USB stick, served by the ASR AMBE relay on the emulator port.
    # "serial=false" means "talk to an AMBEServer over UDP", not "no stick".
    # Preserve the historic unity-gain behavior unless explicitly configured.
    digital_to_asl = 10 ** (settings.get("digital_to_asl_gain_db", 0.0) / 20)
    asl_to_digital = 10 ** (settings.get("asl_to_digital_gain_db", 0.0) / 20)
    return f"""[GENERAL]
logLevel=2
exportMetadata=true
decoderFallBack=true
useEmulator={'true' if emulator else 'false'}
emulatorAddress=127.0.0.1:{ports['emulator']}
pcmPort=0

[AMBE_AUDIO]
address=127.0.0.1
txPort={ports['analog_tx']}
rxPort={ports['analog_rx']}
ambeMode={codec}
minTxTimeMS=2500
gatewayDmrId={settings['digital_id'] or 1}
repeaterID={(settings['digital_id'] or 1) * 100 + 1}
txTg={settings['destination'] or 9}
txTs=2
colorCode=0

[USRP]
address=127.0.0.1
txPort={ports['usrp_tx']}
rxPort={ports['usrp_rx']}
usrpAudio=AUDIO_USE_GAIN
usrpGain={digital_to_asl:.4f}\ntlvAudio=AUDIO_USE_GAIN\ntlvGain={asl_to_digital:.4f}

[DV3000]
address=127.0.0.1
rxPort={ports['emulator']}
{"serial=false" + chr(10) if mode == "dstar" else ""}"""


def mmdvm_ini(plan: dict[str, Any], stage: Path) -> str:
    mode, settings, ports = plan["bridgeType"], plan["settings"], plan["ports"]
    text = template(stage, "MMDVM_Bridge.ini.template")
    # MMDVM_Bridge puts [General] Callsign in the D-Star header MYCALL field.
    text = set_ini(text, "General", {"Callsign": settings["callsign"], "Id": settings["digital_id"] or 1})
    text = set_ini(text, "DMR Id Lookup", {
        "File": f"/opt/MMDVM_Bridge_{settings['bridge_id']}/DMRIds.dat",
    })
    text = set_ini(text, "Log", {
        "DisplayLevel": 1, "FileLevel": 2, "FilePath": "/var/log/mmdvm",
        "FileRoot": f"MMDVM_Bridge_{settings['bridge_id']}",
    })
    enabled = {"p25": "P25", "nxdn": "NXDN", "ysf": "System Fusion", "dstar": "D-Star"}[mode]
    for section in ("D-Star", "DMR", "System Fusion", "P25", "NXDN"):
        text = set_ini(text, section, {"Enable": 1 if section == enabled else 0})
    network = {"p25": "P25 Network", "nxdn": "NXDN Network", "ysf": "System Fusion Network",
               "dstar": "D-Star Network"}[mode]
    for section in ("D-Star Network", "DMR Network", "System Fusion Network", "P25 Network", "NXDN Network"):
        text = set_ini(text, section, {"Enable": 1 if section == network else 0})
    text = set_ini(text, network, {
        "GatewayAddress": "127.0.0.1", "GatewayPort": ports["gateway_rx"],
        "LocalPort": ports["gateway_tx"],
    })
    if mode == "nxdn":
        text = set_ini(text, "NXDN", {"Id": settings["nxdn_id"]})
    if mode == "dstar":
        text = set_ini(text, "D-Star", {"Module": settings["dstar_module"]})
    return text


def dvswitch_ini(plan: dict[str, Any], stage: Path) -> str:
    mode, settings, ports = plan["bridgeType"], plan["settings"], plan["ports"]
    text = template(stage, "DVSwitch.ini.template")
    section = {"p25": "P25", "nxdn": "NXDN", "ysf": "YSF", "dstar": "DSTAR"}[mode]
    values = {
        "address": "127.0.0.1", "txPort": ports["analog_rx"],
        "rxPort": ports["analog_tx"], "RemotePort": ports["remote"],
    }
    if mode == "nxdn":
        # Analog_Bridge presents the local DMR identity in its TLV metadata.
        # When the DMR-to-NXDN database cannot translate it, md380-emu must
        # use the configured NXDN identity instead of the upstream sample ID.
        values["nxdnFallbackID"] = settings["nxdn_id"]
    return set_ini(text, section, values)


def hosts_files(plan: dict[str, Any]) -> dict[str, str]:
    mode, settings = plan["bridgeType"], plan["settings"]
    if mode == "dstar":
        # One private host file per protocol, holding only the chosen
        # reflector; DStarGateway reads them from the instance data folder.
        name, host = settings["reflector_name"], settings["reflector_host"]
        files = {"DExtra_Hosts.txt": "", "DCS_Hosts.txt": "", "DPlus_Hosts.txt": "",
                 "Gateway_Hosts.txt": ""}
        family = {"XRF": "DExtra_Hosts.txt", "REF": "DPlus_Hosts.txt",
                  "DCS": "DCS_Hosts.txt", "XLX": "DCS_Hosts.txt"}[name[:3]]
        files[family] = f"{name}\t{host}\n"
        root = dstar_gateway_root(plan)
        return {f"{root}/data/{file}": f"# ASR managed\n{text}" for file, text in files.items()}
    gateway = {"p25": "P25Gateway", "nxdn": "NXDNGateway", "ysf": "YSFGateway"}[mode]
    if mode == "ysf":
        host = settings["reflector_host"]
        reflector_name = str(
            settings.get("reflector_name") or f"US-{settings['callsign']}-YSF"
        ).upper()
        return {f"/var/lib/mmdvm/ASR-{settings['bridge_id']}-YSFHosts.txt":
                f"{settings['destination']:05d};{reflector_name};ASR Bridge;{host};{settings['reflector_port']};000;\n"}
    row = {"designator": settings["destination"],
           "ipv4": settings["reflector_host"], "ipv6": None,
           "port": settings["reflector_port"]}
    root = f"/opt/{gateway}_{settings['bridge_id']}"
    return {f"{root}/{gateway}Hosts.json": json.dumps({"reflectors": [row]}, indent=2) + "\n",
            f"{root}/private-hosts.txt": "# ASR private overrides\n"}


def service_units(plan: dict[str, Any]) -> dict[str, str]:
    """Render isolated, restart-persistent units for one managed instance."""
    mode, identity, ports = plan["bridgeType"], plan["settings"]["bridge_id"], plan["ports"]
    gateway = {"p25": "P25Gateway", "nxdn": "NXDNGateway", "ysf": "YSFGateway",
               "dstar": "DStarGateway"}[mode]
    root = {
        "gateway": f"/opt/{gateway}_{identity}",
        "mmdvm": f"/opt/MMDVM_Bridge_{identity}",
        "analog": f"/opt/Analog_Bridge_{identity}",
        "emulator": f"/opt/md380-emu_{identity}",
    }
    names = plan["services"]
    gateway_after = "network-online.target"
    if mode in {"p25", "nxdn"}:
        gateway_after += f" {names[-1]}"
    common = """Restart=on-failure
RestartSec=2
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/log/mmdvm /var/log/allscan-reimagined
"""
    backend = provisioning_backend()
    containerized = backend.load_profile() is not None
    def unit(description: str, after: str, cwd: str, command: str,
             account: str = "", extra: str = "", container_root: bool = False) -> str:
        # Docker: every unit enters the Asterisk container's network
        # namespace and normally drops to the bridge account. container_root
        # keeps root, as on a native install, for the one unit that needs it.
        if containerized and not account and not container_root:
            account = "asr-bridge"
        identity_lines = f"User={account}\nGroup={account}\n" if account and not containerized else ""
        command = backend.systemd_exec(shlex.split(command), account if containerized else "")
        return (f"[Unit]\nDescription={description}\nAfter={after}\n\n"
                f"[Service]\nType=simple\n{identity_lines}WorkingDirectory={cwd}\n"
                f"ExecStart={command}\n{common}{extra}\n"
                "[Install]\nWantedBy=multi-user.target\n")
    if mode == "dstar":
        settings = plan["settings"]
        status = f"/run/asr-ambe-{identity}/status.json"
        log_directory = f"/var/log/mmdvm/DStarGateway_{identity}"
        # Docker: DStarGateway runs as the bridge account, so it must own its
        # log folder. Native installs run it as root, like before.
        make_log_directory = (
            f"/usr/bin/install -d -o asr-bridge -g asr-bridge -m 0755 {log_directory}"
            if containerized else f"/bin/mkdir -p {log_directory}")
        relay = (f"/usr/bin/python3 {root['gateway']}/asr-ambe-usb-server.py"
                 f" --device {settings['ambe_device']} --speed {settings['ambe_speed']}"
                 f" --port {ports['emulator']} --status {status}")
        return {
            f"/etc/systemd/system/{names[0]}": unit(
                f"ASR D-Star gateway ({identity})", gateway_after,
                root["gateway"], f"{root['gateway']}/dstargateway {root['gateway']}/dstargateway.cfg",
                # Links.log and Headers.log feed the dashboard card.
                extra=f"ExecStartPre={make_log_directory}\n"),
            f"/etc/systemd/system/{names[1]}": unit(
                f"ASR MMDVM bridge ({identity})", names[0],
                root["mmdvm"], f"{root['mmdvm']}/MMDVM_Bridge {root['mmdvm']}/MMDVM_Bridge.ini"),
            f"/etc/systemd/system/{names[2]}": unit(
                f"ASR Analog Bridge ({identity})", f"{names[1]} {names[3]}",
                root["analog"], f"{root['analog']}/Analog_Bridge {root['analog']}/Analog_Bridge.ini"),
            # The stick relay keeps running when the stick is unplugged and
            # reports that in its status file for the dashboard. It stays root
            # on Docker too: it opens the host's serial device and writes the
            # root-owned status folder; DevicePolicy limits it to the stick.
            f"/etc/systemd/system/{names[3]}": unit(
                f"ASR USB AMBE stick server ({identity})", "network.target",
                root["gateway"], relay,
                extra=(f"RuntimeDirectory=asr-ambe-{identity}\nRuntimeDirectoryMode=0755\n"
                       "DeviceAllow=char-ttyUSB rw\nDeviceAllow=char-ttyACM rw\n"
                       "DevicePolicy=closed\n"),
                container_root=True),
        }
    result = {
        f"/etc/systemd/system/{names[0]}": unit(
            f"ASR {mode.upper()} gateway ({identity})", gateway_after,
            root["gateway"], f"{root['gateway']}/{gateway} {root['gateway']}/{gateway}.ini"),
        f"/etc/systemd/system/{names[1]}": unit(
            f"ASR MMDVM bridge ({identity})", names[0],
            root["mmdvm"], f"{root['mmdvm']}/MMDVM_Bridge {root['mmdvm']}/MMDVM_Bridge.ini"),
        f"/etc/systemd/system/{names[2]}": unit(
            f"ASR Analog Bridge ({identity})", names[1] + (f" {names[3]}" if mode != "p25" else ""),
            root["analog"], f"{root['analog']}/Analog_Bridge {root['analog']}/Analog_Bridge.ini"),
    }
    if mode != "p25":
        result[f"/etc/systemd/system/{names[3]}"] = unit(
            f"ASR {mode.upper()} software vocoder ({identity})", "network.target",
            root["emulator"], f"{root['emulator']}/qemu-arm-static {root['emulator']}/md380-emu -S {ports['emulator']}")
    if mode in {"p25", "nxdn"}:
        result[f"/etc/systemd/system/{names[-1]}"] = unit(
            f"ASR private MQTT broker ({identity})", "network.target",
            "/var/lib/mosquitto", f"/usr/sbin/mosquitto -c /etc/mosquitto/asr-{identity}.conf",
            "mosquitto")
    return result
