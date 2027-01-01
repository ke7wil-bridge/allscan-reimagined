#!/usr/bin/env python3
"""Narrow privileged boundary for Bridge Setup Wizard provisioning."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import grp
import hashlib
import importlib.util
import json
import os
import re
import runpy
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CORE_PATH = HERE / "asr-bridge-setup-core.py"
M17_PATH = HERE / "asr-bridge-setup-m17.py"
DIGITAL_PLAN_PATH = HERE / "asr-bridge-setup-digital.py"
DIGITAL_INSTALL_PATH = HERE / "asr-bridge-setup-digital-install.py"
DIGITAL_SOURCE_PATH = HERE / "asr-bridge-runtime-sources.py"
DYNAMIC_DMR_PLAN_PATH = HERE / "asr-bridge-setup-dmr.py"
DYNAMIC_DMR_INSTALL_PATH = HERE / "asr-bridge-setup-dmr-install.py"
DIGITAL_STAGE_ROOT = Path("/var/cache/allscan-reimagined/bridge-runtime")
DMR_RUNTIME_BASE = "/opt/allscan-reimagined-bridges"
BEACON_PLAN_PATH = HERE / "asr-bridge-setup-beacon.py"
BEACON_INSTALL_PATH = HERE / "asr-bridge-setup-beacon-install.py"
ZELLO_PLAN_PATH = HERE / "asr-bridge-setup-zello.py"
ZELLO_INSTALL_PATH = HERE / "asr-bridge-setup-zello-install.py"
ZELLO_LOCAL_MANIFEST = Path("/etc/allscan-reimagined/zello-local-runtime.json")
ZELLO_PENDING_INSTALL = Path("/etc/allscan-reimagined/zello-install-pending.json")
ZELLO_PENDING_RETIREMENT = Path("/etc/allscan-reimagined/zello-retire-pending.json")
def provisioning_config_path(logical: str) -> Path:
    profile = os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE", "")
    if not profile:
        return Path(logical)
    spec = importlib.util.spec_from_file_location("asr_backend_helper", HERE / "asr-provisioning-backend.py")
    if not spec or not spec.loader:
        raise RuntimeError("provisioning backend module is unavailable")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module.map_path(Path("/"), logical)

MQTT_SECRETS_PATH = provisioning_config_path("/etc/allscan-reimagined/bridge-mqtt-secrets.json")
STATE_ROOT = Path("/var/lib/allscan-reimagined/bridge-setup")
AUDIT_LOG = Path("/var/log/allscan-reimagined/bridge-setup-audit.jsonl")
LOCK_PATH = Path("/run/lock/allscan-reimagined-bridge-setup.lock")
MAX_STDIN = 256 * 1024


class HelperError(RuntimeError):
    pass


def load_core():
    spec = importlib.util.spec_from_file_location("asr_bridge_setup_core", CORE_PATH)
    if not spec or not spec.loader:
        raise HelperError("setup core could not be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def read_request() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        raise HelperError("request exceeds size limit")
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HelperError("request is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise HelperError("request must be an object")
    return payload


def require_root() -> None:
    if os.geteuid() != 0:
        raise HelperError("bridge setup changes require root")


@contextmanager
def setup_lock(path=None, *, expected_uid=0):
    """Use the existing operation lock without following replaceable files."""
    path=path or LOCK_PATH
    fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=expected_uid
                or info.st_nlink!=1 or info.st_mode & 0o022):
            raise HelperError("Bridge setup operation lock is unsafe")
        fcntl.flock(fd,fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def container_recovery_context():
    """Native journals must never be used by a container or its host adapter."""
    return (bool(os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"))
            or Path("/etc/allscan-reimagined/container-provisioning.json").exists()
            or Path("/.dockerenv").exists() or Path("/run/.containerenv").exists())


def secure_parent(path: Path, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise HelperError(f"unsafe state directory: {path}")
    os.chmod(path, mode)


def append_audit(event: dict[str, Any], path: Path = AUDIT_LOG) -> None:
    secure_parent(path.parent, 0o750)
    record = {"schema": 1, "epoch": int(time.time()), **event}
    data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o640)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o027:
            raise HelperError("audit log permissions are unsafe")
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def plan_from_payload(core, payload: dict[str, Any]):
    allowed = {"schema", "platform", "bridge_type", "bridge_id", "actions", "protected_paths"}
    if set(payload) - allowed:
        raise HelperError("plan contains unsupported fields")
    if payload.get("schema") != 1:
        raise HelperError("unsupported plan schema")
    actions = payload.get("actions")
    protected = payload.get("protected_paths")
    if not isinstance(actions, list) or len(actions) > 128 or not isinstance(protected, list):
        raise HelperError("plan action or protected-path list is invalid")
    parsed = []
    for action in actions:
        if not isinstance(action, dict) or set(action) != {"kind", "target", "description", "owned"}:
            raise HelperError("plan action shape is invalid")
        parsed.append(core.PlanAction(**action))
    return core.ProvisioningPlan(
        schema=1,
        platform=str(payload.get("platform", "")),
        bridge_type=str(payload.get("bridge_type", "")),
        bridge_id=str(payload.get("bridge_id", "")),
        actions=tuple(parsed),
        protected_paths=tuple(str(item) for item in protected),
    )


def backup_existing(plan, root: Path = STATE_ROOT) -> Path:
    if root == STATE_ROOT:
        require_root()
    secure_parent(root, 0o700)
    stamp = f"{int(time.time())}-{plan.digest()[:12]}"
    destination = root / "backups" / stamp
    destination.mkdir(parents=True, mode=0o700)
    manifest: list[dict[str, Any]] = []
    for index, action in enumerate(plan.actions):
        target = Path(action.target)
        if not target.is_absolute() or target.is_symlink():
            if target.is_symlink():
                raise HelperError(f"refusing to back up symlink target: {target}")
            continue
        if not target.exists():
            manifest.append({"target": str(target), "existed": False})
            continue
        if not target.is_file():
            raise HelperError(f"backup supports regular files only: {target}")
        backup = destination / f"{index:03d}-{target.name}"
        shutil.copy2(target, backup)
        os.chmod(backup, 0o600)
        manifest.append({
            "target": str(target), "existed": True, "backup": backup.name,
            "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
        })
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    os.chmod(destination / "manifest.json", 0o600)
    return destination


def validate(payload: dict[str, Any]) -> dict[str, Any]:
    core = load_core()
    plan = plan_from_payload(core, payload)
    adapter = core.ASL3Adapter()
    adapter.validate_plan(plan)
    facts = adapter.detect()
    failures = core.preflight(plan, facts)
    if failures:
        raise HelperError("; ".join(failures))
    return {
        "ok": True, "digest": plan.digest(), "bridgeId": plan.bridge_id,
        "platform": facts.platform, "hostname": facts.hostname,
    }


def backup(payload: dict[str, Any]) -> dict[str, Any]:
    core = load_core()
    plan = plan_from_payload(core, payload)
    core.ASL3Adapter().validate_plan(plan)
    destination = backup_existing(plan)
    append_audit({"action": "backup", "bridgeId": plan.bridge_id, "digest": plan.digest(), "result": "ok"})
    return {"ok": True, "backup": str(destination), "digest": plan.digest()}


def load_m17():
    spec = importlib.util.spec_from_file_location("asr_bridge_setup_m17", M17_PATH)
    if not spec or not spec.loader:
        raise HelperError("M17 setup module could not be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def m17_settings(module, payload: dict[str, Any]):
    allowed = {
        "bridgeId", "callsign", "reflector", "host", "port", "module",
        "title", "mainNode", "bridgeNode", "bridgeRole", "planDigest",
        "digitalToAslGainDb", "aslToDigitalGainDb",
    }
    if set(payload) - allowed:
        raise HelperError("M17 request contains unsupported fields")
    required = {"bridgeId", "callsign", "reflector", "host", "port", "module"}
    if not required.issubset(payload):
        raise HelperError("M17 request is incomplete")
    return module.M17Settings(
        bridge_id=str(payload["bridgeId"]), callsign=str(payload["callsign"]),
        reflector=str(payload["reflector"]), host=str(payload["host"]),
        port=int(payload["port"]), module=str(payload["module"]),
        card_type="m17_net" if str(payload.get("bridgeRole") or "standard") == "net" else "standard",
        title=str(payload.get("title") or "M17 Bridge"),
        main_node=int(payload["mainNode"]) if payload.get("mainNode") else None,
        bridge_node=int(payload["bridgeNode"]) if payload.get("bridgeNode") else None,
        digital_to_asl_gain_db=float(payload.get("digitalToAslGainDb") or 0),
        asl_to_digital_gain_db=float(payload.get("aslToDigitalGainDb") or 0),
    )


def m17_command(payload: dict[str, Any], apply: bool, *, durable=False) -> dict[str, Any]:
    module = load_m17()
    settings = m17_settings(module, payload)
    if apply:
        require_root()
        expected_digest = str(payload.get("planDigest", ""))
        if not re.fullmatch(r"[a-f0-9]{64}", expected_digest):
            raise HelperError("M17 installation requires a current preview digest")
        result = module.install(
            Path("/"), settings, manage_services=True,
            expected_digest=expected_digest, durable=durable,
        )
    else:
        result = module.plan(Path("/"), settings)
    result = {key: value for key, value in result.items() if key != "files"}
    append_audit({
        "action": "m17-install" if apply else "m17-plan",
        "bridgeId": settings.bridge_id, "result": "ok",
    })
    return result


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if not spec or not spec.loader:
        raise HelperError(f"{path.name} could not be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def endpoint_inventory() -> dict[str, Any]:
    """Read-only bridge endpoint inventory, produced on the host. Fixed script, no arguments."""
    script = HERE / "asr-bridge-endpoint-collisions.py"
    try:
        run = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=30, check=False,
                             stdin=subprocess.DEVNULL)
        data = json.loads(run.stdout) if run.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        data = None
    if (not isinstance(data, dict) or data.get("schema") != 1
            or not isinstance(data.get("endpoints"), list) or not isinstance(data.get("conflicts"), list)):
        raise HelperError("bridge endpoint inventory could not be produced on the host")
    return data


def ambe_sticks() -> list[str]:
    directory = Path("/dev/serial/by-id")
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [str(directory / name) for name in names
            if re.fullmatch(r"[A-Za-z0-9_.:+-]{1,200}", name)]


def dstar_settings(module, payload: dict[str, Any]):
    allowed = {
        "bridgeId", "callsign", "module", "reflector", "reflectorModule", "host",
        "ambeDevice", "ambeSpeed", "title", "bridgeNode", "planDigest",
        "digitalToAslGainDb", "aslToDigitalGainDb",
    }
    if set(payload) - allowed:
        raise HelperError("D-Star request contains unsupported fields")
    required = {"bridgeId", "callsign", "reflector", "reflectorModule", "host", "ambeDevice"}
    if not required.issubset(payload):
        raise HelperError("D-Star request is incomplete")
    return module.DigitalSettings(
        mode="dstar", bridge_id=str(payload["bridgeId"]), callsign=str(payload["callsign"]),
        digital_id=0, destination=0, reflector_host=str(payload["host"]), reflector_port=0,
        title=str(payload.get("title") or ""),
        bridge_node=int(payload["bridgeNode"]) if payload.get("bridgeNode") else None,
        reflector_name=str(payload["reflector"]),
        dstar_module=str(payload.get("module") or "B"),
        reflector_module=str(payload["reflectorModule"]),
        ambe_device=str(payload["ambeDevice"]),
        ambe_speed=str(payload.get("ambeSpeed") or "auto"),
        digital_to_asl_gain_db=float(payload.get("digitalToAslGainDb") or 0),
        asl_to_digital_gain_db=float(payload.get("aslToDigitalGainDb") or 0),
    )


def digital_settings(module, mode: str, payload: dict[str, Any]):
    if mode == "dstar":
        return dstar_settings(module, payload)
    allowed = {
        "bridgeId", "callsign", "digitalId", "destination", "host", "port",
        "title", "bridgeNode", "bridgeRole", "planDigest", "name", "identity",
        "digitalToAslGainDb", "aslToDigitalGainDb",
    }
    if set(payload) - allowed:
        raise HelperError(f"{mode.upper()} request contains unsupported fields")
    required = {"bridgeId", "callsign", "digitalId", "destination", "host", "port"}
    if not required.issubset(payload):
        raise HelperError(f"{mode.upper()} request is incomplete")
    return module.DigitalSettings(
        mode=mode, bridge_id=str(payload["bridgeId"]),
        callsign=str(payload["callsign"]), digital_id=int(payload["digitalId"]),
        destination=int(payload["destination"]), reflector_host=str(payload["host"]),
        reflector_port=int(payload["port"]),
        nxdn_id=(int(payload["identity"]) if mode == "nxdn"
                 and payload.get("identity") not in (None, "") else None),
        title=str(payload.get("title") or ""),
        bridge_node=int(payload["bridgeNode"]) if payload.get("bridgeNode") else None,
        bridge_role=str(payload.get("bridgeRole") or "standard"),
        reflector_name=str(payload.get("name") or ""),
        digital_to_asl_gain_db=float(payload.get("digitalToAslGainDb") or 0),
        asl_to_digital_gain_db=float(payload.get("aslToDigitalGainDb") or 0),
    )


def digital_credentials(mode: str, bridge_id: str) -> dict[str, str]:
    if mode == "ysf":
        return {}
    if mode == "dstar":
        # Local-only DStarGateway remote-control password; lives in the
        # bridge's root-only gateway configuration.
        return {"username": "", "password": secrets.token_urlsafe(32)}
    if MQTT_SECRETS_PATH.is_file() and not MQTT_SECRETS_PATH.is_symlink():
        info = MQTT_SECRETS_PATH.stat()
        if info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
            raise HelperError("existing MQTT credential file permissions are unsafe")
        payload = json.loads(MQTT_SECRETS_PATH.read_text(encoding="utf-8"))
        entry = payload.get("bridges", {}).get(bridge_id) if isinstance(payload, dict) else None
        if isinstance(entry, dict) and entry.get("username") and entry.get("password"):
            username, password = str(entry["username"]), str(entry["password"])
            hashed = str(entry.get("passwordHash") or "")
        else:
            username, password, hashed = f"asr_{bridge_id}", secrets.token_urlsafe(32), ""
    else:
        username, password, hashed = f"asr_{bridge_id}", secrets.token_urlsafe(32), ""
    if not hashed.startswith("$") or any(ch in hashed for ch in "\r\n\0"):
        # The container-host broker intentionally has no general /tmp write
        # access.  Keep credential hashing inside its root-only runtime cache.
        secure_parent(DIGITAL_STAGE_ROOT, 0o700)
        with tempfile.TemporaryDirectory(prefix="asr-mqtt-password-", dir=DIGITAL_STAGE_ROOT) as temporary:
            password_file = Path(temporary) / "passwords"
            if not username or any(c in username for c in ":\r\n\0") or any(c in password for c in "\r\n\0"):
                raise HelperError("invalid broker credential")
            fd=os.open(password_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,"w",encoding="utf-8") as handle:
                handle.write(f"{username}:{password}\n")
            subprocess.run(
                ["mosquitto_passwd", "-U", str(password_file)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            account,separator,hashed=password_file.read_text(encoding="utf-8").strip().partition(":")
            if not separator or account!=username:
                raise HelperError("broker password conversion failed")
    if not hashed.startswith("$"):
        raise HelperError("failed to generate broker credential hash")
    return {"username": username, "password": password, "passwordHash": hashed}


def prepare_digital_stage(source, mode: str) -> Path:
    secure_parent(DIGITAL_STAGE_ROOT, 0o700)
    destination = DIGITAL_STAGE_ROOT / mode
    if destination.is_symlink():
        raise HelperError("runtime cache path is unsafe")
    if destination.is_dir():
        try:
            source.verify(destination, mode)
        except source.SourceError:
            shutil.rmtree(destination)
        else:
            if not os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
                source.install_packages(build=False, mode=mode)
            return destination
    if os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
        if mode == "dstar":
            # The host setup prepares D-Star only once it sees a USB stick.
            raise HelperError("D-Star software is not prepared on this Docker host yet; plug in the "
                              "USB AMBE stick, run the ASR host setup again, then retry")
        raise HelperError("container host runtime was not pre-staged by the administrator")
    source.install_packages(build=True, mode=mode)
    with tempfile.TemporaryDirectory(prefix=f".{mode}-", dir=DIGITAL_STAGE_ROOT) as temporary:
        staged = Path(temporary) / "runtime"
        source.prepare(mode, staged, False)
        source.verify(staged, mode)
        os.replace(staged, destination)
    return destination


def installed_packages() -> set[str]:
    result = subprocess.run(
        ["dpkg-query", "-W", "-f=${binary:Package}\\t${Status}\\n"],
        capture_output=True, text=True, check=True,
    )
    return {line.split("\t", 1)[0] for line in result.stdout.splitlines()
            if line.endswith("\tinstall ok installed")}


def rollback_packages(before: set[str]) -> None:
    added = sorted(installed_packages() - before)
    if not added:
        return
    simulation = subprocess.run(
        ["apt-get", "-s", "remove", "--purge", *added],
        capture_output=True, text=True, check=True,
    )
    removed = {line.split()[1].split(":")[0] for line in simulation.stdout.splitlines()
               if line.startswith("Remv ") or line.startswith("Purg ")}
    if removed - {name.split(":")[0] for name in added}:
        raise HelperError("package rollback would remove pre-existing packages")
    result = subprocess.run(
        ["apt-get", "remove", "--purge", "-y", *added],
        capture_output=True, text=True,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
    )
    if result.returncode or installed_packages() - before:
        raise HelperError(f"package rollback failed: {result.stderr[-500:]}")


def recovery_stage(source, mode: str) -> Path:
    """No package mutation inside a durable bridge install transaction."""
    destination = DIGITAL_STAGE_ROOT / mode
    # Native recovery consumes only the administrator's private, immutable
    # runtime cache; never traverse a symlink or a writable directory.
    for parent in (DIGITAL_STAGE_ROOT,*DIGITAL_STAGE_ROOT.parents,destination):
        try:
            info=parent.lstat()
        except OSError as exc:
            raise HelperError("Native recovery prerequisites are not staged") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode & 0o022:
            raise HelperError("Native recovery runtime cache has unsafe ownership or permissions")
    if DIGITAL_STAGE_ROOT.stat().st_mode & 0o077:
        raise HelperError("Native recovery runtime cache must be private")
    source.verify(destination,mode)
    for path in destination.rglob("*"):
        info=path.lstat()
        if info.st_uid!=0 or info.st_mode & 0o022:
            raise HelperError("Native recovery runtime cache contains a writable or unowned entry")
    for package in source.runtime_packages(mode):
        result=subprocess.run(["dpkg-query","-W","-f=${Status}",package],
                              capture_output=True,text=True)
        if result.returncode or result.stdout.strip()!="install ok installed":
            raise HelperError("Native recovery runtime dependencies are not installed")
    return destination


def digital_command(payload: dict[str, Any], mode: str, apply: bool, *, durable=False) -> dict[str, Any]:
    planner = load_module(f"asr_setup_{mode}_plan", DIGITAL_PLAN_PATH)
    settings = digital_settings(planner, mode, payload)
    if not apply:
        result = planner.plan(Path("/"), settings)
    else:
        require_root()
        expected = str(payload.get("planDigest", ""))
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise HelperError(f"{mode.upper()} installation requires a current preview digest")
        # Reject stale previews before package installation or runtime staging mutates the host.
        current_plan = planner.plan(Path("/"), settings)
        if current_plan["digest"] != expected:
            raise HelperError("preview is stale; preview again")
        source = load_module(f"asr_setup_{mode}_source", DIGITAL_SOURCE_PATH)
        packages_before = None if durable else installed_packages()
        try:
            stage = recovery_stage(source,mode) if durable else prepare_digital_stage(source, mode)
            credentials = digital_credentials(mode, settings.bridge_id)
            installer = load_module(f"asr_setup_{mode}_install", DIGITAL_INSTALL_PATH)
            result = installer.install(
                Path("/"), settings, stage, credentials,
                expected_digest=expected, manage_services=True, durable=durable,
            )
        except Exception as original:
            try:
                if packages_before is not None:
                    rollback_packages(packages_before)
            except Exception as rollback:
                raise HelperError(
                    f"installation failed ({original}); package rollback failed ({rollback})"
                ) from rollback
            raise
    append_audit({
        "action": f"{mode}-install" if apply else f"{mode}-plan",
        "bridgeId": settings.bridge_id, "result": "ok",
    })
    return result


def dmr_command(payload: dict[str, Any], apply: bool, *, durable=False) -> dict[str, Any]:
    # Every DMR
    # bridge is provisioned on the direct DVSwitch/TGIF runtime.
    if str(payload.get("bridgePath") or "standard") != "standard":
        raise HelperError("Unsupported bridge path; use a Standard or Net DMR bridge")
    return direct_dmr_command(payload, apply, durable=durable)


def direct_dmr_command(payload: dict[str, Any], apply: bool, *, durable=False) -> dict[str, Any]:
    allowed = {
        "bridgeId", "callsign", "digitalId", "destination", "title", "bridgePath",
        "bridgeNode", "bridgeRole", "planDigest", "tgifPassword", "network",
        "hotspotEssid", "host", "port", "timeslot", "colorCode",
        "dmrToAslGainDb", "aslToDmrGainDb", "authMode", "networkUsername",
        "tgifStaticToken", "dmrOptions",
    }
    if set(payload) - allowed:
        raise HelperError("direct DMR request contains unsupported fields")
    if not {"bridgeId", "callsign", "digitalId", "destination"}.issubset(payload):
        raise HelperError("direct DMR request is incomplete")
    planner = load_module("asr_setup_direct_dmr_plan", DYNAMIC_DMR_PLAN_PATH)
    settings = direct_dmr_settings(planner, payload)
    net = settings.bridge_role == "net"
    if not apply:
        result = planner.plan(Path("/"), settings)
    else:
        result = direct_dmr_apply(planner, settings, payload, net, durable=durable)
    append_audit({"action": "direct-dmr-install" if apply else "direct-dmr-plan",
                  "bridgeId": settings.bridge_id, "result": "ok"})
    return result


def direct_dmr_settings(planner, payload: dict[str, Any]):
    role = str(payload.get("bridgeRole") or "standard")
    if role not in {"standard", "net"}:
        raise HelperError("DMR bridge role must be standard or net")
    network = str(payload.get("network") or "tgif").strip().lower()
    try:
        profile = planner.network_profile(network)
    except planner.PlanError as error:
        raise HelperError(str(error)) from error
    host = str(payload.get("host") or profile["host"] or "").strip()
    if not host:
        raise HelperError(f"enter the {profile['label']} master hostname")
    return planner.DmrSettings(
        bridge_id=str(payload["bridgeId"]), callsign=str(payload["callsign"]),
        dmr_id=int(payload["digitalId"]), talkgroup=int(payload.get("destination") or 0) if role == "net" else int(payload["destination"]),
        network=network, master_host=host,
        master_port=int(payload.get("port") or profile["port"]),
        title=str(payload.get("title") or "DMR Bridge"),
        bridge_node=int(payload["bridgeNode"]) if payload.get("bridgeNode") else None,
        tgif_essid=int(payload["hotspotEssid"]) if payload.get("hotspotEssid") else None,
        timeslot=int(payload.get("timeslot") or 2),
        color_code=int(payload.get("colorCode") if payload.get("colorCode") not in (None, "") else 1),
        dmr_to_asl_gain_db=float(payload.get("dmrToAslGainDb") or 0),
        asl_to_dmr_gain_db=float(payload.get("aslToDmrGainDb") or 0),
        bridge_role=role,
        options=str(payload.get("dmrOptions") or "").strip(),
    )


def existing_managed_secret(current: dict[str, Any], logical: str, label: str) -> str:
    path = Path(logical)
    try:
        path.relative_to(Path(current["resources"]["root"]) / "secrets")
    except ValueError as error:
        raise HelperError(f"the managed DMR {label} reference is invalid") from error
    if not path.is_file() or path.is_symlink() or path.stat().st_uid != 0 or path.stat().st_nlink != 1:
        raise HelperError(f"the managed DMR {label} is unavailable; enter a replacement")
    value = path.read_text(encoding="utf-8").rstrip("\n")
    if not value:
        raise HelperError(f"the managed DMR {label} is empty; enter a replacement")
    return value


def direct_dmr_apply(planner, settings, payload: dict[str, Any], net: bool, *, durable=False) -> dict[str, Any]:
    require_root()
    expected = str(payload.get("planDigest") or "")
    if not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise HelperError("direct DMR installation requires a current preview digest")
    current = planner.plan(Path("/"), settings)
    if current["digest"] != expected:
        raise HelperError("preview is stale; preview again")
    password = str(payload.get("tgifPassword") or "")
    if not password:
        config = json.loads(planner.rooted(Path("/"), planner.CONFIG).read_text(encoding="utf-8"))
        matches = [item for item in config.get("bridges", []) if isinstance(item, dict)
                   and item.get("id") == settings.bridge_id]
        expected_network_id = planner.network_id(settings.dmr_id, settings.tgif_essid, settings.network)
        same_identity = (len(matches) == 1 and matches[0].get("architecture") == "direct-dvswitch"
                         and str(matches[0].get("dmrNetworkId")) == str(expected_network_id)
                         and planner.bridge_network(matches[0]) == settings.network)
        if same_identity:
            password = existing_managed_secret(current, str(matches[0].get("credentialRef") or ""),
                                               "hotspot key")
        else:
            # FreeDMR and DMR+ masters publish a shared default password.
            password = planner.default_password(settings.network)
            if not password:
                label = planner.network_label(settings.network)
                raise HelperError("a TGIF hotspot security key is required for a new or changed DMR identity"
                                  if settings.network == "tgif" else
                                  f"a {label} hotspot password is required for a new or changed DMR identity")
    static_token = str(payload.get("tgifStaticToken") or "").strip()
    if net and not static_token and settings.network == "tgif":
        token_path = current["resources"]["staticToken"]
        if not Path(token_path).is_file():
            raise HelperError("the DMR Net Bridge requires a TGIF Static TG API token")
        static_token = existing_managed_secret(current, token_path, "TGIF Static TG API token")
    source = load_module("asr_setup_direct_dmr_source", DIGITAL_SOURCE_PATH)
    packages_before = None if durable else installed_packages()
    try:
        stage = recovery_stage(source,"dmr") if durable else prepare_digital_stage(source, "dmr")
        installer = load_module("asr_setup_direct_dmr_install", DYNAMIC_DMR_INSTALL_PATH)
        result = installer.install(Path("/"), settings, stage, password,
                                   expected_digest=expected, manage_services=True,
                                   static_token=static_token,durable=durable)
    except Exception as original:
        try:
            if packages_before is not None:
                rollback_packages(packages_before)
        except Exception as rollback:
            raise HelperError(f"installation failed ({original}); package rollback failed ({rollback})") from rollback
        raise
    return result



def zello_settings(module, payload: dict[str, Any]):
    allowed = {
        "bridgeId", "username", "channel", "issuer", "wsEndpoint", "title",
        "bridgeNode", "planDigest", "password", "privateKey",
        "zelloToAslGainDb", "aslToZelloGainDb",
    }
    if set(payload) - allowed:
        raise HelperError("Zello request contains unsupported fields")
    required = {"bridgeId", "username", "channel", "issuer", "wsEndpoint"}
    if not required.issubset(payload):
        raise HelperError("Zello request is incomplete")
    return module.ZelloSettings(
        bridge_id=str(payload["bridgeId"]), username=str(payload["username"]),
        channel=str(payload["channel"]), issuer=str(payload["issuer"]),
        ws_endpoint=str(payload["wsEndpoint"]),
        title=str(payload.get("title") or "Zello Bridge"),
        bridge_node=int(payload["bridgeNode"]) if payload.get("bridgeNode") else None,
        zello_to_asl_gain_db=float(payload.get("zelloToAslGainDb") or 0),
        asl_to_zello_gain_db=float(payload.get("aslToZelloGainDb") or 0),
    )


def zello_command(payload: dict[str, Any], apply: bool) -> dict[str, Any]:
    planner = load_module("asr_setup_zello_plan", ZELLO_PLAN_PATH)
    settings = zello_settings(planner, payload)
    installer = load_module("asr_setup_zello_install", ZELLO_INSTALL_PATH)
    # A root-owned local-image declaration selects the independent profile.
    # Never silently fall back to the compatible-source installer when that
    # declaration exists but is invalid. Native authenticated provisioning
    # and rollback passed on the disposable VM; use the same transaction.
    manifest = ZELLO_LOCAL_MANIFEST
    pending = ZELLO_PENDING_INSTALL
    if pending.exists() or pending.is_symlink():
        raise HelperError("unfinished isolated Zello install; administrator recovery required")
    if manifest.exists() or manifest.is_symlink():
        isolated = load_module("asr_setup_zello_isolated", HERE / "asr-bridge-setup-zello-isolated.py")
        if not apply:
            result = isolated.preview(Path("/"), settings, planner)
        else:
            require_root()
            expected = payload.get("planDigest")
            if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise HelperError("Zello installation requires a current preview digest")
            phases = []
            try:
                result = isolated.install_host(
                    settings,
                    {"password": payload.get("password", ""),
                     "privateKey": payload.get("privateKey", "")},
                    expected, planner, installer, report=phases.append,
                )
            except Exception as exc:
                # Raw exception text or input cannot escape this credential
                # boundary. Only the exception type and a scrubbed, bounded
                # message (secrets removed) are reported. The transaction owns
                # rollback and recovery.
                if pending.exists() or pending.is_symlink():
                    raise HelperError("Isolated Zello setup incomplete; administrator recovery required") from None
                text = str(exc)
                for secret in (payload.get("password", ""), payload.get("privateKey", "")):
                    if isinstance(secret, str) and len(secret) >= 4:
                        text = text.replace(secret, "[removed]")
                text = re.sub(r"[^A-Za-z0-9 ._:/,'()-]", "?", text)[:160]
                reason = type(exc).__name__ + (": " + text if text else "")
                detail = (phases[-1] if phases else "Check the native prerequisites and preview again.") + " [" + reason + "]"
                raise HelperError("Isolated Zello setup failed. "+detail) from None
            result["qualificationPhases"] = phases
    elif not apply:
        result = installer.runtime_plan(Path("/"), settings)
    else:
        require_root()
        expected = str(payload.get("planDigest", ""))
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise HelperError("Zello installation requires a current preview digest")
        result = installer.install(
            Path("/"), settings,
            {"password": str(payload.get("password") or ""),
             "privateKey": str(payload.get("privateKey") or "")},
            expected_digest=expected, manage_services=True,
        )
    append_audit({
        "action": "zello-install" if apply else "zello-plan",
        "bridgeId": settings.bridge_id, "result": "ok",
    })
    return result



NET_MODE_IDS = {
    "dmr": "dmr_tgif_net", "ysf": "ysf_net", "p25": "p25_net",
    "nxdn": "nxdn_net", "m17": "m17_net",
}


def net_bridge_mode_payloads(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    allowed = {"callsign", "digitalId", "mainNode", "modes", "planDigest"}
    if set(payload) - allowed or not isinstance(payload.get("modes"), dict):
        raise HelperError("Net Bridge request contains unsupported fields")
    selected_modes = [mode for mode in NET_MODE_IDS if mode in payload["modes"]]
    if not selected_modes or set(payload["modes"]) - set(NET_MODE_IDS):
        raise HelperError("Net Bridge requires at least one supported mode")
    callsign = str(payload.get("callsign") or "").strip().upper()
    digital_id = str(payload.get("digitalId") or "")
    main_node = str(payload.get("mainNode") or "")
    needs_digital_id = any(mode != "m17" for mode in selected_modes)
    if (not re.fullmatch(r"[A-Z0-9]{3,10}", callsign)
            or (needs_digital_id and not digital_id.isdigit()) or not main_node.isdigit()):
        raise HelperError("Net Bridge common configuration is incomplete")
    modes = payload["modes"]
    schemas = {
        "dmr": {"destination", "hotspotEssid", "authMode", "tgifPassword", "tgifStaticToken"},
        "ysf": {"destination", "name", "host", "port"},
        "p25": {"destination", "host", "port"},
        "nxdn": {"destination", "identity", "host", "port"},
        "m17": {"reflector", "host", "port", "module"},
    }
    for mode, value in modes.items():
        if not isinstance(value, dict) or set(value) - schemas[mode]:
            raise HelperError(f"Net Bridge {mode.upper()} configuration is invalid")
    dmr_essid = str(modes.get("dmr", {}).get("hotspotEssid", "")).strip()
    if "dmr" in selected_modes and not re.fullmatch(r"[1-9][0-9]?", dmr_essid):
        raise HelperError("DMR Net Bridge requires a dedicated TGIF hotspot ESSID (1-99)")
    common = {"callsign": callsign, "digitalId": digital_id, "bridgeRole": "net", "bridgeNode": "1999"}
    candidates = {
        "dmr": {**common, "bridgeId": NET_MODE_IDS["dmr"], "destination": "0",
                "hotspotEssid": dmr_essid,
                "network": "tgif", "authMode": str(modes.get("dmr", {}).get("authMode") or "legacy"),
                "tgifPassword": str(modes.get("dmr", {}).get("tgifPassword") or ""),
                "tgifStaticToken": str(modes.get("dmr", {}).get("tgifStaticToken") or ""), "title": "DMR Net Bridge"},
        "ysf": {**common, "bridgeId": NET_MODE_IDS["ysf"], "destination": str(modes.get("ysf", {}).get("destination", "")),
                "name": str(modes.get("ysf", {}).get("name", "")), "host": str(modes.get("ysf", {}).get("host", "")),
                "port": str(modes.get("ysf", {}).get("port", "")), "title": "YSF Net Bridge"},
        "p25": {**common, "bridgeId": NET_MODE_IDS["p25"], "destination": str(modes.get("p25", {}).get("destination", "")),
                "host": str(modes.get("p25", {}).get("host", "")), "port": str(modes.get("p25", {}).get("port", "")), "title": "P25 Net Bridge"},
        "nxdn": {**common, "bridgeId": NET_MODE_IDS["nxdn"],
                 "destination": str(modes.get("nxdn", {}).get("destination", "")),
                 "identity": str(modes.get("nxdn", {}).get("identity", "")),
                 "host": str(modes.get("nxdn", {}).get("host", "")),
                 "port": str(modes.get("nxdn", {}).get("port", "")),
                 "title": "NXDN Net Bridge"},
        "m17": {"bridgeId": NET_MODE_IDS["m17"], "callsign": callsign,
                "reflector": str(modes.get("m17", {}).get("reflector", "")), "host": str(modes.get("m17", {}).get("host", "")),
                "port": str(modes.get("m17", {}).get("port", "")), "module": str(modes.get("m17", {}).get("module", "")),
                "mainNode": main_node, "bridgeRole": "net", "bridgeNode": "1999", "title": "M17 Net Bridge"},
    }
    result = {mode: candidates[mode] for mode in selected_modes}
    # Constructor validation is part of the narrow allowlist boundary.
    if "dmr" in result:
        direct_dmr_settings(load_module("asr_net_dmr_validate", DYNAMIC_DMR_PLAN_PATH), result["dmr"])
    planner = load_module("asr_net_digital_validate", DIGITAL_PLAN_PATH)
    for mode in ("ysf", "p25", "nxdn"):
        if mode in result:
            digital_settings(planner, mode, result[mode])
    if "m17" in result:
        m17_settings(load_m17(), result["m17"])
    return result


def net_active_selection(config: dict, selected: list[str]) -> tuple[str, bool]:
    """Add one missing backend without switching an already selected Net mode."""
    active = str(config.get("netBridgeMode") or "").lower()
    configured = [row for row in config.get("bridges", []) if isinstance(row, dict)
                  and row.get("cardType") == f"{active}_net" and row.get("mode") == active
                  and str(row.get("node")) == "1999"]
    if active == "dmr":  # each DMR network has its own Net Bridge; the saved one is active
        saved = str(config.get("netBridgeDmrNetwork") or ("tgif" if len(configured) > 1 else "")).lower()
        configured = [row for row in configured
                      if not saved or str(row.get("dmrNetwork") or "tgif").lower() == saved]
    if len(configured) > 1:
        raise HelperError("Multiple active Net Bridge definitions")
    if active in NET_MODE_IDS and configured and len(selected) == 1 and active not in selected:
        return active, True
    return (active if active in selected else selected[0]), False


def net_bridge_plan(payload: dict[str, Any]) -> dict[str, Any]:
    per_mode = net_bridge_mode_payloads(payload)
    sanitized = json.loads(json.dumps(payload))
    sanitized.pop("planDigest", None)
    if "dmr" in sanitized["modes"]:
        sanitized["modes"]["dmr"].pop("tgifPassword", None)
        sanitized["modes"]["dmr"].pop("tgifStaticToken", None)
    host_plans = {}
    if "dmr" in per_mode:
        dmr_planner = load_module("asr_net_dmr_plan", DYNAMIC_DMR_PLAN_PATH)
        host_plans["dmr"] = dmr_planner.plan(Path("/"), direct_dmr_settings(dmr_planner, per_mode["dmr"]))
    if "m17" in per_mode:
        host_plans["m17"] = load_m17().plan(Path("/"), m17_settings(load_m17(), per_mode["m17"]))
    digital = load_module("asr_net_digital_plan", DIGITAL_PLAN_PATH)
    for mode in ("ysf", "p25", "nxdn"):
        if mode in per_mode:
            host_plans[mode] = digital.plan(Path("/"), digital_settings(digital, mode, per_mode[mode]))
    config_path = provisioning_config_path("/etc/allscan-reimagined/config.json")
    config = json.loads(config_path.read_text()) if config_path.is_file() else {}
    active_mode, preserved = net_active_selection(config, list(per_mode))
    material = {"request": sanitized, "plans": {mode: item["digest"] for mode, item in host_plans.items()},
                "activeMode": active_mode, "preservedActiveMode": preserved}
    digest = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"ok": True, "schema": 1, "bridgeType": "net_bridge", "bridgeNode": 1999,
            "modes": list(per_mode), "activeMode": active_mode, "preservedActiveMode": preserved, "digest": digest}


def sync_net_ysf_custom_hosts(runner=subprocess.run) -> None:
    controller = "/usr/local/sbin/allscan-reimagined-ysf-bridge-control"
    synced = runner(
        [controller, "--sync-custom-hosts"],
        capture_output=True, text=True,
    )
    if synced.returncode:
        detail = (synced.stderr or synced.stdout).strip()[-500:]
        raise HelperError(f"Net Bridge YSF catalog activation failed: {detail}")


@contextmanager
def native_net_lock():
    path=Path("/run/lock/allscan-reimagined-net-bridge-mode.lock")
    fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    info=os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1 or info.st_mode & 0o022:
        os.close(fd)
        raise HelperError("Net Bridge mode lock is unsafe")
    with os.fdopen(fd,"a+") as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
        yield


def finish_native_net(journal):
    controller=HERE/"asr-net-bridge-mode-control.py"
    module=load_module("asr_native_net_completion",controller)
    return journal.finish_net(module.complete_native_install)


def recover_native_install():
    module=load_module("asr_native_recovery_journal",HERE/"asr-native-install-journal.py")
    with native_net_lock():
        rolled_back=False
        if module.pending():
            journal=module.Journal.open(Path("/"),module.Systemd())
            if journal.record["phase"]=="forward":
                evidence=finish_native_net(journal)
                return {"ok":True,"recovery":"verified-forward-completion",**evidence}
            kind=journal.record["kind"]
            journal.recover()
            rolled_back=True
            if kind!="beacon":
                return {"ok":True,"recovery":"verified-rollback"}
        marker=Path("/var/lib/allscan-reimagined/bridge-setup/beacon-fresh-pending.json")
        if marker.exists() or marker.is_symlink():
            installer=load_module("asr_native_beacon_reconciliation",BEACON_INSTALL_PATH)
            result=installer.reconcile_native_enrollment(Path("/"))
            if rolled_back:
                result["asrRollbackVerified"]=True
            return result
        return {"ok":True,"recovery":"verified-rollback" if rolled_back else "no-pending-transaction"}


def net_bridge_command(payload: dict[str, Any], apply: bool, *, durable=False) -> dict[str, Any]:
    if durable and apply:
        with native_net_lock():
            return _net_bridge_command(payload,apply,durable=True)
    return _net_bridge_command(payload,apply,durable=durable)


def _net_bridge_command(payload: dict[str, Any], apply: bool, *, durable=False) -> dict[str, Any]:
    preview = net_bridge_plan(payload)
    if not apply:
        return preview
    require_root()
    if payload.get("planDigest") != preview["digest"]:
        raise HelperError("Net Bridge preview is stale; preview again")
    per_mode = net_bridge_mode_payloads(payload)
    if durable:
        if len(per_mode)!=1:
            raise HelperError("Native recovery requires exactly one missing Net mode")
        journal_module=load_module("asr_native_net_journal",HERE/"asr-native-install-journal.py")
        config=json.loads(provisioning_config_path("/etc/allscan-reimagined/config.json").read_text())
        existing=journal_module.net_rows(config)
        mode=next(iter(per_mode))
        if mode in existing or existing and not any(row["mode"] == config.get("netBridgeMode") for row in existing.values()):
            raise HelperError("Native Net recovery requires a missing mode and an unambiguous selected backend")
    options={"durable":True} if durable else {}
    results = {}
    for mode in per_mode:
        request = per_mode[mode]
        if mode == "dmr":
            module = load_module("asr_net_dmr_apply_plan", DYNAMIC_DMR_PLAN_PATH)
            request["planDigest"] = module.plan(Path("/"), direct_dmr_settings(module, request))["digest"]
            results[mode] = direct_dmr_command(request, True, **options)
        elif mode == "m17":
            module = load_m17()
            request["planDigest"] = module.plan(Path("/"), m17_settings(module, request))["digest"]
            results[mode] = m17_command(request, True, **options)
        else:
            module = load_module(f"asr_net_{mode}_apply_plan", DIGITAL_PLAN_PATH)
            request["planDigest"] = module.plan(Path("/"), digital_settings(module, mode, request))["digest"]
            results[mode] = digital_command(request, mode, True, **options)
    if durable:
        journal=journal_module.Journal.open(Path("/"),journal_module.Systemd())
        if (journal.record["kind"]!=mode or journal.record["identity"]!=NET_MODE_IDS[mode]
                or journal.record["net"]!={"activeMode":preview["activeMode"],"preserved":preview["preservedActiveMode"]}):
            raise HelperError("Net installation journal does not match confirmed preview")
        result=next(iter(results.values()))
        if result.get("ok") is not True or not result.get("backup"):
            raise HelperError("Net installation did not return a verified backup")
        evidence=finish_native_net(journal)
        append_audit({"action":"net-bridge-install","bridgeId":"net_bridge","result":"ok"})
        return {**preview,"installed":True,"activationVerified":not evidence["inactive"],
                "inactiveProvisioningVerified":evidence["inactive"],"results":results}
    if "ysf" in per_mode:
        sync_net_ysf_custom_hosts()
    if preview["preservedActiveMode"]:
        config = json.loads(provisioning_config_path("/etc/allscan-reimagined/config.json").read_text())
        if net_active_selection(config, list(per_mode)) != (preview["activeMode"], True):
            raise HelperError("Existing active Net Bridge mode changed during provisioning")
        result = next(iter(results.values()))
        services = result.get("services") or [result.get("service")]
        if (result.get("ok") is not True or not result.get("backup") or not services
                or not all(isinstance(service, str) and service.endswith(".service") for service in services)):
            raise HelperError("Inactive Net Bridge installation evidence is incomplete")
        for service in services:
            state = subprocess.run(["systemctl", "show", "--property=ActiveState", "--property=UnitFileState", service],
                                   capture_output=True, text=True)
            fields = dict(line.split("=", 1) for line in state.stdout.splitlines() if "=" in line)
            if state.returncode or fields.get("ActiveState") != "inactive" or fields.get("UnitFileState") not in {"disabled", "static"}:
                raise HelperError("New inactive Net Bridge service did not remain safely stopped")
        append_audit({"action": "net-bridge-install", "bridgeId": "net_bridge", "result": "ok"})
        return {**preview, "installed": True, "inactiveProvisioningVerified": True, "results": results}
    controller = Path("/usr/local/sbin/allscan-reimagined-net-bridge-mode-control")
    if not controller.is_file() or controller.is_symlink():
        raise HelperError("Net Bridge lifecycle controller is unavailable")
    activated = subprocess.run([str(controller), "--mode", preview["activeMode"]], capture_output=True, text=True)
    if activated.returncode:
        raise HelperError(f"Net Bridge activation failed: {(activated.stderr or activated.stdout).strip()[-500:]}")
    append_audit({"action": "net-bridge-install", "bridgeId": "net_bridge", "result": "ok"})
    return {**preview, "installed": True, "results": results}


def rotate_registered_dmr_secrets(root: Path, bridge_id: str, replacements, *,
                                  systemd=None, restart=None) -> bool:
    """Update exact registered credentials and ownership in one durable transaction.

    Legacy directory-only ownership remains on its existing maintenance path.
    Never use a live file to legitimize an unregistered or altered credential.
    """
    lifecycle = load_module("asr_dmr_rotation_lifecycle", HERE / "asr-bridge-lifecycle.py")
    journal_module = load_module("asr_dmr_rotation_journal", HERE / "asr-native-install-journal.py")
    logical = str(lifecycle.MANIFEST_ROOT / (bridge_id + ".json"))
    path = journal_module.mapped(root, logical)
    if not path.exists():
        return False
    manifest = lifecycle.validate_manifest(lifecycle.read_json_regular(path, root_only=root == Path("/")))
    if manifest["mode"] != "dmr" or manifest["role"] != "net" or manifest["bridgeId"] != bridge_id:
        raise HelperError("DMR security update ownership does not match the selected Net bridge")
    entries = {e["path"]:e for e in manifest["ownedPaths"]}
    if not any(e["kind"] == "file" for e in entries.values()):
        return False
    pending = journal_module.mapped(root, str(lifecycle.PENDING_ROOT / (bridge_id + ".json")))
    if pending.exists() or pending.is_symlink():
        raise HelperError("Pending DMR deletion must be reconciled before changing credentials")
    rec = lifecycle.read_json_regular(journal_module.mapped(root,
        str(lifecycle.STATE_ROOT / "bridge-setup/installations" / (bridge_id + ".json"))),
        root_only=root == Path("/"))
    if (rec.get("creationId") != manifest["creationId"] or rec.get("bridgeId") != bridge_id
            or rec.get("role") != "net" or rec.get("lifecycleOwned") is not True):
        raise HelperError("DMR security update installation identity is inconsistent")
    owner = lifecycle.ownership_payload(bridge_id, manifest["creationId"])
    expected = {}
    for name, value, mode in replacements:
        name = str(name)
        target = journal_module.mapped(root, name)
        canonical = Path("/opt/allscan-reimagined-bridges") / bridge_id / "secrets"
        if Path(name).parent != canonical or Path(name).name not in {"master-password","tgif-static-token"}:
            raise HelperError("DMR credential target is outside its registered inventory")
        entry = entries.get(name)
        if not entry or entry["kind"] != "file" or name not in rec.get("ownedFiles", []):
            raise HelperError("DMR credential is not registered; reconcile before editing")
        data, metadata = journal_module.read_regular(target)
        if metadata["sha256"] != entry["sha256"] or metadata["uid"] != os.geteuid() or metadata["mode"] != mode:
            raise HelperError("DMR credential changed outside its registered maintenance path")
        for directory in (canonical, canonical.parent):
            marker = entries.get(str(directory))
            mapped_dir = journal_module.mapped(root, str(directory))
            if (not marker or marker["kind"] != "directory" or not mapped_dir.is_dir()
                    or mapped_dir.stat().st_uid != os.geteuid() or mapped_dir.stat().st_mode & 0o022
                    or lifecycle.read_json_regular(journal_module.mapped(root, marker["marker"]), root_only=root == Path("/")) != owner):
                raise HelperError("DMR credential directory provenance is unsafe")
        encoded = value.encode("ascii")
        entry["sha256"] = hashlib.sha256(encoded).hexdigest()
        expected[name] = (encoded, mode, metadata["uid"], metadata["gid"])
    # A token change invalidates prior confirmation evidence. Preserve the
    # target itself; never silently claim a new external membership.
    if any(Path(name).name == "tgif-static-token" for name, _, _ in replacements):
        runtime = Path("/opt/allscan-reimagined-bridges") / bridge_id / "tgif-run"
        confirmation = runtime / "static-membership.json"
        target = journal_module.mapped(root, str(confirmation))
        if target.exists() or target.is_symlink():
            entry = entries.get(str(runtime))
            if (not entry or entry["kind"] != "directory"
                    or lifecycle.read_json_regular(journal_module.mapped(root, entry["marker"]), root_only=root == Path("/")) != owner):
                raise HelperError("DMR membership evidence directory lacks registered provenance")
            data, info = journal_module.read_regular(target)
            if info["uid"] != os.geteuid() or info["mode"] != 0o600:
                raise HelperError("DMR membership evidence metadata is unsafe")
            evidence = json.loads(data)
            if (not isinstance(evidence,dict) or set(evidence)!={"schema","device","slot","talkgroup","confirmedEpoch"}
                    or evidence["schema"] != 1 or evidence["slot"] != 2
                    or any(type(evidence[k]) is not int or evidence[k] <= 0 for k in ("device","talkgroup","confirmedEpoch"))):
                raise HelperError("DMR membership evidence is not a recognized record")
            expected[str(confirmation)] = None
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    info = path.stat()
    expected[logical] = (manifest_bytes, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
    service = f"asr-dmr-mmdvm-{bridge_id}.service"
    needs_restart = any(Path(name).name == "master-password" for name, _, _ in replacements)
    journal = journal_module.Journal.prepare(root, "dmr", bridge_id, expected,
        (service,) if needs_restart else (), systemd=systemd)
    try:
        for name, output in expected.items():
            if output is None:
                journal.remove(name)
            else:
                journal.write(name, output[0])
        if needs_restart:
            journal.touch([service])
            restart(service)
        journal.commit()
    except Exception:
        journal.recover()
        raise
    return True


def dmr_security_update(payload: dict[str, Any]) -> dict[str, Any]:
    """Replace root-owned TGIF credentials for an installed DMR Net Bridge."""
    require_root()
    if set(payload) != {"bridgeId", "tgifPassword", "tgifStaticToken"}:
        raise HelperError("DMR security update contains unsupported fields")
    bridge_id = str(payload.get("bridgeId") or "")
    password = str(payload.get("tgifPassword") or "")
    token = str(payload.get("tgifStaticToken") or "")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", bridge_id):
        raise HelperError("DMR Net Bridge ID is invalid")
    if not password and not token:
        raise HelperError("Enter a replacement TGIF hotspot key or Static TG API token")
    if password and (len(password) > 128 or any(ord(ch) < 33 or ord(ch) > 126 for ch in password)):
        raise HelperError("Enter a valid TGIF hotspot key")
    if token and not re.fullmatch(r"TGIFSTG1\.[A-F0-9]{16}\.[A-F0-9]{16}\.[A-Za-z0-9_-]{16,4096}", token):
        raise HelperError("Paste the complete TGIF Static TG secret beginning with TGIFSTG1, not the short hexadecimal Token ID")

    config_path = provisioning_config_path("/etc/allscan-reimagined/config.json")
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HelperError("ASR bridge configuration is unavailable") from exc
    bridge = next((item for item in config.get("bridges", [])
                   if isinstance(item, dict) and item.get("id") == bridge_id), None)
    if not bridge or bridge.get("cardType") != "dmr_net" or not bridge.get("managedNetControl"):
        raise HelperError("The installed DMR Net Bridge was not found")
    expected_root = Path(DMR_RUNTIME_BASE) / bridge_id / "secrets"
    expected_token = expected_root / "tgif-static-token"
    # A non-empty configured path must match exactly so config cannot
    # redirect a root-owned credential write.
    token_logical = Path(str(bridge.get("tgifStaticTokenPath") or expected_token))
    if token and (not token_logical.is_absolute() or token_logical.parent != expected_root or token_logical.name != "tgif-static-token"):
        raise HelperError("The DMR Net Bridge token path is not trusted")
    secrets_to_write = []
    if password:
        # The direct runtime reads the hotspot key from master-password as
        # the asr-bridge service group, exactly as the installer writes it.
        secrets_to_write.append((expected_root / "master-password", password + "\n", 0o640))
    if token:
        secrets_to_write.append((token_logical, token, 0o600))
    if not container_recovery_context():
        journal_module = load_module("asr_dmr_security_journal", HERE / "asr-native-install-journal.py")
        def restart_registered(service):
            result = subprocess.run(["/usr/bin/systemctl", "try-restart", service],
                                    capture_output=True, text=True)
            if result.returncode:
                raise HelperError("DMR service restart failed; credential update rolled back")
        with native_net_lock(), setup_lock(Path("/run/lock/allscan-reimagined-managed-dmr-net-control.lock")), setup_lock(Path("/run/lock/allscan-reimagined-bridge-lifecycle.lock")):
            registered = rotate_registered_dmr_secrets(Path("/"), bridge_id, secrets_to_write,
                systemd=journal_module.Systemd(), restart=restart_registered)
        if registered:
            append_audit({"action": "dmr-security-update", "bridgeId": bridge_id, "result": "ok"})
            return {"ok": True, "bridgeId": bridge_id, "dmrNetworkId": str(bridge.get("dmrNetworkId") or ""),
                    "hotspotKeyUpdated": bool(password), "staticTokenUpdated": bool(token)}
    for logical, value, mode in secrets_to_write:
        path = provisioning_config_path(str(logical))
        # Existing installer directories must retain group traversal for the
        # asr-bridge service; individual credential files restrict access.
        if path.parent.exists():
            if path.parent.is_symlink() or not path.parent.is_dir():
                raise HelperError("The DMR Net Bridge credential directory is unsafe")
        else:
            secure_parent(path.parent, 0o750)
        if path.is_symlink():
            raise HelperError("The DMR Net Bridge credential path is unsafe")
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
        try:
            os.fchmod(fd, mode)
            if mode & 0o040:
                os.fchown(fd, 0, grp.getgrnam("asr-bridge").gr_gid)
            os.write(fd, value.encode("ascii"))
            os.fsync(fd)
            os.close(fd)
            fd = -1
            os.replace(temporary, path)
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    if password:
        # try-restart leaves an inactive (unselected) Net backend stopped.
        restarted = subprocess.run(
            ["/usr/bin/systemctl", "try-restart", f"asr-dmr-mmdvm-{bridge_id}.service"],
            capture_output=True, text=True,
        )
        if restarted.returncode:
            raise HelperError("TGIF credentials were saved, but the DMR bridge could not restart")
    append_audit({"action": "dmr-security-update", "bridgeId": bridge_id, "result": "ok"})
    return {"ok": True, "bridgeId": bridge_id, "dmrNetworkId": str(bridge.get("dmrNetworkId") or ""),
            "hotspotKeyUpdated": bool(password), "staticTokenUpdated": bool(token)}


def bridge_renumber(payload: dict[str, Any], apply: bool) -> dict[str, Any]:
    """Change several bridge node numbers in one safe step (issue 866)."""
    require_root()
    module = load_module("asr_bridge_renumber", HERE / "asr-bridge-renumber.py")
    request = {"operation": "apply" if apply else "plan", **payload}
    try:
        result = module.run(request)
    except (module.RenumberError, ValueError) as exc:
        raise HelperError(str(exc)) from exc
    append_audit({"action": "bridge-renumber" if apply else "bridge-renumber-plan",
                  "bridgeId": ",".join(sorted(result.get("moves", {}))) or "none", "result": "ok"})
    return result


def net_bridge_reset(payload: dict[str, Any],
                     controller: Path = Path("/usr/local/sbin/allscan-reimagined-net-bridge-mode-control"),
                     runner=subprocess.run) -> dict[str, Any]:
    """Reset only the installed Net Bridge runtime and preserve configuration."""
    require_root()
    if payload != {"confirmation": "RESET NET BRIDGE"}:
        raise HelperError("Net Bridge reset confirmation is invalid")
    if not controller.is_file() or controller.is_symlink():
        raise HelperError("Net Bridge lifecycle controller is unavailable")
    reset = runner([str(controller), "--reset-runtime"], capture_output=True, text=True)
    try:
        result = json.loads(reset.stdout or reset.stderr)
    except json.JSONDecodeError as exc:
        raise HelperError("Net Bridge reset returned an invalid response") from exc
    if reset.returncode or not isinstance(result, dict) or not result.get("ok"):
        detail = str(result.get("error") if isinstance(result, dict) else "")
        raise HelperError(detail or "Net Bridge reset failed")
    append_audit({"action": "net-bridge-reset", "bridgeId": "net_bridge", "result": "ok"})
    return result


def dmr_diagnose(payload: dict[str, Any], runner=subprocess.run,
                 runtime_base: Path = Path(DMR_RUNTIME_BASE),
                 state_root: Path = STATE_ROOT) -> dict[str, Any]:
    """Collect bounded, read-only direct DMR runtime evidence without returning secrets."""
    if set(payload) != {"bridgeId"}:
        raise HelperError("DMR diagnostics require only a bridge ID")
    bridge_id = str(payload.get("bridgeId") or "")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", bridge_id):
        raise HelperError("DMR diagnostic bridge ID is invalid")
    runtime = runtime_base / bridge_id
    record = state_root / f"{bridge_id}.json"
    services = [f"asr-dmr-{part}-{bridge_id}.service"
                for part in ("vocoder", "mmdvm", "analog", "admin")]
    service_states: list[dict[str, Any]] = []
    for service in services:
        shown = runner([
            "/usr/bin/systemctl", "show", service,
            "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus",
            "--no-pager",
        ], capture_output=True, text=True, timeout=5)
        values = dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line)
        if values.get("LoadState", "not-found") == "not-found":
            continue
        service_states.append({
            "service": service, "loadState": values.get("LoadState", "unknown"),
            "activeState": values.get("ActiveState", "unknown"),
            "subState": values.get("SubState", "unknown"),
            "result": values.get("Result", "unknown"),
            "execMainStatus": int(values.get("ExecMainStatus", "0"))
                if values.get("ExecMainStatus", "0").isdigit() else None,
        })
    authentication_failure = False
    tgif_units = [item["service"] for item in service_states if "-mmdvm-" in item["service"]]
    for service in tgif_units:
        journal = runner([
            "/usr/bin/journalctl", "--no-pager", "--quiet", "-n", "40",
            "-o", "cat", "-u", service,
        ], capture_output=True, text=True, timeout=5)
        text = (journal.stdout + "\n" + journal.stderr).lower()
        if re.search(r"auth(?:entication)? failed|login failed|invalid (?:password|key)|access denied", text):
            authentication_failure = True
            break
    runtime_files = runtime.is_dir() and any(runtime.iterdir())
    if not runtime_files:
        classification = "missing_runtime_files"
    elif not service_states:
        classification = "missing_systemd_services"
    elif authentication_failure:
        classification = "tgif_authentication_failure"
    elif any(item["activeState"] == "failed" or item["result"] == "failed"
             for item in service_states):
        classification = "service_startup_failure"
    elif not any(item["activeState"] == "active" for item in service_states):
        classification = "runtime_services_inactive"
    else:
        classification = "runtime_present"
    result = {
        "ok": True, "readOnly": True, "bridgeId": bridge_id,
        "classification": classification, "runtimePresent": runtime_files,
        "ownershipRecordPresent": record.is_file(), "services": service_states,
        "tgifAuthenticationFailureDetected": authentication_failure,
    }
    return result


def zello_retirement_command(payload: dict[str, Any], apply: bool) -> dict[str, Any]:
    """Separate explicit removal; never use generic bridge-card deletion."""
    require_root()
    expected_keys={"bridgeId","planDigest","confirmation"} if apply else {"bridgeId"}
    if set(payload)!=expected_keys or payload.get("bridgeId")!="zello":
        raise HelperError("invalid Zello retirement request")
    digest=None
    if apply:
        digest=payload["planDigest"]
        if (not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest)
                or payload["confirmation"]!="REMOVE ZELLO"):
            raise HelperError("Zello retirement requires confirmation and a current preview")
    planner=load_module("asr_setup_zello_plan",ZELLO_PLAN_PATH)
    legacy=load_module("asr_setup_zello_install",ZELLO_INSTALL_PATH)
    isolated=load_module("asr_setup_zello_isolated",HERE/"asr-bridge-setup-zello-isolated.py")
    try:
        result=isolated.retirement_host(planner,legacy,expected_digest=digest)
    except getattr(isolated,"RetirementRefused",()) as refused:
        raise HelperError(str(refused)) from None
    except Exception:
        if ZELLO_PENDING_RETIREMENT.exists() or ZELLO_PENDING_RETIREMENT.is_symlink():
            raise HelperError("Zello removal stopped part-way and was not finished. Zello is stopped, and what it "
                              "left behind is kept safe. Ask your node administrator to resume the removal; "
                              "nothing else will be deleted.") from None
        raise HelperError("Zello was not removed and nothing was changed: its files or settings are not exactly "
                          "what ASR installed. Check removal again; if this repeats, ask your node administrator.") from None
    if not apply:
        # Do not expose private ownership metadata or file hashes to the browser.
        return {k:result[k] for k in ("bridgeId","bridgeNode","service","ownedFiles","leftoverFiles","preserve","digest") if k in result}
    return {"ok":True,"retired":True,"bridgeId":result["bridgeId"],"bridgeNode":result["bridgeNode"]}


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("command", choices=(
        "validate", "backup", "m17-plan", "m17-install",
        "p25-plan", "p25-install", "nxdn-plan", "nxdn-install",
        "ysf-plan", "ysf-install", "dstar-plan", "dstar-install", "ambe-sticks", "endpoint-inventory", "dmr-plan", "dmr-install",
        "dmr-diagnose",
        "zello-plan", "zello-install", "beacon-plan", "beacon-install", "beacon-control", "beacon-lifecycle",
        "zello-retire-plan", "zello-retire",
        "net-bridge-plan", "net-bridge-install",
        "net-bridge-reset", "bridge-renumber-plan", "bridge-renumber",
        "dmr-security-update", "recover-native-install", "prepare-native-runtime",
    ))
    result.add_argument("--native-recovery", action="store_true")
    return result


@contextmanager
def coordinated_setup(args,payload):
    marker=Path("/etc/asr-maintenance/maintenance-writers-enrolled")
    if not os.path.lexists(marker):
        yield lambda result:None
        return
    fixed=Path("/etc/allscan-reimagined/container-provisioning.json")
    if os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE")!=str(fixed) or args.native_recovery:
        raise HelperError("Direct setup requires the fixed enrolled Virtual profile")
    for name in ("asr-maintenance-writer.py","asr-provisioning-backend.py"):
        path=HERE/name
        for item in (path,*path.parents):
            info=item.lstat()
            expected=stat.S_ISREG if item==path else stat.S_ISDIR
            if (not expected(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022
                    or (item==path and info.st_nlink!=1)):
                raise HelperError("Untrusted setup maintenance module")
    writer=runpy.run_path(str(HERE/"asr-maintenance-writer.py"))
    if not writer["enrolled"]():
        raise HelperError("Setup maintenance enrollment changed")
    backend=load_module("asr_setup_enrolled_backend",HERE/"asr-provisioning-backend.py")
    profile=backend.load_profile(fixed)
    if (profile is None or profile.web_container!="allscan-reimagined-layered-allscan-1"
            or profile.asterisk_container!="allstarlink3"):
        raise HelperError("Unexpected setup maintenance profile")
    backend.validate_active_profile(profile)
    with writer["setup_admission"](writer["trusted_core"](),args.command,payload) as finish:
        def verify(result):
            if args.command.endswith("-install") and result.get("ok") is True:
                backend.refresh_watch_snapshots(profile)
            finish(result)
        yield verify


def main() -> int:
    args = parser().parse_args()
    try:
        if args.native_recovery and (args.command not in {"beacon-install","dmr-install","ysf-install","p25-install","nxdn-install","m17-install","net-bridge-install"} or container_recovery_context()):
            raise HelperError("Unsupported native recovery installation command")
        if args.command == "recover-native-install":
            require_root()
            if args.native_recovery or container_recovery_context():
                raise HelperError("Native recovery requires a native root administrator")
            LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
            with setup_lock():
                result=recover_native_install()
                print(json.dumps(result))
                return 0 if result.get("ok") is True else 1
        payload = read_request()
        if args.command == "endpoint-inventory":
            # Read-only and argument-free: the browser cannot steer what runs.
            if payload or args.native_recovery:
                raise HelperError("Unsupported endpoint inventory request")
            print(json.dumps({"ok": True, "inventory": endpoint_inventory()}))
            return 0
        if args.command == "ambe-sticks":
            # Read-only: the USB AMBE sticks plugged into this host, by stable name.
            if payload or args.native_recovery:
                raise HelperError("Unsupported AMBE stick list request")
            print(json.dumps({"ok": True, "sticks": ambe_sticks()}))
            return 0
        if (args.native_recovery and args.command in {"dmr-install", "ysf-install", "p25-install", "nxdn-install", "m17-install"}
                and str(payload.get("bridgeRole") or "standard") != "standard"):
            raise HelperError("Native Net recovery requires net-bridge-install")
        request_id = str(payload.pop("_requestId", ""))
        if request_id and not re.fullmatch(r"[a-zA-Z0-9._:-]{8,48}", request_id):
            raise HelperError("setup request identifier is invalid")
        if args.command == "validate":
            result = validate(payload)
        else:
            require_root()
            LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
            with coordinated_setup(args,payload) as verify, setup_lock():
                if not container_recovery_context():
                    journal_module = load_module("asr_native_setup_journal", HERE / "asr-native-install-journal.py")
                    if journal_module.pending():
                        raise HelperError("Unfinished native bridge installation; administrator recovery required")
                beacon_update_pending = Path("/var/lib/allscan-reimagined-beacon-runtime-update/pending.json")
                if args.command in ("beacon-install", "beacon-lifecycle") and (
                        beacon_update_pending.exists() or beacon_update_pending.is_symlink()):
                    raise HelperError("unfinished automatic Beacon update; administrator recovery required")
                if ZELLO_PENDING_RETIREMENT.exists() or ZELLO_PENDING_RETIREMENT.is_symlink():
                    raise HelperError("unfinished isolated Zello retirement; administrator recovery required")
                if args.command == "prepare-native-runtime":
                    if container_recovery_context() or set(payload)!={"mode"} or payload["mode"] not in {"dmr","ysf","p25","nxdn"}:
                        raise HelperError("Unsupported native prerequisite request")
                    source=load_module("asr_native_recovery_source",DIGITAL_SOURCE_PATH)
                    prepare_digital_stage(source,payload["mode"])
                    recovery_stage(source,payload["mode"])
                    result={"ok":True,"mode":payload["mode"],"prepared":True}
                elif args.command == "backup":
                    result = backup(payload)
                elif args.command == "m17-plan":
                    result = m17_command(payload, False)
                elif args.command == "m17-install":
                    result = m17_command(payload, True, durable=args.native_recovery)
                elif args.command in ("net-bridge-plan", "net-bridge-install"):
                    result = net_bridge_command(payload, args.command == "net-bridge-install", durable=args.native_recovery)
                elif args.command == "net-bridge-reset":
                    result = net_bridge_reset(payload)
                elif args.command in ("bridge-renumber-plan", "bridge-renumber"):
                    result = bridge_renumber(payload, args.command == "bridge-renumber")
                elif args.command == "dmr-security-update":
                    result = dmr_security_update(payload)
                elif args.command in ("dmr-plan", "dmr-install"):
                    if args.command == "dmr-install":
                        append_audit({"action": "dmr-install", "bridgeId": str(payload.get("bridgeId") or ""),
                                      "requestId": request_id, "result": "started"})
                    result = dmr_command(payload, args.command == "dmr-install", durable=args.native_recovery)
                elif args.command == "dmr-diagnose":
                    result = dmr_diagnose(payload)
                elif args.command == "beacon-plan":
                    planner = load_module("asr_setup_beacon_plan", BEACON_PLAN_PATH)
                    result = planner.plan(Path("/"), payload)
                    append_audit({"action": "beacon-plan", "bridgeId": "beacon", "result": "ok"})
                elif args.command == "beacon-lifecycle":
                    installer = load_module("asr_setup_beacon_lifecycle", BEACON_INSTALL_PATH)
                    result = installer.lifecycle(Path("/"), payload, manage_services=True)
                    append_audit({"action": "beacon-lifecycle", "bridgeId": "beacon", "operation": payload.get("operation"), "result": "ok"})
                elif args.command == "beacon-control":
                    adapter = load_module("asr_beacon_control", HERE / "asr-beacon-control.py")
                    if payload.get("verb") in ("connect", "disconnect"):
                        with adapter.transport_lock():
                            result = adapter.control(payload)
                    else:
                        result = adapter.control(payload)
                    append_audit({"action": "beacon-control", "bridgeId": "beacon", "verb": payload.get("verb"), "result": "ok"})
                elif args.command == "beacon-install":
                    installer = load_module("asr_setup_beacon_install", BEACON_INSTALL_PATH)
                    result = installer.install(Path("/"), payload, manage_services=True, durable=args.native_recovery)
                    append_audit({"action": "beacon-install", "bridgeId": "beacon", "result": "ok"})
                elif args.command in ("zello-plan", "zello-install"):
                    result = zello_command(payload, args.command == "zello-install")
                elif args.command in ("zello-retire-plan","zello-retire"):
                    result = zello_retirement_command(payload,args.command=="zello-retire")
                else:
                    mode, operation = args.command.split("-", 1)
                    result = digital_command(payload, mode, operation == "install", durable=args.native_recovery)
                verify(result)
        print(json.dumps(result, sort_keys=True))
        return 0
    except (HelperError, OSError, ValueError, Exception) as exc:
        message = str(exc)
        if 'args' in locals() and args.command in ("beacon-install", "beacon-lifecycle"):
            # Never return a subprocess exception or vendor output containing argv.
            secret = locals().get("payload", {}).get("linkKey")
            if isinstance(secret, str) and secret:
                message = message.replace(secret, "[redacted]")
            message = re.sub(r"QL1-[A-Za-z0-9_-]+", "[redacted]", message)
        diagnostic: dict[str, Any] = {"stage": "privileged_helper_failure"}
        if 'args' in locals() and args.command == "dmr-install":
            lowered = message.lower()
            if "service" in lowered or "systemctl" in lowered or "active" in lowered:
                diagnostic["stage"] = "service_startup_failure"
            elif "auth" in lowered or "credential" in lowered or "hotspot key" in lowered:
                diagnostic["stage"] = "tgif_authentication_failure"
            elif "runtime" in lowered or "managed file" in lowered:
                diagnostic["stage"] = "runtime_installation_failure"
            try:
                append_audit({"action": "dmr-install", "bridgeId": str(locals().get("payload", {}).get("bridgeId") or ""),
                              "requestId": locals().get("request_id", ""),
                              "result": "failed", "stage": diagnostic["stage"]})
            except Exception:
                pass
        print(json.dumps({"ok": False, "error": message, "diagnostic": diagnostic}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
