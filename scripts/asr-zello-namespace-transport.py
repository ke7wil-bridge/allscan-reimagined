#!/usr/bin/env python3
"""Experimental namespace boundary for the independently installed runtime.

Only fixed loopback TCP and connected UDP peers are exposed inside the
network-none runtime namespace. Filesystem Unix sockets carry data across
namespaces; never mount a Docker socket or host network into the runtime.
This module is not installed/enabled by the browser wizard.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import socket
import stat


def unix_address(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or len(os.fsencode(path)) >= 104:
        raise ValueError("invalid Unix socket path")
    return str(path)


def verify_socket(path):
    info = os.lstat(path)
    if not stat.S_ISSOCK(info.st_mode):
        raise ValueError("expected a filesystem socket")


def bind_datagram(path):
    path = unix_address(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        # Do not replace existing paths or follow symlinks.
        sock.bind(path)
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


def connect_datagram(sock, peer):
    peer = unix_address(peer)
    verify_socket(peer)
    sock.connect(peer)


async def copy_stream(reader, writer):
    while data := await reader.read(16384):
        writer.write(data)
        await asyncio.wait_for(writer.drain(), 5)


async def bridge_stream(reader, writer, peer_reader, peer_writer):
    tasks = [asyncio.create_task(copy_stream(reader, peer_writer)),
             asyncio.create_task(copy_stream(peer_reader, writer))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for w in (writer, peer_writer):
            w.close()
        await asyncio.gather(*(asyncio.wait_for(w.wait_closed(), 2)
                               for w in (writer, peer_writer)), return_exceptions=True)


async def loopback_to_unix(port, path):
    """Runtime-side listener: no address or destination from remote input."""
    path = unix_address(path)
    occupied = False

    async def accept(reader, writer):
        nonlocal occupied
        if occupied:
            writer.close()
            await writer.wait_closed()
            return
        occupied = True
        try:
            verify_socket(path)
            peer_reader, peer_writer = await asyncio.wait_for(
                asyncio.open_unix_connection(path), 3)
            await bridge_stream(reader, writer, peer_reader, peer_writer)
        except (OSError, ValueError, asyncio.TimeoutError):
            writer.close()
            await asyncio.gather(writer.wait_closed(), return_exceptions=True)
        finally:
            occupied = False

    return await asyncio.start_server(accept, "127.0.0.1", port, limit=65536)


async def unix_to_loopback(path, port):
    """Trusted-side listener: forwards only to the fixed ASR proxy port."""
    path = unix_address(path)
    occupied = False

    async def accept(reader, writer):
        nonlocal occupied
        if occupied:
            writer.close()
            await writer.wait_closed()
            return
        occupied = True
        try:
            peer_reader, peer_writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), 3)
            await bridge_stream(reader, writer, peer_reader, peer_writer)
        except (OSError, asyncio.TimeoutError):
            writer.close()
            await asyncio.gather(writer.wait_closed(), return_exceptions=True)
        finally:
            occupied = False

    # A new deployment must allocate an empty, trusted socket directory.
    if os.path.lexists(path):
        raise FileExistsError(path)
    server = await asyncio.start_unix_server(accept, path, limit=65536)
    os.chmod(path, 0o660)
    return server


class DatagramTunnel:
    """Move only strict voice/EOT USRP frames between connected sockets."""
    def __init__(self, left, right, parse):
        self.left, self.right, self.parse = left, right, parse

    def pump(self, limit=32):
        for source, destination in ((self.left, self.right), (self.right, self.left)):
            for _ in range(limit):
                try:
                    frame = source.recv(2048)
                except (BlockingIOError, ConnectionRefusedError):
                    break
                try:
                    self.parse(frame)
                except ValueError:
                    continue
                try:
                    destination.send(frame)
                except (BlockingIOError, ConnectionRefusedError):
                    # Do not queue stale voice across a disconnected peer.
                    continue
