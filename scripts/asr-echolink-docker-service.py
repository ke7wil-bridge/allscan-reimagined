#!/usr/bin/env python3
"""Manual opt-in host service for the existing personal 641890 container pair."""
import importlib.util
import os
import signal
import time
from pathlib import Path

HOST_FLAG=Path('/etc/asr-talker-authority/echolink-docker-service-641890-enabled')
path=Path(__file__).with_name('asr-echolink-docker-transport.py')
spec=importlib.util.spec_from_file_location('docker_transport',path)
transport=importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)

def host_enabled():
    return transport.native.trusted_flag(HOST_FLAG)

# Asterisk's CLI renders filenames in a fixed 35-character column.
# A truncated row alone cannot identify the exact logger. Require one matching
# row and corroborate the exact open file through Asterisk's own descriptors.
LOGGER_PATH=b'/var/log/asterisk/asr-echolink-identity.log'
LOGGER_PROBE='''p=/var/log/asterisk/asr-echolink-identity.log
test "$(cat /proc/1/comm)" = asterisk
test -f "$p"; test ! -L "$p"
test "$(stat -c '%u:%a' "$p")" = 0:640
inode=$(stat -Lc '%d:%i' "$p")
for f in /proc/1/fd/*; do
    if [ "$(readlink "$f" 2>/dev/null || true)" = "$p" ] &&
       [ "$(stat -Lc '%d:%i' "$f" 2>/dev/null || true)" = "$inode" ]; then
        printf 'EXACT_OPEN_LOG\n'
        exit 0
    fi
done
exit 1'''

def logging_ready():
    raw=transport._exec(transport.ASL,['/usr/sbin/asterisk','-rx','logger show channels'],65536)
    rows=[line.split() for line in raw.splitlines()]
    matches=[row for row in rows if row and row[0] in (LOGGER_PATH,LOGGER_PATH[:35])]
    if len(matches)!=1 or len(matches[0])<6 or matches[0][1]!=b'File' or b'Enabled' not in matches[0] or b'DEBUG' not in matches[0]:
        return False
    try:
        return transport._exec(transport.ASL,['/bin/sh','-ec',LOGGER_PROBE],4096)==b'EXACT_OPEN_LOG\n'
    except (OSError,ValueError,transport.subprocess.SubprocessError):
        return False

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
    fd=transport.producer_lock()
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
