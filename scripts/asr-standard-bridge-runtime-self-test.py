#!/usr/bin/env python3
"""Verify runtime-based status and reject unsupported connectivity guesses."""
import importlib.util
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('collector', Path(__file__).with_name('asr_bridge_status.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
bridge = {'id': 'm17_johnny2', 'mode': 'm17'}
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / 'm17_johnny2.state.json'
    data = {'bridgeId': 'm17_johnny2', 'updatedEpoch': 1000, 'digitalLinked': True,
            'linkState': 'linked', 'confirmedTarget': {'reflector': 'M17-073', 'module': 'A'}}
    path.write_text(json.dumps(data))
    assert m.confirmed_m17_state(bridge, 1001, Path(tmp))['linked'] is True
    assert m.confirmed_m17_state(bridge, 1001, Path(tmp))['reflector'] == 'M17-073'
    assert m.confirmed_m17_state(bridge, 1100, Path(tmp)) == {}
    assert m.confirmed_m17_state(bridge, 1100, Path(tmp)).get('linked') is None
    data['digitalLinked'] = False
    data['linkState'] = 'disconnected'
    path.write_text(json.dumps(data))
    assert m.confirmed_m17_state(bridge, 1001, Path(tmp))['online'] is False
    data['bridgeId'] = 'different'
    path.write_text(json.dumps(data))
    assert m.confirmed_m17_state(bridge, 1001, Path(tmp)) == {}

# Managed connector input: real source/interval from the native runtime,
# never from its legacy log or outbound audio.
import os
managed = {"id": "m17_1005", "mode": "m17", "backendMode": "managed",
           "node": "1005", "m17Callsign": "N0CALL"}
with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    path = directory / "m17_1005.state.json"
    state = m.initial_activity_state()
    data = {"schema": 1, "bridgeId": "m17_1005", "updatedEpoch": 1000.2,
            "digitalLinked": True, "allstarLinked": True, "audioReady": True,
            "linkState": "linked", "outboundActive": False,
            "talker": "N0CALL-02", "talkerAuthenticated": False, "streamId": 30649,
            "talkerEpoch": 1000.1, "inboundStartEpoch": 995.0,
            "recentTalkers": []}
    def project(now=1000):
        path.write_text(json.dumps(data))
        path.chmod(0o644)
        m.managed_m17_activity(managed, state, now, directory, expected_uid=os.getuid())
    project()
    assert state["role"] == "source" and state["current_user"] == "N0CALL"
    assert state["active_start_epoch"] == 995
    data.update(updatedEpoch=1001.1, talker="", streamId=0, inboundStartEpoch=0,
                recentTalkers=[{"callsign": "N0CALL-02", "sourceId": 30649,
                               "startEpoch": 995, "eventEpoch": 1001, "duration": 6}])
    project(1001)
    assert state["role"] == "idle" and state["last_source_user"] == "N0CALL"
    assert state["last_source_epoch"] == 1001
    assert len(state["tx_events"]) == 1
    assert state["tx_events"][0]["direction"] == "incoming"
    assert state["tx_events"][0]["duration_seconds"] == 6
    project(1002)
    assert len(state["tx_events"]) == 1
    data.update(updatedEpoch=1003.0, outboundActive=True, outboundStartEpoch=1003,
                talker="AB1CD", streamId=123, inboundStartEpoch=1003, talkerEpoch=1003)
    project(1003)
    assert state["role"] == "relay" and not state["current_user"]
    data.update(outboundActive=False, talker="N0CALL")
    project(1003)
    assert state["role"] == "idle"
    data.update(talker="AB1CD")
    project(1010)
    assert state["role"] == "idle" and not state["current_user"]
    assert state["last_source_epoch"] == 1001
    data.update(updatedEpoch=1011, bridgeId="other")
    project(1011)
    assert state["role"] == "idle"
    data.update(bridgeId="m17_1005", talkerEpoch=1011, inboundStartEpoch=1011)
    directory.chmod(0o777)
    project(1011)
    assert state["role"] == "idle"
    directory.chmod(0o700)
    data.update(recentTalkers=[{"callsign": "AB1CD", "sourceId": 77,
                               "startEpoch": 1008, "eventEpoch": 1011, "duration": 3},
                              {"callsign": "AB1CD", "sourceId": 76,
                               "startEpoch": 1004, "eventEpoch": 1005, "duration": 1}])
    project(1011)
    assert state["role"] == "source"
    assert state["last_source_epoch"] == 1011
    assert len(state["tx_events"]) == 3
    data["recentTalkers"] = data["recentTalkers"][1:]
    project(1011)
    assert state["last_source_epoch"] == 1011
    assert next(row for row in state["recent_users"] if row["callsign"] == "AB1CD")["last_tx_epoch"] == 1011
    assert len(state["tx_events"]) == 3
print("Managed M17 native ingress, completion, replay, relay and trust: PASS")

class Result:
    returncode = 0
    stdout = 'ActiveState=active\nNRestarts=0\nActiveEnterTimestampMonotonic=123456\n'
config = {'bridges': [{'id': 'ysf_johnny2', 'backendMode': 'managed',
                       'gatewayService': 'ysfgateway-ysf_johnny2.service',
                       'mmdvmService': 'mmdvm-bridge-ysf_johnny2.service'}]}
with patch.object(m.subprocess, 'run', side_effect=[Result(), Result()]):
    units, issues = m.bridge_service_health(config, 'ysf_johnny2')
assert len(units) == 2 and issues == []
print('Runtime confirmation and healthy services: PASS')

# A direct DMR bridge whose MMDVM and Analog Bridge names were blanked by an older save still has all four
# units watched, found from the vocoder name.
blank = {'bridges': [{'id': 'dmr_systemx', 'backendMode': 'managed', 'vocoderService': 'asr-dmr-vocoder-dmr_systemx.service',
                      'adminService': 'asr-dmr-admin-dmr_systemx.service', 'mmdvmService': '', 'analogBridgeService': ''}]}
with patch.object(m.subprocess, 'run', side_effect=[Result()] * 4):
    units, issues = m.bridge_service_health(blank, 'dmr_systemx')
assert sorted(units) == ['asr-dmr-admin-dmr_systemx.service', 'asr-dmr-analog-dmr_systemx.service',
                         'asr-dmr-mmdvm-dmr_systemx.service', 'asr-dmr-vocoder-dmr_systemx.service'], units
print('Blank DMR service names still watched: PASS')

# An idle NXDN card must not infer successful end-to-end audio or external
# health.  Inactivity/relink behavior is exercised by the production NXDN
# control entry point's self-test, which shares the installed P25/NXDN core.
nxdn = {'id': 'nxdn_johnny2', 'mode': 'nxdn', 'node': '1005', 'backendMode': 'managed'}
state = m.initial_activity_state()
entry = m.public_entry(nxdn, state)
assert entry['online'] is None and entry['linked'] is None
assert entry['health_severity'] is None
print('NXDN idle status does not fabricate runtime connectivity: PASS')

# Issue 309: retained sampler API and strictly scoped local legacy M17 proof.
import os
from types import SimpleNamespace
header = 'NODE PEER RECONNECTS DIRECTION CONNECT TIME CONNECT STATE\n---- ---- ---------- --------- ------------ -------------\n'
text = header + '1001 127.0.0.1 0 IN 1:02:03:004 ESTABLISHED\nBCSTFY 0 IN 1:02:03:004 ESTABLISHED\n'
with patch.object(m.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=text)):
    assert m.confirmed_transport_links('674982', {'1001','1002'}) == {'1001':True,'1002':False}
with patch.object(m.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='Unable to open socket for seeding global EID. You will have to set it manually.\n'+text)):
    assert m.confirmed_transport_links('674982', {'1001'}) == {'1001':True}
for rc, output in [(1,text),(0,'error'),(0,text+'unexpected row')]:
    with patch.object(m.subprocess, 'run', return_value=SimpleNamespace(returncode=rc, stdout=output)):
        assert m.confirmed_transport_links('674982', {'1001'}) == {'1001':None}
legacy={'id':'m17','mode':'m17','backendMode':'display_only',
        'activityLogDirectory':'/var/log/m17','activityLogStem':'USRP2M17'}
with tempfile.TemporaryDirectory() as tmp:
    ini=Path(tmp)/'bridge.ini'; report=Path(tmp)/'report.json'
    ini.write_text('[M17 Network]\nCallsign=AB1CD N\nAddress=127.0.0.1\nName=M17-ABC A\n')
    ini.chmod(0o600)
    report_data={'Callsign':'M17-ABC','Clients':[{'Callsign':'AB1CD N','Module':'A','Protocol':'M17','IP':'127.0.0.1','ListenOnly':False}]}
    def check(data,stamp=1000,bridge=legacy):
        report.write_text(json.dumps(data))
        report.chmod(0o600)
        os.utime(report,(stamp,stamp))
        return m.confirmed_legacy_m17_state(bridge,1001,ini,report,os.getuid())
    assert check(report_data)=={'online':True,'linked':True,'reflector':'M17-ABC','module':'A'}
    assert check(report_data,stamp=900)=={}
    assert check(report_data,bridge=dict(legacy,backendMode='managed'))=={}
    assert check(dict(report_data,Clients=[]))=={}
    assert check(dict(report_data,Clients=report_data['Clients']*2))=={}
    assert check(dict(report_data,Clients=[dict(report_data['Clients'][0],Module='B')]))=={}
    assert check(dict(report_data,Clients=[dict(report_data['Clients'][0],IP='192.0.2.1')]))=={}
    assert check(dict(report_data,Callsign='M17-XYZ'))=={}
print('Issue 309 transport compatibility and legacy M17 evidence: PASS')
