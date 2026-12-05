#!/usr/bin/env python3
from pathlib import Path
import importlib.util
import subprocess
spec = importlib.util.spec_from_file_location('health', Path(__file__).with_name('asr-post-reboot-health.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

def healthy(command, **kwargs):
    return subprocess.CompletedProcess(command, 0, 'LoadState=loaded\nActiveState=active\nSubState=running\n', '')

def failed(command, **kwargs):
    if command[2] == 'apache2.service':
        return subprocess.CompletedProcess(command, 0, 'LoadState=loaded\nActiveState=failed\n', '')
    return healthy(command, **kwargs)

config = {'bridges': [{'mode': 'm17', 'node': '1006', 'backendMode': 'managed'},
                      {'mode': 'p25', 'backendMode': 'display_only'}]}
result = module.inspect(config, healthy)
assert result['ok'] and len(result['checks']) == 5
assert result['checks'][-1]['state'] == 'configured-not-connectivity-verified'
assert not module.inspect(config, failed)['ok']
assert not module.inspect({'bridges': {}}, healthy)['ok']

# #131: verify actual AllStar link state, not just the service.
LSTATS = ("NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n"
          "----      ----                ----------  ---------  ------------        -------------\n"
          "1001      127.0.0.1           0           IN         20:37:31:81         ESTABLISHED\n"
          "1006      127.0.0.1           0           OUT        00:22:40:236        ESTABLISHED\n"
          "1004      127.0.0.1           0           OUT        00:00:01:000        CONNECTING\n")
calls = []
def with_links(command, **kwargs):
    if command[0] == 'asterisk':
        calls.append(command)
        assert command == ['asterisk', '-rx', 'rpt lstats 674982'], command
        return subprocess.CompletedProcess(command, 0, LSTATS, '')
    return healthy(command, **kwargs)
hub = {'node': '674982', 'bridges': [
    {'mode': 'dmr', 'node': '1001', 'backendMode': 'managed', 'manualDisconnect': False},
    {'mode': 'ysf', 'node': '1002', 'backendMode': 'managed', 'manualDisconnect': False},
    {'mode': 'm17', 'node': '1004', 'backendMode': 'managed'},
    {'mode': 'beacon', 'node': '1006', 'backendMode': 'managed'},
    {'mode': 'p25', 'node': '1003', 'backendMode': 'display_only'}]}
result = module.inspect(hub, with_links)
links = {c['node']: c for c in result['checks'] if c['kind'] == 'bridge-link'}
assert set(links) == {'1001', '1002', '1004', '1006'}, 'display-only bridges must not be link-checked'
assert links['1001']['state'] == 'linked' and links['1001']['ok']
assert links['1006']['state'] == 'linked', 'beacon bridge must be verified'
assert links['1002']['state'] == 'not-linked' and not links['1002']['ok'], 'running service with missing link must fail'
assert links['1004']['state'] == 'not-linked', 'CONNECTING is not an established link'
assert not result['ok'] and len(calls) == 1, 'one read-only lstats query'
# Manual disconnect is respected, and a hand-relinked bridge with a stale flag is a warning.
hub['bridges'][1]['manualDisconnect'] = True
hub['bridges'][2]['manualDisconnect'] = True
result = module.inspect(hub, with_links)
links = {c['node']: c for c in result['checks'] if c['kind'] == 'bridge-link'}
assert links['1002']['state'] == 'manual-disconnect' and links['1002']['ok']
assert result['ok'], 'manual disconnects must not fail health'
hub['bridges'][0]['manualDisconnect'] = True
result = module.inspect(hub, with_links)
assert {w['node'] for w in result['warnings']} == {'1001'}
assert result['checks'][-4]['state'] == 'linked-despite-manual-disconnect' or any(
    c.get('state') == 'linked-despite-manual-disconnect' for c in result['checks'])
assert result['ok'], 'stale manual flag is a warning, not a failure'
# Asterisk unavailable: never report bridges as linked.
def no_asterisk(command, **kwargs):
    if command[0] == 'asterisk':
        raise OSError('no asterisk')
    return healthy(command, **kwargs)
result = module.inspect(hub, no_asterisk)
assert all(c['state'] == 'link-state-unavailable' and not c['ok'] for c in result['checks'] if c['kind'] == 'bridge-link')
assert not result['ok']
print('ASR post-reboot read-only health self-test: PASS')
