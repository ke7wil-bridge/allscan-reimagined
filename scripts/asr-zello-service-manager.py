#!/usr/bin/env python3
"""Root-managed isolated Zello pair service, candidate (not auto-installed).

Only fixed production mounts; the configured images must already exist.
Host networking is restricted to the ASR-owned trusted peer. Host firewall
and service UID egress qualification are prerequisites for activation.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pwd
import re
import grp
from pathlib import Path
import runpy
import signal
import stat
import subprocess
import sys

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-docker-pair.py"))
Pair, docker = m["Pair"], m["docker"]
egress = runpy.run_path(str(HERE / "asr-zello-egress.py"))
ACCOUNT = "asr-zello-isolated"
BASE = Path("/opt/allscan-reimagined-bridges/zello")
STATE = Path("/var/lib/allscan-reimagined/zello-pair")
POLICY = Path("/var/lib/allscan-reimagined/admin")
CONFIG = Path("/etc/allscan-reimagined/zello-isolated.json")
LIB = Path("/usr/local/libexec/allscan-reimagined/zello-isolated")


def checked(path, uid, *, directory, forbidden):
    path = Path(path).absolute()
    info = path.lstat()
    if (path.resolve() != path
            or info.st_uid != uid or info.st_mode & forbidden
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            or (not directory and info.st_nlink != 1)):
        raise ValueError("unsafe service path: " + path.name)
    return info


def read_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_nlink != 1 or info.st_mode & 0o077
                or info.st_size > 4096):
            raise ValueError("unsafe manager configuration")
        data = json.loads(stream.read(4097))
    return validate(data)


def validate(data):
    if (not isinstance(data, dict)
            or not {"schema", "trustedImage", "runtimeImage", "uid", "gid"} <= set(data)
            or not set(data) <= {"schema", "trustedImage", "runtimeImage", "uid", "gid",
                                 "asteriskContainer", "policyDir"}
            or ("policyDir" in data and "asteriskContainer" not in data)
            or type(data["schema"]) is not int or data["schema"] != 1
            or any(not isinstance(data[k], str) or not m["IMAGE"].fullmatch(data[k])
                   for k in ("trustedImage", "runtimeImage"))
            or any(type(data[k]) is not int or not 0 < data[k] < 2**31
                   for k in ("uid", "gid"))):
        raise ValueError("invalid manager configuration")
    if data["trustedImage"] == data["runtimeImage"]:
        raise ValueError("trusted and external images must be distinct")
    if "asteriskContainer" in data and (
            not isinstance(data["asteriskContainer"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", data["asteriskContainer"])):
        raise ValueError("invalid Asterisk container identity")
    if "policyDir" in data and (
            not isinstance(data["policyDir"], str)
            or not re.fullmatch(r"/[A-Za-z0-9_./-]{1,200}", data["policyDir"])
            or ".." in Path(data["policyDir"]).parts or len(Path(data["policyDir"]).parts) < 3):
        raise ValueError("invalid policy directory")
    return data


NETNS = "/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py"


def container_prefix(name):
    """Same validated route the other Docker bridges use to enter Asterisk's namespace."""
    return [NETNS, "--container", name, "--proc-root", "/proc", "--"]


def plan(data, *, base=BASE, state=STATE, policy=None, lib=LIB):
    """Pure fixed-mount plan: never forward arbitrary config paths or commands."""
    data = validate(data)
    # Docker nodes: the web container's own admin directory (the page writes
    # global bans and Zello kicks there), recorded at install time.
    policy = Path(data["policyDir"]) if policy is None and "policyDir" in data else (policy or POLICY)
    images = {"trusted": data["trustedImage"], "runtime": data["runtimeImage"]}
    commands = {"trusted": ["/usr/bin/python3", "/asr/asr-zello-service-peer.py", "trusted"],
                "runtime": ["/opt/asl-zello-bridge/venv/bin/python",
                            "/asr/asr-zello-service-peer.py", "runtime"]}
    mounts = {
        "trusted": [(lib, "/asr", True), (base/"settings", "/settings", True),
                    (policy, "/policy", True), (state/"history", "/history", False),
                    (base/"dashboard", "/dashboard", False)],
        "runtime": [(lib, "/asr", True), (base/"credentials", "/credentials", True)],
    }
    return images, commands, mounts


def preflight(data):
    uid, gid = data["uid"], data["gid"]
    account = pwd.getpwnam(ACCOUNT)
    if (account.pw_uid != uid or account.pw_gid != gid
            or grp.getgrnam(ACCOUNT).gr_gid != gid
            or any(p.pw_uid == uid and p.pw_name != ACCOUNT for p in pwd.getpwall())
            or set(os.getgrouplist(ACCOUNT, gid)) != {gid}
            or account.pw_shell not in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false")):
        raise ValueError("dedicated non-login service account required")
    # Parent directories must be owned by root and not writable by service
    # or web reader. Root-owned credential/config files can be group-read.
    policy = Path(data["policyDir"]) if "policyDir" in data else POLICY
    for path in (BASE, STATE, policy, LIB, BASE/"settings", BASE/"credentials"):
        checked(path, 0, directory=True, forbidden=0o022)
    checked(STATE/"generations", 0, directory=True, forbidden=0o077)
    checked(STATE/"history", uid, directory=True, forbidden=0o077)
    dash = checked(BASE/"dashboard", uid, directory=True, forbidden=0o027)
    if not dash.st_mode & stat.S_ISGID:
        raise ValueError("dashboard directory must be setgid")
    for path in (BASE/"settings/trusted.json", BASE/"credentials/zello.json",
                 BASE/"credentials/zello.key"):
        info = checked(path, 0, directory=False, forbidden=0o027)
        if info.st_gid != gid or not info.st_mode & 0o040:
            raise ValueError("service group cannot read configuration")
    for path in (BASE/"settings", BASE/"credentials"):
        info = path.stat()
        if info.st_gid != gid or info.st_mode & 0o007 or not info.st_mode & 0o010:
            raise ValueError("service-only configuration directory required")
    for name in ("asr-zello-service-peer.py", "asr-zello-channel-proxy.py",
                 "asr-zello-channel-adapter.py", "asr-zello-dashboard-stage.py",
                 "asr-zello-namespace-transport.py", "asr-zello-usrp-adapter.py",
                 "asr-zello-runtime-supervisor.py"):
        checked(LIB/name, 0, directory=False, forbidden=0o022)
    checked(policy/"global-bans.list", 0, directory=False, forbidden=0o022)


async def container_identity(container):
    code, out = await docker("inspect", "--format",
                             "{{.Id}} {{.State.StartedAt}} {{.State.Running}}", container,
                             check=False)
    return out if code == 0 and out.endswith(" true") else None


async def wait_container(container, seconds=75):
    for _ in range(seconds // 3):
        if await container_identity(container):
            return
        await asyncio.sleep(3)
    raise ValueError("Asterisk container is not running")


async def watch_container(container, stop, changed, interval=3):
    baseline = await container_identity(container)
    while not stop.is_set():
        await asyncio.sleep(interval)
        if await container_identity(container) != baseline:
            changed.set()
            stop.set()
            return


async def main(check_only, cleanup_only=False):
    if os.geteuid() != 0:
        raise ValueError("service manager requires root")
    data = read_config(CONFIG)
    preflight(data)
    images, commands, mounts = plan(data)
    _, security = await docker("info", "--format", "{{json .SecurityOptions}}")
    if any("name=rootless" in option or "name=userns" in option
           for option in json.loads(security)):
        raise ValueError("UID-mapped Docker daemon is not qualified for egress fence")
    container = data.get("asteriskContainer")
    if container:
        # After a reboot Docker may start this unit before the Asterisk
        # container is up; wait for it (inside systemd's start timeout).
        await wait_container(container)
        # Docker node: the trusted peer shares Asterisk's namespace, so the
        # fence lives there too. Fail closed if that container is not running.
        checked(NETNS, 0, directory=False, forbidden=0o022)
        egress["use_container_namespace"](container_prefix(container))
    # Refuse unowned table during preflight, without mutating the firewall.
    egress["installed"]()
    for image in images.values():
        _, actual = await docker("image", "inspect", "--format", "{{.Id}}", image)
        if image != actual:
            raise ValueError("local image identity mismatch")
    if check_only:
        print("ASR isolated Zello manager prerequisites: PASS")
        return
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    settings = json.loads((BASE/"settings/trusted.json").read_text())
    async def fence():
        await asyncio.to_thread(egress["install"], data["uid"],
                                settings["usrp_rx"], settings["usrp_tx"], [], closed=True)
    async def prepare():
        ips = await asyncio.to_thread(egress["resolve"])
        await asyncio.to_thread(egress["install"], data["uid"],
                                settings["usrp_rx"], settings["usrp_tx"], ips)
        return ips
    pair = Pair(STATE/"generations", images, commands, extra_mounts=mounts,
                uid=data["uid"], gid=data["gid"], trusted_host_network=not container,
                trusted_container=container or None, fence=fence, prepare=prepare)
    changed = asyncio.Event()
    watcher = None
    if container and not cleanup_only:
        # The peers share Asterisk's network namespace and the fence lives in
        # it. A restart or recreate of that container invalidates both, so
        # stop cleanly and let systemd start a fresh generation.
        watcher = asyncio.create_task(watch_container(container, stop, changed))
    if cleanup_only:
        # Only invoked after systemd has stopped the manager. The lock and
        # journal prevent cleanup of an active or unrelated generation.
        fd = pair.acquire_lock()
        try:
            await pair.reconcile()
        finally:
            os.close(fd)
        return
    try:
        await pair.run(stop)
    finally:
        if watcher is not None:
            watcher.cancel()
    if changed.is_set():
        raise RuntimeError("Asterisk container changed; restarting the Zello pair")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(main(args.check, args.cleanup))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError):
        print("ASR isolated Zello manager failed; verify prerequisites and journal", file=sys.stderr)
        raise SystemExit(1)
