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


PHASES = frozenset(("awaiting_client","connecting_upstream","upstream_connect_failed",
                    "awaiting_logon","invalid_logon","awaiting_auth_response","auth_rejected",
                  "auth_not_authorized","auth_missing_parameters","auth_server_error",
                  "auth_channel_limit","auth_unknown_error","auth_unexpected_response",
                    "awaiting_channel","channel_status_mismatch","channel_configuration_rejected",
                    "channel_error","channel_offline","channel_status_invalid",
                    "channel_invalid_password","channel_not_authorized","channel_not_found",
                    "channel_not_ready","channel_server_error","channel_server_closed","channel_kicked",
                    "local_closed_before_ready","upstream_closed_before_ready",
                    "local_closed_after_ready","upstream_closed_after_ready",
                    "upstream_pong_timeout","upstream_liveness_expired",
                    "channel_wait_timeout","relay_task_failed","policy_invalid","ready","disconnected","relay_failed"))


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


class Stage:
    def __init__(self, directory, wall=time.time, *, publish_directory=None):
        self.path = Path(directory).absolute()
        info = self.path.lstat()
        if (self.path.resolve() != self.path or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("stage requires a private owned directory")
        self.publish_directory = None
        if publish_directory is not None:
            publish = Path(publish_directory).absolute()
            info = publish.lstat()
            if (publish.resolve() != publish or not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.geteuid() or info.st_mode & 0o027
                    or not info.st_mode & stat.S_ISGID):
                raise ValueError("publication requires owned setgid directory, group read only")
            if publish == self.path or self.path in publish.parents:
                raise ValueError("publication must be separate from private history")
            self.publish_directory = publish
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
        self.history_dirty = False
        self.restore_history()
        # Invalidate live state immediately on restart, regardless of prior
        # files. Only completed evidence may be restored.
        self.update({}, {}, False, False)

    @staticmethod
    def valid_name(name):
        return (isinstance(name, str) and 0 < len(name) <= 120
                and bool(name.strip()) and not any(ord(c) < 32 for c in name))

    def restore_history(self):
        now = self.wall()
        path = self.path / "history.json"
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
                info = os.fstat(f.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_nlink != 1 or info.st_mode & 0o077
                        or info.st_size > 512 * 1024):
                    raise ValueError("unsafe history")
                data = json.loads(f.read(512 * 1024 + 1))
            if not isinstance(data, dict) or data.get("schema") != 1:
                raise ValueError("invalid history")
            events = data.get("events")
            if not isinstance(events, list) or len(events) > 500:
                raise ValueError("invalid history events")
            for event in events:
                if not isinstance(event, dict) or set(event) != {"name", "epoch", "duration_seconds"}:
                    raise ValueError("invalid history event")
                if (not self.valid_name(event["name"]) or not number(event["epoch"])
                        or not number(event["duration_seconds"])
                        or not 0 <= event["duration_seconds"] <= 86400):
                    raise ValueError("invalid history fields")
            self.events = sorted((e for e in events if self.fresh(e["epoch"], now, 86400)),
                                 key=lambda e: -e["epoch"])
            for event in self.events:
                name, epoch = event["name"], event["epoch"]
                self.recent[name] = max(epoch, self.recent.get(name, 0))
            self.last_user = self.events[0]["name"] if self.events else ""
            self.history_dirty = len(self.events) != len(events)
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, UnicodeError):
            # Never restore live state or guess history from corrupt files.
            # Replace invalid state atomically on the next update.
            self.history_dirty = True

    def fresh(self, value, now, max_age):
        return number(value) and 0 <= now-value < max_age

    def atomic(self, name, data, *, durable=False, public=False):
        directory = self.publish_directory if public else self.path
        fd, tmp = tempfile.mkstemp(prefix=".stage-", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, separators=(",", ":"), allow_nan=False)
                if public:
                    os.fchmod(f.fileno(), 0o640)
                if durable:
                    f.flush()
                    os.fsync(f.fileno())
            os.replace(tmp, directory / name)
            if durable:
                fd_dir = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd_dir)
                finally:
                    os.close(fd_dir)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def end(self):
        if self.active is not None:
            name = self.active
            self.events.insert(0, {"name": name, "epoch": self.last_pcm,
                "duration_seconds": max(0.0, self.last_pcm - self.started + .02)})
            self.events = self.events[:500]
            self.history_dirty = True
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
                 and self.valid_name(name))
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
        old_count = len(self.events)
        self.events = [e for e in self.events if self.fresh(e["epoch"], now, 86400)]
        if self.history_dirty or len(self.events) != old_count:
            self.atomic("history.json", {"schema": 1, "events": self.events}, durable=True)
            self.history_dirty = False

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
        phase = snapshot.get("phase")
        # Last observed diagnostic phase is not a readiness assertion.
        # Keep a one-shot error visible long enough for installer polling.
        if not isinstance(phase,str) or phase not in PHASES or not self.fresh(snapshot.get("sampleEpoch"), now, 60):
            phase = "no_fresh_proxy_evidence"
        if phase == "ready" and not ready:
            phase = "no_fresh_proxy_evidence"
        history = snapshot.get("phaseHistory")
        observed = []
        if (isinstance(history, list) and len(history) <= 64
                and self.fresh(snapshot.get("sampleEpoch"), now, 60)):
            observed = sorted({v for v in history if isinstance(v, str) and v in PHASES})
        status = {"epoch": int(now), "state": "online" if ready else "unknown",
                  "channelReady": ready, "qualificationPhase": phase,
                  "qualificationObserved": observed}
        talkers = {"active": self.active is not None,
                   "current_user": self.active or "", "last_user": self.last_user,
                   "recent_users": rows, "tx_events": self.events}
        relay_state = {"active": relay, "updated_epoch_ms": self.last_relay_ms}
        self.atomic("status.json", status)
        self.atomic("zello-talkers.json", talkers)
        self.atomic("zello-relay.json", relay_state)
        self.atomic("audio-meter.json", levels)
        if self.publish_directory is not None:
            self.atomic("external-dashboard.json", {"schema": 1, "sampleEpoch": now,
                        "status": status, "talkers": talkers, "relay": relay_state,
                        "pcm": levels}, public=True)
