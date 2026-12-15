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

# Saved-versus-active uses the existing strict backup layout validator.
with TemporaryDirectory() as temp:
    path=Path(temp)/'config.json'
    helper=Path(__file__).with_name('asr-config-export.py')
    config={'node':'55551','bridges':[
      {'id':'dmr','mode':'dmr','cardType':'dmr_net','node':'1999','backendMode':'managed'},
      {'id':'ysf','mode':'ysf','cardType':'ysf_net','node':'1999','backendMode':'managed'},
      {'id':'display','mode':'p25','node':'1004','backendMode':'display_only'}]}
    path.write_text(json.dumps(config))
    def actual(cmd, **kw):
        assert cmd==['/usr/bin/docker','exec','test-container','asterisk','-rx','rpt localnodes']
        return subprocess.CompletedProcess(cmd,0,'Node\n----\n55551\n1999\n','')
    assert d.saved_runtime_checks(path,helper,actual,'test-container')[0]['ok']
    config['bridges'][0]['node']='1001'
    path.write_text(json.dumps(config))
    assert not d.saved_runtime_checks(path,helper,actual,'test-container')[0]['ok']
    config['bridges'][1]['node']='1001'
    path.write_text(json.dumps(config))
    assert 'conflicting' in d.saved_runtime_checks(path,helper,actual,'test-container')[0]['detail']
print('PASS saved/active node comparison, display-only exemption, shared 1999, collision and missing active node')

with TemporaryDirectory() as temp:
    def probe_runtime(cmd, **kw):
        if cmd[-1]=='core show uptime':
            return subprocess.CompletedProcess(cmd,0,'System uptime: 1 minute','')
        assert cmd[0]=='/usr/bin/curl' and '--noproxy' in cmd and cmd[-1].startswith('http://127.0.0.1/')
        return subprocess.CompletedProcess(cmd,0,'{"ok":true,"loggedIn":false}','')
    with patch.object(h,'asterisk_container',return_value='test-container'):
        checks=h.local_runtime_checks(probe_runtime,Path(__file__).parent,Path(temp))
        assert len(checks)==2 and all(c['ok'] for c in checks)
        def unavailable(cmd, **kw):
            return subprocess.CompletedProcess(cmd,1,'','')
        assert not any(c['ok'] for c in h.local_runtime_checks(unavailable,Path(__file__).parent,Path(temp)))
print('PASS bounded local Asterisk CLI and anonymous API readiness probes')

# Fresh vendor evidence is required in addition to the native local link.
from datetime import datetime, timezone
with TemporaryDirectory() as tmp:
    p=Path(tmp)
    vendor=p/'status.json'
    stamp=datetime.fromtimestamp(1000,timezone.utc).isoformat()
    beacon={'schema':1,'heartbeat':stamp,'runtime':{'name':'beacon-link','running':True},
            'bridge':{'kind':'allstar','target':'600000','connected':False,'held':False,'paused':False}}
    bcfg={'id':'beacon','mode':'beacon','node':'1977','backendMode':'managed'}
    def check(data, bridge=bcfg, now=1000):
        return h.vendor_transport_check(bridge,'600000',lambda *a,**kw:data,lambda:now)
    assert check(beacon)['state']=='transport-disconnected'
    beacon['bridge']['connected']=True
    assert check(beacon)['ok']
    assert check(beacon,now=1006)['state']=='transport-unverified'
    beacon['bridge']['target']='999999'
    assert not check(beacon)['ok']
    beacon['bridge']['target']='600000'
    beacon['bridge']['held']=True
    assert check(beacon)['state']=='vendor-hold'
    assert h.vendor_transport_check({**bcfg,'manualDisconnect':True},'600000',lambda *a,**kw:(_ for _ in ()).throw(AssertionError('manual hold probed')))['ok']
    zcfg={'id':'zello','mode':'zello','node':'1010','backendMode':'managed'}
    assert check({'epoch':999,'state':'online','channelReady':True},zcfg)['ok']
    assert not check({'epoch':999,'state':'online','channelReady':False},zcfg)['ok']
    assert not check({'epoch':800,'state':'online'},zcfg)['ok']
    zcfg['zelloRuntimeProfile']='external-isolated-v1'
    ext={'schema':1,'sampleEpoch':999.5,'status':{'channelReady':True,'state':'online'}}
    assert check(ext,zcfg)['ok'] and not check(ext,zcfg,1001)['ok']
    ext['status']['channelReady']=False
    assert check(ext,zcfg)['state']=='transport-disconnected'
    vendor.write_text(json.dumps(beacon)); vendor.chmod(0o600)
    assert h.vendor_status(vendor)==beacon
    vendor.chmod(0o666)
    try: h.vendor_status(vendor)
    except ValueError: pass
    else: raise AssertionError('unsafe vendor file accepted')
    vendor.chmod(0o600)
    (p/'alias').symlink_to(vendor)
    try: h.vendor_status(p/'alias')
    except OSError: pass
    else: raise AssertionError('vendor symlink accepted')
    # A locally established link with an offline remote transport must
    # make the full health result fail, without initiating a recovery.
    beacon['bridge'].update(held=False, connected=False)
    def linked_probe(cmd, **kwargs):
        if cmd[:2] == ['asterisk','-rx']:
            return subprocess.CompletedProcess(cmd,0,'NODE PEER STATE\n1977 127.0.0.1 ESTABLISHED\n','')
        return probe(cmd, **kwargs)
    original_transport=h.vendor_transport_check
    with patch.object(h,'asterisk_container',return_value=''), \
         patch.object(h,'local_runtime_checks',return_value=[]), \
         patch.object(h,'vendor_transport_check',side_effect=lambda bridge,node:original_transport(bridge,node,lambda *a,**kw:beacon,lambda:1000)):
        result=h.inspect({'node':'600000','bridges':[bcfg]},linked_probe,runtime_probes=True)
        assert not result['ok']
        assert any(c['kind']=='bridge-link' and c['ok'] for c in result['checks'])
        assert any(c['kind']=='bridge-transport' and not c['ok'] for c in result['checks'])
print('PASS Beacon and Zello transport readiness, stale/wrong target refusal, manual/vendor holds and protected status reads')

# Reuse actual preflight digest/manifest validation, not a parallel acceptance
# implementation. The trust reader is substituted only for temp fixture paths
# because source tests execute without root-owned fixture ancestors.
preflight=load('asr-install-preflight')
with TemporaryDirectory() as tmp:
    p=Path(tmp)
    native=p/'native.php'
    native.write_bytes(b'<?php // reviewed native\n')
    digest=hashlib.sha256(native.read_bytes()).hexdigest()
    root=p/'registry'; root.mkdir()
    path=p/'projection.php'; deny='personalPasskeyDeny'
    installations=[(path,deny)]
    content=(f"<?php\nif (!hash_equals('{digest}', (string) @hash_file('sha256','/var/www/html/asr/asr-api.php'))) {deny}(503);\n").encode()
    def rows():
        return d.projection_checks(native,preflight,installations,root)
    assert rows()==[]
    path.write_bytes(content)
    with patch.object(preflight,'trusted_bytes',side_effect=lambda path,limit=2*1024*1024:path.read_bytes()):
        assert not rows()[0]['ok'] and 'not enrolled' in rows()[0]['detail']
        folder=root/'personal'; folder.mkdir()
        artifact=folder/('projection-'+digest+'.php')
        artifact.write_bytes(content)
        (folder/'manifest.json').write_text(json.dumps({'schema':1,'projections':{digest:hashlib.sha256(content).hexdigest()}}))
        assert rows()[0]['ok']
        path.write_bytes(content+b'// tampered\n')
        assert not rows()[0]['ok']
        assert path.read_bytes()==content+b'// tampered\n'
        path.write_bytes(content)
        native.write_bytes(b'<?php // unreviewed native\n')
        assert not rows()[0]['ok']
        native.write_bytes(b'<?php // reviewed native\n')
        path.unlink()
        assert not rows()[0]['ok'] and 'missing' in rows()[0]['detail']
        path.write_bytes(content)
        assert rows()[0]['ok']
print('PASS read-only ASRPlus health reporting: absent, unenrolled, reviewed, tampered, stale native and missing enrolled projection')

# Root-private settings, legacy migration and disable must not send or
# inherit the previous recipient's pending notification.
with TemporaryDirectory() as tmp:
    p=Path(tmp); directory=p/'health'; legacy=p/'legacy'
    uid=os.getuid()
    with h.alert_lock(directory,uid):
        assert h.alert_settings(directory,legacy,uid)[0]=={'enabled':False,'recipient':''}
        legacy.write_text('legacy@example.invalid\n'); legacy.chmod(0o600)
        assert h.alert_settings(directory,legacy,uid)[0]['recipient']=='legacy@example.invalid'
        state=directory/'notification.json'
        state.write_text('{"failures":2,"alerted":true}');state.chmod(0o600)
        assert h.save_alert_settings({'enabled':True,'recipient':'new@example.invalid'},directory,legacy,uid)['enabled']
        assert not legacy.exists() and not state.exists()
        assert (directory/'recipient').stat().st_mode & 0o777==0o600
        assert h.alert_settings(directory,legacy,uid)[0]['recipient']=='new@example.invalid'
        state.write_text('{"failures":2,"alerted":true}');state.chmod(0o600)
        h.save_alert_settings({'enabled':True,'recipient':'new@example.invalid'},directory,legacy,uid)
        assert state.exists()
        for bad in ({'enabled':1,'recipient':'new@example.invalid'},{'enabled':True,'recipient':'bad\nBCC:other@example.invalid'},{'enabled':True,'recipient':'a@b'},{'enabled':True,'recipient':'new@example.invalid','other':1}):
            try: h.save_alert_settings(bad,directory,legacy,uid)
            except ValueError: pass
            else: raise AssertionError('invalid settings accepted')
        assert h.alert_settings(directory,legacy,uid)[0]['recipient']=='new@example.invalid'
        assert state.exists()
        h.save_alert_settings({'enabled':False,'recipient':'new@example.invalid'},directory,legacy,uid)
        assert not state.exists() and h.alert_settings(directory,legacy,uid)[0]=={'enabled':False,'recipient':''}
        legacy.write_text('old@example.invalid');legacy.chmod(0o600)
        assert not h.alert_settings(directory,legacy,uid)[0]['enabled']
        try:
            with h.alert_lock(directory,uid): pass
        except BlockingIOError: pass
        else: raise AssertionError('concurrent settings lock accepted')
    (directory/'recipient').chmod(0o644)
    try: h.alert_settings(directory,legacy,uid)
    except ValueError: pass
    else: raise AssertionError('unsafe private recipient accepted')
print('PASS health alert defaults, legacy migration, save/disable, recipient reset, strict input and concurrent lock')

repo=Path(__file__).resolve().parents[1]
api_path=repo/'server/asr-api.php'
if api_path.exists():
    api=api_path.read_text()
    start=api.index("if (in_array($action, ['health-alert-settings', 'health-alert-save'], true))")
    end=api.index("\nif (",start+1)
    block=api[start:end]
    assert block.index('asr_require_settings_admin_request();')<block.index('asr_health_alert_settings($save)')
    assert 'asr_require_post();' in block and "Cache-Control: no-store" in block
    start=api.index('function asr_require_settings_admin_request()')
    end=api.index('\nfunction ',start+1)
    gate=api[start:end]
    start=api.index('function asr_require_admin()')
    end=api.index('\nfunction ',start+1)
    admin=api[start:end]
    start=api.index('function asr_require_post()')
    end=api.index('\nfunction ',start+1)
    post=api[start:end]
    # Execute the actual route and role/origin/method gates using a stub
    # for the privileged helper. No session, account or live host mutation.
    harness="""<?php
    function asr_error($s,$status=400){ echo json_encode(['status'=>$status]); exit; }
    function asr_json($r){ echo json_encode($r); exit; }
    function asr_logged_in(){return $GLOBALS['role']!=='guest';}
    function adminUser(){return in_array($GLOBALS['role'],['admin','superuser'],true);}
    function asr_require_same_origin(){if(!$GLOBALS['origin'])asr_error('cross-site',403);}
    function asr_health_alert_settings($save){return ['status'=>200,'save'=>$save];}
    $v=json_decode($argv[1],true);$role=$v['role'];$origin=$v['origin'];$action=$v['action'];
    $_SERVER['REQUEST_METHOD']=$v['method'];$_SERVER['HTTP_X_ASR_REQUESTED_WITH']=$v['header'];
    """+gate+admin+post+block
    with TemporaryDirectory() as tmp:
        f=Path(tmp)/'permission.php';f.write_text(harness)
        for role in ('guest','read','modify','write','admin','superuser'):
            for action,method in (('health-alert-settings','GET'),('health-alert-save','POST')):
                args={'role':role,'origin':True,'action':action,'method':method,'header':'settings-admin'}
                for changes,expected in (({},200 if role in ('admin','superuser') else 403),({'origin':False},403),({'header':''},403),({'method':'PUT'},405 if role in ('admin','superuser') else 403)):
                    result=subprocess.run(['php',str(f),json.dumps({**args,**changes})],capture_output=True,text=True,check=True)
                    assert json.loads(result.stdout)['status']==expected,(args,changes,result.stdout)
    print('PASS actual PHP route: admin/superuser only, cross-origin/header/method rejection')
