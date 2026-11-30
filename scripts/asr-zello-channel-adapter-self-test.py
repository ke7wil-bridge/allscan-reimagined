#!/usr/bin/env python3
"""Synthetic public-API fixtures; no real credentials, runtime or network."""
import runpy
import struct
from pathlib import Path

Adapter = runpy.run_path(str(Path(__file__).with_name("asr-zello-channel-adapter.py")))["ChannelAdapter"]
now = [100.0]
blocked = set()
a = Adapter("Test", blocked.__contains__, clock=lambda: now[0])

def event(command, **kwargs):
    return a.server_control({"command": command, **kwargs})

def start(sid, name, channel="Test"):
    return event("on_stream_start", stream_id=sid, channel=channel,
                 type="audio", codec="opus", **{"from": name})

def frame(sid):
    return struct.pack("!BII", 1, sid, 0) + b"synthetic"

def login():
    a.client_control({"command": "logon", "seq": 1, "password": "not-retained"})
    assert a.server_control({"seq": 1, "success": True})
    assert not a.ready()
    event("on_channel_status", channel="Test", status="online")
    assert a.ready()

assert not a.ready()
assert not start(4, "ALICE")
login()
assert not start(4, "ALICE", "Other")
assert a.server_audio(frame(123))[0] is False
assert start(4, "ALICE")
assert a.current_talker() is None
assert a.server_audio(frame(4)) == (True, [])
assert a.current_talker() == "ALICE"
blocked.add("ALICE")
assert a.server_audio(frame(4)) == (False, [{"command": "on_stream_stop", "stream_id": 4}])
assert a.current_talker() is None
assert a.server_audio(frame(4)) == (False, [])
assert not event("on_stream_stop", stream_id=4)
assert not start(5, "ALICE")
assert start(6, "ALICE2")
assert a.server_audio(frame(6))[0]
blocked.clear()
assert not a.server_audio(frame(5))[0]  # no mid-stream unmute
assert event("on_stream_stop", stream_id=6)
assert a.current_talker() is None
assert start(7, "BOB")
assert start(8, "CAROL")
assert a.server_audio(frame(7))[0]
assert a.server_audio(frame(8))[0]
assert a.current_talker() is None  # overlapping identities not guessed
event("on_channel_status", channel="Test", status="offline")
assert not a.ready() and not a.streams
login()
assert start(9, "DAN")
assert a.server_audio(frame(9))[0]
now[0] += 66
assert not a.ready()
assert a.server_audio(frame(9)) == (False, [{"command": "on_stream_stop", "stream_id": 9}])
a.disconnect()
assert a.last_talker is None and not a.ready()
a.client_control({"command": "logon", "seq": 7})
a.server_control({"seq": 8, "success": True})
event("on_channel_status", channel="Test", status="online")
assert not a.ready()
a.server_control({"seq": 7, "error": "authentication rejected"})
assert not a.ready()
print("ASR Zello public Channel API adapter synthetic self-test: PASS")
