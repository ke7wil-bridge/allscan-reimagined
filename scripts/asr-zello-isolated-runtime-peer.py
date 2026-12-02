#!/usr/bin/env python3
"""Runtime-side fixture peer; isolated namespace, synthetic credentials only."""
import asyncio
import os
from pathlib import Path
import runpy
import socket
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ns = runpy.run_path(str(HERE / "asr-zello-namespace-transport.py"))
u = runpy.run_path(str(HERE / "asr-zello-usrp-adapter.py"))
Supervisor = runpy.run_path(str(HERE / "asr-zello-runtime-supervisor.py"))["Supervisor"]
CHANNEL = "ASR synthetic fixture"
EXECUTABLE = "/opt/asl-zello-bridge/venv/bin/asl-zello-bridge"


async def wait(path):
    for _ in range(400):
        if Path(path).exists():
            return
        await asyncio.sleep(.025)
    raise RuntimeError("peer startup timeout")


async def main():
    assert set(os.listdir("/sys/class/net")) == {"lo"}
    assert not Path("/var/run/docker.sock").exists()
    assert not Path("/run/asr-global").exists()
    assert not Path("/run/zello").exists()
    namespace = os.readlink("/proc/self/ns/net")
    Path("/own/namespace").write_text(namespace)
    await wait("/peer/namespace")
    assert Path("/peer/namespace").read_text() != namespace
    try:
        Path("/peer/forbidden-write").touch()
    except OSError:
        pass
    else:
        raise AssertionError("trusted mount writable")
    media = ns["bind_datagram"]("/own/media.sock")
    os.chmod("/own/media.sock", 0o660)
    udp = u["connected_socket"](("127.0.0.1", 34002), ("127.0.0.1", 34003))
    server = None
    try:
        await wait("/peer/media.sock")
        await wait("/peer/control.sock")
        ns["connect_datagram"](media, "/peer/media.sock")
        server = await ns["loopback_to_unix"](18765, "/peer/control.sock")
        tunnel = ns["DatagramTunnel"](media, udp, u["parse_voice"])
        with tempfile.TemporaryDirectory() as temp:
            key = Path(temp) / "fixture.key"
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA",
                            "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            async def start():
                return await asyncio.create_subprocess_exec(EXECUTABLE, env=dict(os.environ,
                    USRP_BIND="127.0.0.1", USRP_HOST="127.0.0.1",
                    USRP_RXPORT="34003", USRP_TXPORT="34002",
                    USRP_GAIN_RX_DB="0", USRP_GAIN_TX_DB="0",
                    ZELLO_WS_ENDPOINT="ws://127.0.0.1:18765/ws",
                    ZELLO_CHANNEL=CHANNEL, ZELLO_USERNAME="fixture-user",
                    ZELLO_PASSWORD="fixture-only", ZELLO_PRIVATE_KEY=str(key),
                    ZELLO_ISSUER="fixture-only", LOG_LEVEL="WARNING"),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            def discard():
                # Bounded drain, including ICMP errors while no process is
                # listening on the connected runtime UDP endpoint.
                for sock in (media, udp):
                    for _ in range(128):
                        try:
                            sock.recv(2048)
                        except (BlockingIOError, ConnectionRefusedError):
                            break

            stop = asyncio.Event()
            supervisor = Supervisor(start, tunnel.pump, discard)
            task = asyncio.create_task(supervisor.run(stop))
            try:
                async def run():
                    injected = False
                    while not Path("/peer/done").exists():
                        if task.done():
                            await task
                            raise RuntimeError("supervisor stopped unexpectedly")
                        if supervisor.starts == 1:
                            Path("/own/ready").touch()
                        if (Path("/peer/restart").exists() and not injected
                                and supervisor.child is not None):
                            # Fault injection only. The independent supervisor
                            # detects exit and restarts without a restart command.
                            supervisor.child.kill()
                            injected = True
                        if supervisor.starts >= 2:
                            Path("/own/restarted").touch()
                        await asyncio.sleep(.005)
                    assert injected and supervisor.starts == 2
                await asyncio.wait_for(run(), 45)
                print("isolated external runtime: automatic exit recovery and media tunnel PASS", flush=True)
            finally:
                stop.set()
                await asyncio.wait_for(task, 7)
    finally:
        if server:
            server.close()
            await server.wait_closed()
        media.close()
        udp.close()


if __name__ == "__main__":
    asyncio.run(main())
