#!/usr/bin/env python3
"""Disposable Docker pair with real host-loopback UDP, no Zello traffic."""
import asyncio
import os
from pathlib import Path
import runpy
import socket
import struct
import tempfile

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-docker-pair.py"))
u = runpy.run_path(str(HERE / "asr-zello-usrp-adapter.py"))
Pair, docker = m["Pair"], m["docker"]


async def main(root):
    _, image = await docker("image", "inspect", "asr376-relay-lab:local",
                            "--format", "{{.Id}}")
    host = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    host.bind(("127.0.0.1", 0))
    host.setblocking(False)
    # Select an unused UDP port; the trusted container owns it after launch.
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    rx = probe.getsockname()[1]
    probe.close()
    tx = host.getsockname()[1]
    trusted = """
import os, socket, time, runpy
from pathlib import Path
u=runpy.run_path('/asr/asr-zello-usrp-adapter.py')
s=u['connected_socket'](('127.0.0.1',%d),('127.0.0.1',%d))
Path('/own/ready').touch()
while True:
    try:
        data=s.recv(2048)
    except BlockingIOError:
        time.sleep(.005)
        continue
    u['parse_voice'](data)
    s.send(data)
""" % (rx, tx)
    runtime = """
import os,time,socket
from pathlib import Path
assert set(os.listdir('/sys/class/net')) == {'lo'}
assert not Path('/var/run/docker.sock').exists()
# This UDP send stays in the runtime's own loopback namespace.
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.sendto(b'isolated',('127.0.0.1',%d))
Path('/own/ready').touch()
time.sleep(300)
""" % tx
    pair = Pair(root, {"trusted":image,"runtime":image},
        {"trusted":["/usr/bin/python3","-c",trusted],
         "runtime":["/usr/bin/python3","-c",runtime]},
        extra_mounts={"trusted":[(HERE,"/asr",True)]}, trusted_host_network=True)
    stop = asyncio.Event()
    task = asyncio.create_task(pair.run(stop))
    try:
        for _ in range(400):
            if task.done():
                await task
                raise AssertionError("pair exited")
            if pair.starts and all((pair.root/role/"ready").exists() for role in ("trusted","runtime")):
                break
            await asyncio.sleep(.025)
        else:
            raise AssertionError("pair not ready")
        for role, expected in (("trusted","host"),("runtime","none")):
            _, actual = await docker("inspect","--format","{{.HostConfig.NetworkMode}}",pair.ids[role])
            assert actual == expected
        loop = asyncio.get_running_loop()
        pcm = u["make_voice"](1,struct.pack("<160h",*([1000]*160)))
        eot = u["make_voice"](2)
        for frame in (pcm,eot):
            await loop.sock_sendto(host,frame,("127.0.0.1",rx))
            assert await asyncio.wait_for(loop.sock_recv(host,2048),2) == frame
        try:
            await asyncio.wait_for(loop.sock_recv(host,2048),.2)
        except asyncio.TimeoutError:
            pass
        else:
            raise AssertionError("runtime loopback reached host")
        print("host-loopback USRP PCM/EOT, trusted host networking, external network-none: PASS")
    finally:
        stop.set()
        await asyncio.wait_for(task,30)
        host.close()


with tempfile.TemporaryDirectory(prefix="asr376-host-media-") as root:
    asyncio.run(main(Path(root)))
