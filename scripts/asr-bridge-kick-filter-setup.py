#!/usr/bin/env python3
"""Install the bridge-path Kick/Ban filter on YSF, P25, NXDN and D-Star bridges (#708).

Places asr-bridge-kick-filter.py on the loopback link between a bridge's
gateway and its MMDVM_Bridge by moving only the two "send to" ports in
ASR's own gateway and MMDVM_Bridge configuration. The reflector is never
touched. Idempotent: run it after every install, update or reapply.

  asr-bridge-kick-filter-setup.py enable <bridge-id> [--no-restart]
  asr-bridge-kick-filter-setup.py enable-all [--no-restart]
  asr-bridge-kick-filter-setup.py disable <bridge-id>
  asr-bridge-kick-filter-setup.py status
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import zlib

HERE = Path(__file__).resolve().parent
LIBEXEC = Path("/usr/local/libexec/allscan-reimagined")
FILTER = LIBEXEC / "asr-bridge-kick-filter.py"
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
GATEWAYS = {"ysf": "ysfgateway", "p25": "p25gateway", "nxdn": "nxdngateway", "dstar": "dstargateway"}
MMDVM_SECTION = {"ysf": "System Fusion Network", "p25": "P25 Network", "nxdn": "NXDN Network",
                 "dstar": "D-Star Network"}
# Where each gateway keeps "send to MMDVM_Bridge" and "listen for MMDVM_Bridge".
GATEWAY_KEYS = {mode: (("General", "RptPort"), ("General", "LocalPort")) for mode in ("ysf", "p25", "nxdn")}
GATEWAY_KEYS["dstar"] = (("Repeater_1", "port"), ("Gateway", "hbPort"))
FALLBACK_RANGE = range(47000, 47990, 2)


class SetupError(RuntimeError):
    pass


class Host:
    """Filesystem and systemd access, rooted so the self-test can fake a host."""

    def __init__(self, root: Path = Path("/"), systemctl=None, used_ports=None, backend=None) -> None:
        self.root = root
        self.systemctl = systemctl or (lambda *args: subprocess.run(
            ["systemctl", *args], check=False, capture_output=True, text=True, timeout=60).returncode)
        self._used_ports = used_ports
        self._backend = backend

    def path(self, logical: str) -> Path:
        return self.root / logical.lstrip("/")

    def backend(self):
        if self._backend is None:
            self._backend = load("asr_kick_backend", "asr-provisioning-backend.py")
        return self._backend

    def used_ports(self) -> set[int]:
        if self._used_ports is not None:
            return set(self._used_ports)
        digital = load("asr_kick_digital", "asr-bridge-setup-digital.py")
        return digital.udp_ports_in_use(self.root)

    def config_path(self) -> Path:
        profile = self.backend().load_profile() if self.root == Path("/") else None
        if profile is not None:
            return Path(profile.asr_config) / "config.json"
        return self.path("/etc/allscan-reimagined/config.json")

    def exec_line(self, command: list[str]) -> str:
        return self.backend().systemd_exec(command)

    def containerized(self) -> bool:
        return self.root == Path("/") and self.backend().load_profile() is not None


def load(name: str, filename: str):
    for directory in (HERE, LIBEXEC):
        path = directory / filename
        if path.is_file():
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            # Dataclasses in the provisioning backend look themselves up here.
            sys.modules[name] = module
            spec.loader.exec_module(module)
            return module
    raise SetupError(f"required ASR helper is missing: {filename}")


def atomic(path: Path, text: str, mode: int = 0o644) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".asr-kick-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        if path.exists():
            info = path.stat()
            if os.geteuid() == 0:
                os.chown(temporary, info.st_uid, info.st_gid)
            os.chmod(temporary, info.st_mode & 0o7777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def ini_get(text: str, section: str, key: str) -> str:
    current = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1]
        elif current == section and not stripped.startswith(("#", ";")) and "=" in stripped:
            name, value = stripped.split("=", 1)
            if name.strip() == key:
                return value.split("#", 1)[0].strip()
    return ""


def ini_set(text: str, section: str, key: str, value: str) -> str:
    """Change one active key in one section, keeping comments and layout."""
    lines, current, done = text.splitlines(keepends=True), "", False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1]
        elif (current == section and not done and not stripped.startswith(("#", ";"))
              and "=" in stripped and stripped.split("=", 1)[0].strip() == key):
            ending = "\n" if line.endswith("\n") else ""
            lines[index] = f"{key}={value}{ending}"
            done = True
    if not done:
        raise SetupError(f"{key} is missing from [{section}]")
    return "".join(lines)


def port(text: str, section: str, key: str) -> int:
    raw = ini_get(text, section, key)
    if not raw.isdigit() or not 1 <= int(raw) <= 65535:
        raise SetupError(f"[{section}] {key} is not a UDP port")
    return int(raw)


def unit_names(bridge_id: str, mode: str) -> tuple[str, str, str]:
    return (f"{GATEWAYS[mode]}-{bridge_id}.service", f"mmdvm-bridge-{bridge_id}.service",
            f"asr-kick-filter-{bridge_id}.service")


def ini_from_unit(host: Host, unit: str) -> Path:
    path = host.path(f"/etc/systemd/system/{unit}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SetupError(f"{unit} is not installed") from exc
    for line in text.splitlines():
        if line.startswith("ExecStart="):
            for token in reversed(shlex.split(line.split("=", 1)[1])):
                if token.endswith((".ini", ".cfg")):
                    return host.path(token)
    raise SetupError(f"{unit} names no configuration file")


def state_path(host: Host, bridge_id: str) -> Path:
    return host.path(f"/var/lib/allscan-reimagined/kick-filter/{bridge_id}.json")


def configured_ports(host: Host) -> set[int]:
    """Ports named in any bridge's own files, bound now or not (idle Net backends)."""
    found: set[int] = set()
    patterns = ("opt/*Gateway_*/*.ini", "opt/*Gateway_*/*.cfg", "opt/MMDVM_Bridge_*/*.ini",
                "opt/Analog_Bridge_*/*.ini", "opt/allscan-reimagined-bridges/*/*/*.ini",
                "var/lib/allscan-reimagined/kick-filter/*.json")
    for pattern in patterns:
        for path in host.root.glob(pattern):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")[:262144]
            except OSError:
                continue
            found.update(int(value) for value in re.findall(r"(?im)port\"?\s*[=:]\s*(\d{4,5})\b", text)
                         if 1024 <= int(value) <= 65535)
    return found


def choose_ports(host: Host, bridge_id: str, taken: set[int]) -> tuple[int, int]:
    used = host.used_ports() | taken | configured_ports(host)
    # New installs own 16 ports from this base and use the first 12.
    base = 23000 + (zlib.crc32(bridge_id.encode()) & 0xffffffff) % 1800 * 16
    for pair in ((base + 12, base + 13), (base + 14, base + 15), *((p, p + 1) for p in FALLBACK_RANGE)):
        if not set(pair) & used:
            return pair
    raise SetupError("no free UDP ports for the Kick/Ban filter")


def filter_unit(host: Host, bridge_id: str, mode: str, ports: dict[str, int]) -> str:
    gateway_unit = unit_names(bridge_id, mode)[0]
    command = ["/usr/bin/python3", "-I", str(FILTER), "--bridge", bridge_id, "--mode", mode,
               "--gateway-port", str(ports["gatewayPort"]), "--mmdvm-port", str(ports["mmdvmPort"]),
               "--gateway-local", str(ports["gatewayLocal"]), "--mmdvm-local", str(ports["mmdvmLocal"])]
    # Docker: enter the Asterisk container's network namespace like the
    # gateway does; that needs its capability, so only native drops them all.
    hardening = "" if host.containerized() else "CapabilityBoundingSet=\nRestrictAddressFamilies=AF_INET AF_UNIX\n"
    return (f"# ASR-KICK-FILTER: {bridge_id}\n[Unit]\nDescription=ASR Kick/Ban filter ({bridge_id})\n"
            f"After=network-online.target\nPartOf={gateway_unit}\n\n"
            f"[Service]\nType=simple\nExecStart={host.exec_line(command)}\n"
            "Restart=always\nRestartSec=1\nNoNewPrivileges=true\nPrivateTmp=true\n"
            "ProtectHome=true\nProtectSystem=strict\n"
            f"RuntimeDirectory=asr-standalone-admin/{bridge_id}\nRuntimeDirectoryMode=0755\n"
            "RuntimeDirectoryPreserve=yes\n"
            f"StateDirectory=asr-kick-filter/{bridge_id}\nStateDirectoryMode=0700\n"
            f"{hardening}\n[Install]\nWantedBy=multi-user.target\n")


def dropin(filter_name: str) -> str:
    return (f"# ASR-KICK-FILTER\n[Unit]\nWants={filter_name}\nAfter={filter_name}\n")


RELAY_MODES = ("ysf", "p25", "nxdn", "m17")


def relay_unit_name(bridge_id: str) -> str:
    return f"asr-reflector-relay-{bridge_id}.service"


def relay_settings(bridge: dict) -> dict | None:
    """The bridge's reflector relay ports, when its owner runs the reflector here.

    ``reflectorRelay`` names the reflector's public port (radios keep using it)
    and the inside port the reflector was moved to. Both must be plain ports.
    """
    raw = bridge.get("reflectorRelay")
    if not isinstance(raw, dict):
        return None
    public, inside = raw.get("publicPort"), raw.get("reflectorPort")
    if (type(public) is not int or type(inside) is not int or public == inside
            or not all(1 <= value <= 65535 for value in (public, inside))):
        raise SetupError(f"{bridge.get('id')}: reflectorRelay needs two different UDP ports")
    return {"publicPort": public, "reflectorPort": inside}


def bridges(host: Host) -> list[dict]:
    try:
        config = json.loads(host.config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetupError("ASR configuration is unreadable") from exc
    found = []
    for bridge in config.get("bridges", []) if isinstance(config, dict) else []:
        mode = str(bridge.get("mode", "")).lower() if isinstance(bridge, dict) else ""
        # Net cards change destination through their own control path and
        # are not kicked through the helper, so only standard cards are filtered.
        card = str(bridge.get("cardType", "standard") or "standard") if isinstance(bridge, dict) else ""
        if (mode in GATEWAYS or mode in RELAY_MODES) and card == "standard" and ID_RE.fullmatch(str(bridge.get("id", ""))):
            item = {"id": str(bridge["id"]), "mode": mode}
            if mode in RELAY_MODES:
                try:
                    item["relay"] = relay_settings(bridge)
                except SetupError as exc:
                    item["relayError"] = str(exc)
            found.append(item)
    return found


def relay_unit(host: Host, bridge_id: str, mode: str, relay: dict) -> str:
    command = ["/usr/bin/python3", "-I", str(FILTER), "--bridge", bridge_id, "--mode", mode, "--relay",
               "--public-port", str(relay["publicPort"]), "--reflector-port", str(relay["reflectorPort"])]
    hardening = "" if host.containerized() else "CapabilityBoundingSet=CAP_NET_BIND_SERVICE\nRestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX\n"
    return (f"# ASR-REFLECTOR-RELAY: {bridge_id}\n[Unit]\nDescription=ASR reflector relay ({bridge_id})\n"
            "After=network-online.target\n\n"
            f"[Service]\nType=simple\nExecStart={host.exec_line(command)}\n"
            "Restart=always\nRestartSec=2\nNoNewPrivileges=true\nPrivateTmp=true\n"
            "ProtectHome=true\nProtectSystem=strict\n"
            f"RuntimeDirectory=asr-standalone-admin/{bridge_id}\nRuntimeDirectoryMode=0755\n"
            "RuntimeDirectoryPreserve=yes\n"
            f"StateDirectory=asr-kick-filter/{bridge_id}\nStateDirectoryMode=0700\n"
            f"{hardening}\n[Install]\nWantedBy=multi-user.target\n")


def enable_relay(host: Host, bridge_id: str, mode: str, relay: dict, restart: bool = True) -> dict:
    """Put the relay on the reflector's public port; the reflector must already be inside."""
    if not ID_RE.fullmatch(bridge_id) or mode not in RELAY_MODES:
        raise SetupError("invalid bridge")
    name = relay_unit_name(bridge_id)
    unit_path = host.path(f"/etc/systemd/system/{name}")
    text = relay_unit(host, bridge_id, mode, relay)
    changed = not unit_path.is_file() or unit_path.read_text(encoding="utf-8") != text
    running = host.systemctl("is-active", "--quiet", name) == 0
    used = host.used_ports()
    if relay["reflectorPort"] not in used:
        raise SetupError(f"no reflector is listening on port {relay['reflectorPort']}; move it there first")
    if not running and relay["publicPort"] in used:
        raise SetupError(f"port {relay['publicPort']} is still in use; move the reflector off it first")
    # The relay owns this bridge's Kick/Ban now, so the gateway filter goes.
    filtered = mode in GATEWAYS and state_path(host, bridge_id).is_file()
    if filtered:
        disable(host, bridge_id)
    if changed:
        atomic(unit_path, text)
        host.systemctl("daemon-reload")
    host.systemctl("enable", name)
    if changed and restart or not running:
        host.systemctl("restart", name)
    if mode == "m17" and changed:
        # The M17 connector stops publishing its own Kick/Ban once a relay exists.
        unit = f"allscan-reimagined-m17-bridge@{bridge_id}.service"
        if host.systemctl("is-active", "--quiet", unit) == 0:
            host.systemctl("try-restart", unit)
    return {"bridgeId": bridge_id, "mode": mode, "relay": relay, "changed": changed or filtered}


def disable_relay(host: Host, bridge_id: str) -> dict:
    name = relay_unit_name(bridge_id)
    unit_path = host.path(f"/etc/systemd/system/{name}")
    if not unit_path.is_file():
        return {"bridgeId": bridge_id, "relay": None, "changed": False}
    host.systemctl("disable", "--now", name)
    unit_path.unlink()
    host.systemctl("daemon-reload")
    return {"bridgeId": bridge_id, "relay": None, "changed": True}

def enable(host: Host, bridge_id: str, mode: str, restart: bool = True, taken: set[int] | None = None) -> dict:
    if not ID_RE.fullmatch(bridge_id) or mode not in GATEWAYS:
        raise SetupError("invalid bridge")
    gateway_unit, mmdvm_unit, filter_name = unit_names(bridge_id, mode)
    gateway_ini, mmdvm_ini = ini_from_unit(host, gateway_unit), ini_from_unit(host, mmdvm_unit)
    gateway_text, mmdvm_text = gateway_ini.read_text(encoding="utf-8"), mmdvm_ini.read_text(encoding="utf-8")
    section = MMDVM_SECTION[mode]
    if mode == "nxdn" and ini_get(gateway_text, "General", "RptProtocol").lower() not in ("", "icom"):
        raise SetupError("only the Icom gateway link is supported")
    (rpt_section, rpt_key), (local_section, local_key) = GATEWAY_KEYS[mode]
    rpt, gateway_local = port(gateway_text, rpt_section, rpt_key), port(gateway_text, local_section, local_key)
    sends_to_gateway, mmdvm_local = port(mmdvm_text, section, "GatewayPort"), port(mmdvm_text, section, "LocalPort")
    record_path = state_path(host, bridge_id)
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    ports = record.get("ports") if isinstance(record.get("ports"), dict) else None
    migrated = (ports is not None and rpt == ports.get("gatewayPort") and sends_to_gateway == ports.get("mmdvmPort")
                and gateway_local == ports.get("gatewayLocal") and mmdvm_local == ports.get("mmdvmLocal"))
    changed = False
    if not migrated:
        # Only the plain direct link is understood; anything else is left as is.
        if rpt != mmdvm_local or sends_to_gateway != gateway_local:
            raise SetupError("gateway and MMDVM_Bridge are not linked directly; left unchanged")
        filter_gateway, filter_mmdvm = choose_ports(host, bridge_id, (taken or set()) | {gateway_local, mmdvm_local})
        ports = {"gatewayPort": filter_gateway, "mmdvmPort": filter_mmdvm,
                 "gatewayLocal": gateway_local, "mmdvmLocal": mmdvm_local}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for path, text in ((gateway_ini, gateway_text), (mmdvm_ini, mmdvm_text)):
            backup = path.with_name(f"{path.name}.before-kick-filter-{stamp}")
            atomic(backup, text, 0o600)
        record_path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        atomic(record_path, json.dumps({"schema": 1, "bridgeId": bridge_id, "mode": mode, "ports": ports,
                                        "original": {"gatewayRptPort": rpt, "mmdvmGatewayPort": sends_to_gateway},
                                        "updatedEpoch": int(time.time())}, sort_keys=True, indent=2) + "\n")
        atomic(gateway_ini, ini_set(gateway_text, rpt_section, rpt_key, str(filter_gateway)))
        atomic(mmdvm_ini, ini_set(mmdvm_text, section, "GatewayPort", str(filter_mmdvm)))
        changed = True
    unit_path = host.path(f"/etc/systemd/system/{filter_name}")
    unit_text = filter_unit(host, bridge_id, mode, ports)
    if not unit_path.is_file() or unit_path.read_text(encoding="utf-8") != unit_text:
        atomic(unit_path, unit_text)
        changed = True
    for unit in (gateway_unit, mmdvm_unit):
        conf = host.path(f"/etc/systemd/system/{unit}.d/asr-kick-filter.conf")
        if not conf.is_file() or conf.read_text(encoding="utf-8") != dropin(filter_name):
            conf.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            atomic(conf, dropin(filter_name))
            changed = True
    if changed:
        host.systemctl("daemon-reload")
    def live(unit: str) -> bool:
        return host.systemctl("is-active", "--quiet", unit) == 0 or host.systemctl("is-enabled", "--quiet", unit) == 0
    restarted = False
    if live(gateway_unit):
        host.systemctl("enable", filter_name)
        if changed and restart:
            host.systemctl("restart", filter_name)
            for unit in (gateway_unit, mmdvm_unit):
                if live(unit):
                    host.systemctl("restart", unit)
            restarted = True
        elif host.systemctl("is-active", "--quiet", filter_name) != 0:
            host.systemctl("start", filter_name)
    else:
        # An idle Net Bridge backend: the gateway's drop-in starts the
        # filter whenever the mode controller starts the gateway.
        host.systemctl("disable", filter_name)
    return {"bridgeId": bridge_id, "mode": mode, "changed": changed, "ports": ports,
            "restarted": restarted}


def disable(host: Host, bridge_id: str) -> dict:
    record_path = state_path(host, bridge_id)
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
        mode, ports, original = record["mode"], record["ports"], record["original"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SetupError("this bridge has no Kick/Ban filter record") from exc
    gateway_unit, mmdvm_unit, filter_name = unit_names(bridge_id, mode)
    gateway_ini, mmdvm_ini = ini_from_unit(host, gateway_unit), ini_from_unit(host, mmdvm_unit)
    gateway_text, mmdvm_text = gateway_ini.read_text(encoding="utf-8"), mmdvm_ini.read_text(encoding="utf-8")
    rpt_section, rpt_key = GATEWAY_KEYS[mode][0]
    if port(gateway_text, rpt_section, rpt_key) == ports["gatewayPort"]:
        atomic(gateway_ini, ini_set(gateway_text, rpt_section, rpt_key, str(original["gatewayRptPort"])))
    if port(mmdvm_text, MMDVM_SECTION[mode], "GatewayPort") == ports["mmdvmPort"]:
        atomic(mmdvm_ini, ini_set(mmdvm_text, MMDVM_SECTION[mode], "GatewayPort", str(original["mmdvmGatewayPort"])))
    host.systemctl("disable", "--now", filter_name)
    for unit in (gateway_unit, mmdvm_unit):
        host.path(f"/etc/systemd/system/{unit}.d/asr-kick-filter.conf").unlink(missing_ok=True)
    host.path(f"/etc/systemd/system/{filter_name}").unlink(missing_ok=True)
    record_path.unlink(missing_ok=True)
    host.systemctl("daemon-reload")
    for unit in (gateway_unit, mmdvm_unit):
        if host.systemctl("is-active", "--quiet", unit) == 0:
            host.systemctl("restart", unit)
    return {"bridgeId": bridge_id, "disabled": True}


def enable_all(host: Host, restart: bool = True) -> dict:
    results, taken = [], set()
    for bridge in bridges(host):
        try:
            if bridge.get("relayError"):
                raise SetupError(bridge["relayError"])
            if bridge.get("relay"):
                results.append(enable_relay(host, bridge["id"], bridge["mode"], bridge["relay"], restart))
                continue
            if host.path(f"/etc/systemd/system/{relay_unit_name(bridge['id'])}").is_file():
                results.append(disable_relay(host, bridge["id"]))
            if bridge["mode"] not in GATEWAYS:
                continue  # M17 enforces in its own connector
            gateway_unit = unit_names(bridge["id"], bridge["mode"])[0]
            if not host.path(f"/etc/systemd/system/{gateway_unit}").is_file():
                continue  # not a gateway-based install on this host
            result = enable(host, bridge["id"], bridge["mode"], restart, taken)
            taken |= {result["ports"]["gatewayPort"], result["ports"]["mmdvmPort"]}
            results.append(result)
        except (SetupError, OSError) as exc:
            results.append({"bridgeId": bridge["id"], "mode": bridge["mode"], "error": str(exc)})
    return {"ok": all("error" not in item for item in results), "bridges": results}


def enable_configured(host: Host, bridge: dict, restart: bool = True) -> dict:
    """Enable the administration path selected by this bridge's configuration."""
    if bridge.get("relayError"):
        raise SetupError(bridge["relayError"])
    if bridge.get("relay"):
        return enable_relay(host, bridge["id"], bridge["mode"], bridge["relay"], restart)
    return enable(host, bridge["id"], bridge["mode"], restart)

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ASR bridge-path Kick/Ban filter setup")
    parser.add_argument("action", choices=("enable", "enable-all", "disable", "status"))
    parser.add_argument("bridge", nargs="?")
    parser.add_argument("--no-restart", action="store_true")
    args = parser.parse_args(argv)
    host = Host()
    try:
        if args.action == "enable-all":
            result = enable_all(host, not args.no_restart)
        elif args.action == "status":
            result = {"bridges": [
                {**item, "enabled": (host.path(f"/etc/systemd/system/{relay_unit_name(item['id'])}").is_file()
                                      if item.get("relay") else state_path(host, item["id"]).is_file())}
                for item in bridges(host)]}
        else:
            if not args.bridge:
                raise SetupError("a bridge id is required")
            if args.action == "disable":
                relay_path = host.path(f"/etc/systemd/system/{relay_unit_name(args.bridge)}")
                result = disable_relay(host, args.bridge) if relay_path.is_file() else disable(host, args.bridge)
            else:
                match = next((item for item in bridges(host) if item["id"] == args.bridge), None)
                if match is None:
                    raise SetupError("no YSF, P25, NXDN, M17 or D-Star bridge has that id")
                result = enable_configured(host, match, not args.no_restart)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (SetupError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
