#!/usr/bin/env python3
"""Idempotently add ASR Kick enforcement (a one-minute mute) to the Zello bridge."""
from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path


GLOBAL_BAN_CONFIG = r'''ZELLO_GLOBAL_BANS = os.environ.get(
    "ZELLO_GLOBAL_BANS", "/var/lib/allscan-reimagined/admin/global-bans.list"
)'''
LEGACY_GLOBAL_BAN_CONFIGS = (
    'ZELLO_GLOBAL_BANS = "/run/asr-global/' + 'ur' + 'fd.blacklist"',
    'ZELLO_GLOBAL_BANS = "/run/asr-global/global-bans.list"',
    'ZELLO_GLOBAL_BANS = ""',
)


def _patch_global_ban_path(text: str) -> str:
    """Honor the managed policy mount instead of a vendored legacy path."""
    if GLOBAL_BAN_CONFIG in text:
        return text
    matches = [value for value in LEGACY_GLOBAL_BAN_CONFIGS if value in text]
    if len(matches) != 1:
        # Minimal fixtures and older sources can provide the predicate without
        # its storage constant; leave those layouts to their owning test.
        if not matches and "ZELLO_GLOBAL_BANS =" not in text:
            return text
        raise RuntimeError("unsupported Zello source: Global Ban path changed")
    return text.replace(matches[0], GLOBAL_BAN_CONFIG, 1)


HELPERS = r'''
ZELLO_SESSION_KICKS = os.environ.get(
    "ZELLO_SESSION_KICKS", "/var/lib/allscan-reimagined/admin/asr-zello-kicks.json"
)
# #134: a Zello Kick mutes every transmission from that talker on this bridge
# for a short hold (Zello channels have no remote disconnect).
try:
    ZELLO_KICK_HOLD_SECONDS = max(30, min(3600, int(os.environ.get("ZELLO_KICK_HOLD_SECONDS", "60"))))
except ValueError:
    ZELLO_KICK_HOLD_SECONDS = 60


def _ke7wil_zello_kick_state(user, clear=False):
    import fcntl
    import tempfile
    name = _ke7wil_clean_talker_name(user).upper()
    if not name:
        return False
    lock_path = ZELLO_SESSION_KICKS + ".lock"
    try:
        lock = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError:
        # Managed containers mount the host-owned policy directory read-only.
        # The host writer uses atomic replace; readers need no writable lock.
        # Never try to prune expired holds from this read-only consumer.
        try:
            with open(ZELLO_SESSION_KICKS, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            sessions = payload.get("sessions") if isinstance(payload, dict) else None
            record = sessions.get(name) if isinstance(sessions, dict) else None
            created = record.get("createdAt") if isinstance(record, dict) else None
            return type(created) is int and 0 <= time.time() - created < ZELLO_KICK_HOLD_SECONDS
        except (OSError, ValueError):
            return False
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(ZELLO_SESSION_KICKS, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            payload = {"schema": 1, "sessions": {}}
        sessions = payload.get("sessions", {}) if isinstance(payload, dict) else {}
        if not isinstance(sessions, dict):
            sessions = {}
        record = sessions.get(name)
        age = time.time() - int(record.get("createdAt") or 0) if isinstance(record, dict) else -1
        active = 0 <= age < ZELLO_KICK_HOLD_SECONDS
        # At stream end, drop only a hold that has run out: the mute covers
        # every transmission inside the hold, not just the first one.
        if clear and name in sessions and not active:
            sessions.pop(name, None)
            payload = {"schema": 1, "sessions": sessions}
            directory = os.path.dirname(ZELLO_SESSION_KICKS)
            descriptor, temporary = tempfile.mkstemp(prefix=".asr-zello-kicks.", dir=directory, text=True)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
                    handle.write("\n")
                os.chmod(temporary, 0o644)
                os.replace(temporary, ZELLO_SESSION_KICKS)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return active
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


def _ke7wil_zello_is_kicked(user):
    return _ke7wil_zello_kick_state(user)


def _ke7wil_zello_clear_kick(user):
    _ke7wil_zello_kick_state(user, clear=True)
'''

# The one-shot helpers earlier releases installed; upgraded in place.
LEGACY_HELPERS = r'''
ZELLO_SESSION_KICKS = os.environ.get(
    "ZELLO_SESSION_KICKS", "/var/lib/allscan-reimagined/admin/asr-zello-kicks.json"
)


def _ke7wil_zello_kick_state(user, clear=False):
    import fcntl
    import tempfile
    name = _ke7wil_clean_talker_name(user).upper()
    if not name:
        return False
    lock_path = ZELLO_SESSION_KICKS + ".lock"
    try:
        lock = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError:
        return False
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(ZELLO_SESSION_KICKS, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            payload = {"schema": 1, "sessions": {}}
        sessions = payload.get("sessions", {}) if isinstance(payload, dict) else {}
        if not isinstance(sessions, dict):
            sessions = {}
        record = sessions.get(name)
        active = isinstance(record, dict) and time.time() - int(record.get("createdAt") or 0) <= 300
        if clear and name in sessions:
            sessions.pop(name, None)
            payload = {"schema": 1, "sessions": sessions}
            directory = os.path.dirname(ZELLO_SESSION_KICKS)
            descriptor, temporary = tempfile.mkstemp(prefix=".asr-zello-kicks.", dir=directory, text=True)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
                    handle.write("\n")
                os.chmod(temporary, 0o644)
                os.replace(temporary, ZELLO_SESSION_KICKS)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return active
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


def _ke7wil_zello_is_kicked(user):
    return _ke7wil_zello_kick_state(user)


def _ke7wil_zello_clear_kick(user):
    _ke7wil_zello_kick_state(user, clear=True)
'''


HOLD_BLOCK = '''# #134: a Zello Kick mutes every transmission from that talker on this bridge
# for a short hold (Zello channels have no remote disconnect).
try:
    ZELLO_KICK_HOLD_SECONDS = max(30, min(3600, int(os.environ.get("ZELLO_KICK_HOLD_SECONDS", "60"))))
except ValueError:
    ZELLO_KICK_HOLD_SECONDS = 60
'''
LEGACY_ACTIVE = '''        record = sessions.get(name)
        active = isinstance(record, dict) and time.time() - int(record.get("createdAt") or 0) <= 300
        if clear and name in sessions:'''
TIMED_ACTIVE = '''        record = sessions.get(name)
        age = time.time() - int(record.get("createdAt") or 0) if isinstance(record, dict) else -1
        active = 0 <= age < ZELLO_KICK_HOLD_SECONDS
        # At stream end, drop only a hold that has run out: the mute covers
        # every transmission inside the hold, not just the first one.
        if clear and name in sessions and not active:'''
assert LEGACY_ACTIVE in LEGACY_HELPERS and TIMED_ACTIVE in HELPERS and HOLD_BLOCK in HELPERS

# Upgrade already-installed timed and legacy helpers without touching the
# configured policy path or the existing stream/identity contract.
READONLY_LOCK_OLD = '    except OSError:\n        return False\n    try:\n        fcntl.flock(lock, fcntl.LOCK_EX)\n'
READONLY_LOCK_NEW = '    except OSError:\n        # Managed containers mount the host-owned policy directory read-only.\n        # The host writer uses atomic replace; readers need no writable lock.\n        # Never try to prune expired holds from this read-only consumer.\n        try:\n            with open(ZELLO_SESSION_KICKS, "r", encoding="utf-8") as handle:\n                payload = json.load(handle)\n            sessions = payload.get("sessions") if isinstance(payload, dict) else None\n            record = sessions.get(name) if isinstance(sessions, dict) else None\n            created = record.get("createdAt") if isinstance(record, dict) else None\n            return type(created) is int and 0 <= time.time() - created < ZELLO_KICK_HOLD_SECONDS\n        except (OSError, ValueError):\n            return False\n    try:\n        fcntl.flock(lock, fcntl.LOCK_EX)\n'

def _patch_kick_text(text: str) -> str:
    if "def _ke7wil_zello_is_kicked(user):" in text:
        if "ZELLO_KICK_HOLD_SECONDS" in text:
            if READONLY_LOCK_NEW in text:
                return text
            if text.count(READONLY_LOCK_OLD) != 1:
                raise RuntimeError("unsupported Zello source: Kick lock helper changed")
            return text.replace(READONLY_LOCK_OLD, READONLY_LOCK_NEW, 1)
        # Upgrade the earlier one-shot Kick to the timed mute. Installers set
        # their own kicks-file default, so only the two changed spots are matched.
        hold_anchor = "\ndef _ke7wil_zello_kick_state(user, clear=False):\n"
        if text.count(hold_anchor) != 1 or text.count(LEGACY_ACTIVE) != 1:
            raise RuntimeError("unsupported Zello source: earlier Kick helpers changed")
        text = text.replace(hold_anchor, "\n" + HOLD_BLOCK + hold_anchor, 1)
        text = text.replace(LEGACY_ACTIVE, TIMED_ACTIVE, 1)
        return _patch_kick_text(text)
    helper_anchor = "\n# KE7WIL safe Zello stream debug export\n"
    if helper_anchor not in text or "def _ke7wil_zello_is_banned(user):" not in text:
        raise RuntimeError("unsupported Zello source: ASR ban integration is missing")
    text = text.replace(helper_anchor, "\n" + HELPERS + helper_anchor, 1)
    start = "if _ke7wil_zello_is_banned(user):"
    binary = "if _ke7wil_zello_is_banned(self._talk_user):"
    if text.count(start) != 1 or text.count(binary) != 1:
        raise RuntimeError("unsupported Zello source: stream suppression anchors changed")
    text = text.replace(start, "if _ke7wil_zello_is_banned(user) or _ke7wil_zello_is_kicked(user):", 1)
    text = text.replace(binary, "if _ke7wil_zello_is_banned(self._talk_user) or _ke7wil_zello_is_kicked(self._talk_user):", 1)
    stop_anchor = """                                            self._zello_ptt.clear()
                                            # Drop any decoded PCM left from the completed Zello transmission.
"""
    stop_replacement = """                                            _ke7wil_zello_clear_kick(user)
                                            self._zello_ptt.clear()
                                            # Drop any decoded PCM left from the completed Zello transmission.
"""
    if text.count(stop_anchor) != 1:
        raise RuntimeError("unsupported Zello source: stream-stop anchor changed")
    return text.replace(stop_anchor, stop_replacement, 1)


EXACT_BAN_HELPER = r'''
# #319: exact Zello-only identity enforcement; radio policy stays separate.
ZELLO_EXACT_BANS = os.path.join(
    os.path.dirname(globals().get("ZELLO_GLOBAL_BANS") or ZELLO_SESSION_KICKS),
    "asr-zello-exact-bans.json",
)


def _ke7wil_zello_is_exact_banned(user):
    name = _ke7wil_clean_talker_name(user).upper()
    if not name:
        return False
    try:
        with open(ZELLO_EXACT_BANS, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if not isinstance(payload, dict) or payload.get("schema") != 1:
            return False
        rules = payload.get("rules")
        record = rules.get(name) if isinstance(rules, dict) else None
        if not isinstance(record, dict) or set(record) != {"createdAt", "expiresAt"}:
            return False
        created, expires = record["createdAt"], record["expiresAt"]
        return (type(created) is int and type(expires) is int and created >= 0
                and (expires == 0 or (expires > created and time.time() < expires)))
    except (OSError, ValueError):
        return False
'''


# Publish only audio admitted through the moderation and decoder gates.
# Older runtimes without the optional talker export do not need this patch.
ACCEPTED_ACTIVITY_HELPER = r'''
def _ke7wil_accept_zello_pcm(controller):
    name = _ke7wil_clean_talker_name(controller._talk_user)
    if not name or controller._talk_start is None:
        return
    if getattr(controller, "_asr_accepted_activity", None) is None:
        controller._asr_accepted_activity = (name, time.monotonic())
        _ke7wil_write_zello_talker(True, name)


def _ke7wil_finish_zello_pcm(controller):
    activity = getattr(controller, "_asr_accepted_activity", None)
    if activity is None:
        return
    controller._asr_accepted_activity = None
    name, started = activity
    _ke7wil_write_zello_talker(False, name, max(0.0, time.monotonic() - started))


def _ke7wil_zello_blocked(user):
    return (_ke7wil_zello_is_banned(user) or _ke7wil_zello_is_kicked(user)
            or _ke7wil_zello_is_exact_banned(user))


async def _ke7wil_reject_zello_stream(controller, user, stream_id=None):
    controller._asr_blocked_stream_id = stream_id
    _ke7wil_finish_zello_pcm(controller)
    controller._zello_ptt.clear()
    await controller._stream_out.clear()
    controller._talk_user = None
    controller._talk_start = None


async def _ke7wil_zello_moderation_watchdog(controller):
    # Policy can change while a talker is keyed. Stop the local bridge leg
    # without waiting for another audio packet; this is not a remote Zello
    # disconnect or channel ban.
    while not controller._shutdown:
        user = controller._talk_user
        if user and _ke7wil_zello_blocked(user):
            await _ke7wil_reject_zello_stream(
                controller, user, controller._asr_rx_stream_id)
            controller._logger.info(f'Suppressed:{user}')
        await asyncio.sleep(0.05 if user else 0.25)
'''


def patch_predecode_moderation(text: str) -> str:
    """Reject blocked streams before talker state, PTT, decode or buffering."""
    if "_ke7wil_zello_moderation_watchdog(self)" in text:
        return text
    init = """        self._talk_user = None
        self._talk_start = None

        self._usrp_tx_start = None
"""
    init_new = """        self._talk_user = None
        self._talk_start = None
        self._asr_blocked_stream_id = None
        self._asr_rx_stream_id = None

        self._usrp_tx_start = None
"""
    reset = """        self._talk_user = None
        self._talk_start = None
        self._usrp_tx_start = None
"""
    reset_new = """        self._talk_user = None
        self._talk_start = None
        self._asr_rx_stream_id = None
        self._asr_blocked_stream_id = None
        self._usrp_tx_start = None
"""
    tasks = """                asyncio.create_task(self.run_rx()),
                asyncio.create_task(self.monitor()),
                asyncio.create_task(self.run_tx())
"""
    tasks_new = """                asyncio.create_task(self.run_rx()),
                asyncio.create_task(self.monitor()),
                asyncio.create_task(self.run_tx()),
                asyncio.create_task(_ke7wil_zello_moderation_watchdog(self))
"""
    user_anchor = """                                            user = data.get('from') or data.get('user') or data.get(
                                                'username') or data.get('display_name')
                                            if user:
"""
    user_new = """                                            user = data.get('from') or data.get('user') or data.get(
                                                'username') or data.get('display_name')
                                            stream_id = data.get('stream_id')
                                            if _ke7wil_zello_blocked(user):
                                                await _ke7wil_reject_zello_stream(self, user, stream_id)
                                                self._logger.info(f'Suppressed:{user or "Unknown"}')
                                                continue
                                            self._asr_rx_stream_id = stream_id
                                            self._asr_blocked_stream_id = None
                                            if user:
"""
    old_gate = """                                            if _ke7wil_zello_is_banned(user) or _ke7wil_zello_is_kicked(user) or _ke7wil_zello_is_exact_banned(user):
                                                self._zello_ptt.clear()
                                                await self._stream_out.clear()
                                                self._logger.info(f'Suppressed:{user or "Unknown"}')
                                            else:
                                                self._zello_ptt.set()
"""
    stop_anchor = """                                        elif data['command'] == 'on_stream_stop':
                                            _ke7wil_write_zello_stream_debug(data)  # on_stream_stop
"""
    stop_new = """                                        elif data['command'] == 'on_stream_stop':
                                            if data.get('stream_id') == self._asr_blocked_stream_id:
                                                self._asr_blocked_stream_id = None
                                                continue
                                            self._asr_rx_stream_id = None
                                            _ke7wil_write_zello_stream_debug(data)  # on_stream_stop
"""
    binary_gate = """                                        if _ke7wil_zello_is_banned(self._talk_user) or _ke7wil_zello_is_kicked(self._talk_user) or _ke7wil_zello_is_exact_banned(self._talk_user):
                                            _ke7wil_finish_zello_pcm(self)
                                            self._zello_ptt.clear()
                                            await self._stream_out.clear()
                                            continue
                                        self._zello_ptt.set()
                                        data = msg.data[9:]
"""
    binary_new = """                                        if len(msg.data) < 9 or msg.data[0] != 1:
                                            continue
                                        stream_id = struct.unpack('>i', msg.data[1:5])[0]
                                        if stream_id == self._asr_blocked_stream_id:
                                            continue
                                        if _ke7wil_zello_blocked(self._talk_user):
                                            await _ke7wil_reject_zello_stream(self, self._talk_user, stream_id)
                                            continue
                                        self._zello_ptt.set()
                                        data = msg.data[9:]
"""
    for label, old, new in (("init", init, init_new), ("reset", reset, reset_new),
                     ("tasks", tasks, tasks_new), ("stream-start", user_anchor, user_new),
                     ("old-gate", old_gate, "                                            self._zello_ptt.set()\n"),
                     ("stream-stop", stop_anchor, stop_new), ("binary", binary_gate, binary_new)):
        if text.count(old) != 1:
            raise RuntimeError(f"unsupported Zello source: pre-decode moderation {label} anchor changed")
        text = text.replace(old, new, 1)
    return text


def patch_accepted_activity(text: str) -> str:
    if "def _ke7wil_write_zello_talker(" not in text:
        return text
    if "def _ke7wil_accept_zello_pcm(controller):" in text:
        return text
    anchor = "\nclass ZelloController:"
    if text.count(anchor) != 1:
        raise RuntimeError("unsupported Zello talker export: controller anchor changed")
    replacements = [
        ("_ke7wil_write_zello_talker(True, user)", "_ke7wil_finish_zello_pcm(self)"),
        ("_ke7wil_write_zello_talker(False, user, dur)", "_ke7wil_finish_zello_pcm(self)"),
        ("def _reset_connection_state(self):\n", "def _reset_connection_state(self):\n        _ke7wil_finish_zello_pcm(self)\n"),
        ("                                            self._zello_ptt.clear()\n                                            await self._stream_out.clear()\n                                            continue",
         "                                            _ke7wil_finish_zello_pcm(self)\n                                            self._zello_ptt.clear()\n                                            await self._stream_out.clear()\n                                            continue"),
        ("                                        await self._stream_out.write(pcm)",
         "                                        await self._stream_out.write(pcm)\n                                        if pcm:\n                                            _ke7wil_accept_zello_pcm(self)"),
    ]
    for old, new in replacements:
        if text.count(old) != 1:
            raise RuntimeError("unsupported Zello talker export: activity anchor changed")
        text = text.replace(old, new, 1)
    text = text.replace(anchor, "\n" + ACCEPTED_ACTIVITY_HELPER + anchor, 1)
    if "if data['command'] == 'on_stream_start':" in text:
        return patch_predecode_moderation(text)
    return text


def patch_text(text: str) -> str:
    text = _patch_global_ban_path(text)
    text = _patch_kick_text(text)
    if "def _ke7wil_zello_is_exact_banned(user):" in text:
        return patch_accepted_activity(text)
    anchor = "\n# KE7WIL safe Zello stream debug export\n"
    if text.count(anchor) != 1:
        raise RuntimeError("unsupported Zello source: exact-ban insertion anchor changed")
    for value in ("user", "self._talk_user"):
        old = f"if _ke7wil_zello_is_banned({value}) or _ke7wil_zello_is_kicked({value}):"
        new = old[:-1] + f" or _ke7wil_zello_is_exact_banned({value}):"
        if text.count(old) != 1:
            raise RuntimeError("unsupported Zello source: exact-ban suppression anchor changed")
        text = text.replace(old, new, 1)
    return patch_accepted_activity(text.replace(anchor, "\n" + EXACT_BAN_HELPER + anchor, 1))


STREAM_CLEAR_METHOD = '''    async def clear(self):
        """Drop buffered PCM (stream stop / suppressed talker). zello.py
        calls this; without it every Zello stream stop raised and dropped
        the WebSocket, and a Kick stopped muting after the reconnect (#319)."""
        async with self._lock:
            self._buffer = io.BytesIO()
            self._data_available.clear()

'''


def patch_stream_text(text: str) -> str:
    """Give AsyncByteStream the clear() that the patched zello.py awaits (#319)."""
    if "    async def clear(self):" in text:
        return text
    anchor = "    async def write(self, data: bytes):\n"
    if ("class AsyncByteStream" not in text or text.count(anchor) != 1
            or "self._buffer = io.BytesIO()" not in text or "self._data_available" not in text):
        raise RuntimeError("unsupported Zello source: AsyncByteStream layout changed")
    return text.replace(anchor, STREAM_CLEAR_METHOD + anchor, 1)


def _replace_text(path: Path, source: str, patched: str) -> bool:
    if patched == source:
        return False
    details = path.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(patched)
            handle.flush()
            os.fchmod(handle.fileno(), details.st_mode & 0o777)
            os.fchown(handle.fileno(), details.st_uid, details.st_gid)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def patch_file(path: Path) -> bool:
    source = path.read_text(encoding="utf-8")
    patched = patch_text(source)
    changed = _replace_text(path, source, patched)
    # The stop/suppress paths await self._stream_out.clear(); upstream's
    # AsyncByteStream has no clear(), so patch the sibling stream.py too.
    stream = path.parent / "stream.py"
    if "_stream_out.clear()" in patched and stream.is_file() and not stream.is_symlink():
        stream_source = stream.read_text(encoding="utf-8")
        changed = _replace_text(stream, stream_source, patch_stream_text(stream_source)) or changed
    return changed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if not args.path.is_absolute() or args.path.is_symlink() or not args.path.is_file():
        raise SystemExit("Zello source must be an absolute regular file")
    changed = patch_file(args.path)
    print("patched" if changed else "already-patched")


if __name__ == "__main__":
    main()
