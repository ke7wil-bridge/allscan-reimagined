#!/usr/bin/env python3
"""Local opt-in for the existing EchoLink identity log; no identity parser here."""
from pathlib import Path
import os
import re
import stat
import subprocess
import sys

LOG = Path('/var/log/asterisk/asr-echolink-identity.log')
SAMPLER = Path('/usr/local/sbin/allscan-reimagined-echolink-session')
UNIT = 'asrplus-echolink-logging.service'
LEGACY_UNIT = 'asrplus-echolink-identity-logging.service'


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=5, check=False)
    if result.returncode != 0:
        raise RuntimeError('Local service or Asterisk command failed')
    return result.stdout


def ast(value):
    result = command('/usr/sbin/asterisk', '-rx', value)
    if re.search(r'(?im)^(?:no such command|usage:|error:|unable to|command failed)', result):
        raise RuntimeError('Asterisk rejected the EchoLink logging command')
    return result


def trusted_file(path, *, private=False):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or (private and (stat.S_IMODE(info.st_mode) != 0o640 or info.st_nlink != 1))):
        raise RuntimeError('EchoLink logging requires a trusted, private log and ASR sampler')
    return info


def legacy_owns_logging():
    # An independently installed logging unit is never ours to stop or replace.
    result = subprocess.run(['/usr/bin/systemctl', 'is-active', LEGACY_UNIT],
                            capture_output=True, text=True, timeout=5, check=False)
    if result.stdout.strip() not in {'inactive', 'failed', 'unknown'} or result.returncode not in {3, 4}:
        return True
    return False


def check_ready():
    if legacy_owns_logging():
        raise RuntimeError('Another EchoLink logging service is running or its status is unknown')
    trusted_file(SAMPLER)
    if not os.access(SAMPLER, os.X_OK):
        raise RuntimeError('This ASR version does not have the EchoLink session sampler')
    info = trusted_file(LOG, private=True)
    parent = LOG.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
        raise RuntimeError('EchoLink log directory is not trusted')
    if not re.search(r'Debug level:\s+0\b', ast('core show settings')):
        raise RuntimeError('Global Asterisk debug is enabled or unknown; leave it unchanged')
    if not re.search(r'(?m)^\s*chan_echolink\.so\s', ast('module show like chan_echolink.so')):
        raise RuntimeError('EchoLink is not loaded on this node')
    rows = [line.split() for line in ast('logger show channels').splitlines()]
    debug = [r for r in rows if 'Enabled' in r and 'DEBUG' in r]
    if (len(debug) != 1 or len(debug[0]) < 5 or debug[0][1] != 'File'
            or debug[0][0] not in (str(LOG), str(LOG)[:35])):
        raise RuntimeError('Configure only the dedicated EchoLink log for debug before turning this on')
    # Asterisk truncates displayed paths; corroborate the exact open inode.
    pid = command('/usr/bin/systemctl', 'show', '--property=MainPID', '--value', 'asterisk.service').strip()
    if not re.fullmatch(r'[1-9][0-9]*', pid):
        raise RuntimeError('Cannot verify the running Asterisk logger')
    for fd in (Path('/proc') / pid / 'fd').iterdir():
        try:
            if os.readlink(fd) == str(LOG):
                opened = fd.stat()
                if (opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino):
                    return
        except OSError:
            continue
    raise RuntimeError('Cannot verify that Asterisk has the dedicated EchoLink log open')


def start():
    check_ready()
    ast('core set debug 1 chan_echolink.c')


def stop():
    if legacy_owns_logging():
        raise RuntimeError('Another EchoLink logging service owns debug; leave it unchanged')
    ast('core set debug 0 chan_echolink.c')


def main():
    if os.geteuid() != 0 or len(sys.argv) != 2 or sys.argv[1] not in {'start', 'stop', 'check'}:
        return 2
    try:
        {'start': start, 'stop': stop, 'check': check_ready}[sys.argv[1]]()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        # Do not echo raw logger contents or connection information.
        print(f'EchoLink identity logging: {exc if isinstance(exc, RuntimeError) else "prerequisite unavailable"}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
