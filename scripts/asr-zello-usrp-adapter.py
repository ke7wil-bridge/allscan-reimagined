#!/usr/bin/env python3
"""Independent experimental PCM16/USRP adapter for the external Zello runtime.

No imports from the external runtime. Two connected IPv4 UDP sockets, each
bound to its own endpoint, accept datagrams only from the configured peer.
The caller supplies a fail-closed readiness predicate; this module does not
infer Zello identity or authentication from PCM. Not a production service.
"""
from __future__ import annotations

import math
import socket
import struct
import time

HEADER = struct.Struct("!4s7I")
PCM = struct.Struct("<160h")


def gain_factor(db):
    if (type(db) not in (float, int) or not math.isfinite(db)
            or not -20 <= db <= 12):
        raise ValueError("gain outside -20 to +12 dB")
    return 10 ** (db / 20)


def parse_voice(packet):
    if len(packet) not in (HEADER.size, HEADER.size + PCM.size):
        raise ValueError("USRP voice length")
    magic, seq, mem, ptt, tg, kind, mux, reserved = HEADER.unpack_from(packet)
    if magic != b"USRP" or kind != 0 or ptt not in (0, 1):
        raise ValueError("USRP voice header")
    if len(packet) != HEADER.size + ptt * PCM.size:
        raise ValueError("USRP PTT length mismatch")
    return bool(ptt), packet[HEADER.size:]


def make_voice(seq, samples=None):
    return HEADER.pack(b"USRP", seq & 0xffffffff, 0, int(samples is not None),
                       0, 0, 0, 0) + (b"" if samples is None else samples)


def apply_gain(samples, factor):
    values = [max(-32768, min(32767, round(n * factor)))
              for n in PCM.unpack(samples)]
    return PCM.pack(*values), max(map(abs, values)), sum(n*n for n in values)


class Direction:
    def __init__(self, gain_db, send, *, timeout=.35, clock=time.monotonic,
                 wall=time.time):
        if not .1 <= timeout <= 1:
            raise ValueError("invalid unkey watchdog")
        self.factor = gain_factor(gain_db)
        self.send, self.clock, self.wall = send, clock, wall
        self.timeout = timeout
        self.sequence = 0
        self.keyed = False
        self.last = None
        self.peak = self.count = self.squares = 0
        self.epoch = 0.0

    def emit(self, samples=None):
        self.sequence = (self.sequence + 1) & 0xffffffff
        self.send(make_voice(self.sequence, samples))

    def stop(self):
        if self.keyed:
            try:
                self.emit()
            except (BlockingIOError, ConnectionRefusedError, FileNotFoundError):
                pass
            finally:
                self.keyed = False
        self.last = None

    def tick(self, ready):
        if self.keyed and (not ready or self.clock() - self.last >= self.timeout):
            self.stop()

    def receive(self, packet, ready):
        self.tick(ready)
        if not ready:
            return False
        try:
            keyed, pcm = parse_voice(packet)
        except ValueError:
            return False
        if not keyed:
            self.stop()
            return True
        pcm, peak, squares = apply_gain(pcm, self.factor)
        try:
            self.emit(pcm)
        except (BlockingIOError, ConnectionRefusedError, FileNotFoundError):
            self.stop()
            return False
        self.keyed = True
        self.last = self.clock()
        self.epoch = self.wall()
        self.peak = max(self.peak, peak)
        self.squares += squares
        self.count += 160
        return True

    def meter(self, prefix):
        output = {prefix + "AudioPeak": self.peak,
                  prefix + "AudioRms": math.sqrt(self.squares / self.count) if self.count else 0.0,
                  prefix + "AudioEpoch": self.epoch if self.count else 0.0}
        self.peak = self.squares = self.count = 0
        return output


class Relay:
    """Pump explicitly connected sockets; no network discovery or packet capture."""
    def __init__(self, asl, zello, ready, *, inbound_db=0, outbound_db=0,
                 clock=time.monotonic, wall=time.time):
        self.asl, self.zello, self.ready = asl, zello, ready
        self.outbound = Direction(outbound_db, zello.send, clock=clock, wall=wall)
        self.inbound = Direction(inbound_db, asl.send, clock=clock, wall=wall)

    def allowed(self):
        try:
            return self.ready() is True
        except Exception:
            return False

    def pump(self, limit=32):
        ready = self.allowed()
        for source, direction in ((self.asl, self.outbound),
                                  (self.zello, self.inbound)):
            direction.tick(ready)
            for _ in range(limit):
                try:
                    packet = source.recv(2048)
                except (BlockingIOError, ConnectionRefusedError):
                    break
                direction.receive(packet, self.allowed())

    def meter(self):
        return {**self.inbound.meter("inbound"), **self.outbound.meter("outbound")}

    def close(self):
        try:
            self.inbound.stop()
        finally:
            self.outbound.stop()


def connected_socket(local, peer):
    # Namespace design and endpoint ownership are deployment prerequisites.
    # This lab API accepts only explicitly configured numeric IPv4 addresses.
    socket.inet_pton(socket.AF_INET, local[0])
    socket.inet_pton(socket.AF_INET, peer[0])
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(local)
        sock.connect(peer)
        sock.setblocking(False)
        return sock
    except Exception:
        sock.close()
        raise
