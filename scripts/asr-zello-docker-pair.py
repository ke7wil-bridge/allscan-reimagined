#!/usr/bin/env python3
"""Explicit Docker lifecycle for a paired Zello service (candidate, not installed).

A Docker CLI process is not a container. Use immutable container IDs and
generation labels, await container exit, explicitly remove both participants,
and refuse replacement if removal cannot be verified. No shell invocation.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import stat
import tempfile
import time

HERE = Path(__file__).resolve().parent
generation = runpy.run_path(str(HERE / "asr-zello-pair-lifecycle.py"))["generation"]
LABEL = "org.allscan-reimagined.zello.generation"
ID = re.compile(r"[0-9a-f]{64}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")


def write_hosts_file(path, text, uid=None, gid=None):
    # Owner-only: the container runs as this uid, so it can still read the
    # read-only bind mount; nobody else on the host needs to.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    if uid is not None and os.geteuid() == 0:
        os.fchown(fd, uid, gid)
    with os.fdopen(fd, "w") as stream:
        stream.write(text)


class DockerError(RuntimeError):
    pass


async def docker(*args, timeout=20, check=True):
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/docker", *args, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if check and proc.returncode:
        raise DockerError("Docker operation failed: " + args[0])
    return proc.returncode, out.decode("utf-8", errors="replace").strip()


class Pair:
    def __init__(self, parent, images, commands, *, extra_mounts=None,
                 grace=.65, max_failures=5, stable_seconds=60, uid=None, gid=None, fixture_loopback=False, trusted_host_network=False, trusted_addresses=None, fence=None, prepare=None, trusted_container=None):
        self.parent = Path(parent).absolute()
        info = self.parent.lstat()
        if (self.parent.resolve() != self.parent or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("pair parent must be private and service owned")
        self.journal = self.parent / "active-generation.json"
        self.uid = os.geteuid() if uid is None else uid
        self.gid = os.getegid() if gid is None else gid
        if (type(self.uid) is not int or type(self.gid) is not int
                or not 0 < self.uid < 2**31 or not 0 < self.gid < 2**31):
            raise ValueError("explicit non-root container identity required")
        if os.geteuid() != 0 and (self.uid, self.gid) != (os.geteuid(), os.getegid()):
            raise ValueError("unprivileged launcher cannot assign another identity")
        self.images, self.commands = images, commands
        self.extra_mounts = extra_mounts or {}
        self.fixture_loopback = fixture_loopback
        if type(trusted_host_network) is not bool or (trusted_host_network and fixture_loopback):
            raise ValueError("invalid trusted network selection")
        # Docker nodes: the trusted peer joins the Asterisk container's network
        # namespace (loopback USRP) instead of the host's. Never both.
        if trusted_container is not None:
            if (not isinstance(trusted_container, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", trusted_container)
                    or trusted_host_network or fixture_loopback):
                raise ValueError("invalid trusted container network selection")
            trusted_host_network = True
        self.trusted_container = trusted_container
        self.trusted_host_network = trusted_host_network
        self.trusted_addresses = trusted_addresses or []
        self.fence = fence
        self.prepare = prepare
        if trusted_host_network and prepare is not None and fence is None:
            raise ValueError('host network preparation requires a separate closed fence')
        self.grace, self.max_failures, self.stable_seconds = grace, max_failures, stable_seconds
        if (set(images) != {"trusted", "runtime"} or set(commands) != set(images)
                or not all(IMAGE.fullmatch(i) for i in images.values())
                or not .4 <= grace <= 3 or max_failures < 1 or stable_seconds <= 0):
            raise ValueError("invalid pair configuration")
        self.ids = {}
        self.names = {}
        self.root = None
        self.token = None
        self.starts = 0

    def sync_parent(self):
        fd = os.open(self.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def acquire_lock(self):
        fd = os.open(self.parent / "pair.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077):
                raise DockerError("unsafe pair lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def record_generation(self):
        # Persist identity BEFORE any Docker create; on abrupt manager loss
        # the next owner can reconcile even an interrupted create operation.
        fd, name = tempfile.mkstemp(prefix=".journal-", dir=self.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump({"schema": 1, "token": self.token, "directory": self.root.name}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.journal)
            self.sync_parent()
        finally:
            Path(name).unlink(missing_ok=True)

    def read_generation(self):
        try:
            fd = os.open(self.journal, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 4096):
                raise DockerError("unsafe generation journal")
            data = json.loads(stream.read(4097))
        if (not isinstance(data, dict) or set(data) != {"schema", "token", "directory"}
                or data["schema"] != 1 or not isinstance(data["token"], str)
                or not re.fullmatch(r"[a-f0-9]{20}", data["token"])
                or not isinstance(data["directory"], str)
                or not re.fullmatch(r"pair-[a-zA-Z0-9_-]{8}", data["directory"])):
            raise DockerError("invalid generation journal")
        return data

    async def reconcile(self):
        data = self.read_generation()
        if data is None:
            return
        self.token = data["token"]
        self.root = self.parent / data["directory"]
        self.ids = {}
        for cid in await self.list_owned():
            _, role = await docker("inspect", "--format",
                '{{ index .Config.Labels "org.allscan-reimagined.zello.role" }}', cid)
            if role not in ("runtime", "trusted") or role in self.ids:
                raise DockerError("unexpected container in recorded generation")
            self.ids[role] = cid
        await self.cleanup(runtime_failed=True)

    async def list_owned(self):
        _, result = await docker("ps", "-aq", "--no-trunc", "--filter",
                                 "label=" + LABEL + "=" + self.token)
        ids = result.splitlines()
        if any(not ID.fullmatch(i) for i in ids):
            raise DockerError("invalid Docker identity response")
        return ids

    async def create(self, role):
        peer = "runtime" if role == "trusted" else "trusted"
        name = "asr-zello-pair-" + self.token + "-" + role
        self.names[role] = name
        # Only ASR-owned trusted code can use host network access. The
        # independently supplied runtime always has network-none.
        args = ["create", "--pull", "never", "--name", name,
                "--label", LABEL + "=" + self.token,
                "--label", "org.allscan-reimagined.zello.role=" + role,
                "--network", (("container:" + self.trusted_container if self.trusted_container else "host")
                              if role == "trusted" and self.trusted_host_network else "none"), "--user", f"{self.uid}:{self.gid}",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--read-only", "--memory", "256m", "--cpus", "1",
                "--pids-limit", "64", "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
                "--mount", f"type=bind,src={self.root / role},dst=/own",
                "--mount", f"type=bind,src={self.root / peer},dst=/peer,readonly"]
        if self.fixture_loopback:
            args += ["--add-host", "zello.io:127.0.0.1"]
        if role == "trusted" and self.trusted_container:
            # Docker refuses --add-host when joining another container's
            # network, so pin the endpoint with a read-only hosts file.
            hosts = self.root / "hosts"
            lines = ["127.0.0.1 localhost"] + [ip + " zello.io" for ip in self.trusted_addresses]
            await asyncio.to_thread(write_hosts_file, hosts, "\n".join(lines) + "\n", self.uid, self.gid)
            args += ["--mount", f"type=bind,src={hosts},dst=/etc/hosts,readonly"]
        elif role == "trusted":
            for ip in self.trusted_addresses:
                args += ["--add-host", "zello.io:" + ip]
        for source, destination, readonly in self.extra_mounts.get(role, ()):
            args += ["--mount", f"type=bind,src={source},dst={destination}" +
                     (",readonly" if readonly else "")]
        executable, *arguments = self.commands[role]
        _, cid = await docker(*args, "--entrypoint", executable,
                              self.images[role], *arguments)
        if not ID.fullmatch(cid):
            raise DockerError("invalid created container ID")
        self.ids[role] = cid

    async def wait_exit(self, cid):
        # docker wait is intentionally long-running. Cancellation stops only
        # the CLI; explicit remove below owns the actual container lifecycle.
        _, value = await docker("wait", cid, timeout=None)
        if not re.fullmatch(r"[0-9]+", value):
            raise DockerError("invalid container exit status")
        return int(value)

    async def remove(self, cid):
        # Only IDs returned by our generation-filtered listing are used.
        await docker("rm", "-f", cid, check=False)
        if cid in await self.list_owned():
            raise DockerError("container removal not verified")

    async def cleanup(self, runtime_failed=False):
        owned = await self.list_owned()
        runtime = self.ids.get("runtime")
        if runtime in owned:
            await self.remove(runtime)
        if (runtime_failed or runtime in owned) and self.ids.get("trusted") in owned:
            # The still-running trusted audio leg gets a chance to emit EOT.
            await asyncio.sleep(self.grace)
        # Let the trusted peer publish unavailable health and release PTT
        # on orderly shutdown. A forced remove remains the final fallback.
        trusted = self.ids.get("trusted")
        if trusted in await self.list_owned():
            await docker("stop", "-t", "8", trusted, timeout=15, check=False)
        # Includes containers created even if the create response was lost.
        for cid in await self.list_owned():
            await self.remove(cid)
        if await self.list_owned():
            raise DockerError("old generation still present")
        # Remove only the allocated socket generation, after verifying both
        # containers are gone. Persistent history lives outside this path.
        if self.root.exists() or self.root.is_symlink():
            info = self.root.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or self.root.resolve() != self.root):
                raise DockerError("unsafe recorded socket directory")
            shutil.rmtree(self.root)
        self.journal.unlink(missing_ok=True)
        self.sync_parent()

    async def run(self, stop):
        fd = self.acquire_lock()
        try:
            # Close outbound TLS before cleaning an abandoned generation.
            # DNS or endpoint preparation failure must never strand old
            # peers, and no new peer can launch before the fence is ready.
            if self.fence is not None:
                await self.fence()
            await self.reconcile()
            if stop.is_set():
                return
            if self.prepare is not None:
                self.trusted_addresses = await self.prepare()
            await self.run_generations(stop)
        finally:
            os.close(fd)

    async def run_generations(self, stop):
        consecutive = 0
        while not stop.is_set():
            self.root = generation(self.parent)
            self.token = secrets.token_hex(10)
            self.ids = {}
            self.names = {}
            tasks = {}
            started = time.monotonic()
            runtime_failed = False
            self.record_generation()
            try:
                for role in ("trusted", "runtime"):
                    if os.geteuid() == 0:
                        os.chown(self.root / role, self.uid, self.gid)
                for role in ("trusted", "runtime"):
                    if stop.is_set():
                        break
                    await self.create(role)
                if not stop.is_set():
                    for role in ("trusted", "runtime"):
                        await docker("start", self.ids[role])
                    self.starts += 1
                    tasks = {role: asyncio.create_task(self.wait_exit(cid))
                             for role, cid in self.ids.items()}
                    tasks["stop"] = asyncio.create_task(stop.wait())
                    done, _ = await asyncio.wait(tasks.values(), return_when=asyncio.FIRST_COMPLETED)
                    for role, task in tasks.items():
                        if task in done and role != "stop":
                            task.result()
                    runtime_failed = tasks["runtime"] in done and not stop.is_set()
            finally:
                for task in tasks.values():
                    task.cancel()
                await asyncio.gather(*tasks.values(), return_exceptions=True)
                await self.cleanup(runtime_failed)
            if stop.is_set():
                return
            consecutive = 0 if time.monotonic()-started >= self.stable_seconds else consecutive+1
            if consecutive >= self.max_failures:
                raise DockerError("paired container recovery limit reached")
            try:
                await asyncio.wait_for(stop.wait(), min(10, .4 * 2**max(0, consecutive-1)))
            except asyncio.TimeoutError:
                pass
