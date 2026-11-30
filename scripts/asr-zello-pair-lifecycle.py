#!/usr/bin/env python3
"""Candidate paired-generation lifecycle, independent of Docker/systemd.

Both participants must be stopped and reaped before a fresh socket generation
is allocated. Never reconnect a surviving connected Unix datagram socket to
a replacement process's stale filesystem address. The caller owns process
launch, readiness and persistent data. No production installation.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import stat
import tempfile


def generation(parent):
    parent = Path(parent).absolute()
    info = parent.lstat()
    if (parent.resolve() != parent or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("generation parent must be private and service owned")
    root = Path(tempfile.mkdtemp(prefix="pair-", dir=parent))
    for name in ("trusted", "runtime"):
        (root / name).mkdir(mode=0o700)
    return root


async def reap(child, timeout=5):
    if child.returncode is None:
        try:
            child.terminate()
        except ProcessLookupError:
            pass
    try:
        await asyncio.wait_for(child.wait(), timeout)
    except asyncio.TimeoutError:
        try:
            child.kill()
        except ProcessLookupError:
            pass
        await child.wait()


async def run_pair(parent, launch, stop, *, max_generations=5,
                   delay=.4, shutdown_timeout=5):
    """launch(role, generation) returns a process with asyncio child semantics.

    One exit (even zero) invalidates the whole pair. Never launch another
    generation until both old children are reaped. A stop request never
    restarts. Return completed generation count; raise on restart exhaustion.
    """
    if max_generations < 1 or delay <= 0 or shutdown_timeout <= 0:
        raise ValueError("invalid recovery policy")
    for attempt in range(max_generations):
        if stop.is_set():
            return attempt
        root = generation(parent)
        children, tasks = [], []
        try:
            for role in ("trusted", "runtime"):
                if stop.is_set():
                    break
                children.append(await launch(role, root))
            if len(children) == 2:
                tasks = [asyncio.create_task(p.wait()) for p in children]
                tasks.append(asyncio.create_task(stop.wait()))
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.gather(*(reap(p, shutdown_timeout) for p in children))
        if stop.is_set():
            return attempt + 1
        if attempt + 1 == max_generations:
            raise RuntimeError("paired runtime recovery limit reached")
        try:
            await asyncio.wait_for(stop.wait(), min(10, delay * 2**attempt))
        except asyncio.TimeoutError:
            pass
    return max_generations
