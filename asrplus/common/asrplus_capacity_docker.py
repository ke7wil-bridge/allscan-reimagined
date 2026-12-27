"""ASRPlus capacity limit on a Docker node: the parts that differ from a native node.

On a native node the patched app_rpt.so replaces the stock one (dpkg-divert) and
asrplus-capacityd runs next to Asterisk. In Docker the Asterisk container is the
operator's own, so ASRPlus never edits its image or its compose file:

* the admission service (asrplus-capacityd) runs on the Docker HOST, as it does
  natively; its socket folder is mounted into the container;
* the patched module for the container's exact ASL3 release is copied to a staged
  file on the host and mounted read-only over the stock module through ONE
  ASRPlus-owned compose override file (never the operator's compose file);
* one `capacity_socket` line is added to rpt.conf (a host bind mount);
* the container is recreated once, only when the operator asks for it.

The way back is: delete the override and the rpt.conf line, recreate once. The stock
module inside the image is never modified.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

import asrplus_runtime

STAGE = "var/lib/asrplus-capacity-docker"
STAGED_MODULE = STAGE + "/app_rpt.so"
OVERRIDE = STAGE + "/compose-override.yml"
DROPIN = "etc/systemd/system/asrplus-capacityd.service.d/asrplus-docker.conf"
SERVICE_USER = "asrplus-capacity"
SOCKET_DIR = "/run/asrplus-capacity"
# The idle disconnect reads the node's activity log from this host folder (mounted into the container).
ARCHIVE = "/var/log/asrplus-idle"
MODULE_IN_CONTAINER = "/usr/lib/x86_64-linux-gnu/asterisk/modules/app_rpt.so"
# Commands that must run inside the Asterisk container, not on the host.
IN_CONTAINER = frozenset(("dpkg-query", "dpkg", "id", "sha256sum", "cat", asrplus_runtime.ASTERISK))
MARK = "# ASRPlus capacity limit: written and removed by ASRPlus. Do not edit."
SAFE = re.compile(r"[A-Za-z0-9_./-]+")

CONTAINER_RESTART_NOTICE = (
    "Turning this on restarts the Asterisk container once (about a minute). "
    "Every station on this node is disconnected while it restarts. "
    "Nothing restarts until you press the restart button.")


def _error(message: str):
    import asrplus_capacity
    return asrplus_capacity.CapacityError(message)


def facts(env) -> dict | None:
    """None on a native node. On Docker: container name and the host folders, or {'problem': text}."""
    if not asrplus_runtime.docker_mode(env.path(str(asrplus_runtime.MODE_FILE))):
        return None
    owner = int(os.environ.get("ASRPLUS_TEST_OWNER", "0")) if str(env.root) != "/" else 0
    try:
        profile = asrplus_runtime._safe_root_file(env.path(str(asrplus_runtime.PROFILE)), owner)
        _web, container, _config = asrplus_runtime.parse_profile(profile)
        folder = str(profile.get("asteriskConfig") or "")
    except (asrplus_runtime.RuntimeUnavailable, OSError) as error:
        return {"problem": f"ASR's Docker profile could not be read: {str(error)[:120]}"}
    if not SAFE.fullmatch(folder) or ".." in Path(folder).parts or not folder.startswith("/"):
        return {"problem": "ASR's Docker profile has no usable Asterisk settings folder."}
    return {"container": container, "asteriskConfig": folder, "docker": asrplus_runtime.DOCKER}


def wrap(info: dict, command: list[str]) -> list[str]:
    """Run a node-fact command inside the Asterisk container."""
    if command and command[0] in IN_CONTAINER:
        return [info["docker"], "exec", info["container"], *command]
    return command


def rpt_conf(env, info: dict) -> Path:
    return env.path(info["asteriskConfig"] + "/rpt.conf")


def inspect(env, info: dict) -> dict:
    """What `docker inspect` says about the container, or {} when it cannot be read."""
    result = env.run(info["docker"], "inspect", info["container"])
    try:
        value = json.loads(result.stdout)[0]
    except (ValueError, IndexError, TypeError):
        return {}
    return value if result.returncode == 0 and isinstance(value, dict) else {}


def compose_of(inspected: dict, env=None) -> dict | None:
    """The compose project of the container (from its labels), or None.

    After ASRPlus recreated the container its own override file is listed next to the
    operator's file; it is ignored here. Any other second file is refused."""
    labels = (inspected.get("Config") or {}).get("Labels") or {}
    ours = str(env.path(OVERRIDE)) if env is not None else ""
    config = ",".join(item for item in str(labels.get("com.docker.compose.project.config_files") or "").split(",")
                      if item != ours)
    values = {"project": labels.get("com.docker.compose.project"),
              "directory": labels.get("com.docker.compose.project.working_dir"),
              "service": labels.get("com.docker.compose.service"), "file": config}
    if (not all(isinstance(item, str) and item for item in values.values()) or "," in config
            or not all(SAFE.fullmatch(item) for item in values.values())):
        return None
    return values


def started(env, info: dict) -> tuple[int, bool]:
    """(start time in microseconds since the epoch, running) of the container."""
    state = inspect(env, info).get("State") or {}
    text = str(state.get("StartedAt") or "")
    try:
        import calendar
        seconds = calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))
        fraction = re.search(r"\.(\d{1,9})", text)
        micro = int((fraction.group(1) + "000000")[:6]) if fraction else 0
        return seconds * 1_000_000 + micro, state.get("Running") is True
    except ValueError:
        return 0, False


def mounts_foreign_module(inspected: dict, env) -> bool:
    """True when something other than ASRPlus is already mounted over the module."""
    ours = str(env.path(STAGED_MODULE))
    for mount in inspected.get("Mounts") or []:
        if mount.get("Destination") == MODULE_IN_CONTAINER and mount.get("Source") != ours:
            return True
    return False


def mounted_by_us(inspected: dict, env) -> bool:
    ours = str(env.path(STAGED_MODULE))
    return any(mount.get("Destination") == MODULE_IN_CONTAINER and mount.get("Source") == ours
               for mount in inspected.get("Mounts") or [])


def in_use(env, info: dict) -> bool:
    """True while the container would still start with our files mounted: a plain restart keeps
    old mounts, so only a recreate frees them. Not being able to tell counts as in use."""
    if not env.path(STAGED_MODULE).exists():
        return False
    if "container" not in info:
        return True
    inspected = inspect(env, info)
    if inspected:
        return mounted_by_us(inspected, env)
    return env.run(info["docker"], "version").returncode != 0


def override_text(env) -> str:
    module = str(env.path(STAGED_MODULE))
    return (f"{MARK}\nservices:\n  SERVICE:\n    volumes:\n"
            f"      - \"{module}:{MODULE_IN_CONTAINER}:ro\"\n"
            f"      - \"{SOCKET_DIR}:{SOCKET_DIR}\"\n"
            f"      - \"{ARCHIVE}:{ARCHIVE}\"\n")


def compose_command(env, info: dict, compose: dict, with_override: bool) -> list[str]:
    files = ["-f", compose["file"]]
    if with_override:
        files += ["-f", str(env.path(OVERRIDE))]
    return [info["docker"], "compose", "--project-directory", compose["directory"],
            "-p", compose["project"], *files, "up", "-d", "--force-recreate", "--no-deps",
            compose["service"]]


def dropin_text(gid: int) -> str:
    """The container's asterisk group reaches the socket and settings; the folder survives restarts."""
    return (f"{MARK}\n[Unit]\nBefore=docker.service\n\n[Service]\nDynamicUser=no\nUser={SERVICE_USER}\nGroup={gid}\nSupplementaryGroups=\n"
            f"SupplementaryGroups={gid}\nRuntimeDirectoryPreserve=yes\nExecStart=\n"
            f"ExecStart=/usr/local/sbin/asrplus-capacityd --state-dir=/var/lib/asrplus-capacity --group={gid}\n")


def write_file(path: Path, data: bytes, mode: int, gid: int | None = None) -> None:
    import asrplus_capacity as capacity
    capacity._atomic_bytes(path, data, mode, gid)


def prepare(env, info: dict, compose: dict, module: dict, gid: int, uid: int | None = None) -> None:
    """Stage everything on the host. Nothing here touches the running container."""
    # A fixed system account: with a dynamic one the runtime folder can come out owned by
    # nobody, and the socket could not be put in the container's group.
    if env.run("getent", "passwd", SERVICE_USER).returncode != 0:
        made = env.run("useradd", "--system", "--user-group", "--no-create-home",
                       "--shell", "/usr/sbin/nologin", SERVICE_USER)
        if made.returncode != 0:
            raise _error(f"The service account could not be created: {made.stderr.strip()[-120:]}")
    archive = env.path(ARCHIVE)
    archive.mkdir(parents=True, exist_ok=True)
    if uid is not None and os.geteuid() == 0:
        os.chown(archive, uid, -1)
    archive.chmod(0o700)
    drop = env.path(DROPIN)
    drop.parent.mkdir(parents=True, exist_ok=True)
    if not drop.exists() or drop.read_text(encoding="utf-8") != dropin_text(gid):
        write_file(drop, dropin_text(gid).encode(), 0o640)
        drop.chmod(0o644)
        env.run("systemctl", "daemon-reload")
    stage = env.path(STAGE)
    stage.mkdir(parents=True, exist_ok=True)
    stage.chmod(0o755)
    if env.path(STAGED_MODULE).is_dir():
        _drop_module(env)
    write_file(env.path(STAGED_MODULE), module["path"].read_bytes(), 0o640, gid)
    write_file(env.path(OVERRIDE), override_text(env).replace("SERVICE", compose["service"], 1).encode(), 0o640)


def _drop_module(env) -> None:
    """Remove the staged module. When its file was missing at a container start, Docker left an
    empty folder with that name; that goes too."""
    path = env.path(STAGED_MODULE)
    if path.is_dir() and not path.is_symlink():
        path.rmdir()
    else:
        path.unlink(missing_ok=True)


def unstage(env, *, everything: bool) -> None:
    """Take the override away (the next container start is stock). everything: the staged files
    too, unless the container still mounts them (it could not start again without them)."""
    env.path(OVERRIDE).unlink(missing_ok=True)
    if everything and not in_use(env, env.docker):
        _drop_module(env)
        drop = env.path(DROPIN)
        if drop.exists():
            drop.unlink()
            try:
                drop.parent.rmdir()
            except OSError:
                pass
            env.run("systemctl", "daemon-reload")
        env.run("userdel", SERVICE_USER)
        try:
            env.path(STAGE).rmdir()
        except OSError:
            pass


def recreate(env, info: dict, compose: dict, with_override: bool, wait: int = 90) -> None:
    """Recreate the Asterisk container once and wait until it runs."""
    before, _ = started(env, info)
    result = env.run(*compose_command(env, info, compose, with_override))
    if result.returncode != 0:
        raise _error(f"The Asterisk container could not be recreated: {result.stderr.strip()[-160:]}")
    for _ in range(wait):
        when, running = started(env, info)
        if running and when != before:
            return
        time.sleep(1)
    raise _error("The Asterisk container did not come back in time; check it before doing anything else.")
