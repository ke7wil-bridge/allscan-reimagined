#!/usr/bin/env python3
"""ASR-owned service entrypoints for the external-isolated-v1 profile.

Candidate service only. Fixed mounts and endpoints; no fixture credentials,
fault-injection markers, shell execution, external downloads or Docker access.
The installer must provision ownership and the trusted-side egress boundary.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import runpy
import signal
import stat
import sys
import time

HERE = Path(__file__).resolve().parent
ns = runpy.run_path(str(HERE / "asr-zello-namespace-transport.py"))
u = runpy.run_path(str(HERE / "asr-zello-usrp-adapter.py"))
Stage = runpy.run_path(str(HERE / "asr-zello-dashboard-stage.py"))["Stage"]
Supervisor = runpy.run_path(str(HERE / "asr-zello-runtime-supervisor.py"))["Supervisor"]
EXECUTABLE = "/opt/asl-zello-bridge/venv/bin/asl-zello-bridge"
ENDPOINT = "wss://zello.io/ws"


def read_config(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid not in (0, os.geteuid())
                or info.st_mode & 0o027 or info.st_size > 16384):
            raise ValueError("unsafe service configuration")
        data = json.loads(stream.read(16385))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("invalid service configuration")
    return data


def string(data, name, maximum):
    value = data.get(name)
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(c) < 32 for c in value)):
        raise ValueError("invalid service setting: " + name)
    return value


async def wait_socket(path, stop):
    for _ in range(400):
        if stop.is_set():
            raise InterruptedError("service stopped")
        try:
            ns["verify_socket"](path)
            return
        except FileNotFoundError:
            await asyncio.sleep(.025)
    raise RuntimeError("peer socket unavailable")


def stop_event():
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    return stop


def discard_sockets(*sockets):
    for sock in sockets:
        for _ in range(128):
            try:
                sock.recv(2048)
            except (BlockingIOError, ConnectionRefusedError):
                break


async def runtime(config, stop):
    if set(os.listdir("/sys/class/net")) != {"lo"}:
        raise RuntimeError("external runtime must have loopback only")
    if any(Path(p).exists() for p in ("/var/run/docker.sock", "/policy", "/dashboard", "/history")):
        raise RuntimeError("external runtime has forbidden mount")
    channel = string(config, "channel", 120)
    username = string(config, "username", 80)
    password = string(config, "password", 256)
    issuer = string(config, "issuer", 160)
    key = Path("/credentials/zello.key")
    info = key.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384
            or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o027):
        raise ValueError("unsafe private key")
    if config.get("wsEndpoint") != ENDPOINT:
        raise ValueError("unsupported Zello endpoint")
    media = ns["bind_datagram"]("/own/media.sock")
    os.chmod("/own/media.sock", 0o600)
    udp = u["connected_socket"](("127.0.0.1", 34002), ("127.0.0.1", 34003))
    server = None
    try:
        await wait_socket("/peer/media.sock", stop)
        await wait_socket("/peer/control.sock", stop)
        ns["connect_datagram"](media, "/peer/media.sock")
        server = await ns["loopback_to_unix"](18765, "/peer/control.sock")
        tunnel = ns["DatagramTunnel"](media, udp, u["parse_voice"])
        async def launch():
            # Explicit environment: no inherited proxy, tokens or host settings.
            env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp",
                   "USRP_BIND": "127.0.0.1", "USRP_HOST": "127.0.0.1",
                   "USRP_RXPORT": "34003", "USRP_TXPORT": "34002",
                   "USRP_GAIN_RX_DB": "0", "USRP_GAIN_TX_DB": "0",
                   "ZELLO_WS_ENDPOINT": "ws://127.0.0.1:18765/ws",
                   "ZELLO_CHANNEL": channel, "ZELLO_USERNAME": username,
                   "ZELLO_PASSWORD": password, "ZELLO_ISSUER": issuer,
                   "ZELLO_PRIVATE_KEY": str(key), "LOG_LEVEL": "WARNING"}
            return await asyncio.create_subprocess_exec(EXECUTABLE, env=env,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await Supervisor(launch, tunnel.pump, lambda: discard_sockets(media, udp)).run(stop)
    finally:
        if server:
            server.close()
            await server.wait_closed()
        media.close()
        udp.close()


async def trusted(config, stop):
    channel = string(config, "channel", 120)
    rx, tx = config.get("usrp_rx"), config.get("usrp_tx")
    if (type(rx) is not int or type(tx) is not int or not 1024 <= rx <= 65535
            or not 1024 <= tx <= 65535 or rx == tx):
        raise ValueError("invalid host USRP ports")
    inbound, outbound = config.get("inbound_db"), config.get("outbound_db")
    u["gain_factor"](inbound)
    u["gain_factor"](outbound)
    diag = Path("/tmp/diag")
    diag.mkdir(mode=0o700)
    stage = Stage("/history", publish_directory="/dashboard")
    snapshot = {}
    media = ns["bind_datagram"]("/own/media.sock")
    os.chmod("/own/media.sock", 0o600)
    asl = proxy = relay = None
    try:
        asl = u["connected_socket"](("127.0.0.1", rx), ("127.0.0.1", tx))
        proxy = await asyncio.create_subprocess_exec(sys.executable,
            str(HERE / "asr-zello-channel-proxy.py"), "--channel", channel,
            "--policy-dir", "/policy", "--diagnostics-dir", str(diag),
            "--unix-socket", "/own/control.sock", "--isolated-loopback",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await wait_socket("/peer/media.sock", stop)
        ns["connect_datagram"](media, "/peer/media.sock")
        def ready():
            sample = snapshot.get("sampleEpoch")
            return (snapshot.get("channelReady") is True and snapshot.get("policyValid") is True
                    and type(sample) in (int, float) and math.isfinite(sample)
                    and 0 <= time.time()-sample < .75)
        relay = u["Relay"](asl, media, ready, inbound_db=inbound, outbound_db=outbound)
        next_publish = 0.0
        while not stop.is_set():
            if proxy.returncode is not None:
                raise RuntimeError("trusted TLS proxy exited")
            try:
                snapshot = json.loads((diag / "proxy-diagnostic.json").read_text())
                if not isinstance(snapshot, dict):
                    snapshot = {}
            except (OSError, ValueError):
                snapshot = {}
            relay.pump()
            if time.monotonic() >= next_publish:
                stage.update(snapshot, relay.meter(), relay.inbound.keyed, relay.outbound.keyed)
                next_publish = time.monotonic() + .05
            await asyncio.sleep(.005)
    finally:
        if relay:
            relay.close()
        stage.update({}, {}, False, False)
        if proxy and proxy.returncode is None:
            proxy.terminate()
            try:
                await asyncio.wait_for(proxy.wait(), 5)
            except asyncio.TimeoutError:
                proxy.kill()
                await proxy.wait()
        if asl:
            asl.close()
        media.close()


async def main(role):
    if os.geteuid() == 0:
        raise RuntimeError("service peer must not run as root")
    path = "/credentials/zello.json" if role == "runtime" else "/settings/trusted.json"
    config = read_config(path)
    stop = stop_event()
    await (runtime(config, stop) if role == "runtime" else trusted(config, stop))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("trusted", "runtime"))
    try:
        asyncio.run(main(parser.parse_args().role))
    except (OSError, RuntimeError, ValueError, TypeError):
        # Do not log exception details that could expose credential content.
        print("ASR Zello service peer failed; verify service configuration and prerequisites", file=sys.stderr)
        raise SystemExit(1)
