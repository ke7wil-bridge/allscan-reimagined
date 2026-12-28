#!/usr/bin/env python3
"""Verified, host-side Docker updater reached only through the ASR broker."""
from __future__ import annotations

import ast
import ctypes
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

HERE = Path(__file__).resolve().parent
PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
STATE = Path("/var/lib/allscan-reimagined/container-updates")
BACKUPS = Path("/var/backups/allscan-reimagined-container")
WORK = Path("/var/cache/allscan-reimagined/container-updates")
DOCKER_HOME = Path("/var/cache/allscan-reimagined/docker-home")
DOCKER_CONFIG = Path("/var/cache/allscan-reimagined/docker-config")
DOCKER_BUILDX = Path("/var/cache/allscan-reimagined/buildx")
GATE = Path("/run/lock/allscan-reimagined-container-updater.lock")
ASRPLUS_LIB = Path("/usr/local/lib/asrplus")
JOB_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}")
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+-(?:alpha|beta|rc)\.[0-9]+(?:\.[0-9]+)*")
ACTIVE = {"queued", "preflight", "downloading", "verifying", "staging", "building",
          "authority-stopping", "backup", "installing", "health",
          "authority-restoring", "restoring"}
TERMINAL = {"complete", "failed"}
PERSISTENT_DESTINATIONS = {
    "/var/www/html", "/etc/allscan", "/etc/allscan-reimagined", "/var/lib/allscan-reimagined",
}
EPHEMERAL_WRITABLE_DESTINATIONS = {"/run/asr-standalone-admin"}
# A change in the host worker/unit/tmpfiles contract requires an explicit,
# qualified migration, rather than silently copying an incompatible installer.
HOST_UPDATER_INFRASTRUCTURE_SCHEMA = 2
# Format of everything one worker writes and another may have to recover:
# transaction journal, public authority hold/record, host and volume backups.
# A 641890 public update may hand off to a different worker only when both
# declare the same number. Raise it whenever an older worker's state could no
# longer be read or restored (the self-test pins the functions involved).
RECOVERY_CONTRACT = 1
RECOVERY_UNIT = "allscan-reimagined-container-update-recovery.service"
RECOVERY_UNIT_TEXT = """[Unit]
Description=Recover an interrupted ASR container update
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
Environment=ASR_CONTAINER_PROVISIONING_PROFILE=/etc/allscan-reimagined/container-provisioning.json
ExecStart=/usr/local/libexec/allscan-reimagined/asr-container-updater.py recover-interrupted
User=root
Group=root
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=read-only
ProtectSystem=full
ReadWritePaths=/usr/local/libexec/allscan-reimagined /usr/local/sbin
BindReadOnlyPaths=/etc/allscan-reimagined/container-provisioning.json
TimeoutStartSec=15min

[Install]
WantedBy=multi-user.target
"""


HOST_DEST = Path("/usr/local/libexec/allscan-reimagined")
CONTROL_DEST = Path("/usr/local/sbin")
# Zello's isolated runtime (#891) lives in a staged subdirectory that only the
# root host install creates. Refresh it only where it already exists.
ZELLO_DIR = HOST_DEST / "zello-isolated"
ZELLO_PREFIX = "zello-isolated."
ZELLO_SCRIPTS = ("asr-zello-service-manager.py", "asr-zello-service-peer.py", "asr-zello-channel-proxy.py",
                 "asr-zello-channel-adapter.py", "asr-zello-dashboard-stage.py", "asr-zello-namespace-transport.py",
                 "asr-zello-usrp-adapter.py", "asr-zello-runtime-supervisor.py", "asr-zello-docker-pair.py",
                 "asr-zello-pair-lifecycle.py", "asr-zello-egress.py")
ZELLO_UNIT = "allscan-reimagined-zello-isolated.service"
ZELLO_NAMES = tuple(ZELLO_PREFIX + name for name in (*ZELLO_SCRIPTS, ZELLO_UNIT))
HOST_FILES = ('asr-provisioning-backend.py', 'asr-container-host-broker.py', 'asr-container-updater.py', 'asr-updater.py', 'asr-container-netns-exec.py', 'asr-container-systemctl.py', 'asr-container-asterisk.py', 'asr-container-bridge-recovery.py', 'asr-container-standard-link.py', 'asr-fixed-bridge-recovery.py', 'asr-node-diagnostics.py', 'asr-bridge-setup-core.py', 'asr-m17-hosts-update.py', 'asr-bridge-setup-m17.py', 'asr-bridge-setup-helper.py', 'asr-bridge-runtime-sources.py', 'asr-bridge-setup-digital.py', 'asr-bridge-setup-digital-render.py', 'asr-bridge-setup-digital-install.py', 'asr-ambe-usb-server.py', 'asr-bridge-endpoint-collisions.py', 'asr-bridge-lifecycle.py', 'asr-bridge-renumber.py', 'asr-bridge-setup-dmr.py', 'asr-bridge-setup-dmr-render.py', 'asr-bridge-setup-dmr-install.py', 'asr-dmr-standalone-admin-adapter.py', 'asr-dmr-net-networks.py', 'asr_kick_admin.py', 'asr-bridge-kick-filter.py', 'asr-bridge-kick-filter-setup.py', 'asr-host-bridge-clients.py', 'asr-maintenance-coordinator.py', 'asr-maintenance-adapters.py', 'asr-maintenance-writer.py', 'asr-maintenance-reboot-proof.py', 'asr-maintenance-m17-adapter.py', 'asr-maintenance-m17-proof.py', 'asr-maintenance-status.py', 'asr-echolink-setup.py', 'asr-container-zello-dashboard.py', 'asr-zello-session-patch.py', 'asr-bridge-setup-zello.py', 'asr-bridge-setup-zello-install.py', 'asr-bridge-setup-zello-isolated.py')
CONTROL_FILES = ('asr-bridge-control.py', 'asr-managed-dmr-net-control.py', 'asr-ysf-bridge-control.py', 'asr-p25-bridge-control.py', 'asr-nxdn-bridge-control.py', 'asr-m17-bridge-control.py', 'asr-m17-usrp-connector.py', 'asr-net-bridge-mode-control.py')
SUPPORT_FILES = ('asr_bridge_status.py',)


class UpdateError(RuntimeError):
    pass


def native_updater():
    path = HERE / "asr-updater.py"
    spec = importlib.util.spec_from_file_location("asr_native_release_verifier", path)
    if not spec or not spec.loader:
        raise UpdateError("Release verifier is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def backend():
    path = HERE / "asr-provisioning-backend.py"
    spec = importlib.util.spec_from_file_location("asr_container_update_backend", path)
    if not spec or not spec.loader:
        raise UpdateError("Container profile support is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run(argv: list[str], *, timeout: int = 120, env: dict[str, str] | None = None,
        check: bool = False) -> subprocess.CompletedProcess[str]:
    if env is None and argv and argv[0] == "/usr/bin/docker":
        env = docker_environment()
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                            env=env, check=False)
    if check and result.returncode:
        raise UpdateError("A required Docker operation failed")
    return result


def docker_environment() -> dict[str, str]:
    return {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": str(DOCKER_HOME),
        "DOCKER_CONFIG": str(DOCKER_CONFIG),
        "BUILDX_CONFIG": str(DOCKER_BUILDX),
    }


def inspect(name: str) -> dict[str, Any]:
    result = run(["/usr/bin/docker", "inspect", name])
    try:
        rows = json.loads(result.stdout)
    except ValueError as exc:
        raise UpdateError("Docker inspection failed") from exc
    if result.returncode or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise UpdateError("Docker inspection failed")
    return rows[0]


def profile():
    value = backend().load_profile(PROFILE)
    if value is None:
        raise UpdateError("Container update profile is unavailable")
    return value


def installed_version(web_container: str) -> str:
    result = run(["/usr/bin/docker", "exec", web_container, "php", "-r",
                  '$v=json_decode(file_get_contents("/opt/asr-source/package.json"),true)["version"]??"";echo $v;'])
    value = result.stdout.strip()
    if result.returncode or VERSION_RE.fullmatch(value) is None:
        raise UpdateError("Installed ASR version is unavailable")
    return value


def compose_metadata(container: dict[str, Any], *, approval: bool = False) -> dict[str, Any]:
    labels = container.get("Config", {}).get("Labels", {})
    if not isinstance(labels, dict):
        raise UpdateError("ASR container is not managed by Docker Compose")
    required = {
        "project": labels.get("com.docker.compose.project"),
        "service": labels.get("com.docker.compose.service"),
        "workingDir": labels.get("com.docker.compose.project.working_dir"),
        "configFiles": labels.get("com.docker.compose.project.config_files"),
    }
    if (not all(isinstance(value, str) and value for value in required.values())
            or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", required["project"]) is None
            or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", required["service"]) is None):
        raise UpdateError("ASR Compose identity is incomplete")
    working = Path(required["workingDir"])
    files = [Path(item) for item in required["configFiles"].split(",")]
    if (not working.is_absolute() or ".." in working.parts or len(working.parts) < 3
            or not files or any(not item.is_absolute() or ".." in item.parts for item in files)):
        raise UpdateError("ASR Compose configuration is unsafe")
    if approval:
        combined = "\n".join(item.read_text(encoding="utf-8") for item in files)
        if "ASR_IMAGE" not in combined or "ASR_UPDATE_MODE" not in combined:
            raise UpdateError("Compose must declare ASR_IMAGE and ASR_UPDATE_MODE before browser updates")
    image = container.get("Config", {}).get("Image")
    image_id = container.get("Image")
    if (not isinstance(image, str) or not image or not isinstance(image_id, str)
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None):
        raise UpdateError("Installed ASR image identity is unavailable")
    web_name = str(container.get("Name", "")).lstrip("/")
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", web_name) is None:
        raise UpdateError("ASR container identity is invalid")
    return {**required, "workingDir": str(working), "configFiles": [str(item) for item in files],
            "webContainer": web_name,
            "image": image, "imageId": image_id}


def persistent_mounts(container: dict[str, Any]) -> list[dict[str, str]]:
    mounts: list[dict[str, str]] = []
    for item in container.get("Mounts", []):
        if not isinstance(item, dict) or item.get("RW") is not True:
            continue
        destination = item.get("Destination")
        source = item.get("Source")
        if destination in EPHEMERAL_WRITABLE_DESTINATIONS:
            continue
        if destination not in PERSISTENT_DESTINATIONS or not isinstance(source, str):
            raise UpdateError("ASR has an unsupported writable mount")
        path = Path(source)
        if (not path.is_absolute() or len(path.parts) < 3 or ".." in path.parts
                or path.is_symlink() or not path.is_dir()):
            raise UpdateError("ASR persistent storage is unsafe")
        mounts.append({"destination": destination, "source": str(path.resolve())})
    if {item["destination"] for item in mounts} != PERSISTENT_DESTINATIONS:
        raise UpdateError("ASR persistent volume set is incomplete")
    return sorted(mounts, key=lambda item: item["destination"])


def docker_compose(meta: dict[str, Any], image: str, *arguments: str,
                   timeout: int = 300) -> subprocess.CompletedProcess[str]:
    if "approvedModel" in meta:
        model = json.loads(json.dumps(meta["approvedModel"]))
        model["services"][meta["service"]]["image"] = image
        # JSON is valid Compose YAML. Escape interpolation in the already-rendered model.
        def escape(value):
            if isinstance(value, str):
                return value.replace("$", "$$")
            if isinstance(value, list):
                return [escape(item) for item in value]
            if isinstance(value, dict):
                return {key: escape(item) for key, item in value.items()}
            return value
        with tempfile.TemporaryDirectory(prefix="approved-compose-", dir=WORK) as directory:
            config = Path(directory) / "compose.json"
            config.write_text(json.dumps(escape(model)))
            environment = docker_environment()
            return run(["/usr/bin/docker", "compose", "--project-directory", directory,
                        "--project-name", meta["project"], "--env-file", "/dev/null",
                        "-f", str(config), *arguments], timeout=timeout,
                       env=environment)
    argv = ["/usr/bin/docker", "compose", "--project-directory", meta["workingDir"]]
    for config in meta["configFiles"]:
        argv += ["-f", config]
    argv += [*arguments]
    environment = docker_environment()
    environment.update({"ASR_IMAGE": image, "ASR_UPDATE_MODE": "container",
                        "COMPOSE_PROJECT_NAME": meta["project"]})
    return run(argv, timeout=timeout, env=environment)


def validate_compose_model(meta: dict[str, Any]) -> dict[str, Any]:
    sentinel = "allscan-reimagined:asr-update-preflight"
    rendered = docker_compose(meta, sentinel, "config", "--format", "json")
    try:
        model = json.loads(rendered.stdout)
        service = model["services"][meta["service"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("Compose configuration could not be rendered") from exc
    environment = service.get("environment", {})
    if (rendered.returncode or service.get("image") != sentinel
            or not isinstance(environment, dict)
            or environment.get("ASR_UPDATE_MODE") != "container"):
        raise UpdateError("Compose does not honor the selected ASR image and container update mode")
    return model


def approved_compose(meta: dict[str, Any]) -> dict[str, Any]:
    path = STATE / "approved-compose.json"
    if path.is_symlink() or not path.is_file():
        raise UpdateError("Root administrator must approve the Compose snapshot")
    st = path.stat()
    if st.st_uid != 0 or st.st_mode & 0o022:
        raise UpdateError("Approved Compose snapshot is unsafe")
    model = json.loads(path.read_text())
    if model.get("name") != meta["project"] or meta["service"] not in model.get("services", {}):
        raise UpdateError("Approved Compose identity differs from running container")
    return {**meta, "approvedModel": model}


def approve_compose() -> dict[str, Any]:
    if os.geteuid() != 0:
        raise UpdateError("Root administrator approval required")
    selected = profile()
    backend().validate_active_profile(selected)
    meta = compose_metadata(inspect(selected.web_container), approval=True)
    model = validate_compose_model(meta)
    # Explicit administrator action only; this operation is not exposed by the broker.
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as handle:
        json.dump(model, handle)
        temporary = Path(handle.name)
    os.chmod(temporary, 0o600)
    os.replace(temporary, STATE / "approved-compose.json")
    return {"ok": True, "project": meta["project"], "service": meta["service"]}


def release_check(web_container: str) -> dict[str, Any]:
    installed = installed_version(web_container)
    verifier = native_updater()
    try:
        release = verifier.release_for_update(installed)
    except verifier.UpdateError as exc:
        if str(exc) != "ASR is up to date":
            raise UpdateError(str(exc)) from exc
        return {"ok": True, "installedVersion": installed, "availableVersion": installed,
                "updateAvailable": False, "updateMode": "container"}
    return {"ok": True, "installedVersion": installed, "availableVersion": release["version"],
            "updateAvailable": True, "updateMode": "container", "release": release}


def validate_restart_policy(container: dict, meta: dict) -> None:
    policy = container.get("HostConfig", {}).get("RestartPolicy", {}).get("Name", "no") or "no"
    model_policy = meta["approvedModel"]["services"][meta["service"]].get("restart", "no")
    if policy not in {"no", "unless-stopped"} or model_policy not in {"no", "unless-stopped"}:
        raise UpdateError("Container restart policy must be no or unless-stopped for safe updates")
    if policy != model_policy:
        raise UpdateError("Approved Compose restart policy differs from running container")


# The manual EchoLink service is not managed by the generic updater. A
# dedicated install must be removed while disarmed before replacing its web
# container. The installer holds GATE, so no installation can begin after
# run_job's preflight or before its Docker stop.
ECHOLINK_DOCKER_SERVICE_PATHS = (
    Path('/usr/local/libexec/asr-echolink-docker-641890'),
    Path('/etc/systemd/system/allscan-reimagined-echolink-docker-641890.service'),
    Path('/etc/systemd/system/multi-user.target.wants/allscan-reimagined-echolink-docker-641890.service'),
    Path('/etc/asr-talker-authority/echolink-docker-service-641890-enabled'),
    Path('/etc/asr-talker-authority/echolink-docker-service-641890-manage-logging'),
)
ECHOLINK_DOCKER_UNIT = 'allscan-reimagined-echolink-docker-641890.service'
ECHOLINK_DOCKER_DEST = Path('/usr/local/libexec/asr-echolink-docker-641890')
ECHOLINK_DOCKER_UNIT_PATH = Path('/etc/systemd/system') / ECHOLINK_DOCKER_UNIT
ECHOLINK_DOCKER_FILES = (
    'asr-echolink-session-identity.py',
    'asr-echolink-docker-transport.py',
    'asr-echolink-docker-feed-writer.py',
    'asr-echolink-docker-service.py',
)
ECHOLINK_HOST_MARKERS = (
    Path('/etc/asr-talker-authority/echolink-docker-service-641890-enabled'),
    Path('/etc/asr-talker-authority/echolink-docker-service-641890-manage-logging'),
)


# Exact reviewed legacy unit and packaged replacement. Only the additional
# bounded stop policy is accepted; never normalize arbitrary unit contents.
PUBLIC_ECHOLINK_LEGACY_UNIT_SHA = "a43441f476b75c5d03a5eb0ced2012d585af917d014d3e354a11669a7a1bb21d"
PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA = "474c8e54b9d47ad082ecc88c4c50fb69b0ba4c5d4c1f84842ece980c7daca503"
PUBLIC_ECHOLINK_STOP_POLICY = (b"# Signal the producer first; let its bounded Docker/CLI probes and cleanup finish.\n"
                              b"# On timeout systemd still kills the entire control group and failure hooks disarm.\n"
                              b"KillMode=mixed\n")


def reviewed_public_echolink_unit(installed: bytes, target: bytes) -> str:
    """Read-only prerequisite for the public authority migration.

    This is not execution permission; preflight admission
    (public_authority_admission) and the staged-candidate checks decide that.
    """
    target_sha = hashlib.sha256(target).hexdigest()
    installed_sha = hashlib.sha256(installed).hexdigest()
    if target_sha != PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA:
        raise UpdateError("Unreviewed public EchoLink authority unit")
    if installed == target:
        return "current"
    if (installed_sha != PUBLIC_ECHOLINK_LEGACY_UNIT_SHA
            or target.count(PUBLIC_ECHOLINK_STOP_POLICY) != 1
            or target.replace(PUBLIC_ECHOLINK_STOP_POLICY, b"", 1) != installed):
        raise UpdateError("Installed EchoLink unit requires administrator review")
    return "legacy-stop-policy"


# A permanent, explicitly installed systemd condition is required before
# any public migration is allowed. A persistent hold survives reboot and is
# independent of the Docker container and /run. Neither preflight nor release
# discovery may install this condition or create/remove a hold.
PUBLIC_AUTHORITY_HOLD = STATE / "641890-authority-hold.json"
PUBLIC_AUTHORITY_BOOT_DROPIN = (Path("/etc/systemd/system") /
    (ECHOLINK_DOCKER_UNIT + ".d") / "555-update-interlock.conf")
PUBLIC_AUTHORITY_BOOT_CONFIG = ("[Unit]\nConditionPathExists=!" +
    str(PUBLIC_AUTHORITY_HOLD) + "\n").encode()


def validate_public_authority_hold(record: dict[str, Any]) -> None:
    if (not isinstance(record, dict)
            or set(record) != {"schema", "node", "jobId", "version", "sha256"}
            or type(record["schema"]) is not int or record["schema"] != 1
            or record["node"] != "641890"
            or not isinstance(record["jobId"], str) or not JOB_RE.fullmatch(record["jobId"])
            or not isinstance(record["version"], str) or not VERSION_RE.fullmatch(record["version"])
            or not isinstance(record["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"])):
        raise UpdateError("Invalid public authority maintenance hold")


def read_public_authority_hold() -> dict[str, Any] | None:
    path = PUBLIC_AUTHORITY_HOLD
    if not host_existing(path):
        return None
    if path.stat().st_mode & 0o077 or path.stat().st_size > 4096:
        raise UpdateError("Untrusted public authority maintenance hold")
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise UpdateError("Unreadable public authority maintenance hold") from exc
    validate_public_authority_hold(record)
    return record


def require_public_boot_interlock() -> None:
    """Verify reviewed disk condition and systemd's effective configuration."""
    path = PUBLIC_AUTHORITY_BOOT_DROPIN
    for directory in set((*path.parents, *PUBLIC_AUTHORITY_HOLD.parents)):
        try:
            info = directory.lstat()
        except OSError as exc:
            raise UpdateError("Public authority interlock directory unavailable") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise UpdateError("Untrusted public authority interlock directory")
    if not host_existing(path) or path.read_bytes() != PUBLIC_AUTHORITY_BOOT_CONFIG:
        raise UpdateError("Reviewed public authority boot interlock is not installed")
    result = run(["/usr/bin/systemctl", "show", ECHOLINK_DOCKER_UNIT,
        "--property=NeedDaemonReload,DropInPaths,FragmentPath", "--no-pager"], timeout=15)
    props = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if (result.returncode or props.get("NeedDaemonReload") != "no"
            or props.get("DropInPaths") != str(path)
            or props.get("FragmentPath") != str(ECHOLINK_DOCKER_UNIT_PATH)):
        raise UpdateError("Public authority boot interlock is not loaded exactly")


def claim_public_authority_hold(record: dict[str, Any]) -> None:
    """Call only under the updater gate after durable transaction preparation.

    Reconciliation may reassert the same hold but never take over another job.
    """
    validate_public_authority_hold(record)
    require_public_boot_interlock()
    existing = read_public_authority_hold()
    if existing is not None:
        if existing != record:
            raise UpdateError("Another public authority transaction owns the hold")
        return
    # The caller must retain the existing updater gate across this operation.
    atomic_host_file(PUBLIC_AUTHORITY_HOLD, json.dumps(record, sort_keys=True).encode(), 0o600)
    if read_public_authority_hold() != record:
        raise UpdateError("Public authority hold could not be verified")


def release_public_authority_hold(record: dict[str, Any]) -> None:
    """Call only after verifying the selected container and authority snapshot."""
    validate_public_authority_hold(record)
    require_public_boot_interlock()
    if read_public_authority_hold() != record:
        raise UpdateError("Public authority hold identity changed")
    PUBLIC_AUTHORITY_HOLD.unlink()
    sync_directory(PUBLIC_AUTHORITY_HOLD.parent)


def require_echolink_service_removed(web_container: str) -> None:
    if web_container != 'allscan-reimagined-layered-allscan-1':
        return
    if any(os.path.lexists(path) for path in ECHOLINK_DOCKER_SERVICE_PATHS):
        raise UpdateError('Disarm and remove the manual 641890 EchoLink host service before updating')
    # The dedicated consumer directory may outlive service removal, but
    # residual authorization, unexpected files, or an unsafe directory must
    # never be carried through a public update.
    source = ECHOLINK_CONSUMER_SOURCE
    if os.path.lexists(source):
        try:
            info = source.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                    or info.st_mode & 0o022 or any(source.iterdir())):
                raise UpdateError('Residual EchoLink consumer authorization requires administrator review')
        except OSError as exc:
            raise UpdateError('EchoLink consumer directory cannot be verified disarmed') from exc


def systemd_properties(unit: str) -> dict[str, str]:
    result = run(["/usr/bin/systemctl", "show", unit,
                  "--property=ActiveState,SubState,UnitFileState,MainPID,NRestarts,Result",
                  "--no-pager"], timeout=15)
    if result.returncode:
        raise UpdateError("EchoLink authority service status is unavailable")
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def trusted_marker(path: Path) -> str:
    try:
        info = path.lstat()
        content = path.read_bytes()
    except OSError as exc:
        raise UpdateError("EchoLink authority marker is unavailable") from exc
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
            or info.st_mode & 0o022 or content != b"1\n"):
        raise UpdateError("EchoLink authority marker is untrusted")
    return hashlib.sha256(content).hexdigest()


ECHOLINK_CONSUMER_MARKER = "/etc/asr-talker-authority/echolink-session-authority-enabled"
ECHOLINK_CONSUMER_DIRECTORY = str(Path(ECHOLINK_CONSUMER_MARKER).parent)
ECHOLINK_CONSUMER_SOURCE = Path("/etc/asr-talker-authority-641890-consumer")
M17_CONSUMER_MARKER = "/etc/asr-talker-authority/m17-ingress-authority-enabled"
PRIVATE_CONSUMER_MARKERS = {
    Path(ECHOLINK_CONSUMER_MARKER).name,
    Path(M17_CONSUMER_MARKER).name,
}


def consumer_marker_snapshot(*, allow_revoked: bool = False) -> dict[str, str]:
    path = ECHOLINK_CONSUMER_SOURCE
    for parent in (path, *path.parents):
        try:
            info = parent.lstat()
        except OSError as exc:
            raise UpdateError("EchoLink consumer authorization path unavailable") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise UpdateError("EchoLink consumer authorization path is untrusted")
    names = {entry.name for entry in path.iterdir()}
    required = Path(ECHOLINK_CONSUMER_MARKER).name
    if (not allow_revoked and required not in names) or not names <= PRIVATE_CONSUMER_MARKERS:
        raise UpdateError("Unexpected or missing dedicated consumer authorization")
    return {name: trusted_marker(path / name) for name in sorted(names)}


def require_persistent_echolink_consumer(
    container: dict,
    meta: dict,
    expected_markers: dict[str, str] | None = None,
    *, allow_revoked: bool = False,
) -> dict[str, str]:
    """Require an isolated, revocable directory bind; never grant authority.

    A single-file bind pins an inode and does not observe host-side unlink.
    The host authority directory itself must never be exposed. A dedicated
    directory can contain only the EchoLink consumer opt-in and the separately
    authorized M17 ingress consumer opt-in, never producer or external flags.
    The reviewed administrator migration is separate from this updater.
    """
    target = ECHOLINK_CONSUMER_DIRECTORY
    live = [m for m in container.get("Mounts", []) if m.get("Destination") == target]
    model = meta.get("approvedModel", {}).get("services", {}).get(meta.get("service"), {})
    approved = [m for m in model.get("volumes", [])
                if isinstance(m, dict) and m.get("target") == target]
    if len(live) != 1 or len(approved) != 1:
        raise UpdateError("EchoLink consumer authorization is not persistent; reviewed migration required")
    mount, declared = live[0], approved[0]
    source = mount.get("Source")
    if (mount.get("Type") != "bind" or mount.get("RW") is not False
            or declared.get("type") != "bind" or declared.get("read_only") is not True
            or source != str(ECHOLINK_CONSUMER_SOURCE) or declared.get("source") != source):
        raise UpdateError("EchoLink consumer directory is not approved and read-only")
    # A nested mount must not override the dedicated directory or marker.
    for item in container.get("Mounts", []):
        dest = item.get("Destination", "")
        if isinstance(dest, str) and dest.startswith(target + "/"):
            raise UpdateError("EchoLink consumer directory has an overriding mount")
    for item in model.get("volumes", []):
        dest = item.get("target", "") if isinstance(item, dict) else ""
        if isinstance(dest, str) and dest.startswith(target + "/"):
            raise UpdateError("Approved EchoLink consumer directory has an overriding mount")
    markers = consumer_marker_snapshot(allow_revoked=True) if allow_revoked else consumer_marker_snapshot()
    if expected_markers is not None and markers != expected_markers:
        raise UpdateError("Dedicated consumer authorization changed during private installation")
    return markers


def validate_public_consumer_record(record: dict[str, Any]) -> None:
    """The public migration may preserve the existing pair, never create M17 authority."""
    digest = hashlib.sha256(b"1\n").hexdigest()
    if (not isinstance(record, dict) or set(record) != PRIVATE_CONSUMER_MARKERS
            or any(value != digest for value in record.values())):
        raise UpdateError("Public authority migration requires the exact reviewed consumer pair")


def public_consumer_snapshot() -> dict[str, str]:
    markers = consumer_marker_snapshot()
    validate_public_consumer_record(markers)
    for name in markers:
        if (ECHOLINK_CONSUMER_SOURCE / name).lstat().st_mode & 0o777 != 0o644:
            raise UpdateError("Unexpected public consumer marker mode")
    return markers


def require_public_consumer_state(markers: dict[str, str], *, revoked: bool) -> None:
    validate_public_consumer_record(markers)
    expected = dict(markers)
    if revoked:
        expected.pop(Path(ECHOLINK_CONSUMER_MARKER).name)
    if consumer_marker_snapshot(allow_revoked=revoked) != expected:
        raise UpdateError("Dedicated public consumer authorization changed")
    for name in expected:
        if (ECHOLINK_CONSUMER_SOURCE / name).lstat().st_mode & 0o777 != 0o644:
            raise UpdateError("Unexpected public consumer marker mode")


def validate_public_authority_record(authority: dict[str, Any], job: str) -> None:
    if not isinstance(authority, dict) or set(authority) != {"hold", "consumerMarkers", "files", "hostMarkers"}:
        raise UpdateError("Invalid public authority transaction record")
    validate_public_authority_hold(authority["hold"])
    validate_public_consumer_record(authority["consumerMarkers"])
    if authority["hold"]["jobId"] != job:
        raise UpdateError("Public authority job identity mismatch")
    files, markers = authority["files"], authority["hostMarkers"]
    if (not isinstance(files, dict) or set(files) != set((*ECHOLINK_DOCKER_FILES, ECHOLINK_DOCKER_UNIT))
            or any(not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v) for v in files.values())
            or files[ECHOLINK_DOCKER_UNIT] != PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA
            or not isinstance(markers, dict)
            or set(markers) != {p.name for p in ECHOLINK_HOST_MARKERS}
            or any(v != hashlib.sha256(b"1\n").hexdigest() for v in markers.values())):
        raise UpdateError("Public authority producer identity is invalid")


def verify_public_authority_files(authority: dict[str, Any]) -> None:
    validate_public_authority_record(authority, authority["hold"]["jobId"])
    require_public_boot_interlock()
    for name, digest in authority["files"].items():
        path = ECHOLINK_DOCKER_UNIT_PATH if name == ECHOLINK_DOCKER_UNIT else ECHOLINK_DOCKER_DEST / name
        if not host_existing(path) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise UpdateError("Public authority producer changed")
    for path in ECHOLINK_HOST_MARKERS:
        if trusted_marker(path) != authority["hostMarkers"][path.name]:
            raise UpdateError("Public authority host marker changed")
    link = ECHOLINK_DOCKER_SERVICE_PATHS[2]
    if (not link.is_symlink() or link.resolve() != ECHOLINK_DOCKER_UNIT_PATH
            or systemd_properties(ECHOLINK_DOCKER_UNIT).get("UnitFileState") != "enabled"):
        raise UpdateError("Public authority boot enablement changed")


def require_public_consumer_transaction(hold: dict[str, Any], markers: dict[str, str]) -> None:
    """No marker changes without a matching persistent hold and prepared journal."""
    validate_public_authority_hold(hold)
    validate_public_consumer_record(markers)
    require_public_boot_interlock()
    if read_public_authority_hold() != hold:
        raise UpdateError("Public consumer transaction does not own the hold")
    journal = transaction_path(hold["jobId"])
    if not host_existing(journal) or journal.stat().st_mode & 0o077:
        raise UpdateError("Public consumer transaction journal is unavailable")
    try:
        record = json.loads(journal.read_bytes())
    except (OSError, ValueError) as exc:
        raise UpdateError("Public consumer transaction journal is invalid") from exc
    if (not isinstance(record, dict) or record.get("schema") != 1
            or record.get("jobId") != hold["jobId"]
            or record.get("phase") not in {"prepared", "backup_ready"}
            or not isinstance(record.get("publicAuthority"), dict)
            or record["publicAuthority"].get("hold") != hold
            or record["publicAuthority"].get("consumerMarkers") != markers):
        raise UpdateError("Public consumer journal identity mismatch")
    validate_public_authority_record(record["publicAuthority"], hold["jobId"])
    verify_public_authority_files(record["publicAuthority"])
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if (state.get("ActiveState") != "inactive" or state.get("MainPID") != "0"
            or state.get("Result") != "success"):
        raise UpdateError("Public consumer change requires a cleanly stopped producer")


def revoke_public_echolink_consumer(hold: dict[str, Any], markers: dict[str, str]) -> None:
    """Revoke only EchoLink. M17 is separately authorized and must remain unchanged."""
    require_public_consumer_transaction(hold, markers)
    require_public_consumer_state(markers, revoked=False)
    (ECHOLINK_CONSUMER_SOURCE / Path(ECHOLINK_CONSUMER_MARKER).name).unlink()
    sync_directory(ECHOLINK_CONSUMER_SOURCE)
    require_public_consumer_state(markers, revoked=True)


def publish_consumer_marker(target: Path) -> None:
    """Atomically publish a complete single-link marker; never overwrite."""
    directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=directory)
        try:
            os.fchmod(fd, 0o644)
            if os.write(fd, b"1\n") != 2:
                raise UpdateError("Incomplete consumer authorization write")
            os.fsync(fd)
            # Following /proc/self/fd/N links the unnamed inode directly. No
            # CAP_DAC_READ_SEARCH or writable staging parent is required.
            libc = ctypes.CDLL(None, use_errno=True)
            linkat = libc.linkat
            linkat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                               ctypes.c_char_p, ctypes.c_int]
            linkat.restype = ctypes.c_int
            if linkat(-100, os.fsencode(f"/proc/self/fd/{fd}"), directory,
                      os.fsencode(target.name), 0x400) != 0:
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error), str(target))
            os.fsync(directory)
            if os.fstat(fd).st_nlink != 1:
                raise UpdateError("Published consumer marker has unexpected links")
        finally:
            os.close(fd)
    finally:
        os.close(directory)


def restore_public_echolink_consumer(hold: dict[str, Any], markers: dict[str, str]) -> None:
    """Restore only the journaled marker after the caller verifies container recovery."""
    require_public_consumer_transaction(hold, markers)
    require_public_consumer_state(markers, revoked=True)
    target = ECHOLINK_CONSUMER_SOURCE / Path(ECHOLINK_CONSUMER_MARKER).name
    # An unnamed inode has no directory entry before publication. A crash
    # cannot leave a staging name or a marker with a second hard link. This
    # requires only write access to the dedicated consumer directory, not /etc.
    publish_consumer_marker(target)
    require_public_consumer_state(markers, revoked=False)


def require_public_radio_idle(selected) -> None:
    """Fresh activity check on the approved Asterisk peer; never infer idle."""
    if selected.web_container != "allscan-reimagined-layered-allscan-1" or selected.asterisk_container != "allstarlink3":
        raise UpdateError("Public authority activity scope is not the reviewed Virtual node")
    backend().validate_active_profile(selected)
    result = run(["/usr/bin/docker", "exec", selected.asterisk_container,
                  "asterisk", "-rx", "rpt xnode 641890"], timeout=10)
    names = ("RPT_TXKEYED", "RPT_ETXKEYED", "RPT_RXKEYED", "RPT_AUTOPATCHUP")
    if (result.returncode or len(result.stdout) > 65536
            or any(re.findall(r"(?m)^" + name + r"=([01])$", result.stdout) != ["0"] for name in names)):
        raise UpdateError("Virtual radio activity is present or cannot be verified; retry when idle")


# The update and recovery units run with ProtectSystem=full (/etc read-only).
# Pausing and restoring the EchoLink consumer marker needs write access to the
# dedicated consumer directory only, granted by this reviewed drop-in.
PUBLIC_AUTHORITY_WRITE_UNITS = ("allscan-reimagined-container-update@.service", RECOVERY_UNIT)
PUBLIC_AUTHORITY_WRITE_DROPIN = "555-public-authority.conf"
PUBLIC_AUTHORITY_WRITE_CONFIG = b"[Service]\nReadWritePaths=/etc/asr-talker-authority-641890-consumer\n"


def require_public_job_write_access() -> None:
    """Admission: both job units must be able to change the consumer marker."""
    for unit in PUBLIC_AUTHORITY_WRITE_UNITS:
        dropin = Path("/etc/systemd/system") / (unit + ".d") / PUBLIC_AUTHORITY_WRITE_DROPIN
        if not host_existing(dropin) or dropin.read_bytes() != PUBLIC_AUTHORITY_WRITE_CONFIG:
            raise UpdateError("Updater cannot pause EchoLink authorization; administrator migration required")
        name = unit.replace("@.service", "@admission.service")
        result = run(["/usr/bin/systemctl", "show", name, "--property=ReadWritePaths", "--no-pager"], timeout=15)
        paths = result.stdout.strip().partition("=")[2].split()
        if result.returncode or str(ECHOLINK_CONSUMER_SOURCE) not in paths:
            raise UpdateError("Updater cannot pause EchoLink authorization; administrator migration required")


def require_public_marker_writable() -> None:
    """In the job, before any stop: the sandbox must allow the marker change."""
    for path in (ECHOLINK_CONSUMER_SOURCE, PUBLIC_AUTHORITY_HOLD.parent):
        if not os.access(path, os.W_OK):
            raise UpdateError("Updater cannot pause EchoLink authorization here; nothing was stopped")


def public_authority_admission(selected, container: dict, meta: dict) -> bool:
    """Read-only preflight admission for the reviewed 641890 authority migration.

    Returns False when no host producer is installed: the ordinary path, which
    still refuses residual consumer authorization. Returns True only when every
    reviewed precondition holds; any other state refuses before downtime.
    Nothing here changes host state. The hold, producer stop and marker
    revocation happen later, under the updater gate, after the exact release
    has been staged and verified by public_authority_candidate.
    """
    web = selected.web_container
    if (web != "allscan-reimagined-layered-allscan-1"
            or not any(os.path.lexists(path) for path in ECHOLINK_DOCKER_SERVICE_PATHS)):
        require_echolink_service_removed(web)
        return False
    if getattr(selected, "asterisk_container", None) != "allstarlink3":
        raise UpdateError("Public authority activity scope is not the reviewed Virtual node")
    unit = ECHOLINK_DOCKER_UNIT_PATH
    if (not host_existing(unit)
            or hashlib.sha256(unit.read_bytes()).hexdigest() != PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA):
        raise UpdateError("The 641890 EchoLink host service needs the reviewed update migration first")
    for name in ECHOLINK_DOCKER_FILES:
        if not host_existing(ECHOLINK_DOCKER_DEST / name):
            raise UpdateError("Public authority producer is incomplete")
    link = ECHOLINK_DOCKER_SERVICE_PATHS[2]
    if not link.is_symlink() or link.resolve() != unit:
        raise UpdateError("Public authority boot enablement is not the reviewed unit")
    for path in ECHOLINK_HOST_MARKERS:
        trusted_marker(path)
    require_public_boot_interlock()
    require_public_job_write_access()
    if read_public_authority_hold() is not None:
        raise UpdateError("Unresolved public authority hold; administrator review required")
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if (state.get("ActiveState") != "active" or state.get("SubState") != "running"
            or state.get("UnitFileState") != "enabled"
            or state.get("Result") != "success" or state.get("NRestarts") != "0"):
        raise UpdateError("Public authority producer is not healthy")
    require_persistent_echolink_consumer(container, meta, public_consumer_snapshot())
    # Recovery must run the same reviewed worker that is installed on the host.
    worker = Path(__file__).resolve()
    installed = HOST_DEST / worker.name
    if not host_existing(installed) or worker.read_bytes() != installed.read_bytes():
        raise UpdateError("Public authority recovery worker is not the installed updater")
    require_public_radio_idle(selected)
    return True


def recovery_contract(source: bytes) -> int | None:
    """Read a worker's declared recovery contract without executing it."""
    try:
        found = [ast.literal_eval(node.value) for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) and len(node.targets) == 1
                 and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id == "RECOVERY_CONTRACT"]
    except (SyntaxError, ValueError):
        return None
    return found[0] if len(found) == 1 and type(found[0]) is int else None


def public_authority_candidate(staged: Path, job: str, release: dict, meta: dict,
                               pinned_offer: dict, host_files: dict[str, bytes]) -> dict:
    """Validate the exact downloaded target before preparing any public change.

    Only a separately qualified preflight may request this path. No migration
    is enabled merely because the package contains these files.
    """
    if (meta.get("webContainer") != "allscan-reimagined-layered-allscan-1"
            or not isinstance(pinned_offer, dict)
            or set(pinned_offer) != {"version", "sha256"}
            or pinned_offer != {k: release.get(k) for k in ("version", "sha256")}):
        raise UpdateError("Public authority migration requires the exact confirmed offer")
    # A crash during helper replacement or rollback must not hand recovery to
    # a worker that cannot interpret this journal. The running worker must be
    # the installed one, and the release's worker must declare the same
    # recovery contract.
    worker = Path(__file__).resolve()
    if (not host_existing(worker) or not host_existing(HOST_DEST / worker.name)
            or worker.read_bytes() != (HOST_DEST / worker.name).read_bytes()):
        raise UpdateError("Public authority recovery worker is not the installed updater")
    target = host_files.get(worker.name)
    if target is None or (target != worker.read_bytes()
                          and recovery_contract(target) != RECOVERY_CONTRACT):
        raise UpdateError("Public authority recovery worker identity differs")
    payload = staged / "payload"
    unit = payload / "ops/talker-authority" / ECHOLINK_DOCKER_UNIT
    if not unit.is_file() or unit.is_symlink() or not host_existing(ECHOLINK_DOCKER_UNIT_PATH):
        raise UpdateError("Verified public authority unit unavailable")
    if reviewed_public_echolink_unit(ECHOLINK_DOCKER_UNIT_PATH.read_bytes(), unit.read_bytes()) != "current":
        raise UpdateError("Reviewed public authority host migration must be completed first")
    files = {ECHOLINK_DOCKER_UNIT: hashlib.sha256(unit.read_bytes()).hexdigest()}
    for name in ECHOLINK_DOCKER_FILES:
        source, installed = payload / "scripts" / name, ECHOLINK_DOCKER_DEST / name
        if not source.is_file() or source.is_symlink() or not host_existing(installed) or source.read_bytes() != installed.read_bytes():
            raise UpdateError("Public authority producer differs from verified package")
        files[name] = hashlib.sha256(installed.read_bytes()).hexdigest()
    authority = {"hold": {"schema": 1, "node": "641890", "jobId": job, **pinned_offer},
                 "consumerMarkers": public_consumer_snapshot(), "files": files,
                 "hostMarkers": {p.name: trusted_marker(p) for p in ECHOLINK_HOST_MARKERS}}
    verify_public_authority_files(authority)
    require_public_marker_writable()
    if read_public_authority_hold() is not None:
        raise UpdateError("Unresolved public authority hold")
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if (state.get("ActiveState") != "active" or state.get("SubState") != "running"
            or state.get("Result") != "success" or state.get("NRestarts") != "0"):
        raise UpdateError("Public authority producer is not healthy")
    require_persistent_echolink_consumer(inspect(meta["webContainer"]), meta, authority["consumerMarkers"])
    return authority


def quiesce_public_authority(authority: dict[str, Any]) -> None:
    """Recover from either side of a stop or marker transition, under the gate."""
    hold, markers = authority["hold"], authority["consumerMarkers"]
    verify_public_authority_files(authority)
    claim_public_authority_hold(hold)
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if state.get("ActiveState") == "active":
        run(["/usr/bin/systemctl", "stop", ECHOLINK_DOCKER_UNIT], timeout=60, check=True)
    require_public_consumer_transaction(hold, markers)
    if os.path.lexists(ECHOLINK_CONSUMER_SOURCE / Path(ECHOLINK_CONSUMER_MARKER).name):
        revoke_public_echolink_consumer(hold, markers)
    require_public_consumer_state(markers, revoked=True)


def restore_public_authority(authority: dict[str, Any], meta: dict, version: str) -> None:
    """Re-arm only on a verified container with its original consumer bind."""
    hold, markers = authority["hold"], authority["consumerMarkers"]
    web = meta["webContainer"]
    require_public_consumer_transaction(hold, markers)
    if not healthy(web, version):
        raise UpdateError("Cannot restore public authority to an unhealthy container")
    revoked = {k:v for k,v in markers.items() if k != Path(ECHOLINK_CONSUMER_MARKER).name}
    require_persistent_echolink_consumer(inspect(web), meta, revoked, allow_revoked=True)
    restore_public_echolink_consumer(hold, markers)
    require_persistent_echolink_consumer(inspect(web), meta, markers)
    verify_public_authority_files(authority)
    boundary = int(time.time())
    # The persistent condition must be lifted before systemd can start the
    # producer. All container and authorization checks precede this point.
    release_public_authority_hold(hold)
    try:
        run(["/usr/bin/systemctl", "start", ECHOLINK_DOCKER_UNIT], timeout=60, check=True)
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            state = systemd_properties(ECHOLINK_DOCKER_UNIT)
            if state.get("ActiveState") == "failed":
                raise UpdateError("Public EchoLink authority failed; administrator review required")
            feed = run(["/usr/bin/docker", "exec", web, "/usr/bin/head", "-c", "2097153",
                        "/run/asr-echolink-identity/sessions.json"], timeout=10)
            if (state.get("ActiveState") == "active" and state.get("SubState") == "running"
                    and state.get("UnitFileState") == "enabled" and state.get("NRestarts") == "0"
                    and state.get("Result") == "success" and feed.returncode == 0
                    and fresh_echolink_feed(feed.stdout, now=time.time(), not_before=boundary)):
                verify_public_authority_files(authority)
                require_public_consumer_state(markers, revoked=False)
                return
            time.sleep(1)
        raise UpdateError("Public EchoLink authority did not publish a fresh feed")
    except Exception:
        # Fail closed on a failed start or feed check. Do not re-create a
        # disarmed producer flag, and do not allow another reboot activation.
        claim_public_authority_hold(hold)
        run(["/usr/bin/systemctl", "stop", ECHOLINK_DOCKER_UNIT], timeout=60, check=True)
        raise


def fresh_echolink_feed(raw: str, *, now: float, not_before: int) -> bool:
    """Reject stale, future-dated, malformed or wrong-node identity evidence."""
    if len(raw) > 2097152:
        return False
    try:
        value = json.loads(raw)
        stamp = value.get("generated")
        return (type(value.get("schema")) is int and value["schema"] == 1
                and value.get("authority") == "asr_echolink_session"
                and value.get("node") == "641890" and type(stamp) is int
                and stamp >= not_before and 0 <= now - stamp <= 5
                and isinstance(value.get("current"), dict)
                and isinstance(value.get("sessions"), dict))
    except (ValueError, AttributeError, TypeError):
        return False


def echolink_candidate_snapshot(
    staged: Path,
    *,
    require_active: bool,
    consumer_markers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Prove that the live manual producer is exactly the candidate package."""
    payload = staged / "payload" if (staged / "payload").is_dir() else staged
    sources = {name: payload / "scripts" / name for name in ECHOLINK_DOCKER_FILES}
    sources[ECHOLINK_DOCKER_UNIT] = payload / "ops/talker-authority" / ECHOLINK_DOCKER_UNIT
    installed = {name: ECHOLINK_DOCKER_DEST / name for name in ECHOLINK_DOCKER_FILES}
    installed[ECHOLINK_DOCKER_UNIT] = ECHOLINK_DOCKER_UNIT_PATH
    hashes: dict[str, str] = {}
    for name, source in sources.items():
        target = installed[name]
        if (not source.is_file() or source.is_symlink() or not host_existing(target)
                or source.read_bytes() != target.read_bytes()):
            raise UpdateError("Installed EchoLink authority does not match the private candidate")
        hashes[name] = hashlib.sha256(target.read_bytes()).hexdigest()
    marker_hashes = {path.name: trusted_marker(path) for path in ECHOLINK_HOST_MARKERS}
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if state.get("UnitFileState") not in {"disabled", "static"}:
        raise UpdateError("EchoLink authority boot activation must remain disabled")
    if os.path.lexists(ECHOLINK_DOCKER_SERVICE_PATHS[2]):
        raise UpdateError("EchoLink authority boot activation link is present")
    active = state.get("ActiveState") == "active" and state.get("SubState") == "running"
    if require_active and not active:
        raise UpdateError("EchoLink authority service must be active before private installation")
    snapshot = {"schema": 1, "unit": ECHOLINK_DOCKER_UNIT, "wasActive": active,
                "files": hashes, "markers": marker_hashes}
    if consumer_markers is not None:
        snapshot["consumerMarkers"] = consumer_markers
    return snapshot


def validate_echolink_snapshot_record(snapshot: dict[str, Any]) -> None:
    consumer_markers = snapshot.get("consumerMarkers") if isinstance(snapshot, dict) else None
    if (not isinstance(snapshot, dict) or snapshot.get("schema") != 1
            or snapshot.get("unit") != ECHOLINK_DOCKER_UNIT
            or snapshot.get("wasActive") is not True
            or not isinstance(snapshot.get("files"), dict)
            or not isinstance(snapshot.get("markers"), dict)
            or set(snapshot["files"]) != set((*ECHOLINK_DOCKER_FILES, ECHOLINK_DOCKER_UNIT))
            or set(snapshot["markers"]) != {path.name for path in ECHOLINK_HOST_MARKERS}
            or any(not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                   for digest in (*snapshot["files"].values(), *snapshot["markers"].values()))):
        raise UpdateError("Private candidate EchoLink transaction is invalid")
    if consumer_markers is not None:
        required = Path(ECHOLINK_CONSUMER_MARKER).name
        if (not isinstance(consumer_markers, dict) or required not in consumer_markers
                or not set(consumer_markers) <= PRIVATE_CONSUMER_MARKERS
                or any(not isinstance(digest, str)
                       or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                       for digest in consumer_markers.values())):
            raise UpdateError("Private candidate consumer authorization is invalid")


def verify_echolink_snapshot(snapshot: dict[str, Any]) -> None:
    validate_echolink_snapshot_record(snapshot)
    for name, digest in snapshot["files"].items():
        path = ECHOLINK_DOCKER_UNIT_PATH if name == ECHOLINK_DOCKER_UNIT else ECHOLINK_DOCKER_DEST / name
        if not host_existing(path) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise UpdateError("EchoLink authority changed during private installation")
    for path in ECHOLINK_HOST_MARKERS:
        if trusted_marker(path) != snapshot["markers"][path.name]:
            raise UpdateError("EchoLink authority marker changed during private installation")
    if ("consumerMarkers" in snapshot
            and consumer_marker_snapshot() != snapshot["consumerMarkers"]):
        raise UpdateError("Consumer authorization changed during private installation")


def stop_echolink_authority(snapshot: dict[str, Any]) -> None:
    verify_echolink_snapshot(snapshot)
    run(["/usr/bin/systemctl", "stop", ECHOLINK_DOCKER_UNIT], timeout=60, check=True)
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if state.get("ActiveState") != "inactive":
        raise UpdateError("EchoLink authority service did not stop cleanly")
    verify_echolink_snapshot(snapshot)


def quiesce_echolink_before_rollback(snapshot: dict[str, Any]) -> bool:
    """Do not recreate a web container under a running identity producer.

    If the service has already failed and disarmed, rollback of the web
    container remains possible, but automatic authority reactivation is not.
    """
    state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if state.get("ActiveState") == "active":
        stop_echolink_authority(snapshot)
        state = systemd_properties(ECHOLINK_DOCKER_UNIT)
    if (state.get("ActiveState") not in {"inactive", "failed"}
            or state.get("MainPID") != "0"):
        raise UpdateError("EchoLink authority not verified stopped; rollback requires review")
    return state.get("ActiveState") == "inactive" and state.get("Result") == "success"


def restore_echolink_authority(snapshot: dict[str, Any], web_container: str) -> None:
    verify_echolink_snapshot(snapshot)
    boundary = int(time.time())
    run(["/usr/bin/systemctl", "start", ECHOLINK_DOCKER_UNIT], timeout=60, check=True)
    # The producer has its own 60-second readiness deadline.
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        state = systemd_properties(ECHOLINK_DOCKER_UNIT)
        if state.get("ActiveState") == "failed":
            raise UpdateError("EchoLink authority failed; administrator review required")
        feed = run(["/usr/bin/docker", "exec", web_container, "/usr/bin/head", "-c",
                    "2097153", "/run/asr-echolink-identity/sessions.json"], timeout=10)
        if (state.get("ActiveState") == "active" and state.get("SubState") == "running"
                and state.get("UnitFileState") == "disabled" and state.get("NRestarts") == "0"
                and state.get("Result") == "success" and feed.returncode == 0
                and fresh_echolink_feed(feed.stdout, now=time.time(), not_before=boundary)):
            verify_echolink_snapshot(snapshot)
            return
        time.sleep(1)
    raise UpdateError("EchoLink authority did not publish a fresh identity feed")


def image_identity(tag: str) -> str:
    if re.fullmatch(r"allscan-reimagined:[a-zA-Z0-9_.-]{1,120}", tag) is None:
        raise UpdateError("Invalid private candidate image tag")
    result = run(["/usr/bin/docker", "image", "inspect", tag, "--format", "{{.Id}}"], timeout=30)
    identity = result.stdout.strip()
    if result.returncode or re.fullmatch(r"sha256:[a-f0-9]{64}", identity) is None:
        raise UpdateError("Private candidate image is unavailable")
    return identity


def validate_private_candidate(record: dict[str, Any]) -> dict[str, Any]:
    try:
        archive = Path(record["archive"])
        digest = record["sha256"]
        version = record["version"]
        image = record["image"]
        image_id = record["imageId"]
        workflow_sha = record["workflowSha256"]
    except (KeyError, TypeError) as exc:
        raise UpdateError("Invalid private candidate authorization") from exc
    expected = {"archive", "sha256", "version", "image", "imageId", "workflowSha256"}
    if (set(record) != expected or not archive.is_absolute()
            or re.fullmatch(r"[a-f0-9]{64}", digest) is None
            or VERSION_RE.fullmatch(version) is None
            or re.fullmatch(r"allscan-reimagined:[a-zA-Z0-9_.-]{1,120}", image) is None
            or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
            or re.fullmatch(r"[a-f0-9]{64}", workflow_sha) is None):
        raise UpdateError("Invalid private candidate authorization")
    if (not host_existing(archive) or archive.parent != WORK / "private-candidates"
            or hashlib.sha256(archive.read_bytes()).hexdigest() != digest):
        raise UpdateError("Private candidate archive identity changed")
    if image_identity(image) != image_id:
        raise UpdateError("Private candidate image identity changed")
    current_workflow = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    if current_workflow != workflow_sha:
        raise UpdateError("Private candidate workflow identity changed")
    return record


def preflight(include_release: bool = False, *, private: dict[str, Any] | None = None,
              staged: Path | None = None) -> dict[str, Any]:
    selected = profile()
    backend().validate_active_profile(selected)
    private_record = validate_private_candidate(private) if private is not None else None
    if private_record is not None and staged is None:
        raise UpdateError("Private candidate staging is unavailable")
    container = inspect(selected.web_container)
    meta = compose_metadata(container)
    meta = approved_compose(meta)
    public_admitted = False
    if private_record is None:
        public_admitted = public_authority_admission(selected, container, meta)
    # A manually stopped service must stay stopped across a daemon/host reboot
    # while its helpers are being replaced. Do not support "always" policies.
    validate_restart_policy(container, meta)
    # Both fresh installations and the explicit legacy bootstrap install this
    # service. Refuse browser upgrades before downtime if it is not enabled.
    if run(["/usr/bin/systemctl", "is-enabled", "--quiet", RECOVERY_UNIT], timeout=15).returncode:
        raise UpdateError("Host updater recovery service is not enabled; administrator migration required")
    mounts = persistent_mounts(container)
    if private_record is None:
        check = release_check(selected.web_container)
        if not check["updateAvailable"]:
            raise UpdateError("ASR is up to date")
        authority = None
    else:
        check = {"installedVersion": installed_version(selected.web_container),
                 "availableVersion": private_record["version"], "updateAvailable": True,
                 "release": {"version": private_record["version"],
                             "sha256": private_record["sha256"], "url": "private-candidate"}}
        consumer_markers = require_persistent_echolink_consumer(container, meta)
        authority = echolink_candidate_snapshot(
            staged, require_active=True, consumer_markers=consumer_markers)
    if run(["/usr/bin/docker", "compose", "version"]).returncode:
        raise UpdateError("Docker Compose is unavailable")
    if shutil.disk_usage(BACKUPS).free < 2 * 1024 ** 3 or shutil.disk_usage(WORK).free < 2 * 1024 ** 3:
        raise UpdateError("Insufficient free space for image build and rollback backup")
    result = {"ok": True, "installedVersion": check["installedVersion"],
              "availableVersion": check["availableVersion"], "compatible": True,
              "diskSpace": "sufficient", "services": "ready", "configuration": "valid",
              "backup": "ready", "restartRequired": True, "rebootRequired": False,
              "updateMode": "container"}
    if include_release:
        result.update({"release": check["release"], "compose": meta, "mounts": mounts})
        if private_record is not None:
            result.update({"privateCandidate": private_record, "echoLinkAuthority": authority})
        if public_admitted:
            result["publicAuthorityQualified"] = True
    return result


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def status(job: str, state: str, **extra: Any) -> dict[str, Any]:
    if JOB_RE.fullmatch(job) is None or state not in ACTIVE | TERMINAL:
        raise UpdateError("Invalid update status")
    STATE.mkdir(parents=True, exist_ok=True)
    data = {"ok": state != "failed", "jobId": job, "state": state,
            "transactionSchema": 1, "updatedAt": now(), **extra}
    atomic_host_file(STATE / f"{job}.json",
                     (json.dumps(data, separators=(",", ":")) + "\n").encode(), 0o600)
    return data


def read_status(job: str) -> dict[str, Any]:
    if JOB_RE.fullmatch(job) is None:
        raise UpdateError("Invalid update job ID")
    try:
        data = json.loads((STATE / f"{job}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpdateError("Update job was not found") from exc
    if not isinstance(data, dict) or data.get("jobId") != job or data.get("state") not in ACTIVE | TERMINAL:
        raise UpdateError("Update status is invalid")
    return data


def requires_recovery(data: dict) -> bool:
    return data["state"] in ACTIVE or (data["state"] == "failed"
                                        and data.get("manualInterventionRequired") is True)


def clear_resolved_failed_units(current: str | None = None) -> list[str]:
    """Reset systemd's failed state for update jobs that are already resolved.

    A job that failed and was later recovered (or refused cleanly) leaves its
    template unit in the failed state, which host health monitors report until
    the next reboot. Only units whose job status is terminal and needs no
    recovery are reset; never the running job, never an unresolved one.
    Best effort: never raises.
    """
    cleared = []
    try:
        for path in sorted(STATE.glob("[0-9]*.json")) if STATE.exists() else []:
            job = path.stem
            if JOB_RE.fullmatch(job) is None or job == current:
                continue
            try:
                data = read_status(job)
            except UpdateError:
                continue
            if data["state"] not in TERMINAL or requires_recovery(data):
                continue
            unit = f"allscan-reimagined-container-update@{job}.service"
            shown = run(["/usr/bin/systemctl", "show", "--property=ActiveState", "--value", unit], timeout=15)
            if shown.returncode == 0 and shown.stdout.strip() == "failed":
                if run(["/usr/bin/systemctl", "reset-failed", unit], timeout=15).returncode == 0:
                    cleared.append(job)
    except Exception:
        pass
    return cleared


def active_jobs() -> bool:
    # Orphaned public holds must block new work even without an active status.
    if os.path.lexists(PUBLIC_AUTHORITY_HOLD):
        return True
    if not STATE.exists():
        return False
    return any(requires_recovery(read_status(path.stem))
               for path in STATE.glob("[0-9]*.json") if JOB_RE.fullmatch(path.stem))


def guard(*, wait_seconds: float = 0):
    GATE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(GATE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o022):
        os.close(fd)
        raise UpdateError("Unsafe container update lock")
    handle = os.fdopen(fd, "a+")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError as exc:
            if time.monotonic() >= deadline:
                handle.close()
                raise UpdateError("Another maintenance operation is running") from exc
            time.sleep(0.05)


@contextmanager
def maintenance_writer_guard():
    # Same configuration-writer locks as independent Standard Bridge controls.
    # Already holding GATE; take the remaining locks nonblocking to avoid
    # deadlocks with existing setup or lifecycle operations.
    names = ("allscan-reimagined-rollback.lock",
             "allscan-reimagined-bridge-setup.lock",
             "allscan-reimagined-bridge-lifecycle.lock",
             "allscan-reimagined-m17-qualification.lock",
             "allscan-reimagined-net-bridge-mode.lock")
    with ExitStack() as stack:
        for name in names:
            fd = os.open(GATE.parent / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o022):
                raise UpdateError("Unsafe ASR configuration writer lock")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise UpdateError("ASR bridge maintenance is active; retry update later") from exc
        yield


def queue(offer=None) -> dict[str, Any]:
    with guard():
        if active_jobs():
            raise UpdateError("Another maintenance operation is running")
        job = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)
        status(job, "queued", **({"offer": native_updater().validate_offer(offer)} if offer is not None else {}))
        result = run(["/usr/bin/systemctl", "start", "--no-block",
                      f"allscan-reimagined-container-update@{job}.service"])
        if result.returncode:
            status(job, "failed", message="Update could not start.",
                   failureReason="The host update worker could not start.",
                   restoration="not_needed", manualInterventionRequired=False)
            raise UpdateError("Update job could not start")
        return read_status(job)


def queue_private_candidate(archive: Path, digest: str, version: str, image: str,
                            image_id: str, authorization: str) -> dict[str, Any]:
    if os.geteuid() != 0:
        raise UpdateError("Private candidate installation requires an administrator")
    if authorization != digest or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
        raise UpdateError("Private candidate authorization does not match the archive")
    if VERSION_RE.fullmatch(version) is None or image_identity(image) != image_id:
        raise UpdateError("Private candidate image authorization is invalid")
    if archive.is_symlink() or not archive.is_file():
        raise UpdateError("Private candidate archive is unsafe")
    verifier = native_updater()
    size = archive.stat().st_size
    if size <= 0 or size > verifier.MAX_ARCHIVE:
        raise UpdateError("Private candidate archive size is invalid")
    payload = archive.read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise UpdateError("Private candidate archive checksum mismatch")
    with guard():
        if active_jobs():
            raise UpdateError("Another maintenance operation is running")
        private_dir = WORK / "private-candidates"
        private_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        info = private_dir.stat()
        if (private_dir.is_symlink() or info.st_uid != 0 or info.st_mode & 0o077):
            raise UpdateError("Private candidate cache is unsafe")
        cached = private_dir / f"{digest}.tar.gz"
        atomic_host_file(cached, payload, 0o600)
        temporary = Path(tempfile.mkdtemp(prefix="asr-private-validate-", dir=WORK))
        try:
            staged = verifier.stage_release(cached, temporary / "stage", version)
            if not (staged / "container/Dockerfile.layered").is_file():
                raise UpdateError("Private candidate lacks a container image definition")
            release_inventory(staged)
            echolink_candidate_snapshot(staged, require_active=True)
            record = {"archive": str(cached), "sha256": digest, "version": version,
                      "image": image, "imageId": image_id,
                      "workflowSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
            validate_private_candidate(record)
            job = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)
            status(job, "queued", privateCandidate=record)
            result = run(["/usr/bin/systemctl", "start", "--no-block",
                          f"allscan-reimagined-container-update@{job}.service"])
            if result.returncode:
                status(job, "failed", message="Private candidate installation could not start.",
                       failureReason="The host update worker could not start.",
                       restoration="not_needed", manualInterventionRequired=False)
                raise UpdateError("Private candidate job could not start")
            return read_status(job)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)


def safe_archive_members(archive: tarfile.TarFile, destination: Path) -> None:
    root = destination.resolve()
    for member in archive.getmembers():
        parts = PurePosixPath(member.name).parts
        if (not parts or member.name.startswith("/") or any(part in {"", ".", ".."} for part in parts)
                or member.issym() or member.islnk() or not (member.isfile() or member.isdir())):
            raise UpdateError("Rollback backup contains an unsafe entry")
        target = destination.joinpath(*parts).resolve()
        if target != root and root not in target.parents:
            raise UpdateError("Rollback backup escaped its volume")


def host_inventory(host_files=HOST_FILES, control_files=CONTROL_FILES, support_files=SUPPORT_FILES, zello_names=()) -> dict[str, tuple[str, Path, int]]:
    # Fixed destinations; never accept a host path from an archive or request.
    groups = (host_files, control_files, support_files)
    names = [name for group in groups for name in group]
    reserved = {"asr-container-host-install.py", "asr-tgif-dmr-proxy.py", "asr-tgif-standalone-relay.py"}
    if (any(not isinstance(name, str) or not re.fullmatch(r"asr[-_][a-z0-9_-]+\.py", name) for name in names)
            or len(names) != len(set(names)) or reserved.intersection(names)
            or any(not name.startswith("asr-") for name in control_files)):
        raise UpdateError("Invalid release host inventory")
    # Older verified release inventories predate the host DMR watcher helper.
    required_controls = tuple(name for name in CONTROL_FILES if name != "asr-bridge-control.py")
    # Older signed releases and rollback inventories may predate the host roster publisher.
    maintenance_hosts = frozenset(name for name in HOST_FILES if name.startswith("asr-maintenance-"))
    offered_maintenance = maintenance_hosts.intersection(host_files)
    if offered_maintenance and offered_maintenance != maintenance_hosts:
        raise UpdateError("Release has an incomplete maintenance helper set")
    if os.path.lexists(Path("/etc/asr-maintenance/maintenance-writers-enrolled")) and offered_maintenance != maintenance_hosts:
        raise UpdateError("Enrolled host requires the complete maintenance helper set")
    # Releases before the D-Star Docker fix (#638) do not ship the AMBE stick
    # server; releases before #708 do not ship the bridge-path Kick filter.
    required_hosts = tuple(name for name in HOST_FILES
                           if name not in {"asr-host-bridge-clients.py", "asr-echolink-setup.py", "asr-ambe-usb-server.py",
                                           "asr_kick_admin.py", "asr-bridge-kick-filter.py", "asr-bridge-kick-filter-setup.py",
                                           "asr-bridge-setup-zello.py", "asr-bridge-setup-zello-install.py",
                                           "asr-bridge-setup-zello-isolated.py", "asr-container-zello-dashboard.py",
                                           "asr-zello-session-patch.py"}
                           and name not in maintenance_hosts)
    if not all(set(required) <= set(actual) for required, actual in zip((required_hosts, required_controls, SUPPORT_FILES), groups)):
        raise UpdateError("Release host inventory removed a required helper")
    entries = {}
    for name in (*host_files, "asr-container-host-install.py"):
        entries[name] = ("payload/scripts/" + name, HOST_DEST / name, 0o755)
    for name in control_files:
        entries[name] = ("payload/scripts/" + name, CONTROL_DEST / ("allscan-reimagined-" + name.removeprefix("asr-").removesuffix(".py")), 0o755)
    for name in support_files:
        entries[name] = ("payload/scripts/" + name, CONTROL_DEST / name, 0o644)
    if not set(zello_names) <= set(ZELLO_NAMES):
        raise UpdateError("Invalid release host inventory")
    for key in zello_names:
        name = key.removeprefix(ZELLO_PREFIX)
        if name == ZELLO_UNIT:
            entries[key] = ("payload/scripts/systemd/" + name, ZELLO_DIR / name, 0o644)
        else:
            entries[key] = ("payload/scripts/" + name, ZELLO_DIR / name, 0o755)
    entries["asr-tgif-dmr-proxy.py"] = ("payload/runtime/dmr/asr-tgif-dmr-proxy.py", HOST_DEST / "asr-tgif-dmr-proxy.py", 0o755)
    entries["asr-tgif-standalone-relay.py"] = ("payload/scripts/bridge-relays/asr-tgif-standalone-relay.py", HOST_DEST / "bridge-relays/asr-tgif-standalone-relay.py", 0o755)
    if len({target for _, target, _ in entries.values()}) != len(entries):
        raise UpdateError("Release host inventory contains duplicate destinations")
    return entries


def release_inventory(staged: Path, *, local_checkout: bool = False):
    source = staged / ("scripts/asr-container-host-install.py" if local_checkout else "payload/scripts/asr-container-host-install.py")
    if source.is_symlink() or not source.is_file():
        raise UpdateError("Verified release lacks host installer")
    # Read the release's literal inventory without executing its Python.
    groups = {}
    schema = []
    for node in ast.parse(source.read_text()).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "HOST_UPDATER_INFRASTRUCTURE_SCHEMA"):
            schema.append(ast.literal_eval(node.value))
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id in {"HOST_FILES", "CONTROL_FILES", "SUPPORT_FILES"}:
            if node.targets[0].id in groups:
                raise UpdateError("Duplicate release host inventory group")
            value = ast.literal_eval(node.value)
            if not isinstance(value, (list, tuple)):
                raise UpdateError("Invalid release host inventory")
            groups[node.targets[0].id] = tuple(value)
    if schema != [HOST_UPDATER_INFRASTRUCTURE_SCHEMA]:
        raise UpdateError("Release requires a different host updater infrastructure migration")
    if set(groups) != {"HOST_FILES", "CONTROL_FILES", "SUPPORT_FILES"}:
        raise UpdateError("Release host inventory is incomplete")
    return host_inventory(*(groups[key] for key in ("HOST_FILES", "CONTROL_FILES", "SUPPORT_FILES")),
                          zello_names=ZELLO_NAMES if ZELLO_DIR.is_dir() and not ZELLO_DIR.is_symlink() else ())


def host_payload(staged: Path, inventory=None, *, local_checkout: bool = False) -> dict[str, bytes]:
    result = {}
    for name, (relative, target, _) in list((inventory or host_inventory()).items()):
        source = staged / (relative.removeprefix("payload/") if local_checkout else relative)
        if name.startswith(ZELLO_PREFIX) and not source.exists() and not source.is_symlink():
            # An older release (rollback target) predates these files; leave
            # the installed ones alone.
            if inventory is not None:
                inventory.pop(name, None)
            continue
        if source.is_symlink() or not source.is_file():
            raise UpdateError("Verified release lacks host helper: " + name)
        # Installed helper parents must already exist and be privileged.
        for directory in (target.parent, *target.parent.parents):
            if directory.is_symlink() or not directory.is_dir():
                raise UpdateError("Host helper destination is unsafe")
            info = directory.stat()
            # Only inspect the immediate managed directory; /tmp and test
            # fixtures can have different ownership/permissions.
            if directory == target.parent and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
                raise UpdateError("Host helper destination is not protected")
        host_existing(target)
        result[name] = source.read_bytes()
        # Catch invalid Python before the current container is stopped. The
        # inventory also carries a systemd unit, which is not Python.
        if not name.endswith(".py"):
            continue
        try:
            compile(result[name], name, "exec")
        except (ValueError, SyntaxError) as exc:
            raise UpdateError("Invalid release host helper: " + name) from exc
    return result


def host_existing(target: Path) -> bool:
    if target.is_symlink():
        raise UpdateError("Unsafe host helper symlink")
    if not target.exists():
        return False
    info = target.stat()
    if not target.is_file() or info.st_uid != os.geteuid() or info.st_mode & 0o022 or info.st_nlink != 1:
        raise UpdateError("Unsafe installed host helper")
    return True


def sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_host_file(target: Path, content: bytes, mode: int) -> None:
    host_existing(target)
    fd, temporary = tempfile.mkstemp(prefix=".asr-host-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        sync_directory(target.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def backup_host_helpers(backup: Path, inventory=None) -> None:
    directory = backup / "host-helpers"
    directory.mkdir(mode=0o700)
    inventory = inventory or host_inventory()
    manifest = {}
    for name, (_, target, _) in inventory.items():
        if not host_existing(target):
            manifest[name] = None
            continue
        content = target.read_bytes()
        atomic_host_file(directory / name, content, 0o600)
        manifest[name] = {"mode": target.stat().st_mode & 0o777, "sha256": hashlib.sha256(content).hexdigest()}
    # A complete manifest is the commit point for a usable host backup.
    locations = {name: ("host" if target.parent == HOST_DEST else "control" if target.parent == CONTROL_DEST and name != "asr_bridge_status.py" and mode == 0o755 else "support" if target.parent == CONTROL_DEST else "zello" if target.parent == ZELLO_DIR else "relay") for name, (_, target, mode) in inventory.items()}
    atomic_host_file(directory / "manifest.json", json.dumps({"schema": 1, "files": manifest, "locations": locations}, sort_keys=True).encode(), 0o600)
    sync_directory(backup)
    read_host_backup(backup)


STANDARD_ACTIVITY_UNIT = Path("/etc/systemd/system/allscan-reimagined-standard-dmr-activity.service")


def refresh_host_activity_publisher() -> None:
    # The fixed publisher is a long-running Python process. Updating its file
    # alone does not change the loaded code. Never start a disabled/stopped
    # publisher or restart any radio service; legacy hosts may lack the unit.
    if not os.path.lexists(STANDARD_ACTIVITY_UNIT):
        return
    if not host_existing(STANDARD_ACTIVITY_UNIT):
        raise UpdateError("Unsafe Standard Bridge activity publisher unit")
    result = run(["/usr/bin/systemctl", "try-restart", STANDARD_ACTIVITY_UNIT.name], timeout=30)
    if result.returncode:
        raise UpdateError("Standard Bridge activity publisher reload failed")


def bridge_runtime_root() -> Path:
    try:
        configured = json.loads(PROFILE.read_text()).get("runtimeHostRoot")
    except (OSError, ValueError, AttributeError):
        configured = None
    return Path(configured) if isinstance(configured, str) and configured.startswith("/") else Path("/opt/allscan-reimagined-bridges")


def refresh_bridge_proxies(content: bytes, root: Path | None = None) -> list[str]:
    """Bring each installed DMR bridge's TGIF proxy copy up to date.

    The DMR installer copies the proxy into the bridge when it is created and
    nothing else refreshed it, so bridges made before Beta 8.9.1 kept a proxy
    that never confirms TGIF dynamic disconnect. Owner and mode are kept and
    links are never followed. No radio service is restarted here; the bridge
    loads the new proxy on its next start."""
    root = root or bridge_runtime_root()
    changed = []
    if root.is_symlink() or not root.is_dir():
        return changed
    for bridge_dir in sorted(root.iterdir()):
        mmdvm = bridge_dir / "mmdvm"
        target = mmdvm / "asr-tgif-dmr-proxy.py"
        if bridge_dir.is_symlink() or mmdvm.is_symlink() or target.is_symlink() or not target.is_file():
            continue
        if target.read_bytes() == content:
            continue
        info = target.stat()
        atomic_host_file(target, content, info.st_mode & 0o777)
        os.chown(target, info.st_uid, info.st_gid)
        changed.append(bridge_dir.name)
    return changed


def install_host_helpers(payload: dict[str, bytes], inventory=None) -> None:
    inventory = inventory or host_inventory()
    if set(payload) != set(inventory):
        raise UpdateError("Incomplete host helper payload")
    publisher = inventory.get("asr_bridge_status.py")
    refresh_publisher = publisher is not None and (
        not host_existing(publisher[1]) or publisher[1].read_bytes() != payload["asr_bridge_status.py"])
    # Publish the broker last, after its dependencies are available.
    for name in sorted(inventory, key=lambda n: n == "asr-container-host-broker.py"):
        _, target, mode = inventory[name]
        atomic_host_file(target, payload[name], mode)
    for name, (_, target, mode) in inventory.items():
        if (not host_existing(target) or target.read_bytes() != payload[name]
                or target.stat().st_mode & 0o777 != mode):
            raise UpdateError("Host helper verification failed: " + name)
    if refresh_publisher:
        refresh_host_activity_publisher()
    if "asr-tgif-dmr-proxy.py" in payload:
        refresh_bridge_proxies(payload["asr-tgif-dmr-proxy.py"])


def read_host_backup(backup: Path):
    directory = backup / "host-helpers"
    manifest_file = directory / "manifest.json"
    if not directory.exists() and not directory.is_symlink():
        return None  # Legacy backups predate host-helper changes.
    if (directory.is_symlink() or not directory.is_dir()
            or directory.stat().st_uid != os.geteuid() or directory.stat().st_mode & 0o077):
        raise UpdateError("Host helper backup directory is unsafe")
    if not host_existing(manifest_file):
        raise UpdateError("Host helper backup manifest is unsafe")
    record = json.loads(manifest_file.read_text())
    if record.get("schema") != 1:
        raise UpdateError("Invalid host helper backup schema")
    manifest = record["files"]
    locations = record["locations"]
    special = {"asr-container-host-install.py", "asr-tgif-dmr-proxy.py", "asr-tgif-standalone-relay.py"}
    inventory = host_inventory(*(tuple(name for name, kind in locations.items() if kind == category and name not in special) for category in ("host", "control", "support")),
                              zello_names=tuple(name for name, kind in locations.items() if kind == "zello"))
    if set(manifest) != set(inventory) or set(locations) != set(inventory):
        raise UpdateError("Invalid host helper backup inventory")
    contents = {}
    for name, record in manifest.items():
        if record is not None:
            source = directory / name
            if not host_existing(source):
                raise UpdateError("Missing host helper backup")
            content = source.read_bytes()
            if hashlib.sha256(content).hexdigest() != record["sha256"] or not isinstance(record["mode"], int) or record["mode"] & ~0o777 or record["mode"] & 0o022:
                raise UpdateError("Invalid host helper backup")
            contents[name] = content
    return inventory, manifest, contents


def restore_host_helpers(backup: Path) -> None:
    data = read_host_backup(backup)
    if data is None:
        return
    inventory, manifest, contents = data
    publisher = inventory.get("asr_bridge_status.py")
    # On interrupted rollback the disk may already contain the old bytes while
    # the process still has newer code; refresh whenever restoring this helper.
    for name in sorted(inventory, key=lambda n: n == "asr-container-host-broker.py"):
        _, target, _ = inventory[name]
        if manifest[name] is None:
            if host_existing(target):
                target.unlink()
                sync_directory(target.parent)
        else:
            atomic_host_file(target, contents[name], manifest[name]["mode"])
    for name, (_, target, _) in inventory.items():
        if manifest[name] is None:
            if host_existing(target):
                raise UpdateError("Host rollback failed to remove newly installed helper")
        elif (not host_existing(target) or target.read_bytes() != contents[name]
                or target.stat().st_mode & 0o777 != manifest[name]["mode"]):
            raise UpdateError("Host rollback verification failed: " + name)
    if publisher is not None and manifest["asr_bridge_status.py"] is not None:
        refresh_host_activity_publisher()


# Legacy Docker history lived in the old container's writable layer.  Read
# only the exact node-scoped, finalized history file after the collector has
# stopped, before backup/recreation.  Never extract a Docker archive as root.
LEGACY_HISTORY_MAX = 2097152
LEGACY_HISTORY_ARCHIVE_MAX = LEGACY_HISTORY_MAX + 65536


def legacy_history_plan(selected, mounts):
    container = inspect(selected.web_container)
    values = [x.split("=", 1)[1] for x in container.get("Config", {}).get("Env", [])
              if isinstance(x, str) and x.startswith("ASR_NODE_NUMBER=")]
    if len(values) != 1 or re.fullmatch(r"[0-9]{3,7}", values[0]) is None:
        raise UpdateError("Legacy talker history node is not explicitly configured")
    node = values[0]
    state = [Path(x["source"]) for x in mounts if x["destination"] == "/var/lib/allscan-reimagined"]
    live_mounts = [x for x in container.get("Mounts", []) if x.get("Destination") == "/var/lib/allscan-reimagined"]
    if (len(state) != 1 or len(live_mounts) != 1 or live_mounts[0].get("RW") is not True
            or live_mounts[0].get("Source") != str(state[0])
            or container.get("State", {}).get("Running") is not True):
        raise UpdateError("Legacy talker history storage is unavailable or changed")
    # A stopped container cannot provide tmpfs contents. Do not claim that
    # missing data is an empty history if the runtime is mounted separately.
    path = PurePosixPath("/run/allscan-reimagined")
    destinations = [x.get("Destination", "") for x in container.get("Mounts", [])]
    destinations += list(container.get("HostConfig", {}).get("Tmpfs") or {})
    if any(PurePosixPath(d) == path or PurePosixPath(d) in path.parents
           or path in PurePosixPath(d).parents for d in destinations if d):
        raise UpdateError("Legacy talker history runtime mount requires administrator migration")
    return (selected.web_container, container.get("Id"), node, state[0], selected.client_uid, selected.client_gid)


def validate_legacy_history(raw: bytes) -> dict:
    if not 0 < len(raw) <= LEGACY_HISTORY_MAX:
        raise UpdateError("Legacy talker history size is invalid")
    try:
        def reject_constant(value):
            raise ValueError(value)
        record = json.loads(raw, parse_constant=reject_constant)
        rows = record["last_talkers"]
        if (not isinstance(record, dict) or set(record) != {"updated_epoch", "last_talkers"}
                or type(record["updated_epoch"]) is not int or record["updated_epoch"] <= 0
                or not isinstance(rows, list) or len(rows) > 12
                or any(not isinstance(row, dict) or not isinstance(row.get("node"), str)
                       or re.fullmatch(r"[0-9]{3,10}", row["node"]) is None for row in rows)):
            raise ValueError("shape")
        json.dumps(record, allow_nan=False)
        return record
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise UpdateError("Legacy talker history is invalid") from exc


def read_stopped_legacy_history(web: str, node: str, uid: int, gid: int):
    path = f"/run/allscan-reimagined/talkers-{node}.json"
    # Bound the Docker archive on disk, not just the extracted JSON. The
    # subprocess never receives a writable host path or an extraction root.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["/usr/bin/prlimit", f"--fsize={LEGACY_HISTORY_ARCHIVE_MAX}", "--",
                                 "/usr/bin/docker", "cp", f"{web}:{path}", "-"],
                                stdout=output, stderr=subprocess.PIPE, timeout=20, env=docker_environment())
        if result.returncode:
            if result.stderr.decode("utf-8", "replace").strip() == f"Error response from daemon: Could not find the file {path} in container {web}":
                return None
            raise UpdateError("Stopped container legacy history could not be read")
        output.seek(0)
        try:
            with tarfile.open(fileobj=output, mode="r:") as archive:
                members = archive.getmembers()
                if len(members) != 1:
                    raise UpdateError("Unexpected legacy history archive inventory")
                member = members[0]
                if (member.name != f"talkers-{node}.json" or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                        or member.uid != uid or member.gid != gid or member.mode & 0o022
                        or not 0 < member.size <= LEGACY_HISTORY_MAX):
                    raise UpdateError("Unsafe legacy talker history archive member")
                source = archive.extractfile(member)
                if source is None:
                    raise UpdateError("Legacy talker history archive is unreadable")
                raw = source.read(LEGACY_HISTORY_MAX + 1)
                validate_legacy_history(raw)
                return raw
        except (tarfile.TarError, OSError) as exc:
            raise UpdateError("Legacy talker history archive is invalid") from exc


def publish_legacy_history(state: Path, node: str, uid: int, gid: int, raw: bytes):
    incoming = validate_legacy_history(raw)
    with ExitStack() as stack:
        parent = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, parent)
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise UpdateError("Unsafe ASR state volume root")
        try:
            os.mkdir("talker-history", 0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            created = False
        directory = os.open("talker-history", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        stack.callback(os.close, directory)
        if created:
            os.fchown(directory, os.geteuid(), gid)
            os.fchmod(directory, 0o2770)
            os.fsync(parent)
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o2770:
            raise UpdateError("Unsafe durable talker history directory")
        name = f"talkers-{node}.json"
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd, "rb") as existing:
                info = os.fstat(existing.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != uid
                        or info.st_gid != gid or info.st_mode & 0o022):
                    raise UpdateError("Unsafe existing durable talker history")
                previous = validate_legacy_history(existing.read(LEGACY_HISTORY_MAX + 1))
            if previous["last_talkers"] != incoming["last_talkers"]:
                raise UpdateError("Conflicting legacy and durable talker history; administrator review required")
            return False
        temporary = ".migration-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as target:
                target.write(raw)
                target.flush()
                os.fchown(target.fileno(), uid, gid)
                os.fchmod(target.fileno(), 0o640)
                os.fsync(target.fileno())
            # Never replace even a concurrently created durable record.
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            os.unlink(temporary, dir_fd=directory)
            os.fsync(directory)
            return True
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


def migrate_stopped_legacy_history(plan):
    web, identity, node, state, uid, gid = plan
    current = inspect(web)
    if not identity or current.get("Id") != identity or current.get("State", {}).get("Running") is not False:
        raise UpdateError("Legacy history requires the original stopped container")
    raw = read_stopped_legacy_history(web, node, uid, gid)
    if raw is not None:
        return publish_legacy_history(state, node, uid, gid, raw)
    return False


def create_backup(job: str, meta: dict[str, Any], mounts: list[dict[str, str]]) -> Path:
    backup = BACKUPS / job
    backup.mkdir(parents=True, mode=0o700)
    recorded_mounts = []
    for mount in mounts:
        info = Path(mount["source"]).stat()
        recorded_mounts.append({**mount, "uid": info.st_uid, "gid": info.st_gid,
                                "mode": info.st_mode & 0o7777})
    manifest = {"schema": 1, "jobId": job, "createdAt": now(), "compose": meta,
                "mounts": recorded_mounts, "volumeHashes": []}
    for index, mount in enumerate(recorded_mounts):
        with tarfile.open(backup / f"volume-{index}.tar.gz", "w:gz") as archive:
            # Runtime links are recreated by the entrypoint. Excluding links
            # keeps a web-writable symlink from escaping the restore root.
            archive.add(mount["source"], arcname="data", recursive=True,
                        filter=lambda member: None if member.issym() or member.islnk() else member)
        archive_path = backup / f"volume-{index}.tar.gz"
        archive_path.chmod(0o600)
        with archive_path.open("rb") as handle:
            os.fsync(handle.fileno())
            manifest["volumeHashes"].append(hashlib.file_digest(handle, "sha256").hexdigest())
    atomic_host_file(backup / "manifest.json",
                     (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(), 0o600)
    sync_directory(BACKUPS)
    return backup


def verify_public_update_backup(backup: Path, job: str, meta: dict,
                                mounts: list[dict[str, str]]) -> None:
    """Read-only proof of the exact four-volume and host-helper backup."""
    info = backup.lstat()
    if (backup != BACKUPS / job or not JOB_RE.fullmatch(job)
            or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        raise UpdateError("Unsafe public update backup directory")
    path = backup / "manifest.json"
    if not host_existing(path):
        raise UpdateError("Public update backup manifest missing")
    record = json.loads(path.read_text())
    rows, hashes = record.get("mounts"), record.get("volumeHashes")
    if (record.get("schema") != 1 or record.get("jobId") != job
            or record.get("compose") != meta or not isinstance(rows, list)
            or not isinstance(hashes, list) or len(rows) != len(hashes)
            or any(not isinstance(r, dict) or not isinstance(r.get("source"), str)
                   or not isinstance(r.get("destination"), str) for r in rows)
            or len(rows) != len(PERSISTENT_DESTINATIONS)
            or {r.get("destination") for r in rows} != PERSISTENT_DESTINATIONS
            or [{k:r[k] for k in ("destination", "source")} for r in rows] != mounts
            or len({r["source"] for r in rows}) != len(rows)):
        raise UpdateError("Public update backup inventory mismatch")
    if read_host_backup(backup) is None:
        raise UpdateError("Public update host-helper backup missing")
    for index, expected in enumerate(hashes):
        archive = backup / f"volume-{index}.tar.gz"
        if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected) or not host_existing(archive):
            raise UpdateError("Public update volume backup missing or invalid")
        with archive.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                raise UpdateError("Public update volume backup checksum mismatch")


# Fixed persistent files, never arbitrary paths supplied by a browser or job.
PUBLIC_PRESERVATION_FILES = {"/etc/allscan-reimagined": ("config.json",),
                             "/etc/allscan": ("favorites-user.json", "favorites.ini")}


def stable_file_digest(directory: Path, name: str) -> str:
    """Digest a bounded regular file without following links or returning contents."""
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                    or before.st_mode & 0o002 or before.st_size > 4 * 1024 * 1024):
                raise UpdateError("Unsafe persistent configuration or favorites file")
            raw = stream.read(4 * 1024 * 1024 + 1)
            after = os.fstat(stream.fileno())
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            identity = lambda x: (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)
            if (len(raw) != before.st_size or identity(before) != identity(after)
                    or identity(after) != identity(current)):
                raise UpdateError("Persistent configuration changed during verification")
            return hashlib.sha256(raw).hexdigest()
    finally:
        os.close(parent)


def live_entry_exists(directory: Path, name: str) -> bool:
    """Whether a name exists in the live volume directory, without following links."""
    parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    finally:
        os.close(parent)


def verify_public_preservation(backup: Path, mounts: list[dict[str, str]]) -> None:
    """Compare selected live configuration and favorites against pre-update data.

    Must follow full backup inventory/hash validation under the updater gate.
    Any unexpected migration of these files requires explicit review.
    """
    for destination, names in PUBLIC_PRESERVATION_FILES.items():
        matches = [(i, Path(row["source"])) for i, row in enumerate(mounts)
                   if row["destination"] == destination]
        if len(matches) != 1:
            raise UpdateError("Persistent configuration volume unavailable")
        index, directory = matches[0]
        with tarfile.open(backup / f"volume-{index}.tar.gz", "r:gz") as archive:
            for name in names:
                members = [m for m in archive.getmembers() if m.name == "data/" + name]
                if not members and not live_entry_exists(directory, name):
                    # Never created (for example no favorites saved yet) and
                    # still absent: nothing to preserve, nothing migrated.
                    continue
                if (len(members) != 1 or not members[0].isfile()
                        or members[0].size > 4 * 1024 * 1024):
                    raise UpdateError("Required configuration backup entry missing or invalid")
                stream = archive.extractfile(members[0])
                if stream is None:
                    raise UpdateError("Required configuration backup entry unreadable")
                with stream:
                    raw = stream.read(4 * 1024 * 1024 + 1)
                if (len(raw) != members[0].size
                        or hashlib.sha256(raw).hexdigest() != stable_file_digest(directory, name)):
                    raise UpdateError("Persistent configuration or favorites differs from backup")


def stop_for_restore(web_container: str) -> bool:
    result = run(["/usr/bin/docker", "stop", web_container], timeout=120)
    if result.returncode == 0:
        return True
    inspected = run(["/usr/bin/docker", "container", "inspect", web_container], timeout=30)
    # Compose may have removed the old container before creating its replacement.
    # Only an exact Docker not-found response makes absence safe to proceed.
    return (inspected.returncode != 0
            and inspected.stderr.strip() == f"Error response from daemon: No such container: {web_container}")


def restore_backup(backup: Path, image: str, version: str) -> bool:
    staged: list[tuple[Path, Path, Path]] = []
    replaced: list[tuple[Path, Path, list[str]]] = []
    preserve_displaced = False
    restored_files = False
    try:
        manifest = json.loads((backup / "manifest.json").read_text())
        meta = manifest["compose"]
        mounts = manifest["mounts"]
        hashes = manifest.get("volumeHashes")
        if hashes is not None and (not isinstance(hashes, list) or len(hashes) != len(mounts)):
            raise UpdateError("Invalid rollback volume hash inventory")
        # Reject a damaged host backup before displacing any persistent volume.
        read_host_backup(backup)
        # Validate and fully decompress every volume before touching live data.
        for index, mount in enumerate(mounts):
            root = Path(mount["source"])
            if (root.is_symlink() or not root.is_dir() or len(root.parts) < 3
                    or not all(isinstance(mount.get(key), int) for key in ("uid", "gid", "mode"))):
                raise UpdateError("Rollback volume is unsafe")
            temporary = Path(tempfile.mkdtemp(prefix=".asr-restore-", dir=root.parent))
            displaced = Path(tempfile.mkdtemp(prefix=".asr-displaced-", dir=root.parent))
            staged.append((root, temporary, displaced))
            archive_path = backup / f"volume-{index}.tar.gz"
            if hashes is not None:
                with archive_path.open("rb") as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != hashes[index]:
                        raise UpdateError("Rollback volume checksum mismatch")
            with tarfile.open(archive_path, "r:gz") as archive:
                # Our strict allowlist rejects links, special files and paths
                # outside this new private staging directory before extraction.
                # Debian 12 Python builds predating PEP 706 backports do not
                # accept filter=. Retain the same validation on those hosts.
                safe_archive_members(archive, temporary)
                if callable(getattr(tarfile, "fully_trusted_filter", None)):
                    archive.extractall(temporary, filter="fully_trusted", numeric_owner=True)
                else:
                    archive.extractall(temporary, numeric_owner=True)
            if not (temporary / "data").is_dir():
                raise UpdateError("Rollback archive lacks volume root")
        if not stop_for_restore(meta["webContainer"]):
            raise UpdateError("Rollback container could not stop")
        for root, temporary, displaced in staged:
            installed: list[str] = []
            replaced.append((root, displaced, installed))
            for child in root.iterdir():
                os.replace(child, displaced / child.name)
            for child in (temporary / "data").iterdir():
                os.replace(child, root / child.name)
                installed.append(child.name)
            mount = mounts[len(replaced) - 1]
            os.chown(root, mount["uid"], mount["gid"])
            os.chmod(root, mount["mode"])
        restore_host_helpers(backup)
        restored_files = True
        result = docker_compose(meta, image, "up", "-d", "--no-deps", "--force-recreate",
                                meta["service"], timeout=300)
        return result.returncode == 0 and healthy(profile().web_container, version)
    except (OSError, ValueError, KeyError, TypeError, UpdateError, tarfile.TarError, subprocess.TimeoutExpired) as exc:
        # A bounded diagnostic identifies the failed class without emitting
        # paths, archive contents, or Docker credentials to the journal.
        print("ASR container rollback failed: " + type(exc).__name__, file=sys.stderr)
        # Once all original files are restored, never undo them if starting
        # or checking the original image fails. A later retry can use the backup.
        if restored_files:
            return False
        # A failed filesystem replacement must not leave a mixture of old and
        # restored volume contents. Put every touched volume back as it was.
        rollback_ok = True
        for root, displaced, installed in reversed(replaced):
            try:
                for name in installed:
                    child = root / name
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                for child in displaced.iterdir():
                    os.replace(child, root / child.name)
            except OSError:
                rollback_ok = False
        preserve_displaced = not rollback_ok
        return False
    finally:
        for _, temporary, displaced in staged:
            shutil.rmtree(temporary, ignore_errors=True)
            if not preserve_displaced:
                shutil.rmtree(displaced, ignore_errors=True)


def healthy(web_container: str, version: str | None) -> bool:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            container = inspect(web_container)
            state = container.get("State", {})
            health = state.get("Health", {}).get("Status")
            if state.get("Running") is True and health not in {"starting", "unhealthy"}:
                if version is not None and installed_version(web_container) != version:
                    time.sleep(2)
                    continue
                result = run(["/usr/bin/docker", "exec", web_container, "php", "-r",
                              '$v=@file_get_contents("http://127.0.0.1/asr/");exit(is_string($v)&&str_contains($v,"assets/index-")?0:1);'])
                if result.returncode == 0:
                    return True
        except (UpdateError, subprocess.TimeoutExpired):
            pass
        time.sleep(2)
    return False


def transaction_path(job: str) -> Path:
    if JOB_RE.fullmatch(job) is None:
        raise UpdateError("Invalid update transaction ID")
    return STATE / f".{job}.transaction.json"


def write_transaction(job: str, meta: dict, previous_version: str, phase: str,
                      echo_link_authority: dict[str, Any] | None = None, *,
                      public_authority: dict[str, Any] | None = None) -> None:
    if (phase not in {"prepared", "backup_ready"} or VERSION_RE.fullmatch(previous_version) is None
            or re.fullmatch(r"sha256:[a-f0-9]{64}", meta["imageId"]) is None):
        raise UpdateError("Invalid update transaction")
    if echo_link_authority is not None:
        verify_echolink_snapshot(echo_link_authority)
    record = {"schema": 1, "jobId": job, "phase": phase, "compose": meta,
              "previousVersion": previous_version}
    if echo_link_authority is not None:
        record["echoLinkAuthority"] = echo_link_authority
    if public_authority is not None:
        if echo_link_authority is not None or meta.get("webContainer") != "allscan-reimagined-layered-allscan-1":
            raise UpdateError("Conflicting or wrong-node public authority transaction")
        validate_public_authority_record(public_authority, job)
        verify_public_authority_files(public_authority)
        if phase == "prepared":
            require_public_consumer_state(public_authority["consumerMarkers"], revoked=False)
        else:
            if read_public_authority_hold() != public_authority["hold"]:
                raise UpdateError("Public authority hold missing at backup commit")
            require_public_consumer_state(public_authority["consumerMarkers"], revoked=True)
        record["publicAuthority"] = public_authority
    atomic_host_file(transaction_path(job), json.dumps(record, sort_keys=True).encode(), 0o600)


def read_transaction(job: str) -> dict:
    path = transaction_path(job)
    if not host_existing(path):
        raise UpdateError("Interrupted update has no verified transaction record")
    try:
        record = json.loads(path.read_text())
        if (record.get("schema") != 1 or record.get("jobId") != job
                or record.get("phase") not in {"prepared", "backup_ready"}
                or VERSION_RE.fullmatch(record.get("previousVersion", "")) is None
                or re.fullmatch(r"sha256:[a-f0-9]{64}", record["compose"]["imageId"]) is None
                or record["compose"]["webContainer"] != profile().web_container):
            raise UpdateError("Interrupted update transaction is invalid")
        if "echoLinkAuthority" in record:
            # A valid root-owned journal must permit recovery of the web
            # image even after the producer has failed closed. Recheck live
            # marker and service hashes before any authority activation.
            validate_echolink_snapshot_record(record["echoLinkAuthority"])
        if "publicAuthority" in record:
            if ("echoLinkAuthority" in record or path.stat().st_mode & 0o077
                    or record["compose"]["webContainer"] != "allscan-reimagined-layered-allscan-1"):
                raise UpdateError("Conflicting or wrong-node public authority journal")
            validate_public_authority_record(record["publicAuthority"], job)
        return record
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise UpdateError("Interrupted update transaction is invalid") from exc


ROLLBACK_TAG_REPO = "allscan-reimagined-rollback"


def retain_rollback_image(job: str, image_id: str) -> None:
    """Keep the previous image tagged so `docker image prune` cannot remove it.

    Best effort: only the newest rollback tag is kept. A failure here never
    fails the update; rollback_info() re-checks the image before offering it.
    """
    try:
        if re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None:
            return
        run(["/usr/bin/docker", "tag", image_id, f"{ROLLBACK_TAG_REPO}:{job}"], timeout=30)
        listing = run(["/usr/bin/docker", "image", "ls", ROLLBACK_TAG_REPO,
                       "--format", "{{.Tag}}"], timeout=30)
        for tag in listing.stdout.split():
            if tag != job and JOB_RE.fullmatch(tag):
                run(["/usr/bin/docker", "rmi", f"{ROLLBACK_TAG_REPO}:{tag}"], timeout=30)
    except Exception:
        pass


def rollback_info(ignore_job: str = "") -> dict[str, Any]:
    """Describe whether the last browser update can be undone. Read only.

    Never raises: the result is {"available": bool, ...} so the update check
    can always report it. Plain-language reasons are safe to show to users.
    """
    def no(reason: str) -> dict[str, Any]:
        return {"available": False, "reason": reason}
    try:
        selected = profile()
        installed = installed_version(selected.web_container)
        newest = None
        for path in sorted(STATE.glob("[0-9]*.json"), reverse=True) if STATE.exists() else []:
            if not JOB_RE.fullmatch(path.stem):
                continue
            if path.stem == ignore_job:
                continue
            data = read_status(path.stem)
            if data["state"] in ACTIVE or (data["state"] == "failed" and data.get("manualInterventionRequired") is True):
                return no("Another update or recovery is in progress.")
            if data["state"] == "complete" and data.get("rollback") is None and newest is None:
                newest = data
        if newest is None:
            return no("There is no earlier update to go back to.")
        job = newest["jobId"]
        if newest.get("currentVersion") != installed:
            return no("ASR has changed since the last update, so it cannot go back automatically.")
        if os.path.lexists(PUBLIC_AUTHORITY_HOLD):
            return no("A maintenance hold is active on this node. Ask the node administrator to review it.")
        record = read_transaction(job)
        authority = record.get("publicAuthority")
        if "echoLinkAuthority" in record:
            return no("This node's live services need the host maintenance tools to go back. Ask the node administrator to roll back.")
        if authority is not None:
            # The EchoLink producer must be exactly what that update reviewed;
            # restoring helpers must not change files the producer runs from.
            validate_public_authority_record(authority, job)
            if record["compose"]["webContainer"] != "allscan-reimagined-layered-allscan-1":
                return no("This node's live services need the host maintenance tools to go back.")
            for name, digest in authority["files"].items():
                path = ECHOLINK_DOCKER_UNIT_PATH if name == ECHOLINK_DOCKER_UNIT else ECHOLINK_DOCKER_DEST / name
                if not host_existing(path) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    return no("The EchoLink service changed since that update, so it cannot go back automatically.")
        manifest = json.loads((BACKUPS / job / "manifest.json").read_text())
        if manifest.get("jobId") != job or read_host_backup(BACKUPS / job) is None:
            return no("The backup from the last update is missing or damaged.")
        image_id = record["compose"]["imageId"]
        if run(["/usr/bin/docker", "image", "inspect", "--format", "{{.Id}}", image_id], timeout=30).stdout.strip() != image_id:
            return no("The previous version's container image is no longer on this node.")
        return {"available": True, "sourceJob": job, "fromVersion": installed,
                "publicAuthority": authority is not None,
                "toVersion": record["previousVersion"], "updatedAt": newest.get("updatedAt", "")}
    except (UpdateError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        if os.environ.get("ASR_ROLLBACK_DEBUG"):
            print("rollback_info: " + repr(exc), file=sys.stderr)
        return no("Going back to the previous version is not available right now.")


def queue_rollback() -> dict[str, Any]:
    with guard():
        if active_jobs():
            raise UpdateError("Another maintenance operation is running")
        info = rollback_info()
        if info.get("available") is not True:
            raise UpdateError(info.get("reason", "Rollback is not available."))
        if info["publicAuthority"] and coordinator_enrolled():
            require_coordinator_ready()
        job = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)
        status(job, "queued", currentVersion=info["fromVersion"], availableVersion=info["toVersion"],
               rollback={"sourceJob": info["sourceJob"], "fromVersion": info["fromVersion"],
                         "toVersion": info["toVersion"]})
        result = run(["/usr/bin/systemctl", "start", "--no-block",
                      f"allscan-reimagined-container-update@{job}.service"])
        if result.returncode:
            status(job, "failed", message="Rollback could not start.",
                   failureReason="The host update worker could not start.",
                   restoration="not_needed", manualInterventionRequired=False)
            raise UpdateError("Rollback job could not start")
        return read_status(job)


def run_rollback(job: str) -> int:
    """Return to the version installed before the last update.

    The current state is backed up first and written as a transaction, so a
    failed or interrupted rollback is itself undone by the normal recovery.
    """
    with guard(wait_seconds=5):
        data = read_status(job)
        request = data.get("rollback")
        if data["state"] != "queued" or not isinstance(request, dict):
            raise UpdateError("Job is not a queued rollback")
        backup = None
        web_container = ""
        current_version = ""
        current_image = ""
        stopped = False
        public_prepared = False
        writers = ExitStack()
        try:
            status(job, "preflight", rollback=request)
            info = rollback_info_for_job(job, request)
            source = BACKUPS / info["sourceJob"]
            record = read_transaction(info["sourceJob"])
            previous_image, previous_version = record["compose"]["imageId"], record["previousVersion"]
            web_container = profile().web_container
            container = inspect(web_container)
            meta = approved_compose(compose_metadata(container))
            mounts = persistent_mounts(container)
            current_image, current_version = meta["imageId"], info["fromVersion"]
            if shutil.disk_usage(BACKUPS).free < 2 * 1024 ** 3:
                raise UpdateError("Insufficient free space for the rollback safety backup")
            writers.enter_context(maintenance_writer_guard())
            authority = None
            if info["publicAuthority"]:
                # Same reviewed admission as the update that created this
                # restore point, then a fresh hold bound to this job.
                if not public_authority_admission(profile(), container, meta):
                    raise UpdateError("Public authority is not admitted for rollback")
                authority = public_rollback_authority(job, previous_version, record["publicAuthority"])
            write_transaction(job, meta, current_version, "prepared", public_authority=authority)
            public_prepared = authority is not None
            if authority is not None:
                status(job, "authority-stopping", rollback=request)
                quiesce_public_authority(authority)
                require_public_radio_idle(profile())
            status(job, "backup", rollback=request)
            stopped = True
            if run(["/usr/bin/docker", "stop", web_container], timeout=120).returncode:
                raise UpdateError("ASR container could not stop for a consistent backup")
            backup = create_backup(job, meta, mounts)
            backup_host_helpers(backup)
            write_transaction(job, meta, current_version, "backup_ready", public_authority=authority)
            status(job, "restoring", rollback=request)
            if not restore_backup(source, previous_image, previous_version):
                raise UpdateError("The previous version could not be restored")
            extra = {}
            if authority is not None:
                status(job, "authority-restoring", rollback=request)
                restore_public_authority(authority, meta, previous_version)
                extra = {"echoLinkAuthority": "restored",
                         "imageId": inspect(web_container).get("Image"),
                         "offer": {k: authority["hold"][k] for k in ("version", "sha256")}}
            status(job, "complete", currentVersion=previous_version, availableVersion=previous_version,
                   message="Rolled back.", backupId=job, rollback=request, **extra)
            clear_resolved_failed_units(job)
            return 0
        except Exception as exc:
            reason = str(exc)[:240] if isinstance(exc, UpdateError) else "The rollback failed unexpectedly."
            if os.environ.get("ASR_ROLLBACK_DEBUG"):
                print("run_rollback: " + repr(exc), file=sys.stderr)
            restored = True
            if public_prepared:
                # One durable record for failure and reboot: the same
                # recovery as a failed update puts the current version back.
                try:
                    recover_transaction(job, read_transaction(job))
                except Exception:
                    status(job, "failed", message="Rollback recovery needs administrator attention.",
                           failureReason=reason, restoration="failed",
                           manualInterventionRequired=True, rollback=request)
                return 1
            if stopped:
                try:
                    if backup is None:
                        restored = (run(["/usr/bin/docker", "start", web_container], timeout=120).returncode == 0
                                    and healthy(web_container, current_version))
                    else:
                        restored = restore_backup(backup, current_image, current_version)
                except Exception:
                    restored = False
            status(job, "failed", message="Rollback failed; the current version was kept." if restored
                   else "Rollback failed; recovery needs attention.",
                   failureReason=reason, restoration=("succeeded" if restored else "failed") if stopped else "not_needed",
                   manualInterventionRequired=not restored, rollback=request)
            return 1
        finally:
            writers.close()


def public_rollback_authority(job: str, version: str, source: dict[str, Any]) -> dict[str, Any]:
    """Fresh authority record for a rollback job, from live reviewed files.

    The producer files and markers must equal what the original update
    recorded; only the hold (job, restored version) and live consumer
    markers are new. The hold digest is a fixed derivation, not a release.
    """
    hold = {"schema": 1, "node": "641890", "jobId": job, "version": version,
            "sha256": hashlib.sha256(b"rollback:" + job.encode()).hexdigest()}
    authority = {"hold": hold, "consumerMarkers": public_consumer_snapshot(),
                 "files": dict(source["files"]),
                 "hostMarkers": {p.name: trusted_marker(p) for p in ECHOLINK_HOST_MARKERS}}
    verify_public_authority_files(authority)
    require_public_marker_writable()
    if read_public_authority_hold() is not None:
        raise UpdateError("Unresolved public authority hold")
    require_persistent_echolink_consumer(inspect(profile().web_container),
                                         approved_compose(compose_metadata(inspect(profile().web_container))),
                                         authority["consumerMarkers"])
    require_public_radio_idle(profile())
    return authority


def rollback_info_for_job(job: str, request: dict[str, Any]) -> dict[str, Any]:
    # Re-validate at run time; the queue-time answer may be stale.
    info = rollback_info(ignore_job=job)
    if info.get("available") is not True or info.get("sourceJob") != request.get("sourceJob"):
        raise UpdateError(info.get("reason", "Rollback is no longer available."))
    return info


def update_asrplus(staged: Path, job: str) -> None:
    """Update an ASRPlus installed on this Docker host, as install.sh does on a
    native node. It never installs ASRPlus and a problem never undoes ASR."""
    installer = staged / "payload/asrplus/install.sh"
    if not ASRPLUS_LIB.is_dir() or not installer.is_file():
        return
    try:
        # Its own transient unit: this worker's sandbox cannot write /etc or /usr/local/lib.
        updated = run(["/usr/bin/systemd-run", "--wait", "--collect", "--quiet",
                       f"--unit=allscan-reimagined-asrplus-update-{job}",
                       "/bin/sh", str(installer), "--upgrade"], timeout=600).returncode == 0
    except Exception:  # ASR is already complete; nothing here may restore it
        updated = False
    if not updated:
        print("WARNING: ASRPlus was not updated; the previous ASRPlus was kept running.",
              file=sys.stderr, flush=True)


def run_job(job: str) -> int:
    with guard(wait_seconds=5):
        job_data = read_status(job)
        if job_data["state"] != "queued":
            raise UpdateError("Job is not queued")
        temporary: Path | None = None
        backup: Path | None = None
        previous_image = ""
        previous_version = ""
        web_container = ""
        stop_attempted = False
        echo_snapshot: dict[str, Any] | None = None
        echo_stopped = False
        public_authority = None
        public_prepared = False
        writers = ExitStack()
        try:
            expected = job_data.get("offer")
            private_record = job_data.get("privateCandidate")
            status(job, "preflight")
            temporary = Path(tempfile.mkdtemp(prefix="asr-container-update-", dir=WORK))
            package = temporary / "release.tar.gz"
            verifier = native_updater()
            if private_record is not None:
                private_record = validate_private_candidate(private_record)
                payload = Path(private_record["archive"]).read_bytes()
                package.write_bytes(payload)
                status(job, "verifying", availableVersion=private_record["version"])
                if hashlib.sha256(payload).hexdigest() != private_record["sha256"]:
                    raise UpdateError("Private candidate archive checksum mismatch")
                status(job, "staging", availableVersion=private_record["version"])
                staged = verifier.stage_release(package, temporary / "stage", private_record["version"])
                checks = preflight(include_release=True, private=private_record, staged=staged)
            else:
                checks = preflight(include_release=True)
            release = checks.pop("release")
            if expected is not None:
                try:
                    verifier.check_expected_offer(expected, release)
                except verifier.UpdateError as exc:
                    raise UpdateError(str(exc)) from exc
            meta = checks.pop("compose")
            mounts = checks.pop("mounts")
            checks.pop("privateCandidate", None)
            echo_snapshot = checks.pop("echoLinkAuthority", None)
            public_requested = checks.pop("publicAuthorityQualified", False)
            if public_requested is not False and (public_requested is not True or private_record is not None or echo_snapshot is not None):
                raise UpdateError("Invalid public authority qualification")
            previous_image = meta["imageId"]
            previous_version = checks["installedVersion"]
            if private_record is None:
                status(job, "downloading", currentVersion=previous_version,
                       availableVersion=release["version"])
                payload = verifier.fetch(release["url"], "application/octet-stream", verifier.MAX_ARCHIVE)
                package.write_bytes(payload)
                status(job, "verifying")
                if hashlib.sha256(payload).hexdigest() != release["sha256"]:
                    raise UpdateError("Release checksum mismatch")
                status(job, "staging")
                staged = verifier.stage_release(package, temporary / "stage", release["version"])
            dockerfile = staged / "container/Dockerfile.layered"
            if not dockerfile.is_file():
                raise UpdateError("Release has no verified container image definition")
            inventory = release_inventory(staged)
            host_files = host_payload(staged, inventory)
            if private_record is None:
                target_image = f"allscan-reimagined:{release['version']}"
                status(job, "building")
                build = run(["/usr/bin/docker", "build", "--pull=false", "--network=default",
                             "-f", str(dockerfile), "-t", target_image, str(staged)], timeout=1800)
                if build.returncode:
                    raise UpdateError("Container image build failed")
            else:
                target_image = private_record["image"]
                if image_identity(target_image) != private_record["imageId"]:
                    raise UpdateError("Private candidate image identity changed")
                # Keep the reviewed private-workflow recovery implementation
                # installed while every other helper comes from the exact
                # candidate archive.
                host_files["asr-container-updater.py"] = Path(__file__).read_bytes()
            writers.enter_context(maintenance_writer_guard())
            public_target_id = None
            web_container = profile().web_container
            if public_requested is True:
                # Admitted read-only by preflight; re-verify against the exact
                # staged release before any host change.
                public_authority = public_authority_candidate(staged, job, release, meta, expected, host_files)
                public_target_id = image_identity(target_image)
                require_public_radio_idle(profile())
            elif echo_snapshot is None:
                require_echolink_service_removed(web_container)
            history_plan = legacy_history_plan(profile(), mounts)
            if echo_snapshot is not None:
                require_persistent_echolink_consumer(
                    inspect(web_container), meta, echo_snapshot.get("consumerMarkers"))
            write_transaction(job, meta, previous_version, "prepared", echo_snapshot,
                              public_authority=public_authority)
            if public_authority is not None:
                public_prepared = True
                status(job, "authority-stopping")
                quiesce_public_authority(public_authority)
            if echo_snapshot is not None:
                status(job, "authority-stopping")
                echo_stopped = True
                stop_echolink_authority(echo_snapshot)
            if public_authority is not None:
                require_public_radio_idle(profile())
            status(job, "backup")
            stop_attempted = True
            if run(["/usr/bin/docker", "stop", web_container], timeout=120).returncode:
                raise UpdateError("ASR container could not stop for a consistent backup")
            migrate_stopped_legacy_history(history_plan)
            candidate_backup = create_backup(job, meta, mounts)
            backup_host_helpers(candidate_backup, inventory)
            if public_authority is not None:
                verify_public_update_backup(candidate_backup, job, meta, mounts)
            write_transaction(job, meta, previous_version, "backup_ready", echo_snapshot,
                              public_authority=public_authority)
            backup = candidate_backup
            status(job, "installing")
            install_host_helpers(host_files, inventory)
            result = docker_compose(meta, target_image, "up", "-d", "--no-deps", "--force-recreate",
                                    meta["service"], timeout=300)
            if result.returncode:
                raise UpdateError("Updated ASR container could not start")
            status(job, "health")
            if not healthy(profile().web_container, release["version"]):
                raise UpdateError("Updated ASR container failed health checks")
            if echo_snapshot is not None:
                require_persistent_echolink_consumer(
                    inspect(web_container), meta, echo_snapshot.get("consumerMarkers"))
                status(job, "authority-restoring")
                restore_echolink_authority(echo_snapshot, profile().web_container)
                echo_stopped = False
            if public_authority is not None:
                status(job, "authority-restoring")
                restore_public_authority(public_authority, meta, release["version"])
                if inspect(web_container).get("Image") != public_target_id:
                    raise UpdateError("Updated container image identity differs from the built release")
            retain_rollback_image(job, previous_image)
            status(job, "complete", currentVersion=release["version"],
                   availableVersion=release["version"], message="Update complete.",
                   backupId=job,
                   **({"privateCandidateSha256": private_record["sha256"],
                       "imageId": private_record["imageId"],
                       "echoLinkAuthority": "restored"} if private_record is not None else
                      {"echoLinkAuthority": "restored", "imageId": public_target_id,
                       "offer": expected} if public_authority is not None else {}))
            clear_resolved_failed_units(job)
            update_asrplus(staged, job)
            return 0
        except Exception as exc:
            reason = str(exc)[:240] if isinstance(exc, UpdateError) else "The container update failed unexpectedly."
            if public_prepared or (public_authority is not None and transaction_path(job).exists()):
                # Use the same durable record for normal failure and reboot.
                # No parallel legacy rollback under a public producer.
                try:
                    recover_transaction(job, read_transaction(job))
                except Exception:
                    status(job, "failed", message="Public authority recovery needs administrator attention.",
                           failureReason=reason, restoration="failed", manualInterventionRequired=True)
                return 1
            if backup is None:
                recovered = True
                if stop_attempted:
                    try:
                        recovered = (run(["/usr/bin/docker", "start", web_container], timeout=120).returncode == 0
                                     and healthy(web_container, previous_version))
                    except Exception:
                        recovered = False
                if echo_snapshot is not None and echo_stopped and recovered:
                    try:
                        restore_echolink_authority(echo_snapshot, web_container)
                        echo_stopped = False
                    except Exception:
                        recovered = False
                status(job, "failed", message="Update could not start." if recovered else "Original container recovery needs attention.",
                       failureReason=reason,
                       restoration=("succeeded" if recovered else "failed") if stop_attempted else "not_needed",
                       manualInterventionRequired=not recovered)
            else:
                status(job, "restoring")
                can_restore_authority = True
                try:
                    if echo_snapshot is not None:
                        can_restore_authority = quiesce_echolink_before_rollback(echo_snapshot)
                    restored = restore_backup(backup, previous_image, previous_version)
                except Exception:
                    restored = False
                if restored and echo_snapshot is not None:
                    try:
                        if not can_restore_authority:
                            raise UpdateError("Failed authority requires explicit administrator recovery")
                        require_persistent_echolink_consumer(
                            inspect(web_container), meta, echo_snapshot.get("consumerMarkers"))
                        restore_echolink_authority(echo_snapshot, web_container)
                        echo_stopped = False
                    except Exception:
                        restored = False
                status(job, "failed", message=("Update failed; previous container, volumes and host helpers restored."
                       if restored else "Update failed; recovery needs attention."),
                       failureReason=reason, restoration="succeeded" if restored else "failed",
                       manualInterventionRequired=not restored)
            return 1
        finally:
            writers.close()
            if temporary:
                shutil.rmtree(temporary, ignore_errors=True)


def recover(*, expected_job: str | None = None) -> dict[str, Any]:
    if expected_job is not None and (not isinstance(expected_job, str) or JOB_RE.fullmatch(expected_job) is None):
        raise UpdateError("Invalid bound recovery job")
    with guard(wait_seconds=5):
        stale = []
        for path in STATE.glob("[0-9]*.json") if STATE.exists() else []:
            if JOB_RE.fullmatch(path.stem):
                data = read_status(path.stem)
                if requires_recovery(data):
                    stale.append(data)
        if expected_job is not None and (len(stale) != 1 or stale[0]["jobId"] != expected_job):
            raise UpdateError("Outstanding update does not match the coordinator recovery record")
        if not stale:
            if os.path.lexists(PUBLIC_AUTHORITY_HOLD):
                raise UpdateError("Unresolved public authority hold requires administrator review")
            clear_resolved_failed_units()
            return {"ok": True, "status": "nothing_to_recover"}
        if len(stale) != 1:
            raise UpdateError("Multiple unfinished updates require administrator review")
        data = stale[0]
        job = data["jobId"]
        # A queued worker may not yet own the lock. Never race a systemd job.
        if data["state"] == "queued":
            unit = f"allscan-reimagined-container-update@{job}.service"
            result = run(["/usr/bin/systemctl", "show", "--property=ActiveState,Job", unit], timeout=15)
            fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            if result.returncode or fields.get("ActiveState") not in {"inactive", "failed"} or fields.get("Job") != "":
                raise UpdateError("Queued update worker may still start")
            status(job, "failed", message="Queued update did not start.",
                   restoration="not_needed", manualInterventionRequired=False)
            return {"ok": True, "status": "not_needed", "jobId": job}
        if not transaction_path(job).exists():
            if (data.get("transactionSchema") == 1
                    and data["state"] in {"preflight", "downloading", "verifying", "staging", "building"}):
                status(job, "failed", message="Update interrupted before any host or container changes.",
                       restoration="not_needed", manualInterventionRequired=False)
                return {"ok": True, "status": "not_needed", "jobId": job}
            # An older worker may have already changed the host. Do not infer
            # safety from its status alone.
            raise UpdateError("Interrupted container update has no verified transaction record")
        record = read_transaction(job)
        with maintenance_writer_guard():
            result = recover_transaction(job, record)
        clear_resolved_failed_units()
        return result


def recover_transaction(job: str, record: dict) -> dict[str, Any]:
    meta, version = record["compose"], record["previousVersion"]
    echo_snapshot = record.get("echoLinkAuthority")
    public_authority = record.get("publicAuthority")
    status(job, "restoring")
    try:
        if public_authority is not None:
            if echo_snapshot is not None or meta.get("webContainer") != "allscan-reimagined-layered-allscan-1":
                raise UpdateError("Conflicting public authority recovery")
            validate_public_authority_record(public_authority, job)
            quiesce_public_authority(public_authority)
        can_restore_authority = (echo_snapshot is None
                                 or quiesce_echolink_before_rollback(echo_snapshot))
        if record["phase"] == "prepared":
            # Only a stop/backup was possible before the durable ready record.
            current = inspect(meta["webContainer"])
            if current.get("Image") != meta["imageId"]:
                raise UpdateError("Original container image identity changed")
            restored = (run(["/usr/bin/docker", "start", meta["webContainer"]], timeout=120).returncode == 0
                        and healthy(meta["webContainer"], version))
        else:
            backup = BACKUPS / job
            if read_host_backup(backup) is None:
                raise UpdateError("Interrupted update lacks verified host helper backup")
            manifest = json.loads((backup / "manifest.json").read_text())
            if (manifest.get("jobId") != job or manifest.get("compose") != meta
                    or not isinstance(manifest.get("volumeHashes"), list)):
                raise UpdateError("Interrupted update backup identity is invalid")
            restored = restore_backup(backup, meta["imageId"], version)
        if restored and echo_snapshot is not None:
            if not can_restore_authority:
                raise UpdateError("Failed authority requires explicit administrator recovery")
            require_persistent_echolink_consumer(
                inspect(meta["webContainer"]), meta, echo_snapshot.get("consumerMarkers"))
            restore_echolink_authority(echo_snapshot, meta["webContainer"])
        if restored and public_authority is not None:
            restore_public_authority(public_authority, meta, version)
    except (OSError, ValueError, KeyError, TypeError, UpdateError, subprocess.SubprocessError):
        restored = False
    # Leave failed recovery retryable and block new updates until resolved.
    if not restored:
        status(job, "failed", message="Interrupted update recovery needs attention.",
               restoration="failed", manualInterventionRequired=True)
        raise UpdateError("Interrupted update recovery needs administrator attention")
    status(job, "failed", message="Interrupted update rolled back.",
           restoration="succeeded", manualInterventionRequired=False, currentVersion=version)
    return {"ok": True, "status": "restored", "jobId": job}

def public_completion_evidence(job: str) -> dict[str, Any]:
    """Read-only host evidence for the Personal coordinator, not authorization.

    Independently recheck the completed exact release, retained backup and
    live identity service. Volume identity is not a content/configuration proof.
    """
    with guard():
        if active_jobs():
            raise UpdateError("Unresolved maintenance prevents completion proof")
        result = read_status(job)
        record = read_transaction(job)
        authority = record.get("publicAuthority")
        if (result.get("state") != "complete" or result.get("backupId") != job
                or result.get("echoLinkAuthority") != "restored"
                or record.get("phase") != "backup_ready" or authority is None):
            raise UpdateError("Public completion evidence is unavailable")
        validate_public_authority_record(authority, job)
        hold = authority["hold"]
        version = hold["version"]
        selected = profile()
        web = "allscan-reimagined-layered-allscan-1"
        if (selected.web_container != web or selected.asterisk_container != "allstarlink3"
                or result.get("currentVersion") != version or result.get("availableVersion") != version
                or result.get("offer") != {k: hold[k] for k in ("version", "sha256")}):
            raise UpdateError("Completed release identity mismatch")
        backend().validate_active_profile(selected)
        container = inspect(web)
        if (container.get("Image") != result.get("imageId")
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", result.get("imageId", ""))
                or installed_version(web) != version or not healthy(web, version)):
            raise UpdateError("Completed container identity or health mismatch")
        mounts = persistent_mounts(container)
        verify_public_update_backup(BACKUPS / job, job, record["compose"], mounts)
        verify_public_preservation(BACKUPS / job, mounts)
        verify_public_authority_files(authority)
        require_persistent_echolink_consumer(container, record["compose"], authority["consumerMarkers"])
        if not public_producer_healthy(web):
            raise UpdateError("Completed EchoLink authority is not healthy")
        if active_jobs() or inspect(web).get("Id") != container.get("Id"):
            raise UpdateError("Completed container changed during verification")
        return {"ok": True, "node": "641890", "jobId": job,
                "installedVersion": version, "sha256": hold["sha256"],
                "healthVerified": True, "storageVerified": True,
                "backupVerified": True, "echoLinkVerified": True,
                "configurationVerified": True}


def public_rollback_evidence(job: str) -> dict[str, Any]:
    """Read-only proof that a public-authority rollback finished healthy."""
    with guard():
        if active_jobs():
            raise UpdateError("Unresolved maintenance prevents rollback proof")
        result = read_status(job)
        record = read_transaction(job)
        authority = record.get("publicAuthority")
        if (result.get("state") != "complete" or result.get("rollback") is None
                or result.get("echoLinkAuthority") != "restored"
                or record.get("phase") != "backup_ready" or authority is None):
            raise UpdateError("Rollback evidence is unavailable")
        validate_public_authority_record(authority, job)
        version = authority["hold"]["version"]
        selected = profile()
        web = "allscan-reimagined-layered-allscan-1"
        if (selected.web_container != web or result.get("currentVersion") != version
                or result.get("offer") != {k: authority["hold"][k] for k in ("version", "sha256")}):
            raise UpdateError("Rollback identity mismatch")
        backend().validate_active_profile(selected)
        container = inspect(web)
        if (container.get("Image") != result.get("imageId")
                or installed_version(web) != version or not healthy(web, version)):
            raise UpdateError("Rolled-back container identity or health mismatch")
        verify_public_authority_files(authority)
        require_persistent_echolink_consumer(container, record["compose"], authority["consumerMarkers"])
        if not public_producer_healthy(web):
            raise UpdateError("Rolled-back EchoLink authority is not healthy")
        if active_jobs() or inspect(web).get("Id") != container.get("Id"):
            raise UpdateError("Rolled-back container changed during verification")
        return {"ok": True, "node": "641890", "jobId": job, "installedVersion": version,
                "healthVerified": True, "echoLinkVerified": True}


def public_failure_evidence(job: str) -> dict[str, Any]:
    """Read-only proof that a failed coordinated job left the node working.

    Covers a job that refused before changing anything (radio busy, changed
    producer, ...) and one whose own recovery already put the current version
    back and re-armed the EchoLink producer. Without this proof the
    coordinator keeps the admission for administrator review.
    """
    with guard():
        if active_jobs():
            raise UpdateError("Unresolved maintenance prevents failure proof")
        result = read_status(job)
        if (result.get("state") != "failed" or result.get("manualInterventionRequired") is not False
                or result.get("restoration") not in {"not_needed", "succeeded"}):
            raise UpdateError("Failure evidence is unavailable")
        selected = profile()
        web = "allscan-reimagined-layered-allscan-1"
        if selected.web_container != web or selected.asterisk_container != "allstarlink3":
            raise UpdateError("Failure proof is restricted to the reviewed Virtual host profile")
        backend().validate_active_profile(selected)
        container = inspect(web)
        version = installed_version(web)
        if not healthy(web, version):
            raise UpdateError("Current container is not healthy")
        meta = approved_compose(compose_metadata(container))
        if not any(os.path.lexists(path) for path in ECHOLINK_DOCKER_SERVICE_PATHS):
            require_echolink_service_removed(web)
        else:
            unit = ECHOLINK_DOCKER_UNIT_PATH
            if (not host_existing(unit)
                    or hashlib.sha256(unit.read_bytes()).hexdigest() != PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA
                    or not all(host_existing(ECHOLINK_DOCKER_DEST / name) for name in ECHOLINK_DOCKER_FILES)):
                raise UpdateError("Public authority producer is incomplete")
            for path in ECHOLINK_HOST_MARKERS:
                trusted_marker(path)
            link = ECHOLINK_DOCKER_SERVICE_PATHS[2]
            if not link.is_symlink() or link.resolve() != unit:
                raise UpdateError("Public authority boot enablement changed")
            require_public_boot_interlock()
            require_persistent_echolink_consumer(container, meta, public_consumer_snapshot())
            if not public_producer_healthy(web):
                raise UpdateError("EchoLink authority is not healthy")
        if active_jobs() or inspect(web).get("Id") != container.get("Id"):
            raise UpdateError("Container changed during verification")
        return {"ok": True, "node": "641890", "jobId": job, "installedVersion": version,
                "healthVerified": True}


def public_producer_healthy(web: str, *, samples: int = 10) -> bool:
    """Producer running cleanly with a fresh feed (<= 5 s old).

    The freshness limit is unchanged; a few one-second samples only absorb a
    single slow publication on a loaded host instead of blocking maintenance.
    """
    for sample in range(samples):
        state = systemd_properties(ECHOLINK_DOCKER_UNIT)
        if (state.get("ActiveState") != "active" or state.get("SubState") != "running"
                or state.get("NRestarts") != "0" or state.get("Result") != "success"):
            return False
        feed = run(["/usr/bin/docker", "exec", web, "/usr/bin/head", "-c", "2097153",
                    "/run/asr-echolink-identity/sessions.json"], timeout=10)
        if feed.returncode == 0 and fresh_echolink_feed(feed.stdout, now=time.time(), not_before=0):
            return True
        if sample + 1 < samples:
            time.sleep(1)
    return False


def diagnostic(job: str) -> dict[str, Any]:
    data = read_status(job)
    lines = [f"ASR container update job: {job}", f"State: {data['state']}",
             f"Updated: {data['updatedAt']}", f"Message: {data.get('message', '')}",
             f"Failure: {data.get('failureReason', '')}",
             f"Restoration: {data.get('restoration', 'not_needed')}",
             f"Manual intervention required: {'yes' if data.get('manualInterventionRequired') else 'no'}"]
    return {"ok": True, "jobId": job, "report": "\n".join(lines) + "\n"}


def bootstrap_host(checkout: Path) -> dict:
    """Explicit administrator migration for pre-#316 host updater installations."""
    if os.geteuid() != 0:
        raise UpdateError("Host bootstrap requires an administrator")
    with guard():
        if active_jobs():
            raise UpdateError("An update job is active")
        selected = profile()
        backend().validate_active_profile(selected)
        require_echolink_service_removed(selected.web_container)
        inventory = release_inventory(checkout, local_checkout=True)
        payload = host_payload(checkout, inventory, local_checkout=True)
        dropin_dir = Path("/etc/systemd/system/allscan-reimagined-container-update@.service.d")
        dropin = dropin_dir / "316-host-helpers.conf"
        tmpfiles = Path("/etc/tmpfiles.d/allscan-reimagined-standard-link.conf")
        failure_dropin = dropin_dir / "316-interrupted-recovery.conf"
        recovery_unit = Path("/etc/systemd/system") / RECOVERY_UNIT
        config = {
            dropin: b"[Service]\nReadWritePaths=/usr/local/libexec/allscan-reimagined /usr/local/sbin\n",
            failure_dropin: ("[Unit]\nOnFailure=" + RECOVERY_UNIT + "\n").encode(),
            recovery_unit: RECOVERY_UNIT_TEXT.encode(),
            tmpfiles: b"d /run/lock/allscan-reimagined-fixed-bridge 0755 root root -\nf /run/lock/allscan-reimagined-fixed-bridge/recovery.lock 0644 root root -\n",
        }
        dropin_dir.mkdir(mode=0o755, exist_ok=True)
        for target in config:
            if target.parent.is_symlink() or target.parent.stat().st_uid != 0 or target.parent.stat().st_mode & 0o022:
                raise UpdateError("Unsafe bootstrap configuration directory")
            if host_existing(target) and target.read_bytes() != config[target]:
                raise UpdateError("Existing bootstrap configuration differs")
        backup = BACKUPS / ("host-bootstrap-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4))
        backup.mkdir(mode=0o700)
        backup_host_helpers(backup, inventory)
        created = []
        enabled = run(["/usr/bin/systemctl", "is-enabled", RECOVERY_UNIT]).returncode == 0
        enable_attempted = False
        try:
            for target, content in config.items():
                if not host_existing(target):
                    atomic_host_file(target, content, 0o644)
                    created.append(target)
            run(["/usr/bin/systemd-tmpfiles", "--create", str(tmpfiles)], check=True)
            install_host_helpers(payload, inventory)
            run(["/usr/bin/systemctl", "daemon-reload"], check=True)
            # Read-only probe through the same web UID and constrained broker.
            probe = run(["/usr/bin/docker", "exec", "-u", str(selected.client_uid), selected.web_container,
                         "/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery", "--plan-json"], timeout=45)
            if probe.returncode:
                raise UpdateError("Host Standard Bridge broker probe failed: " + (probe.stderr or probe.stdout)[:160])
            plan = json.loads(probe.stdout)
            if not isinstance(plan, dict) or not all(isinstance(plan.get(key), list) for key in ("nativeManualHoldConflicts", "nativeManualHoldUnknown")):
                raise UpdateError("Host Standard Bridge broker returned an invalid plan")
            enable_attempted = True
            run(["/usr/bin/systemctl", "enable", RECOVERY_UNIT], check=True)
        except Exception:
            if enable_attempted and not enabled:
                run(["/usr/bin/systemctl", "disable", RECOVERY_UNIT])
            restore_host_helpers(backup)
            for target in reversed(created):
                target.unlink()
            run(["/usr/bin/systemctl", "daemon-reload"], check=True)
            raise
        return {"ok": True, "backup": str(backup), "webContainer": selected.web_container,
                "hostHelpers": len(inventory), "standardLinkProbe": "passed"}


def bootstrap_private_host(checkout: Path) -> dict[str, Any]:
    """Install the reviewed local-candidate recovery worker without radio downtime."""
    if os.geteuid() != 0:
        raise UpdateError("Private workflow bootstrap requires an administrator")
    with guard():
        if active_jobs():
            raise UpdateError("An update job is active")
        selected = profile()
        backend().validate_active_profile(selected)
        if run(["/usr/bin/systemctl", "is-enabled", "--quiet", RECOVERY_UNIT], timeout=15).returncode:
            raise UpdateError("Host updater recovery service is not enabled")
        inventory = release_inventory(checkout, local_checkout=True)
        payload = host_payload(checkout, inventory, local_checkout=True)
        snapshot = echolink_candidate_snapshot(checkout, require_active=True)
        backup = BACKUPS / ("private-workflow-bootstrap-"
                            + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                            + "-" + secrets.token_hex(4))
        backup.mkdir(mode=0o700)
        backup_host_helpers(backup, inventory)
        try:
            install_host_helpers(payload, inventory)
            verify_echolink_snapshot(snapshot)
            installed = HOST_DEST / "asr-container-updater.py"
            if installed.read_bytes() != payload["asr-container-updater.py"]:
                raise UpdateError("Private workflow bootstrap verification failed")
        except Exception:
            restore_host_helpers(backup)
            raise
        return {"ok": True, "backup": str(backup), "webContainer": selected.web_container,
                "hostHelpers": len(inventory),
                "workflowSha256": hashlib.sha256(payload["asr-container-updater.py"]).hexdigest(),
                "echoLinkAuthority": "unchanged-active"}



def maintenance_module(filename: str):
    # Fixed local, root-owned modules only. Never load from a job payload.
    path = HERE / filename
    for item in (path, HERE):
        info = item.lstat()
        if (info.st_uid != 0 or info.st_mode & 0o022 or item.is_symlink()
                or (item == path and not stat.S_ISREG(info.st_mode))
                or (item == HERE and not stat.S_ISDIR(info.st_mode))):
            raise UpdateError("Host maintenance coordinator source is not trusted")
    spec = importlib.util.spec_from_file_location(filename, path)
    if spec is None or spec.loader is None:
        raise UpdateError("Host maintenance coordinator is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


WRITER_ENROLLMENT = Path("/etc/asr-maintenance/maintenance-writers-enrolled")


def coordinator_enrolled():
    # The optional host marker is the only switch. No client input, new
    # remote command or environment flag can select the coordinated path.
    if not os.path.lexists(WRITER_ENROLLMENT):
        return False
    try:
        writer = maintenance_module("asr-maintenance-writer.py")
        return writer.enrolled()
    except (OSError, RuntimeError, ValueError) as exc:
        raise UpdateError("Host maintenance enrollment is unavailable or invalid") from exc


def require_coordinator_ready(wait_seconds: float = 5):
    core = maintenance_module("asr-maintenance-coordinator.py")
    # Routine repair (every 15 s) holds the coordinator lock briefly; a click
    # that lands in that moment waits instead of failing. Anything other than
    # a short "busy" (pending recovery, blocked records) still refuses.
    deadline = time.monotonic() + wait_seconds
    while True:
        state = core.Coordinator().status().get("state")
        if state == "ready":
            return
        if state != "busy" or time.monotonic() >= deadline:
            raise UpdateError("Host maintenance is busy or requires review; no update was queued")
        time.sleep(0.25)


def dispatch_update_worker(job):
    try:
        is_rollback = read_status(job).get("rollback") is not None
    except UpdateError:
        is_rollback = False
    if not coordinator_enrolled():
        return run_rollback(job) if is_rollback else run_job(job)
    command = "run-coordinated-rollback" if is_rollback else "run-coordinated-job"
    # Routine repair holds the coordinator lock for a moment every 15 s.
    # Admission that loses that race changed nothing, so retry briefly.
    deadline = time.monotonic() + 10
    while True:
        try:
            return coordinated_worker([command, job])
        except UpdateError as exc:
            if (str(exc) == "Another maintenance operation is in progress."
                    and time.monotonic() < deadline and read_status(job)["state"] == "queued"
                    and not os.path.lexists(transaction_path(job))):
                time.sleep(0.5)
                continue
            # A queue can race admission. Record a known unstarted job as failed
            # only under the existing updater lock; never erase a transaction or
            # an authority hold or claim that an interrupted update was restored.
            with guard(wait_seconds=5):
                record = read_status(job)
                if (record["state"] == "queued" and not os.path.lexists(transaction_path(job))
                        and not os.path.lexists(PUBLIC_AUTHORITY_HOLD)):
                    extra = {"rollback": record["rollback"]} if is_rollback else {}
                    status(job, "failed", message=("Rollback" if is_rollback else "Update")
                           + " was not admitted; retry from the browser.",
                           failureReason="Host maintenance did not admit this queued job.",
                           restoration="not_needed", manualInterventionRequired=False, **extra)
            raise


def maintenance_projection():
    """Read-only journal snapshot for the existing release check, not admission."""
    result = {"schema": 1, "node": "641890", "state": "unavailable",
              "observedEpoch": int(time.time())}
    try:
        core = maintenance_module("asr-maintenance-coordinator.py")
        state = core.Coordinator().status().get("state")
        # An idle journal is not proof that all maintenance paths are enrolled.
        if state in {"ready", "busy", "recovery_required", "blocked"}:
            result["state"] = "idle" if state == "ready" else state
    except (UpdateError, OSError, ValueError, ImportError, AttributeError):
        pass
    return result


def coordinated_worker(argv: list[str]):
    """Explicit, root-only systemd candidate entry point; not a broker route."""
    if os.geteuid() != 0:
        raise UpdateError("Host maintenance requires an administrator")
    core = maintenance_module("asr-maintenance-coordinator.py")
    adapters = maintenance_module("asr-maintenance-adapters.py")
    coordinator = core.Coordinator()
    # main() can run as __main__, so expose the already-loaded backend
    # functions instead of importing a second copy of the worker.
    from types import SimpleNamespace
    current = SimpleNamespace(**{name: globals()[name] for name in (
        "read_status", "run_job", "public_completion_evidence",
        "requires_recovery", "recover", "active_jobs", "run_rollback",
        "public_rollback_evidence", "public_failure_evidence")})
    try:
        if len(argv) == 2 and argv[0] == "run-coordinated-job":
            selected = profile()
            if (selected.web_container != "allscan-reimagined-layered-allscan-1"
                    or selected.asterisk_container != "allstarlink3"):
                raise UpdateError("Coordinated worker is restricted to the reviewed Virtual host profile")
            record = read_status(argv[1])
            if record.get("privateCandidate") is not None or record.get("offer") is None:
                raise UpdateError("Coordinated worker requires an exact authorized public offer")
            native_updater().validate_offer(record["offer"])
            return adapters.run_public_virtual_update(coordinator, current, argv[1])
        if len(argv) == 2 and argv[0] == "run-coordinated-rollback":
            selected = profile()
            if (selected.web_container != "allscan-reimagined-layered-allscan-1"
                    or selected.asterisk_container != "allstarlink3"):
                raise UpdateError("Coordinated worker is restricted to the reviewed Virtual host profile")
            if read_status(argv[1]).get("rollback") is None:
                raise UpdateError("Coordinated rollback requires a queued rollback job")
            return adapters.run_public_virtual_rollback(coordinator, current, argv[1])
        if argv in (["reboot-snapshot"], ["reboot-snapshot-public"], ["recover-coordinated-reboot"]):
            proof = maintenance_module("asr-maintenance-reboot-proof.py")
            reboot_backend = SimpleNamespace(**{name: globals()[name] for name in (
                "guard", "active_jobs", "profile", "backend", "inspect", "installed_version",
                "VERSION_RE", "systemd_properties", "ECHOLINK_DOCKER_UNIT", "run",
                "require_public_boot_interlock", "read_public_authority_hold",
                "approved_compose", "compose_metadata", "public_consumer_snapshot",
                "require_persistent_echolink_consumer", "require_public_consumer_state",
                "ECHOLINK_DOCKER_UNIT_PATH", "ECHOLINK_DOCKER_DEST", "host_existing",
                "ECHOLINK_HOST_MARKERS", "trusted_marker", "ECHOLINK_DOCKER_SERVICE_PATHS",
                "fresh_echolink_feed")})
            if argv in (["reboot-snapshot"], ["reboot-snapshot-public"]):
                try:
                    return proof.snapshot(reboot_backend, public_authority=argv == ["reboot-snapshot-public"])
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    raise UpdateError("Pre-reboot Virtual authority proof is unavailable") from exc
            current_boot = proof.BOOT_ID.read_text().strip()
            result = coordinator.recover_verified({"reboot": lambda ref: proof.verify(
                ref, current_boot, adapters, reboot_backend)}, only_kind="reboot")
            return {"ok": True, "status": result}
        if argv == ["recover-coordinated"]:
            result = coordinator.recover_verified({
                "install": lambda job: adapters.recover_public_virtual_update(current, job)}, only_kind="install")
            if result == "nothing_pending" and active_jobs() and not os.path.lexists(PUBLIC_AUTHORITY_HOLD):
                # A queued job whose worker never got admission has no
                # coordinator record. The bound legacy recovery only marks it
                # not started after proving its unit is not running.
                stale = [read_status(path.stem) for path in STATE.glob("[0-9]*.json")
                         if JOB_RE.fullmatch(path.stem) and requires_recovery(read_status(path.stem))]
                if (len(stale) == 1 and stale[0]["state"] == "queued"
                        and not os.path.lexists(transaction_path(stale[0]["jobId"]))):
                    recover(expected_job=stale[0]["jobId"])
            if active_jobs():
                raise UpdateError("An updater transaction still needs administrator review")
            return {"ok": True, "status": result}
        raise UpdateError("Invalid coordinated maintenance operation")
    except core.Blocked as exc:
        raise UpdateError(str(exc)) from exc


def main(argv: list[str]) -> int:
    try:
        if argv and argv[0] in {"run-coordinated-job", "run-coordinated-rollback", "recover-coordinated", "reboot-snapshot", "reboot-snapshot-public", "recover-coordinated-reboot"}:
            result = coordinated_worker(argv)
            if isinstance(result, int):
                return result
        elif len(argv) == 2 and argv[0] == "bootstrap-private-host":
            if coordinator_enrolled():
                raise UpdateError("Private host bootstrap is not enrolled")
            result = bootstrap_private_host(Path(argv[1]).resolve())
        elif len(argv) == 7 and argv[0] == "queue-private":
            if coordinator_enrolled():
                raise UpdateError("Private candidate installation is not enrolled")
            result = queue_private_candidate(Path(argv[1]).resolve(), argv[2], argv[3],
                                             argv[4], argv[5], argv[6])
        elif len(argv) == 2 and argv[0] == "bootstrap-host":
            if coordinator_enrolled():
                raise UpdateError("Direct host bootstrap is not enrolled")
            result = bootstrap_host(Path(argv[1]).resolve())
        elif argv == ["approve-compose"]:
            if coordinator_enrolled():
                raise UpdateError("Direct compose approval is not enrolled")
            result = approve_compose()
        elif argv == ["check"]:
            selected = profile()
            backend().validate_active_profile(selected)
            result = release_check(selected.web_container)
            release = result.pop("release", None)
            if release is not None:
                verifier = native_updater()
                try:
                    result.update(verifier.browser_offer_details(release))
                except verifier.UpdateError as exc:
                    raise UpdateError(str(exc)) from exc
            result["rollback"] = rollback_info()
            if (selected.web_container == "allscan-reimagined-layered-allscan-1"
                    and selected.asterisk_container == "allstarlink3"):
                result["maintenance"] = maintenance_projection()
        elif argv == ["rollback"]:
            result = queue_rollback()
        elif argv == ["preflight"]:
            with guard():
                if active_jobs():
                    raise UpdateError("Another maintenance operation is running")
                result = preflight()
        elif argv == ["queue"]:
            verifier = native_updater()
            try:
                expected = verifier.read_offer_input(sys.stdin.buffer)
                if coordinator_enrolled():
                    if expected is None:
                        raise UpdateError("An exact authorized release offer is required")
                    verifier.validate_offer(expected)
                    require_coordinator_ready()
                result = queue(expected)
            except verifier.UpdateError as exc:
                raise UpdateError(str(exc)) from exc
        elif argv == ["recover"]:
            pending_install = False
            if coordinator_enrolled():
                core = maintenance_module("asr-maintenance-coordinator.py")
                snapshot = core.Coordinator().status()
                pending_install = (snapshot.get("state") == "recovery_required"
                                   and snapshot.get("operation") == "install")
                if snapshot.get("state") != "ready" and not pending_install:
                    raise UpdateError("Host maintenance is busy or requires separate review")
            with guard():
                if active_jobs() or pending_install:
                    run(["/usr/bin/systemctl", "start", "--no-block",
                         RECOVERY_UNIT], check=True)
                    result = {"ok": True, "status": "recovery_queued"}
                else:
                    result = {"ok": True, "status": "nothing_to_recover"}
        elif argv == ["recover-interrupted"]:
            if os.geteuid() != 0:
                raise UpdateError("Host recovery requires an administrator")
            result = coordinated_worker(["recover-coordinated"]) if coordinator_enrolled() else recover()
        elif len(argv) == 2 and argv[0] == "status":
            result = read_status(argv[1])
        elif len(argv) == 2 and argv[0] == "diagnostic":
            result = diagnostic(argv[1])
        elif len(argv) == 2 and argv[0] == "run-job":
            return dispatch_update_worker(argv[1])
        else:
            raise UpdateError("Invalid updater operation")
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except (UpdateError, OSError, ValueError, SyntaxError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, separators=(",", ":")))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
