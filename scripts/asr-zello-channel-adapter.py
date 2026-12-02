#!/usr/bin/env python3
"""ASR-owned Zello Channel API control-plane core; no upstream source imports.

Transport must supply frames from a certificate-verified WebSocket session.
This module never opens sockets, stores credentials, decodes audio or writes
third-party code. A transport/USRP integration must qualify live behavior.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct
import time
from typing import Any, Callable

# Protocol contract: https://github.com/zelloptt/zello-channel-api/blob/main/API.md
# JSON control frames; binary audio: type byte, stream ID, packet ID, payload.

@dataclass
class Stream:
    username: str
    announced: bool = False
    suppressed: bool = False
    last_audio: float | None = None


class ChannelAdapter:
    """Track a single authenticated channel and gate incoming voice by stream ID."""

    def __init__(self, channel: str, blocked: Callable[[str], bool],
                 clock: Callable[[], float] = time.monotonic):
        if not channel:
            raise ValueError("channel is required")
        self.channel = channel
        self.blocked = blocked
        self.clock = clock
        self.disconnect()

    def disconnect(self) -> None:
        self.logon_seq: int | None = None
        self.authenticated = False
        self.channel_online = False
        self.last_seen: float | None = None
        self.streams: dict[int, Stream] = {}
        self.last_talker: str | None = None
        self.stream_generation = 0
        self.attribution_ambiguous = False

    @staticmethod
    def stream_id(value: Any) -> bool:
        return type(value) is int and 0 <= value <= 0xffffffff

    def client_control(self, message: dict) -> None:
        # Only keep the request identifier; do not retain logon credentials.
        if message.get("command") == "logon":
            self.disconnect()
            seq = message.get("seq")
            if type(seq) is int and seq >= 0:
                self.logon_seq = seq

    def heartbeat(self) -> None:
        """Call only for actual server frames on the verified connection."""
        self.last_seen = self.clock()

    def ready(self) -> bool:
        return (self.authenticated and self.channel_online
                and self.last_seen is not None
                and 0 <= self.clock() - self.last_seen < 65)

    def health(self) -> dict:
        return {"channelReady": self.ready(),
                "state": "online" if self.ready() else "unknown"}

    def is_blocked(self, username: str) -> bool:
        try:
            return bool(self.blocked(username))
        except Exception:
            # Never route unidentified or unverified audio through moderation.
            return True

    def server_control(self, message: dict) -> bool:
        """Return whether the original JSON event may be forwarded."""
        self.heartbeat()
        command = message.get("command")
        if (self.logon_seq is not None and not command
                and type(message.get("seq")) is int
                and message["seq"] == self.logon_seq):
            self.authenticated = message.get("success") is True and not message.get("error")
            self.logon_seq = None
            if not self.authenticated:
                self.channel_online = False
                self.streams.clear()
            return True
        if command == "on_channel_status" and message.get("channel") == self.channel:
            self.channel_online = message.get("status") == "online" and not message.get("error")
            if not self.channel_online:
                self.streams.clear()
            return True
        if command == "on_stream_start":
            sid, name = message.get("stream_id"), message.get("from")
            if not self.ready() or message.get("channel") != self.channel:
                return False
            if (not self.stream_id(sid) or not isinstance(name, str)
                    or not name.strip() or len(name) > 256
                    or any(ord(c) < 32 for c in name)
                    or message.get("type") != "audio" or message.get("codec") != "opus"):
                return False
            if sid in self.streams or len(self.streams) >= 32:
                return False
            denied = self.is_blocked(name)
            if not denied:
                self.stream_generation += 1
                if any(s.announced and not s.suppressed for s in self.streams.values()):
                    self.attribution_ambiguous = True
            self.streams[sid] = Stream(name, announced=not denied, suppressed=denied)
            return not denied
        if command == "on_stream_stop":
            sid = message.get("stream_id")
            if not self.stream_id(sid):
                return False
            stream = self.streams.pop(sid, None)
            if not any(s.announced and not s.suppressed for s in self.streams.values()):
                self.attribution_ambiguous = False
            return bool(stream and stream.announced)
        return True

    def revoke(self) -> list[dict]:
        """End announced streams now blocked; transport must deliver these EOTs."""
        events = []
        for sid, stream in self.streams.items():
            if not stream.suppressed and (not self.ready() or self.is_blocked(stream.username)):
                stream.suppressed = True
                if stream.announced:
                    events.append({"command": "on_stream_stop", "stream_id": sid})
                    stream.announced = False
        return events

    def server_audio(self, packet: bytes) -> tuple[bool, list[dict]]:
        """Gate audio, returning any EOT events that must precede forwarding."""
        if not self.ready():
            return False, self.revoke()
        if not isinstance(packet, bytes) or len(packet) <= 9 or packet[0] != 1:
            return False, self.revoke()
        self.heartbeat()
        sid = struct.unpack_from("!I", packet, 1)[0]
        stops = self.revoke()
        stream = self.streams.get(sid)
        if not stream or stream.suppressed or not stream.announced:
            return False, stops
        stream.last_audio = self.clock()
        self.last_talker = stream.username
        return True, stops

    def current_talker(self) -> str | None:
        evidence = self.current_stream()
        return evidence[1] if evidence else None

    def current_stream(self):
        if not self.ready() or self.attribution_ambiguous:
            return None
        active = [(sid, s) for sid, s in self.streams.items()
                  if s.announced and not s.suppressed]
        if len(active) != 1:
            return None
        sid, stream = active[0]
        if stream.last_audio is None or not 0 <= self.clock() - stream.last_audio < .5:
            return None
        return sid, stream.username, self.stream_generation
