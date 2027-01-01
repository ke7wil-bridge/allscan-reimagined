#!/usr/bin/env python3
"""Manual opt-in host service for the existing personal 641890 container pair."""
import importlib.util
import os
import signal
import logging
import stat
import sys
import re
import smtplib
import json
from email.message import EmailMessage
import time
from pathlib import Path

HOST_FLAG=Path('/etc/asr-talker-authority/echolink-docker-service-641890-enabled')
MANAGED_LOGGING=HOST_FLAG.with_name('echolink-docker-service-641890-manage-logging')
ALERT_RECIPIENT=HOST_FLAG.with_name('echolink-docker-service-641890-alert-recipient')
LEGACY_INVENTORY=HOST_FLAG.with_name('echolink-docker-service-641890-legacy.json')
SERVICE_UNIT='allscan-reimagined-echolink-docker-641890.service'
FAILURE_RESULTS={'resources','protocol','timeout','exit-code','signal','core-dump','watchdog','start-limit-hit','oom-kill','exec-condition'}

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
for f in $(find /proc/1/fd -maxdepth 1 -lname "$p" 2>/dev/null); do
    if [ "$(stat -Lc '%d:%i' "$f" 2>/dev/null || true)" = "$inode" ]; then
        printf 'EXACT_OPEN_LOG\n'
        exit 0
    fi
done
exit 1'''

MANAGED_LOGGER_PATH=('/var/log/asterisk/'+transport.MANAGED_LOG_NAME).encode()

def logging_ready(managed=False):
    path=MANAGED_LOGGER_PATH if managed else LOGGER_PATH
    raw=transport._exec(transport.ASL,['/usr/sbin/asterisk','-rx','logger show channels'],65536)
    rows=[line.split() for line in raw.splitlines()]
    matches=[row for row in rows if row and row[0] in (path,path[:35])]
    if len(matches)!=1 or len(matches[0])<6 or matches[0][1]!=b'File' or b'Enabled' not in matches[0] or b'DEBUG' not in matches[0]:
        return False
    try:
        return transport._exec(transport.ASL,['/bin/sh','-ec',LOGGER_PROBE.replace(LOGGER_PATH.decode(),path.decode())],4096)==b'EXACT_OPEN_LOG\n'
    except (OSError,ValueError,transport.subprocess.SubprocessError):
        return False

# A separate trusted opt-in delegates only the dedicated dynamic logger and
# chan_echolink debug setting. Never enable global debug, edit Asterisk config,
# rotate other logs, or start/recreate any container.
LOG_NAME=transport.MANAGED_LOG_NAME
LOG_SOFT_LIMIT=1048576
LOG_HARD_LIMIT=2097152
LOG_CHECK_SECONDS=10
LOG_RECOVERY_COOLDOWN=60
RELOAD_EVIDENCE_SECONDS=30
LOG_FILE_HELPER=r"""
import os,stat,sys
name='asr-echolink-session-641890'
action=sys.argv[1]
if action not in ('prepare','size','rotate'): raise ValueError('invalid action')
d=os.open('/var/log/asterisk',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
def verify(n):
    st=os.stat(n,dir_fd=d,follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o640 or st.st_nlink!=1:
        raise PermissionError('untrusted dedicated log')
    return st
try:
    if os.fstat(d).st_mode&0o022: raise PermissionError('writable log directory')
    if action=='rotate':
        verify(name)
        try: verify(name+'.1')
        except FileNotFoundError: pass
        os.replace(name,name+'.1',src_dir_fd=d,dst_dir_fd=d)
    if action in ('prepare','rotate'):
        try: verify(name)
        except FileNotFoundError:
            fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o640,dir_fd=d)
            try: os.fchmod(fd,0o640);os.fsync(fd)
            finally: os.close(fd)
        os.fsync(d)
    try: verify(name+'.1')
    except FileNotFoundError: pass
    print(verify(name).st_size)
finally: os.close(d)
"""

def managed_logging_enabled():
    return transport.native.trusted_flag(MANAGED_LOGGING)

def ast_cli(command):
    return transport._exec(transport.ASL,['/usr/sbin/asterisk','-rx',command],65536)

class LoggerStatusUnavailable(RuntimeError):
    pass

class MaintenanceProbeUnavailable(LoggerStatusUnavailable):
    pass

def logger_matches():
    raw=ast_cli('logger show channels')
    rows=[line.split() for line in raw.splitlines()]
    if (not any(row==[b'Channel',b'Type',b'Formatter',b'Status',b'Configuration'] for row in rows)
        or not any(b'Enabled' in row or b'Disabled' in row for row in rows)):
        raise LoggerStatusUnavailable('unrecognized logger status')
    return [row for row in rows
            if row and row[0] in (MANAGED_LOGGER_PATH,MANAGED_LOGGER_PATH[:35])]

def expected_shape(rows):
    return (len(rows)==1 and len(rows[0])>=6 and rows[0][1]==b'File'
            and b'Enabled' in rows[0] and b'DEBUG' in rows[0])

def log_file(action):
    raw=transport._exec(transport.ASL,['/usr/bin/python3','-I','-B','-c',LOG_FILE_HELPER,action],128)
    return int(raw.strip())

def set_module_debug(level):
    if level not in (0,1): raise ValueError('invalid debug level')
    result=ast_cli(f'core set debug {level} chan_echolink.c')
    if re.search(rb'no such|usage:|not found|failed|error',result,re.I):
        raise RuntimeError('EchoLink module debug command rejected')

def add_logger():
    if logger_matches(): raise RuntimeError('dedicated logger already exists')
    log_file('prepare')
    ast_cli('logger add channel '+LOG_NAME+' debug')
    if not logging_ready(managed=True): raise LoggerStatusUnavailable('dedicated logger could not be verified')

def prepare_managed_logging():
    if not managed_logging_enabled(): raise PermissionError('managed logging not authorized')
    if not re.search(rb'Debug level:\s+0\b',ast_cli('core show settings')):
        raise RuntimeError('global debug is not zero; refusing to change logging')
    if not logging_ready(managed=True):
        rows=logger_matches()
        if rows:
            # The right channel with no proof is a slow or failed probe, not a change.
            if expected_shape(rows): raise LoggerStatusUnavailable('dedicated logger proof unavailable')
            raise RuntimeError('unexpected logger configuration')
        add_logger()
    set_module_debug(1)
    if not logging_ready(managed=True): raise LoggerStatusUnavailable('dedicated logger not ready')

def reload_explains_loss(last_recovery):
    """True when Asterisk reports a reload after the last repair.

    A Net Bridge mode change runs `core reload`, which always drops this
    runtime-only channel, so quick mode changes are not repeated faults. Each
    reload can explain one loss: it must be recent and newer than the repair.
    Asterisk records the reload time a moment after closing the channel.
    """
    for attempt in range(3):
        age=re.search(rb'(?m)^Last reload:\s+(\d+)\s*$',ast_cli('core show uptime seconds'))
        # The age is whole seconds, rounded down; allow for that.
        if age and int(age.group(1))<=RELOAD_EVIDENCE_SECONDS and int(age.group(1))+1<=time.monotonic()-last_recovery:
            return True
        if attempt<2: time.sleep(1)
    return False

def recover_missing_logger(last_recovery):
    """One bounded repair of an absent channel; never overwrite a changed channel."""
    if not managed_logging_enabled(): raise PermissionError('managed logging authorization removed')
    if logger_matches(): raise RuntimeError('dedicated logger changed; refusing repair')
    if (last_recovery is not None and time.monotonic()-last_recovery<LOG_RECOVERY_COOLDOWN
        and not reload_explains_loss(last_recovery)):
        raise RuntimeError('repeated dedicated logger loss')
    if not re.search(rb'Debug level:\s+0\b',ast_cli('core show settings')):
        raise RuntimeError('global debug changed; refusing repair')
    if log_file('size')>=LOG_HARD_LIMIT:
        raise RuntimeError('dedicated log hard limit reached; refusing repair')
    transport.invalidate_feed()
    add_logger()
    set_module_debug(1)
    if not logging_ready(managed=True): raise LoggerStatusUnavailable('logger recovery verification failed')
    logging.warning('EchoLink dedicated logger restored; sessions spanning evidence gap are unverified')
    return time.monotonic(),int(time.time())

def reverify_logger_gap(last_recovery, stop, enabled):
    """Pause identity on an uncertain read; never mutate on ambiguous evidence.

    A bounded fresh proof of the existing channel can resume publication, but
    no session may span the gap. Only two recognized absent listings authorize
    the existing strictly checked recovery routine. Exhaustion fails closed.
    """
    transport.invalidate_feed()
    absent=0
    for attempt in range(3):
        if stop() or not enabled(): return None
        if not managed_logging_enabled(): raise PermissionError('managed logging authorization removed')
        try:
            rows=logger_matches()
            if rows:
                absent=0
                if not expected_shape(rows):
                    raise RuntimeError('dedicated logger changed; refusing repair')
                if logging_ready(managed=True):
                    debug=re.search(rb'Debug level:\s+(\d+)\b',ast_cli('core show settings'))
                    if debug is None:
                        raise LoggerStatusUnavailable('global debug status not verified')
                    if int(debug.group(1))!=0:
                        raise RuntimeError('global debug changed; refusing repair')
                    if stop() or not enabled(): return None
                    logging.warning('EchoLink logger proof recovered; sessions spanning evidence gap are unverified')
                    return last_recovery,int(time.time())
            else:
                absent+=1
        except (LoggerStatusUnavailable,OSError,transport.subprocess.SubprocessError):
            absent=0
        if absent>=2:
            if stop() or not enabled(): return None
            return recover_missing_logger(last_recovery)
        if attempt<2: time.sleep(1)
    raise LoggerStatusUnavailable('dedicated logger evidence unavailable')

def maintain_managed_logging():
    if not managed_logging_enabled(): raise PermissionError('managed logging authorization removed')
    try:
        ready=logging_ready(managed=True)
    except (OSError,transport.subprocess.SubprocessError):
        ready=False
    if not ready: raise MaintenanceProbeUnavailable('dedicated logger proof unavailable before maintenance')
    size=log_file('size')
    if size<LOG_SOFT_LIMIT: return
    channels=ast_cli('core show channels concise')
    if any(line.lower().startswith(b'echolink/') for line in channels.splitlines()):
        if size>=LOG_HARD_LIMIT: raise RuntimeError('dedicated log hard limit reached during active session')
        return
    # Invalidate before the logging gap: a reused transport number must not
    # borrow evidence from the previous generation.
    transport.invalidate_feed()
    ast_cli('logger remove channel '+LOG_NAME)
    if logger_matches(): raise RuntimeError('dedicated logger did not close')
    log_file('rotate')
    add_logger()
    return int(time.time())

def cleanup_managed_logging():
    if not managed_logging_enabled(): return
    if not re.search(rb'Debug level:\s+0\b',ast_cli('core show settings')):
        raise RuntimeError('global debug changed; administrator review required')
    if logger_matches():
        if not logging_ready(managed=True): raise RuntimeError('unexpected logger; administrator review required')
        ast_cli('logger remove channel '+LOG_NAME)
        if logger_matches(): raise RuntimeError('dedicated logger did not close')
    set_module_debug(0)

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

def await_managed_ready(stop, enabled=host_enabled, seconds=60):
    """Wait only for the existing containers, CLI and opted-in fresh ASTAPI."""
    deadline=time.monotonic()+seconds
    while not stop() and enabled():
        try:
            if transport.containers_ready() and transport.authority_enabled():
                snapshot=json.loads(transport._exec(transport.WEB,['/usr/bin/head','-c',str(transport.LIMIT+1),'/run/allscan-reimagined/astapi-641890.json'],transport.LIMIT))
                stamp=snapshot.get('updated')
                if (type(stamp) in (int,float) and 0<=time.time()-stamp<=5
                    and isinstance(snapshot.get('current',{}).get('641890'),dict)
                    and re.search(rb'Debug level:\s+[0-9]+\b',ast_cli('core show settings'))): return True
        except (OSError,ValueError,TypeError,AttributeError,transport.subprocess.SubprocessError): pass
        if time.monotonic()>=deadline: raise RuntimeError('existing opted-in EchoLink pair not ready')
        time.sleep(1)
    return False

def run(stop, enabled=host_enabled, managed=False, on_publish=None):
    previous={}
    count=0
    if stop() or not enabled(): return count
    if not transport.authority_enabled():
        if managed: raise RuntimeError('consumer authority not enabled')
        return count
    evidence_after=None
    if managed:
        # A process restart is an evidence gap even if the logger survived.
        transport.invalidate_feed()
        prepare_managed_logging()
        evidence_after=int(time.time())
    if not (logging_ready(managed=True) if managed else logging_ready()): raise RuntimeError('required EchoLink driver logging not enabled')
    next_check=time.monotonic()
    last_recovery=None
    while not stop() and enabled() and transport.authority_enabled():
        if managed:
            # Check before every publication, not merely the slower size check.
            if not managed_logging_enabled(): raise PermissionError('managed logging authorization removed')
            try:
                ready=logging_ready(managed=True)
            except (OSError,transport.subprocess.SubprocessError):
                ready=False
            if not ready:
                # An interrupted or unrecognized probe is not proof of loss.
                if stop(): break
                recovered=reverify_logger_gap(last_recovery,stop,enabled)
                if recovered is None: break
                last_recovery,evidence_after=recovered
                previous={}
                next_check=time.monotonic()
            if time.monotonic()>=next_check:
                try:
                    rotation_boundary=maintain_managed_logging()
                except MaintenanceProbeUnavailable:
                    if stop(): break
                    recovered=reverify_logger_gap(last_recovery,stop,enabled)
                    if recovered is None: break
                    last_recovery,evidence_after=recovered
                    previous={}
                    # Require the size check before resuming publication. A
                    # second ambiguous maintenance check fails closed.
                    try:
                        rotation_boundary=maintain_managed_logging()
                    except MaintenanceProbeUnavailable:
                        if stop(): break
                        raise
                if rotation_boundary is not None:
                    evidence_after=rotation_boundary
                    previous={}
                next_check=time.monotonic()+LOG_CHECK_SECONDS
        previous=transport.publish_once(previous,managed=True,evidence_after=evidence_after) if managed else transport.publish_once(previous)
        if on_publish: on_publish()
        count+=1
        time.sleep(1)
    if managed and not stop() and enabled() and not transport.authority_enabled():
        raise RuntimeError('consumer authority disappeared')
    return count

RESTART_DETECT_SECONDS=15
RESTART_GRACE_SECONDS=120
RESTART_LIMIT=3
RESTART_WINDOW_SECONDS=600
OUTAGE_LIMIT_SECONDS=900
OUTAGE_MAX_PAUSE=30

def transient(error):
    """A probe or publish that could not be completed, as on a busy host.

    Nothing was found to be wrong, so it is safe to publish nothing and try
    again. Permission and trust failures are never transient.
    """
    return (isinstance(error,(LoggerStatusUnavailable,OSError,transport.subprocess.SubprocessError))
            and not isinstance(error,PermissionError))

def pause(seconds, stop, enabled):
    deadline=time.monotonic()+seconds
    while not stop() and enabled() and time.monotonic()<deadline: time.sleep(1)

def asterisk_generation():
    """(identity, running) of the fixed Asterisk container, or None if unreadable."""
    try:
        result=transport.subprocess.run(['/usr/bin/docker','inspect','--format','{{.Id}} {{.State.StartedAt}} {{.State.Running}}',transport.ASL],
                                        capture_output=True,text=True,check=False,timeout=3)
    except (OSError,transport.subprocess.SubprocessError): return None
    fields=result.stdout.split()
    if result.returncode!=0 or len(fields)!=3: return None
    return (fields[0],fields[1]),fields[2]=='true'

def restart_observed(before, stop, enabled):
    """Positive proof only: Asterisk's container stopped or was started again.

    A stopping container still reports its old start for a few seconds, so
    watch briefly. An unreadable state is never treated as a restart.
    """
    if before is None: return False
    deadline=time.monotonic()+RESTART_DETECT_SECONDS
    while not stop() and enabled():
        now=asterisk_generation()
        if now is not None and (now[0]!=before or not now[1]): return True
        if time.monotonic()>=deadline: break
        time.sleep(1)
    return False

def run_managed(stop, enabled=host_enabled):
    """Run the managed producer through Asterisk restarts and unreadable probes.

    Publication is paused while waiting and the new run starts a new evidence
    boundary. Every other fault, a container that is not ready within the grace
    period, repeated restarts, or an outage with no publication for
    OUTAGE_LIMIT_SECONDS still fail closed in main().
    """
    restarts=[]
    outage=None
    published=[None]
    delay=1
    while True:
        generation=None
        try:
            if not await_managed_ready(stop,enabled,RESTART_GRACE_SECONDS if restarts or outage is not None else 60): return
            generation=asterisk_generation()
            run(stop,enabled,managed=True,on_publish=lambda:published.__setitem__(0,time.monotonic()))
        except Exception as error:
            try: transport.invalidate_feed()
            except Exception: logging.warning('EchoLink cached feed could not be invalidated yet')
            restarts=[t for t in restarts if time.monotonic()-t<RESTART_WINDOW_SECONDS]
            retry=managed_logging_enabled()
            if retry and len(restarts)<RESTART_LIMIT and restart_observed(generation and generation[0],stop,enabled):
                restarts.append(time.monotonic())
                logging.warning('Asterisk container restarted; EchoLink identity paused until it is ready again')
                continue
            now=time.monotonic()
            if outage is None or (published[0] is not None and published[0]>outage): outage,delay=now,1
            if retry and transient(error) and now-outage<OUTAGE_LIMIT_SECONDS:
                logging.warning('EchoLink evidence unavailable (%s); identity paused, retrying in %ss',type(error).__name__,delay)
                pause(delay,stop,enabled)
                delay=min(delay*2,OUTAGE_MAX_PAUSE)
                if not stop() and enabled(): continue
            try: cleanup_managed_logging()
            except Exception: logging.exception('CRITICAL: EchoLink managed logging could not be cleaned up')
            if stop() or not enabled(): return
            raise
        try: transport.invalidate_feed()
        finally: cleanup_managed_logging()
        return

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

def read_private_configuration(path, owner=0, limit=4096):
    """Read a bounded operator-provisioned, root-private regular file."""
    parent=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        directory=os.fstat(parent)
        if directory.st_uid!=owner or directory.st_mode&0o022:
            raise PermissionError('untrusted configuration directory')
        fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
        with os.fdopen(fd,'rb') as handle:
            meta=os.fstat(handle.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=owner or meta.st_nlink!=1 or stat.S_IMODE(meta.st_mode)!=0o600:
                raise PermissionError('untrusted private configuration')
            data=handle.read(limit+1)
        if len(data)>limit: raise ValueError('oversized private configuration')
        return data
    finally:
        os.close(parent)

def read_alert_recipient(path=ALERT_RECIPIENT, owner=0):
    address=read_private_configuration(path,owner,254).decode('ascii').removesuffix('\n')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+%-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,185}[A-Za-z0-9])?\.[A-Za-z]{2,24}',address):
        raise ValueError('invalid alert recipient')
    return address

def read_legacy_inventory(path=LEGACY_INVENTORY, owner=0):
    """An explicit node-scoped inventory, including an explicitly reviewed empty list."""
    data=json.loads(read_private_configuration(path,owner))
    if not isinstance(data,dict) or set(data)!={'node','reviewed','hostLegacyUnits'} or data['node']!='641890' or data['reviewed'] is not True:
        raise ValueError('legacy inventory not reviewed for node 641890')
    units=data['hostLegacyUnits']
    if not isinstance(units,list) or len(units)>8 or any(not isinstance(unit,str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}\.service',unit) or 'echolink' not in unit.lower() or unit==SERVICE_UNIT for unit in units) or len(set(units))!=len(units):
        raise ValueError('invalid legacy unit inventory')
    return units

def legacy_unit_state(unit, runner=transport.subprocess.run):
    result=runner(['/usr/bin/systemctl','show',unit,'--property=Id,LoadState,ActiveState,UnitFileState','--no-pager'],
                  capture_output=True,text=True,check=True,timeout=5)
    fields=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
    if fields.get('Id')!=unit:
        raise RuntimeError('legacy service alias or unresolved identity')
    return fields

def retire_reviewed_legacy_units(runner=transport.subprocess.run):
    """Explicit inactive-only handoff; no new tracker activation or legacy restoration."""
    if os.geteuid()!=0: raise PermissionError('administrator authentication required')
    units=read_legacy_inventory()
    # Resolve all canonical units before changing any. No aliases or unknown
    # unit identities may be used as targets.
    states={unit:legacy_unit_state(unit,runner) for unit in units}
    for unit,state in states.items():
        if state.get('LoadState') not in ('loaded','masked'):
            raise RuntimeError('legacy unit load state not verified')
    for unit,state in states.items():
        if state.get('LoadState')=='masked' and state.get('ActiveState')=='inactive' and state.get('UnitFileState')=='masked':
            continue
        runner(['/usr/bin/systemctl','disable','--now',unit],check=True,timeout=20)
        runner(['/usr/bin/systemctl','mask',unit],check=True,timeout=10)
        state=legacy_unit_state(unit,runner)
        if state.get('LoadState')!='masked' or state.get('ActiveState')!='inactive' or state.get('UnitFileState')!='masked':
            raise RuntimeError('legacy EchoLink retirement not verified')

def verify_legacy_handoff():
    """Fail closed at startup unless every reviewed host legacy unit is masked."""
    for unit in read_legacy_inventory():
        state=legacy_unit_state(unit)
        if state.get('LoadState')!='masked' or state.get('ActiveState')!='inactive' or state.get('UnitFileState')!='masked':
            raise RuntimeError('legacy EchoLink unit not permanently masked and inactive')

def notify_failed_service(result=None, recipient=None, smtp_factory=smtplib.SMTP):
    """Submit a bounded, sanitized notification to the locally managed mail relay."""
    result=os.environ.get('SERVICE_RESULT') if result is None else result
    if result in (None,'success'): return False
    result=result if result in FAILURE_RESULTS else 'unknown'
    try:
        address=(recipient or read_alert_recipient)()
        msg=EmailMessage()
        msg['From']='ASR EchoLink <asr-echolink@localhost>'
        msg['To']=address
        msg['Subject']='ASR 641890: EchoLink authority failure'
        msg.set_content('EchoLink session authority failed ('+result+'). Administrator review required. Inspect the host journal and verify the tracker is disarmed before reactivation. Do not restore legacy tracking automatically.')
        with smtp_factory('127.0.0.1',25,timeout=3) as relay:
            if relay.send_message(msg):
                raise RuntimeError('notification recipient rejected')
        logging.info('EchoLink failure notification accepted by local mail relay')
        return True
    except Exception as error:
        # Never leak the configured address, relay response or credentials.
        logging.critical('EchoLink remote notification unavailable: %s',type(error).__name__)
        return False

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
            try: transport.invalidate_feed()
            finally: cleanup_managed_logging()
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
            verify_legacy_handoff()
            if os.path.lexists(MANAGED_LOGGING) and not managed_logging_enabled():
                raise PermissionError('invalid managed logging opt-in marker')
            if managed_logging_enabled():
                run_managed(lambda:stopped)
            elif await_existing_pair(lambda:stopped):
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
    elif sys.argv[1:]==['--notify-failed-service']:
        notify_failed_service()
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit('invalid service arguments')
