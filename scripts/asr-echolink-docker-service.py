#!/usr/bin/env python3
"""Manual opt-in host service for the existing personal 641890 container pair."""
import fcntl
import importlib.util
import os
import signal
import stat
import time
from pathlib import Path

HOST_FLAG=Path('/etc/asr-talker-authority/echolink-docker-service-641890-enabled')
LOCK=Path('/run/asr-echolink-docker-service/producer.lock')
path=Path(__file__).with_name('asr-echolink-docker-transport.py')
spec=importlib.util.spec_from_file_location('docker_transport',path)
transport=importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)

def host_enabled():
    return transport.native.trusted_flag(HOST_FLAG)

def acquire_lock(path):
    parent=path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=os.geteuid() or stat.S_IMODE(parent.st_mode)!=0o700:
        raise PermissionError('untrusted service runtime directory')
    fd=os.open(path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        meta=os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.geteuid() or stat.S_IMODE(meta.st_mode)!=0o600 or meta.st_nlink!=1:
            raise PermissionError('untrusted service lock')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise

def logging_ready():
    raw=transport._exec(transport.ASL,['/usr/sbin/asterisk','-rx','logger show channels'],65536)
    return any(line.split() and line.split()[0].endswith(b'/asr-echolink-identity.log') and b'Enabled' in line.split() and b'DEBUG' in line.split() for line in raw.splitlines())

def run(stop, enabled=host_enabled):
    previous={}
    count=0
    if stop() or not enabled() or not transport.authority_enabled(): return count
    if not logging_ready(): raise RuntimeError('required EchoLink driver logging not enabled')
    while not stop() and enabled() and transport.authority_enabled():
        previous=transport.publish_once(previous)
        count+=1
        time.sleep(1)
    return count

def main():
    if os.geteuid()!=0: raise SystemExit('host root service required')
    if not host_enabled(): return
    fd=acquire_lock(LOCK)
    stopped=False
    def shutdown(*_):
        nonlocal stopped
        stopped=True
    try:
        signal.signal(signal.SIGTERM,shutdown)
        signal.signal(signal.SIGINT,shutdown)
        run(lambda:stopped)
    finally:
        os.close(fd)
if __name__=='__main__': main()
