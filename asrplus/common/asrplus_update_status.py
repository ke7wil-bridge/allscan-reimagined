"""Read-only ASR updater telemetry. No network fetch, shell or actuation.

The native ASR release check owns publication selection and package identity.
A narrow root exporter lets an unprivileged member agent read only this
projection, never the release cache, credentials, or privileged files.
"""
import json
import hashlib
import os
import re
import stat
import tempfile
import time
from datetime import datetime
from pathlib import Path

MASTER = Path('/opt/allscan-reimagined/current/server/asr-api.php')
LIVE = Path('/var/www/html/asr/asr-api.php')
RELEASE = Path('/run/allscan-reimagined/release-check/release-status.json')
EXPORT = Path('/run/asrplus-update-status.json')
VERSION = re.compile(r'[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}(?:-(?:alpha|beta|rc)\.[0-9]{1,8}(?:\.[0-9]{1,8}){0,7})?')
SHA = re.compile(r'[a-f0-9]{64}')
OBSERVED_MAX_AGE = 150
CHECK_MAX_AGE = 259200
FIELDS = {'state','installedVersion','availableVersion','sha256','checkedEpoch','observedEpoch','updaterCapability'}
CAPABILITY_MANIFEST = Path('/etc/asrplus/reviewed-update-capabilities.json')
UPDATER = Path('/usr/local/sbin/allscan-reimagined-updater')
MASTER_UPDATER = Path('/opt/allscan-reimagined/current/scripts/asr-updater.py')
UNIT = Path('/etc/systemd/system/allscan-reimagined-update@.service')


def version_key(value):
    if not isinstance(value,str) or len(value)>80 or not VERSION.fullmatch(value):
        raise ValueError('invalid version')
    core,_,suffix = value.partition('-')
    a,b,c = map(int,core.split('.'))
    if not suffix: return (a,b,c,1,0,())
    channel,sequence = suffix.split('.',1)
    return (a,b,c,0,{'alpha':1,'beta':2,'rc':3}[channel],tuple(map(int,sequence.split('.'))))


def trusted_read(path, limit, *, uid=0, prefix=False):
    # Open the exact file, refuse symlinks and writable/untrusted content.
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as source:
        info=os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_mode&0o022:
            raise ValueError('untrusted status source')
        if not prefix and info.st_size>limit: raise ValueError('oversized status source')
        data=source.read(limit if prefix else limit+1)
        if len(data)>limit: raise ValueError('oversized status source')
        return data.decode('utf-8')


def updater_capability(installed, *, manifest=CAPABILITY_MANIFEST, helper=UPDATER,
                       master=MASTER_UPDATER, unit=UNIT, uid=0):
    """Match installed updater entry points against independently reviewed hashes.

    A version number or a source-code marker is not a capability attestation.
    This is advisory evidence only: execution must recheck locally under lock.
    A future release needs its own explicit reviewed manifest entry.
    """
    try:
        version_key(installed)
        data=json.loads(trusted_read(manifest,16384,uid=uid))
        if data.get('schema') != 1 or not isinstance(data.get('releases'),list):return 'unverified'
        matches=[r for r in data['releases'] if isinstance(r,dict) and r.get('version')==installed]
        if len(matches)!=1:return 'unverified'
        row=matches[0]
        if set(row)!={'version','updaterSha256','unitSha256','packageSha256','protocol'} or row['protocol']!='pinned-offer-v1' or any(not isinstance(row[k],str) or not SHA.fullmatch(row[k]) for k in ('updaterSha256','unitSha256','packageSha256')):return 'unverified'
        def digest(path,limit):return hashlib.sha256(trusted_read(path,limit,uid=uid).encode('utf-8')).hexdigest()
        if digest(helper,262144)!=row['updaterSha256'] or digest(master,262144)!=row['updaterSha256'] or digest(unit,16384)!=row['unitSha256']:return 'unverified'
        return 'pinned-offer-v1'
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return 'unverified'


def unknown(now, installed=''):
    return dict(state='unknown',installedVersion=installed,availableVersion='',sha256='',checkedEpoch=0,observedEpoch=now,updaterCapability='unverified')


def from_release(installed, data, now):
    base=unknown(now,installed)
    try:
        version_key(installed)
        if not isinstance(data,dict) or data.get('ok') is not True or data.get('installedVersion')!=installed:
            return base
        checked=datetime.fromisoformat(data['checkedAt'].replace('Z','+00:00'))
        if checked.tzinfo is None: return base
        epoch=int(checked.timestamp())
        if not 0<=now-epoch<=CHECK_MAX_AGE: return base
        target=data['availableVersion']; newer=version_key(target)>version_key(installed)
        if data.get('updateAvailable') is not newer or data.get('status')!=('update_available' if newer else 'up_to_date'):
            return base
        package=data['package']; digest=package['sha256']; name=f'allscan-reimagined-{target}.tar.gz'
        allowed={f'https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/{tag}/{name}' for tag in (target,'v'+target)}
        if not isinstance(digest,str) or not SHA.fullmatch(digest) or package.get('name')!=name or package.get('url') not in allowed:
            return base
        return dict(state='available' if newer else 'current',installedVersion=installed,availableVersion=target,sha256=digest,checkedEpoch=epoch,observedEpoch=now,updaterCapability='unverified')
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return base


def local_status(now, master=MASTER, live=LIVE, release=RELEASE, *, uid=0):
    try:
        def installed(path):
            match=re.search(r"^const ASR_VERSION = '([^']+)';",trusted_read(path,4096,uid=uid,prefix=True),re.M)
            if not match: raise ValueError('missing ASR version')
            version_key(match[1]);return match[1]
        current=installed(master)
        if installed(live)!=current: return unknown(now)
    except (OSError,ValueError,UnicodeError):
        return unknown(now)
    try: row=from_release(current,json.loads(trusted_read(release,524288,uid=uid)),now)
    except (OSError,ValueError,UnicodeError): row=unknown(now,current)
    row['updaterCapability']=updater_capability(current,uid=uid)
    return row


def sanitize(row, now):
    # Only the bounded schema crosses the peer transport. Recompute state and
    # never use a stale snapshot or a peer's asserted availability blindly.
    base=unknown(now)
    try:
        if not isinstance(row,dict) or set(row) not in (FIELDS,FIELDS-{'updaterCapability'}): return base
        observed=row['observedEpoch']
        if type(observed) is not int or not 0<=now-observed<=OBSERVED_MAX_AGE: return base
        installed=row['installedVersion'];version_key(installed)
        base=unknown(observed,installed)
        if row['state']=='unknown': return base
        checked=row['checkedEpoch'];target=row['availableVersion'];digest=row['sha256']
        if (type(checked) is not int or not 0<=now-checked<=CHECK_MAX_AGE or checked>observed
                or not isinstance(digest,str) or not SHA.fullmatch(digest)): return base
        expected='available' if version_key(target)>version_key(installed) else 'current'
        if row['state']!=expected: return base
        return dict(row,updaterCapability='pinned-offer-v1' if row.get('updaterCapability')=='pinned-offer-v1' else 'unverified')
    except (ValueError,TypeError,KeyError,OverflowError): return base


def read_export(now, path=EXPORT, *, uid=0):
    try: return sanitize(json.loads(trusted_read(path,2048,uid=uid)),now)
    except (OSError,ValueError,UnicodeError): return unknown(now)


def export_status(path=EXPORT):
    if os.geteuid()!=0: raise ValueError('root required for exporter')
    data=local_status(int(time.time()))
    fd,name=tempfile.mkstemp(prefix='.asrplus-update-',dir=path.parent)
    try:
        with os.fdopen(fd,'w') as out:
            json.dump(data,out,separators=(',',':'));out.flush();os.fsync(out.fileno())
        os.chmod(name,0o640);os.replace(name,path)  # root-local readers only (fleet guard)
    finally:
        if os.path.exists(name):os.unlink(name)


if __name__=='__main__': export_status()
