#!/usr/bin/env python3
"""New #131 cases only. All probes and mutations are isolated fixtures."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name+'.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

h = load('asr-post-reboot-health')
d = load('asr-version-drift')
r = load('asr-fixed-bridge-recovery')
b = load('asr-config-export')

def probe(cmd, **kwargs):
    if cmd[0]=='systemctl':
        return subprocess.CompletedProcess(cmd,0,'LoadState=loaded\nActiveState=active\nSubState=running\n','')
    if cmd[:2]==['asterisk','-rx']:
        return subprocess.CompletedProcess(cmd,0,'NODE PEER STATE\n','')
    raise AssertionError(cmd)
cfg={'node':'600000','bridges':[{'id':'zello','mode':'zello','node':'1203','backendMode':'managed'}]}
with patch.object(h,'asterisk_container',return_value=''):
    result=h.inspect(cfg,probe)
    assert not result['ok'] and any(c.get('mode')=='zello' and c['state']=='not-linked' for c in result['checks'])
    cfg['bridges'][0]['manualDisconnect']=True
    assert h.inspect(cfg,probe)['ok']
print('PASS managed Zello missing-link detection and manual hold')

calls=[]
linked=False
def runner(args):
    a=tuple(args); calls.append(a)
    if a==('rpt','localnodes'): return 'Local nodes: 600000 1201 1202\n'
    if a==('rpt','lstats','600000'): return 'NODE PEER STATE\n1201 127.0.0.1 ESTABLISHED\n'+('1202 127.0.0.1 ESTABLISHED\n' if linked else '')
    if a[:3]==('rpt','show','variables'): return 'RPT_AUTOPATCHUP=0\n'
    if a[:2]==('rpt','cmd'): return ''
    raise AssertionError(a)
plan={'mainNode':'600000','fallback':[{'id':'ysf','node':'1202'}],'requiredLinks':[]}
state={}
with patch.object(r,'m17_transport_ready',return_value=True):
    assert r.recover_once(plan,runner,lambda _:None,state,1000)['failed']==['1202']
    assert state['1202']['next']==1030
    assert r.recover_once(plan,runner,lambda _:None,state,1001)['backingOff']==['1202']
    assert sum(c[:2]==('rpt','cmd') for c in calls)==2
    assert r.recover_once(plan,runner,lambda _:None,state,1030)['failed']==['1202']
    assert state['1202']['next']==1090
    linked=True
    assert not r.recover_once(plan,runner,lambda _:None,state,1031)['failed'] and not state
print('PASS fixed-link retry backoff and observed recovery clears retry')

with TemporaryDirectory() as tmp:
    p=Path(tmp)
    recipient=p/'recipient'; recipient.write_text('fixture@example.invalid'); recipient.chmod(0o600)
    state=p/'state'; sent=[]; failures=[True]
    class Relay:
        def __init__(self,host,port,timeout): assert (host,port,timeout)==('127.0.0.1',25,3)
        def __enter__(self): return self
        def __exit__(self,*a): pass
        def send_message(self,msg):
            if failures[0]:
                failures[0]=False
                return {'fixture@example.invalid': (451,b'fixture')}
            sent.append(msg['Subject'])
            return {}
    def sample(ok):
        return h.notify_health({'ok':ok},recipient,state,Relay,expected_uid=os.getuid())
    sample(False); assert not sent
    sample(False); assert not sent and not json.loads(state.read_text())['alerted']
    sample(False); sample(False); assert sent==['ASR system health failure']
    sample(True); sample(True); assert sent==['ASR system health failure','ASR system health recovery']
    assert state.stat().st_mode & 0o777==0o600
    recipient.chmod(0o644)
    try: sample(False)
    except ValueError: pass
    else: raise AssertionError('untrusted recipient accepted')
    assert len(sent)==2
print('PASS notification debounce, relay rejection/retry, deduplication, recovery and permissions')

with TemporaryDirectory() as tmp:
    p=Path(tmp); master=p/'release'; web=p/'web'
    (master/'server').mkdir(parents=True); (master/'web/assets').mkdir(parents=True); (web/'assets').mkdir(parents=True)
    api="<?php const ASR_VERSION = '1.0.0-beta.8.9';"
    (master/'server/asr-api.php').write_text(api)
    (web/'asr-api.php').write_text(api+' /* changed content */')
    (web/'index.html').write_text('<script src="/assets/index.js"></script>')
    for x in (master/'web/assets/index.js',web/'assets/index.js'): x.write_text('x')
    assert not d.audit(master,web)['ok']
    (web/'asr-api.php').write_text(api)
    assert d.audit(master,web)['ok']
    source=p/'source'; source.mkdir()
    target=p/'target'; target.mkdir()
    saved={'node':'55551','callsign':'N0TEST','headerTitle':'Reviewed','requireLogin':True,'bridges':[]}
    changed={**saved,'headerTitle':'Unexpected'}
    for where, value in ((source,saved),(target,changed)):
        (where/'config.json').write_bytes(b.json_bytes(value))
        (where/'secrets.json').write_text('{}')
    password=b'fixture-only long passphrase'
    version='1.0.0-beta.8.9'
    good_archive=p/'reviewed.asrb'; pre_archive=p/'pre-repair.asrb'
    b.export(source,good_archive,version,password)
    b.export(target,pre_archive,version,password)
    prepared=p/'prepared'; b.stage_recovery(pre_archive,prepared,password)
    config=prepared/'config.json'
    baseline=p/'baseline'; baseline.write_text(hashlib.sha256(b.json_bytes(saved)).hexdigest()); baseline.chmod(0o600)
    # Use the supported prepared-tree restore, not an unguarded config overwrite.
    assert not d.config_baseline_checks(config,baseline,os.getuid())[0]['ok']
    before=config.read_bytes()
    preview=b.prepared_recovery(good_archive,prepared,version,password)
    assert preview['previewOnly'] and config.read_bytes()==before
    try:
        b.prepared_recovery(good_archive,prepared,version,password,confirmation='0'*64)
    except ValueError: pass
    else: raise AssertionError('stale confirmation accepted')
    assert config.read_bytes()==before
    result=b.prepared_recovery(good_archive,prepared,version,password,confirmation=preview['confirmation'])
    assert result['applied']
    assert json.loads(config.read_bytes())['headerTitle']=='Reviewed'
    # Baseline matches after exact bytes are enrolled; compare actual config.
    assert d.config_baseline_checks(config,baseline,os.getuid())[0]['ok']
    rollback=b.prepared_recovery(pre_archive,prepared,version,password)
    result=b.prepared_recovery(pre_archive,prepared,version,password,confirmation=rollback['confirmation'])
    assert result['applied'] and config.read_bytes()==before
    assert not d.config_baseline_checks(config,baseline,os.getuid())[0]['ok']
    baseline.chmod(0o644)
    assert 'invalid' in d.config_baseline_checks(config,baseline,os.getuid())[0]['detail']
print('PASS same-version native API drift, reviewed config baseline, encrypted pre-repair backup, confirmed offline repair and rollback')
