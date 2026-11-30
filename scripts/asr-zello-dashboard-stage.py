#!/usr/bin/env python3
"""Compose staged ASR Zello dashboard feeds from protocol and real PCM evidence.

Experimental only: caller must use a private scratch directory, never the
live web root. PCM evidence and WS stream evidence are independently sampled;
no claim of reliable attribution through an arbitrary decoder backlog.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import stat
import tempfile
import time


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


class Stage:
    def __init__(self, directory, wall=time.time):
        self.path = Path(directory).absolute()
        info = self.path.lstat()
        if (self.path.resolve() != self.path or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("stage requires a private owned directory")
        self.wall = wall
        self.recent = {}
        self.events = []
        self.last_user = ""
        self.active = None
        self.started = self.last_pcm = 0.0
        self.last_key = None
        self.await_unkey = False
        self.last_relay_ms = 0
        self.was_relay = False
        self.session = None

    def fresh(self, value, now, max_age):
        return number(value) and 0 <= now-value < max_age

    def atomic(self, name, data):
        fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=self.path)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, separators=(",", ":"), allow_nan=False)
            os.replace(tmp, self.path / name)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def end(self):
        if self.active is not None:
            name = self.active
            self.events.insert(0, {"name": name, "epoch": self.last_pcm,
                "duration_seconds": max(0.0, self.last_pcm - self.started + .02)})
            self.events = self.events[:500]
            self.active = None

    def update(self, snapshot, pcm, inbound_keyed, outbound_keyed):
        now = self.wall()
        if not isinstance(snapshot, dict):
            snapshot = {}
        session = snapshot.get("session")
        ready = (snapshot.get("channelReady") is True
                 and snapshot.get("policyValid") is True
                 and isinstance(session, str) and bool(session)
                 and self.fresh(snapshot.get("sampleEpoch"), now, .75))
        if session != self.session:
            self.end()
            self.session = session
            self.last_key = None
            self.await_unkey = bool(inbound_keyed)
        stream = snapshot.get("streamId")
        generation = snapshot.get("streamGeneration")
        name = snapshot.get("forwardedStreamSender")
        named = (ready and snapshot.get("ambiguous") is False
                 and type(stream) is int and type(generation) is int
                 and isinstance(name, str) and 0 < len(name) <= 120
                 and not any(ord(c) < 32 for c in name))
        key = (session, generation, stream, name) if named else None
        # Refuse re-attribution after a stream transition if PCM is still
        # keyed. Wait for an observed unkey before trusting a new generation.
        if key != self.last_key:
            if self.last_key is not None and inbound_keyed:
                self.await_unkey = True
            self.end()
            self.last_key = key
        if not inbound_keyed:
            self.await_unkey = False
        in_epoch = pcm.get("inboundAudioEpoch")
        correlated = (key is not None and not self.await_unkey
                      and inbound_keyed and self.fresh(in_epoch, now, .35)
                      and number(pcm.get("inboundAudioRms")))
        if correlated:
            if self.active != name:
                self.end()
                self.active = name
                self.started = in_epoch
            self.last_pcm = in_epoch
            self.last_user = name
            self.recent[name] = in_epoch
        elif self.active is not None and (
                not ready or not inbound_keyed or key is None
                or self.await_unkey
                or not self.fresh(self.last_pcm, now, .35)):
            self.end()

        self.recent = {n: t for n, t in self.recent.items()
                       if self.fresh(t, now, 86400)}
        rows = [{"name": n, "last_tx_epoch": t, "last_seen_epoch": t}
                for n, t in sorted(self.recent.items(), key=lambda x: -x[1])[:500]]
        self.recent = {r["name"]: r["last_tx_epoch"] for r in rows}
        self.events = [e for e in self.events if self.fresh(e["epoch"], now, 86400)]

        relay = ready and outbound_keyed and self.fresh(pcm.get("outboundAudioEpoch"), now, .35)
        if relay or self.was_relay != relay:
            self.last_relay_ms = int(now*1000)
        self.was_relay = relay
        levels = {}
        for direction in ("inbound", "outbound"):
            epoch = pcm.get(direction+"AudioEpoch")
            valid = ready and self.fresh(epoch, now, .75)
            for kind in ("Peak", "Rms"):
                value = pcm.get(direction+"Audio"+kind)
                levels[direction+"Audio"+kind] = min(32768, max(0, value)) if valid and number(value) else 0
            levels[direction+"AudioEpoch"] = epoch if valid else 0
        self.atomic("status.json", {"epoch": int(now), "state": "online" if ready else "unknown",
                                    "channelReady": ready})
        self.atomic("zello-talkers.json", {"active": self.active is not None,
                    "current_user": self.active or "", "last_user": self.last_user,
                    "recent_users": rows, "tx_events": self.events})
        self.atomic("zello-relay.json", {"active": relay, "updated_epoch_ms": self.last_relay_ms})
        self.atomic("audio-meter.json", levels)
