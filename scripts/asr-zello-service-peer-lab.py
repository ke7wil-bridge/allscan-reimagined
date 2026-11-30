#!/usr/bin/env python3
"""Synthetic TLS/PCM fixture driving the actual service peer entrypoints."""
import asyncio
import base64
import json
import math
import os
from pathlib import Path
import runpy
import socket
import ssl
import struct
import sys
import tempfile
import time
import aiohttp
from aiohttp import web

HERE = Path(__file__).resolve().parent
lab = runpy.run_path(str(HERE / "asr-zello-external-runtime-lab.py"))
u = lab["usrp"]
CHANNEL = lab["CHANNEL"]


async def main():
    lab["transport"]["assert_isolated"]()
    opus = lab["Opus"]()
    pcm = struct.pack("<160h", *[round(5000*math.sin(2*math.pi*440*i/8000))
                                  for i in range(160)])
    ready = asyncio.Queue()
    outgoing = []
    async def handler(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                obj = msg.json()
                if obj["command"] == "logon":
                    assert obj["username"] == "fixture-user" and obj["password"] == "fixture-only"
                    assert obj["channels"] == [CHANNEL]
                    await ws.send_json({"seq": obj["seq"], "success": True})
                    await ws.send_json({"command":"on_channel_status","channel":CHANNEL,"status":"online"})
                    await ready.put(ws)
                elif obj["command"] == "start_stream":
                    await ws.send_json({"seq": obj["seq"], "success": True, "stream_id": 51})
                elif obj["command"] == "stop_stream":
                    outgoing.append("EOT")
            elif msg.type == aiohttp.WSMsgType.BINARY:
                outgoing.append(opus.decode(msg.data[9:]))
        return ws
    app = web.Application()
    app.router.add_get("/ws", handler)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    asl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    asl.bind(("127.0.0.1", 32001))
    asl.setblocking(False)
    loop = asyncio.get_running_loop()
    proc = None
    with tempfile.TemporaryDirectory() as temp:
        pem, key = lab["transport"]["cert"](Path(temp), "fixture", "zello.io")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(pem, key)
        await web.TCPSite(runner, "127.0.0.1", 443, ssl_context=ctx).start()
        try:
            proc = await asyncio.create_subprocess_exec(sys.executable,
                str(HERE/"asr-zello-service-peer.py"), "trusted",
                env=dict(os.environ, SSL_CERT_FILE=str(pem)))
            ws = await asyncio.wait_for(ready.get(), 15)
            path = Path("/dashboard/external-dashboard.json")
            for _ in range(100):
                if proc.returncode is not None:
                    raise RuntimeError("trusted service exited")
                try:
                    if json.loads(path.read_text())["status"]["channelReady"]:
                        break
                except (OSError, ValueError):
                    pass
                await asyncio.sleep(.025)
            else:
                raise AssertionError("no fresh dashboard health")
            # The service proxy must expose no TCP port.
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", 18765)
            except OSError:
                pass
            else:
                writer.close()
                await writer.wait_closed()
                raise AssertionError("trusted proxy exposed TCP")
            async def receive():
                frames = []
                while True:
                    keyed, samples = u["parse_voice"](await asyncio.wait_for(loop.sock_recv(asl, 2048), 3))
                    if not keyed and frames:
                        return frames
                    if keyed:
                        frames.append(samples)
            rx = asyncio.create_task(receive())
            codec = base64.b64encode(struct.pack("<HBB", 8000, 1, 20)).decode()
            await ws.send_json({"command":"on_stream_start","channel":CHANNEL,"stream_id":41,
                    "from":"FIXTURE","type":"audio","codec":"opus","codec_header":codec,"packet_duration":20})
            for n in range(45):
                await ws.send_bytes(struct.pack("!BII",1,41,n)+opus.encode(pcm))
                await asyncio.sleep(.02)
            await ws.send_json({"command":"on_stream_stop","stream_id":41})
            frames = await rx
            assert len(frames) >= 25
            assert max(abs(x) for frame in frames for x in u["PCM"].unpack(frame)) > 1000
            await asyncio.sleep(.3)
            for n in range(60):
                await loop.sock_sendto(asl,u["make_voice"](n,pcm),("127.0.0.1",34001))
                await asyncio.sleep(.02)
            await loop.sock_sendto(asl,u["make_voice"](60),("127.0.0.1",34001))
            for _ in range(100):
                if "EOT" in outgoing:
                    break
                await asyncio.sleep(.025)
            assert "EOT" in outgoing and sum(isinstance(f,tuple) for f in outgoing) >= 25
            data = json.loads(path.read_text())
            assert any(e["name"] == "FIXTURE" for e in data["talkers"]["tx_events"])
            assert not data["relay"]["active"]
            print("actual service peers: Unix-only TLS proxy, duplex PCM/EOT and published history PASS",flush=True)
            Path("/own/fixture-done").touch()
            proc.terminate()
            assert await asyncio.wait_for(proc.wait(), 8) == 0
            assert not json.loads(path.read_text())["status"]["channelReady"]
            print("trusted service peer SIGTERM: dashboard invalidation PASS",flush=True)
        finally:
            if proc and proc.returncode is None:
                proc.kill()
                await proc.wait()
            await runner.cleanup()
            asl.close()
            opus.close()


if __name__ == "__main__":
    asyncio.run(main())
