#!/usr/bin/env python3
"""Real manager SIGKILL/restart, scoped journal recovery and exclusive lock."""
import asyncio
import json
from pathlib import Path
import runpy
import sys
import tempfile

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-docker-pair.py"))
Pair, docker = m["Pair"], m["docker"]


async def child(root, *, dns_failure=False):
    import signal
    _, image = await docker("image", "inspect", "asr376-relay-lab:local",
                            "--format", "{{.Id}}")
    commands = {role: ["/usr/bin/python3", "-c",
                       "from pathlib import Path; import time; "
                       "Path('/own/ready').touch(); time.sleep(300)"]
                for role in ("trusted", "runtime")}
    async def fail_resolution():
        raise RuntimeError("synthetic DNS outage after reconciliation")
    pair = Pair(root, {role: image for role in commands}, commands,
                prepare=fail_resolution if dns_failure else None)
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    await pair.run(stop)


async def ready(root, previous=None):
    for _ in range(600):
        try:
            data = json.loads((root / "active-generation.json").read_text())
            if data["token"] != previous and all(
                (root / data["directory"] / role / "ready").exists()
                for role in ("trusted", "runtime")):
                return data
        except FileNotFoundError:
            pass
        await asyncio.sleep(.025)
    raise AssertionError("pair startup timeout")


async def main(root):
    async def start(*, dns_failure=False):
        mode = "--dns-failure" if dns_failure else "--child"
        return await asyncio.create_subprocess_exec(sys.executable, __file__, mode, str(root),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    first = await start()
    second = None
    try:
        old = await ready(root)
        # A concurrent launcher must fail without disturbing either peer.
        competitor = await start()
        assert await asyncio.wait_for(competitor.wait(), 5) != 0
        _, ids = await docker("ps", "-aq", "--no-trunc", "--filter",
                              "label=" + m["LABEL"] + "=" + old["token"])
        assert len(ids.splitlines()) == 2
        first.kill()
        await first.wait()
        # The manager's abrupt death did not remove its containers.
        _, retained = await docker("ps", "-aq", "--no-trunc", "--filter",
                                   "label=" + m["LABEL"] + "=" + old["token"])
        assert set(retained.splitlines()) == set(ids.splitlines())
        # A real orphaned pair must be removed even if the next manager
        # cannot resolve its endpoint. The injected DNS failure performs
        # no DNS traffic and no firewall operations.
        outage = await start(dns_failure=True)
        assert await asyncio.wait_for(outage.wait(), 20) != 0
        assert not (root / "active-generation.json").exists()
        assert not (root / old["directory"]).exists()
        for cid in ids.splitlines():
            rc, _ = await docker("inspect", cid, check=False)
            assert rc != 0
        assert {p.name for p in root.iterdir()} == {"pair.lock"}
        print("Docker orphan reconciliation despite synthetic DNS failure: PASS", flush=True)
        second = await start()
        new = await ready(root, old["token"])
        assert new["directory"] != old["directory"]
        assert not (root / old["directory"]).exists()
        for cid in ids.splitlines():
            rc, _ = await docker("inspect", cid, check=False)
            assert rc != 0
        second.terminate()
        assert await asyncio.wait_for(second.wait(), 20) == 0
        assert {p.name for p in root.iterdir()} == {"pair.lock"}
        _, residual = await docker("ps", "-aq", "--filter",
                                   "label=" + m["LABEL"] + "=" + new["token"])
        assert not residual
        # Malformed or linked journal must not be interpreted as authority
        # to delete containers or paths.
        journal = root / "active-generation.json"
        journal.write_text(json.dumps({"schema": 1, "token": new["token"],
                                       "directory": "../unrelated"}))
        journal.chmod(0o600)
        invalid = await start()
        assert await asyncio.wait_for(invalid.wait(), 5) != 0
        assert journal.is_file()
        journal.unlink()
        target = root / "untouched"
        target.write_text("unrelated")
        journal.symlink_to(target)
        invalid = await start()
        assert await asyncio.wait_for(invalid.wait(), 5) != 0
        assert journal.is_symlink() and target.read_text() == "unrelated"
        journal.unlink()
        print("Docker manager SIGKILL, journal-scoped reconciliation, exclusive lock, invalid journal refusal and graceful stop: PASS")
    finally:
        for proc in (first, second):
            if proc and proc.returncode is None:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 20)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("--child", "--dns-failure"):
        asyncio.run(child(Path(sys.argv[2]), dns_failure=sys.argv[1] == "--dns-failure"))
    else:
        with tempfile.TemporaryDirectory(prefix="asr376-reconcile-") as root:
            asyncio.run(main(Path(root)))
