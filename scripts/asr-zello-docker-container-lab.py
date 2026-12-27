#!/usr/bin/env python3
"""Real Docker lab (no root, no production names): the trusted peer joins a
throwaway "Asterisk" container's network namespace, gets a pinned hosts file
instead of --add-host, and the manager-side watcher notices a recreate (#891)."""
import asyncio
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
pair_mod = runpy.run_path(str(HERE / "asr-zello-docker-pair.py"))
mgr = runpy.run_path(str(HERE / "asr-zello-service-manager.py"))
Pair, docker = pair_mod["Pair"], pair_mod["docker"]
NAME = "asr891-lab-ast"
IMAGE = "python:3-slim"
PY = "/usr/local/bin/python3"


def sh(*args):
    return subprocess.run(args, capture_output=True, text=True, check=False)


async def until(condition, timeout=30):
    async def poll():
        while not condition():
            await asyncio.sleep(.05)
    await asyncio.wait_for(poll(), timeout)


async def main(root):
    sh("docker", "rm", "-f", NAME)
    assert sh("docker", "run", "-d", "--name", NAME, "--network", "none", IMAGE,
              PY, "-c", "import time; time.sleep(600)").returncode == 0
    try:
        _, image = await docker("image", "inspect", "--format", "{{.Id}}", IMAGE)
        commands = {
            "trusted": [PY, "-c", "from pathlib import Path; import time; "
                        "Path('/own/ready').write_text(open('/etc/hosts').read()); time.sleep(300)"],
            "runtime": [PY, "-c", "from pathlib import Path; import time; "
                        "Path('/own/ready').touch(); time.sleep(300)"]}
        pair = Pair(root, {r: image for r in commands}, commands,
                    trusted_container=NAME, trusted_addresses=["203.0.113.7"])
        stop = asyncio.Event()
        task = asyncio.create_task(pair.run(stop))
        await until(lambda: pair.starts == 1 and all((pair.root / r / "ready").exists() for r in commands))
        hosts = (pair.root / "trusted" / "ready").read_text()
        assert "203.0.113.7 zello.io" in hosts, hosts      # pinned file is readable by the container user
        _, trusted_mode = await docker("inspect", "--format", "{{.HostConfig.NetworkMode}}", pair.ids["trusted"])
        _, runtime_mode = await docker("inspect", "--format", "{{.HostConfig.NetworkMode}}", pair.ids["runtime"])
        _, ast_id = await docker("inspect", "--format", "{{.Id}}", NAME)
        assert trusted_mode == "container:" + ast_id and runtime_mode == "none", (trusted_mode, runtime_mode)
        assert oct((pair.root / "hosts").stat().st_mode & 0o777) == "0o600"
        first = dict(pair.ids)
        await docker("kill", first["trusted"])
        await until(lambda: pair.starts == 2 and all((pair.root / r / "ready").exists() for r in commands))
        assert set(first.values()).isdisjoint(pair.ids.values())
        # Recreating the Asterisk container must be noticed (new identity).
        stopper, changed = asyncio.Event(), asyncio.Event()
        watcher = asyncio.create_task(mgr["watch_container"](NAME, stopper, changed, interval=.2))
        await asyncio.sleep(.6)
        assert not stopper.is_set()
        sh("docker", "rm", "-f", NAME)
        assert sh("docker", "run", "-d", "--name", NAME, "--network", "none", IMAGE,
                  PY, "-c", "import time; time.sleep(600)").returncode == 0
        await asyncio.wait_for(watcher, 10)
        assert stopper.is_set() and changed.is_set()
        stop.set()
        await asyncio.wait_for(task, 30)
        for cid in list(pair.ids.values()):
            rc, _ = await docker("container", "inspect", cid, check=False)
            assert rc != 0, "peer left behind"
        print("Zello Docker container-namespace lab: join, pinned hosts file, pair replacement, recreate detection, cleanup PASS")
    finally:
        sh("docker", "rm", "-f", NAME)


with tempfile.TemporaryDirectory() as tmp:
    parent = Path(tmp) / "pair"
    parent.mkdir(mode=0o700)
    asyncio.run(main(parent))
