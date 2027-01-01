#!/usr/bin/env python3
"""Discover and install the optional container-host provisioning boundary."""
from __future__ import annotations

import argparse
import ctypes.util
import grp
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEST = Path("/usr/local/libexec/allscan-reimagined")
PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
SOCKET_UNIT = Path("/etc/systemd/system/allscan-reimagined-container-provisioning.socket")
SERVICE_UNIT = Path("/etc/systemd/system/allscan-reimagined-container-provisioning@.service")
ASTERISK_SOCKET_UNIT = Path("/etc/systemd/system/allscan-reimagined-container-asterisk.socket")
ASTERISK_SERVICE_UNIT = Path("/etc/systemd/system/allscan-reimagined-container-asterisk@.service")
UPDATE_SERVICE_UNIT = Path("/etc/systemd/system/allscan-reimagined-container-update@.service")
ECHOLINK_SERVICE_UNIT = "allscan-reimagined-echolink-docker-641890.service"
ECHOLINK_SERVICE_DEST = Path("/usr/local/libexec/asr-echolink-docker-641890")
ECHOLINK_WATCHDOG = "allscan-reimagined-echolink-watchdog-641890"
ECHOLINK_WATCHDOG_DEST = Path("/usr/local/libexec/asr-echolink-watchdog-641890")
ECHOLINK_WATCHDOG_SCRIPT = "asr-echolink-docker-watchdog.sh"
ECHOLINK_SERVICE_FILES = (
    "asr-echolink-session-identity.py", "asr-echolink-docker-transport.py",
    "asr-echolink-docker-feed-writer.py", "asr-echolink-docker-service.py",
)
SOCKET_TMPFILES = Path("/etc/tmpfiles.d/allscan-reimagined-container-provisioning.conf")

# Bump only with a qualified migration for changes to the updater's host
# infrastructure contract (worker sandbox, recovery service, tmpfiles).
HOST_UPDATER_INFRASTRUCTURE_SCHEMA = 2
HOST_FILES = (
    "asr-provisioning-backend.py", "asr-container-host-broker.py",
    "asr-container-updater.py", "asr-updater.py",
    "asr-container-netns-exec.py", "asr-container-systemctl.py",
    "asr-container-asterisk.py", "asr-container-bridge-recovery.py",
    "asr-container-standard-link.py", "asr-fixed-bridge-recovery.py", "asr-node-diagnostics.py", "asr-bridge-setup-core.py",
    "asr-m17-hosts-update.py",
    "asr-bridge-setup-m17.py", "asr-bridge-setup-helper.py",
    "asr-bridge-runtime-sources.py", "asr-bridge-setup-digital.py",
    "asr-bridge-setup-digital-render.py", "asr-bridge-setup-digital-install.py",
    "asr-ambe-usb-server.py",
    "asr-bridge-endpoint-collisions.py", "asr-bridge-lifecycle.py", "asr-bridge-renumber.py",
    "asr-bridge-setup-dmr.py", "asr-bridge-setup-dmr-render.py", "asr-bridge-setup-dmr-install.py",
    "asr-dmr-standalone-admin-adapter.py",
    "asr-dmr-net-networks.py",
    "asr_kick_admin.py", "asr-bridge-kick-filter.py", "asr-bridge-kick-filter-setup.py",
    "asr-host-bridge-clients.py",
    "asr-maintenance-coordinator.py",
    "asr-maintenance-adapters.py",
    "asr-maintenance-writer.py",
    "asr-maintenance-reboot-proof.py",
    "asr-maintenance-m17-adapter.py",
    "asr-maintenance-m17-proof.py",
    "asr-maintenance-status.py",
    "asr-echolink-setup.py", "asr-container-zello-dashboard.py", "asr-zello-session-patch.py",
    "asr-bridge-setup-zello.py", "asr-bridge-setup-zello-install.py", "asr-bridge-setup-zello-isolated.py",
)
CONTROL_FILES = (
    "asr-bridge-control.py",
    "asr-managed-dmr-net-control.py", "asr-ysf-bridge-control.py",
    "asr-p25-bridge-control.py", "asr-nxdn-bridge-control.py",
    "asr-m17-bridge-control.py", "asr-m17-usrp-connector.py",
    "asr-net-bridge-mode-control.py",
)
SUPPORT_FILES = ("asr_bridge_status.py",)
# Zello's isolated runtime pair (Docker nodes, #891): staged only; the Zello
# installer provisions the account, unit and firewall when an admin applies it.
ZELLO_ISOLATED_FILES = (
    "asr-zello-service-manager.py", "asr-zello-service-peer.py", "asr-zello-channel-proxy.py",
    "asr-zello-channel-adapter.py", "asr-zello-dashboard-stage.py", "asr-zello-namespace-transport.py",
    "asr-zello-usrp-adapter.py", "asr-zello-runtime-supervisor.py", "asr-zello-docker-pair.py",
    "asr-zello-pair-lifecycle.py", "asr-zello-egress.py",
)
ZELLO_UNIT = "allscan-reimagined-zello-isolated.service"
SERVICE_USER = "asr-bridge"
DOCKER_STATE_DIRECTORIES = (
    Path("/var/cache/allscan-reimagined/docker-home"),
    Path("/var/cache/allscan-reimagined/docker-config"),
    Path("/var/cache/allscan-reimagined/buildx"),
    Path("/var/cache/allscan-reimagined/container-updates"),
    Path("/var/backups/allscan-reimagined-container"),
    Path("/var/lib/allscan-reimagined/container-updates"),
)


def backend():
    spec = importlib.util.spec_from_file_location("asr_backend_installer", HERE / "asr-provisioning-backend.py")
    if not spec or not spec.loader:
        raise RuntimeError("backend module unavailable")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module


def atomic(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content); handle.flush(); os.fchmod(handle.fileno(), mode); os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def atomic_bytes(path: Path, content: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content); handle.flush(); os.fchmod(handle.fileno(), mode); os.fsync(handle.fileno())
        os.chown(temporary, 0, 0); os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def refresh_dmr_bridge_proxies(runtime_root: Path, source: Path) -> list[str]:
    """Replace stale per-bridge TGIF proxy copies with the shipped proxy.

    The DMR installer copies the proxy into each bridge when it is created, so
    without this an update never reaches existing bridges (Beta 8.9.6: Net
    Bridge Disconnect could not be confirmed by a proxy that predated 8.9.1).
    Owner, group and mode are kept; running proxies pick it up on restart.
    Returns the bridge IDs whose copy changed."""
    data = source.read_bytes()
    changed = []
    if not runtime_root.is_dir() or runtime_root.is_symlink():
        return changed
    for bridge_dir in sorted(runtime_root.iterdir()):
        mmdvm = bridge_dir / "mmdvm"
        target = mmdvm / "asr-tgif-dmr-proxy.py"
        if (bridge_dir.is_symlink() or mmdvm.is_symlink() or target.is_symlink()
                or not target.is_file()):
            continue
        if target.read_bytes() == data:
            continue
        info = target.stat()
        atomic_bytes(target, data, info.st_mode & 0o7777)
        os.chown(target, info.st_uid, info.st_gid)
        changed.append(bridge_dir.name)
    return changed


def refresh_echolink_service(source: Path, dest: Path = ECHOLINK_SERVICE_DEST,
                             run=subprocess.run, sleep=time.sleep, owner: int = 0) -> list[str]:
    """Bring an already installed EchoLink identity service up to this version.

    Its own installer only places a new, inactive service, so an update never
    reached a running one. Never install, enable or re-arm it here. Files that
    differ from the recorded installation are left for review. The service is
    restarted only if it was running, and the old files return if that fails.
    Returns the names of the replaced files."""
    if not os.path.lexists(dest):
        return []
    info = dest.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
        raise RuntimeError("EchoLink service directory is unsafe")

    def trusted(path: Path) -> bytes:
        item = path.lstat()
        if (not stat.S_ISREG(item.st_mode) or item.st_uid != owner
                or item.st_nlink != 1 or item.st_mode & 0o022):
            raise RuntimeError(f"EchoLink service file is unsafe: {path.name}")
        return path.read_bytes()

    recorded = dest / "installed-sha256.json"
    old_record = trusted(recorded)
    manifest = json.loads(old_record)
    old, new = {}, {}
    for name in ECHOLINK_SERVICE_FILES:
        content = trusted(dest / name)
        if manifest.get(name) != hashlib.sha256(content).hexdigest():
            raise RuntimeError(f"EchoLink service file was changed after installation: {name}")
        shipped = (source / name).read_bytes()
        if shipped != content:
            old[name], new[name] = content, shipped
    if not new:
        return []

    def active() -> bool:
        state = run(["systemctl", "show", ECHOLINK_SERVICE_UNIT, "--property=ActiveState", "--value"],
                    capture_output=True, text=True, check=True, timeout=10)
        return state.stdout.strip() == "active"

    def place(files: dict[str, bytes], record: bytes) -> None:
        for name, content in files.items():
            atomic_bytes(dest / name, content, 0o644)
        atomic_bytes(recorded, record, 0o600)

    was_active = active()
    if was_active:
        run(["systemctl", "stop", ECHOLINK_SERVICE_UNIT], check=True, timeout=60)
    try:
        place(new, json.dumps({**manifest, **{name: hashlib.sha256(content).hexdigest()
                                              for name, content in new.items()}},
                              sort_keys=True).encode() + b"\n")
        if was_active:
            run(["systemctl", "start", ECHOLINK_SERVICE_UNIT], check=True, timeout=60)
            # It waits up to a minute for the containers, then fails closed.
            for _ in range(15):
                sleep(5)
                if not active():
                    raise RuntimeError("EchoLink identity service did not stay running")
    except BaseException:
        run(["systemctl", "stop", ECHOLINK_SERVICE_UNIT], check=False, timeout=60)
        place(old, old_record)
        if was_active:
            run(["systemctl", "start", ECHOLINK_SERVICE_UNIT], check=False, timeout=60)
        raise
    return sorted(new)


def install_echolink_watchdog(source: Path, service: Path = ECHOLINK_SERVICE_DEST,
                              dest: Path = ECHOLINK_WATCHDOG_DEST,
                              units: Path = Path("/etc/systemd/system"), run=subprocess.run) -> bool:
    """Restart an installed EchoLink identity service after a failure."""
    if not os.path.lexists(service):
        return False
    ops = source.parent / "ops" / "talker-authority"
    dest.mkdir(mode=0o755, exist_ok=True)
    atomic_bytes(dest / ECHOLINK_WATCHDOG_SCRIPT,
                 (source / ECHOLINK_WATCHDOG_SCRIPT).read_bytes(), 0o755)
    for suffix in ("service", "timer"):
        name = f"{ECHOLINK_WATCHDOG}.{suffix}"
        atomic_bytes(units / name, (ops / name).read_bytes(), 0o644)
    run(["systemctl", "daemon-reload"], check=True, timeout=30)
    run(["systemctl", "enable", "--now", f"{ECHOLINK_WATCHDOG}.timer"], check=True, timeout=30)
    return True


def profile_json(profile) -> str:
    return json.dumps({
        "schema": 1, "backend": "container-host",
        "webContainer": profile.web_container,
        "asteriskContainer": profile.asterisk_container,
        "asteriskConfig": str(profile.asterisk_config),
        "asrConfig": str(profile.asr_config), "clientUid": profile.client_uid,
        "clientGid": profile.client_gid,
        "hostProc": str(profile.host_proc),
        "runtimeHostRoot": str(profile.runtime_host_root),
    }, indent=2, sort_keys=True) + "\n"


def install_m17_runtime() -> None:
    if ctypes.util.find_library("codec2"):
        return
    release = {}
    for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            release[key] = value.strip().strip('"')
    distro = release.get("ID")
    version = release.get("VERSION_ID", "")
    package = None
    if distro == "debian":
        package = {"12": "libcodec2-1.0", "13": "libcodec2-1.2"}.get(version.split(".", 1)[0])
    elif distro == "ubuntu" and (version == "26.04" or version.startswith("26.04.")):
        package = "libcodec2-1.2"
    if package is None:
        raise RuntimeError("M17 host runtime requires Debian 12/13 or Ubuntu 26.04 libcodec2")
    result = subprocess.run(
        ["apt-get", "install", "-y", "-qq", "--no-install-recommends",
         "--no-upgrade", "--no-remove", package], capture_output=True, text=True,
        env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
    )
    if result.returncode or not ctypes.util.find_library("codec2"):
        raise RuntimeError(f"M17 codec runtime installation failed: {result.stderr[-500:]}")


def dstar_runtime_wanted(profile, stage_root: Path,
                         serial_root: Path = Path("/dev/serial/by-id")) -> bool:
    """Prepare D-Star only where a USB AMBE stick could be used.

    Building DStarGateway is slow, so hosts without any USB serial device,
    D-Star bridge or earlier D-Star runtime skip it.
    """
    if (stage_root / "dstar").is_dir():
        return True
    try:
        if any(serial_root.iterdir()):
            return True
    except OSError:
        pass
    try:
        config = json.loads((profile.asr_config / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    bridges = config.get("bridges") if isinstance(config, dict) else None
    return isinstance(bridges, list) and any(
        isinstance(item, dict) and str(item.get("mode", "")).lower() == "dstar" for item in bridges)


def ensure_service_account() -> None:
    try:
        account = pwd.getpwnam(SERVICE_USER)
    except KeyError:
        subprocess.run(["groupadd", "--system", SERVICE_USER], check=True)
        subprocess.run(["useradd", "--system", "--no-create-home",
                        "--shell", "/usr/sbin/nologin", "--gid", SERVICE_USER,
                        SERVICE_USER], check=True)
        account = pwd.getpwnam(SERVICE_USER)
    group = grp.getgrnam(SERVICE_USER)
    if account.pw_uid == 0 or account.pw_gid != group.gr_gid:
        raise RuntimeError("container bridge service account is unsafe")


def ensure_zello_account() -> None:
    """Dedicated locked identity for the isolated Zello service (root step only;
    the broker sandbox cannot edit /etc/passwd). Never reuses or deletes one."""
    name = "asr-zello-isolated"
    try:
        pwd.getpwnam(name)
        return
    except KeyError:
        pass
    try:
        grp.getgrnam(name)
    except KeyError:
        subprocess.run(["/usr/sbin/useradd", "--system", "--user-group", "--no-create-home",
                        "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin", name],
                       check=True, capture_output=True, timeout=30)
    else:
        raise RuntimeError("orphaned Zello service group requires administrator review")


def migrate_managed_log_ownership(account: pwd.struct_passwd) -> None:
    """Allow the dedicated service account to resume its own pre-migration logs."""
    log_root = Path("/var/log/mmdvm")
    allowed = re.compile(
        r"(?:YSFGateway|P25Gateway|NXDNGateway|MMDVM_Bridge)_[a-z][a-z0-9_-]{1,31}-[0-9]{4}-[0-9]{2}-[0-9]{2}\.log"
    )
    for candidate in log_root.iterdir():
        if not allowed.fullmatch(candidate.name):
            continue
        info = candidate.lstat()
        if (not candidate.is_file() or candidate.is_symlink() or info.st_nlink != 1
                or info.st_uid not in {0, account.pw_uid}):
            raise RuntimeError(f"managed bridge log is unsafe: {candidate.name}")
        os.chown(candidate, account.pw_uid, account.pw_gid)
        os.chmod(candidate, 0o640)


def ensure_runtime_root(path: Path) -> None:
    current = Path("/")
    for component in path.parts[1:]:
        current /= component
        if current.exists() and current.is_symlink():
            raise RuntimeError("container runtime root contains a symbolic link")
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != 0:
        raise RuntimeError("container runtime root is unsafe")
    os.chown(path, 0, 0)
    os.chmod(path, 0o755)


def ensure_private_root_directories(paths: tuple[Path, ...]) -> None:
    """Create root-only state without accepting links or unsafe ancestors."""
    for path in paths:
        current = Path("/")
        for component in path.parts[1:]:
            current /= component
            if current.exists():
                info = current.lstat()
                if current.is_symlink() or not current.is_dir():
                    raise RuntimeError(f"private state path contains an unsafe component: {path}")
                if info.st_uid != 0 or info.st_mode & 0o022:
                    raise RuntimeError(f"private state path has an unsafe ancestor: {path}")
        if path.exists() and (not path.is_dir() or path.stat().st_uid != 0):
            raise RuntimeError(f"private state directory is unsafe: {path}")
        path.mkdir(parents=True, exist_ok=True)
        os.chown(path, 0, 0)
        os.chmod(path, 0o700)


def mqtt_secrets_metadata_is_safe(file_info, parent_info, profile) -> bool:
    legacy_owner = file_info.st_uid == profile.client_uid and file_info.st_gid == profile.client_gid
    parent_group_safe = not (parent_info.st_mode & 0o020) or parent_info.st_gid == profile.client_gid
    return (
        stat.S_ISREG(file_info.st_mode)
        and file_info.st_nlink == 1
        and stat.S_IMODE(file_info.st_mode) == 0o600
        and (file_info.st_uid == 0 or legacy_owner)
        and stat.S_ISDIR(parent_info.st_mode)
        and parent_info.st_uid == 0
        and not parent_info.st_mode & 0o002
        and parent_group_safe
    )


def normalize_mqtt_secrets(profile) -> None:
    """Atomically migrate the exact legacy web-owned credential file to root."""
    path = profile.asr_config / "bridge-mqtt-secrets.json"
    if not path.exists() and not path.is_symlink():
        return
    parent = path.parent
    parent_info = parent.lstat()
    if parent.is_symlink():
        raise RuntimeError("MQTT credential directory is unsafe")
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(parent, directory_flags)
    descriptor = -1
    try:
        descriptor = os.open(path.name, file_flags, dir_fd=directory_fd)
        info = os.fstat(descriptor)
        if not mqtt_secrets_metadata_is_safe(info, parent_info, profile):
            raise RuntimeError("existing MQTT credential file is unsafe")
        with os.fdopen(os.dup(descriptor), "rb") as handle:
            content = handle.read(1_048_577)
        if len(content) > 1_048_576:
            raise RuntimeError("existing MQTT credential file is unsafe")
        try:
            payload = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("existing MQTT credential file is invalid") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("bridges"), dict):
            raise RuntimeError("existing MQTT credential file is invalid")
        atomic_bytes(path, content, 0o600)
        migrated = path.lstat()
        if (path.is_symlink() or not path.is_file() or migrated.st_uid != 0
                or migrated.st_gid != 0 or migrated.st_nlink != 1
                or stat.S_IMODE(migrated.st_mode) != 0o600):
            raise RuntimeError("MQTT credential ownership migration failed")
    except OSError as exc:
        raise RuntimeError("existing MQTT credential file is unsafe") from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        os.close(directory_fd)


def mosquitto_credential_metadata_is_safe(file_info, mosquitto_uid: int,
                                           mosquitto_gid: int) -> bool:
    return (
        stat.S_ISREG(file_info.st_mode)
        and file_info.st_nlink == 1
        and stat.S_IMODE(file_info.st_mode) == 0o640
        and file_info.st_uid in {0, mosquitto_uid}
        and file_info.st_gid == mosquitto_gid
    )


def normalize_mosquitto_credentials() -> None:
    """Migrate ASR-owned broker credentials to Mosquitto's required owner."""
    directory = Path("/etc/mosquitto")
    directory_info = directory.lstat()
    if (directory.is_symlink() or not stat.S_ISDIR(directory_info.st_mode)
            or directory_info.st_uid != 0 or directory_info.st_mode & 0o022):
        raise RuntimeError("Mosquitto credential directory is unsafe")
    account = pwd.getpwnam("mosquitto")
    for pattern in ("asr-*.passwords", "asr-*.acl"):
        for path in directory.glob(pattern):
            info = path.lstat()
            if not mosquitto_credential_metadata_is_safe(
                    info, account.pw_uid, account.pw_gid):
                raise RuntimeError(f"existing Mosquitto credential file is unsafe: {path}")
            if info.st_uid != account.pw_uid:
                os.chown(path, account.pw_uid, account.pw_gid)
            migrated = path.lstat()
            if (migrated.st_uid != account.pw_uid
                    or migrated.st_gid != account.pw_gid
                    or stat.S_IMODE(migrated.st_mode) != 0o640):
                raise RuntimeError(f"Mosquitto credential ownership migration failed: {path}")


def disconnected_ysf_net_config(content: str) -> tuple[str, bool]:
    """Clear only the live Startup target in a YSF Gateway Network section."""
    lines = content.splitlines(keepends=True)
    section = ""
    matches: list[int] = []
    for index, line in enumerate(lines):
        section_match = re.match(r"^\s*\[([^]]+)]\s*(?:[#;].*)?(?:\r?\n)?$", line)
        if section_match:
            section = section_match.group(1).strip().lower()
            continue
        if section == "network" and re.match(r"^\s*Startup\s*=", line, re.IGNORECASE):
            matches.append(index)
    if len(matches) != 1:
        raise RuntimeError("managed YSF Net Bridge configuration is invalid")
    index = matches[0]
    match = re.match(r"^(\s*)Startup\s*=([^\r\n]*)(\r?\n)?$", lines[index], re.IGNORECASE)
    if not match:
        raise RuntimeError("managed YSF Net Bridge configuration is invalid")
    changed = bool(match.group(2).strip())
    if changed:
        lines[index] = f"{match.group(1)}Startup={match.group(3) or ''}"
    return "".join(lines), changed


def normalize_managed_ysf_net_startup(profile) -> None:
    """Prevent legacy Net Bridge gateways from auto-linking on mode startup."""
    config_path = profile.asr_config / "config.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("ASR configuration could not be read for YSF startup migration") from exc
    candidates: set[Path] = set()
    allowed = re.compile(r"^/opt/YSFGateway_[a-z][a-z0-9_-]{1,31}/YSFGateway\.ini$")
    for bridge in config.get("bridges", []):
        if (not isinstance(bridge, dict) or bridge.get("cardType") != "ysf_net"
                or bridge.get("backendMode", "managed") == "display_only"):
            continue
        value = bridge.get("ysfGatewayConfig")
        if not isinstance(value, str) or not allowed.fullmatch(value):
            raise RuntimeError("managed YSF Net Bridge configuration path is unsafe")
        candidates.add(Path(value))
    for path in candidates:
        parent_info = path.parent.lstat()
        info = path.lstat()
        if (path.parent.is_symlink() or not path.parent.is_dir()
                or parent_info.st_uid != 0 or parent_info.st_gid != 0
                or stat.S_IMODE(parent_info.st_mode) != 0o755
                or path.is_symlink() or not path.is_file() or info.st_nlink != 1
                or info.st_uid != 0 or info.st_gid != 0
                or stat.S_IMODE(info.st_mode) != 0o644 or info.st_size > 1_048_576):
            raise RuntimeError(f"managed YSF Net Bridge configuration is unsafe: {path}")
        content = path.read_text(encoding="utf-8")
        updated, changed = disconnected_ysf_net_config(content)
        if changed:
            atomic_bytes(path, updated.encode("utf-8"), 0o644)


def managed_m17_external_bind(config: dict) -> bool:
    """Allow managed M17 signaling to reach non-loopback reflectors."""
    changed = False
    for bridge in config.get("bridges", []):
        if (not isinstance(bridge, dict) or bridge.get("mode") != "m17"
                or bridge.get("backendMode", "managed") == "display_only"):
            continue
        if bridge.get("m17BindAddress") == "127.0.0.1":
            bridge["m17BindAddress"] = "0.0.0.0"
            changed = True
    return changed


def normalize_managed_m17_bind_address(profile) -> None:
    """Migrate the legacy loopback-only M17 network socket atomically."""
    path = profile.asr_config / "config.json"
    info = path.lstat()
    if (path.is_symlink() or not path.is_file() or info.st_nlink != 1
            or info.st_uid != 0 or info.st_mode & 0o002 or info.st_size > 1_048_576):
        raise RuntimeError("ASR configuration is unsafe for M17 bind migration")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("ASR configuration could not be read for M17 bind migration") from exc
    if not managed_m17_external_bind(config):
        return
    descriptor, temporary = tempfile.mkstemp(prefix=".config.json.m17-bind.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(config, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fchown(handle.fileno(), 0, info.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def dstar_roster_bind(profile) -> str:
    """Read-only bind of a configured private XLX report folder, so the
    ProtectHome service can read it. Empty when none is configured."""
    try:
        config = json.loads((Path(str(profile.asr_config)) / "config.json").read_text(encoding="utf-8"))
        for bridge in config.get("bridges", []):
            path = str(bridge.get("dstarRosterFile", "")) if isinstance(bridge, dict) else ""
            if re.fullmatch(r"/[A-Za-z0-9._/-]{1,200}\.xml", path) and ".." not in path:
                return f"BindReadOnlyPaths=-{Path(path).parent}\n"
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def standard_dmr_activity_unit(profile) -> str:
    roster_bind = dstar_roster_bind(profile)
    return f"""[Unit]
Description=Publish sanitized Standard digital bridge activity for ASR container
After=local-fs.target
RequiresMountsFor={profile.asr_config} /var/log/mmdvm
ConditionPathExists={profile.asr_config}/config.json
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=exec
ExecStart=/usr/bin/python3 /usr/local/sbin/asr_bridge_status.py --publish-host-dmr-activity {profile.asr_config}/config.json
Restart=on-failure
RestartSec=3s
NoNewPrivileges=true
PrivateDevices=true
PrivateTmp=true
ProtectHome={'tmpfs' if roster_bind else 'true'}
ProtectSystem=strict
CapabilityBoundingSet=CAP_DAC_READ_SEARCH
ReadWritePaths=/run/allscan-reimagined-bridge-control
{roster_bind}RuntimeDirectory=allscan-reimagined-bridge-control
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
MemoryMax=64M
TasksMax=8

[Install]
WantedBy=multi-user.target
"""


def dmr_net_watcher_unit(profile) -> str:
    # Watch the direct DVSwitch logs on the host.
    return f"""[Unit]
Description=ASR DMR Net Bridge live status
After=network.target
RequiresMountsFor={profile.asr_config} /var/log/mmdvm
ConditionPathExists={profile.asr_config}/config.json
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=exec
ExecStart=/usr/local/sbin/allscan-reimagined-bridge-control --watch-status
Restart=on-failure
RestartSec=3s
Nice=10
MemoryMax=64M
TasksMax=16
NoNewPrivileges=true
ProtectHome=true
ProtectSystem=strict
RuntimeDirectory=allscan-reimagined-bridge-control
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
BindReadOnlyPaths={profile.asr_config}:/etc/allscan-reimagined
ReadWritePaths=/run/allscan-reimagined-bridge-control

[Install]
WantedBy=multi-user.target
"""


def repair_dstar_dmrids(path: Path = Path("/opt/MMDVM_Bridge_dstar/DMRIds.dat"), *, restart: bool = True,
                        owner_uid: int = 0) -> bool:
    """Drop the repeater-ID line from an existing D-Star DMRIds.dat (#638).

    Early D-Star installs mapped the callsign to both the digital ID and the
    repeater ID. Analog_Bridge then exits ("Repeater ID can not be the same as
    subscriber ID") on the first reflector voice stream. New installs write one
    line; this fixes a bridge installed before that. Returns True if changed.
    """
    try:
        info = path.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_size > 4096:
        return False
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) != 2:
        return False
    first, second = (line.split(None, 1) for line in lines)
    if (len(first) != 2 or len(second) != 2 or first[1] != second[1]
            or not first[0].isdigit() or not second[0].isdigit()
            or int(second[0]) != int(first[0]) * 100 + 1):
        return False
    shutil.copy2(path, path.with_name(path.name + ".bak-dstar-fix"))
    atomic(path, lines[0] + "\n", 0o644)
    for unit in (() if not restart else ("mmdvm-bridge-dstar.service", "analog-bridge-dstar.service")):
        subprocess.run(["systemctl", "try-restart", unit], check=False)
    return True


def tune_ambe_stick_latency(
    unit: Path = Path("/etc/systemd/system/asr-ambe-dstar.service"),
    rules: Path = Path("/etc/udev/rules.d/90-asr-ambe-latency.rules"),
    sysfs: Path = Path("/sys/bus/usb-serial/devices"),
) -> bool:
    """Set the D-Star AMBE stick's FTDI latency timer to 1 ms (#638).

    FTDI serial chips default to a 16 ms latency timer. An AMBE vocoder stick
    answers one 20 ms voice frame at a time, so the default makes decoded
    audio choppy and robotic. Set it now and keep it after a replug or reboot
    with a udev rule for this one stick. Returns True when anything changed.
    """
    try:
        text = unit.read_text(encoding="utf-8")
    except OSError:
        return False
    match = re.search(r"--device (/dev/serial/by-id/usb-FTDI_[A-Za-z0-9_.:+-]{1,200}-if00-port0)(?:\s|$)", text)
    if not match:
        return False
    serial = re.fullmatch(r"/dev/serial/by-id/usb-FTDI_.+_([A-Za-z0-9]{4,16})-if00-port0", match.group(1))
    changed = False
    if serial:
        rule = ('ACTION=="add", SUBSYSTEM=="usb-serial", DRIVER=="ftdi_sio", '
                f'ATTRS{{serial}}=="{serial.group(1)}", ATTR{{latency_timer}}="1"\n')
        try:
            current = rules.read_text(encoding="utf-8")
        except OSError:
            current = ""
        if current != rule:
            atomic(rules, rule, 0o644)
            changed = True
    try:
        node = Path(os.path.realpath(match.group(1))).name
        timer = sysfs / node / "latency_timer"
        if re.fullmatch(r"tty(?:USB|ACM)[0-9]{1,3}", node) and timer.is_file() and timer.read_text().strip() != "1":
            timer.write_text("1\n")
            changed = True
    except OSError:
        pass
    return changed


STANDALONE_ADMIN_RUN = Path("/run/asr-standalone-admin")


def restart_m17_without_kick_admin() -> list[str]:
    """Restart, once, a running M17 connector that predates its Kick filter (#708).

    The connector loads its Kick/Ban filter at start, and a preserved bridge
    runtime is otherwise never restarted, so an upgraded node would keep
    offering no Kick on its M17 card. Once it has published its manifest,
    later installs leave it running.
    """
    listing = subprocess.run(
        ["systemctl", "list-units", "allscan-reimagined-m17-bridge@*.service", "--state=active",
         "--plain", "--no-legend"], check=False, capture_output=True, text=True, timeout=30)
    restarted = []
    for line in listing.stdout.splitlines():
        unit = line.split()[0] if line.split() else ""
        match = re.fullmatch(r"allscan-reimagined-m17-bridge@([a-z][a-z0-9_-]{1,31})\.service", unit)
        if not match or (STANDALONE_ADMIN_RUN / match.group(1) / "capabilities.json").is_file():
            continue
        if subprocess.run(["systemctl", "try-restart", unit], check=False, timeout=60).returncode == 0:
            restarted.append(match.group(1))
    return restarted


def install(profile, *, preserve_bridge_runtime: bool = False,
            m17_catalog_file: Path | None = None, m17_catalog_sha256: str | None = None) -> None:
    if os.geteuid() != 0:
        raise RuntimeError("container host backend installation requires root")
    normalize_mqtt_secrets(profile)
    normalize_managed_ysf_net_startup(profile)
    normalize_managed_m17_bind_address(profile)
    source_spec = importlib.util.spec_from_file_location(
        "asr_container_runtime_sources", HERE / "asr-bridge-runtime-sources.py"
    )
    if not source_spec or not source_spec.loader:
        raise RuntimeError("digital runtime source module is unavailable")
    source_module = importlib.util.module_from_spec(source_spec)
    sys.modules[source_spec.name] = source_module
    source_spec.loader.exec_module(source_module)
    source_module.install_packages(build=True)
    install_m17_runtime()
    ensure_service_account()
    ensure_runtime_root(profile.runtime_host_root)
    ensure_private_root_directories(DOCKER_STATE_DIRECTORIES)
    for directory in (Path("/etc/mosquitto"), Path("/var/lib/mmdvm"),
                      Path("/var/log/mmdvm"), Path("/var/log/allscan-reimagined"),
                      Path("/var/lib/allscan-reimagined"),
                      Path("/run/allscan-reimagined-m17"),
                      Path("/run/allscan-reimagined-bridge-rpc"),
                      Path("/run/allscan-reimagined-ysf-bridge-control"),
                      Path("/run/allscan-reimagined-p25-bridge-control"),
                      Path("/run/allscan-reimagined-nxdn-bridge-control")):
        if directory.exists() and (directory.is_symlink() or not directory.is_dir()):
            raise RuntimeError(f"required host directory is unsafe: {directory}")
        directory.mkdir(parents=True, exist_ok=True)
    normalize_mosquitto_credentials()
    service_account = pwd.getpwnam(SERVICE_USER)
    for directory in (Path("/var/log/mmdvm"), Path("/var/log/allscan-reimagined"),
                      Path("/run/allscan-reimagined-m17")):
        os.chown(directory, service_account.pw_uid, service_account.pw_gid)
        os.chmod(directory, 0o750)
    # M17 control actions run through the root-only broker.  Keep their audit
    # parent root-owned so the append-only security checks cannot be bypassed
    # by the shared service account that owns the general bridge log directory.
    m17_audit_directory = Path("/var/log/allscan-reimagined/m17")
    m17_audit_directory.mkdir(mode=0o750, exist_ok=True)
    os.chown(m17_audit_directory, 0, 0)
    os.chmod(m17_audit_directory, 0o750)
    m17_data_directory = Path("/var/lib/allscan-reimagined/m17")
    m17_data_directory.mkdir(mode=0o755, exist_ok=True)
    os.chown(m17_data_directory, 0, 0)
    os.chmod(m17_data_directory, 0o755)
    os.chown("/run/allscan-reimagined-bridge-rpc", 0, 0)
    os.chmod("/run/allscan-reimagined-bridge-rpc", 0o755)
    for mode in ("ysf", "p25", "nxdn"):
        run_dir = Path("/run") / f"allscan-reimagined-{mode}-bridge-control"
        os.chown(run_dir, service_account.pw_uid, profile.client_gid)
        os.chmod(run_dir, 0o2750)
    backend().refresh_watch_snapshots(profile, SERVICE_USER)
    migrate_managed_log_ownership(service_account)
    stage_root = Path("/var/cache/allscan-reimagined/bridge-runtime")
    stage_root.mkdir(parents=True, exist_ok=True)
    if stage_root.is_symlink() or stage_root.stat().st_uid != 0:
        raise RuntimeError("digital runtime cache root is unsafe")
    staged_modes = ["ysf", "p25", "nxdn"]
    if dstar_runtime_wanted(profile, stage_root):
        # D-Star needs a compiled DStarGateway. The browser setup runs in a
        # sandbox that cannot install packages, so prepare it here, but only
        # on hosts that have (or had) a USB serial device or a D-Star bridge.
        source_module.install_packages(build=True, mode="dstar")
        staged_modes.append("dstar")
    for mode in staged_modes:
        stage = stage_root / mode
        try:
            source_module.verify(stage, mode)
        except source_module.SourceError:
            if stage.exists():
                if stage.is_symlink() or not stage.is_dir():
                    raise RuntimeError("digital runtime cache is unsafe")
                shutil.rmtree(stage)
            with tempfile.TemporaryDirectory(prefix=f".{mode}-", dir=stage_root) as temporary:
                prepared = Path(temporary) / "runtime"
                source_module.prepare(mode, prepared, False)
                source_module.verify(prepared, mode)
                os.replace(prepared, stage)
    if DEST.exists() and (DEST.is_symlink() or DEST.stat().st_uid != 0 or DEST.stat().st_mode & 0o022):
        raise RuntimeError("host helper directory is unsafe")
    DEST.mkdir(parents=True, exist_ok=True)
    for name in HOST_FILES:
        source = HERE / name
        if not source.is_file() or source.is_symlink():
            raise RuntimeError(f"required host backend file is missing: {name}")
        atomic_bytes(DEST / name, source.read_bytes(), 0o755)
    zello_dir = DEST / "zello-isolated"
    if zello_dir.is_symlink() or (zello_dir.exists() and not zello_dir.is_dir()):
        raise RuntimeError("Zello staging directory is unsafe")
    zello_dir.mkdir(mode=0o755, exist_ok=True)
    for name in ZELLO_ISOLATED_FILES:
        source = HERE / name
        if not source.is_file() or source.is_symlink():
            raise RuntimeError(f"required Zello file is missing: {name}")
        atomic_bytes(zello_dir / name, source.read_bytes(), 0o755)
    unit_source = HERE / "systemd" / ZELLO_UNIT
    if not unit_source.is_file() or unit_source.is_symlink():
        raise RuntimeError("required Zello service unit is missing")
    atomic_bytes(zello_dir / ZELLO_UNIT, unit_source.read_bytes(), 0o644)
    # Tell the web tier what this host can do, so Zello turns itself on only
    # when this broker really supports it. Root-owned, replaced atomically.
    atomic_bytes(profile.asr_config / "host-capabilities.json",
                 (json.dumps({"schema": 1, "zello": 1, "zelloPending": 1}, sort_keys=True) + "\n").encode(), 0o644)
    ensure_zello_account()
    m17_command = [str(DEST / "asr-m17-hosts-update.py")]
    if (m17_catalog_file is None) != (m17_catalog_sha256 is None):
        raise RuntimeError("offline M17 catalog path and SHA-256 are required together")
    if m17_catalog_file is not None:
        m17_command.extend(("--offline-catalog", str(m17_catalog_file),
                            "--offline-sha256", m17_catalog_sha256))
    subprocess.run(m17_command, check=True)
    for name in CONTROL_FILES:
        source = HERE / name
        target = Path("/usr/local/sbin") / f"allscan-reimagined-{name.removeprefix('asr-').removesuffix('.py')}"
        if target.is_symlink():
            raise RuntimeError(f"unsafe control helper target: {target}")
        atomic_bytes(target, source.read_bytes(), 0o755)
    for name in SUPPORT_FILES:
        source = HERE / name
        target = Path("/usr/local/sbin") / name
        if not source.is_file() or source.is_symlink() or target.is_symlink():
            raise RuntimeError(f"unsafe or missing support module: {name}")
        atomic_bytes(target, source.read_bytes(), 0o644)
    # Direct DVSwitch/TGIF DMR runtime sources, at the paths the DMR installer
    # resolves next to itself.
    for source, target in ((HERE.parent / "runtime" / "dmr" / "asr-tgif-dmr-proxy.py",
                            DEST / "asr-tgif-dmr-proxy.py"),
                           (HERE / "bridge-relays" / "asr-tgif-standalone-relay.py",
                            DEST / "bridge-relays" / "asr-tgif-standalone-relay.py")):
        if not source.is_file() or source.is_symlink() or target.is_symlink():
            raise RuntimeError(f"unsafe or missing DMR runtime source: {source.name}")
        target.parent.mkdir(mode=0o755, exist_ok=True)
        atomic_bytes(target, source.read_bytes(), 0o755)
    refreshed = refresh_dmr_bridge_proxies(profile.runtime_host_root, DEST / "asr-tgif-dmr-proxy.py")
    if refreshed:
        print("refreshed DMR proxy for: " + ", ".join(refreshed), file=sys.stderr)
    bin_dir = DEST / "container-host-bin"
    bin_dir.mkdir(mode=0o755, exist_ok=True)
    for name, source in (("systemctl", "asr-container-systemctl.py"),
                         ("asterisk", "asr-container-asterisk.py")):
        target = bin_dir / name
        target.unlink(missing_ok=True)
        target.symlink_to(DEST / source)
    PROFILE.parent.mkdir(parents=True, exist_ok=True)
    atomic(PROFILE, profile_json(profile), 0o600)
    group = grp.getgrgid(profile.client_gid).gr_name
    runtime_directories = "".join(
        f"d /run/allscan-reimagined-{mode}-bridge-control 2750 {SERVICE_USER} {group} -\n"
        for mode in ("ysf", "p25", "nxdn")
    )
    atomic(SOCKET_TMPFILES,
           f"d /run/allscan-reimagined-host 0750 root {group} -\n"
           "d /run/lock/allscan-reimagined-fixed-bridge 0755 root root -\n"
           "f /run/lock/allscan-reimagined-fixed-bridge/recovery.lock 0644 root root -\n" + runtime_directories,
           0o644)
    subprocess.run(["systemd-tmpfiles", "--create", str(SOCKET_TMPFILES)], check=True)
    atomic(SOCKET_UNIT, f"""[Unit]
Description=ASR container provisioning socket

[Socket]
ListenStream=/run/allscan-reimagined-host/bridge-setup.sock
SocketMode=0660
SocketUser=root
SocketGroup={group}
DirectoryMode=0750
RemoveOnStop=true
Accept=yes
MaxConnections=8

[Install]
WantedBy=sockets.target
""", 0o644)
    atomic(SERVICE_UNIT, f"""[Unit]
Description=ASR container provisioning request

[Service]
Type=oneshot
ExecStart=/usr/local/libexec/allscan-reimagined/asr-container-host-broker.py
StandardInput=socket
StandardOutput=socket
StandardError=journal
User=root
Group=root
Environment=HOME=/var/cache/allscan-reimagined/docker-home
Environment=DOCKER_CONFIG=/var/cache/allscan-reimagined/docker-config
Environment=BUILDX_CONFIG=/var/cache/allscan-reimagined/buildx
NoNewPrivileges=false
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=strict
BindPaths={profile.asterisk_config} {profile.asr_config} {profile.runtime_host_root}
ReadWritePaths={profile.asterisk_config} {profile.asr_config} {profile.runtime_host_root} /etc/allscan-reimagined /etc/systemd/system /etc/mosquitto /opt /var/cache/allscan-reimagined /var/lib/allscan-reimagined /var/lib/mmdvm /var/log/allscan-reimagined /var/log/mmdvm /run
TimeoutStartSec=1200
TasksMax=128
MemoryMax=2G
""", 0o644)
    atomic(UPDATE_SERVICE_UNIT, f"""[Unit]
Description=ASR verified container update %i
After=docker.service network-online.target
Requires=docker.service
OnFailure=allscan-reimagined-container-update-recovery.service

[Service]
Type=oneshot
Environment=ASR_CONTAINER_PROVISIONING_PROFILE={PROFILE}
ExecStart={DEST}/asr-container-updater.py run-job %i
User=root
Group=root
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=full
ReadWritePaths={DEST} /usr/local/sbin
BindReadOnlyPaths={PROFILE}
TimeoutStartSec=45min
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-container-update-recovery.service"), f"""[Unit]
Description=Recover an interrupted ASR container update
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
Environment=ASR_CONTAINER_PROVISIONING_PROFILE={PROFILE}
ExecStart={DEST}/asr-container-updater.py recover-interrupted
User=root
Group=root
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=full
ReadWritePaths={DEST} /usr/local/sbin
BindReadOnlyPaths={PROFILE}
TimeoutStartSec=15min

[Install]
WantedBy=multi-user.target
""", 0o644)
    atomic(ASTERISK_SOCKET_UNIT, f"""[Unit]
Description=ASR constrained Asterisk command socket

[Socket]
ListenStream=/run/allscan-reimagined-bridge-rpc/asterisk.sock
SocketMode=0660
SocketUser=root
SocketGroup={SERVICE_USER}
DirectoryMode=0755
RemoveOnStop=true
Accept=yes
MaxConnections=4

[Install]
WantedBy=sockets.target
""", 0o644)
    atomic(ASTERISK_SERVICE_UNIT, f"""[Unit]
Description=ASR constrained Asterisk command request

[Service]
Type=oneshot
Environment=ASR_CONTAINER_PROVISIONING_PROFILE={PROFILE}
ExecStart={DEST}/asr-container-asterisk.py --broker
StandardInput=socket
StandardOutput=socket
StandardError=journal
User=root
Group=root
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=strict
BindReadOnlyPaths={profile.asterisk_config} {profile.asr_config} {PROFILE} /var/run/docker.sock
RestrictAddressFamilies=AF_UNIX
TimeoutStartSec=30
TasksMax=16
MemoryMax=128M
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-m17-bridge@.service"), f"""[Unit]
Description=Run isolated ASR M17 bridge instance %i
After=network-online.target {profile.asterisk_container}.service
Wants=network-online.target

[Service]
Type=simple
Environment=ASR_CONTAINER_PROVISIONING_PROFILE={PROFILE}
ExecStart={DEST}/asr-container-netns-exec.py --container {profile.asterisk_container} --proc-root {profile.host_proc} -- /usr/local/sbin/allscan-reimagined-m17-usrp-connector --bridge %i --run
Restart=on-failure
RestartPreventExitStatus=78
RestartSec=3s
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=strict
RuntimeDirectory=allscan-reimagined-m17 asr-standalone-admin/%i
RuntimeDirectoryMode=0755
RuntimeDirectoryPreserve=yes
StateDirectory=asr-kick-filter/%i
StateDirectoryMode=0700
BindReadOnlyPaths={profile.asterisk_config} {profile.asr_config} {PROFILE}
ReadWritePaths=/run/allscan-reimagined-m17 /var/log/allscan-reimagined /var/lib/allscan-reimagined/m17
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6

[Install]
WantedBy=multi-user.target
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-container-recovery.service"), f"""[Unit]
Description=Recover ASR bridges after Asterisk container namespace replacement
After=docker.service

[Service]
Type=oneshot
Environment=ASR_CONTAINER_PROVISIONING_PROFILE={PROFILE}
ExecStart={DEST}/asr-container-bridge-recovery.py
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-container-recovery.timer"), """[Unit]
Description=Monitor Asterisk container namespace for ASR bridges

[Timer]
OnBootSec=20s
OnUnitActiveSec=15s
AccuracySec=2s

[Install]
WantedBy=timers.target
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-m17-hosts-update.service"), f"""[Unit]
Description=Refresh the validated M17 reflector catalog
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart={DEST}/asr-m17-hosts-update.py
User=root
Group=root
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/allscan-reimagined/m17
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-m17-hosts-update.timer"), """[Unit]
Description=Refresh the M17 reflector catalog daily

[Timer]
OnBootSec=5m
OnUnitActiveSec=1d
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
""", 0o644)
    for mode in ("ysf", "p25", "nxdn"):
        helper = Path("/usr/local/sbin") / f"allscan-reimagined-{mode}-bridge-control"
        run_dir = Path("/run") / f"allscan-reimagined-{mode}-bridge-control"
        run_dir.mkdir(parents=True, exist_ok=True)
        if mode == "ysf":
            watch_command = f"{helper} --watch"
            watch_user = SERVICE_USER
            watch_group = group
            watch_prefix = ""
            socket_guard = "InaccessiblePaths=/var/run/docker.sock"
        else:
            # P25/NXDN MQTT brokers intentionally listen only on loopback inside
            # the Asterisk container network namespace. Enter that namespace,
            # then drop to the bridge service account before running the watcher.
            watch_command = (
                f"{DEST}/asr-container-netns-exec.py --container {profile.asterisk_container} "
                f"--proc-root {profile.host_proc} --user {SERVICE_USER} -- {helper} watch --interval 2"
            )
            # RuntimeDirectory ownership follows User/Group.  Keep it owned by
            # the dropped service account and web-reader group, while the '+'
            # prefix starts only the audited setns launcher as root.
            watch_user = SERVICE_USER
            watch_group = group
            watch_prefix = "+"
            socket_guard = ""
        # The proven namespace launcher needs the host's normal root capability
        # set only until setns succeeds.  It immediately setuid/setgid drops to
        # asr-bridge, and NoNewPrivileges prevents regaining capabilities.
        capability_guard = ("" if mode != "ysf" else
                            "CapabilityBoundingSet=\nAmbientCapabilities=\n")
        atomic(Path("/etc/systemd/system") / f"allscan-reimagined-{mode}-net-live.service", f"""[Unit]
Description=ASR {mode.upper()} managed bridge status
After=network-online.target

[Service]
Type=simple
Environment=ASR_CONTAINER_PROVISIONING_PROFILE={PROFILE}
Environment=ASR_CONTAINER_WATCH_CONFIG=/run/allscan-reimagined-bridge-rpc/config.json
Environment=ASR_CONTAINER_WATCH_SECRETS=/run/allscan-reimagined-bridge-rpc/bridge-mqtt-secrets.json
ExecStart={watch_prefix}{watch_command}
User={watch_user}
Group={watch_group}
SupplementaryGroups={SERVICE_USER}
Restart=on-failure
RestartSec=3s
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
RuntimeDirectory={run_dir.name}
RuntimeDirectoryMode=2750
RuntimeDirectoryPreserve=yes
BindReadOnlyPaths={profile.asterisk_config} {profile.asr_config} {PROFILE}
ReadWritePaths={run_dir} /var/log/allscan-reimagined
{socket_guard}
{capability_guard}

[Install]
WantedBy=multi-user.target
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-dmr-net-live.service"),
           dmr_net_watcher_unit(profile), 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-standard-dmr-activity.service"),
           standard_dmr_activity_unit(profile), 0o644)
    diagnostics = DEST / "asr-node-diagnostics.py"
    atomic(Path("/etc/systemd/system/allscan-reimagined-node-diagnostics.service"), f"""[Unit]
Description=AllScan Reimagined node diagnostics flight recorder
After=local-fs.target

[Service]
Type=oneshot
ExecStart={diagnostics}
Environment=ASR_ASTERISK_LOG_CONTAINER={profile.asterisk_container}
Nice=10
IOSchedulingClass=idle
""", 0o644)
    atomic(Path("/etc/systemd/system/allscan-reimagined-node-diagnostics.timer"), """[Unit]
Description=Sample ASR node resources every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=5s
Persistent=true

[Install]
WantedBy=timers.target
""", 0o644)
    Path("/var/lib/allscan-reimagined/diagnostics").mkdir(parents=True, exist_ok=True)
    os.chmod("/var/lib/allscan-reimagined/diagnostics", 0o750)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "allscan-reimagined-node-diagnostics.timer"], check=True)
    subprocess.run(["systemctl", "restart", "allscan-reimagined-node-diagnostics.timer"], check=True)
    # This command is an explicit administrator reapply boundary.  Restart the
    # host-side entry points so newly installed validation and sandbox policy is
    # effective immediately; no web request can invoke this installer.
    subprocess.run(["systemctl", "enable", "allscan-reimagined-container-update-recovery.service"], check=True)
    subprocess.run(["systemctl", "enable", SOCKET_UNIT.name], check=True)
    subprocess.run(["systemctl", "restart", SOCKET_UNIT.name], check=True)
    subprocess.run(["systemctl", "enable", ASTERISK_SOCKET_UNIT.name], check=True)
    subprocess.run(["systemctl", "restart", ASTERISK_SOCKET_UNIT.name], check=True)
    subprocess.run(["systemctl", "enable", "allscan-reimagined-container-recovery.timer"], check=True)
    subprocess.run(["systemctl", "restart", "allscan-reimagined-container-recovery.timer"], check=True)
    subprocess.run(["systemctl", "enable", "allscan-reimagined-m17-hosts-update.timer"], check=True)
    subprocess.run(["systemctl", "restart", "allscan-reimagined-m17-hosts-update.timer"], check=True)
    subprocess.run(["systemctl", "enable", "allscan-reimagined-standard-dmr-activity.service"], check=True)
    subprocess.run(["systemctl", "restart", "allscan-reimagined-standard-dmr-activity.service"], check=True)
    # A D-Star bridge installed before the fix keeps crashing Analog_Bridge until
    # its ID file is corrected; this is a file change plus a service try-restart.
    if repair_dstar_dmrids():
        print("Repaired the D-Star DMRIds.dat repeater-ID line.")
    if tune_ambe_stick_latency():
        print("Set the D-Star AMBE stick latency timer to 1 ms.")
    # Kick/Ban for YSF, P25 and NXDN bridges (#708). Idempotent: only a bridge
    # moved onto the filter for the first time has its gateway restarted once.
    kick_filter = subprocess.run([sys.executable, "-I", str(DEST / "asr-bridge-kick-filter-setup.py"),
                                  "enable-all"], check=False, capture_output=True, text=True,
                                 env={**os.environ, "ASR_CONTAINER_PROVISIONING_PROFILE": str(PROFILE)})
    print("Kick/Ban filter: " + (kick_filter.stdout.strip() or kick_filter.stderr.strip()[-300:]))
    for bridge_id in restart_m17_without_kick_admin():
        print(f"Restarted M17 bridge {bridge_id} once to start its Kick/Ban filter.")
    if not preserve_bridge_runtime:
        for mode in ("dmr", "ysf", "p25", "nxdn"):
            unit = f"allscan-reimagined-{mode}-net-live.service"
            subprocess.run(["systemctl", "enable", unit], check=True)
            subprocess.run(["systemctl", "restart", unit], check=True)
        # Explicit reapply normally refreshes owned bridge processes. The
        # updater bootstrap can preserve live radio paths while it installs
        # only the browser-update host boundary.
        recovery_env = os.environ.copy()
        recovery_env["ASR_CONTAINER_PROVISIONING_PROFILE"] = str(PROFILE)
        subprocess.run([str(DEST / "asr-container-bridge-recovery.py"), "--restart-owned"],
                       check=True, env=recovery_env)
    # Last, so a problem here cannot leave the rest of the host half installed.
    try:
        replaced = refresh_echolink_service(HERE)
        if replaced:
            print("Updated the EchoLink identity service: " + ", ".join(replaced))
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"EchoLink identity service was not updated: {exc}", file=sys.stderr)
    try:
        if install_echolink_watchdog(HERE):
            print("EchoLink identity watchdog installed")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"EchoLink identity watchdog was not installed: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("detect", "install"))
    parser.add_argument("--web-container", required=True)
    parser.add_argument("--asterisk-container", required=True)
    parser.add_argument("--client-user", default="www-data")
    parser.add_argument("--preserve-bridge-runtime", action="store_true",
                        help="install host updater without restarting bridge services")
    parser.add_argument("--m17-catalog-file", type=Path,
                        help="absolute root-private official M17 catalog for an isolated install")
    parser.add_argument("--m17-catalog-sha256",
                        help="exact SHA-256 of --m17-catalog-file")
    parser.add_argument("--host-proc", type=Path, default=Path("/proc"))
    parser.add_argument("--runtime-host-root", type=Path,
                        default=Path("/opt/allscan-reimagined-bridges"))
    args = parser.parse_args()
    try:
        account = pwd.getpwnam(args.client_user)
        profile = backend().discover(args.web_container, args.asterisk_container,
                                     client_uid=account.pw_uid, client_gid=account.pw_gid,
                                     host_proc=args.host_proc,
                                     runtime_host_root=args.runtime_host_root)
        if args.command == "install":
            install(profile, preserve_bridge_runtime=args.preserve_bridge_runtime,
                    m17_catalog_file=args.m17_catalog_file,
                    m17_catalog_sha256=args.m17_catalog_sha256)
        print(profile_json(profile), end="")
        return 0
    except (KeyError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
