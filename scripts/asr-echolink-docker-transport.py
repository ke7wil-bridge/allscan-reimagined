#!/usr/bin/env python3
"""Opt-in qualification transport for existing personal node 641890 only.
No activation, logger mutation, container creation, or host Docker socket mounts.
The upstream native sampler and PHP identity pipeline remain unchanged.
"""
import base64, fcntl, importlib.machinery, importlib.util, json, os, select, stat, subprocess, time
from pathlib import Path
from datetime import datetime, timezone

NODE = '641890'
ASL = 'allstarlink3'
WEB = 'allscan-reimagined-layered-allscan-1'
LIMIT = 2097152
LOCK = Path('/run/asr-echolink-docker-service/producer.lock')
p = Path(__file__).with_name('asr-echolink-session-identity.py')
loader = importlib.machinery.SourceFileLoader('native_session_identity', str(p))
spec = importlib.util.spec_from_loader(loader.name, loader)
native = importlib.util.module_from_spec(spec)
loader.exec_module(native)

TIMEOUT = 3
# A fresh `docker exec` per probe costs a runc start each time (about six per
# second here). Each container instead gets one long-lived `docker exec -i`
# running this loop; every request still runs as its own process with the
# same argv, default user, stdin and per-request 3 s deadline. Failed or
# timed-out requests are never retried: the channel is killed and the error
# raised exactly as `subprocess.run(..., check=True, timeout=3)` raised it.
CHANNEL_SERVER = r'''
import base64,json,subprocess,sys
for line in sys.stdin:
    q=json.loads(line)
    io={'stdin':subprocess.DEVNULL} if q['input'] is None else {'input':base64.b64decode(q['input'])}
    try:
        p=subprocess.run(q['argv'],capture_output=True,timeout=q['timeout'],**io)
        rc,out,err=p.returncode,p.stdout,p.stderr
        if rc<0: rc=128-rc
    except subprocess.TimeoutExpired: rc,out,err=None,b'',b''
    except FileNotFoundError: rc,out,err=127,b'',b''
    except OSError: rc,out,err=126,b'',b''
    sys.stdout.write(json.dumps({'rc':rc,'out':base64.b64encode(out[:q['limit']+1]).decode(),'err':base64.b64encode(err[:65536]).decode()})+'\n')
    sys.stdout.flush()
'''
_channels = {}

def _open_channel(container):
    # GOMAXPROCS=1 keeps each idle docker client at ~6 threads (unit TasksMax=32).
    proc = subprocess.Popen(['/usr/bin/docker', 'exec', '-i', container, '/usr/bin/python3', '-I', '-B', '-c', CHANNEL_SERVER],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env={**os.environ, 'GOMAXPROCS': '1'})
    _channels[container] = proc
    return proc

def _drop_channel(container):
    proc = _channels.pop(container, None)
    if proc is None: return
    try: proc.kill()
    except OSError: pass
    proc.wait()
    for pipe in (proc.stdin, proc.stdout):
        try: pipe.close()
        except OSError: pass

def close_channels():
    for container in list(_channels): _drop_channel(container)

def _exec(container, args, limit, data=None):
    if container not in (ASL, WEB): raise ValueError('unapproved container')
    argv = ['/usr/bin/docker', 'exec', *(['-i'] if data is not None else []), container, *args]
    deadline = time.monotonic() + TIMEOUT
    proc = _channels.get(container)
    if proc is None or proc.poll() is not None:
        _drop_channel(container)
        proc = _open_channel(container)
    request = json.dumps({'argv': list(args), 'limit': limit, 'timeout': max(0.05, deadline - time.monotonic()),
                          'input': None if data is None else base64.b64encode(data).decode()}).encode() + b'\n'
    try:
        try:
            proc.stdin.write(request); proc.stdin.flush()
        except BrokenPipeError:
            # The channel had already exited, so nothing ran; open the
            # fresh exec the old code would have spawned (not a retry).
            _drop_channel(container)
            proc = _open_channel(container)
            proc.stdin.write(request); proc.stdin.flush()
        reply = bytearray()
        cap = (limit + 65538) * 4 // 3 + 1024
        while not reply.endswith(b'\n'):
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                raise subprocess.TimeoutExpired(argv, TIMEOUT)
            part = os.read(proc.stdout.fileno(), 65536)
            if not part: raise subprocess.CalledProcessError(125, argv)
            reply.extend(part)
            if len(reply) > cap: raise ValueError('oversized evidence')
        reply = json.loads(reply)
    except BaseException:
        _drop_channel(container)
        raise
    out = base64.b64decode(reply['out'])
    if reply['rc'] is None:
        _drop_channel(container)
        raise subprocess.TimeoutExpired(argv, TIMEOUT)
    if reply['rc']: raise subprocess.CalledProcessError(reply['rc'], argv, out, base64.b64decode(reply['err']))
    if len(out) > limit: raise ValueError('oversized evidence')
    return out

def containers_ready():
    """Only inspect the fixed existing pair; never start or recreate either."""
    result=subprocess.run(['/usr/bin/docker','inspect','--format','{{.State.Running}}',ASL,WEB],
                          capture_output=True,text=True,check=False,timeout=3)
    return result.returncode==0 and result.stdout.splitlines()==['true','true']

# The managed basename deliberately does not match Asterisk package *.log.
MANAGED_LOG_NAME='asr-echolink-session-641890'

# Read only the selected two dedicated log generations, through pinned descriptors.
# Refuse unsafe files even between service health checks or external rotation.
READ_LOG=r"""
import os,stat,sys
name=sys.argv[1]
if name not in ('asr-echolink-identity.log','asr-echolink-identity.log.1','asr-echolink-session-641890','asr-echolink-session-641890.1'): raise ValueError('invalid log name')
d=os.open('/var/log/asterisk',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
    if os.fstat(d).st_mode&0o022: raise PermissionError('writable log directory')
    try: fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=d)
    except FileNotFoundError: sys.exit(3)
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o640 or st.st_nlink!=1: raise PermissionError('untrusted log')
        f.seek(max(0,st.st_size-131072))
        sys.stdout.buffer.write(f.read(131072))
finally: os.close(d)
"""

def collect_inputs(node, managed=False):
    if node != NODE: raise ValueError('unapproved Docker node')
    channels = _exec(ASL, ['/usr/sbin/asterisk','-rx','core show channels concise'], 1048576)
    events = []
    for suffix in ('.1',''):
        name = (MANAGED_LOG_NAME if managed else native.LOG.name)+suffix
        try: raw = _exec(ASL, ['/usr/bin/python3','-I','-B','-c',READ_LOG,name], 131072)
        except subprocess.CalledProcessError as error:
            if suffix and error.returncode==3: continue
            raise
        # Existing ASL container emits UTC. Normalize timestamps without
        # modifying host timezone or the native parser's clock semantics.
        for line in raw.decode('utf-8','replace').splitlines():
            m = native.EVENT.match(line)
            if not m: continue
            try: stamp = datetime.fromisoformat(m.group(1))
            except ValueError: continue
            if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
            events.extend(native.parse_events(['['+stamp.isoformat()+']'+line[len(m.group(1))+2:]]))
    raw = _exec(WEB, ['/usr/bin/head','-c',str(LIMIT+1),f'/run/allscan-reimagined/astapi-{NODE}.json'], LIMIT)
    snapshot = json.loads(raw)
    if not isinstance(snapshot,dict) or not isinstance(snapshot.get('current'),dict) or not isinstance(snapshot['current'].get(NODE),dict):
        raise ValueError('wrong node or invalid ASTAPI snapshot')
    return native.parse_channels(channels.decode('utf-8','replace')), events, snapshot

def build_snapshot(previous, now=None, managed=False, evidence_after=None):
    active, events, snapshot = collect_inputs(NODE,managed=managed)
    now = time.time() if now is None else now
    if evidence_after is not None:
        if not managed or type(evidence_after) is not int: raise ValueError('invalid recovery boundary')
        # Never reconstruct a session whose UID predates or shares the recovery
        # second, even if an old event is still present in a rotated generation.
        active={node:[uid for uid in uids if int(uid.split('.',1)[0])>evidence_after]
                for node,uids in active.items() if len(uids)==1}
        events=[event for event in events if event['time']>evidence_after]
        previous={key:row for key,row in previous.items() if type(row.get('start')) is int and row['start']>evidence_after}
    current, sessions = native.reconcile(active, events, previous, now)
    row = snapshot['current'][NODE].get('current_talker')
    updated = snapshot.get('updated')
    if isinstance(row,dict) and str(row.get('source','')).lower() == 'echolink' and type(updated) in (int,float) and 0 <= now-updated <= 4:
        entry = current.get(str(row.get('node','')))
        start = row.get('started_epoch') or row.get('keyed_started_epoch')
        if entry and type(start) is int and entry['start'] <= start <= now+1:
            entry['talkStarts'] = list(dict.fromkeys([*entry.get('talkStarts',[]),start]))[-100:]
    return dict(schema=1,authority='asr_echolink_session',node=NODE,generated=int(now),current=current,sessions=sessions)

def publish_snapshot(snapshot):
    """Explicit host-side handoff, no activation or logger changes."""
    if snapshot.get('node')!=NODE: raise ValueError('wrong publish node')
    raw=json.dumps(snapshot,separators=(',',':')).encode()
    if len(raw)>LIMIT: raise ValueError('oversized feed')
    writer=Path(__file__).with_name('asr-echolink-docker-feed-writer.py').read_text()
    _exec(WEB,['/usr/bin/python3','-c',writer],4096,data=raw)

def publish_once(previous, managed=False, evidence_after=None):
    snapshot=build_snapshot(previous,managed=managed,evidence_after=evidence_after)
    publish_snapshot(snapshot)
    return snapshot['sessions']


def invalidate_feed():
    writer=Path(__file__).with_name('asr-echolink-docker-feed-writer.py').read_text()
    _exec(WEB,['/usr/bin/python3','-c',writer,'--invalidate-feed'],4096)

def authority_enabled():
    writer=Path(__file__).with_name('asr-echolink-docker-feed-writer.py').read_text()
    try:
        _exec(WEB,['/usr/bin/python3','-c',writer,'--check-enabled'],4096)
    except subprocess.CalledProcessError as exc:
        if exc.returncode==3: return False
        raise
    return True

def acquire_lock(path):
    parent=path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.geteuid() or stat.S_IMODE(parent.st_mode)!=0o700:
        raise PermissionError('untrusted producer runtime directory')
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        meta=os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.geteuid() or stat.S_IMODE(meta.st_mode)!=0o600 or meta.st_nlink!=1:
            raise PermissionError('untrusted producer lock')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def producer_lock():
    if os.geteuid()!=0: raise PermissionError('active producer requires administrator authentication')
    try: LOCK.parent.mkdir(mode=0o700)
    except FileExistsError: pass
    return acquire_lock(LOCK)


def run_bounded(seconds):
    """Explicit foreground qualification only. No automatic service activation."""
    if type(seconds) is not int or not 1<=seconds<=240:
        raise ValueError('qualification window must be 1–240 seconds')
    if not authority_enabled(): return 0
    fd=producer_lock()
    try:
        deadline=time.monotonic()+seconds
        previous={}
        published=0
        while time.monotonic()<deadline and authority_enabled():
            if time.monotonic()>=deadline: break
            previous=publish_once(previous)
            published+=1
            time.sleep(max(0,min(1,deadline-time.monotonic())))
        return published
    finally:
        os.close(fd)

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qualify-seconds',required=True,type=int,choices=range(1,241),metavar='1-240')
    args=parser.parse_args()
    print(f'Published {run_bounded(args.qualify_seconds)} qualification snapshots')
