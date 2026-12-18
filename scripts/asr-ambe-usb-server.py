#!/usr/bin/env python3
"""Serve one USB AMBE vocoder stick to Analog_Bridge as a local AMBEServer.

D-Star audio needs a hardware AMBE vocoder. Analog_Bridge 1.6.4 talks to an
AMBEServer over UDP and accepts only the "AMBE3000R" product ID, while current
sticks such as the DVMEGA DVstick-30 report "AMBE3000F" for the same AMBE-3000
packet protocol. This relay passes every packet through unchanged except that
one product-ID reply, and it reports the stick's health in plain words.

It also survives a stick being unplugged: the configuration packets
Analog_Bridge sent at startup (rate, gain) are kept and replayed when the
stick comes back, so audio resumes without restarting the bridge.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import re
import select
import socket
import struct
import sys
import tempfile
import termios
import time
from pathlib import Path
from typing import Callable

START = 0x61
CONTROL, CHANNEL, SPEECH = 0x00, 0x01, 0x02
PRODID, VERSTRING, READY = 0x30, 0x31, 0x39
QUERY_FIELDS = {PRODID, VERSTRING, READY}
SPEEDS = {460800: termios.B460800, 230400: termios.B230400}
DEVICE_RE = re.compile(r"/dev/(?:serial/by-id/[A-Za-z0-9_.:+-]{1,200}|tty(?:USB|ACM)[0-9]{1,3})")
PROBE = bytes((START, 0x00, 0x01, CONTROL, PRODID))
PROBE_TIMEOUT = 1.5
IDLE_PROBE_SECONDS = 30.0
RETRY_SECONDS = 2.0

MESSAGES = {
    "ready": "The AMBE stick is connected and answering.",
    "starting": "Checking the AMBE stick.",
    "missing": "The AMBE stick is not plugged in. Plug it in; the bridge resumes by itself.",
    "busy": "Another program is using the AMBE stick. Stop that program or pick another stick.",
    "silent": "The AMBE stick is plugged in but not answering. Unplug it, wait five seconds and plug it back in.",
    "error": "The AMBE stick cannot be opened. Check that the bridge can use serial devices.",
}


class StickError(Exception):
    def __init__(self, state: str, detail: str = ""):
        super().__init__(detail or state)
        self.state = state


def packets(buffer: bytearray) -> list[bytes]:
    """Split complete AMBE-3000 packets off the front of a byte buffer."""
    found = []
    while buffer:
        if buffer[0] != START:
            del buffer[0]
            continue
        if len(buffer) < 4:
            break
        length = struct.unpack(">H", bytes(buffer[1:3]))[0]
        if len(buffer) < 4 + length:
            break
        found.append(bytes(buffer[:4 + length]))
        del buffer[:4 + length]
    return found


def is_product_reply(packet: bytes) -> bool:
    return len(packet) >= 5 and packet[3] == CONTROL and packet[4] == PRODID


def map_product_reply(packet: bytes) -> bytes:
    """Present the F part as the R part; the packet protocol is the same."""
    if is_product_reply(packet) and b"AMBE3000F" in packet:
        return packet.replace(b"AMBE3000F", b"AMBE3000R", 1)
    return packet


def product_name(packet: bytes) -> str:
    if not is_product_reply(packet):
        return ""
    return packet[5:].split(b"\0", 1)[0].decode("ascii", "replace")[:32]


def is_configuration(packet: bytes) -> bool:
    """Control packets that change the stick's state, as opposed to queries."""
    return (len(packet) >= 5 and packet[0] == START and packet[3] == CONTROL
            and packet[4] not in QUERY_FIELDS)


class Status:
    def __init__(self, path: Path | None, device: str):
        self.path = path
        self.device = device
        self.value: dict = {}

    def set(self, state: str, **extra) -> None:
        value = {"schema": 1, "state": state, "message": MESSAGES[state],
                 "device": self.device, **extra}
        comparable = {k: v for k, v in value.items() if k != "updatedAt"}
        if comparable == {k: v for k, v in self.value.items() if k != "updatedAt"}:
            return
        value["updatedAt"] = int(time.time())
        self.value = value
        print(f"ambe: {state}: {value['message']}", flush=True)
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".status.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(value, handle, sort_keys=True)
                handle.write("\n")
            # mkstemp leaves it 0600: only root (the dashboard collector) reads it.
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)


class Stick:
    """One exclusive, raw serial connection to the stick."""

    def __init__(self, device: str, speeds: list[int], opener: Callable[[str], int] | None = None):
        self.device = device
        self.speeds = speeds
        self.opener = opener or self.open_serial
        self.fd = -1
        self.speed = 0
        self.product = ""
        self.buffer = bytearray()

    @staticmethod
    def open_serial(device: str) -> int:
        try:
            fd = os.open(device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except FileNotFoundError as exc:
            raise StickError("missing") from exc
        except OSError as exc:
            if exc.errno in (errno.EBUSY, errno.EAGAIN):
                raise StickError("busy") from exc
            if exc.errno in (errno.ENODEV, errno.ENXIO, errno.EIO):
                raise StickError("missing") from exc
            raise StickError("error", str(exc)) from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.ioctl(fd, termios.TIOCEXCL)
        except OSError as exc:
            os.close(fd)
            raise StickError("busy") from exc
        return fd

    def configure(self, speed: int) -> None:
        if not os.isatty(self.fd):
            return
        attributes = termios.tcgetattr(self.fd)
        attributes[0] = 0
        attributes[1] = 0
        attributes[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attributes[3] = 0
        attributes[4] = attributes[5] = SPEEDS[speed]
        attributes[6][termios.VMIN] = 0
        attributes[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, attributes)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def write(self, data: bytes) -> None:
        try:
            os.write(self.fd, data)
        except OSError as exc:
            raise StickError("missing", str(exc)) from exc

    def read(self, readable: bool = False) -> list[bytes]:
        """Read what is waiting. VMIN=0 makes an idle read return nothing, so
        only an empty read after select() reported data means the stick left."""
        try:
            chunk = os.read(self.fd, 4096)
        except BlockingIOError:
            return []
        except OSError as exc:
            raise StickError("missing", str(exc)) from exc
        if not chunk and readable:
            raise StickError("missing", "device closed")
        self.buffer.extend(chunk)
        return packets(self.buffer)

    def probe(self, timeout: float = PROBE_TIMEOUT) -> str:
        """Ask for the product ID; return it, or raise when nothing answers."""
        self.buffer.clear()
        self.write(PROBE)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.fd], [], [], max(0.0, deadline - time.monotonic()))
            if not ready:
                continue
            for packet in self.read(readable=True):
                name = product_name(packet)
                if name:
                    return name
        raise StickError("silent")

    def open(self) -> None:
        self.close()
        self.fd = self.opener(self.device)
        last = StickError("silent")
        for speed in self.speeds:
            try:
                self.configure(speed)
                self.product = self.probe()
                self.speed = speed
                return
            except StickError as exc:
                last = exc
                if exc.state == "missing":
                    break
        self.close()
        raise last

    def close(self) -> None:
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd = -1
        self.buffer.clear()


class Relay:
    def __init__(self, stick: Stick, sock: socket.socket, status: Status):
        self.stick = stick
        self.sock = sock
        self.status = status
        self.peer: tuple[str, int] | None = None
        self.configuration: dict[int, bytes] = {}
        self.last_traffic = time.monotonic()
        self.connected = False

    def connect(self) -> None:
        try:
            self.stick.open()
        except StickError as exc:
            self.connected = False
            self.status.set(exc.state)
            return
        # Restore what Analog_Bridge configured before a replug, and drop the
        # stick's answers so they are not mistaken for live replies.
        for packet in self.configuration.values():
            self.stick.write(packet)
            time.sleep(0.05)
            self.stick.read()
        self.connected = True
        self.last_traffic = time.monotonic()
        self.status.set("ready", product=self.stick.product, speed=self.stick.speed)

    def lost(self, exc: StickError) -> None:
        self.stick.close()
        self.connected = False
        self.status.set(exc.state)

    def from_bridge(self, data: bytes, peer: tuple[str, int]) -> None:
        self.peer = peer
        if not self.connected:
            return
        if is_configuration(data):
            self.configuration[data[4]] = data
        try:
            self.stick.write(data)
        except StickError as exc:
            self.lost(exc)
            return
        self.last_traffic = time.monotonic()

    def from_stick(self) -> None:
        try:
            replies = self.stick.read(readable=True)
        except StickError as exc:
            self.lost(exc)
            return
        for packet in replies:
            if self.peer is not None:
                self.sock.sendto(map_product_reply(packet), self.peer)
        if replies:
            self.last_traffic = time.monotonic()

    def idle_check(self) -> None:
        if not self.connected or time.monotonic() - self.last_traffic < IDLE_PROBE_SECONDS:
            return
        try:
            self.stick.probe()
        except StickError as exc:
            self.lost(exc)
            return
        self.last_traffic = time.monotonic()
        self.status.set("ready", product=self.stick.product, speed=self.stick.speed)

    def run(self, stop: Callable[[], bool] = lambda: False) -> None:
        next_attempt = 0.0
        while not stop():
            if not self.connected and time.monotonic() >= next_attempt:
                self.connect()
                next_attempt = time.monotonic() + RETRY_SECONDS
            watched = [self.sock] + ([self.stick.fd] if self.connected else [])
            ready, _, _ = select.select(watched, [], [], 0.5)
            if self.sock in ready:
                data, peer = self.sock.recvfrom(2048)
                self.from_bridge(data, peer)
            if self.connected and self.stick.fd in ready:
                self.from_stick()
            self.idle_check()


def valid_device(value: str) -> str:
    if not DEVICE_RE.fullmatch(value) or ".." in value:
        raise argparse.ArgumentTypeError("choose a serial device under /dev/serial/by-id")
    return value


def parse_speeds(value: str) -> list[int]:
    if value == "auto":
        return [460800, 230400]
    if value.isdigit() and int(value) in SPEEDS:
        return [int(value)]
    raise argparse.ArgumentTypeError("speed must be auto, 460800 or 230400")


def self_test() -> None:
    import pty

    assert map_product_reply(bytes((START, 0, 11, 0, PRODID)) + b"AMBE3000F\0") == bytes((START, 0, 11, 0, PRODID)) + b"AMBE3000R\0"
    channel = bytes((START, 0, 11, 1, 1, 0x48)) + b"AMBE3000F"
    assert map_product_reply(channel) == channel, "only the product-ID reply is rewritten"
    split = bytearray(b"\x00\x61\x00\x01\x00")
    assert packets(split) == [] and bytes(split) == b"\x61\x00\x01\x00"
    split.extend(b"\x39\x61")
    assert packets(split) == [bytes((START, 0, 1, 0, READY))] and bytes(split) == b"\x61"
    ratep = bytes((START, 0, 13, 0, 0x0A, 0x01, 0x30, 0x07, 0x63, 0x40, 0, 0, 0, 0, 0, 0, 0x48))
    assert is_configuration(ratep) and not is_configuration(PROBE)
    for bad in ("/dev/sda", "/dev/serial/by-id/../../sda", "/etc/passwd", "/dev/serial/by-id/x y"):
        try:
            valid_device(bad)
            raise AssertionError(f"accepted {bad}")
        except argparse.ArgumentTypeError:
            pass
    valid_device("/dev/serial/by-id/usb-FTDI_FT230X_Basic_UART_DT04SBYM-if00-port0")
    assert parse_speeds("auto") == [460800, 230400]

    # A fake stick on a pseudo-terminal: answers like a DVstick-30, echoes speech.
    with tempfile.TemporaryDirectory() as directory:
        status_path = Path(directory) / "status.json"
        state = {"fake": None, "plugged": True, "answer": True, "writes": []}

        def opener(_device: str) -> int:
            if not state["plugged"]:
                raise StickError("missing")
            master, slave = pty.openpty()
            os.set_blocking(slave, False)
            os.set_blocking(master, False)
            state["fake"] = master
            return slave

        def fake_stick() -> None:
            master = state["fake"]
            if master is None:
                return
            try:
                data = os.read(master, 4096)
            except (BlockingIOError, OSError):
                return
            buffer = bytearray(data)
            for packet in packets(buffer):
                state["writes"].append(packet)
                if not state["answer"]:
                    continue
                if packet == PROBE:
                    os.write(master, bytes((START, 0, 11, 0, PRODID)) + b"AMBE3000F\0")
                elif packet[3] == SPEECH:
                    os.write(master, bytes((START, 0, 11, CHANNEL, 1, 0x48)) + b"\x11" * 9)

        status = Status(status_path, "/dev/serial/by-id/test")
        stick = Stick("/dev/serial/by-id/test", [460800], opener)
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        bridge = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        bridge.bind(("127.0.0.1", 0))
        bridge.settimeout(0.05)
        relay = Relay(stick, server, status)

        def pump(seconds: float) -> list[bytes]:
            received = []
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                fake_stick()
                ready, _, _ = select.select([server] + ([stick.fd] if relay.connected else []), [], [], 0.01)
                if server in ready:
                    data, peer = server.recvfrom(2048)
                    relay.from_bridge(data, peer)
                fake_stick()
                if relay.connected and stick.fd in ready:
                    relay.from_stick()
                try:
                    received.append(bridge.recv(2048))
                except socket.timeout:
                    pass
            return received

        original_probe = Stick.probe

        def pumped_probe(self, timeout=PROBE_TIMEOUT):
            # The fake stick answers only when pumped; do that while probing.
            self.buffer.clear()
            self.write(PROBE)
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                fake_stick()
                for packet in self.read():
                    if product_name(packet):
                        return product_name(packet)
                time.sleep(0.01)
            raise StickError("silent")

        Stick.probe = pumped_probe
        try:
            relay.connect()
            assert relay.connected and json.loads(status_path.read_text())["state"] == "ready"
            assert json.loads(status_path.read_text())["product"] == "AMBE3000F"
            address = server.getsockname()
            bridge.sendto(PROBE, address)
            replies = pump(0.3)
            assert bytes((START, 0, 11, 0, PRODID)) + b"AMBE3000R\0" in replies, replies
            bridge.sendto(ratep, address)
            pump(0.1)
            assert relay.configuration == {0x0A: ratep}
            speech = bytes((START, 0, 3, SPEECH, 0, 0, 0))
            bridge.sendto(speech, address)
            assert any(r[3] == CHANNEL for r in pump(0.3)), "speech did not reach the bridge"

            # Unplugged: plain message, then a replug restores the rate config.
            state["plugged"] = False
            os.close(state["fake"])
            state["fake"] = None
            relay.from_stick()
            assert not relay.connected and json.loads(status_path.read_text())["state"] == "missing"
            state["plugged"] = True
            state["writes"].clear()
            relay.connect()
            pump(0.1)
            assert relay.connected and ratep in state["writes"], "configuration was not restored"
            assert json.loads(status_path.read_text())["state"] == "ready"

            # Plugged in but silent.
            os.close(state["fake"])
            state["answer"] = False
            relay.lost(StickError("missing"))
            relay.connect()
            assert not relay.connected and json.loads(status_path.read_text())["state"] == "silent"
            assert "not answering" in json.loads(status_path.read_text())["message"]
        finally:
            Stick.probe = original_probe
            server.close()
            bridge.close()
    print("AMBE USB server self-test: PASS")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--device", type=valid_device)
    parser.add_argument("--speed", type=parse_speeds, default=[460800, 230400])
    parser.add_argument("--port", type=int)
    parser.add_argument("--status", type=Path)
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return
    if not args.device or not args.port or not 1024 <= args.port <= 65535:
        parser.error("--device and --port are required")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", args.port))
    status = Status(args.status, args.device)
    status.set("starting")
    Relay(Stick(args.device, args.speed), sock, status).run()


if __name__ == "__main__":
    main()
