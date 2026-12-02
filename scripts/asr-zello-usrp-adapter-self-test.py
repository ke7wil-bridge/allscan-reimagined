#!/usr/bin/env python3
"""Real local UDP sockets, synthetic 8 kHz PCM; no radios or credentials."""
import math
from pathlib import Path
import runpy
import socket
import struct

m = runpy.run_path(str(Path(__file__).with_name("asr-zello-usrp-adapter.py")))
make, parse = m["make_voice"], m["parse_voice"]
now = [100.0]
online = [True]

def bound():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(.1)
    return s

def receive(peer):
    return parse(peer.recv(2048))

def quiet(peer):
    try:
        peer.recv(2048)
    except TimeoutError:
        return
    raise AssertionError("unexpected USRP frame")

with bound() as asl, bound() as zello, bound() as rogue:
    with m["connected_socket"](("127.0.0.1", 0), asl.getsockname()) as a, \
         m["connected_socket"](("127.0.0.1", 0), zello.getsockname()) as z:
        relay = m["Relay"](a, z, lambda: online[0], inbound_db=6.5,
                           outbound_db=-3.5, clock=lambda: now[0],
                           wall=lambda: 1000+now[0])
        pcm = struct.pack("<160h", *([1000, -1000] * 80))
        # Wrong source and malformed packet cannot key the other leg.
        rogue.sendto(make(1, pcm), a.getsockname())
        asl.sendto(b"not USRP", a.getsockname())
        relay.pump()
        quiet(zello)
        asl.sendto(make(1, pcm), a.getsockname())
        zello.sendto(make(1, pcm), z.getsockname())
        relay.pump()
        assert receive(zello) == (True, struct.pack("<160h", *([668, -668]*80)))
        assert receive(asl) == (True, struct.pack("<160h", *([2113, -2113]*80)))
        levels = relay.meter()
        assert levels["inboundAudioPeak"] == 2113
        assert math.isclose(levels["inboundAudioRms"], 2113)
        assert levels["outboundAudioPeak"] == 668
        assert levels["outboundAudioEpoch"] == 1100
        assert relay.meter()["inboundAudioEpoch"] == 0
        # Saturation rather than wrap, and weighted RMS across both frames.
        loud = struct.pack("<160h", *([30000, -30000]*80))
        zello.sendto(make(2, pcm), z.getsockname())
        zello.sendto(make(3, loud), z.getsockname())
        relay.pump()
        receive(asl)
        assert receive(asl) == (True, struct.pack("<160h", *([32767, -32768]*80)))
        levels = relay.meter()
        assert levels["inboundAudioPeak"] == 32768
        assert math.isclose(levels["inboundAudioRms"],
                            math.sqrt((2*2113**2+32767**2+32768**2)/4))
        # Explicit EOT; watchdog generates exactly one EOT if source vanishes.
        asl.sendto(make(2), a.getsockname())
        relay.pump()
        assert receive(zello) == (False, b"")
        now[0] += .4
        relay.pump()
        assert receive(asl) == (False, b"")
        relay.pump()
        quiet(asl)
        # Readiness loss forces both directions unkey and rejects new voice.
        zello.sendto(make(4, pcm), z.getsockname())
        asl.sendto(make(3, pcm), a.getsockname())
        relay.pump()
        receive(asl)
        receive(zello)
        online[0] = False
        asl.sendto(make(4, pcm), a.getsockname())
        zello.sendto(make(5, pcm), z.getsockname())
        relay.pump()
        assert receive(asl) == (False, b"")
        assert receive(zello) == (False, b"")
        quiet(asl)
        quiet(zello)
        relay.close()
for gain in (float("nan"), float("inf"), True, 13, -21):
    try:
        m["gain_factor"](gain)
    except ValueError:
        pass
    else:
        raise AssertionError("invalid gain accepted")
print("ASR independent Zello USRP PCM: duplex UDP, fractional gains, meters and EOT PASS")
