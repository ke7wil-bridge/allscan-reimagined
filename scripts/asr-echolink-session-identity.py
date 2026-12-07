#!/usr/bin/env python3
"""ASR-owned candidate sampler of local EchoLink connection events; no directory guesses.
Publish only session callsigns and times, not log entries, addresses or names.
"""
import argparse
from datetime import datetime
import json
import grp
import stat
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

LOG = Path('/var/log/asterisk/asr-echolink-identity.log')
OUTPUT = Path('/run/asr-echolink-identity/sessions.json')
EVENT = re.compile(r'^\[([^\]]+)\]\s+DEBUG\[\d+\](?:\[[^\]]+\])?:?\s+chan_echolink\.c(?::\d+\s+\w+)?:\s+New Call - Callsign ([A-Z0-9*\/-]{2,12}), IP Address [^,]+, Node ([0-9]{1,6}), Name ', re.I)
CALL = re.compile(r'^[A-Z0-9*][A-Z0-9*\/-]{1,11}$')
NODE = re.compile(r'^3[0-9]{6}$')
UID = re.compile(r'^([0-9]+)\.[0-9]+$')

def valid_call(call):
    return (isinstance(call,str) and bool(CALL.fullmatch(call))
            and call.upper() not in {'OUTBOUND','INBOUND','UNKNOWN','RELAY'}
            and any(c.isalpha() for c in call))

def parse_events(lines):
    events=[]
    for line in lines:
        match=EVENT.match(line)
        if not match: continue
        stamp,call,number=match.groups()
        call=call.upper()
        if (not valid_call(call) and call not in {'OUTBOUND','INBOUND','UNKNOWN','RELAY'}) or not 0<int(number)<=999999: continue
        try: when=datetime.fromisoformat(stamp).timestamp()
        except ValueError: continue
        events.append(dict(node=f'3{int(number):06d}',call=call,time=when))
    return events

def read_events():
    events=[]
    for path in (LOG.with_name(LOG.name+'.1'),LOG):
        try:
            with path.open('rb') as f:
                f.seek(0,os.SEEK_END); f.seek(max(0,f.tell()-131072))
                events.extend(parse_events(f.read(131072).decode('utf8','replace').splitlines()))
        except OSError: pass
    return events

def parse_channels(raw):
    active={}
    for line in raw.splitlines():
        f=line.split('!')
        if len(f)>13 and f[0].lower().startswith('echolink/') and f[4]=='Up' and NODE.fullmatch(f[7]) and UID.fullmatch(f[-1]):
            active.setdefault(f[7],[]).append(f[-1])
    return active

def reconcile(active,events,previous,now):
    now=int(now)
    sessions={k:dict(v) for k,v in previous.items() if isinstance(v,dict) and valid_call(v.get('call')) and isinstance(v.get('last'),(int,float)) and now-86400<=v['last']<=now+1}
    current={}
    for node,uids in active.items():
        if len(uids)!=1: continue
        uid=uids[0]; match=UID.fullmatch(uid)
        if not match: continue
        start=int(match[1])
        if not 0<start<=now+1: continue
        key=node+':'+uid
        entry=sessions.get(key)
        candidates={e['call'] for e in events if e['node']==node and abs(e['time']-start)<=3 and e['time']<=now+1}
        # A direction placeholder sharing the channel's creation window is
        # ambiguous, even if another candidate looks like a real callsign.
        if any(not valid_call(c) for c in candidates):
            sessions.pop(key,None); continue
        # Reject disagreement even after earlier evidence was recorded.
        if len(candidates)>1 or (entry and candidates and entry['call'] not in candidates):
            sessions.pop(key,None); continue
        if entry is None:
            if len(candidates)!=1: continue
            entry=dict(node=node,uid=uid,start=start,last=now,call=next(iter(candidates)),talkStarts=[])
            sessions[key]=entry
        entry['last']=now
        current[node]=entry
    return current,dict(sorted(sessions.items(),key=lambda kv:kv[1]['last'],reverse=True)[:1000])

def read_json(path):
    try:
        with path.open('rb') as f:
            raw=f.read(2097153)
        if len(raw)>2097152: return {}
        data=json.loads(raw)
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):return {}

def write_snapshot(data, group="www-data"):
    if OUTPUT.parent.is_symlink() or OUTPUT.parent.stat().st_uid != 0 or OUTPUT.parent.stat().st_mode & 0o022:
        raise PermissionError('untrusted session output directory')
    fd,tmp=tempfile.mkstemp(prefix='.echo-',dir=OUTPUT.parent)
    try:
        with os.fdopen(fd,'w') as f: json.dump(data,f,separators=(',',':'))
        os.chmod(tmp,0o640)
        # RuntimeDirectory is root:www-data. Explicit file group is needed.
        os.chown(tmp,0,grp.getgrnam(group).gr_gid)
        os.replace(tmp,OUTPUT)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def trusted_flag(path):
    try:
        parent=path.parent.lstat()
        before=path.lstat()
        if parent.st_uid!=0 or not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o022:
            return False
        if before.st_uid!=0 or not stat.S_ISREG(before.st_mode) or before.st_mode & 0o022 or before.st_size!=2:
            return False
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            opened=os.fstat(f.fileno())
            return (opened.st_dev,opened.st_ino)==(before.st_dev,before.st_ino) and f.read(3)==b'1\n'
    except OSError:
        return False

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node',required=True)
    parser.add_argument('--group',default='www-data')
    args=parser.parse_args()
    if not re.fullmatch(r'[0-9]{3,7}',args.node): parser.error('invalid ASR node')
    if os.geteuid()!=0: parser.error('root service required')
    try: grp.getgrnam(args.group)
    except KeyError: parser.error('unknown web group')
    flag=Path('/etc/asr-talker-authority/echolink-session-authority-enabled')
    if not trusted_flag(flag): return
    native_path=Path('/run/allscan-reimagined')/f'astapi-{args.node}.json'
    previous={}
    while trusted_flag(flag):
        try:
            result=subprocess.run(['/usr/sbin/asterisk','-rx','core show channels concise'],capture_output=True,text=True,timeout=1.5,check=True)
            now=time.time()
            current,sessions=reconcile(parse_channels(result.stdout),read_events(),previous,now)
            native=read_json(native_path); row=native.get('current',{}).get(args.node,{}).get('current_talker')
            if isinstance(row,dict) and str(row.get('source','')).lower()=='echolink' and 0<=now-native.get('updated',0)<=4:
                entry=current.get(str(row.get('node','')))
                start=row.get('started_epoch') or row.get('keyed_started_epoch')
                if entry and isinstance(start,int) and entry['start']<=start<=now+1:
                    entry['talkStarts']=list(dict.fromkeys([*entry.get('talkStarts',[]),start]))[-100:]
            write_snapshot(dict(schema=1,authority='asr_echolink_session',node=args.node,generated=int(now),current=current,sessions=sessions),args.group)
            previous=sessions
        except (OSError,subprocess.SubprocessError,TypeError,ValueError):
            # A stale feed is rejected by the consumer; never publish stale current identities.
            pass
        time.sleep(1)

if __name__=='__main__': main()
