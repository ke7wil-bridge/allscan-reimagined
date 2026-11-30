#!/usr/bin/env python3
"""Network-none container test: actual aiohttp sockets and TLS, no live Zello.

Run only with the accompanying lab launcher. zello.io is mapped to loopback;
the container has no external interfaces or real credentials.
"""
import asyncio
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time

import aiohttp
from aiohttp import web

HERE = Path(__file__).resolve().parent
CHANNEL = "ASR synthetic fixture"


def assert_isolated():
    assert set(os.listdir("/sys/class/net")) == {"lo"}, "network-none required"
    assert socket.getaddrinfo("zello.io", 443, socket.AF_INET)[0][4][0] == "127.0.0.1"


def cert(root, name, host):
    pem, key = root / (name + ".pem"), root / (name + ".key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-nodes", "-days", "1", "-subj", "/CN=" + host,
                    "-addext", "subjectAltName=DNS:" + host,
                    "-keyout", str(key), "-out", str(pem)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return pem, key


def audio(stream):
    return struct.pack("!BII", 1, stream, 0) + b"synthetic-not-real-opus"


async def wait_port(process):
    for _ in range(100):
        assert process.returncode is None, "proxy exited prematurely"
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", 18765)
        except OSError:
            await asyncio.sleep(.05)
        else:
            writer.close()
            await writer.wait_closed()
            return
    raise AssertionError("proxy did not listen")


async def receive(ws, expected):
    message = await ws.receive(timeout=4)
    assert message.type == expected, (message.type, expected)
    return message.data


async def exercise(root, pem, key, trust, mode):
    received = asyncio.Queue()
    accepted = asyncio.Queue()
    redirect_hits = []

    async def fixture(request):
        if mode == "redirect":
            raise web.HTTPFound("wss://zello.io/redirect-target")
        ws = web.WebSocketResponse(autoping=False)
        await ws.prepare(request)
        await accepted.put((ws, request.transport))
        try:
            async for msg in ws:
                await received.put(msg)
        finally:
            await ws.close()
        return ws

    async def target(request):
        redirect_hits.append(True)
        raise web.HTTPBadRequest()

    app = web.Application()
    app.router.add_get("/ws", fixture)
    app.router.add_get("/redirect-target", target)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem, key)
    site = web.TCPSite(runner, "127.0.0.1", 443, ssl_context=context)
    await site.start()
    policy = root / "policy"
    policy.mkdir(exist_ok=True)
    (policy / "global-bans.list").write_text("# fixture\n")
    kicks = policy / "asr-zello-kicks.json"
    kicks.unlink(missing_ok=True)
    diag = root / "diag"
    diag.mkdir(mode=0o700, exist_ok=True)
    (diag / "proxy-diagnostic.json").unlink(missing_ok=True)
    env = dict(os.environ, SSL_CERT_FILE=str(trust))
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(HERE / "asr-zello-channel-proxy.py"),
        "--channel", CHANNEL, "--policy-dir", str(policy),
        "--diagnostics-dir", str(diag), "--isolated-loopback",
        env=env, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        await wait_port(process)
        async with aiohttp.ClientSession() as client:
            async with client.ws_connect("ws://127.0.0.1:18765/ws",
                                         autoping=False) as local:
                if mode != "pass":
                    msg = await local.receive(timeout=4)
                    assert msg.type in (aiohttp.WSMsgType.CLOSE,
                                        aiohttp.WSMsgType.CLOSED)
                    assert accepted.empty() and not redirect_hits
                    print(mode + ": rejected", flush=True)
                    return
                remote, transport = await asyncio.wait_for(accepted.get(), 4)
                # The second client must not share the first client's session.
                try:
                    await client.ws_connect("ws://127.0.0.1:18765/ws")
                except aiohttp.WSServerHandshakeError as exc:
                    assert exc.status == 403
                else:
                    raise AssertionError("concurrent session accepted")
                await local.send_json({"command": "logon", "seq": 1,
                                       "channels": [CHANNEL], "password": "fixture-only"})
                message = await asyncio.wait_for(received.get(), 4)
                assert message.json()["password"] == "fixture-only"
                await remote.send_json({"seq": 1, "success": True})
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT))["success"]
                await remote.send_json({"command": "on_channel_status", "channel": CHANNEL,
                                        "status": "online"})
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT))["status"] == "online"
                await remote.ping(b"fixture")
                pong = await asyncio.wait_for(received.get(), 4)
                assert pong.type == aiohttp.WSMsgType.PONG and pong.data == b"fixture"
                await remote.send_json({"command": "on_stream_start", "channel": CHANNEL,
                                        "stream_id": 7, "from": "TEST 7", "type": "audio",
                                        "codec": "opus"})
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT))["from"] == "TEST 7"
                await remote.send_bytes(audio(7))
                assert await receive(local, aiohttp.WSMsgType.BINARY) == audio(7)
                await local.send_json({"command": "start_stream", "channel": CHANNEL, "seq": 2})
                assert (await asyncio.wait_for(received.get(), 4)).json()["command"] == "start_stream"
                await remote.send_json({"seq": 2, "success": True, "stream_id": 9})
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT))["stream_id"] == 9
                await local.send_bytes(audio(9))
                assert (await asyncio.wait_for(received.get(), 4)).data == audio(9)
                await local.send_json({"command": "stop_stream", "channel": CHANNEL,
                                       "seq": 3, "stream_id": 9})
                assert (await asyncio.wait_for(received.get(), 4)).json()["stream_id"] == 9
                # Timer-driven EOT, without sending another incoming voice packet.
                kicks.write_text(json.dumps({"schema": 1, "sessions": {
                    "TEST 7": {"createdAt": int(time.time()), "actor": "fixture"}}}))
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT)) == {
                    "command": "on_stream_stop", "stream_id": 7}
                await remote.send_bytes(audio(7))
                try:
                    await local.receive(timeout=.4)
                except asyncio.TimeoutError:
                    pass
                else:
                    raise AssertionError("suppressed audio leaked")
                await remote.send_json({"command": "on_channel_status", "channel": CHANNEL,
                                        "status": "offline"})
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT))["status"] == "offline"
                await receive(local, aiohttp.WSMsgType.CLOSE)
                for _ in range(40):
                    if not json.loads((diag / "proxy-diagnostic.json").read_text())["channelReady"]:
                        break
                    await asyncio.sleep(.05)
                else:
                    raise AssertionError("stale diagnostic health")
                assert "fixture-only" not in (diag / "proxy-diagnostic.json").read_text()
                print("real WebSocket relay, TLS, duplex frames, timer Kick, isolation and disconnect: PASS", flush=True)
            # Reconnect through the same service, with no old channel/session state.
            for _ in range(40):
                try:
                    local = await client.ws_connect("ws://127.0.0.1:18765/ws",
                                                    autoping=False)
                    break
                except aiohttp.WSServerHandshakeError as exc:
                    assert exc.status == 403
                    await asyncio.sleep(.05)
            else:
                raise AssertionError("proxy did not accept a fresh session")
            try:
                remote, transport = await asyncio.wait_for(accepted.get(), 4)
                await local.send_json({"command": "logon", "seq": 4,
                                       "channels": [CHANNEL]})
                assert (await asyncio.wait_for(received.get(), 4)).json()["seq"] == 4
                await remote.send_json({"seq": 4, "success": True})
                assert json.loads(await receive(local, aiohttp.WSMsgType.TEXT))["success"]
                await remote.send_json({"command": "on_channel_status", "channel": CHANNEL,
                                        "status": "online"})
                await receive(local, aiohttp.WSMsgType.TEXT)
                await remote.send_bytes(audio(7))
                try:
                    await local.receive(timeout=.4)
                except asyncio.TimeoutError:
                    pass
                else:
                    raise AssertionError("previous session stream leaked")
                transport.abort()
                await receive(local, aiohttp.WSMsgType.CLOSE)
                print("fresh reconnect, stale-stream rejection and abrupt upstream loss: PASS", flush=True)
            finally:
                await local.close()
    finally:
        if process.returncode is None:
            process.terminate()
            await asyncio.wait_for(process.wait(), 5)
        await runner.cleanup()


async def main():
    assert_isolated()
    print("aiohttp", aiohttp.__version__, "network: loopback only", flush=True)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        good, good_key = cert(root, "good", "zello.io")
        wrong, wrong_key = cert(root, "wrong", "wrong.invalid")
        await exercise(root, good, good_key, good, "pass")
        await exercise(root, good, good_key, wrong, "untrusted")
        await exercise(root, wrong, wrong_key, wrong, "wrong-host")
        await exercise(root, good, good_key, good, "redirect")
    print("ASR Zello isolated actual transport lab: PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
