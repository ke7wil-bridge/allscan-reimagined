#!/usr/bin/python3
"""Fixed-scope, rate-limited request mailbox. No install or shell operations."""
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import subprocess
import pwd

STATE = Path('/var/lib/asrplus-release-check')
INBOX = Path('/run/asrplus-release-check-inbox/request.json')
EXPORT_UNIT = 'asrplus-update-status.service'
# Satellites push the fresh result to the controller right away instead of on the
# next publisher tick (up to a minute). The controller has no publisher unit.
PUBLISH_UNIT = 'asrplus-update-publisher.service'
TTL = 240
COOLDOWN = 300

def read_epoch(path, now, *, uid=0, max_age=TTL):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or
                    info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > 128):
                return 0
            data = json.loads(stream.read(129))
        epoch = data.get('requestedEpoch') if isinstance(data, dict) and set(data) == {'requestedEpoch'} else None
        return epoch if type(epoch) is int and 0 <= now-epoch <= max_age else 0
    except (OSError, ValueError, TypeError):
        return 0

def write_epoch(path, epoch, mode=0o644):
    fd, name = tempfile.mkstemp(prefix='.release-check-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump({'requestedEpoch': epoch}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)

def locked_state(state, uid=0):
    state.mkdir(mode=0o755, exist_ok=True)
    info = state.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
        raise ValueError('untrusted release-check directory')
    fd = os.open(state/'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    stream = os.fdopen(fd, 'a+')
    fcntl.flock(stream, fcntl.LOCK_EX)
    return stream

def request(now, state=STATE, *, uid=0):
    with locked_state(state, uid):
        previous = read_epoch(state/'request.json', now, uid=uid, max_age=COOLDOWN-1)
        if previous:
            return {'ok': True, 'requestedEpoch': previous, 'expiresEpoch': previous+TTL,
                    'retryEpoch': previous+COOLDOWN, 'coalesced': True}
        write_epoch(state/'request.json', now)
        return {'ok': True, 'requestedEpoch': now, 'expiresEpoch': now+TTL,
                'retryEpoch': now+COOLDOWN, 'coalesced': False}

def worker(now, state=STATE, inbox=INBOX, export_unit=EXPORT_UNIT, *, uid=0,
           publish_unit=None):
    # A trusted publisher can request only this one fixed operation. An
    # unprivileged member publisher cannot choose commands, paths or arguments.
    # The persistent root-owned attempt record bounds work even across reboot.
    with locked_state(state, uid):
        requested = read_epoch(state/'request.json', now, uid=uid)
        if inbox is not None:
            for inbox_uid in {uid, agent_uid()}:
                if inbox_uid is not None:
                    requested = max(requested, read_epoch(inbox, now, uid=inbox_uid))
        if not requested:
            return False
        last = read_epoch(state/'attempt.json', now, uid=uid, max_age=COOLDOWN-1)
        if last:
            return False
        # Mark attempt BEFORE launch; failure never creates a retry storm.
        write_epoch(state/'attempt.json', now, 0o600)
    for unit, timeout in [('allscan-reimagined-release-check.service', 55), (export_unit, 12)]:
        try:
            subprocess.run(['/usr/bin/systemctl','start',unit], check=True,
                           timeout=timeout, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            # The UI compares actual successful checkedEpoch, not exit status.
            return False
    if publish_unit:
        try:
            # Best effort and non-blocking: the regular timer still publishes.
            subprocess.run(['/usr/bin/systemctl','start','--no-block',publish_unit],
                           check=False, timeout=5, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass
    return True

def agent_uid():
    try:
        return pwd.getpwnam('asrplus-agent').pw_uid
    except KeyError:
        return None

def main():
    if os.geteuid() != 0:
        return 1
    try:
        if sys.argv[1:] == ['--worker']:
            worker(int(time.time()), publish_unit=PUBLISH_UNIT if
                   Path('/etc/systemd/system/'+PUBLISH_UNIT).exists() else None)
        elif not sys.argv[1:]:
            raw = sys.stdin.buffer.read(129)
            if len(raw) > 128 or json.loads(raw) != {'operation':'check'}:
                raise ValueError('invalid request')
            print(json.dumps(request(int(time.time()))))
        else:
            return 1
    except (OSError, ValueError, TypeError):
        return 1
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
