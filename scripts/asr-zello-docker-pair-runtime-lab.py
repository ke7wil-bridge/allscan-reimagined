#!/usr/bin/env python3
"""Automatic Docker pair replacement with unchanged codec runtime and fixtures."""
import asyncio
from pathlib import Path
import runpy
import sys
import tempfile

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-docker-pair.py"))
Pair, docker = m["Pair"], m["docker"]


async def wait(predicate, seconds=40):
    async def poll():
        while not predicate():
            await asyncio.sleep(.025)
    await asyncio.wait_for(poll(), seconds)


async def main(root, external):
    _, runtime_image = await docker("image", "inspect", external, "--format", "{{.Id}}")
    _, trusted_image = await docker("image", "inspect", "asr376-trusted-lab:local",
                                    "--format", "{{.Id}}")
    state = root / "history"
    state.mkdir(mode=0o700)
    sockets = root / "generations"
    sockets.mkdir(mode=0o700)
    commands = {
        "trusted": ["/usr/bin/python3", "/lab/asr-zello-external-runtime-lab.py",
                    "--split", "--container-loss"],
        "runtime": ["/opt/asl-zello-bridge/venv/bin/python",
                    "/lab/asr-zello-isolated-runtime-peer.py"]}
    pair = Pair(sockets, {"trusted": trusted_image, "runtime": runtime_image}, commands,
                extra_mounts={"trusted": [(HERE, "/lab", True), (state, "/persist", False)],
                              "runtime": [(HERE, "/lab", True)]},
                fixture_loopback=True, grace=2)
    stop = asyncio.Event()
    task = asyncio.create_task(pair.run(stop))
    try:
        await wait(lambda: pair.starts == 1 and (pair.root / "trusted/container-loss").exists())
        first = dict(pair.ids)
        first_path = pair.root
        commands["trusted"][-1] = "--expect-history"
        await docker("kill", first["runtime"])
        await wait(lambda: (first_path / "trusted/loss-verified").exists(), seconds=5)
        print("actual runtime container loss during TX: watchdog EOT and unavailable dashboard PASS", flush=True)
        await wait(lambda: pair.starts == 2)
        assert pair.root != first_path and not first_path.exists()
        for cid in first.values():
            rc, _ = await docker("inspect", cid, check=False)
            assert rc != 0
        await wait(lambda: (pair.root / "trusted/done").exists())
        stop.set()
        await asyncio.wait_for(task, 30)
        assert pair.starts == 2
        assert {p.name for p in sockets.iterdir()} == {"pair.lock"}
        assert (state / "history.json").is_file()
        print("automatic Docker generation replacement: completed history, fresh login, duplex PCM, Kick and child recovery PASS", flush=True)
    finally:
        stop.set()
        if not task.done():
            await asyncio.wait_for(task, 30)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: asr-zello-docker-pair-runtime-lab.py <existing-local-image>")
    with tempfile.TemporaryDirectory(prefix="asr376-pair-runtime-") as root:
        asyncio.run(main(Path(root), sys.argv[1]))
