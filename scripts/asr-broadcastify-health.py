#!/usr/bin/env python3
"""Read-only local and remote Broadcastify health; never restarts services."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

STREAM_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
FEED_ID = re.compile(r'^[0-9]{1,12}$')
API_URL = 'https://api.broadcastify.com/owner/'
REMOTE_CONFIG = Path('/etc/allscan-reimagined/broadcastify-health.json')
REMOTE_CACHE = Path('/run/allscan-reimagined/broadcastify-health')
MAX_BODY = 64 * 1024
STALE_AFTER = 15 * 60


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def protected_json(path: Path, owner_uid: int = 0) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        meta = os.fstat(handle.fileno())
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != owner_uid or meta.st_nlink != 1
                or meta.st_mode & 0o077 or meta.st_size > MAX_BODY):
            raise PermissionError('unsafe Broadcastify credential file')
        raw = handle.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise ValueError('oversized Broadcastify credential file')
    payload = json.loads(raw)
    if not isinstance(payload, dict) or payload.get('schema') != 1 or not isinstance(payload.get('streams'), dict):
        raise ValueError('invalid Broadcastify credential file')
    return payload


def remote_configs(path: Path = REMOTE_CONFIG, owner_uid: int = 0) -> dict[str, dict]:
    try:
        payload = protected_json(path, owner_uid)
    except (OSError, ValueError, TypeError):
        return {}
    result = {}
    for stream_id, item in payload['streams'].items():
        if (not isinstance(stream_id, str) or not STREAM_ID.fullmatch(stream_id)
                or not isinstance(item, dict)):
            continue
        feed_id = str(item.get('feedId', ''))
        username, password = item.get('username'), item.get('password')
        if (FEED_ID.fullmatch(feed_id) and isinstance(username, str) and 1 <= len(username) <= 128
                and isinstance(password, str) and 1 <= len(password) <= 256):
            result[stream_id] = {'feedId': feed_id, 'username': username, 'password': password}
    return result


def api_request(item: dict) -> bytes:
    body = urllib.parse.urlencode({'a': 'feed', 'type': 'json', 'feedId': item['feedId'],
                                   'u': item['username'], 'p': item['password']}).encode()
    request = urllib.request.Request(API_URL, data=body, method='POST',
                                     headers={'Content-Type': 'application/x-www-form-urlencoded',
                                              'Accept': 'application/json',
                                              'User-Agent': 'AllScan-Reimagined-health/1'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(request, timeout=8) as response:
        if response.geturl() != API_URL or response.status != 200:
            raise ValueError('unexpected Broadcastify response')
        raw = response.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        raise ValueError('oversized Broadcastify response')
    return raw


def remote_feed_online(payload, expected_feed_id: str) -> bool:
    # Accept only an explicit feed record, never a generic API success status.
    if not isinstance(payload, dict) or not FEED_ID.fullmatch(expected_feed_id):
        raise ValueError('invalid Broadcastify feed response')
    record = payload.get('feed', payload)
    if not isinstance(record, dict):
        raise ValueError('invalid Broadcastify feed record')
    ids = []
    states = set()
    for key, value in record.items():
        normalized = re.sub(r'[^a-z]', '', str(key).lower())
        if normalized == 'feedid':
            if type(value) not in (str, int) or not FEED_ID.fullmatch(str(value)):
                raise ValueError('invalid Broadcastify feed identity')
            ids.append(str(value))
        if normalized in {'online', 'isonline', 'feedstatus', 'status'}:
            if value is True or type(value) is int and value == 1 or isinstance(value, str) and value.strip().lower() in {'online', 'up', 'active', '1'}:
                states.add(True)
            elif value is False or type(value) is int and value == 0 or isinstance(value, str) and value.strip().lower() in {'offline', 'down', 'inactive', '0'}:
                states.add(False)
            else:
                raise ValueError('unrecognized Broadcastify feed status')
    if not ids or set(ids) != {expected_feed_id} or len(states) != 1:
        raise ValueError('unbound or conflicting Broadcastify feed status')
    return states.pop()


def write_cache(cache_dir: Path, stream_id: str, feed_id: str, online: bool, now: int, owner_uid: int = 0) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True, mode=0o755)
    meta = cache_dir.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != owner_uid or meta.st_mode & 0o022:
        raise PermissionError('unsafe Broadcastify cache directory')
    fd, temporary = tempfile.mkstemp(prefix='.remote-', dir=cache_dir)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump({'schema': 2, 'stream': stream_id, 'feedId': feed_id, 'online': online, 'checkedEpoch': now}, handle)
            handle.write('\n')
        os.chmod(temporary, 0o644)
        os.replace(temporary, cache_dir / f'{stream_id}.json')
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_cache(cache_dir: Path, stream_id: str, feed_id: str, owner_uid: int = 0) -> dict | None:
    try:
        directory = cache_dir.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != owner_uid or directory.st_mode & 0o022:
            return None
        fd = os.open(cache_dir / f'{stream_id}.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            meta = os.fstat(handle.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid != owner_uid or meta.st_nlink != 1 or meta.st_mode & 0o022 or meta.st_size > 4096:
                return None
            payload = json.load(handle)
        if (payload.get('schema') == 2 and payload.get('stream') == stream_id
                and payload.get('feedId') == feed_id and type(payload.get('online')) is bool and type(payload.get('checkedEpoch')) is int):
            return payload
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def remote_status(stream_id: str, item: dict, cache_dir: Path = REMOTE_CACHE,
                  request_fn=api_request, clock=time.time, owner_uid: int = 0) -> dict:
    now = int(clock())
    try:
        online = remote_feed_online(json.loads(request_fn(item)), item['feedId'])
        write_cache(cache_dir, stream_id, item['feedId'], online, now, owner_uid)
        return {'configured': True, 'online': online,
                'state': 'remote-ingest-confirmed' if online else 'remote-ingest-offline',
                'checkedEpoch': now, 'lastSuccessEpoch': now}
    except (OSError, ValueError, TypeError, RecursionError):
        cached = read_cache(cache_dir, stream_id, item['feedId'], owner_uid)
        last = cached['checkedEpoch'] if cached and 0 < cached['checkedEpoch'] <= now else None
        return {'configured': True, 'online': None,
                'state': 'remote-status-stale' if last is not None and now - last > STALE_AFTER else 'remote-status-unavailable',
                'checkedEpoch': now, 'lastSuccessEpoch': last}


def snapshot(config_dir: Path, fifo_dir: Path, systemctl='systemctl', *,
             remote_config: Path = REMOTE_CONFIG, cache_dir: Path = REMOTE_CACHE,
             request_fn=api_request, clock=time.time, owner_uid: int = 0) -> dict:
    streams = []
    remotes = remote_configs(remote_config, owner_uid)
    if config_dir.is_dir():
        for config in sorted(config_dir.glob('*.conf')):
            name = config.stem
            if not STREAM_ID.fullmatch(name) or config.is_symlink() or not config.is_file():
                continue
            unit = f'asl-broadcastify@{name}.service'
            try:
                result = subprocess.run([systemctl, 'is-active', unit], capture_output=True, text=True, timeout=5)
                service = result.stdout.strip() if result.stdout.strip() else 'unknown'
                active = result.returncode == 0 and service == 'active'
            except (OSError, subprocess.TimeoutExpired):
                service, active = 'unknown', False
            fifo = fifo_dir / f'{name}.fifo'
            try:
                fifo_exists = stat.S_ISFIFO(fifo.lstat().st_mode) and not fifo.is_symlink()
            except OSError:
                fifo_exists = False
            remote = (remote_status(name, remotes[name], cache_dir, request_fn, clock, owner_uid)
                      if name in remotes else {'configured': False, 'online': None,
                                               'state': 'remote-ingest-unverified',
                                               'checkedEpoch': None, 'lastSuccessEpoch': None})
            streams.append({'id': name, 'service': unit, 'serviceState': service,
                            'fifoPresent': fifo_exists, 'healthy': active and fifo_exists,
                            'reason': 'ok' if active and fifo_exists else 'service-inactive-or-fifo-missing',
                            'remote': remote})
    return {'schema': 2, 'configured': bool(streams), 'streams': streams,
            'scope': 'read-only-local-and-provider-owner-api',
            'note': 'Remote status verifies provider ingest availability, not audio content'}

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--config-dir', type=Path, default=Path('/etc/asterisk/broadcastify'))
    parser.add_argument('--fifo-dir', type=Path, default=Path('/var/lib/asterisk'))
    parser.add_argument('--remote-config', type=Path, default=REMOTE_CONFIG)
    parser.add_argument('--cache-dir', type=Path, default=REMOTE_CACHE)
    args = parser.parse_args()
    print(json.dumps(snapshot(args.config_dir, args.fifo_dir, remote_config=args.remote_config,
                              cache_dir=args.cache_dir), indent=2))
