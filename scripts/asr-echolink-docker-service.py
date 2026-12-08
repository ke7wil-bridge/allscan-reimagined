#!/usr/bin/env python3
"""Manual opt-in host service for the existing personal 641890 container pair."""
import importlib.util
import os
import signal
import logging
import stat
import sys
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

def await_existing_pair(stop, enabled=host_enabled, seconds=30):
    """Bounded startup grace for Docker restart; never touch container lifecycle."""
    deadline=time.monotonic()+seconds
    while not stop() and enabled():
        try:
            if transport.containers_ready(): return True
        except (OSError,transport.subprocess.SubprocessError):
            pass
        if time.monotonic()>=deadline:
            raise RuntimeError('existing EchoLink container pair not ready')
        time.sleep(1)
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

def remove_activation_marker(flag, owner=0):
    """Unlink only a regular marker in a trusted directory, using pinned dirfd."""
    try:
        parent=os.open(flag.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        meta=os.fstat(parent)
        if meta.st_uid!=owner or meta.st_mode&0o022:
            raise PermissionError('untrusted activation directory')
        try:
            fd=os.open(flag.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise PermissionError('cannot safely open activation marker') from exc
        try:
            meta=os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=owner or meta.st_nlink!=1 or meta.st_mode&0o022:
                raise PermissionError('untrusted activation marker')
            current=os.stat(flag.name,dir_fd=parent,follow_symlinks=False)
            if (current.st_dev,current.st_ino)!=(meta.st_dev,meta.st_ino):
                raise PermissionError('activation marker changed')
            os.unlink(flag.name,dir_fd=parent)
            os.fsync(parent)
        finally:
            os.close(fd)
    finally:
        os.close(parent)

def disarm_on_failure(error, flag=HOST_FLAG):
    """Fail closed: disarm the trusted opt-in marker; never restart legacy."""
    logging.critical('EchoLink identity producer failed; administrator action required: %s', type(error).__name__)
    try:
        remove_activation_marker(flag)
    except Exception:
        logging.exception('CRITICAL: EchoLink activation marker could not be disarmed')
        raise

def cleanup_failed_service():
    """Handle fatal process exits that could bypass Python exception cleanup."""
    if os.geteuid()!=0: raise PermissionError('host root service required')
    if os.environ.get('SERVICE_RESULT') in (None,'success'): return
    # Do not disarm a different live producer that holds the shared lock.
    fd=transport.producer_lock()
    try:
        try:
            disarm_on_failure(RuntimeError('systemd service failure'))
        finally:
            transport.invalidate_feed()
    finally:
        os.close(fd)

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
        try:
            if await_existing_pair(lambda:stopped):
                if not transport.authority_enabled():
                    raise RuntimeError('consumer authority not enabled')
                run(lambda:stopped)
        except Exception as error:
            try:
                disarm_on_failure(error)
            finally:
                try:
                    transport.invalidate_feed()
                except Exception:
                    logging.exception('CRITICAL: EchoLink cached feed could not be invalidated')
            raise
    finally:
        os.close(fd)
if __name__=='__main__':
    if sys.argv[1:]==['--cleanup-failed-service']:
        cleanup_failed_service()
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit('invalid service arguments')
