#!/usr/bin/env python3
"""Experimental ASR-owned WebSocket relay for an unchanged external bridge.

Not enabled by installer. Local listener must be isolated in a private
network namespace shared only with the bridge, never the host network.
Upstream connection always uses verified TLS; no credentials are logged.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import re
import ssl
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "asr_zello_channel_adapter", HERE / "asr-zello-channel-adapter.py")
adapter_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = adapter_module
spec.loader.exec_module(adapter_module)
ChannelAdapter = adapter_module.ChannelAdapter

RULE = re.compile(r"^[A-Z0-9][A-Z0-9_./-]{0,14}\*?$")
EXACT = re.compile(r"^[A-Z0-9 @._#/+:-]{1,48}$")


class Policy:
    """Read existing ASR policies only; never rewrite or clear shared files."""
    def __init__(self, directory: Path, clock=time.time):
        self.directory, self.clock = directory, clock
        self.rules = ()
        self.aliases = {}
        self.exact = {}
        self.kicks = {}
        self.valid = False

    def read(self, name, optional=False):
        try:
            with (self.directory / name).open("rb") as handle:
                data = handle.read(1024 * 1024 + 1)
        except FileNotFoundError:
            if optional:
                return None
            raise
        if len(data) > 1024 * 1024:
            raise ValueError("policy size")
        return data.decode("utf-8")

    def records(self, file, key):
        raw = self.read(file, optional=True)
        if raw is None:
            return {}
        obj = json.loads(raw)
        if (not isinstance(obj, dict) or obj.get("schema") != 1
                or not isinstance(obj.get(key), dict)):
            raise ValueError("policy schema")
        result = obj[key]
        for name, record in result.items():
            if (not EXACT.fullmatch(name) or name != name.strip()
                    or not isinstance(record, dict)
                    or type(record.get("createdAt")) is not int
                    or record["createdAt"] < 0):
                raise ValueError("invalid identity policy")
            if key == "rules":
                expires = record.get("expiresAt")
                if (type(expires) is not int or expires < 0
                        or (expires and expires <= record["createdAt"])):
                    raise ValueError("invalid expiry")
        return result

    def refresh(self):
        try:
            rules = []
            aliases = {}
            for line in self.read("global-bans.list").splitlines():
                line = line.strip()
                if line.startswith("# ASR-ZELLO-ALIAS "):
                    match = re.fullmatch(r"# ASR-ZELLO-ALIAS ([A-F0-9]{2,96}) ([A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7})", line)
                    if not match:
                        raise ValueError("invalid linked identity policy")
                    name = bytes.fromhex(match[1]).decode("ascii")
                    if not EXACT.fullmatch(name) or name != name.strip() or name in aliases:
                        raise ValueError("invalid linked identity policy")
                    aliases[name] = match[2]
                    continue
                if not line or line.startswith("#"):
                    continue
                if not RULE.fullmatch(line):
                    raise ValueError("invalid global rule")
                rules.append(line)
            exact = self.records("asr-zello-exact-bans.json", "rules")
            kicks = self.records("asr-zello-kicks.json", "sessions")
        except (OSError, ValueError, UnicodeError):
            self.valid = False
            return
        self.rules, self.exact, self.kicks, self.aliases = tuple(rules), exact, kicks, aliases
        self.valid = True

    def blocked(self, username):
        if not self.valid:
            return True
        name = username.strip().upper()
        now = self.clock()
        if self.aliases.get(name) in self.rules or any(name == r or (r.endswith("*") and name.startswith(r[:-1]))
               for r in self.rules):
            return True
        record = self.exact.get(name)
        if record and (not record["expiresAt"] or now < record["expiresAt"]):
            return True
        record = self.kicks.get(name)
        return bool(record and 0 <= now - record["createdAt"] < 60)


def upstream_context(endpoint: str) -> ssl.SSLContext:
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "wss" or not parsed.hostname or parsed.username
            or parsed.password or parsed.fragment or parsed.query
            or parsed.path != "/ws"):
        raise ValueError("expected an explicit Zello Free wss endpoint")
    # Until Zello Work is separately qualified, restrict this profile to the
    # documented public Zello Free endpoint, not a user-supplied relay.
    if parsed.hostname != "zello.io" or parsed.port not in (None, 443):
        raise ValueError("only the documented Zello Free endpoint is supported")
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
    return ctx


def control(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("non-object control frame")
    return value


class Diagnostics:
    """Private experimental evidence, deliberately not an ASR dashboard feed."""

    def __init__(self, directory: Path):
        directory = directory.absolute()
        info = directory.lstat()
        if (directory.resolve() != directory or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("diagnostics require a private, owned directory")
        self.directory = directory
        self.observed = set()

    def __call__(self, state):
        # Only locally generated fixed phase labels enter the bounded history.
        # A fast transition must survive a later snapshot or reconnect.
        for key in ("phase", "endPhase"):
            phase = state.get(key)
            if (isinstance(phase, str) and re.fullmatch(r"[a-z_]{1,48}", phase)
                    and len(self.observed) < 64):
                self.observed.add(phase)
        state = dict(state, phaseHistory=sorted(self.observed))
        fd, name = tempfile.mkstemp(prefix=".proxy-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, separators=(",", ":"), sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.directory / "proxy-diagnostic.json")
        finally:
            Path(name).unlink(missing_ok=True)


def auth_failure_phase(message):
    # Zello Channel API logon response error codes. Never reflect arbitrary
    # response text, tokens, usernames or fields into diagnostics.
    error = message.get("error")
    known = {
        "not authorized": "auth_not_authorized",
        "not enough params": "auth_missing_parameters",
        "internal server error": "auth_server_error",
        "channels limit exceeded": "auth_channel_limit",
    }
    if isinstance(error, str) and error:
        return known.get(error, "auth_unknown_error")
    return "auth_unexpected_response"


def channel_status_phase(message, channel):
    """Classify without ever emitting upstream text or changing readiness."""
    if message.get("channel") != channel:
        return "channel_status_mismatch"
    error = message.get("error")
    known = {
        "invalid password": "channel_invalid_password",
        "not authorized": "channel_not_authorized",
        "channel not found": "channel_not_found",
        "channel is not ready": "channel_not_ready",
        "internal server error": "channel_server_error",
        "server closed connection": "channel_server_closed",
        "kicked": "channel_kicked",
    }
    if isinstance(error, str) and error in known:
        return known[error]
    if message.get("error_type") == "configuration":
        return "channel_configuration_rejected"
    if error:
        return "channel_error"
    status = message.get("status")
    if status == "offline":
        return "channel_offline"
    if status == "online":
        return "awaiting_channel"
    return "channel_status_invalid"


async def relay_session(local, remote, channel, policy, *, tick=0.25,
                        clock=time.monotonic, diagnostic=None):
    """Relay WS messages with timer-driven moderation and authenticated liveness.

    Peer interface: receive() -> (kind, payload), send(kind, payload), close().
    No exception details or payloads leave the session. A single lock
    serializes downstream EOT and voice so no revoked stream can overtake EOT.
    """
    policy.refresh()
    adapter = ChannelAdapter(channel, policy.blocked, clock=clock)
    down = asyncio.Lock()
    up = asyncio.Lock()
    start = clock()
    ever_ready = False
    auth_result = "awaiting_logon"
    channel_phase = "awaiting_channel"
    end_phase = None
    # The runtime pings its local socket, not the remote TLS socket.
    # Maintain independently verified upstream liveness even in a quiet room.
    next_ping = start + 20
    pending_ping = None
    pong_deadline = None
    last_report = -1.0
    last_signature = None
    session_id = uuid.uuid4().hex

    def report(force=False):
        nonlocal last_report, last_signature
        if diagnostic is None:
            return
        now = clock()
        health = adapter.health()
        stream = adapter.current_stream()
        phase = ("policy_invalid" if not policy.valid else
                 "ready" if adapter.ready() else
                 channel_phase if adapter.authenticated else auth_result)
        signature = (health["channelReady"], policy.valid, stream, adapter.stream_generation,
                     adapter.attribution_ambiguous, phase, end_phase)
        if force or signature != last_signature or last_report < 0 or now - last_report >= .25:
            diagnostic({"experimental": True, "epoch": int(time.time()),
                        "sampleEpoch": time.time(), "session": session_id,
                        "phase": phase,
                        "endPhase": end_phase,
                        "channelReady": health["channelReady"] and policy.valid,
                        "state": health["state"] if policy.valid else "unknown",
                        "policyValid": policy.valid,
                        "streamGeneration": adapter.stream_generation,
                        "streamId": stream[0] if stream else None,
                        "forwardedStreamSender": stream[1] if stream else "",
                        "ambiguous": adapter.attribution_ambiguous,
                        "lastForwardedStreamSender": adapter.last_talker or ""})
            last_report = now
            last_signature = signature

    async def send(peer, lock, kind, payload):
        async with lock:
            await asyncio.wait_for(peer.send(kind, payload), 5)

    async def stops(events):
        for event in events:
            await asyncio.wait_for(local.send("text", json.dumps(event)), 5)

    async def local_loop():
        nonlocal auth_result, end_phase
        first = True
        while True:
            kind, data = await local.receive()
            if kind == "close":
                end_phase = "local_closed_after_ready" if ever_ready else "local_closed_before_ready"
                return
            if kind == "ping":
                await send(local, down, "pong", data)
                continue
            if kind == "pong":
                continue
            if kind == "text":
                msg = control(data)
                if first:
                    if (msg.get("command") != "logon"
                            or msg.get("channels") != [channel]
                            or type(msg.get("seq")) is not int or msg["seq"] < 0):
                        auth_result = "invalid_logon"
                        report(force=True)
                        return
                    first = False
                elif msg.get("command") == "logon":
                    return
                if msg.get("command") == "logon":
                    adapter.client_control(msg)
                    auth_result = "awaiting_auth_response"
                    report(force=True)
                elif not adapter.ready():
                    continue
                # Single-channel confinement for control messages.
                if "channel" in msg and msg["channel"] != channel:
                    return
                if msg.get("command") not in ("logon", "start_stream", "stop_stream"):
                    continue
                await send(remote, up, kind, data)
            elif kind == "binary" and not first and adapter.ready():
                if len(data) > 9 and data[0] == 1:
                    await send(remote, up, kind, data)
            elif kind not in ("text", "binary"):
                return

    async def remote_loop():
        nonlocal ever_ready, auth_result, channel_phase, end_phase
        nonlocal pending_ping, pong_deadline
        while True:
            kind, data = await remote.receive()
            if kind == "close" or (ever_ready and not adapter.ready()):
                if kind == "close":
                    end_phase = "upstream_closed_after_ready" if ever_ready else "upstream_closed_before_ready"
                else:
                    end_phase = "upstream_liveness_expired"
                return
            if kind == "ping":
                adapter.heartbeat()
                await send(remote, up, "pong", data)
                continue
            if kind == "pong":
                if pending_ping is not None and data == pending_ping:
                    adapter.heartbeat()
                    pending_ping = pong_deadline = None
                continue
            async with down:
                if kind == "text":
                    msg = control(data)
                    previously_ready = adapter.ready()
                    matching_logon = (adapter.logon_seq is not None
                                      and msg.get("seq") == adapter.logon_seq
                                      and not msg.get("command"))
                    allowed = adapter.server_control(msg)
                    if matching_logon:
                        auth_result = "awaiting_channel" if adapter.authenticated else auth_failure_phase(msg)
                    if msg.get("command") == "on_channel_status":
                        channel_phase = channel_status_phase(msg, channel)
                    if allowed:
                        await asyncio.wait_for(local.send(kind, data), 5)
                    report()
                    if adapter.ready():
                        ever_ready = True
                    if (previously_ready or ever_ready) and not adapter.ready():
                        # Disconnect rather than assume the unmodified decoder
                        # clears queued PCM or PTT on channel loss.
                        return
                elif kind == "binary":
                    allowed, events = adapter.server_audio(data)
                    await stops(events)
                    if allowed:
                        await asyncio.wait_for(local.send(kind, data), 5)
                    report()
                else:
                    return

    async def watchdog():
        nonlocal end_phase, next_ping, pending_ping, pong_deadline
        while True:
            await asyncio.sleep(tick)
            now = clock()
            if pending_ping is not None and now >= pong_deadline:
                end_phase = "upstream_pong_timeout"
                return
            if pending_ping is None and now >= next_ping:
                pending_ping = os.urandom(16)
                pong_deadline = now + 10
                next_ping = now + 20
                await send(remote, up, "ping", pending_ping)
            policy.refresh()
            async with down:
                await stops(adapter.revoke())
                report()
                if not policy.valid:
                    return
                if ever_ready and not adapter.ready():
                    end_phase = "upstream_liveness_expired"
                    return
                if not ever_ready and clock() - start > 45:
                    end_phase = "channel_wait_timeout"
                    return

    tasks = []
    try:
        report(force=True)
        if not policy.valid:
            return
        tasks = [asyncio.create_task(coro()) for coro in
                 (local_loop, remote_loop, watchdog)]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if any(not task.cancelled() and task.exception() is not None for task in done):
            end_phase = "relay_task_failed"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if ever_ready:
            auth_result = "disconnected"
        adapter.disconnect()
        try:
            report(force=True)
        finally:
            await asyncio.gather(
                asyncio.wait_for(local.close(), 3),
                asyncio.wait_for(remote.close(), 3), return_exceptions=True)


def run(args):
    # Aiohttp is an explicit dependency of the isolated ASR adapter only.
    import aiohttp
    from aiohttp import web

    tls = upstream_context(args.upstream)
    diagnostics = Diagnostics(args.diagnostics_dir) if args.diagnostics_dir else None
    def startup_phase(phase):
        if diagnostics:
            diagnostics({"sampleEpoch":time.time(),"channelReady":False,
                         "policyValid":False,"phase":phase})
    startup_phase("awaiting_client")
    trace = aiohttp.TraceConfig()

    async def reject_redirect(*_):
        raise ValueError("WebSocket redirects are prohibited")

    trace.on_request_redirect.append(reject_redirect)

    class Peer:
        def __init__(self, ws):
            self.ws = ws

        async def receive(self):
            msg = await self.ws.receive()
            kinds = {aiohttp.WSMsgType.TEXT: "text", aiohttp.WSMsgType.BINARY: "binary",
                     aiohttp.WSMsgType.PING: "ping", aiohttp.WSMsgType.PONG: "pong"}
            return kinds.get(msg.type, "close"), msg.data

        async def send(self, kind, payload):
            await {"text": self.ws.send_str, "binary": self.ws.send_bytes,
                   "ping": self.ws.ping, "pong": self.ws.pong}[kind](payload)

        async def close(self):
            await self.ws.close()

    async def handle(request):
        if (not args.unix_socket and request.remote != "127.0.0.1") or request.app["busy"]:
            raise web.HTTPForbidden()
        request.app["busy"] = True
        try:
            local = web.WebSocketResponse(autoping=False, max_msg_size=256 * 1024)
            await local.prepare(request)
            startup_phase("connecting_upstream")
            connected = False
            try:
                async with aiohttp.ClientSession(
                        trust_env=False, trace_configs=[trace],
                        timeout=aiohttp.ClientTimeout(total=15)) as client:
                    async with client.ws_connect(args.upstream, ssl=tls, autoping=False,
                                                 max_msg_size=256 * 1024) as remote:
                        connected = True
                        await relay_session(Peer(local), Peer(remote), args.channel,
                                            Policy(args.policy_dir),
                                            diagnostic=diagnostics)
            except Exception:
                # Never log exception messages: third-party libraries may
                # include endpoint URLs or sensitive control data.
                startup_phase("relay_failed" if connected else "upstream_connect_failed")
            finally:
                await local.close()
            return local
        finally:
            request.app["busy"] = False

    app = web.Application()
    app["busy"] = False
    app.router.add_get("/ws", handle)
    if args.unix_socket:
        path = args.unix_socket.absolute()
        info = path.parent.lstat()
        if (path.parent.resolve() != path.parent or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or os.path.lexists(path)):
            raise ValueError("Unix listener requires new path in private owned directory")
        # The external runtime can reach this socket only through its peer
        # bind mount. No plaintext WebSocket listener on the host network.
        os.umask(0o077)
        web.run_app(app, path=str(path), access_log=None, print=None)
    else:
        web.run_app(app, host="127.0.0.1", port=args.port, access_log=None,
                    print=None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", required=True)
    parser.add_argument("--policy-dir", type=Path, required=True)
    parser.add_argument("--upstream", default="wss://zello.io/ws")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--unix-socket", type=Path,
                        help="Private filesystem Unix listener instead of TCP")
    parser.add_argument("--diagnostics-dir", type=Path,
                        help="Optional private experimental diagnostic directory")
    parser.add_argument("--isolated-loopback", action="store_true", required=True,
                        help="Confirm private namespace; never use host networking")
    run(parser.parse_args())
