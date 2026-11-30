#!/usr/bin/env python3
"""Unchanged external runtime + independent ASR relay/PCM adapter lab.

Requires an administrator-supplied, locally built external image. No download
or build of third-party code in ASR. Run in --network none, with zello.io
mapped to loopback. All key material, audio and endpoint data are synthetic.
"""
import asyncio
import base64
import ctypes as c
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
transport = runpy.run_path(str(HERE / "asr-zello-channel-transport-lab.py"))
usrp = runpy.run_path(str(HERE / "asr-zello-usrp-adapter.py"))
CHANNEL = transport["CHANNEL"]
ns = runpy.run_path(str(HERE / "asr-zello-namespace-transport.py"))
Stage = runpy.run_path(str(HERE / "asr-zello-dashboard-stage.py"))["Stage"]
EXECUTABLE = "/opt/asl-zello-bridge/venv/bin/asl-zello-bridge"


class Opus:
    """Independent fixture using libopus's public C interface."""
    def __init__(self):
        self.lib = c.CDLL("libopus.so.0")
        i, p, h, b = c.c_int, c.c_void_p, c.POINTER(c.c_int16), c.POINTER(c.c_ubyte)
        for name, args, result in (
            ("opus_encoder_create", [i, i, i, c.POINTER(i)], p),
            ("opus_decoder_create", [i, i, c.POINTER(i)], p),
            ("opus_encode", [p, h, i, b, i], i),
            ("opus_decode", [p, b, i, h, i, i], i),
            ("opus_encoder_destroy", [p], None),
            ("opus_decoder_destroy", [p], None),
        ):
            fn = getattr(self.lib, name)
            fn.argtypes, fn.restype = args, result
        err = i()
        self.encoder = self.lib.opus_encoder_create(8000, 1, 2048, c.byref(err))
        assert self.encoder and err.value == 0
        self.decoder = self.lib.opus_decoder_create(8000, 1, c.byref(err))
        assert self.decoder and err.value == 0

    def encode(self, pcm):
        src = (c.c_int16 * 160).from_buffer_copy(pcm)
        buf = (c.c_ubyte * 1275)()
        n = self.lib.opus_encode(self.encoder, src, 160, buf, len(buf))
        assert n > 0
        return bytes(buf[:n])

    def decode(self, frame):
        src = (c.c_ubyte * len(frame)).from_buffer_copy(frame)
        pcm = (c.c_int16 * 480)()
        n = self.lib.opus_decode(self.decoder, src, len(src), pcm, 480, 0)
        assert n > 0
        return tuple(pcm[:n])

    def close(self):
        self.lib.opus_encoder_destroy(self.encoder)
        self.lib.opus_decoder_destroy(self.decoder)


async def main(split=False, container_loss=False):
    transport["assert_isolated"]()
    opus = Opus()
    pcm = struct.pack("<160h", *[round(5000*math.sin(2*math.pi*440*i/8000))
                                  for i in range(160)])
    ready, incoming = asyncio.Event(), asyncio.Queue()
    outgoing = []
    sockets, procs = [], []
    loop = asyncio.get_running_loop()
    relay = None
    pump_task = None
    runner = None
    boundary = None
    if split:
        assert not Path("/var/run/docker.sock").exists()
        Path("/own/namespace").write_text(os.readlink("/proc/self/ns/net"))
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        pem, key = transport["cert"](root, "fixture", "zello.io")
        policy, diag = root / "policy", root / "diag"
        policy.mkdir()
        diag.mkdir(mode=0o700)
        (policy / "global-bans.list").write_text("# fixture\n")
        health = diag / "proxy-diagnostic.json"
        staged = Path("/persist") if split and Path("/persist").is_dir() else root / "stage"
        staged.mkdir(mode=0o700, exist_ok=True)
        published = root / 'dashboard'
        published.mkdir(mode=0o750)
        published.chmod(0o2750)
        stage = Stage(staged, publish_directory=published)
        if "--expect-history" in sys.argv:
            assert any(e["name"] == "FIXTURE" for e in stage.events)
            assert not stage.active and not stage.was_relay
            print("new container generation restored completed history only: PASS", flush=True)
        seen = {"inbound": False, "outbound": False, "talker": False, "relay": False}

        def is_ready():
            try:
                state = json.loads(health.read_text())
                return (state.get("channelReady") is True
                        and 0 <= time.time() - state["sampleEpoch"] < .75)
            except (OSError, ValueError, KeyError):
                return False

        async def fixture(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            try:
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        data = msg.json()
                        if data["command"] == "logon":
                            assert data["channels"] == [CHANNEL]
                            assert data["username"] == "fixture-user"
                            assert data["password"] == "fixture-only"
                            assert data.get("auth_token")
                            await ws.send_json({"seq": data["seq"], "success": True})
                            await ws.send_json({"command": "on_channel_status",
                                                "channel": CHANNEL, "status": "online"})
                            await incoming.put(ws)
                            ready.set()
                        elif data["command"] == "start_stream":
                            await ws.send_json({"seq": data["seq"], "success": True,
                                                "stream_id": 81})
                        elif data["command"] == "stop_stream":
                            outgoing.append("EOT")
                    elif msg.type == aiohttp.WSMsgType.BINARY:
                        assert len(msg.data) > 9 and msg.data[0] == 1
                        outgoing.append(opus.decode(msg.data[9:]))
            finally:
                await ws.close()
            return ws

        app = web.Application()
        app.router.add_get("/ws", fixture)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(pem, key)
        await web.TCPSite(runner, "127.0.0.1", 443, ssl_context=tls).start()

        async def launch(*args, env=None):
            proc = await asyncio.create_subprocess_exec(
                *args, env=env, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
            procs.append(proc)
            return proc

        try:
            proxy = await launch(sys.executable,
                str(HERE / "asr-zello-channel-proxy.py"), "--channel", CHANNEL,
                "--policy-dir", str(policy), "--diagnostics-dir", str(diag),
                "--isolated-loopback", env=dict(os.environ, SSL_CERT_FILE=str(pem)))
            await transport["wait_port"](proxy)
            asl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sockets.append(asl)
            asl.bind(("127.0.0.1", 32001))
            asl.setblocking(False)
            a = usrp["connected_socket"](("127.0.0.1", 34001), asl.getsockname())
            sockets.append(a)
            if split:
                z = ns["bind_datagram"]("/own/media.sock")
                sockets.append(z)
                os.chmod("/own/media.sock", 0o660)
                boundary = await ns["unix_to_loopback"]("/own/control.sock", 18765)
                for _ in range(400):
                    if Path("/peer/media.sock").exists() and Path("/peer/namespace").exists():
                        break
                    await asyncio.sleep(.025)
                else:
                    raise AssertionError("runtime namespace did not start")
                assert Path("/peer/namespace").read_text() != Path("/own/namespace").read_text()
                ns["connect_datagram"](z, "/peer/media.sock")
            else:
                z = usrp["connected_socket"](("127.0.0.1", 34002), ("127.0.0.1", 34003))
                sockets.append(z)
            relay = usrp["Relay"](a, z, is_ready, inbound_db=2.5, outbound_db=-1.5)

            async def pump():
                next_publish = 0.0
                while True:
                    relay.pump()
                    if time.monotonic() >= next_publish:
                        try:
                            state = json.loads(health.read_text())
                        except (OSError, ValueError):
                            state = {}
                        levels = relay.meter()
                        stage.update(state, levels, relay.inbound.keyed, relay.outbound.keyed)
                        for direction in ("inbound", "outbound"):
                            seen[direction] |= levels[direction+"AudioRms"] > 100
                        seen["talker"] |= stage.active == "FIXTURE"
                        seen["relay"] |= stage.was_relay
                        next_publish = time.monotonic() + .05
                    await asyncio.sleep(.005)

            pump_task = asyncio.create_task(pump())
            bridge = None
            if not split:
                bridge = await launch(EXECUTABLE, env=dict(os.environ,
                    USRP_BIND="127.0.0.1", USRP_HOST="127.0.0.1",
                    USRP_RXPORT="34003", USRP_TXPORT="34002",
                    USRP_GAIN_RX_DB="0", USRP_GAIN_TX_DB="0",
                    ZELLO_WS_ENDPOINT="ws://127.0.0.1:18765/ws",
                    ZELLO_CHANNEL=CHANNEL, ZELLO_USERNAME="fixture-user",
                    ZELLO_PASSWORD="fixture-only", ZELLO_PRIVATE_KEY=str(key),
                    ZELLO_ISSUER="fixture-only", LOG_LEVEL="WARNING"))
            await asyncio.wait_for(ready.wait(), 10)
            remote = await asyncio.wait_for(incoming.get(), 2)
            for _ in range(60):
                if is_ready():
                    break
                await asyncio.sleep(.05)
            else:
                raise AssertionError("no fresh authenticated channel health")
            assert split or bridge.returncode is None
            print("unchanged external runtime startup and authentication: PASS", flush=True)

            async def collect_pcm():
                frames, end = [], False
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    try:
                        packet = await asyncio.wait_for(loop.sock_recv(asl, 2048), .5)
                    except asyncio.TimeoutError:
                        if end:
                            break
                        continue
                    keyed, data = usrp["parse_voice"](packet)
                    if keyed:
                        frames.append(struct.unpack("<160h", data))
                    elif frames:
                        end = True
                        break
                return frames, end

            codec = base64.b64encode(struct.pack("<HBB", 8000, 1, 20)).decode()
            receive = asyncio.create_task(collect_pcm())
            await remote.send_json({"command": "on_stream_start", "channel": CHANNEL,
                "stream_id": 42, "from": "FIXTURE", "type": "audio", "codec": "opus",
                "codec_header": codec, "packet_duration": 20})
            for packet in range(45):
                await remote.send_bytes(struct.pack("!BII", 1, 42, packet) + opus.encode(pcm))
                await asyncio.sleep(.02)
            await remote.send_json({"command": "on_stream_stop", "stream_id": 42})
            frames, end = await receive
            assert len(frames) >= 25 and end, (len(frames), end)
            assert max(abs(n) for frame in frames for n in frame) > 1000
            assert seen["inbound"] and seen["talker"]
            print(f"fixture Opus -> unchanged runtime -> USRP PCM: PASS ({len(frames)} frames, EOT)", flush=True)

            await asyncio.sleep(.3)
            for seq in range(1, 61):
                await loop.sock_sendto(asl, usrp["make_voice"](seq, pcm), a.getsockname())
                await asyncio.sleep(.02)
            await loop.sock_sendto(asl, usrp["make_voice"](61), a.getsockname())
            for _ in range(60):
                if "EOT" in outgoing:
                    break
                await asyncio.sleep(.05)
            samples = [x for frame in outgoing if isinstance(frame, tuple) for x in frame]
            assert len(samples) >= 25*160 and "EOT" in outgoing, len(samples)
            assert max(map(abs, samples)) > 500
            assert seen["outbound"] and seen["relay"]
            print(f"USRP PCM -> unchanged runtime -> fixture Opus: PASS ({len(samples)//160} frames, EOT)", flush=True)
            assert not pump_task.done()

            # Exercise a real decoder/USRP stream while applying a Kick.
            # Keep injecting the same sender's valid Opus after the policy
            # changes; a new keyed frame after EOT must never escape.
            await remote.send_json({"command": "on_stream_start", "channel": CHANNEL,
                "stream_id": 43, "from": "KICK FIXTURE", "type": "audio", "codec": "opus",
                "codec_header": codec, "packet_duration": 20})
            async def stream():
                for packet in range(100):
                    await remote.send_bytes(struct.pack("!BII", 1, 43, packet) + opus.encode(pcm))
                    await asyncio.sleep(.02)
                await remote.send_json({"command": "on_stream_stop", "stream_id": 43})
            sender = asyncio.create_task(stream())
            try:
                first = await asyncio.wait_for(loop.sock_recv(asl, 2048), 3)
                assert usrp["parse_voice"](first)[0]
                await asyncio.sleep(.1)
                kick_time = time.monotonic()
                kick = policy / "asr-zello-kicks.json"
                staging = policy / ".fixture-kick"
                staging.write_text(json.dumps({"schema": 1, "sessions": {
                    "KICK FIXTURE": {"createdAt": int(time.time()), "actor": "fixture"}}}))
                staging.replace(kick)
                eot_at = None
                while not sender.done():
                    try:
                        packet = await asyncio.wait_for(loop.sock_recv(asl, 2048), .15)
                    except asyncio.TimeoutError:
                        continue
                    keyed, _ = usrp["parse_voice"](packet)
                    if not keyed and eot_at is None:
                        eot_at = time.monotonic()
                    elif keyed and eot_at is not None:
                        raise AssertionError("kicked sender re-keyed USRP")
                await sender
                assert eot_at is not None
                elapsed = eot_at - kick_time
                assert elapsed <= .85, elapsed
                print(f"actual runtime Kick -> USRP EOT: PASS ({elapsed:.3f}s; no re-key)", flush=True)
                await asyncio.sleep(.3)
                talkers = json.loads((staged / "zello-talkers.json").read_text())
                assert not talkers["active"]
                assert any(row["name"] == "FIXTURE" for row in talkers["tx_events"])
                assert any(row["name"] == "FIXTURE" for row in talkers["recent_users"])
                assert not json.loads((staged / "zello-relay.json").read_text())["active"]
                # Reopen the composer against the same private directory;
                # completed activity must persist, with no retained live TX.
                restored = Stage(staged, publish_directory=published)
                history = json.loads((staged / "zello-talkers.json").read_text())
                assert history["tx_events"] == talkers["tx_events"]
                published_state = json.loads((published / "external-dashboard.json").read_text())
                assert published_state["talkers"] == history
                assert not published_state["status"]["channelReady"]
                assert not published_state["relay"]["active"]
                assert (published / "external-dashboard.json").stat().st_mode & 0o777 == 0o640
                assert not history["active"] and not restored.was_relay
                assert not json.loads((staged / "status.json").read_text())["channelReady"]
                stage = restored
                print("staged dashboard: PCM, talker history, relay, idle after Kick and history restart: PASS", flush=True)
            finally:
                if not sender.done():
                    sender.cancel()
                    await asyncio.gather(sender, return_exceptions=True)
            if split:
                # Kill the actual external process; the peer restarts it in
                # place. Require fresh authenticated session, no retained PTT.
                prior = json.loads(health.read_text())["session"]
                await remote.send_json({"command": "on_stream_start", "channel": CHANNEL,
                    "stream_id": 45, "from": "INTERRUPTED", "type": "audio", "codec": "opus",
                    "codec_header": codec, "packet_duration": 20})
                for packet in range(10):
                    await remote.send_bytes(struct.pack("!BII", 1, 45, packet) + opus.encode(pcm))
                    await asyncio.sleep(.02)
                assert usrp["parse_voice"](await asyncio.wait_for(loop.sock_recv(asl, 2048), 3))[0]
                assert relay.inbound.keyed
                crash_start = time.monotonic()
                Path("/own/container-loss" if container_loss else "/own/restart").touch()
                while True:
                    frame = await asyncio.wait_for(loop.sock_recv(asl, 2048), 2)
                    if not usrp["parse_voice"](frame)[0]:
                        break
                    assert time.monotonic() - crash_start < 2
                assert time.monotonic() - crash_start < 1.5
                print("active-stream crash: ASL-side watchdog EOT PASS", flush=True)
                for _ in range(200):
                    try:
                        state = json.loads(health.read_text())
                    except (OSError, ValueError):
                        state = {}
                    if not state.get("channelReady"):
                        break
                    await asyncio.sleep(.025)
                else:
                    raise AssertionError("old channel readiness retained")
                if container_loss:
                    # The host harness kills the entire runtime container.
                    # Verify the surviving trusted side cannot remain active.
                    await asyncio.sleep(.3)
                    assert not relay.inbound.keyed and not relay.outbound.keyed
                    assert not json.loads((published / "external-dashboard.json").read_text())["status"]["channelReady"]
                    Path("/own/loss-verified").touch()
                    print("whole runtime container loss: EOT and dashboard invalidation PASS", flush=True)
                    return
                remote = await asyncio.wait_for(incoming.get(), 15)
                for _ in range(200):
                    state = json.loads(health.read_text())
                    if is_ready() and state["session"] != prior:
                        break
                    await asyncio.sleep(.025)
                else:
                    raise AssertionError("fresh authenticated session missing")
                assert Path("/peer/restarted").exists()
                assert not relay.inbound.keyed and not relay.outbound.keyed
                receive = asyncio.create_task(collect_pcm())
                await remote.send_json({"command": "on_stream_start", "channel": CHANNEL,
                    "stream_id": 44, "from": "RECOVERED", "type": "audio", "codec": "opus",
                    "codec_header": codec, "packet_duration": 20})
                for packet in range(35):
                    await remote.send_bytes(struct.pack("!BII", 1, 44, packet) + opus.encode(pcm))
                    await asyncio.sleep(.02)
                await remote.send_json({"command": "on_stream_stop", "stream_id": 44})
                frames, end = await receive
                assert len(frames) >= 20 and end
                Path("/own/done").touch()
                print("separate namespace: actual external process crash/restart, fresh auth and recovered PCM PASS", flush=True)
        finally:
            if boundary:
                boundary.close()
                await boundary.wait_closed()
            if pump_task:
                pump_task.cancel()
                await asyncio.gather(pump_task, return_exceptions=True)
            if relay:
                relay.close()
            for proc in reversed(procs):
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 5)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
            for sock in sockets:
                sock.close()
            if runner:
                await runner.cleanup()
            opus.close()
    print("ASR external-runtime isolated synthetic audio lab: PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(main(split="--split" in sys.argv[1:], container_loss="--container-loss" in sys.argv[1:]))
