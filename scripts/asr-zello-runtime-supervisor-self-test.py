#!/usr/bin/env python3
"""Real local child exits and explicit stop; no external runtime or radio."""
import asyncio
from pathlib import Path
import runpy
import sys

m = runpy.run_path(str(Path(__file__).with_name("asr-zello-runtime-supervisor.py")))
Supervisor, RestartLimit = m["Supervisor"], m["RestartLimit"]


async def until(predicate):
    for _ in range(400):
        if predicate():
            return
        await asyncio.sleep(.005)
    raise AssertionError("supervisor timeout")


async def main():
    pulses, discards = [], []
    async def launch():
        return await asyncio.create_subprocess_exec(sys.executable, "-c",
                                                     "import time; time.sleep(30)")
    stop = asyncio.Event()
    supervisor = Supervisor(launch, lambda: pulses.append(1), lambda: discards.append(1),
                            initial_delay=.05, max_delay=.1)
    task = asyncio.create_task(supervisor.run(stop))
    await until(lambda: supervisor.starts == 1 and pulses)
    original = supervisor.child
    original.kill()
    await until(lambda: supervisor.starts == 2)
    assert original.returncode is not None and supervisor.child is not original
    recovered = supervisor.child
    assert discards
    stop.set()
    await asyncio.wait_for(task, 3)
    assert recovered.returncode is not None and supervisor.starts == 2
    assert supervisor.child is None

    async def crash():
        return await asyncio.create_subprocess_exec(sys.executable, "-c", "raise SystemExit(2)")
    supervisor = Supervisor(crash, lambda: None, lambda: None,
                            initial_delay=.01, max_delay=.02, max_failures=3)
    try:
        await asyncio.wait_for(supervisor.run(asyncio.Event()), 3)
    except RestartLimit:
        assert supervisor.starts == 3 and supervisor.child is None
    else:
        raise AssertionError("crash loop not bounded")

    async def missing():
        raise FileNotFoundError("fixture")
    supervisor = Supervisor(missing, lambda: None, lambda: None,
                            initial_delay=.01, max_delay=.02, max_failures=2)
    try:
        await asyncio.wait_for(supervisor.run(asyncio.Event()), 3)
    except RestartLimit:
        assert supervisor.starts == 0 and supervisor.child is None
    else:
        raise AssertionError("launch failures not bounded")
    print("Zello supervisor: unexpected exit, bounded retries, manual stop PASS")


if __name__ == "__main__":
    asyncio.run(main())
