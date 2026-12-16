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
assert not result['ok'] and len(result['checks']) == 5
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

# Docker-based ASL: Asterisk runs in a container; query it through docker exec.
import os, json as _json, tempfile as _tempfile
os.environ['ASR_ASTERISK_LOG_CONTAINER'] = 'allstarlink3'
seen = []
def docker_runner(command, **kwargs):
    seen.append(command)
    if command[:2] == ['/usr/bin/docker', 'inspect']:
        return subprocess.CompletedProcess(command, 0, 'true\n', '')
    if command[:3] == ['/usr/bin/docker', 'exec', 'allstarlink3']:
        assert command[3:] == ['asterisk', '-rx', 'rpt lstats 674982'], command
        return subprocess.CompletedProcess(command, 0, LSTATS, '')
    assert command[2] != 'asterisk.service', 'container installs have no host asterisk.service'
    return healthy(command, **kwargs)
hub['bridges'][0]['manualDisconnect'] = False
result = module.inspect(hub, docker_runner)
assert any(c.get('kind') == 'asterisk-container' and c['ok'] for c in result['checks'])
assert any(c[:3] == ['/usr/bin/docker', 'exec', 'allstarlink3'] for c in seen)
os.environ['ASR_ASTERISK_LOG_CONTAINER'] = 'bad name; rm -rf /'
assert module.asterisk_container() == '', 'unsafe container names are ignored'
del os.environ['ASR_ASTERISK_LOG_CONTAINER']
# Report is published atomically and is world-readable JSON.
with _tempfile.TemporaryDirectory() as d:
    target = Path(d) / 'run' / 'post-reboot-health.json'
    module.write_report({'ok': True, 'checks': []}, target)
    assert _json.loads(target.read_text())['ok'] is True
    assert oct(target.stat().st_mode & 0o777) == '0o644'
    assert not [p for p in target.parent.iterdir() if p.name.startswith('.post-reboot-health.')]
print('ASR post-reboot read-only health self-test: PASS')


# #562: measure the Apache log filesystem, not only the root filesystem.
from types import SimpleNamespace
def storage(blocks=8192, available=8192, files=1000, favail=1000):
    return SimpleNamespace(f_frsize=4096, f_bsize=4096, f_blocks=blocks,
                           f_bavail=available, f_files=files, f_favail=favail)
def sample(**kwargs):
    def read(path):
        assert path == Path('/var/log/apache2')
        return storage(**kwargs)
    return module.apache_log_storage_check(statvfs=read)
assert sample(available=2049)['state'] == 'storage-available'
warn = sample(available=2048)
assert warn['ok'] and warn['warning'] and '8.0 MiB' in warn['detail']
assert sample(available=820)['state'] == 'storage-low'
assert sample(available=819)['state'] == 'storage-critical'
assert not sample(available=0)['ok']
assert sample(favail=0)['state'] == 'storage-critical'
assert sample(favail=250)['state'] == 'storage-low'
assert sample(files=0, favail=0)['state'] == 'storage-available'
assert sample(blocks=0)['state'] == 'storage-unverified'
assert sample(available=8193)['state'] == 'storage-unverified'
assert sample(favail=-1)['state'] == 'storage-unverified'
def inaccessible(path):
    raise PermissionError(path)
assert module.apache_log_storage_check(statvfs=inaccessible)['warning']
print('ASR #562 Apache log storage self-test: PASS (12 assertions)')
