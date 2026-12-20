#!/usr/bin/env python3
"""Node-wide TGIF authentication and connected-session snapshots.

Login secrets are accepted only on stdin and never stored. Root-only TGIF web-session
cookies persist across reboots until an administrator signs out or TGIF expires them.
"""
from __future__ import annotations

import argparse
import base64
import http.cookiejar
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

STATE = Path('/var/lib/allscan-reimagined/tgif-users')
RUNTIME = Path('/run/allscan-reimagined/tgif-users')
TOKENS = STATE / 'tokens'
SNAPSHOTS = RUNTIME / 'snapshots'
CHALLENGES = RUNTIME / 'challenges'
JOURNALS = STATE / 'journals'
TGIF_BASE = 'https://tgif.network'
DEFAULT_TG = ''
USER_AGENT = 'AllScan-Reimagined TGIF client tracking'
NODE_SCOPE = 'node'
EVENT_MAX_AGE = 86400
EVENT_MAX_ROWS = 200
INITIAL_SYNC_QUIET = 0.5
SNAPSHOT_HEARTBEAT = 5.0
INITIAL_SYNC_MAX = 30.0
WATCHDOG_PING_INTERVAL = 10.0
_watchdog_last: float | None = None


def notify_monitor_progress() -> None:
    """Tell systemd the monitor loop is still making progress (WatchdogSec).

    Called only from the monitor control flow, never from a helper thread, so a
    hung monitor stops feeding the watchdog and systemd restarts it.
    """
    global _watchdog_last
    address = os.environ.get('NOTIFY_SOCKET', '')
    if not address:
        return
    now = time.monotonic()
    if _watchdog_last is not None and now - _watchdog_last < WATCHDOG_PING_INTERVAL:
        return
    target = '\0' + address[1:] if address.startswith('@') else address
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
            client.settimeout(0.5)
            client.sendto(b'WATCHDOG=1', target)
        _watchdog_last = now
    except OSError:
        # If notifications cannot be delivered, systemd enforces its deadline.
        pass


def valid_user_id(value: str) -> str:
    if value == NODE_SCOPE:
        return value
    if not re.fullmatch(r'[1-9][0-9]{0,9}', value):
        raise ValueError('invalid TGIF session scope')
    return value

def valid_callsign(value: str) -> str:
    value = value.strip().upper()
    if not re.fullmatch(r'[A-Z0-9]{3,10}', value):
        raise ValueError('invalid callsign')
    return value


def token_path(user_id: str) -> Path:
    return TOKENS / f'{valid_user_id(user_id)}.json'


def snapshot_path(user_id: str) -> Path:
    return SNAPSHOTS / f'{valid_user_id(user_id)}.json'

def challenge_path(user_id: str) -> Path:
    return CHALLENGES / f'{valid_user_id(user_id)}.json'


def journal_path(user_id: str) -> Path:
    return JOURNALS / f'{valid_user_id(user_id)}.json'


def ensure_storage() -> None:
    for path in (STATE, TOKENS, JOURNALS, RUNTIME, SNAPSHOTS, CHALLENGES):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)


def migrate_legacy_node_session() -> None:
    """Promote the newest legacy per-user session into the one node-wide slot."""
    target = token_path(NODE_SCOPE)
    marker = STATE / '.node-scope-migrated.json'
    if target.is_file():
        if not marker.is_file():
            atomic_json(marker, {'schema': 1, 'migratedEpoch': int(time.time())})
        return
    if marker.is_file():
        return
    candidates = [path for path in TOKENS.glob('*.json') if re.fullmatch(r'[1-9][0-9]{0,9}', path.stem)]
    if not candidates:
        return
    legacy = max(candidates, key=lambda path: path.stat().st_mtime)
    data = json.loads(legacy.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        return
    data['userId'] = NODE_SCOPE
    atomic_json(target, data)
    for directory in (SNAPSHOTS, CHALLENGES):
        source = directory / legacy.name
        destination = directory / f'{NODE_SCOPE}.json'
        if source.is_file() and not destination.exists():
            os.replace(source, destination)
    for candidate in candidates:
        try:
            candidate.unlink()
        except FileNotFoundError:
            pass
        for directory in (SNAPSHOTS, CHALLENGES):
            try:
                (directory / candidate.name).unlink()
            except FileNotFoundError:
                pass
    atomic_json(marker, {'schema': 1, 'migratedEpoch': int(time.time())})


def prior_session_roster(user_id: str, now: int | None = None) -> dict[str, dict]:
    path = snapshot_path(user_id)
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return {}
    if not isinstance(payload, dict) or not isinstance(payload.get('clients'), list):
        return {}
    rows: dict[str, dict] = {}
    for row in payload['clients']:
        if not isinstance(row, dict):
            continue
        session_id = str(row.get('dmrid') or row.get('id') or row.get('uuid') or '').strip()
        if session_id:
            rows[session_id] = dict(row)
    return rows


def load_event_journal(user_id: str, now: int | None = None) -> dict:
    current = int(time.time() if now is None else now)
    try:
        payload = json.loads(journal_path(user_id).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        payload = {}
    rows = payload.get('events') if isinstance(payload, dict) else []
    events = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        epoch = int(row.get('epoch') or 0)
        if (row.get('event') in {'connect', 'disconnect'} and epoch > 0
                and epoch <= current + 300 and current - epoch <= EVENT_MAX_AGE):
            events.append(dict(row))
    events.sort(key=lambda row: (int(row.get('sequence') or 0), int(row.get('epoch') or 0)), reverse=True)
    return {'schema': 1, 'sequence': max(int(payload.get('sequence') or 0),
            max((int(row.get('sequence') or 0) for row in events), default=0)),
            'events': events[:EVENT_MAX_ROWS]}


def failure_snapshot(user_id: str, callsign: str, talkgroup: str, error: str, now: int | None = None) -> dict:
    current = int(time.time() if now is None else now)
    retained = [row for row in prior_session_roster(user_id, current).values() if str(row.get('talkgroup', '')) == talkgroup]
    detail = error[:180]
    reauth_required = any(marker in detail.lower() for marker in (
        'authentication was rejected', 'authentication token', 'redirected back to sign-in',
        'web session is missing', 'not authenticated',
    ))
    return {
        'ok': False, 'configured': True, 'callsign': callsign, 'talkgroup': talkgroup,
        'updatedEpoch': current, 'clients': retained, 'stale': True,
        'reauthRequired': reauth_required, 'error': detail,
        'events': load_event_journal(user_id, current)['events'],
    }


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, separators=(',', ':'))
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try: os.unlink(tmp)
        except FileNotFoundError: pass

def login_to_tgif(callsign: str, secret: str, talkgroup: str, captcha: str = '', challenge: dict | None = None) -> dict:
    jar = http.cookiejar.CookieJar()
    if challenge:
        for item in challenge.get('cookies', []):
            jar.set_cookie(http.cookiejar.Cookie(0, item['name'], item['value'], None, False, item.get('domain') or 'tgif.network', True, False, item.get('path') or '/', True, bool(item.get('secure')), None, True, None, None, {}, False))
        csrf = str(challenge.get('csrf') or '')
    else:
        csrf = ''
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [('User-Agent', USER_AGENT)]
    if not csrf:
        signin = opener.open(TGIF_BASE + '/signin.php', timeout=12).read().decode('utf-8', 'ignore')
        match = re.search(r'name=["\']csrf_token["\']\s+value=["\']([^"\']+)', signin, re.I)
        if not match:
            raise RuntimeError('TGIF sign-in page did not provide a CSRF token')
        csrf = match.group(1)
    fields = {'csrf_token': csrf, 'lcallsign': callsign, 'lpassword': secret}
    if captcha:
        fields['captcha_code1'] = captcha.strip().lower()
    body = urllib.parse.urlencode(fields).encode()
    login_raw = opener.open(TGIF_BASE + '/signin.php', data=body, timeout=12).read().decode('utf-8', 'ignore')
    try:
        login_result = json.loads(login_raw)
    except ValueError as exc:
        raise RuntimeError('TGIF sign-in returned an unexpected response') from exc
    if not isinstance(login_result, dict) or int(login_result.get('code') or 0) != 200:
        detail = str(login_result.get('msg') or 'TGIF rejected the login').strip()
        if 'captcha' in detail.lower():
            captcha_html = opener.open(TGIF_BASE + '/signin.php', data=urllib.parse.urlencode({'captcha': '1'}).encode(), timeout=12).read().decode('utf-8', 'ignore')
            image = re.search(r'<img[^>]+id=["\']captcha1["\'][^>]+src=["\']([^"\']+)', captcha_html, re.I)
            if not image:
                raise RuntimeError('TGIF requested CAPTCHA but did not return an image')
            image_url = urllib.parse.urljoin(TGIF_BASE, image.group(1).replace('&amp;', '&'))
            image_response = opener.open(image_url, timeout=12)
            image_bytes = image_response.read()
            if not image_bytes or len(image_bytes) > 512000:
                raise RuntimeError('TGIF CAPTCHA image was empty or too large')
            content_type = str(image_response.headers.get_content_type() or 'image/png')
            if content_type not in {'image/png', 'image/jpeg', 'image/gif'}:
                content_type = 'image/png'
            captcha_data = 'data:' + content_type + ';base64,' + base64.b64encode(image_bytes).decode('ascii')
            cookies = [{'name': c.name, 'value': c.value, 'domain': c.domain, 'path': c.path or '/', 'secure': bool(c.secure)} for c in jar]
            return {'captchaRequired': True, 'captchaUrl': captcha_data, 'csrf': csrf, 'cookies': cookies}
        raise RuntimeError('TGIF sign-in failed: ' + detail[:160])
    control_body = urllib.parse.urlencode({'tab': 'tab1', 'data': '', 'tgid': talkgroup}).encode()
    response = opener.open(TGIF_BASE + '/tgcontrol.php', data=control_body, timeout=12)
    control = response.read().decode('utf-8', 'ignore')
    signed_out = bool(re.search(r'name=["\']l(?:callsign|password)["\']', control, re.I))
    if signed_out or '/signin.php' in response.geturl():
        raise RuntimeError('TGIF redirected back to sign-in')
    cookies = []
    now = int(time.time())
    for cookie in jar:
        if cookie.is_expired(now):
            continue
        cookies.append({
            'name': cookie.name,
            'value': cookie.value,
            'domain': cookie.domain,
            'path': cookie.path or '/',
            'secure': bool(cookie.secure),
            'expires': int(cookie.expires or 0),
        })
    if not cookies:
        raise RuntimeError('TGIF sign-in succeeded but no web session cookie was returned')
    return {'cookies': cookies, 'controlUrl': response.geturl()}



def load_token(user_id: str) -> dict:
    path = token_path(user_id)
    if not path.is_file():
        raise RuntimeError('TGIF is not authenticated for this AllScan user')
    data = json.loads(path.read_text(encoding='utf-8'))
    token = str(data.get('token', '')).strip()
    cookies = data.get('cookies')
    if not token and not (isinstance(cookies, list) and cookies):
        raise RuntimeError('TGIF web session is missing')
    return data


def cookie_header(data: dict) -> str:
    cookies = data.get('cookies')
    if not isinstance(cookies, list):
        return ''
    pairs = []
    now = int(time.time())
    for item in cookies:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        value = str(item.get('value') or '')
        expires = int(item.get('expires') or 0)
        if name and value and (expires <= 0 or expires > now):
            pairs.append(f'{name}={value}')
    return '; '.join(pairs)

def current_api_token(data: dict, talkgroup: str) -> str:
    jar = http.cookiejar.CookieJar()
    now = int(time.time())
    for item in data.get('cookies', []):
        if not isinstance(item, dict):
            continue
        expires = int(item.get('expires') or 0)
        if expires > 0 and expires <= now:
            continue
        name = str(item.get('name') or '').strip()
        value = str(item.get('value') or '')
        if not name or not value:
            continue
        jar.set_cookie(http.cookiejar.Cookie(
            0, name, value, None, False,
            str(item.get('domain') or 'tgif.network'), True, False,
            str(item.get('path') or '/'), True, bool(item.get('secure')),
            None, True, None, None, {}, False
        ))
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [('User-Agent', USER_AGENT)]
    body = urllib.parse.urlencode({'tab': 'tab1', 'data': '', 'tgid': talkgroup}).encode()
    fragment = opener.open(TGIF_BASE + '/tgcontrol.php', data=body, timeout=12).read().decode('utf-8', 'ignore')
    match = re.search(r'\bapi_token\s*=\s*["\']([^"\']{16,4096})["\']', fragment, re.I)
    if not match:
        raise RuntimeError('TGIF talkgroup session feed did not provide an authentication token')
    return match.group(1)




def update_session_roster(sessions: dict[str, dict], item: dict, talkgroup: str, now: int | None = None) -> str:
    """Apply connection evidence without treating TX state as connection state."""
    if not isinstance(item, dict):
        return 'ignored'
    session_id = str(item.get('uuid', '')).strip()
    if not session_id:
        return 'ignored'
    event = str(item.get('event') or item.get('action') or '').strip().lower()
    connected = item.get('connected')
    state_present = 'state' in item
    state = str(item.get('state') if state_present else '').strip().lower()
    explicit_disconnect = (event in {'disconnect', 'disconnected', 'remove', 'removed'}
                           or connected is False or (state_present and state in {'', '0', 'null'}))
    if explicit_disconnect:
        sessions.pop(session_id, None)
        return 'disconnected'
    tg1 = str(item.get('ts1_talkgroup', '')).strip()
    tg2 = str(item.get('ts2_talkgroup', '')).strip()
    has_tg_evidence = bool(tg1 or tg2)
    explicit_connect = event in {'connect', 'connected', 'add', 'added'} or connected is True
    tx_evidence = any(key in item for key in ('tx', 'transmitting', 'talking', 'ptt'))
    if has_tg_evidence and talkgroup not in {tg1, tg2} and explicit_connect:
        sessions.pop(session_id, None)
        return 'disconnected'
    prior = sessions.get(session_id, {})
    if not prior and (not has_tg_evidence or talkgroup not in {tg1, tg2} or ((tx_evidence or str(item.get('state', '')) == '0') and not explicit_connect)):
        return 'talker-only'
    merged = dict(prior)
    merged.update({key: value for key, value in item.items() if value not in (None, '')})
    merged.update({
        'callsign': str(merged.get('callsign') or '').strip()[:20],
        'name': str(merged.get('name') or merged.get('shortname') or '').strip()[:80],
        'dmrid': session_id, 'id': session_id, 'talkgroup': talkgroup,
        'last_seen_epoch': int(time.time() if now is None else now),
        'source': 'TGIF node-wide authenticated session',
    })
    sessions[session_id] = merged
    return 'connected'


def session_membership(item: object, talkgroup: str) -> bool | None:
    """Return TGIF's explicit membership state, never a TX-derived guess."""
    if not isinstance(item, dict) or not str(item.get('uuid') or '').strip():
        return None
    event = str(item.get('event') or item.get('action') or '').strip().lower()
    if event in {'disconnect', 'disconnected', 'remove', 'removed'} or item.get('connected') is False:
        return False
    if 'state' in item:
        state = str(item.get('state') if item.get('state') is not None else '').strip().lower()
        if state in {'', '0', 'null'}:
            return False
        if state != '1':
            return None
    elif not (event in {'connect', 'connected', 'add', 'added'} or item.get('connected') is True):
        return None
    groups = {str(item.get('ts1_talkgroup') or '').strip(), str(item.get('ts2_talkgroup') or '').strip()}
    return talkgroup in groups


class SessionEventTracker:
    """Maintain the exact current roster and a durable, ordered transition journal."""

    def __init__(self, user_id: str, talkgroup: str, callsign: str):
        self.user_id = valid_user_id(user_id)
        self.talkgroup = talkgroup
        self.callsign = callsign.strip().upper()
        self.sessions = prior_session_roster(self.user_id)
        journal = load_event_journal(self.user_id)
        self.events = journal['events']
        self.sequence = int(journal['sequence'])
        self.syncing = True
        self.sync_sessions: dict[str, dict] = {}
        self.lock = threading.Lock()

    def apply(self, item: object, now: int | None = None) -> str:
        current = int(time.time() if now is None else now)
        membership = session_membership(item, self.talkgroup)
        if membership is None or not isinstance(item, dict):
            return 'ignored'
        session_id = str(item.get('uuid') or '').strip()
        with self.lock:
            target = self.sync_sessions if self.syncing else self.sessions
            prior = target.get(session_id)
            if membership:
                merged = dict(prior or {})
                merged.update({key: value for key, value in item.items() if value not in (None, '')})
                merged.update({'callsign': str(merged.get('callsign') or '').strip()[:20],
                               'name': str(merged.get('name') or merged.get('shortname') or '').strip()[:80],
                               'dmrid': session_id, 'id': session_id, 'talkgroup': self.talkgroup,
                               'last_seen_epoch': current, 'source': 'TGIF node-wide authenticated session'})
                if is_local_bridge_session(merged, self.callsign):
                    target.pop(session_id, None)
                    return 'local'
                target[session_id] = merged
                transition = 'connect' if prior is None else ''
            else:
                target.pop(session_id, None)
                transition = 'disconnect' if prior is not None else ''
            if transition and not self.syncing:
                source = target.get(session_id) if membership else prior
                self.sequence += 1
                event = {'event_id': f'{self.user_id}:{self.sequence}', 'sequence': self.sequence,
                         'callsign': str((source or item).get('callsign') or '').strip()[:20],
                         'dmrid': session_id, 'event': transition, 'epoch': current,
                         'source': 'tgif_event_journal'}
                self.events.insert(0, event)
                self.events = [row for row in self.events
                               if current - int(row.get('epoch') or 0) <= EVENT_MAX_AGE][:EVENT_MAX_ROWS]
                self._write_journal()
            return transition or 'duplicate'

    def finish_sync(self) -> None:
        with self.lock:
            self.sessions = self.sync_sessions
            self.sync_sessions = {}
            self.syncing = False
            self.persist_locked()

    def _write_journal(self) -> None:
        atomic_json(journal_path(self.user_id), {'schema': 1, 'sequence': self.sequence,
                    'updatedEpoch': int(time.time()), 'events': self.events})

    def persist(self, ok: bool = True, error: str = '', reauth_required: bool = False) -> None:
        with self.lock:
            self.persist_locked(ok, error, reauth_required)

    def persist_locked(self, ok: bool = True, error: str = '', reauth_required: bool = False) -> None:
        current = int(time.time())
        self._write_journal()
        atomic_json(snapshot_path(self.user_id), {
            'ok': ok, 'configured': True, 'reauthRequired': reauth_required,
            'callsign': self.callsign, 'talkgroup': self.talkgroup, 'updatedEpoch': current,
            'clients': list(self.sessions.values()), 'events': self.events,
            'stale': not ok, 'error': error[:180],
        })


def is_local_bridge_session(item: dict, node_callsign: str) -> bool:
    """Hide this node's own TGIF transport legs from Connected Clients."""
    if not isinstance(item, dict):
        return False
    callsign = str(item.get('callsign') or '').strip().upper()
    if not callsign or callsign != node_callsign.strip().upper():
        return False
    description = ' '.join(str(item.get('description') or '').strip().lower().split())
    if description.startswith(f'{callsign.lower()} asl to dmr b'):
        return True
    # Managed bridges advertise ASR and their generated bridge title. Match
    # the configured DMR identity AND the transport metadata, not callsign
    # alone: a personal hotspot using the same base ID must remain visible.
    try:
        config = json.loads(Path('/etc/allscan-reimagined/config.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return is_managed_bridge_session(item, callsign, config)


def is_managed_bridge_session(item: dict, callsign: str, config: dict) -> bool:
    if not isinstance(config, dict):
        return False
    session_id = str(item.get('dmrid') or item.get('uuid') or item.get('id') or '').strip()
    description = ' '.join(str(item.get('description') or '').lower().split())
    if (str(item.get('callsign') or '').strip().upper() != callsign
            or str(item.get('location') or '').strip().upper() != 'ASR'
            or str(item.get('package_id') or '').strip() != 'MMDVM_DMO'):
        return False
    for bridge in config.get('bridges', []):
        if not isinstance(bridge, dict) or bridge.get('mode') != 'dmr' or bridge.get('backendMode') != 'managed':
            continue
        if str(bridge.get('dmrCallsign') or '').strip().upper() != callsign:
            continue
        exact = str(bridge.get('dmrNetworkId') or '').strip()
        node = str(bridge.get('node') or '').strip()
        title = ' '.join(str(bridge.get('title') or '').lower().split())
        generated = f'dmr standard {node}' if bridge.get('cardType') == 'standard' else ''
        if exact and session_id == exact and description in {title, generated} - {''}:
            return True
    return False


def enrich_session_transmissions(sessions: dict[str, dict], talkgroup: str, log_dir: Path = Path('/var/log/mmdvm'), now: int | None = None) -> None:
    """Enrich existing connected rows; voice activity never establishes membership."""
    from datetime import datetime, timezone
    current = int(time.time() if now is None else now)
    pattern = re.compile(r'^M: (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.\d+)? DMR Slot [12], received network (?:voice header|late entry) from (\S+) to TG ' + re.escape(talkgroup) + r'\s*$')
    tx = {}
    try:
        logs = sorted(log_dir.glob('MMDVM_Bridge-*.log'), key=lambda p: p.stat().st_mtime)[-2:]
        for path in logs:
            with path.open('rb') as handle:
                size = handle.seek(0, 2)
                handle.seek(max(0, size - 524288))
                if size > 524288:
                    handle.readline()
                lines = handle.read().decode('utf-8', 'replace').splitlines()
            for line in lines:
                match = pattern.fullmatch(line)
                if not match:
                    continue
                epoch = int(datetime.strptime(match[1] + ' ' + match[2], '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc).timestamp())
                if epoch <= 0 or epoch > current:
                    continue
                key = match[3].upper()
                tx[key] = max(epoch, tx.get(key, 0))
    except (OSError, ValueError):
        pass
    for row in sessions.values():
        call = str(row.get('callsign') or '').strip().upper()
        # A log callsign cannot distinguish multiple sessions of the same callsign.
        epoch = tx.get(call, 0)
        if epoch:
            row['last_tx_epoch'] = max(int(row.get('last_tx_epoch') or 0), epoch)

def collect_user(user_id: str) -> dict:
    import socketio
    data = load_token(user_id)
    cookies = cookie_header(data)
    talkgroup = str(data.get('talkgroup') or '').strip()
    if not re.fullmatch(r'[1-9][0-9]{0,7}', talkgroup):
        raise ValueError('TGIF talkgroup is required; sign in with the configured DMR talkgroup')
    token = current_api_token(data, talkgroup)
    # The sessions request is a complete current roster. Starting with the prior
    # snapshot retains clients that disappeared without a disconnect event.
    sessions: dict[str, dict] = {}
    authenticated = False
    sio = socketio.Client(logger=False, engineio_logger=False, reconnection=False)

    @sio.event
    def connect():
        sio.emit('handshake', token)

    @sio.on('status')
    def status(value):
        nonlocal authenticated
        if str(value) == '200':
            authenticated = True
            sio.emit('cli-state', {'scope': int(talkgroup), 'page': 'tgadmin', 'action': 'sessions'})

    @sio.on('dmr_session')
    def dmr_session(item):
        update_session_roster(sessions, item, talkgroup)

    try:
        headers = {'Cookie': cookies} if cookies else None
        sio.connect(TGIF_BASE, headers=headers, transports=['websocket', 'polling'], wait_timeout=10)
        deadline = time.monotonic() + 3.0
        while sio.connected and time.monotonic() < deadline:
            sio.sleep(0.1)
    finally:
        try: sio.disconnect()
        except Exception: pass
        shutdown = getattr(sio, 'shutdown', None)
        if callable(shutdown):
            try: shutdown()
            except Exception: pass
    if not authenticated:
        raise RuntimeError('TGIF session authentication was rejected')
    callsign = str(data.get('callsign', '')).strip().upper()
    sessions = {
        key: row for key, row in sessions.items()
        if not is_local_bridge_session(row, callsign)
    }
    enrich_session_transmissions(sessions, talkgroup)
    payload = {'ok': True, 'configured': True, 'reauthRequired': False, 'callsign': callsign,
               'talkgroup': talkgroup, 'updatedEpoch': int(time.time()),
               'clients': list(sessions.values()), 'events': load_event_journal(user_id)['events'], 'error': ''}
    atomic_json(snapshot_path(user_id), payload)
    return payload


def monitor_user(user_id: str) -> None:
    """Continuously monitor one authenticated TGIF session, resyncing silently."""
    import socketio
    backoff = 1.0
    while True:
        notify_monitor_progress()
        tracker = None
        sio = None
        try:
            data = load_token(user_id)
            talkgroup = str(data.get('talkgroup') or '').strip()
            if not re.fullmatch(r'[1-9][0-9]{0,7}', talkgroup):
                raise ValueError('TGIF talkgroup is required; sign in with the configured DMR talkgroup')
            callsign = str(data.get('callsign') or '').strip().upper()
            tracker = SessionEventTracker(user_id, talkgroup, callsign)
            token_mtime = token_path(user_id).stat().st_mtime_ns
            token = current_api_token(data, talkgroup)
            cookies = cookie_header(data)
            sio = socketio.Client(logger=False, engineio_logger=False, reconnection=False)
            authenticated = False
            auth_at = 0.0
            last_message = 0.0

            @sio.event
            def connect():
                sio.emit('handshake', token)

            @sio.on('status')
            def status(value):
                nonlocal authenticated, auth_at
                if str(value) == '200':
                    authenticated = True
                    auth_at = time.monotonic()
                    sio.emit('cli-state', {'scope': int(talkgroup), 'page': 'tgadmin', 'action': 'sessions'})

            @sio.on('dmr_session')
            def dmr_session(item):
                nonlocal last_message
                last_message = time.monotonic()
                tracker.apply(item)

            headers = {'Cookie': cookies} if cookies else None
            sio.connect(TGIF_BASE, headers=headers, transports=['websocket', 'polling'], wait_timeout=10)
            next_snapshot = time.monotonic() + SNAPSHOT_HEARTBEAT
            auth_deadline = time.monotonic() + 12
            while sio.connected:
                notify_monitor_progress()
                clock = time.monotonic()
                if not authenticated and clock >= auth_deadline:
                    raise RuntimeError('TGIF session authentication was rejected')
                if authenticated and tracker.syncing and clock - auth_at >= INITIAL_SYNC_MAX:
                    raise RuntimeError('TGIF initial roster sync did not settle')
                if authenticated and tracker.syncing and clock - (last_message or auth_at) >= INITIAL_SYNC_QUIET:
                    tracker.finish_sync()
                    backoff = 1.0
                if not token_path(user_id).is_file() or token_path(user_id).stat().st_mtime_ns != token_mtime:
                    break
                if not tracker.syncing and clock >= next_snapshot:
                    tracker.persist()
                    next_snapshot = clock + SNAPSHOT_HEARTBEAT
                sio.sleep(0.1)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception as exc:
            detail = str(exc)[:180]
            if tracker is not None:
                tracker.persist(False, detail, any(marker in detail.lower() for marker in (
                    'authentication was rejected', 'authentication token', 'redirected back to sign-in',
                    'web session is missing', 'not authenticated')))
        finally:
            if sio is not None:
                try:
                    sio.disconnect()
                except Exception:
                    pass
                shutdown = getattr(sio, 'shutdown', None)
                if callable(shutdown):
                    try:
                        shutdown()
                    except Exception:
                        pass
        time.sleep(backoff)
        backoff = min(30.0, backoff * 2)


def monitor_all() -> None:
    """Run the node-wide listener even before credentials are configured."""
    while True:
        notify_monitor_progress()
        if token_path(NODE_SCOPE).is_file():
            monitor_user(NODE_SCOPE)
        time.sleep(5)

def public_status(user_id: str) -> dict:
    token_file = token_path(user_id)
    snapshot_file = snapshot_path(user_id)
    if snapshot_file.is_file():
        try:
            payload = json.loads(snapshot_file.read_text(encoding='utf-8'))
            if isinstance(payload, dict):
                for secret_key in ('token', 'cookies', 'password', 'secret', 'csrf'):
                    payload.pop(secret_key, None)
                payload['configured'] = token_file.is_file()
                updated = int(payload.get('updatedEpoch') or 0)
                stale = updated <= 0 or updated > int(time.time()) + 300 or int(time.time()) - updated > 45
                payload['stale'] = bool(payload.get('stale')) or stale
                return payload
        except Exception: pass
    return {'ok': True, 'configured': token_file.is_file(), 'reauthRequired': False, 'callsign': '',
            'talkgroup': DEFAULT_TG, 'updatedEpoch': 0, 'clients': [], 'error': ''}


def login_user(user_id: str, callsign: str, talkgroup: str, secret: str, captcha: str = '') -> dict:
    user_id = valid_user_id(user_id); callsign = valid_callsign(callsign)
    if not re.fullmatch(r'[1-9][0-9]{0,7}', talkgroup): raise ValueError('invalid TGIF talkgroup')
    if not secret: raise ValueError('password is required')
    challenge = None
    if captcha and challenge_path(user_id).is_file():
        challenge = json.loads(challenge_path(user_id).read_text(encoding='utf-8'))
    session = login_to_tgif(callsign, secret, talkgroup, captcha, challenge)
    if session.get('captchaRequired'):
        atomic_json(challenge_path(user_id), {'csrf': session['csrf'], 'cookies': session['cookies'], 'callsign': callsign, 'talkgroup': talkgroup, 'createdEpoch': int(time.time())})
        return {'ok': True, 'configured': False, 'captchaRequired': True, 'captchaUrl': session['captchaUrl'], 'callsign': callsign, 'talkgroup': talkgroup, 'clients': [], 'error': 'TGIF requires CAPTCHA verification.'}
    try: challenge_path(user_id).unlink()
    except FileNotFoundError: pass
    atomic_json(token_path(user_id), {'userId': user_id, 'callsign': callsign,
                'talkgroup': talkgroup, 'cookies': session['cookies'],
                'authenticatedEpoch': int(time.time())})
    try: return collect_user(user_id)
    except Exception as exc:
        payload = failure_snapshot(user_id, callsign, talkgroup, str(exc))
        atomic_json(snapshot_path(user_id), payload); return payload


def logout_user(user_id: str) -> dict:
    for path in (token_path(user_id), snapshot_path(user_id), challenge_path(user_id), journal_path(user_id)):
        try: path.unlink()
        except FileNotFoundError: pass
    return public_status(user_id)

def collect_all() -> int:
    TOKENS.mkdir(parents=True, exist_ok=True)
    migrate_legacy_node_session()
    failures = 0
    for path in [token_path(NODE_SCOPE)]:
        if not path.is_file():
            continue
        try:
            collect_user(path.stem)
        except Exception as exc:
            failures += 1
            try:
                meta = load_token(path.stem)
                atomic_json(snapshot_path(path.stem), failure_snapshot(
                    path.stem, str(meta.get('callsign', '')), str(meta.get('talkgroup', DEFAULT_TG)), str(exc)
                ))
            except Exception: pass
    return 0


# --- Global Ban to TGIF talkgroup ACL ------------------------------------
# ASR Global Ban rules are mirrored onto the signed-in talkgroup's TGIF access
# list ("Deny Access" by DMR ID), so a ban stops the station on the whole
# talkgroup, not only on this node's bridge. Only entries ASR created (label
# prefix + this session's author) are ever changed or removed.
ADMIN_ROOT = Path(os.environ.get('ASR_GLOBAL_BAN_ROOT', '/var/lib/allscan-reimagined/admin'))
TGIF_API = 'https://api.tgif.network'
ACL_LABEL_PREFIX = 'ASR Global Ban: '
ACL_COMMENT = 'Added by AllScan Reimagined Global Ban; removed by ASR on unban or expiry.'
ACL_FLAG_ENABLED, ACL_FLAG_WLBL, ACL_FLAG_UUID, ACL_FLAG_ACCESS = 0x01, 0x02, 0x20, 0x80
ACL_BAN_FLAGS = ACL_FLAG_ENABLED | ACL_FLAG_WLBL | ACL_FLAG_UUID | ACL_FLAG_ACCESS
# Durations TGIF's own panel offers; -1 is permanent. ASR removes the entry
# itself when its ban ends, and re-adds it if a ban outlives the 4-week cap.
ACL_DURATIONS = (900, 3600, 43200, 86400, 259200, 604800, 2419200)
ACL_RECHECK_SECONDS = 600
CALLSIGN_BAN = re.compile(r'(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{3,8}')


def ban_sync_state_path() -> Path:
    return ADMIN_ROOT / 'asr-tgif-bans.json'


def ban_sync_status_path() -> Path:
    return RUNTIME / 'ban-sync.json'


def session_opener(data: dict):
    jar = http.cookiejar.CookieJar()
    now = int(time.time())
    for item in data.get('cookies', []):
        if not isinstance(item, dict):
            continue
        expires = int(item.get('expires') or 0)
        name = str(item.get('name') or '').strip()
        value = str(item.get('value') or '')
        if not name or not value or (expires > 0 and expires <= now):
            continue
        jar.set_cookie(http.cookiejar.Cookie(
            0, name, value, None, False, str(item.get('domain') or 'tgif.network'), True, False,
            str(item.get('path') or '/'), True, bool(item.get('secure')), None, True, None, None, {}, False))
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [('User-Agent', USER_AGENT)]
    return opener


class TgifAcl:
    """The talkgroup ACL requests that TGIF's own control panel sends."""

    def __init__(self, data: dict):
        self.talkgroup = str(data.get('talkgroup') or '').strip()
        if not re.fullmatch(r'[1-9][0-9]{0,7}', self.talkgroup):
            raise RuntimeError('TGIF talkgroup is not configured')
        self.author = str(data.get('callsign') or '').strip().upper()
        self.opener = session_opener(data)

    def _post(self, fields: list[tuple[str, str]]) -> dict:
        body = urllib.parse.urlencode(fields + [('tgid', self.talkgroup)]).encode()
        raw = self.opener.open(TGIF_BASE + '/tgcontrol.php', data=body, timeout=12).read()
        try:
            payload = json.loads(raw.decode('utf-8', 'ignore'))
        except ValueError:
            raise RuntimeError('TGIF session was rejected; sign in to TGIF again in ASR Settings')
        if not isinstance(payload, dict) or int(payload.get('code') or 0) != 200:
            message = str(payload.get('msg') if isinstance(payload, dict) else '')[:160]
            raise RuntimeError(f'TGIF refused the request{": " + message if message else ""}')
        return payload

    def entries(self) -> list[dict]:
        rows = self._post([('action', 'getAll'), ('page', 'acl')]).get('msg')
        if isinstance(rows, dict):
            rows = list(rows.values())
        if not isinstance(rows, list) or any(not isinstance(row, dict) or 'entryid' not in row for row in rows):
            raise RuntimeError('TGIF returned an invalid access list')
        return rows

    def add_ban(self, ids: list[str], duration: int, label: str, comment: str = ACL_COMMENT) -> None:
        fields = [('action', 'add'), ('flags', str(ACL_BAN_FLAGS)), ('duration', str(duration)),
                  ('label', label), ('comment', comment)]
        fields += [('uuid[]', value) for value in ids]
        self._post(fields)

    def remove(self, entry_id: int) -> None:
        self._post([('action', 'removeEntry'), ('entryid', str(entry_id)), ('page', 'acl')])

    def lookup_ids(self, callsign: str) -> list[str]:
        url = TGIF_API + '/dmr/userdb/' + urllib.parse.quote(callsign)
        payload = json.loads(self.opener.open(url, timeout=12).read().decode('utf-8', 'ignore'))
        if not isinstance(payload, list):
            raise RuntimeError(f'TGIF DMR ID lookup for {callsign} failed')
        ids = []
        for value in payload:
            text = str(value).strip()
            if re.fullmatch(r'[1-9][0-9]{0,8}', text) and text not in ids:
                ids.append(text)
        return ids


def acl_duration(expires_at: int, now: int) -> int:
    if expires_at <= 0:
        return -1
    remaining = max(1, expires_at - now)
    return next((value for value in ACL_DURATIONS if value >= remaining), ACL_DURATIONS[-1])


def desired_tgif_bans(author: str, now: int) -> dict[str, int]:
    """Active Global Ban callsign rules -> expiresAt (0 = permanent)."""
    rules = []
    try:
        lines = (ADMIN_ROOT / 'global-bans.list').read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        token = re.split(r'[\s,]+', line.strip(), maxsplit=1)[0].upper()
        if token and not token.startswith('#'):
            rules.append(token)
    try:
        timed = json.loads((ADMIN_ROOT / 'asr-timed-bans.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        timed = {}
    if not isinstance(timed, dict):
        raise RuntimeError('Timed-ban state is unreadable')
    desired = {}
    for rule in rules:
        # Prefix (*) and numeric node rules have no DMR ID to ban on TGIF.
        if not CALLSIGN_BAN.fullmatch(rule) or rule == author:
            continue
        record = timed.get(rule)
        expires = int(record.get('expiresAt') or 0) if isinstance(record, dict) else 0
        if expires and expires <= now:
            continue
        desired[rule] = expires
    return desired


def read_ban_sync_state() -> dict:
    try:
        payload = json.loads(ban_sync_state_path().read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {'schema': 1, 'rules': {}, 'verifiedAt': 0}
    if not isinstance(payload, dict) or not isinstance(payload.get('rules'), dict):
        return {'schema': 1, 'rules': {}, 'verifiedAt': 0}
    return payload


def ban_sync(user_id: str = NODE_SCOPE, acl: 'TgifAcl | None' = None, now: int | None = None, force: bool = False) -> dict:
    import fcntl
    now = int(time.time()) if now is None else int(now)
    if acl is None:
        try:
            acl = TgifAcl(load_token(user_id))
        except RuntimeError as exc:
            return {'ok': False, 'configured': False, 'error': str(exc)}
    lock = os.open(str(ADMIN_ROOT / '.asr-tgif-bans.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_ban_sync_state()
        records: dict[str, dict] = state['rules']
        desired = desired_tgif_bans(acl.author, now)
        # Callsigns with no DMR ID are looked up again only every recheck.
        no_id = {rule: int(at) for rule, at in (state.get('noDmrId') or {}).items()
                 if rule in desired and now - int(at) < ACL_RECHECK_SECONDS}
        unchanged = (set(desired) - set(no_id) == set(records)
                     and all(int(records[rule].get('expiresAt') or 0) == expires for rule, expires in desired.items() if rule not in no_id)
                     and not any(0 < int(rec.get('tgifExpiresAt') or 0) <= now for rec in records.values()))
        if unchanged and not force and now - int(state.get('verifiedAt') or 0) < ACL_RECHECK_SECONDS:
            return {'ok': True, 'configured': True, 'changed': False, 'cached': True, 'verified': True,
                    'talkgroup': acl.talkgroup, 'rules': sorted(records)}
        # Invalidate cached verification before any network I/O, including
        # forced attempts killed by the caller timeout.
        state['verifiedAt'] = 0
        atomic_json(ban_sync_state_path(), state)
        result = {'added': [], 'removed': [], 'noDmrId': [], 'errors': []}
        entries = {int(row['entryid']): row for row in acl.entries()}

        def ours(row: dict) -> bool:
            return (str(row.get('label') or '').startswith(ACL_LABEL_PREFIX)
                    and str(row.get('author') or '').strip().upper() == acl.author)

        # Never remove an active rule's existing ACL before its replacement
        # has been confirmed. A timeout after add can also leave an orphan
        # entry; preserve it until the current rule is reconciled.
        keep: set[int] = set()
        handled: set[int] = set()
        superseded: dict[str, set[int]] = {}
        for rule in list(records):
            record = records[rule]
            entry_id = int(record.get('entryId') or 0)
            row = entries.get(entry_id)
            if (rule in desired and int(record.get('expiresAt') or 0) == desired[rule]
                    and row is not None and ours(row) and row.get('label') == ACL_LABEL_PREFIX + rule
                    and int(row.get('flags') or 0) & ACL_BAN_FLAGS == ACL_BAN_FLAGS):
                tgif_expiry = int(row.get('expiration') or 0)
                if tgif_expiry < 0 or tgif_expiry > now:
                    keep.add(entry_id)
                    continue
            if (rule in desired and row is not None and ours(row)
                    and row.get('label') == ACL_LABEL_PREFIX + rule):
                superseded.setdefault(rule, set()).add(entry_id)
                handled.add(entry_id)
                del records[rule]
                continue
            if row is not None and ours(row) and row.get('label') == ACL_LABEL_PREFIX + rule:
                try:
                    acl.remove(entry_id)
                except Exception as exc:
                    result['errors'].append(f'{rule}: TGIF operation unverified')
                    keep.add(entry_id)
                    continue
                handled.add(entry_id)
            del records[rule]
            if rule not in desired:
                result['removed'].append(rule)
        for entry_id, row in entries.items():
            if entry_id not in keep and entry_id not in handled and ours(row):
                rule = str(row['label'])[len(ACL_LABEL_PREFIX):]
                if rule in desired:
                    superseded.setdefault(rule, set()).add(entry_id)
                    continue
                try:
                    acl.remove(entry_id)
                except Exception as exc:
                    result['errors'].append(f'entry {entry_id}: TGIF removal unverified')

        own_ids: set[str] = set()
        pending = [rule for rule in sorted(desired) if rule not in records and (force or rule not in no_id or rule in superseded)]
        if pending and acl.author:
            # Without the author's IDs we cannot safely add a ban.
            try:
                own_ids = set(acl.lookup_ids(acl.author))
            except Exception:
                result['errors'].append('TGIF author ID lookup unverified')
                pending = []
        for rule in pending:
            try:
                ids = [value for value in acl.lookup_ids(rule) if value not in own_ids]
                if not ids:
                    if rule in superseded:
                        result['errors'].append(f'{rule}: existing active entry retained; identity unverified')
                        continue
                    result['noDmrId'].append(rule)
                    no_id[rule] = now
                    continue
                no_id.pop(rule, None)
                label = ACL_LABEL_PREFIX + rule
                before = {int(row['entryid']) for row in acl.entries()}
                acl.add_ban(ids, acl_duration(desired[rule], now), label)
                created = [row for row in acl.entries()
                           if int(row['entryid']) not in before and row.get('label') == label
                           and ours(row) and int(row.get('flags') or 0) & ACL_BAN_FLAGS == ACL_BAN_FLAGS
                           and (int(row.get('expiration') or 0) < 0 if desired[rule] == 0
                                else int(row.get('expiration') or 0) > now)]
                if not created:
                    raise RuntimeError('TGIF accepted the ban but it is not on the access list')
                row = max(created, key=lambda item: int(item['entryid']))
                records[rule] = {'entryId': int(row['entryid']), 'ids': ids, 'expiresAt': desired[rule],
                                 'tgifExpiresAt': int(row.get('expiration') or -1), 'syncedAt': now}
                # Persist this acknowledgment before attempting any cleanup.
                # An interrupted cleanup can be retried without replacing the
                # newly established ACL on the next pass.
                atomic_json(ban_sync_state_path(), state)
                result['added'].append(rule)
            except Exception as exc:
                result['errors'].append(f'{rule}: TGIF operation unverified')

        # Only remove superseded entries after a verified replacement exists.
        # Keep the original policy expiry, and leave a retryable error if the
        # remote service refuses duplicate entries or cleanup.
        for rule, old_ids in superseded.items():
            if rule not in records:
                result['errors'].append(f'{rule}: existing active entry retained; replacement unverified')
                continue
            for entry_id in sorted(old_ids - {int(records[rule]['entryId'])}):
                try:
                    acl.remove(entry_id)
                except Exception:
                    result['errors'].append(f'{rule}: superseded entry cleanup unverified')

        # Verify against a fresh read of the access list.
        live = {int(row['entryid']): row for row in acl.entries()}
        wanted = ACL_BAN_FLAGS
        missing = [rule for rule, rec in records.items()
                   if int(rec['entryId']) not in live
                   or not ours(live[int(rec['entryId'])])
                   or live[int(rec['entryId'])].get('label') != ACL_LABEL_PREFIX + rule
                   or int(live[int(rec['entryId'])].get('flags') or 0) & wanted != wanted]
        result['errors'] += [f'{rule}: TGIF entry is missing or disabled' for rule in missing]
        verified = not result['errors']
        state['verifiedAt'] = now if verified else 0
        state['noDmrId'] = no_id
        atomic_json(ban_sync_state_path(), state)
        status = {'ok': verified, 'configured': True, 'changed': bool(result['added'] or result['removed']),
                  'verified': verified, 'talkgroup': acl.talkgroup, 'rules': sorted(records),
                  'updatedEpoch': now, **result}
        try:
            atomic_json(ban_sync_status_path(), status)
        except OSError:
            pass
        return status
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        os.close(lock)


# --- DMR Kick on TGIF -----------------------------------------------------
# TGIF has no plain kick: its control panel's own (disabled) "Boot" button is a
# short access-list ban. Kick is not a ban, so ASR adds a timed ACL entry only
# until TGIF has dropped the live session, then removes it again: the station
# is disconnected and may reconnect at once (a hot mic, a stuck session). If the
# removal fails, TGIF still deletes the entry itself when it ends.
# The distinct label keeps Global Ban sync from treating it as one of its own.
KICK_LABEL_PREFIX = 'ASR Kick: '
KICK_COMMENT = 'Added by AllScan Reimagined Kick; removed as soon as the station is disconnected.'
KICK_SECONDS = 900  # TGIF's shortest access-list duration (the fallback cap).
KICK_DROP_WAIT_SECONDS = 20.0


def current_session_ids(user_id: str) -> set[str]:
    """Session IDs TGIF lists on the talkgroup right now (also refreshes the card)."""
    return {str(row.get('dmrid') or row.get('id') or '') for row in collect_user(user_id).get('clients', [])}


def tgif_kick(user_id: str, client_id: str, callsign: str, acl: 'TgifAcl | None' = None,
              now: int | None = None, sessions=None, sleep=time.sleep,
              wait: float = KICK_DROP_WAIT_SECONDS) -> dict:
    """Disconnect one station from the signed-in talkgroup; it may reconnect at once."""
    now = int(time.time()) if now is None else int(now)
    client_id = str(client_id or '').strip()
    callsign = str(callsign or '').strip().upper()
    if not re.fullmatch(r'[1-9][0-9]{0,8}', client_id):
        return {'ok': False, 'error': 'A current DMR client ID is required.'}
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9_.\/-]{0,14}', callsign):
        return {'ok': False, 'error': 'Invalid DMR client callsign.'}
    if acl is None:
        try:
            acl = TgifAcl(load_token(user_id))
        except RuntimeError as exc:
            return {'ok': False, 'configured': False, 'error': str(exc)}
    try:
        if acl.author and callsign == acl.author:
            return {'ok': False, 'error': f'{callsign} owns the TGIF sign-in this node uses and cannot be kicked on TGIF.'}
        # Hold the session ID and, for a hotspot (radio ID + 2-digit ESSID), the
        # radio itself, but never an ID of the account ASR signs in with: the
        # node's own TGIF bridge session uses it.
        ids = [client_id] + ([client_id[:7]] if len(client_id) == 9 else [])
        own = set(acl.lookup_ids(acl.author)) if acl.author else set()
        own_bases = {value[:7] for value in own}
        ids = [value for value in dict.fromkeys(ids) if value not in own and value[:7] not in own_bases]
        if not ids:
            return {'ok': False, 'error': f'DMR ID {client_id} belongs to this node\'s TGIF account and cannot be kicked on TGIF.'}
        label = KICK_LABEL_PREFIX + callsign
        before = {int(row['entryid']) for row in acl.entries()}
        acl.add_ban(ids, KICK_SECONDS, label, KICK_COMMENT)
        created = [row for row in acl.entries()
                   if int(row['entryid']) not in before and str(row.get('label') or '') == label]
        if not created:
            return {'ok': False, 'error': 'TGIF accepted the Kick but it is not on the access list.'}
        row = max(created, key=lambda item: int(item['entryid']))
        entry_id = int(row['entryid'])
        expires = int(row.get('expiration') or 0)
        expires = expires if expires > 0 else now + KICK_SECONDS
        # Wait for TGIF to drop the session, then lift the block so the station
        # can come straight back. Without proof it dropped, keep the entry: an
        # early removal could cancel the disconnect.
        listed = sessions or (lambda: current_session_ids(user_id))
        dropped = False
        deadline = time.monotonic() + wait
        while True:
            try:
                if client_id not in listed():
                    dropped = True
                    break
            except Exception:
                pass
            if time.monotonic() >= deadline:
                break
            sleep(2.0)
        released = False
        if dropped:
            try:
                acl.remove(entry_id)
                released = True
            except Exception:
                released = False
        result = {'ok': dropped, 'talkgroup': acl.talkgroup, 'entryId': entry_id, 'ids': ids,
                  'disconnected': dropped, 'released': released,
                  'seconds': 0 if released else KICK_SECONDS, 'expiresAt': 0 if released else expires}
        if not dropped:
            result['error'] = (f'TGIF still lists {callsign}; it stays blocked on TGIF until the hold ends '
                               f'in {KICK_SECONDS // 60} minutes.')
        return result
    except Exception as exc:
        return {'ok': False, 'error': f'TGIF Kick failed: {str(exc)[:160]}'}


def tgif_kick_self_test() -> None:
    acl = FakeAcl('KN4EWT', {'KN4EWT': ['3135475', '313547501']}, [])
    acl.now = now = 2_000_000
    listed = {'322885001', '3228850'}
    naps: list[float] = []

    def sessions():
        # TGIF drops a station once an access-list entry for its ID exists.
        held = {str(rule['uuid']) for row in acl.rows for rule in row.get('rules', [])}
        listed.difference_update(held)
        return set(listed)

    # A hotspot session holds the session ID and the radio; once TGIF drops it,
    # the entry is removed again so the station may reconnect at once.
    done = tgif_kick('node', '322885001', 'kf8drj', acl=acl, now=now, sessions=sessions, sleep=naps.append)
    assert done['ok'] and done['disconnected'] and done['released'] and done['seconds'] == 0, done
    assert done['ids'] == ['322885001', '3228850'], done
    assert acl.calls == [f'add ASR Kick: KF8DRJ {KICK_SECONDS} 322885001,3228850', f'remove {done["entryId"]}'], acl.calls
    assert acl.rows == [], 'Kick left a block on the access list'
    # A plain radio or app session holds just that ID.
    acl.calls.clear(); listed.add('3228850')
    assert tgif_kick('node', '3228850', 'KF8DRJ', acl=acl, now=now, sessions=sessions, sleep=naps.append)['ids'] == ['3228850']
    # If TGIF never drops the session, the block is kept (it ends on its own) and reported.
    acl.calls.clear()
    stuck = tgif_kick('node', '3228850', 'KF8DRJ', acl=acl, now=now, sessions=lambda: {'3228850'},
                      sleep=naps.append, wait=0)
    assert not stuck['ok'] and not stuck['released'] and stuck['expiresAt'] == now + KICK_SECONDS, stuck
    assert 'still lists KF8DRJ' in stuck['error'] and len(acl.rows) == 1, stuck
    acl.rows.clear()
    # The node's own account, and any ID of it, is never put on the access list.
    acl.calls.clear()
    assert not tgif_kick('node', '3135475', 'KN4EWT', acl=acl, now=now, sessions=sessions)['ok']
    assert not tgif_kick('node', '313547502', 'W1AW', acl=acl, now=now, sessions=sessions)['ok']
    assert acl.calls == [], acl.calls
    # Bad input, a TGIF failure, or a missing entry is reported, never claimed.
    assert not tgif_kick('node', 'abc', 'KF8DRJ', acl=acl, now=now)['ok']
    assert not tgif_kick('node', '0', 'KF8DRJ', acl=acl, now=now)['ok']
    original_add = acl.add_ban
    acl.add_ban = lambda *args, **kwargs: None
    assert 'not on the access list' in tgif_kick('node', '3228850', 'KF8DRJ', acl=acl, now=now, sessions=sessions)['error']
    acl.add_ban = original_add
    acl.lookup_ids = lambda callsign: (_ for _ in ()).throw(RuntimeError('lookup down'))
    failed = tgif_kick('node', '3228850', 'KF8DRJ', acl=acl, now=now, sessions=sessions)
    assert not failed['ok'] and 'lookup down' in failed['error'], failed
    # Global Ban sync never removes a Kick entry.
    assert not KICK_LABEL_PREFIX.startswith(ACL_LABEL_PREFIX) and not ACL_LABEL_PREFIX.startswith(KICK_LABEL_PREFIX)
    print('TGIF DMR Kick self-test: ok')


class FakeAcl:
    """In-memory TGIF access list for the self-test."""

    def __init__(self, author: str, userdb: dict[str, list[str]], entries: list[dict] | None = None):
        self.talkgroup, self.author, self.userdb = '12345', author, userdb
        self.rows = list(entries or [])
        self.next_id = 100
        self.now = 0
        self.calls: list[str] = []

    def entries(self):
        return [dict(row) for row in self.rows]

    def add_ban(self, ids, duration, label, comment=None):
        self.calls.append(f'add {label} {duration} {",".join(ids)}')
        self.next_id += 1
        expiry = -1 if duration < 0 else self.now + duration
        self.rows.append({'entryid': self.next_id, 'flags': ACL_BAN_FLAGS, 'label': label, 'author': self.author,
                          'expiration': expiry, 'rules': [{'uuid': int(value)} for value in ids]})

    def remove(self, entry_id):
        self.calls.append(f'remove {entry_id}')
        self.rows = [row for row in self.rows if int(row['entryid']) != entry_id]

    def lookup_ids(self, callsign):
        return list(self.userdb.get(callsign, []))


def ban_sync_self_test(root: Path) -> None:
    global ADMIN_ROOT
    original = ADMIN_ROOT
    ADMIN_ROOT = root / 'admin'
    ADMIN_ROOT.mkdir(parents=True)
    try:
        def policy(rules, timed=None):
            (ADMIN_ROOT / 'global-bans.list').write_text('# Managed\n' + ''.join(r + '\n' for r in rules))
            (ADMIN_ROOT / 'asr-timed-bans.json').write_text(json.dumps(timed or {}))

        manual = {'entryid': 3, 'flags': 179, 'label': 'VK1JTPermanent Ban', 'author': 'KN4EWT', 'expiration': -1}
        acl = FakeAcl('KN4EWT', {'KN4EWT': ['3135475'], 'KF8DRJ': ['3100001', '310000101'], 'N0ID': []}, [manual])
        acl.now = now = 1_000_000
        assert acl_duration(0, now) == -1 and acl_duration(now + 900, now) == 900
        assert acl_duration(now + 3601, now) == 43200 and acl_duration(now + 30 * 86400, now) == 2419200
        # A timed ban is mirrored with every DMR ID; prefix, node and own-callsign rules are not.
        policy(['KF8DRJ', 'N0ID', 'W1*', '674982', 'KN4EWT'], {'KF8DRJ': {'createdAt': now, 'expiresAt': now + 3600}})
        first = ban_sync(acl=acl, now=now)
        assert first['ok'] and first['added'] == ['KF8DRJ'] and first['noDmrId'] == ['N0ID'], first
        assert acl.calls == ['add ASR Global Ban: KF8DRJ 3600 3100001,310000101'], acl.calls
        assert ban_sync(acl=acl, now=now + 30).get('cached')
        # Re-banning permanently replaces the timed entry.
        policy(['KF8DRJ'])
        acl.calls.clear()
        again = ban_sync(acl=acl, now=now + 60)
        assert again['ok'] and acl.calls == ['add ASR Global Ban: KF8DRJ -1 3100001,310000101', 'remove 101'], acl.calls
        # An entry deleted on TGIF by hand is put back while the ASR ban stands.
        acl.rows = [row for row in acl.rows if row['entryid'] != 102]
        acl.calls.clear()
        assert ban_sync(acl=acl, now=now + 120, force=True)['ok']
        assert acl.calls == ['add ASR Global Ban: KF8DRJ -1 3100001,310000101'], acl.calls
        # Unban removes only ASR's entry; the hand-made TGIF entry is never touched.
        policy([])
        acl.calls.clear()
        gone = ban_sync(acl=acl, now=now + 180)
        assert gone['ok'] and gone['removed'] == ['KF8DRJ'] and acl.calls == ['remove 103'], acl.calls
        assert [row['entryid'] for row in acl.rows] == [3]
        # An ASR entry left behind by lost state is cleaned up; another author's look-alike is not.
        acl.rows.append({'entryid': 200, 'flags': ACL_BAN_FLAGS, 'label': ACL_LABEL_PREFIX + 'X1ABC', 'author': 'KN4EWT', 'expiration': -1})
        acl.rows.append({'entryid': 201, 'flags': ACL_BAN_FLAGS, 'label': ACL_LABEL_PREFIX + 'X1ABC', 'author': 'KE7WIL', 'expiration': -1})
        acl.calls.clear()
        assert ban_sync(acl=acl, now=now + 240, force=True)['ok'] and acl.calls == ['remove 200'], acl.calls
        # A timed ban that has ended in ASR is removed even before the expire job runs.
        policy(['KF8DRJ'], {'KF8DRJ': {'createdAt': now, 'expiresAt': now + 1000}})
        acl.now = now + 300
        assert ban_sync(acl=acl, now=now + 300)['added'] == ['KF8DRJ']
        acl.calls.clear()
        ended = ban_sync(acl=acl, now=now + 1001)
        assert ended['removed'] == ['KF8DRJ'] and acl.calls == ['remove 104'], acl.calls
        # A TGIF failure is reported, never claimed as synced.
        policy(['KF8DRJ'])
        acl.lookup_ids = lambda callsign: (_ for _ in ()).throw(RuntimeError('lookup down'))
        failed = ban_sync(acl=acl, now=now + 1100)
        assert not failed['ok'] and not failed['verified'] and 'TGIF author ID lookup unverified' in failed['errors'], failed
        assert not ban_sync(acl=acl, now=now + 1110).get('cached'), 'a failed sync must retry'
        del acl.lookup_ids
        assert ban_sync(acl=acl, now=now + 1120)['ok']
        entries = acl.entries
        acl.entries = lambda: (_ for _ in ()).throw(TimeoutError('private upstream detail'))
        try:
            ban_sync(acl=acl, now=now + 1130, force=True)
        except TimeoutError:
            pass
        else:
            raise AssertionError('outage must not verify')
        assert read_ban_sync_state()['verifiedAt'] == 0
        acl.entries = entries
        assert not ban_sync(acl=acl, now=now + 1140).get('cached')
        # Interrupted sync can leave a remote ACL without its local record.
        # A failed replacement must not delete that still-active entry.
        before_rows = acl.entries()
        state = read_ban_sync_state()
        state['rules'] = {}
        state['verifiedAt'] = 0
        atomic_json(ban_sync_state_path(), state)
        add = acl.add_ban
        acl.add_ban = lambda *args: (_ for _ in ()).throw(TimeoutError())
        failed = ban_sync(acl=acl, now=now + 1150)
        assert not failed['verified'] and acl.entries() == before_rows
        acl.add_ban = add
        assert ban_sync(acl=acl, now=now + 1160)['verified']
        assert len([row for row in acl.entries() if row.get('label') == ACL_LABEL_PREFIX + 'KF8DRJ']) == 1
    finally:
        ADMIN_ROOT = original
    print('TGIF Global Ban sync self-test: ok')


def self_test() -> None:
    tgif_kick_self_test()
    with tempfile.TemporaryDirectory(prefix='asr-tgif-ban-sync-test-') as temp:
        saved_runtime = RUNTIME
        globals()['RUNTIME'] = Path(temp) / 'runtime'
        try:
            ban_sync_self_test(Path(temp))
        finally:
            globals()['RUNTIME'] = saved_runtime
    assert valid_user_id('12') == '12'
    assert valid_user_id(NODE_SCOPE) == NODE_SCOPE
    assert valid_callsign('ke7wil') == 'KE7WIL'
    sample = {'cookies': [{'name': 'PHPSESSID', 'value': 'abc123', 'expires': 0}]}
    assert cookie_header(sample) == 'PHPSESSID=abc123'
    assert failure_snapshot('12', 'KE7WIL', '12345', 'TGIF session authentication was rejected', 100)['reauthRequired']
    assert not failure_snapshot('12', 'KE7WIL', '12345', 'temporary network timeout', 100)['reauthRequired']
    test_tg = '12345'
    sessions: dict[str, dict] = {}
    for index, call in enumerate(['CLIENT-A', 'CLIENT-B', 'CLIENT-C', 'CLIENT-D', 'CLIENT-E'], 1):
        update_session_roster(sessions, {'uuid': str(index), 'callsign': call, 'state': '1', 'ts2_talkgroup': test_tg}, test_tg, 100)
    assert len(sessions) == 5
    update_session_roster(sessions, {'uuid': '3', 'callsign': 'CLIENT-C', 'state': '1', 'ts2_talkgroup': test_tg, 'tx': True}, test_tg, 101)
    assert len(sessions) == 5 and {row['callsign'] for row in sessions.values()} == {'CLIENT-A','CLIENT-B','CLIENT-C','CLIENT-D','CLIENT-E'}
    update_session_roster(sessions, {'uuid': '3', 'callsign': 'CLIENT-C', 'state': '0', 'ts2_talkgroup': test_tg, 'tx': False}, test_tg, 102)
    assert len(sessions) == 4, 'TGIF state=0 did not remove a disconnected client'
    update_session_roster(sessions, {'uuid': '3', 'event': 'disconnect'}, test_tg, 103)
    assert len(sessions) == 4 and all(row['callsign'] != 'CLIENT-C' for row in sessions.values())
    update_session_roster(sessions, {'uuid': '2', 'callsign': 'CLIENT-B', 'state': '1', 'ts2_talkgroup': test_tg, 'tx': True}, test_tg, 104)
    assert len(sessions) == 4 and sessions['2']['callsign'] == 'CLIENT-B'
    # A current-talker-only partial update cannot create or replace the connection snapshot.
    before = dict(sessions)
    assert update_session_roster(sessions, {'uuid': '999', 'callsign': 'TALKER-ONLY', 'state': '1'}, test_tg, 105) == 'talker-only'
    assert sessions == before
    assert is_local_bridge_session({'callsign': 'KE7WIL', 'description': 'KE7WIL ASL to DMR B'}, 'KE7WIL')
    assert not is_local_bridge_session({'callsign': 'N1ABC', 'description': 'N1ABC ASL to DMR B'}, 'KE7WIL')
    assert not is_local_bridge_session({'callsign': 'KE7WIL', 'description': 'Personal hotspot'}, 'KE7WIL')
    fixture = {'bridges': [{'mode': 'dmr', 'backendMode': 'managed', 'cardType': 'standard',
                            'node': '1001', 'title': 'DMR Bridge', 'dmrCallsign': 'N0CALL',
                            'dmrId': '1234567', 'dmrNetworkId': '123456799'}]}
    local = {'callsign': 'N0CALL', 'dmrid': '123456799', 'description': 'DMR Standard 1001',
             'location': 'ASR', 'package_id': 'MMDVM_DMO'}
    assert is_managed_bridge_session(local, 'N0CALL', fixture)
    assert is_managed_bridge_session(dict(local, description='DMR Bridge'), 'N0CALL', fixture)
    assert not is_managed_bridge_session(dict(local, dmrid='123456702'), 'N0CALL', fixture)
    assert not is_managed_bridge_session(dict(local, description='Personal hotspot'), 'N0CALL', fixture)
    assert not is_managed_bridge_session(dict(local, location='Home'), 'N0CALL', fixture)
    assert not is_managed_bridge_session(dict(local, dmrid='765432199'), 'N0CALL', fixture)
    assert not is_managed_bridge_session(dict(local, description='DMR Standard 1002'), 'N0CALL', fixture)
    original_paths = (STATE, RUNTIME, TOKENS, SNAPSHOTS, CHALLENGES, JOURNALS)
    original_login = login_to_tgif
    original_collect = collect_user
    with tempfile.TemporaryDirectory(prefix='asr-tgif-session-test-') as temp:
        root = Path(temp)
        globals()['STATE'] = root / 'state'
        globals()['RUNTIME'] = root / 'runtime'
        globals()['TOKENS'] = STATE / 'tokens'
        globals()['JOURNALS'] = STATE / 'journals'
        globals()['SNAPSHOTS'] = RUNTIME / 'snapshots'
        globals()['CHALLENGES'] = RUNTIME / 'challenges'
        ensure_storage()
        issued = iter(['first-cookie', 'replacement-cookie'])
        globals()['login_to_tgif'] = lambda callsign, secret, talkgroup, captcha='', challenge=None: {
            'cookies': [{'name': 'PHPSESSID', 'value': next(issued), 'domain': 'tgif.network', 'path': '/', 'secure': True, 'expires': 0}],
            'controlUrl': TGIF_BASE + '/tgcontrol.php',
        }
        atomic_json(token_path('12'), {'userId': '12', 'callsign': 'KE7WIL', 'talkgroup': test_tg,
                    'cookies': [{'name': 'PHPSESSID', 'value': 'legacy-cookie', 'expires': 0}]})
        migrate_legacy_node_session()
        assert token_path(NODE_SCOPE).is_file() and load_token(NODE_SCOPE)['userId'] == NODE_SCOPE
        assert not token_path('12').exists() and (STATE / '.node-scope-migrated.json').is_file()
        token_path(NODE_SCOPE).unlink()
        globals()['collect_user'] = lambda user_id: public_status(user_id)
        first = login_user(NODE_SCOPE, 'KE7WIL', test_tg, 'first-password')
        token_file = token_path(NODE_SCOPE)
        token_text = token_file.read_text(encoding='utf-8')
        assert first['configured'] and 'first-password' not in token_text
        assert token_file.stat().st_mode & 0o777 == 0o600
        second = login_user(NODE_SCOPE, 'KE7WIL', test_tg, 'replacement-password')
        replacement_text = token_file.read_text(encoding='utf-8')
        assert second['configured'] and 'replacement-password' not in replacement_text
        assert 'first-cookie' not in replacement_text and 'replacement-cookie' in replacement_text
        globals()['RUNTIME'] = root / 'runtime-after-reboot'
        globals()['SNAPSHOTS'] = RUNTIME / 'snapshots'
        globals()['CHALLENGES'] = RUNTIME / 'challenges'
        ensure_storage()
        atomic_json(snapshot_path(NODE_SCOPE), {'ok': True, 'configured': True, 'updatedEpoch': int(time.time()), 'clients': [], 'cookies': ['must-not-leak'], 'token': 'must-not-leak', 'password': 'must-not-leak'})
        public = public_status(NODE_SCOPE)
        assert public['configured'] and not any(key in public for key in ('cookies', 'token', 'password', 'secret'))
        assert not logout_user(NODE_SCOPE)['configured']
    globals()['STATE'], globals()['RUNTIME'], globals()['TOKENS'], globals()['SNAPSHOTS'], globals()['CHALLENGES'], globals()['JOURNALS'] = original_paths
    globals()['login_to_tgif'] = original_login
    globals()['collect_user'] = original_collect
    print('node-wide TGIF session helper self-test: ok')


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest='command', required=True)
    login = sub.add_parser('login'); login.add_argument('user_id'); login.add_argument('callsign'); login.add_argument('--talkgroup', required=True); login.add_argument('--captcha', default='')
    status = sub.add_parser('status'); status.add_argument('user_id')
    logout = sub.add_parser('logout'); logout.add_argument('user_id')
    collect = sub.add_parser('collect'); collect.add_argument('user_id')
    sub.add_parser('collect-all'); sub.add_parser('monitor-all'); sub.add_parser('self-test')
    sync = sub.add_parser('ban-sync'); sync.add_argument('user_id'); sync.add_argument('--force', action='store_true')
    kick = sub.add_parser('kick'); kick.add_argument('user_id'); kick.add_argument('client_id'); kick.add_argument('callsign')
    args = parser.parse_args()
    if args.command == 'self-test':
        # Never read the installed node's private session snapshots in tests.
        with tempfile.TemporaryDirectory(prefix='asr-tgif-self-test-') as test_dir:
            root = Path(test_dir)
            globals().update(STATE=root/'state', RUNTIME=root/'runtime',
                             TOKENS=root/'state'/'tokens', SNAPSHOTS=root/'runtime'/'snapshots',
                             CHALLENGES=root/'runtime'/'challenges', JOURNALS=root/'state'/'journals')
            self_test()
        return 0
    if os.geteuid() != 0: parser.error('run as root')
    ensure_storage()
    migrate_legacy_node_session()
    if args.command == 'login':
        secret = sys.stdin.readline().rstrip('\r\n')
        print(json.dumps(login_user(args.user_id, args.callsign, args.talkgroup, secret, args.captcha), separators=(',', ':'))); return 0
    if args.command == 'status': print(json.dumps(public_status(args.user_id), separators=(',', ':'))); return 0
    if args.command == 'logout': print(json.dumps(logout_user(args.user_id), separators=(',', ':'))); return 0
    if args.command == 'collect': print(json.dumps(collect_user(args.user_id), separators=(',', ':'))); return 0
    if args.command == 'collect-all': return collect_all()
    if args.command == 'monitor-all': monitor_all(); return 0
    if args.command == 'ban-sync':
        try:
            result = ban_sync(valid_user_id(args.user_id), force=args.force)
        except Exception as exc:
            # Always return machine-readable failure, without vendor response
            # text, cookies, credentials or a traceback.
            reason = "timeout" if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError) else "sync_unverified"
            result = {"ok": False, "configured": True, "verified": False,
                      "reason": reason, "error": "TGIF ban synchronization could not be verified."}
        print(json.dumps(result, separators=(',', ':'))); return 0 if result.get('ok') else 1
    if args.command == 'kick':
        result = tgif_kick(valid_user_id(args.user_id), args.client_id, args.callsign)
        print(json.dumps(result, separators=(',', ':'))); return 0 if result.get('ok') else 1
    return 2


if __name__ == '__main__': raise SystemExit(main())
