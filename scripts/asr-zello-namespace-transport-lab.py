#!/usr/bin/env python3
"""Two disposable network-none containers; filesystem sockets only."""
import asyncio
import os
from pathlib import Path
import runpy
import socket
import struct
import sys
import time

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-namespace-transport.py"))
u = runpy.run_path(str(HERE / "asr-zello-usrp-adapter.py"))
VOICE = u["make_voice"](1, struct.pack("<160h", *([1000] * 160)))
EOT = u["make_voice"](2)

def assert_isolated():
    assert set(os.listdir("/sys/class/net")) == {"lo"}
    assert not Path("/var/run/docker.sock").exists()

async def wait_for(path):
    for _ in range(200):
        if Path(path).exists():
            return
        await asyncio.sleep(.025)
    raise AssertionError("peer socket not available")

async def udp_recv(sock):
    return await asyncio.wait_for(asyncio.get_running_loop().sock_recv(sock, 2048), 3)

async def main(role):
    assert_isolated()
    namespace = os.readlink("/proc/self/ns/net")
    Path("/own/namespace").write_text(namespace)
    await wait_for("/peer/namespace")
    assert Path("/peer/namespace").read_text() != namespace
    try:
        Path("/peer/forbidden-write").touch()
    except OSError:
        pass
    else:
        raise AssertionError("peer socket directory is writable")
    assert not Path("/run/asr-global").exists()
    assert not Path("/run/zello").exists()
    unix = m["bind_datagram"]("/own/media.sock")
    os.chmod("/own/media.sock", 0o660)
    udp_peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_peer.bind(("127.0.0.1", 32101))
    udp_peer.setblocking(False)
    udp = u["connected_socket"](("127.0.0.1", 32102), udp_peer.getsockname())
    loop = asyncio.get_running_loop()
    server = target = None
    task = None
    try:
        if role == "trusted":
            async def echo(reader, writer):
                data = await reader.readexactly(16)
                writer.write(data)
                await writer.drain()
                writer.close()
                await writer.wait_closed()
            target = await asyncio.start_server(echo, "127.0.0.1", 18765)
            server = await m["unix_to_loopback"]("/own/control.sock", 18765)
        else:
            await wait_for("/peer/control.sock")
            server = await m["loopback_to_unix"](18765, "/peer/control.sock")
        await wait_for("/peer/media.sock")
        m["connect_datagram"](unix, "/peer/media.sock")
        tunnel = m["DatagramTunnel"](udp, unix, u["parse_voice"])
        async def pump():
            while True:
                tunnel.pump()
                await asyncio.sleep(.005)
        task = asyncio.create_task(pump())
        Path("/own/ready").touch()
        await wait_for("/peer/ready")
        if role == "runtime":
            reader, writer = await asyncio.open_connection("127.0.0.1", 18765)
            probe = b"fixture-ws-bytes"
            writer.write(probe)
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(len(probe)), 3) == probe
            writer.close()
            await writer.wait_closed()
            await loop.sock_sendto(udp_peer, b"malformed", udp.getsockname())
            await loop.sock_sendto(udp_peer, VOICE, udp.getsockname())
            assert await udp_recv(udp_peer) == VOICE
            assert await udp_recv(udp_peer) == EOT
            Path("/own/done").touch()
            print("runtime: separate namespace, fixed TCP tunnel, duplex USRP/EOT PASS", flush=True)
        else:
            assert await udp_recv(udp_peer) == VOICE
            await loop.sock_sendto(udp_peer, VOICE, udp.getsockname())
            await loop.sock_sendto(udp_peer, EOT, udp.getsockname())
            await wait_for("/peer/done")
            print("trusted: separate namespace, fixed endpoint and malformed media rejection PASS", flush=True)
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for s in (server, target):
            if s:
                s.close()
                await s.wait_closed()
        for s in (unix, udp, udp_peer):
            s.close()

if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
