#!/usr/bin/env python3
"""Real Docker pair orchestration lab. No host network, no production names."""
import asyncio
from pathlib import Path
import runpy
import tempfile

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-docker-pair.py"))
Pair, docker = m["Pair"], m["docker"]


async def until(condition, timeout=15):
    async def poll():
        while not condition():
            await asyncio.sleep(.025)
    await asyncio.wait_for(poll(), timeout)


async def absent(ids):
    for cid in ids:
        rc, _ = await docker("container", "inspect", cid, check=False)
        assert rc != 0, "old container not removed"


async def main(root):
    _, image = await docker("image", "inspect", "asr376-relay-lab:local",
                            "--format", "{{.Id}}")
    commands = {role: ["/usr/bin/python3", "-c",
                       "from pathlib import Path; import time; "
                       "Path('/own/ready').touch(); time.sleep(300)"]
                for role in ("trusted", "runtime")}
    pair = Pair(root, {role: image for role in commands}, commands)
    stop = asyncio.Event()
    task = asyncio.create_task(pair.run(stop))
    try:
        await until(lambda: pair.starts == 1 and
                    all((pair.root / role / "ready").exists() for role in commands))
        old = dict(pair.ids)
        old_root = pair.root
        old_token = pair.token
        await docker("kill", old["runtime"])
        await until(lambda: pair.starts == 2 and
                    all((pair.root / role / "ready").exists() for role in commands))
        assert pair.root != old_root and pair.token != old_token
        assert set(old.values()).isdisjoint(pair.ids.values())
        await absent(old.values())
        assert not old_root.exists()
        for cid in pair.ids.values():
            _, result = await docker("inspect", "--format",
                "{{.HostConfig.NetworkMode}} {{.HostConfig.ReadonlyRootfs}} {{.Config.User}}", cid)
            assert result.startswith("none true ") and result.split()[-1] != "0:0"
        second = dict(pair.ids)
        await docker("kill", second["trusted"])
        await until(lambda: pair.starts == 3 and
                    all((pair.root / role / "ready").exists() for role in commands))
        await absent(second.values())
        current = dict(pair.ids)
        stop.set()
        await asyncio.wait_for(task, 20)
        await absent(current.values())
        assert pair.starts == 3 and not pair.root.exists()
        print("Docker pair: runtime and trusted container SIGKILL, automatic whole-pair replacement, verified removal and explicit stop PASS", flush=True)
    finally:
        stop.set()
        if not task.done():
            await asyncio.wait_for(task, 30)

    try:
        Pair(root, {role: image for role in commands}, commands, uid=0, gid=0)
    except ValueError:
        pass
    else:
        raise AssertionError("root container identity accepted")
    bad = dict(commands, runtime=["/nonexistent-asr-lab-executable"])
    pair = Pair(root, {role: image for role in commands}, bad)
    try:
        await pair.run(asyncio.Event())
    except m["DockerError"]:
        assert not await pair.list_owned() and not pair.root.exists()
        print("Docker pair: partial startup rollback, no residual containers PASS", flush=True)
    else:
        raise AssertionError("failed start accepted")


with tempfile.TemporaryDirectory(prefix="asr376-docker-pair-") as root:
    asyncio.run(main(Path(root)))
