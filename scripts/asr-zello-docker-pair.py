#!/usr/bin/env python3
"""Explicit Docker lifecycle for a paired Zello service (candidate, not installed).

A Docker CLI process is not a container. Use immutable container IDs and
generation labels, await container exit, explicitly remove both participants,
and refuse replacement if removal cannot be verified. No shell invocation.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import time

HERE = Path(__file__).resolve().parent
generation = runpy.run_path(str(HERE / "asr-zello-pair-lifecycle.py"))["generation"]
LABEL = "org.allscan-reimagined.zello.generation"
ID = re.compile(r"[0-9a-f]{64}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")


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
                 grace=.65, max_failures=5, stable_seconds=60, uid=None, gid=None, fixture_loopback=False):
        self.parent = Path(parent)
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
        # This initial launcher is deliberately network-none on BOTH sides.
        # The trusted egress/ASL host endpoint is a separate service gate.
        args = ["create", "--pull", "never", "--name", name,
                "--label", LABEL + "=" + self.token,
                "--label", "org.allscan-reimagined.zello.role=" + role,
                "--network", "none", "--user", f"{self.uid}:{self.gid}",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--read-only", "--memory", "256m", "--cpus", "1",
                "--pids-limit", "64", "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m",
                "--mount", f"type=bind,src={self.root / role},dst=/own",
                "--mount", f"type=bind,src={self.root / peer},dst=/peer,readonly"]
        if self.fixture_loopback:
            args += ["--add-host", "zello.io:127.0.0.1"]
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
        # Includes containers created even if the create response was lost.
        for cid in await self.list_owned():
            await self.remove(cid)
        if await self.list_owned():
            raise DockerError("old generation still present")
        # Remove only the allocated socket generation, after verifying both
        # containers are gone. Persistent history lives outside this path.
        shutil.rmtree(self.root)

    async def run(self, stop):
        consecutive = 0
        while not stop.is_set():
            self.root = generation(self.parent)
            self.token = secrets.token_hex(10)
            self.ids = {}
            self.names = {}
            tasks = {}
            started = time.monotonic()
            runtime_failed = False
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
