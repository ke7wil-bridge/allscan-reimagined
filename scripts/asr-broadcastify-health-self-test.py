#!/usr/bin/env python3
"""Offline Broadcastify health checks, no real services touched."""
import importlib.util
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import json

spec = importlib.util.spec_from_file_location('broadcastify_health', Path(__file__).with_name('asr-broadcastify-health.py'))
module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp); conf = root / 'config'; fifo = root / 'fifo'; cache = root / 'cache'; conf.mkdir(); fifo.mkdir()
    remote = root / 'remote.json'
    assert module.snapshot(conf, fifo, remote_config=remote, cache_dir=cache,
                           owner_uid=os.geteuid())['configured'] is False
    (conf / 'BCSTFY.conf').write_text('test')
    os.mkfifo(fifo / 'BCSTFY.fifo')
    mock = root / 'systemctl'
    mock.write_text('#!/bin/sh\necho active\n'); mock.chmod(0o755)
    good = module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                           owner_uid=os.geteuid())
    assert good['configured'] and good['streams'][0]['healthy']
    assert good['streams'][0]['remote']['state'] == 'remote-ingest-unverified'
    secret = 'not-printed-test-secret'
    remote.write_text(json.dumps({'schema': 1, 'streams': {'BCSTFY': {
        'feedId': '1234', 'username': 'owner', 'password': secret}}}))
    remote.chmod(0o600)
    online = lambda item: b'{"feed":{"feedId":"1234","status":"online"}}'
    good = module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                           request_fn=online, clock=lambda: 1000, owner_uid=os.geteuid())
    assert good['streams'][0]['remote']['state'] == 'remote-ingest-confirmed'
    assert secret not in json.dumps(good)
    for invalid in (b'{"feed":{"feedId":"9999","status":"online"}}',
                    b'{"status":"online"}',
                    b'{"feed":{"feedId":"1234","online":true,"status":"offline"}}'):
        rejected = module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                                   request_fn=lambda item: invalid, clock=lambda: 1001,
                                   owner_uid=os.geteuid())
        assert rejected['streams'][0]['remote']['state'] == 'remote-status-unavailable'
    offline = lambda item: b'{"feed":{"feedId":"1234","status":"offline"}}'
    down = module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                           request_fn=offline, clock=lambda: 1100, owner_uid=os.geteuid())
    assert down['streams'][0]['remote']['state'] == 'remote-ingest-offline'
    def unavailable(item): raise OSError('network unavailable')
    unavailable_now = module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                                      request_fn=unavailable, clock=lambda: 1101, owner_uid=os.geteuid())
    assert unavailable_now['streams'][0]['remote']['state'] == 'remote-status-unavailable'
    stale = module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                            request_fn=unavailable, clock=lambda: 1100 + module.STALE_AFTER + 1,
                            owner_uid=os.geteuid())
    assert stale['streams'][0]['remote']['state'] == 'remote-status-stale'
    # A feed change or future-dated cache must not carry old freshness evidence.
    assert module.read_cache(cache, 'BCSTFY', '5678', os.geteuid()) is None
    changed = module.remote_status('BCSTFY', {'feedId': '5678'}, cache, unavailable,
                                   lambda: 1100 + module.STALE_AFTER + 1, os.geteuid())
    assert changed['state'] == 'remote-status-unavailable' and changed['lastSuccessEpoch'] is None
    future = module.remote_status('BCSTFY', {'feedId': '1234'}, cache, unavailable,
                                  lambda: 100, os.geteuid())
    assert future['lastSuccessEpoch'] is None
    assert module.read_cache(cache, 'BCSTFY', '1234', os.geteuid() + 1) is None
    remote.chmod(0o644)
    assert module.remote_configs(remote, os.geteuid()) == {}, 'world-readable credentials must be rejected'
    remote.chmod(0o600)
    mock.write_text('#!/bin/sh\necho inactive\nexit 3\n')
    assert not module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                               request_fn=online, owner_uid=os.geteuid())['streams'][0]['healthy']
    mock.write_text('#!/bin/sh\necho active\n')
    (fifo / 'BCSTFY.fifo').unlink()
    assert not module.snapshot(conf, fifo, str(mock), remote_config=remote, cache_dir=cache,
                               request_fn=online, owner_uid=os.geteuid())['streams'][0]['healthy']
print('Broadcastify read-only local and remote health: PASS')
