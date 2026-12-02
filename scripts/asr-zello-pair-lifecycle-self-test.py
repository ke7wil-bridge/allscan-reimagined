#!/usr/bin/env python3
"""Real local subprocesses verify pair replacement and explicit stop."""
import asyncio
from pathlib import Path
import runpy
import sys
import tempfile

m = runpy.run_path(str(Path(__file__).with_name("asr-zello-pair-lifecycle.py")))


async def main(root):
    children, generations = [], []
    stop = asyncio.Event()

    async def launch(role, generation):
        if role == "trusted":
            assert all(p.returncode is not None for p in children)
            generations.append(generation)
            assert not list((generation / "trusted").iterdir())
            assert not list((generation / "runtime").iterdir())
        child = await asyncio.create_subprocess_exec(sys.executable, "-c",
            "import time; time.sleep(30)")
        children.append(child)
        return child

    task = asyncio.create_task(m["run_pair"](root, launch, stop, delay=.03))
    for _ in range(300):
        if len(children) == 2:
            break
        await asyncio.sleep(.01)
    assert len(children) == 2
    (generations[0] / "runtime" / "stale").touch()
    children[1].kill()
    for _ in range(300):
        if len(children) == 4:
            break
        await asyncio.sleep(.01)
    assert len(children) == 4 and generations[0] != generations[1]
    assert all(p.returncode is not None for p in children[:2])
    stop.set()
    assert await asyncio.wait_for(task, 3) == 2
    assert all(p.returncode is not None for p in children)
    assert len(generations) == 2

    # Partial launch must still reap the first peer.
    child = None
    async def partial(role, generation):
        nonlocal child
        if role == "runtime":
            raise OSError("fixture launch failure")
        child = await asyncio.create_subprocess_exec(sys.executable, "-c",
                                                     "import time; time.sleep(30)")
        return child
    try:
        await m["run_pair"](root, partial, asyncio.Event())
    except OSError:
        assert child is not None and child.returncode is not None
    else:
        raise AssertionError("partial launch failure suppressed")

    async def crash(role, generation):
        return await asyncio.create_subprocess_exec(sys.executable, "-c",
                                                     "raise SystemExit(3)")
    try:
        await m["run_pair"](root, crash, asyncio.Event(), max_generations=2, delay=.01)
    except RuntimeError as exc:
        assert "limit" in str(exc)
    else:
        raise AssertionError("unbounded recovery")
    print("Zello paired lifecycle: fresh generations, both peers reaped, stop and limit PASS")


with tempfile.TemporaryDirectory() as root:
    asyncio.run(main(Path(root)))
