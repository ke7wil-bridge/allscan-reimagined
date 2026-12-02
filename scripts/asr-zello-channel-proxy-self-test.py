#!/usr/bin/env python3
"""Exercise relay concurrency and actual ASR policy format with local fixtures."""
import asyncio
import json
from pathlib import Path
import runpy
import ssl
import struct
import tempfile
import stat
import subprocess

m = runpy.run_path(str(Path(__file__).with_name("asr-zello-channel-proxy.py")))
Policy, relay, tls = m["Policy"], m["relay_session"], m["upstream_context"]

ctx = tls("wss://zello.io/ws")
assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
for endpoint in ("ws://zello.io/ws", "wss://example.org/ws",
                 "wss://user:pass@zello.io/ws", "wss://zello.io/ws?q=x",
                 "wss://zello.io:444/ws"):
    try:
        tls(endpoint)
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe endpoint accepted")

def tls_handshake(root):
    """Run real TLS handshakes over memory BIOs, using a throwaway local CA."""
    cert, key = root / "fixture-cert.pem", root / "fixture-key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-nodes", "-days", "1", "-subj", "/CN=zello.io",
                    "-addext", "subjectAltName=DNS:zello.io",
                    "-keyout", str(key), "-out", str(cert)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert, key)

    def handshake(client_ctx, hostname):
        ci, co, si, so = [ssl.MemoryBIO() for _ in range(4)]
        client = client_ctx.wrap_bio(ci, co, server_hostname=hostname)
        server = server_ctx.wrap_bio(si, so, server_side=True)
        cdone = sdone = False
        for _ in range(100):
            for obj, complete in ((client, cdone), (server, sdone)):
                if complete:
                    continue
                try:
                    obj.do_handshake()
                    if obj is client:
                        cdone = True
                    else:
                        sdone = True
                except ssl.SSLWantReadError:
                    pass
            si.write(co.read())
            ci.write(so.read())
            if cdone and sdone:
                return
        raise AssertionError("TLS handshake did not finish")

    trusted = tls("wss://zello.io/ws")
    trusted.load_verify_locations(cafile=str(cert))
    handshake(trusted, "zello.io")
    for context, hostname in ((tls("wss://zello.io/ws"), "zello.io"),
                              (trusted, "wrong.example")):
        try:
            handshake(context, hostname)
        except ssl.SSLCertVerificationError:
            pass
        else:
            raise AssertionError("untrusted or wrong-host certificate accepted")


class Peer:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.closed = False

    async def receive(self):
        return await self.incoming.get()

    async def send(self, kind, payload):
        await self.outgoing.put((kind, payload))

    async def close(self):
        self.closed = True

    def text(self, **message):
        self.incoming.put_nowait(("text", json.dumps(message)))

    def audio(self, sid):
        packet = struct.pack("!BII", 1, sid, 0) + b"fixture"
        self.incoming.put_nowait(("binary", packet))
        return packet

    async def next(self):
        kind, payload = await asyncio.wait_for(self.outgoing.get(), 1)
        return kind, json.loads(payload) if kind == "text" else payload

    async def quiet(self):
        try:
            await asyncio.wait_for(self.outgoing.get(), .05)
        except asyncio.TimeoutError:
            return
        raise AssertionError("unexpected forwarded frame")


async def exercise(root):
    now = [1000]
    p = Policy(root, clock=lambda: now[0])
    rules = root / "global-bans.list"
    exact = root / "asr-zello-exact-bans.json"
    kicks = root / "asr-zello-kicks.json"
    rules.write_text("# fixture\nN0*\n")
    exact.write_text(json.dumps({"schema": 1, "rules": {
        "ALICE 1": {"createdAt": 900, "expiresAt": 1010}}}))
    p.refresh()
    assert p.blocked("N0CALL") and p.blocked("alice 1")
    assert not p.blocked("ALICE 12")
    now[0] = 1010
    assert not p.blocked("ALICE 1")
    now[0] = 1000
    local, remote = Peer(), Peer()
    evidence = root / "diagnostics"
    evidence.mkdir(mode=0o700)
    publisher = m["Diagnostics"](evidence)
    reports = []
    def report(data):
        publisher(data)
        reports.append(dict(data))
    ticks = [0.0]
    task = asyncio.create_task(relay(local, remote, "Test", p, tick=.01,
                                    clock=lambda: ticks[0], diagnostic=report))
    local.text(command="logon", seq=1, channels=["Test"], password="synthetic")
    assert (await remote.next())[1]["seq"] == 1
    remote.text(seq=1, success=True)
    assert (await local.next())[1]["success"]
    for status, expected in [
        ({"channel":"Other","status":"online"}, "channel_status_mismatch"),
        ({"channel":"Test","status":"offline","error_type":"configuration","error":"synthetic-private"}, "channel_configuration_rejected"),
        ({"channel":"Test","status":"offline","error":"synthetic-private"}, "channel_error"),
        ({"channel":"Test","status":"offline","error":"invalid password"}, "channel_invalid_password"),
        ({"channel":"Test","status":"offline","error":"not authorized"}, "channel_not_authorized"),
        ({"channel":"Test","status":"offline","error":"channel not found"}, "channel_not_found"),
        ({"channel":"Test","status":"offline","error":"channel is not ready"}, "channel_not_ready"),
        ({"channel":"Test","status":"offline","error":"internal server error"}, "channel_server_error"),
        ({"channel":"Test","status":"offline","error":"server closed connection"}, "channel_server_closed"),
        ({"channel":"Test","status":"offline","error":"kicked"}, "channel_kicked"),
        ({"channel":"Test","status":"offline"}, "channel_offline"),
        ({"channel":"Test","status":"unexpected"}, "channel_status_invalid"),
    ]:
        remote.text(command="on_channel_status", **status)
        assert (await local.next())[1]["status"] == status["status"]
        assert reports[-1]["phase"] == expected
        assert not reports[-1]["channelReady"]
        assert "synthetic-private" not in json.dumps(reports)
    remote.text(command="on_channel_status", channel="Test", status="online")
    assert (await local.next())[1]["status"] == "online"
    remote.incoming.put_nowait(("ping", b"probe"))
    assert await remote.next() == ("pong", b"probe")
    remote.text(command="on_stream_start", stream_id=1, channel="Test",
                type="audio", codec="opus", **{"from": "ALICE 1"})
    remote.audio(1)
    await local.quiet()
    remote.text(command="on_stream_start", stream_id=2, channel="Test",
                type="audio", codec="opus", **{"from": "ALICE 12"})
    assert (await local.next())[1]["stream_id"] == 2
    packet = remote.audio(2)
    assert await local.next() == ("binary", packet)
    ticks[0] += .25
    await asyncio.sleep(.05)
    assert reports[-1]["channelReady"] and reports[-1]["forwardedStreamSender"] == "ALICE 12"
    assert reports[-1]["phase"] == "ready"
    assert {"awaiting_logon","awaiting_auth_response","awaiting_channel","ready"} <= {r["phase"] for r in reports}
    # Kick an active talker even with no further incoming audio.
    kicks.write_text(json.dumps({"schema": 1, "sessions": {
        "ALICE 12": {"createdAt": 1000, "actor": "fixture"}}}))
    assert await local.next() == ("text", {"command": "on_stream_stop", "stream_id": 2})
    remote.audio(2)
    await local.quiet()
    now[0] = 1060
    remote.audio(2)
    await local.quiet()  # suppression remains until a new stream
    remote.text(command="on_stream_stop", stream_id=2)
    remote.text(command="on_stream_start", stream_id=3, channel="Test",
                type="audio", codec="opus", **{"from": "ALICE 12"})
    assert (await local.next())[1]["stream_id"] == 3
    packet = remote.audio(3)
    assert await local.next() == ("binary", packet)
    # Unknown binary stream cannot be forwarded.
    remote.audio(99)
    await local.quiet()
    remote.text(command="on_channel_status", channel="Test", status="offline")
    assert (await local.next())[1]["status"] == "offline"
    await asyncio.wait_for(task, 1)
    assert local.closed and remote.closed
    assert not reports[-1]["channelReady"] and reports[-1]["forwardedStreamSender"] == ""
    evidence_file = evidence / "proxy-diagnostic.json"
    published = json.loads(evidence_file.read_text())
    assert "ready" in published.pop("phaseHistory")
    assert published == reports[-1]
    assert stat.S_IMODE(evidence_file.stat().st_mode) == 0o600
    assert "synthetic" not in evidence_file.read_text()

    # Malformed policy fails closed and terminates instead of passing audio.
    kicks.write_text("invalid JSON")
    p.refresh()
    assert p.blocked("EVERYONE")
    local, remote = Peer(), Peer()
    task = asyncio.create_task(relay(local, remote, "Test", p, tick=.01))
    await asyncio.wait_for(task, 1)
    assert local.closed and remote.closed
    # Policy files remain untouched by the read-only adapter.
    assert kicks.read_text() == "invalid JSON"

    assert m["auth_failure_phase"]({"error":"not authorized"}) == "auth_not_authorized"
    assert m["auth_failure_phase"]({"error":"not enough params"}) == "auth_missing_parameters"
    assert m["auth_failure_phase"]({"error":"internal server error"}) == "auth_server_error"
    assert m["auth_failure_phase"]({"error":"channels limit exceeded"}) == "auth_channel_limit"
    assert m["auth_failure_phase"]({"success":1}) == "auth_unexpected_response"
    assert m["auth_failure_phase"]({"error":{"unexpected":"payload"}}) == "auth_unexpected_response"
    # Rejected authentication remains a fixed diagnostic; no server error
    # body or request fields may leak through the published diagnostic.
    kicks.unlink()
    local, remote = Peer(), Peer()
    reports.clear()
    task = asyncio.create_task(relay(local, remote, "Test", p, tick=.01, diagnostic=report))
    local.text(command="logon", seq=5, channels=["Test"], password="synthetic")
    assert (await remote.next())[1]["seq"] == 5
    remote.text(seq=5, error="synthetic-server-error")
    assert (await local.next())[1]["error"] == "synthetic-server-error"
    local.incoming.put_nowait(("close", None))
    await asyncio.wait_for(task, 1)
    assert reports[-1]["phase"] == "auth_unknown_error"
    assert reports[-1]["endPhase"] == "local_closed_before_ready"
    history = json.loads((evidence / "proxy-diagnostic.json").read_text())["phaseHistory"]
    assert {"auth_unknown_error","local_closed_before_ready","ready","channel_status_mismatch"} <= set(history)
    assert "synthetic" not in json.dumps(history)
    # Remote closure after accepted authentication but before channel status
    # must remain distinguishable from an authentication rejection.
    local, remote = Peer(), Peer()
    reports.clear()
    task = asyncio.create_task(relay(local, remote, "Test", p, tick=.01, diagnostic=report))
    local.text(command="logon", seq=6, channels=["Test"])
    assert (await remote.next())[1]["seq"] == 6
    remote.text(seq=6, success=True)
    assert (await local.next())[1]["success"]
    remote.incoming.put_nowait(("close", None))
    await asyncio.wait_for(task, 1)
    assert reports[-1]["endPhase"] == "upstream_closed_before_ready"
    assert not reports[-1]["channelReady"]
    assert not reports[-1]["channelReady"]
    assert "synthetic" not in json.dumps(reports)

    # Idle upstream remains verified over multiple liveness windows.
    # Local runtime pings are not upstream evidence; mismatched pongs do
    # not satisfy a challenge, and missing replies force a clean reconnect.
    local, remote = Peer(), Peer()
    reports.clear()
    ticks = [0.0]
    task = asyncio.create_task(relay(local, remote, "Test", p, tick=.01,
                                    clock=lambda: ticks[0], diagnostic=report))
    local.text(command="logon", seq=7, channels=["Test"])
    assert (await remote.next())[1]["seq"] == 7
    remote.text(seq=7, success=True)
    assert (await local.next())[1]["success"]
    remote.text(command="on_channel_status", channel="Test", status="online")
    assert (await local.next())[1]["status"] == "online"
    for when in (20, 40, 60, 80, 100, 120):
        ticks[0] = when
        kind, nonce = await remote.next()
        assert kind == "ping" and len(nonce) == 16
        remote.incoming.put_nowait(("pong", nonce))
        await asyncio.sleep(.03)
        assert reports[-1]["channelReady"]
    ticks[0] = 140
    kind, nonce = await remote.next()
    assert kind == "ping"
    remote.incoming.put_nowait(("pong", b"wrong"))
    local.incoming.put_nowait(("ping", b"local"))
    assert await local.next() == ("pong", b"local")
    ticks[0] = 151
    await asyncio.wait_for(task, 1)
    assert reports[-1]["endPhase"] == "upstream_pong_timeout"
    assert not reports[-1]["channelReady"]
    assert local.closed and remote.closed

    # Client cannot switch to an unconfigured channel.
    local, remote = Peer(), Peer()
    task = asyncio.create_task(relay(local, remote, "Test", p, tick=.01))
    local.text(command="logon", seq=1, channels=["Other"])
    await asyncio.wait_for(task, 1)
    assert remote.outgoing.empty() and local.closed and remote.closed


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    tls_handshake(root)
    asyncio.run(exercise(root))
print("ASR Zello TLS handshake, policy and async relay synthetic self-test: PASS")
