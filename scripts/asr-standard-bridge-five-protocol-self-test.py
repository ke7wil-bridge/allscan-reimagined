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
assert "in_array($mode, ['dmr', 'ysf', 'p25', 'nxdn', 'm17'], true)" in api_text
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
