#!/usr/bin/env python3
"""Manual inactive-only installation/removal of the dedicated 641890 host service."""
import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import sys
import subprocess
import tempfile
from pathlib import Path

UNIT='allscan-reimagined-echolink-docker-641890.service'
DEST=Path('/usr/local/libexec/asr-echolink-docker-641890')
UNIT_PATH=Path('/etc/systemd/system')/UNIT
FLAG=Path('/etc/asr-talker-authority/echolink-docker-service-641890-enabled')
FILES=('asr-echolink-session-identity.py','asr-echolink-docker-transport.py','asr-echolink-docker-feed-writer.py','asr-echolink-docker-service.py')
MANIFEST='installed-sha256.json'
UPDATER=Path('/usr/local/libexec/allscan-reimagined/asr-container-updater.py')

def sha(data): return hashlib.sha256(data).hexdigest()
def trusted(path,kind):
    meta=path.lstat()
    if stat.S_IFMT(meta.st_mode)!=kind or meta.st_uid!=os.geteuid() or meta.st_mode&0o022:
        raise PermissionError('untrusted path: '+str(path))
    if kind==stat.S_IFREG and meta.st_nlink!=1: raise PermissionError('linked file: '+str(path))
    return meta

def secure_parent(path):
    for parent in (path,*path.parents): trusted(parent,stat.S_IFDIR)

def read(path):
    before=trusted(path,stat.S_IFREG)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        after=os.fstat(f.fileno())
        if (before.st_dev,before.st_ino)!=(after.st_dev,after.st_ino): raise PermissionError('file changed')
        data=f.read(1048577)
    if len(data)>1048576: raise ValueError('oversized service file')
    return data

def create(path,data,mode):
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,mode)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),mode); f.write(data);f.flush();os.fsync(f.fileno())
    except BaseException:
        path.unlink();raise

def install(source,dest,unit_path,guard,reload):
    guard()
    trusted(dest.parent,stat.S_IFDIR);trusted(unit_path.parent,stat.S_IFDIR)
    if os.path.lexists(dest) or os.path.lexists(unit_path): raise FileExistsError('refusing to overwrite installed service')
    data={name:read(source/'scripts'/name) for name in FILES}
    unit=read(source/'ops/talker-authority'/UNIT)
    manifest={name:sha(raw) for name,raw in data.items()};manifest[UNIT]=sha(unit)
    tmp=Path(tempfile.mkdtemp(prefix='.asr-echo-stage-',dir=dest.parent));placed=False; unit_placed=False
    try:
        for name,raw in data.items():create(tmp/name,raw,0o644)
        create(tmp/MANIFEST,json.dumps(manifest,sort_keys=True).encode()+b'\n',0o600)
        os.chmod(tmp,0o755);guard()
        # Reserve a dedicated destination, never replace an existing directory.
        dest.mkdir(mode=0o755);placed=True
        for name in (*FILES,MANIFEST): os.rename(tmp/name,dest/name)
        create(unit_path,unit,0o644);unit_placed=True
        reload()
    except BaseException:
        if unit_placed:unit_path.unlink()
        if placed:shutil.rmtree(dest)
        if unit_placed:
            try:reload()
            except Exception:pass
        raise
    finally:shutil.rmtree(tmp)

def remove(dest,unit_path,guard,reload):
    guard();trusted(dest,stat.S_IFDIR);trusted(dest.parent,stat.S_IFDIR);trusted(unit_path.parent,stat.S_IFDIR)
    if {p.name for p in dest.iterdir()}!=set((*FILES,MANIFEST)):raise ValueError('unexpected installed files; preserve for review')
    manifest=json.loads(read(dest/MANIFEST));expected={name:sha(read(dest/name)) for name in FILES};unit=read(unit_path);expected[UNIT]=sha(unit)
    if expected!=manifest:raise ValueError('installed file changed; preserve for review')
    guard();unit_path.unlink()
    try:reload()
    except BaseException:
        create(unit_path,unit,0o644)
        try:reload()
        except Exception:pass
        raise
    shutil.rmtree(dest)

def guard():
    if os.path.lexists(FLAG):raise PermissionError('host marker exists; disarm manually first')
    if os.path.lexists(FLAG.with_name('echolink-docker-service-641890-manage-logging')):raise PermissionError('managed logging marker exists; retire manually first')
    result=subprocess.run(['/usr/bin/systemctl','show',UNIT,'--property=ActiveState','--value'],capture_output=True,text=True,check=True,timeout=10)
    if result.stdout.strip()!='inactive':raise RuntimeError('service not verified inactive')
    result=subprocess.run(['/usr/bin/systemctl','show',UNIT,'--property=UnitFileState','--value'],capture_output=True,text=True,check=True,timeout=10)
    if result.stdout.strip() not in ('','disabled','static'):
        raise RuntimeError('service boot activation must be disabled before installation or removal')
    if os.path.lexists(UNIT_PATH.parent/'multi-user.target.wants'/UNIT):
        raise RuntimeError('service boot activation link still exists')
    # Do not remove a producer while its consumer is still opted in.
    subprocess.run(['/usr/bin/docker','exec','allscan-reimagined-layered-allscan-1','sh','-eu','-c','test ! -e /etc/asr-talker-authority/echolink-session-authority-enabled && test ! -L /etc/asr-talker-authority/echolink-session-authority-enabled && test ! -e /etc/asr-talker-authority/echolink-session-since && test ! -L /etc/asr-talker-authority/echolink-session-since && test ! -e /run/asr-echolink-identity/sessions.json && test ! -L /run/asr-echolink-identity/sessions.json'],check=True,timeout=5)

def reload():subprocess.run(['/usr/bin/systemctl','daemon-reload'],check=True,timeout=30)
def verify_updater_match(source, installed):
    secure_parent(installed.parent)
    if read(installed)!=read(source/'scripts/asr-container-updater.py'): raise RuntimeError('install matching qualified updater before the manual host service')


def load_updater(source, installed, require_match):
    expected=source/'scripts/asr-container-updater.py'
    read(expected)
    if require_match:verify_updater_match(source,installed)
    spec=importlib.util.spec_from_file_location('asr_echolink_service_updater_guard',expected)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def require_idle_updater(module):
    if module.active_jobs(): raise RuntimeError('container update or interrupted recovery pending')


def prepare_legacy_handoff(source,dest,unit_path,guard):
    # Require the exact installed package and disarmed state before mutation.
    guard()
    secure_parent(dest)
    for name in FILES:
        if read(dest/name)!=read(source/'scripts'/name):
            raise RuntimeError('legacy handoff requires exact installed service package')
    if read(unit_path)!=read(source/'ops/talker-authority'/UNIT):
        raise RuntimeError('legacy handoff requires exact installed unit')
    previous=sys.dont_write_bytecode
    sys.dont_write_bytecode=True
    try:
        spec=importlib.util.spec_from_file_location('asr_echolink_reviewed_handoff',dest/'asr-echolink-docker-service.py')
        service=importlib.util.module_from_spec(spec);spec.loader.exec_module(service)
        guard()
        service.retire_reviewed_legacy_units()
        service.verify_legacy_handoff()
    finally:
        sys.dont_write_bytecode=previous

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('action',choices=('install','remove','prepare-legacy-handoff'));args=parser.parse_args()
    if os.geteuid()!=0:parser.error('administrator authentication required')
    secure_parent(DEST.parent);secure_parent(UNIT_PATH.parent)
    source=Path(__file__).absolute().parent.parent
    for p in (source/'scripts',source/'ops/talker-authority'):secure_parent(p)
    updater=load_updater(source,UPDATER,args.action!='remove')
    with updater.guard():
        require_idle_updater(updater)
        if args.action=='install':
            verify_updater_match(source,UPDATER)
            install(source,DEST,UNIT_PATH,guard,reload)
        elif args.action=='remove':
            remove(DEST,UNIT_PATH,guard,reload)
        else:
            prepare_legacy_handoff(source,DEST,UNIT_PATH,guard)
    print('Completed inactive-only service '+args.action+'; no activation performed')
if __name__=='__main__':main()
