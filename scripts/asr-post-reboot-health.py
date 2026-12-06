#!/usr/bin/env python3
"""Read-only post-boot ASR dependency check; never restarts services (#131)."""
from __future__ import annotations
import argparse
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

CORE = ('asterisk.service', 'apache2.service')
TIMERS = ('allscan-reimagined-node-diagnostics.timer', 'allscan-reimagined-release-check.timer')
BRIDGE_MODES = {'m17', 'p25', 'nxdn', 'ysf', 'dmr', 'beacon'}


def inspect(config: dict, runner=subprocess.run) -> dict:
    checks = []
    container = asterisk_container()
    core = tuple(u for u in CORE if not (container and u == 'asterisk.service'))
    units = [(unit, 'service') for unit in core] + [(unit, 'timer') for unit in TIMERS]
    for unit, kind in units:
        try:
            result = runner(['systemctl', 'show', unit, '--property=LoadState,ActiveState,SubState', '--no-pager'],
                            capture_output=True, text=True, timeout=5, check=False)
            fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
            active = fields.get('ActiveState') == 'active'
            loaded = fields.get('LoadState') == 'loaded'
            checks.append({'unit': unit, 'kind': kind, 'ok': result.returncode == 0 and loaded and active,
                           'state': fields.get('ActiveState', 'unknown'), 'loaded': loaded})
        except (OSError, subprocess.TimeoutExpired):
            checks.append({'unit': unit, 'kind': kind, 'ok': False, 'state': 'unavailable', 'loaded': False})
    if container:
        checks.append(container_check(container, runner))
    bridges = config.get('bridges', [])
    if not isinstance(bridges, list):
        return {'ok': False, 'checks': checks, 'error': 'invalid bridge configuration'}
    hub_node = str(config.get('node', ''))
    managed = [b for b in bridges if isinstance(b, dict) and b.get('backendMode') == 'managed'
               and str(b.get('mode', '')).lower() in BRIDGE_MODES]
    established, link_error = (None, '')
    if managed and hub_node.isdigit():
        established, link_error = established_links(hub_node, runner)
        if established is None:
            established = set()
    # Only check services explicitly configured as managed. Never treat
    # operator-disabled or display-only bridges as failed connectivity.
    for bridge in bridges:
        if not isinstance(bridge, dict) or bridge.get('backendMode') != 'managed':
            continue
        mode = str(bridge.get('mode', '')).lower()
        if mode not in BRIDGE_MODES:
            continue
        node = str(bridge.get('node', ''))
        if established is None or not node.isdigit():
            # No hub node or link list: report inventory only, never invent state.
            checks.append({'kind': 'bridge-config', 'mode': mode, 'node': node,
                           'ok': True, 'state': 'configured-not-connectivity-verified'})
            continue
        checks.append(bridge_link_check(mode, node, bridge.get('manualDisconnect') is True,
                                        node in established, link_error))
    warnings = [item for item in checks if item.get('warning')]
    return {'ok': all(item['ok'] for item in checks), 'checks': checks, 'warnings': warnings}


def asterisk_container() -> str:
    """Docker-based ASL installs run Asterisk in a container (same variable as
    node diagnostics). Only a plain container name is accepted."""
    name = os.getenv('ASR_ASTERISK_LOG_CONTAINER', '').strip()
    return name if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', name) else ''


def asterisk_cmd(command: str) -> list:
    container = asterisk_container()
    return (['/usr/bin/docker', 'exec', container] if container else []) + ['asterisk', '-rx', command]


def container_check(container: str, runner) -> dict:
    try:
        result = runner(['/usr/bin/docker', 'inspect', '-f', '{{.State.Running}}', container],
                        capture_output=True, text=True, timeout=5, check=False)
        running = result.returncode == 0 and result.stdout.strip() == 'true'
    except (OSError, subprocess.TimeoutExpired):
        running = False
    return {'unit': container, 'kind': 'asterisk-container', 'ok': running,
            'state': 'running' if running else 'not-running', 'loaded': running}


def write_report(result: dict, path: Path) -> None:
    """Atomically publish the result for the dashboard API (read-only consumer)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.post-reboot-health.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, sort_keys=True)
            handle.write('\n')
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def established_links(hub_node: str, runner) -> tuple:
    """Return (set of ESTABLISHED link node numbers, error). Read-only."""
    try:
        result = runner(asterisk_cmd(f'rpt lstats {hub_node}'),
                        capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None, 'asterisk unavailable'
    if result.returncode != 0 or 'NODE' not in result.stdout:
        return None, 'link status unavailable'
    links = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if fields and fields[0].isdigit() and fields[-1] == 'ESTABLISHED':
            links.add(fields[0])
    return links, ''


def bridge_link_check(mode: str, node: str, manual: bool, linked: bool, error: str) -> dict:
    """Actual AllStar link state for a managed bridge (#131). A service can run
    while its node is missing from the hub link list; an intentional manual
    disconnect is respected and is not a failure."""
    item = {'kind': 'bridge-link', 'mode': mode, 'node': node, 'manualDisconnect': manual}
    if error:
        item.update(ok=False, state='link-state-unavailable', detail=error)
    elif linked and not manual:
        item.update(ok=True, state='linked')
    elif not linked and manual:
        item.update(ok=True, state='manual-disconnect')
    elif not linked:
        item.update(ok=False, state='not-linked',
                    action='Bridge service may be running but its node is not linked to the hub.')
    else:
        # Linked by hand while ASR still records a manual disconnect: ASR will
        # not recover it automatically if it drops again.
        item.update(ok=True, state='linked-despite-manual-disconnect', warning=True,
                    action='Use Connect for this bridge in ASR to clear the stale manual disconnect.')
    return item


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=Path('/etc/allscan-reimagined/config.json'))
    parser.add_argument('--write', type=Path, help='also publish the JSON result to this path')
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text())
        if not isinstance(config, dict):
            raise ValueError('invalid configuration object')
    except (OSError, ValueError):
        failure = {'ok': False, 'error': 'configuration unavailable or invalid', 'schema': 1,
                   'checkedEpoch': int(time.time()), 'checks': [], 'warnings': []}
        if args.write:
            try:
                write_report(failure, args.write)
            except OSError:
                pass
        print(json.dumps(failure, sort_keys=True))
        return 1
    result = inspect(config)
    result['schema'] = 1
    result['checkedEpoch'] = int(time.time())
    if args.write:
        try:
            write_report(result, args.write)
        except OSError:
            print(json.dumps({'ok': False, 'error': 'could not write health report'}))
            return 1
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
