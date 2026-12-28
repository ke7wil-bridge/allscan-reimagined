#!/usr/bin/env python3
"""Zello Kick mutes the talker for one minute, not one transmission (#134).

Zello channels have no remote disconnect, so ASR's Zello Kick is a mute on
this bridge. It must cover every transmission inside the hold (a hot mic keys
up again at once) and lift on its own afterwards. Earlier releases installed
a one-shot mute; the patch upgrades that in place.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("zello_patch", ROOT / "scripts/asr-zello-session-patch.py")
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


# The anchors the real asl-zello-bridge source carries after ASR's ban patch.
BRIDGE = '''import json
import os
import time


def _ke7wil_clean_talker_name(user):
    return str(user or "").strip()


def _ke7wil_zello_is_banned(user):
    return False

# KE7WIL safe Zello stream debug export
def on_start(user):
    if _ke7wil_zello_is_banned(user):
        return "suppressed"


def on_audio(self):
    if _ke7wil_zello_is_banned(self._talk_user):
        return "suppressed"


def on_stop(self, user):
                                            self._zello_ptt.clear()
                                            # Drop any decoded PCM left from the completed Zello transmission.
'''

fresh = patch.patch_text(BRIDGE)
check("ZELLO_KICK_HOLD_SECONDS" in fresh and "_ke7wil_zello_clear_kick(user)" in fresh, "fresh patch incomplete")
check(patch.patch_text(fresh) == fresh, "patch is not idempotent")

# A bridge patched by an earlier release (one-shot Kick) is upgraded in place.
legacy = fresh.replace(patch.HELPERS, patch.LEGACY_HELPERS, 1)
check("ZELLO_KICK_HOLD_SECONDS" not in legacy, "legacy fixture still has the hold")
upgraded = patch.patch_text(legacy)
check("ZELLO_KICK_HOLD_SECONDS = 60" in upgraded and patch.TIMED_ACTIVE in upgraded
      and patch.LEGACY_ACTIVE not in upgraded, "earlier one-shot Kick was not upgraded to the one-minute mute")
check(patch.patch_text(upgraded) == upgraded, "upgrade is not idempotent")
# Installers rewrite the kicks-file default; the upgrade must not depend on it.
relocated = legacy.replace("/var/lib/allscan-reimagined/admin/asr-zello-kicks.json", "/run/example/asr-zello-kicks.json")
moved = patch.patch_text(relocated)
check(patch.TIMED_ACTIVE in moved and "/run/example/asr-zello-kicks.json" in moved, "upgrade failed on a relocated kicks file")

with tempfile.TemporaryDirectory() as tmp:
    kicks = Path(tmp) / "asr-zello-kicks.json"
    os.environ["ZELLO_SESSION_KICKS"] = str(kicks)
    os.environ.pop("ZELLO_KICK_HOLD_SECONDS", None)
    namespace: dict = {}
    exec(compile(fresh, "patched-zello-bridge", "exec"), namespace)
    check(namespace["ZELLO_KICK_HOLD_SECONDS"] == 60, "Zello Kick hold is not one minute")
    is_kicked, clear = namespace["_ke7wil_zello_is_kicked"], namespace["_ke7wil_zello_clear_kick"]

    now = time.time()
    kicks.write_text(json.dumps({"schema": 1, "sessions": {"KE7WIL": {"actor": "test", "createdAt": int(now) - 5}}}))
    check(is_kicked("ke7wil"), "kicked talker was not muted")
    clear("KE7WIL")  # the first muted transmission ends
    check(is_kicked("KE7WIL"), "mute ended after one transmission instead of one minute")
    check(not is_kicked("W1AW"), "another talker was muted")

    kicks.write_text(json.dumps({"schema": 1, "sessions": {"KE7WIL": {"actor": "test", "createdAt": int(now) - 61}}}))
    check(not is_kicked("KE7WIL"), "mute outlived the one-minute hold")
    clear("KE7WIL")
    check(json.loads(kicks.read_text())["sessions"] == {}, "an ended mute was not cleaned up")
# #319: encoded identity is used solely by Zello Kick, not global rule parsing.
spec2 = importlib.util.spec_from_file_location("global_ban", ROOT / "scripts/asr-global-ban.py")
policy = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(policy)
token = policy.ZELLO_KICK_TOKEN_PREFIX + "TAURUS 78".encode("ascii").hex().upper()
check(policy.decode_zello_kick_identity(token) == "TAURUS 78", "exact spaced name lost")
for name in ("@NET OP", "TAURUS #78", "USER+ONE:2"):
    encoded = policy.ZELLO_KICK_TOKEN_PREFIX + name.encode("ascii").hex().upper()
    check(policy.decode_zello_kick_identity(encoded) == name, "supported runtime punctuation lost")

for invalid in ("TAURUS 78", policy.ZELLO_KICK_TOKEN_PREFIX + "00", policy.ZELLO_KICK_TOKEN_PREFIX + "2A", policy.ZELLO_KICK_TOKEN_PREFIX + "FF", "TAURUS*"):
    try:
        policy.decode_zello_kick_identity(invalid)
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe Zello Kick target accepted: " + invalid)
with tempfile.TemporaryDirectory() as tmp:
    policy.ZELLO_TALKERS = str(Path(tmp) / "talkers.json")
    policy.ZELLO_KICKS = str(Path(tmp) / "kicks.json")
    policy.AUDIT_LOG = str(Path(tmp) / "audit.jsonl")
    now = int(time.time())
    Path(policy.ZELLO_TALKERS).write_text(json.dumps({"active": False, "recent_users": [{"name":"TAURUS 78","last_seen_epoch":now},{"name":"TAURUS","last_seen_epoch":now}]}))
    policy.write_zello_kick(policy.decode_zello_kick_identity(token), "fixture")
    state = json.loads(Path(policy.ZELLO_KICKS).read_text())
    check(set(state["sessions"]) == {"TAURUS 78"}, "Kick targeted a different identity")
    os.environ["ZELLO_SESSION_KICKS"] = policy.ZELLO_KICKS
    namespace = {}
    exec(compile(fresh, "patched-zello-bridge", "exec"), namespace)
    check(namespace["_ke7wil_zello_is_kicked"]("Taurus 78"), "spaced target not muted")
    namespace["_ke7wil_zello_clear_kick"]("Taurus 78")
    check(namespace["_ke7wil_zello_is_kicked"]("Taurus 78"), "rekey ended hold")
    check(not namespace["_ke7wil_zello_is_kicked"]("TAURUS"), "prefix neighbor incorrectly muted")
# The isolated runtime never writes the legacy talker file. Kick must use the
# snapshot the dashboard shows, and the runtime's own policy must then mute.
proxy_spec = importlib.util.spec_from_file_location("zello_proxy", ROOT / "scripts/asr-zello-channel-proxy.py")
proxy = importlib.util.module_from_spec(proxy_spec)
sys.modules["zello_proxy"] = proxy
proxy_spec.loader.exec_module(proxy)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp); root.chmod(0o755)
    policy.CONFIG = str(root / "config.json")
    policy.ZELLO_TALKERS = str(root / "missing-legacy.json")
    policy.ZELLO_KICKS = str(root / "asr-zello-kicks.json")
    policy.AUDIT_LOG = str(root / "audit.jsonl")
    snapshot = root / "zello-dashboard.json"
    policy.ZELLO_SNAPSHOTS = (str(root / "absent" / "external-dashboard.json"), str(snapshot))
    Path(policy.CONFIG).write_text(json.dumps({"bridges": [
        {"id": "zello", "mode": "zello", "zelloRuntimeProfile": "external-isolated-v1"}]}))
    now = int(time.time())
    content = json.dumps({"schema": 1, "sampleEpoch": time.time(), "talkers": {
        "active": True, "current_user": "Test_N0CALL",
        "recent_users": [{"name": "Test_N0CALL", "last_tx_epoch": now - 5}]}})
    snapshot.write_text(content); snapshot.chmod(0o644)
    policy.write_zello_kick("TEST_N0CALL", "fixture")
    check(snapshot.read_text() == content, "Kick rewrote the runtime's own snapshot")
    (root / "global-bans.list").write_text("")
    clock = [now + 1.0]
    enforcement = proxy.Policy(root, clock=lambda: clock[0])
    enforcement.refresh()
    check(enforcement.blocked("Test_N0CALL"), "isolated runtime did not mute the kicked talker")
    check(not enforcement.blocked("Test_N0CALL2"), "isolated runtime muted another talker")
    clock[0] = now + 62.0
    check(not enforcement.blocked("Test_N0CALL"), "isolated mute outlived one minute")
    for unsafe in (lambda: snapshot.chmod(0o666), snapshot.unlink):
        unsafe()
        try:
            policy.write_zello_kick("TEST_N0CALL", "fixture")
        except RuntimeError:
            pass
        else:
            raise AssertionError("Kick used an unsafe or missing isolated snapshot")
# #319: exact-name ban checks are independent of the Kick hold and radio rules.
with tempfile.TemporaryDirectory() as tmp:
    policy.CONFIG = str(Path(tmp) / "missing-config.json")
    policy.ZELLO_EXACT_BANS = str(Path(tmp) / "asr-zello-exact-bans.json")
    os.environ["ZELLO_SESSION_KICKS"] = str(Path(tmp) / "kicks.json")
    now = int(time.time())
    rules = policy.change_zello_exact_ban({}, "ban", "TAURUS 78", "15m", now)
    policy.write_zello_exact_bans(rules)
    namespace = {}
    exec(compile(fresh, "patched-zello-bridge", "exec"), namespace)
    exact = namespace["_ke7wil_zello_is_exact_banned"]
    check(exact("Taurus 78"), "exact Zello name was not banned")
    check(not exact("TAURUS"), "radio identity was accidentally banned")
    check(not exact("TAURUS 79"), "neighboring name was accidentally banned")
    check(namespace["on_start"]("Taurus 78") == "suppressed", "exact ban failed at stream start")
    from types import SimpleNamespace
    check(namespace["on_audio"](SimpleNamespace(_talk_user="Taurus 78")) == "suppressed", "exact ban failed during stream")
    check(namespace["on_audio"](SimpleNamespace(_talk_user="Taurus 79")) is None, "unrelated stream blocked")
    policy.write_zello_exact_bans({"TAURUS 78": {"createdAt": now-901, "expiresAt": now-1}})
    check(not exact("Taurus 78"), "expired exact-name ban still suppresses audio")
    policy.write_zello_exact_bans(policy.change_zello_exact_ban(rules, "unban", "TAURUS 78"))
    check(not exact("Taurus 78"), "exact-name unban did not take effect")
    # A source with the prior timed Kick patch upgrades without adding duplicate helpers.
    previous = fresh.replace(patch.EXACT_BAN_HELPER, "", 1)
    for target in ("user", "self._talk_user"):
        previous = previous.replace(f" or _ke7wil_zello_is_exact_banned({target})", "")
    upgraded_exact = patch.patch_text(previous)
    check(upgraded_exact.count("def _ke7wil_zello_is_exact_banned(user):") == 1, "exact-ban upgrade failed")
    check(patch.patch_text(upgraded_exact) == upgraded_exact, "exact-ban upgrade not idempotent")
# Simulate the actual managed read-only mount: open(O_RDWR|O_CREAT) fails,
# but the atomically published snapshot remains readable. Never mutate it.
from unittest.mock import patch as mock_patch
import errno
with tempfile.TemporaryDirectory() as tmp:
    kicks = Path(tmp) / "asr-zello-kicks.json"
    os.environ["ZELLO_SESSION_KICKS"] = str(kicks)
    namespace = {}
    exec(compile(fresh, "patched-zello-bridge", "exec"), namespace)
    now = int(time.time())
    def publish(created):
        pending = kicks.with_suffix(".pending")
        pending.write_text(json.dumps({"schema": 1, "sessions": {"JOSH_QA": {"createdAt": created}}}))
        os.replace(pending, kicks)
    publish(now)
    original = kicks.read_bytes()
    with mock_patch("os.open", side_effect=OSError(errno.EROFS, "read-only policy")):
        assert namespace["on_start"]("Josh_QA") == "suppressed"
        assert namespace["on_audio"](SimpleNamespace(_talk_user="Josh_QA")) == "suppressed"
        namespace["_ke7wil_zello_clear_kick"]("Josh_QA")
        assert namespace["on_start"]("Josh_QA") == "suppressed"
        assert namespace["on_start"]("Josh_QA2") is None
        assert kicks.read_bytes() == original
        publish(now - 61)
        expired = kicks.read_bytes()
        assert namespace["on_start"]("Josh_QA") is None
        namespace["_ke7wil_zello_clear_kick"]("Josh_QA")
        assert kicks.read_bytes() == expired
        publish(now)
        assert namespace["on_start"]("Josh_QA") == "suppressed"
    previous = fresh.replace(patch.READONLY_LOCK_NEW, patch.READONLY_LOCK_OLD, 1)
    assert patch.patch_text(previous) == fresh
# Accepted activity must be based on actual decoded PCM, never an attempted
# stream start/stop. Exercise the production patch's event-site anchors and
# the actual injected helper with an independent recorder and clock.
import asyncio
activity_source = fresh + "\ndef _ke7wil_write_zello_talker(active, user=None, duration=None):\n    events.append((active, user, duration))\n"
activity_source += """
class ZelloController:
    def __init__(self):
        self._talk_user = "JOSH_QA"
        self._talk_start = None
        self._zello_ptt = SimpleNamespace(clear=lambda: setattr(self, "ptt_cleared", True))
        self._stream_out = self
        self._shutdown = False
        self._asr_rx_stream_id = 73
        self._asr_blocked_stream_id = None
        self._logger = SimpleNamespace(info=lambda message: None)
        self.ptt_cleared = False
        self.clear_count = 0
    async def clear(self):
        self.clear_count += 1
    async def write(self, pcm):
        pass
    def _reset_connection_state(self):
        self._talk_start = None
    def start(self, user):
        _ke7wil_write_zello_talker(True, user)
        self._talk_user = user
        self._talk_start = 1
    def stop(self, user, dur):
        _ke7wil_write_zello_talker(False, user, dur)
        self._talk_start = None
    async def receive(self, pcm, blocked):
                                        while True:
                                            if not blocked:
                                                break
                                            self._zello_ptt.clear()
                                            await self._stream_out.clear()
                                            continue
    async def admitted(self, pcm):
                                        await self._stream_out.write(pcm)
"""
# Make the blocked path terminate after one iteration, just as the actual
# receive loop advances to the next websocket message.
activity_source = activity_source.replace("while True:", "for _ in range(1):")
patched_activity = patch.patch_text(activity_source)
assert patch.patch_text(patched_activity) == patched_activity
assert "_ke7wil_write_zello_talker(True, user)" not in patched_activity
assert "_ke7wil_write_zello_talker(False, user, dur)" not in patched_activity
events = []
ns = {"events": events, "SimpleNamespace": SimpleNamespace, "asyncio": asyncio}
exec(compile(patched_activity, "accepted-activity-fixture", "exec"), ns)
clock = [100.0]
ns["time"] = SimpleNamespace(monotonic=lambda: clock[0])
controller = ns["ZelloController"]()

async def check_activity():
    # Kick/Ban blocks both entire streams and repeated attempts; no history.
    for _ in range(2):
        controller.start("JOSH_QA")
        await controller.receive(b"blocked", True)
        controller.stop("JOSH_QA", 1)
    assert not events
    controller.start("JOSH_QA")
    await controller.admitted(b"")
    assert not events
    await controller.admitted(b"actual PCM")
    clock[0] += 2
    await controller.admitted(b"more PCM")
    assert events == [(True, "JOSH_QA", None)]
    # Applying a rule mid-stream closes only the accepted segment.
    await controller.receive(b"blocked", True)
    assert events[-1] == (False, "JOSH_QA", 2.0)
    await controller.receive(b"blocked", True)
    controller.stop("JOSH_QA", 20)
    assert len(events) == 2
    # Expiry/unban can admit fresh media, then reset closes exactly once.
    controller.start("JOSH_QA")
    await controller.admitted(b"recovered PCM")
    clock[0] += 3
    controller._reset_connection_state()
    controller._reset_connection_state()
    controller.stop("JOSH_QA", 99)
    assert events[2:] == [(True, "JOSH_QA", None), (False, "JOSH_QA", 3.0)]
    # An orphan frame must not manufacture a named talker.
    await controller.admitted(b"orphan")
    assert len(events) == 4

    # A policy written during a keyed stream must end the local bridge leg
    # without waiting for another Zello audio packet.
    controller._talk_user = "JOSH_QA"
    controller._talk_start = 1
    controller._asr_accepted_activity = ("JOSH_QA", clock[0])
    clear_before = controller.clear_count
    controller.ptt_cleared = False
    ns["_ke7wil_zello_is_banned"] = lambda user: user == "JOSH_QA"
    watcher = asyncio.create_task(ns["_ke7wil_zello_moderation_watchdog"](controller))
    await asyncio.sleep(0.08)
    controller._shutdown = True
    await watcher
    assert controller.ptt_cleared and controller.clear_count == clear_before + 1
    assert controller._talk_user is None and controller._talk_start is None
    assert controller._asr_blocked_stream_id == 73
    assert events[-1][0] is False

asyncio.run(check_activity())

# The production layout is guarded structurally: stream-start policy precedes
# talker/PTT state, and binary rejection precedes Opus decode and buffering.
layout = '''class ZelloController:
    def __init__(self):
        self._talk_user = None
        self._talk_start = None

        self._usrp_tx_start = None
    def _reset_connection_state(self):
        self._talk_user = None
        self._talk_start = None
        self._usrp_tx_start = None
    async def run(self):
        self._tasks = [
                asyncio.create_task(self.run_rx()),
                asyncio.create_task(self.monitor()),
                asyncio.create_task(self.run_tx())
            ]
    async def receive(self, msg, data, decoder):
        while True:
            if data['command'] == 'on_stream_start':
                                            user = data.get('from') or data.get('user') or data.get(
                                                'username') or data.get('display_name')
                                            if user:
                                                self._talk_user = str(user)
                                            self._talk_user = user
                                            if _ke7wil_zello_is_banned(user) or _ke7wil_zello_is_kicked(user) or _ke7wil_zello_is_exact_banned(user):
                                                self._zello_ptt.clear()
                                                await self._stream_out.clear()
                                                self._logger.info(f'Suppressed:{user or "Unknown"}')
                                            else:
                                                self._zello_ptt.set()
                                        elif data['command'] == 'on_stream_stop':
                                            _ke7wil_write_zello_stream_debug(data)  # on_stream_stop
            else:
                                        if _ke7wil_zello_is_banned(self._talk_user) or _ke7wil_zello_is_kicked(self._talk_user) or _ke7wil_zello_is_exact_banned(self._talk_user):
                                            _ke7wil_finish_zello_pcm(self)
                                            self._zello_ptt.clear()
                                            await self._stream_out.clear()
                                            continue
                                        self._zello_ptt.set()
                                        data = msg.data[9:]
                                        pcm = decoder.decode(bytearray(data))
                                        await self._stream_out.write(pcm)
'''
guarded = patch.patch_predecode_moderation(layout)
check(guarded.index("if _ke7wil_zello_blocked(user)") < guarded.index("self._talk_user = str(user)"),
      "blocked stream keyed before the policy gate")
check(guarded.index("stream_id == self._asr_blocked_stream_id") < guarded.index("decoder.decode"),
      "blocked binary stream reached the decoder")
check("asyncio.create_task(_ke7wil_zello_moderation_watchdog(self))" in guarded,
      "active-stream moderation watchdog missing")
check("await _ke7wil_reject_zello_stream(self, self._talk_user, stream_id)" in guarded,
      "mid-stream block does not terminate the bridge leg")
check(patch.patch_predecode_moderation(guarded) == guarded,
      "pre-decode moderation patch is not idempotent")
print("Zello accepted-activity moderation self-test: ok")
print("Zello Kick one-minute mute self-test: ok")
