#!/usr/bin/env python3
"""#319: the patched Zello bridge awaits self._stream_out.clear() on stream
stop and on a suppressed (kicked/banned) talker. Upstream AsyncByteStream has
no clear(), so every Zello stream stop raised, dropped the WebSocket, and a
Kick stopped muting after the reconnect. The session patch must add clear()."""
from __future__ import annotations

import asyncio
import importlib.util
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("asr_zello_session_patch_stream", ROOT / "scripts/asr-zello-session-patch.py")
session_patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(session_patch)


def check(condition, message):
    if not condition:
        raise SystemExit(f"FAIL: {message}")


# Same layout as upstream asl_zello_bridge/stream.py (write/read on a BytesIO).
UPSTREAM_STREAM = '''import asyncio
import io


class AsyncByteStream:
    def __init__(self):
        self._buffer = io.BytesIO()
        self._data_available = asyncio.Event()
        self._lock = asyncio.Lock()

    async def write(self, data: bytes):
        async with self._lock:
            self._buffer.write(data)
            self._data_available.set()

    async def read(self, n: int = -1) -> bytes:
        while True:
            async with self._lock:
                self._buffer.seek(0)
                data = self._buffer.read(n)
                remaining_data = self._buffer.read()
                self._buffer = io.BytesIO()
                if len(remaining_data) > 0:
                    self._buffer.write(remaining_data)
                else:
                    self._data_available.clear()
                if data:
                    return data
            await self._data_available.wait()
'''

# Kick/exact-ban helpers already present, so patch_text() leaves it unchanged.
PATCHED_ZELLO = '''ZELLO_KICK_HOLD_SECONDS = 60
def _ke7wil_zello_is_kicked(user):
    return False
def _ke7wil_zello_is_exact_banned(user):
    return False
async def on_stream_stop(self):
    await self._stream_out.clear()
'''

patched = session_patch.patch_stream_text(UPSTREAM_STREAM)
check("    async def clear(self):" in patched, "clear() was not added")
check(session_patch.patch_stream_text(patched) == patched, "stream patch is not idempotent")
try:
    session_patch.patch_stream_text("class Other:\n    pass\n")
    check(False, "unknown stream layout was patched blindly")
except RuntimeError:
    pass

namespace: dict = {}
exec(compile(patched, "stream.py", "exec"), namespace)


async def behaviour():
    stream = namespace["AsyncByteStream"]()
    await stream.write(b"stale-audio")
    await stream.clear()
    check(stream._buffer.getbuffer().nbytes == 0 and not stream._data_available.is_set(),
          "clear() left stale PCM buffered")
    reader = asyncio.create_task(stream.read())
    await asyncio.sleep(0.02)
    await stream.clear()
    await stream.write(b"fresh")
    check(await asyncio.wait_for(reader, 1) == b"fresh", "a waiting reader missed audio written after clear()")

asyncio.run(behaviour())

with tempfile.TemporaryDirectory(prefix="asr-zello-stream-clear-") as raw:
    package = Path(raw)
    (package / "zello.py").write_text(PATCHED_ZELLO, encoding="utf-8")
    (package / "stream.py").write_text(UPSTREAM_STREAM, encoding="utf-8")
    check(session_patch.patch_file(package / "zello.py"), "patch_file did not report the stream.py change")
    check("    async def clear(self):" in (package / "stream.py").read_text(encoding="utf-8"),
          "patch_file did not patch the sibling stream.py")
    check(not session_patch.patch_file(package / "zello.py"), "patch_file is not idempotent")

    # A zello.py that never awaits clear() must leave stream.py untouched.
    (package / "zello.py").write_text(PATCHED_ZELLO.replace("await self._stream_out.clear()", "pass"), encoding="utf-8")
    (package / "stream.py").write_text(UPSTREAM_STREAM, encoding="utf-8")
    session_patch.patch_file(package / "zello.py")
    check((package / "stream.py").read_text(encoding="utf-8") == UPSTREAM_STREAM,
          "stream.py changed although zello.py does not use clear()")

print("Zello stream clear self-test: ok")
