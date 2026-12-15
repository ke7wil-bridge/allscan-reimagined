#!/usr/bin/env python3
"""Read-only EchoLink module readiness check. No reloads or restarts."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.request

DIRECTORY_URL = 'https://www.echolink.org/logins.jsp'
DIRECTORY_MAX_BYTES = 2 * 1024 * 1024
DIRECTORY_STALE_SECONDS = 15 * 60
MODULE = 'chan_echolink.so'
MODULE_DIR_CANDIDATES = ('/usr/lib/x86_64-linux-gnu/asterisk/modules', '/usr/lib/asterisk/modules')

def config_state(contents: str) -> str:
    matches = []
    for line in contents.splitlines():
        line = re.split(r'[;#]', line, maxsplit=1)[0].strip()
        match = re.fullmatch(r'(load|noload)\s*=\s*chan_echolink\.so', line, re.I)
        if match: matches.append(match.group(1).lower())
    if 'noload' in matches: return 'disabled'
    if 'load' in matches: return 'enabled'
    return 'automatic-or-unspecified'

def discover_module_path(asterisk_conf: Path = Path('/etc/asterisk/asterisk.conf')) -> Path:
    try:
        text = asterisk_conf.read_text()
    except OSError:
        text = ''
    match = re.search(r'(?m)^\s*astmoddir\s*=>?\s*(/[^\s;]+)', text)
    directories = ([match.group(1)] if match else []) + list(MODULE_DIR_CANDIDATES)
    for directory in directories:
        candidate = Path(directory) / MODULE
        if candidate.is_file():
            return candidate
    return Path(directories[0]) / MODULE


def identity(echolink_conf: Path) -> tuple[str, str]:
    try:
        text = echolink_conf.read_text()
    except OSError:
        return '', ''
    values = {}
    for line in text.splitlines():
        line = re.split(r'(?<!\\)[;#]', line, maxsplit=1)[0].strip()
        match = re.fullmatch(r'(call|node)\s*=\s*([^\s]+)', line, re.I)
        if match and match.group(1).lower() not in values:
            values[match.group(1).lower()] = match.group(2)
    call, node = values.get('call', '').upper(), values.get('node', '')
    if not re.fullmatch(r'[A-Z0-9-]{3,16}', call) or not re.fullmatch(r'[0-9]{1,10}', node):
        return '', ''
    if call == 'INVALID' or int(node) == 0:
        return '', ''
    return call, str(int(node))


def cached_registration(echolink_conf: Path, asterisk='asterisk') -> str:
    call, node = identity(echolink_conf)
    if not call or not node:
        return 'unavailable'
    try:
        proc = subprocess.run([asterisk, '-rx', f'echolink dbget nodename {node}'],
                              capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return 'unavailable'
    if proc.returncode != 0:
        return 'unavailable'
    return 'verified' if re.search(rf'^\s*{re.escape(node)}\|{re.escape(call)}\|', proc.stdout, re.M | re.I) else 'missing'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _DirectoryParser(HTMLParser):
    def __init__(self, call, node):
        super().__init__(convert_charrefs=True)
        self.call, self.node = call, node
        self.row = None
        self.cell = None
        self.header = []
        self.count = 0
        self.matches = []

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag == 'td' and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        # The provider nests the heading inside layout tables.
        if ('As of' in data or 'Total Logged In:' in data) and len(self.header) < 8:
            self.header.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None and self.row is not None:
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            if len(self.row) == 5:
                call, _, status, _, node = self.row
                if re.fullmatch(r'[0-9]{1,10}', node) and status.upper() in {'ON', 'BUSY'}:
                    self.count += 1
                    node = str(int(node))
                    if call.upper() == self.call or node == self.node:
                        self.matches.append((call.upper(), node))
            self.row = self.cell = None


def fetch_directory() -> bytes:
    request = urllib.request.Request(DIRECTORY_URL, headers={'User-Agent': 'AllScan-Reimagined-health/1', 'Accept': 'text/html'})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=8) as response:
        if response.geturl() != DIRECTORY_URL or response.status != 200:
            raise ValueError('unexpected EchoLink directory response')
        raw = response.read(DIRECTORY_MAX_BYTES + 1)
    if len(raw) > DIRECTORY_MAX_BYTES:
        raise ValueError('oversized EchoLink directory')
    return raw


def remote_registration(raw: bytes, call: str, node: str, now: float) -> str:
    if len(raw) > DIRECTORY_MAX_BYTES:
        return 'unavailable'
    try:
        parser = _DirectoryParser(call, node)
        parser.feed(raw.decode('utf-8', errors='replace'))
        parser.close()
        header = ' '.join(parser.header)
        stamp = re.search(r'As of\s+(\d{1,2} [A-Za-z]{3} \d{4} \d{2}:\d{2}:\d{2})\s+UTC', header)
        total = re.search(r'Total Logged In:\s*(\d+)', header)
        if not stamp or not total or parser.count != int(total.group(1)) or parser.count == 0:
            return 'unavailable'
        observed = datetime.strptime(stamp.group(1), '%d %b %Y %H:%M:%S').replace(tzinfo=timezone.utc).timestamp()
        if observed > now + 60:
            return 'unavailable'
        if now - observed > DIRECTORY_STALE_SECONDS:
            return 'stale'
        if parser.matches == [(call, node)]:
            return 'verified'
        return 'missing' if not parser.matches else 'unavailable'
    except (ValueError, TypeError, OverflowError):
        return 'unavailable'


def registration(echolink_conf: Path, directory_fn=fetch_directory, clock=time.time) -> str:
    call, node = identity(echolink_conf)
    if not call or not node:
        return 'unavailable'
    try:
        return remote_registration(directory_fn(), call, node, clock())
    except (OSError, ValueError, TypeError):
        return 'unavailable'


def check(modules_conf: Path, module_path: Path | None = None, asterisk='asterisk', *,
          asterisk_conf: Path = Path('/etc/asterisk/asterisk.conf'),
          echolink_conf: Path | None = None, directory_fn=fetch_directory, clock=time.time) -> dict:
    try:
        contents = modules_conf.read_text()
        configured = config_state(contents)
    except OSError:
        configured = 'unknown'
    module_path = module_path or discover_module_path(asterisk_conf)
    installed = module_path.is_file()
    try:
        proc = subprocess.run([asterisk, '-rx', 'module show like chan_echolink.so'], capture_output=True, text=True, timeout=8)
        loaded = proc.returncode == 0 and bool(re.search(r'(?im)^chan_echolink\.so\s+.*\bRunning\b', proc.stdout))
    except (OSError, subprocess.TimeoutExpired):
        loaded = False
    enabled = installed and configured != 'disabled' and loaded and echolink_conf is not None
    cached = cached_registration(echolink_conf, asterisk) if enabled else 'not-checked'
    remote = registration(echolink_conf, directory_fn, clock) if enabled else 'not-checked'
    if not installed: reason = 'EchoLink module binary is missing.'
    elif configured == 'disabled': reason = 'modules.conf disables EchoLink (noload = chan_echolink.so).'
    elif not loaded: reason = 'EchoLink module is not running in Asterisk.'
    elif remote == 'verified': reason = 'Module running; directory registration verified.'
    elif remote == 'missing': reason = 'Module running; directory registration missing.'
    elif remote == 'stale': reason = 'Module running; remote directory snapshot stale.'
    else: reason = 'Module running; registration unavailable.'
    return {'installed': installed, 'configState': configured, 'loaded': loaded,
            'operational': installed and configured != 'disabled' and loaded,
            'modulePath': str(module_path), 'registration': remote, 'cachedDirectoryEntry': cached, 'reason': reason,
            'readOnly': True}

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--modules-conf', type=Path, default=Path('/etc/asterisk/modules.conf'))
    p.add_argument('--module-path', type=Path)
    p.add_argument('--asterisk-conf', type=Path, default=Path('/etc/asterisk/asterisk.conf'))
    p.add_argument('--echolink-conf', type=Path, default=Path('/etc/asterisk/echolink.conf'))
    args = p.parse_args()
    print(json.dumps(check(args.modules_conf, args.module_path, asterisk_conf=args.asterisk_conf,
                           echolink_conf=args.echolink_conf), indent=2))
