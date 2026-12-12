#!/usr/bin/env python3
"""Fixed-path container writer. Never creates activation markers or enables logging."""
import grp, json, os, stat, sys, tempfile, time
from pathlib import Path
LIMIT=2097152
NODE='641890'
FLAG=Path('/etc/asr-talker-authority/echolink-session-authority-enabled')
ROOT=Path('/run/asr-echolink-identity')
def trusted(meta, kind, gid=None):
    return stat.S_IFMT(meta.st_mode)==kind and meta.st_uid==0 and not meta.st_mode & 0o022 and (gid is None or meta.st_gid==gid)
def enabled(flag=FLAG):
    try:
        if not trusted(flag.parent.lstat(),stat.S_IFDIR): return False
        before=flag.lstat()
        if not trusted(before,stat.S_IFREG) or before.st_size!=2: return False
        fd=os.open(flag,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            after=os.fstat(f.fileno())
            return trusted(after,stat.S_IFREG) and (before.st_dev,before.st_ino)==(after.st_dev,after.st_ino) and f.read(3)==b'1\n'
    except OSError: return False
def validate(raw,now):
    if len(raw)>LIMIT: raise ValueError('oversized feed')
    data=json.loads(raw)
    if not isinstance(data,dict) or type(data.get('schema')) is not int or data['schema']!=1 or data.get('authority')!='asr_echolink_session' or data.get('node')!=NODE or type(data.get('generated')) is not int or not 0<=now-data['generated']<=4 or not all(isinstance(data.get(k),dict) for k in ('current','sessions')): raise ValueError('invalid feed')
    return data
def write_feed(raw, root, gid, now, active):
    validate(raw,now)
    if not active(): raise PermissionError('authority not enabled')
    # The parent must already be trusted; never follow a substituted directory.
    if not trusted(root.parent.lstat(),stat.S_IFDIR): raise PermissionError('untrusted parent')
    try:
        root.mkdir(mode=0o750); os.chown(root,0,gid)
    except FileExistsError: pass
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    tmp=None
    try:
        meta=os.fstat(fd)
        if not trusted(meta,stat.S_IFDIR,gid) or stat.S_IMODE(meta.st_mode)!=0o750: raise PermissionError('untrusted output directory')
        import secrets
        tmp='.echo-'+secrets.token_hex(12)
        t=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
        with os.fdopen(t,'wb') as f:
            f.write(raw); f.flush(); os.fchown(f.fileno(),0,gid); os.fchmod(f.fileno(),0o640); os.fsync(f.fileno())
        if not active(): raise PermissionError('authority disabled during write')
        os.replace(tmp,'sessions.json',src_dir_fd=fd,dst_dir_fd=fd); tmp=None
    finally:
        if tmp is not None:
            try: os.unlink(tmp,dir_fd=fd)
            except FileNotFoundError: pass
        os.close(fd)
def invalidate_feed(root=ROOT):
    """Remove only the cached feed; keep consumer authority selected (Unknown on failure)."""
    if not trusted(root.parent.lstat(),stat.S_IFDIR):
        raise PermissionError('untrusted feed parent')
    try:
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        if not trusted(os.fstat(fd),stat.S_IFDIR):
            raise PermissionError('untrusted feed directory')
        try:
            meta=os.stat('sessions.json',dir_fd=fd,follow_symlinks=False)
        except FileNotFoundError:
            return
        if not trusted(meta,stat.S_IFREG) or meta.st_nlink!=1:
            raise PermissionError('untrusted cached feed')
        os.unlink('sessions.json',dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)

def main():
    if os.geteuid()!=0: raise SystemExit('fixed writer requires container root')
    if sys.argv[1:]==['--invalidate-feed']:
        invalidate_feed(); return
    if sys.argv[1:]==['--check-enabled']: raise SystemExit(0 if enabled() else 3)
    if sys.argv[1:]: raise SystemExit('invalid writer arguments')
    write_feed(sys.stdin.buffer.read(LIMIT+1),ROOT,grp.getgrnam('www-data').gr_gid,int(time.time()),enabled)
if __name__=='__main__': main()
