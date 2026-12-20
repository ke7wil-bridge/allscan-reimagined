#!/usr/bin/env python3
"""Kick/Ban filter between a bridge's gateway and its MMDVM_Bridge (#708).

The gateway (YSFGateway, P25Gateway, NXDNGateway or DStarGateway) and MMDVM_Bridge talk
over two loopback UDP ports. This relay sits on that link: the gateway sends
to --gateway-port, MMDVM_Bridge sends to --mmdvm-port, and the relay passes
each packet on from the matching socket, so both programs still see the peer
address their configuration names. Traffic heading toward AllStar is checked
for the talking station; a kicked or banned station's frames are not passed.
Nothing here touches the reflector, so it works the same on standard, Docker
and VM nodes and with local or public reflectors.
"""
from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import queue
import select
import socket
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
LIBEXEC = Path("/usr/local/libexec/allscan-reimagined")
STREAM_IDLE_SECONDS = 1.0
PENDING_LIMIT = 8


def load_module(name: str, filename: str):
    for directory in (HERE, LIBEXEC, Path("/usr/local/sbin")):
        path = directory / filename
        if path.is_file():
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError(filename)


admin = load_module("asr_kick_admin", "asr_kick_admin.py")


class IdentityLookup:
    """Radio ID to callsign, off the packet path (the ID lists are large)."""

    def __init__(self, mode: str, resolver=None) -> None:
        self.mode, self.cache, self.pending = mode, {}, set()
        self.requests: queue.Queue[int] = queue.Queue()
        self.resolver = resolver
        if self.resolver is None:
            try:
                status = load_module("asr_bridge_status", "asr_bridge_status.py")
                self.resolver = lambda value: status.digital_radio_id_callsign(mode, str(value))
            except (ImportError, OSError, SyntaxError):
                self.resolver = lambda value: ""
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            value = self.requests.get()
            try:
                result = admin.normalize(self.resolver(value) or "")
            except Exception:  # A broken ID list must never stop the relay.
                result = ""
            self.cache[value] = result
            self.pending.discard(value)

    def identities(self, radio_id: int) -> list[str]:
        """The numeric ID always; the callsign once it has been resolved."""
        found = [str(radio_id)]
        if radio_id in self.cache:
            if self.cache[radio_id]:
                found.append(self.cache[radio_id])
        elif radio_id not in self.pending and len(self.pending) < 64:
            self.pending.add(radio_id)
            self.requests.put(radio_id)
        return found


class StreamFilter:
    """Per-protocol decisions for frames travelling gateway -> MMDVM_Bridge."""

    def __init__(self, mode: str, kick: "admin.KickAdmin", lookup: IdentityLookup | None = None) -> None:
        self.mode, self.kick = mode, kick
        self.lookup = lookup if lookup is not None else (IdentityLookup(mode) if mode in {"p25", "nxdn"} else None)
        self.active = False
        self.decision: bool | None = None  # True pass, False drop, None unknown yet
        self.source = 0
        self.talker = ""
        self.last = 0.0
        self.pending: list[bytes] = []

    def _decide(self, radio_id: int, now: float) -> bool:
        self.source = radio_id
        return not self.kick.blocked(self.lookup.identities(radio_id), now)

    def _end(self) -> None:
        self.active, self.decision, self.source, self.pending = False, None, 0, []

    def frames(self, packet: bytes, now: float) -> list[bytes]:
        """Return the frames to deliver now (possibly none, possibly held ones)."""
        if self.active and now - self.last > STREAM_IDLE_SECONDS:
            self._end()
        if self.mode == "ysf":
            return self._ysf(packet, now)
        if self.mode == "p25":
            return self._p25(packet, now)
        if self.mode == "dstar":
            return self._dstar(packet, now)
        return self._nxdn(packet, now)

    def _ysf(self, packet: bytes, now: float) -> list[bytes]:
        # YSFD: [14:24] is the talking radio. [4:14] names a gateway, which a
        # gateway may overwrite with its own callsign, so it is never matched.
        if packet[:4] != b"YSFD" or len(packet) < 35:
            return [packet]
        return [] if self.kick.blocked([admin.normalize(packet[14:24])], now) else [packet]

    def _dstar(self, packet: bytes, now: float) -> list[bytes]:
        # Homebrew repeater protocol: "DSRP", 0x20 header (MY call at
        # [35:43]) or 0x21 voice; [5:7] is the stream id, 0x40 in [7] ends it.
        if len(packet) < 9 or packet[:4] != b"DSRP" or packet[4] not in (0x20, 0x21):
            return [packet]
        stream = int.from_bytes(packet[5:7], "big")
        if packet[4] == 0x20 and len(packet) >= 43:
            self.active, self.source, self.last = True, stream, now
            self.talker = admin.normalize(packet[35:43])
            self.decision = not self.kick.blocked([self.talker], now)
            return [packet] if self.decision else []
        if not self.active or stream != self.source:
            return [packet]  # no header seen for it; nothing to judge
        self.last = now
        allowed = self.decision and not self.kick.blocked([self.talker], now)
        if packet[7] & 0x40:
            self._end()
        return [packet] if allowed else []

    def _stream(self, packet: bytes, now: float, source: int | None, end: bool) -> list[bytes]:
        self.active, self.last = True, now
        if source:
            self.decision = self._decide(source, now)
            held, self.pending = self.pending, []
            out = (held + [packet]) if self.decision else []
        elif self.decision is None:
            # Hold the first few frames until the frame naming the talker
            # arrives, so a refused station's opening syllable is not heard.
            self.pending.append(packet)
            out = []
            if len(self.pending) >= PENDING_LIMIT:
                out, self.pending = self.pending, []
        elif self.decision and self.source:
            # Re-check every frame: a Kick or Ban can land mid-transmission.
            out = [packet] if not self.kick.blocked(self.lookup.identities(self.source), now) else []
        else:
            out = [packet] if self.decision else []
        if end:
            if self.decision is None:
                out, self.pending = self.pending + out, []
            self._end()
        return out

    def _p25(self, packet: bytes, now: float) -> list[bytes]:
        if not packet:
            return [packet]
        kind = packet[0]
        if kind == 0x66 and len(packet) >= 4:  # LDU1 record carrying the source ID
            source = int.from_bytes(packet[1:4], "big")
            return self._stream(packet, now, source or None, False)
        if 0x62 <= kind <= 0x73:
            return self._stream(packet, now, None, False)
        if kind == 0x80:  # terminator
            return self._stream(packet, now, None, True) if self.active else [packet]
        return [packet]

    def _nxdn(self, packet: bytes, now: float) -> list[bytes]:
        # Icom repeater protocol: 102 bytes, "ICOM", NXDN data at [40:73].
        if len(packet) != 102 or packet[:4] != b"ICOM":
            return [packet]
        data = packet[40:73]
        source, end = None, False
        if data[0] in (0x81, 0x83):
            if data[5] == 0x01:
                source = int.from_bytes(data[8:10], "big")
            elif data[5] == 0x08:
                end = True
        elif (data[0] & 0xF0) == 0x90:
            if data[2] == 0x09:
                source = int.from_bytes(data[5:7], "big")
            elif data[2] == 0x08:
                end = True
        if not self.active and source is None and not end and (data[0] & 0xF0) != 0x90:
            return [packet]
        return self._stream(packet, now, source or None, end)


def bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port))
    return sock


def run(args: argparse.Namespace) -> int:
    kick = admin.KickAdmin(args.bridge, args.mode)
    streams = StreamFilter(args.mode, kick)
    from_gateway, from_mmdvm = bind(args.gateway_port), bind(args.mmdvm_port)
    gateway, mmdvm = ("127.0.0.1", args.gateway_local), ("127.0.0.1", args.mmdvm_local)
    print(f"ASR {args.mode.upper()} Kick/Ban filter for {args.bridge}: gateway -> "
          f"{args.gateway_port} -> MMDVM {args.mmdvm_local}; MMDVM -> {args.mmdvm_port} -> "
          f"gateway {args.gateway_local}", flush=True)
    while True:
        kick.poll(healthy=True)
        ready, _, _ = select.select([from_gateway, from_mmdvm], [], [], 0.1)
        now = time.time()
        for current in ready:
            try:
                packet, address = current.recvfrom(4096)
            except OSError:
                continue
            if address[0] != "127.0.0.1":
                continue
            try:
                if current is from_gateway:
                    for frame in streams.frames(packet, now):
                        from_mmdvm.sendto(frame, mmdvm)
                else:
                    from_gateway.sendto(packet, gateway)
            except OSError as exc:  # peer restarting; the next packet retries
                print(f"Relay send failed: {exc}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bridge", required=True)
    parser.add_argument("--mode", required=True, choices=("ysf", "p25", "nxdn", "dstar"))
    for name in ("gateway-port", "mmdvm-port", "gateway-local", "mmdvm-local"):
        parser.add_argument(f"--{name}", type=int, required=True)
    args = parser.parse_args(argv)
    ports = [args.gateway_port, args.mmdvm_port, args.gateway_local, args.mmdvm_local]
    if len(set(ports)) != 4 or not all(1024 <= port <= 65535 for port in ports):
        parser.error("the four relay ports must be distinct UDP ports from 1024 to 65535")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
