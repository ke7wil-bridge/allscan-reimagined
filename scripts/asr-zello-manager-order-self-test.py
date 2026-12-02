#!/usr/bin/env python3
"""Fail-closed restart order; no host network, firewall or Docker mutations."""
import asyncio
import os
from pathlib import Path
import runpy
import tempfile

m=runpy.run_path(str(Path(__file__).with_name("asr-zello-docker-pair.py")))
Pair=m["Pair"]

async def exercise(root, fault=None, stopped=False):
    events=[]
    async def fence():
        events.append("fence")
        if fault=="fence":
            raise RuntimeError("fence")
    async def reconcile():
        events.append("reconcile")
        if fault=="reconcile":
            raise RuntimeError("reconcile")
    async def prepare():
        events.append("prepare")
        if fault=="prepare":
            raise RuntimeError("DNS unavailable")
        return ["1.1.1.1"]
    async def generations(stop):
        events.append("launch")
        assert pair.trusted_addresses==["1.1.1.1"]
    identity=os.getuid() or 12345
    group=os.getgid() or 12345
    pair=Pair(root,{"trusted":"sha256:"+"a"*64,"runtime":"sha256:"+"b"*64},
        {"trusted":["/bin/false"],"runtime":["/bin/false"]},
        uid=identity,gid=group,trusted_host_network=True,fence=fence,prepare=prepare)
    pair.reconcile=reconcile
    pair.run_generations=generations
    stop=asyncio.Event()
    if stopped:
        stop.set()
    try:
        await pair.run(stop)
    except RuntimeError:
        assert fault is not None
    else:
        assert fault is None
    expected={
        "fence":["fence"],
        "reconcile":["fence","reconcile"],
        "prepare":["fence","reconcile","prepare"],
        None:["fence","reconcile"] if stopped else ["fence","reconcile","prepare","launch"],
    }
    assert events==expected[fault],events
    fd=pair.acquire_lock()
    os.close(fd)

async def main():
    with tempfile.TemporaryDirectory(prefix="asr376-order-") as tmp:
        for fault in (None,"fence","reconcile","prepare"):
            await exercise(Path(tmp),fault)
        await exercise(Path(tmp),stopped=True)
    print("Zello manager closed fence, reconciliation before DNS, failure gates and stop ordering: PASS")
asyncio.run(main())
