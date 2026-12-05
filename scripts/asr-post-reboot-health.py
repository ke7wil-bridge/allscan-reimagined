#!/usr/bin/env python3
"""Read-only post-boot ASR dependency check; never restarts services (#131)."""
from __future__ import annotations
import argparse
import json
import subprocess
from pathlib import Path

CORE = ('asterisk.service', 'apache2.service')
TIMERS = ('allscan-reimagined-node-diagnostics.timer', 'allscan-reimagined-release-check.timer')
BRIDGE_MODES = {'m17', 'p25', 'nxdn', 'ysf', 'dmr', 'beacon'}


def inspect(config: dict, runner=subprocess.run) -> dict:
    checks = []
    units = [(unit, 'service') for unit in CORE] + [(unit, 'timer') for unit in TIMERS]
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


def established_links(hub_node: str, runner) -> tuple:
    """Return (set of ESTABLISHED link node numbers, error). Read-only."""
    try:
        result = runner(['asterisk', '-rx', f'rpt lstats {hub_node}'],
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
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text())
        if not isinstance(config, dict):
            raise ValueError('invalid configuration object')
    except (OSError, ValueError):
        print(json.dumps({'ok': False, 'error': 'configuration unavailable or invalid'}))
        return 1
    result = inspect(config)
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
