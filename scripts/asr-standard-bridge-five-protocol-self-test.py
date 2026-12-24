#!/usr/bin/env python3
"""Regression: configured Standard Bridge cards must survive idle status polling."""
import importlib.util
import re
import tempfile
import time
from pathlib import Path

source = Path(__file__).with_name('asr_bridge_status.py')
spec = importlib.util.spec_from_file_location('asr_bridge_status', source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

protocols = ('dmr', 'ysf', 'p25', 'nxdn', 'm17')
bridges = [dict(id=f'{mode}_johnny2', mode=mode, node=str(1001 + index),
                cardType='standard', backendMode='managed')
           for index, mode in enumerate(protocols)]
config = {'node': '623123', 'bridges': bridges}
with tempfile.TemporaryDirectory() as directory:
    result = module.standard_live_payload(config, {}, [], int(time.time()),
                                          cache_dir=Path(directory))
assert set(result['bridges']) == {bridge['id'] for bridge in bridges}
assert all(entry['online'] is None and entry['linked'] is None
           for entry in result['bridges'].values())
assert set(module.configured_standard_bridges(config)) == {'dmr', 'ysf', 'p25', 'nxdn'}

# Fresh ASTAPI keyed evidence must work for every uniquely numbered protocol.
original_astapi = module.astapi_bridge_evidence
original_autopatch = module.bridge_autopatch_active
try:
    module.bridge_autopatch_active = lambda node: False
    module.astapi_bridge_evidence = lambda local, nodes, now, cache: {
        'keyed': {node: node == '1004' for node in nodes},
        'connected': {node: True for node in nodes},
        'caller': '', 'caller_node': '', 'caller_started_epoch': 0,
    }
    states = {}
    active = module.standard_live_payload(config, states, [], int(time.time()),
                                          cache_dir=Path('/nonexistent'))
    assert active['bridges']['nxdn_johnny2']['state'] == 'TX ACTIVE'
    assert all(active['bridges'][b['id']]['state'] == 'Idle'
               for b in bridges if b['id'] != 'nxdn_johnny2')
    module.astapi_bridge_evidence = lambda local, nodes, now, cache: {
        'keyed': {node: node == '1001' for node in nodes},
        'connected': {node: True for node in nodes},
        'caller': '', 'caller_node': '', 'caller_started_epoch': 0,
    }
    module.bridge_autopatch_active = lambda node: node == '1001'
    contaminated = module.standard_live_payload(config, {}, [], int(time.time()),
                                                cache_dir=Path('/nonexistent'))
    assert contaminated['bridges']['dmr_johnny2']['state'] == 'Idle'
    assert 'autopatch' in contaminated['bridges']['dmr_johnny2']['warning'].lower()
    module.bridge_autopatch_active = lambda node: False
    module.astapi_bridge_evidence = lambda local, nodes, now, cache: {
        'keyed': {node: False for node in nodes},
        'connected': {node: True for node in nodes},
        'caller': '', 'caller_node': '', 'caller_started_epoch': 0,
    }
    ended = module.standard_live_payload(config, states, [], int(time.time()) +
                                         module.KEYED_SAMPLE_GRACE_SECONDS + 1,
                                         cache_dir=Path('/nonexistent'))
    assert ended['bridges']['nxdn_johnny2']['state'] == 'Idle'
finally:
    module.astapi_bridge_evidence = original_astapi
    module.bridge_autopatch_active = original_autopatch

api_text = (source.parents[1] / 'asr-api.php').read_text(encoding='utf-8')
assert "in_array($mode, ['ysf', 'p25', 'nxdn', 'm17'], true)) return $mode;" in api_text
assert "$mode === 'dmr' || asr_net_bridge_mode_key($mode) === $mode" in api_text
assert "'linked' => $linked" in api_text
print('Five-protocol idle status: PASS')

# Real per-card MMDVM messages must produce attributed talker history.
now = int(time.time())
from datetime import datetime, timezone
stamp = datetime.fromtimestamp(now - 4, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
end_stamp = datetime.fromtimestamp(now - 1, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
for mode, caller, header, tail in (
    ('dmr', 'N1YKT', 'DMR Slot 2, received network voice header from N1YKT to TG 42450', 'DMR Slot 2, received network end of voice transmission, 3.7 seconds, 0% packet loss, BER: 0.0%'),
    ('p25', 'N1YKT', 'P25, received network transmission from N1YKT to TG 73', 'P25, network end of transmission, 3.1 seconds, 0% packet loss'),
    ('nxdn', 'M6LSJ', 'NXDN, received network transmission from M6LSJ to TG 7486', 'NXDN, received network end of transmission, 7.5 seconds, BER: 0.0%'),
):
    stem = f'MMDVM_Bridge_{mode}_johnny2'
    tagged = [f'{stem}\tM: {stamp} {header}\n', f'{stem}\tM: {end_stamp} {tail}\n']
    with tempfile.TemporaryDirectory() as directory:
        result = module.standard_live_payload(config, {}, [], now, cache_dir=Path(directory), tagged_lines=tagged)
    entry = result['bridges'][f'{mode}_johnny2']
    assert entry['last_user'] == caller and len(entry['tx_events']) == 1, (mode, entry)
    assert entry['tx_events'][0]['direction'] == 'incoming'
    duration = re.search(r', ([0-9.]+) seconds', tail)
    assert duration and entry['tx_events'][0]['duration_seconds'] == float(duration.group(1))
    assert all(not result['bridges'][b['id']]['tx_events'] for b in bridges if b['mode'] != mode)
# Local RF-side NXDN media must be classified as relay, not an inbound
# digital caller, even when the RF header contains a valid callsign.
state = module.initial_activity_state()
module.apply_activity_line(state, f'M: {stamp} NXDN, TX state = ON', 'nxdn', now)
module.apply_activity_line(state, f'M: {stamp} NXDN, received RF header from KN4EWT to TG 6749', 'nxdn', now)
assert state['role'] == 'relay' and not state['last_source_user']
module.apply_activity_line(state, f'M: {end_stamp} NXDN, TX state = OFF', 'nxdn', now)
module.apply_activity_line(state, f'M: {end_stamp} NXDN, received RF end of transmission, 3.8 seconds, BER: 0.0%', 'nxdn', now)
assert state['role'] == 'idle' and not state['last_source_user']
assert all(item['direction'] == 'outgoing' for item in state['tx_events'])
print('NXDN RF relay attribution: PASS')

print('Managed protocol TX attribution: PASS')

# M17 USRP audio has activity history but must never invent a callsign.
state = module.initial_activity_state()
module.apply_m17_activity(state, f'M: {stamp} USRP voice received as first frame', now)
module.apply_m17_activity(state, f'M: {end_stamp} USRP received end of voice transmission, 3.0 seconds', now)
assert state['role'] == 'idle' and len(state['tx_events']) == 1
assert state['tx_events'][0]['callsign'] == ''
print('M17 USRP activity: PASS')

# D-Star: Headers.log names the network caller, MMDVM TX edges are outgoing,
# Links.log is the link, and the stick server's own message is the health.
import json
with tempfile.TemporaryDirectory() as directory:
    logs = Path(directory, 'DStarGateway_dstar')
    logs.mkdir()
    run = Path(directory, 'run')
    run.mkdir()
    original_dir_re = module.DSTAR_LOG_DIR_RE
    original_issue = module.dstar_stick_issue
    module.DSTAR_LOG_DIR_RE = re.compile(re.escape(str(logs)))
    try:
        bridge = dict(id='dstar', mode='dstar', node='1006', cardType='standard',
                      backendMode='managed', dstarLogDirectory=str(logs),
                      ambeService='asr-ambe-dstar.service', ambeStatusPath='/run/asr-ambe-dstar/status.json')
        cfg = {'node': '623123', 'bridges': [bridge]}
        assert set(module.configured_standard_bridges(cfg)) == {'dstar'}
        day = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now))
        (logs / 'Links.log').write_text(
            f'{day}: DCS link - Type: Repeater Rptr: KE7WIL B Refl: XLX307 C Dir: Outgoing\n')
        (logs / 'Headers.log').write_text(
            f'{day}: Repeater header - My: KE7WIL  /DVSW  Your: CQCQCQ    Rpt1: KE7WIL B  Rpt2: KE7WIL G  Flags: 00 00 00 (127.0.0.1:1)\n'
            f'{day}: DCS header - My: N0CALL  /ID51  Your: CQCQCQ    Rpt1: KE7WIL B  Rpt2: DCS307 C  Flags: 00 00 00 (1.2.3.4:30051)\n')
        state = module.initial_activity_state()
        issues = module.dstar_card_state(bridge, state, now)
        assert state['linked'] is True and state['reflector'] == 'XLX307' and state['module'] == 'C'
        assert state['link_protocol'] == 'DCS'
        assert state['role'] == 'source' and state['current_user'] == 'N0CALL'
        assert state['last_source_user'] == 'N0CALL'
        # Only new lines are read on the next poll.
        state['role'] = 'idle'
        module.dstar_card_state(bridge, state, now)
        assert state['role'] == 'idle'
        (logs / 'Links.log').write_text('')
        module.dstar_card_state(bridge, state, now)
        assert state['linked'] is False and state['reflector'] == ''
        # Own MMDVM TX edges are outgoing relay, never a caller.
        module.apply_activity_line(state, f'M: {day}.100 D-Star, TX state = ON', 'dstar', now)
        assert state['role'] == 'relay' and state['current_user'] == ''
        module.apply_activity_line(state, f'M: {day}.900 D-Star, TX state = OFF', 'dstar', now)
        assert state['role'] == 'idle'
        # Stick message.
        status = run / 'status.json'
        status.write_text(json.dumps({'schema': 1, 'state': 'missing', 'updatedAt': now,
                                      'message': 'The AMBE stick is not plugged in. Plug it in; the bridge resumes by itself.'}))
        status.chmod(0o644)
        original_safe = module._safe_json
        module._safe_json = lambda path, *a, **k: original_safe(status if str(path) == bridge['ambeStatusPath'] else path, *a, **k)
        try:
            assert module.dstar_stick_issue(bridge, now).startswith('The AMBE stick is not plugged in')
            status.write_text(json.dumps({'schema': 1, 'state': 'ready', 'updatedAt': now, 'message': 'ok'}))
            assert module.dstar_stick_issue(bridge, now) == ''
            status.write_text(json.dumps({'schema': 1, 'state': 'missing', 'updatedAt': now,
                                          'message': 'The AMBE stick is not plugged in.'}))
            payload = module.standard_live_payload(cfg, {}, [], now, cache_dir=Path('/nonexistent'),
                                                   health_snapshot={'dstar': {'units': ['asr-ambe-dstar.service'], 'issues': []}})
            entry = payload['bridges']['dstar']
            assert entry['warning'] == 'The AMBE stick is not plugged in.', entry
            assert entry['linked'] is False
        finally:
            module._safe_json = original_safe
        # A log directory outside the managed one is never read.
        bad_state = module.initial_activity_state()
        module.dstar_card_state(dict(bridge, dstarLogDirectory='/etc'), bad_state, now)
        assert bad_state['linked'] is None and bad_state['role'] == 'idle'
    finally:
        module.DSTAR_LOG_DIR_RE = original_dir_re
        module.dstar_stick_issue = original_issue
print('D-Star link, caller and stick status: PASS')

# Docker (#638): the web container cannot read the host's gateway logs or the
# stick status. The host publisher shares only canonical D-Star evidence and
# the container watcher applies it to the card.
import os
with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    logs = root / 'DStarGateway_dstar'
    logs.mkdir()
    control = root / 'control'
    control.mkdir(mode=0o755)
    output = control / 'standard-dmr-activity.json'
    status = root / 'status.json'
    now = int(time.time())
    day = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now))
    bridge = dict(id='dstar', mode='dstar', node='1006', cardType='standard',
                  backendMode='managed', dstarLogDirectory=str(logs),
                  ambeService='asr-ambe-dstar.service', ambeStatusPath='/run/asr-ambe-dstar/status.json')
    cfg = {'node': '641890', 'bridges': [bridge]}
    config_path = root / 'config.json'
    config_path.write_text(json.dumps(cfg))
    (logs / 'Links.log').write_text(
        f'{day}: DCS link - Type: Repeater Rptr: KE7WIL B Refl: XLX641 A Dir: Outgoing\n')
    (logs / 'Headers.log').write_text(
        f'{day}: DCS header - My: N0CALL  /ID51  Your: CQCQCQ    Rpt1: KE7WIL B  Rpt2: XLX641 A  Flags: 00 00 00 (1.2.3.4:30051)\n')
    status.write_text(json.dumps({'schema': 1, 'state': 'missing', 'updatedAt': now,
                                  'message': 'The AMBE stick is not plugged in.'}))
    status.chmod(0o644)
    original_dir_re, original_safe = module.DSTAR_LOG_DIR_RE, module._safe_json
    module.DSTAR_LOG_DIR_RE = re.compile(re.escape(str(logs)))

    def fixture_read(path, *args, **kwargs):
        # Developer-owned fixtures stand in for root-owned files.
        kwargs.pop('required_uid', None)
        return original_safe(status if str(path) == bridge['ambeStatusPath'] else path, *args, **kwargs)
    module._safe_json = fixture_read
    try:
        module.publish_host_dmr_activity(config_path, output, root, once=True)
        feed = json.loads(output.read_text())
        assert feed['dstar']['dstar'].pop('link_epoch') > 0
        assert feed['dstar']['dstar'] == {
            'linked': True, 'reflector': 'XLX641', 'module': 'A', 'link_protocol': 'DCS',
            'issues': ['The AMBE stick is not plugged in.'],
            'headers': [(logs / 'Headers.log').read_text().rstrip('\n')], 'ends': [], 'clients': None}, feed['dstar']
        host = module.host_dstar_evidence(cfg, now, output)
        assert set(host) == {'dstar'}
        # Inside the container the log directory does not exist.
        container_bridge = dict(bridge, dstarLogDirectory='/var/log/mmdvm/DStarGateway_dstar')
        container_cfg = {'node': '641890', 'bridges': [container_bridge]}
        states = {}
        entry = module.standard_live_payload(container_cfg, states, [], now, cache_dir=root, dstar_host=host,
                                             health_snapshot={'dstar': {'units': [], 'issues': []}})['bridges']['dstar']
        assert entry['linked'] is True and entry['reflector'] == 'XLX641' and entry['module'] == 'A', entry
        assert entry['link_protocol'] == 'DCS' and entry['current_user'] == 'N0CALL', entry
        assert entry['warning'] == 'The AMBE stick is not plugged in.', entry
        assert [(e['callsign'], e['event']) for e in entry['client_events']] == [('XLX641 A', 'connect')], entry
        # A republished header is applied once.
        states['dstar']['role'] = 'idle'
        module.standard_live_payload(container_cfg, states, [], now, cache_dir=root, dstar_host=host,
                                     health_snapshot={'dstar': {'units': [], 'issues': []}})
        assert states['dstar']['role'] == 'idle' and len(states['dstar']['tx_events']) <= 1
        # Recent Activity: the host's end-of-transmission row completes the
        # transmission with its reported duration.
        tampered = json.loads(output.read_text())
        end_row = f'M: {day} D-Star, received network end of transmission, 7.0 seconds'
        tampered['dstar']['dstar']['ends'] = [end_row, 'M: nonsense', 'x' * 600]
        module.atomic_json(output, tampered)
        host_end = module.host_dstar_evidence(cfg, now, output)
        assert host_end['dstar']['ends'] == [end_row], host_end
        end_states = {}
        end_entry = module.standard_live_payload(container_cfg, end_states, [], now, cache_dir=root, dstar_host=host_end,
                                                 health_snapshot={'dstar': {'units': [], 'issues': []}})['bridges']['dstar']
        assert end_entry['role'] == 'idle' and end_entry['last_source_user'] == 'N0CALL', end_entry
        assert [(e['callsign'], e['duration_seconds']) for e in end_entry['tx_events']] == [('N0CALL', 7.0)], end_entry
        # The keyed sample may idle the card before the end row is logged.
        late_states = {}
        module.standard_live_payload(container_cfg, late_states, [], now, cache_dir=root, dstar_host={'dstar': dict(host_end['dstar'], ends=[])},
                                     health_snapshot={'dstar': {'units': [], 'issues': []}})
        late_states['dstar']['role'] = 'idle'
        late_entry = module.standard_live_payload(container_cfg, late_states, [], now, cache_dir=root, dstar_host=host_end,
                                                  health_snapshot={'dstar': {'units': [], 'issues': []}})['bridges']['dstar']
        assert [(e['callsign'], e['duration_seconds']) for e in late_entry['tx_events']] == [('N0CALL', 7.0)], late_entry
        # Stale, foreign-node, malformed or world-writable feeds are ignored.
        assert module.host_dstar_evidence(cfg, now + 10, output) == {}
        assert module.host_dstar_evidence(dict(cfg, node='654321'), now, output) == {}
        for bad in ({'linked': 'yes'}, {'reflector': 'XLX641; rm'}, {'headers': ['password secret']},
                    {'link_protocol': 'HTTP'}):
            tampered = json.loads(output.read_text())
            tampered['dstar']['dstar'].update(bad)
            module.atomic_json(output, tampered)
            clean = module.host_dstar_evidence(cfg, now, output)
            assert clean == {} or clean['dstar']['headers'] == [], (bad, clean)
        output.chmod(0o666)
        assert module.host_dstar_evidence(cfg, now, output) == {}
        # Without a host snapshot the native log path is still used.
        native = module.standard_live_payload(cfg, {}, [], now, cache_dir=root,
                                              health_snapshot={'dstar': {'units': [], 'issues': []}})
        assert native['bridges']['dstar']['reflector'] == 'XLX641'
    finally:
        module.DSTAR_LOG_DIR_RE, module._safe_json = original_dir_re, original_safe
print('D-Star Docker host status feed: PASS')

# Docker (#700 follow-up): the container's own collector cannot read host logs
# and publishes empty YSF/P25/NXDN/M17 lists, so the API must fall back to the
# host roster that the watcher relays as client_snapshot.
_api = Path(__file__).resolve().parents[1].joinpath('server', 'asr-api.php').read_text()
for _needle in ("'client_snapshot_source'", "!== 'host' || !is_array($entry['client_snapshot']",
                "['ysf', 'p25', 'nxdn', 'm17'], true)) continue;", "'kind' => 'recent', 'mode' => 'dstar'"):
    assert _needle in _api, _needle
print('Docker host roster reaches Connected Clients: PASS (source check; live-verified on 641890)')

# D-Star Connected clients: a private xlxd report lists nodes linked to our module.
_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Version>2.4.31</Version>
<XLX641  linked nodes>
<NODE>
\t<Callsign>KE7WIL  B</Callsign>
\t<LinkedModule>A</LinkedModule>
\t<Protocol>DCS</Protocol>
</NODE>
<NODE>
\t<Callsign>KE7WIL  A</Callsign>
\t<LinkedModule>A</LinkedModule>
\t<Protocol>DExtra</Protocol>
</NODE>
<NODE>
\t<Callsign>W1AW    C</Callsign>
\t<LinkedModule>B</LinkedModule>
</NODE>
</XLX641  linked nodes>
"""
with tempfile.TemporaryDirectory() as _d:
    _roster = Path(_d, 'xlxd.xml')
    _roster.write_text(_xml)
    _now = int(time.time())
    _b = {'id': 'dstar', 'mode': 'dstar', 'dstarRosterFile': str(_roster)}
    assert module.dstar_roster_clients(_b, 'A', 'KE7WIL B', _now) == ['KE7WIL']
    assert module.dstar_roster_clients(_b, 'B', 'KE7WIL B', _now) == ['W1AW']
    assert module.dstar_roster_clients(_b, 'C', 'KE7WIL B', _now) == []
    assert module.dstar_roster_clients({'id': 'dstar'}, 'A', 'KE7WIL B', _now) is None
    assert module.dstar_roster_clients(dict(_b, dstarRosterFile='/etc/../x.xml'), 'A', '', _now) is None
    assert module.dstar_roster_clients(_b, 'A', 'KE7WIL B', _now + 3600) is None  # stale = unknown
    _roster.write_text('garbage')
    assert module.dstar_roster_clients(_b, 'A', 'KE7WIL B', int(_roster.stat().st_mtime)) is None
    _st = module.initial_activity_state()
    _ev = {'linked': True, 'reflector': 'XLX641', 'module': 'A', 'link_protocol': 'DCS', 'headers': [],
           'issues': [], 'clients': ['KE7WIL A']}
    module.dstar_card_state(_b, _st, _now, frozenset(), _ev)
    assert _st['client_snapshot'] == ['KE7WIL A'] and _st['client_snapshot_source'] == 'xlx'
    module.dstar_card_state(_b, _st, _now, frozenset(), dict(_ev, clients=None))
    assert _st['client_snapshot'] is None
    assert module.clean_host_dstar_evidence(dict(_ev, ends=[], clients=['bad; rm']), _now) is None
print('D-Star connected clients from XLX report: PASS')
_api2 = Path(__file__).resolve().parents[1].joinpath('server', 'asr-api.php').read_text()
assert "=== 'xlx' && is_array($entry['client_snapshot']" in _api2
