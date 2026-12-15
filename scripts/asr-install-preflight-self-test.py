#!/usr/bin/env python3
import tempfile
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import importlib.util

spec = importlib.util.spec_from_file_location('preflight', Path(__file__).with_name('asr-install-preflight.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with tempfile.TemporaryDirectory() as root:
    p = Path(root)
    (p / 'file').write_bytes(b'abc')
    (p / 'link').symlink_to(p / 'file')
    assert module.payload_bytes(p) == 3
    (p / 'nested').mkdir()
    (p / 'nested' / 'loop').symlink_to(p, target_is_directory=True)
    assert module.payload_bytes(p) == 3
    stats = SimpleNamespace(f_bavail=100, f_frsize=1024, f_favail=2, f_files=100)
    with patch.object(module.os, 'statvfs', return_value=stats):
        available, inodes, problems = module.check(p / 'future', 200000, 5)
        assert available == 102400 and inodes == 2
        assert len(problems) == 2
        assert module.check(p, 1000, 1)[2] == []
# Doug's ASL3 node had a small noexec tmpfs and then an executable bind mount
# stacked over it. Only the effective/topmost mount controls execution.
mounts = ('36 22 0:31 / / rw,relatime - ext4 /dev/vda1 rw\n'
          '41 36 0:50 / /tmp rw,nosuid,nodev,noexec,size=131072k - tmpfs tmpfs rw\n')
assert 'noexec' in module.temporary_mount_problems('/tmp', mounts)[0]
assert module.temporary_mount_problems('/var/tmp', mounts) == []
assert module.temporary_mount_problems('/tmp', mounts.replace('noexec,', '')) == []
stacked = ('36 22 0:31 / / rw,relatime - ext4 /dev/vda1 rw\n'
           '41 36 0:50 / /var/tmp rw,nosuid,nodev,noexec - tmpfs tmpfs rw\n'
           '52 36 8:2 /opt/asr-temp /var/tmp rw,relatime - ext4 /dev/sda2 rw\n')
assert module.temporary_mount_problems('/var/tmp', stacked) == []
# Mountinfo line ordering must not make the obscured noexec mount win.
assert module.temporary_mount_problems('/var/tmp', '\n'.join(reversed(stacked.splitlines()))) == []
top_noexec = stacked.replace(
    '52 36 8:2 /opt/asr-temp /var/tmp rw,relatime',
    '52 36 8:2 /opt/asr-temp /var/tmp rw,relatime,noexec')
assert 'noexec' in module.temporary_mount_problems('/var/tmp', top_noexec)[0]
assert module.decode_mountinfo_path(r'/opt/asr\040temp') == '/opt/asr temp'
good = SimpleNamespace(returncode=0, stdout='', stderr='')
bad = SimpleNamespace(returncode=0, stdout='unpacked package', stderr='')
with patch.object(module.Path, 'is_file', return_value=True):
    assert module.package_health(lambda *a, **kw: good) == []
    assert len(module.package_health(lambda *a, **kw: bad)) == 1
    assert len(module.package_health(lambda *a, **kw: SimpleNamespace(returncode=1, stdout='', stderr=''))) == 1
    def timeout(*a, **kw):
        raise module.subprocess.TimeoutExpired('dpkg', 15)
    assert len(module.package_health(timeout)) == 1
with patch.object(module.Path, 'is_file', return_value=False):
    assert len(module.package_health(lambda *a, **kw: good)) == 1
# Explicit ASR staging wins, standard TMPDIR is honored when ASR_STAGE_DIR is
# absent, and /var/tmp remains the safe default.
with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
    assert module.staging_directory({'ASR_STAGE_DIR': first, 'TMPDIR': second}) == str(Path(first).resolve())
    assert module.staging_directory({'TMPDIR': second}) == str(Path(second).resolve())
    assert module.staging_directory({}) == str(Path('/var/tmp').resolve())
    try:
        module.staging_directory({'TMPDIR': 'relative'})
    except ValueError:
        pass
    else:
        raise AssertionError('relative temporary directory accepted')
# Multiple destination directories on one filesystem must reserve their
# combined budget, not independently claim the same free bytes.
with tempfile.TemporaryDirectory() as root:
    p = Path(root)
    stats = SimpleNamespace(f_bavail=500, f_frsize=1024 * 1024, f_favail=10000, f_files=100000)
    with patch.object(module.os, 'statvfs', return_value=stats):
        assert module.check(p, 256 * module.MIB, 1024)[2] == []
        assert module.check(p, (256 + 128 + 128) * module.MIB, 3072)[2]
# Confirm the preflight refuses non-Debian systems before installer mutations.
assert module.supported_os('ID=debian\n')
assert module.supported_os('ID=raspbian\nID_LIKE="debian"\n')
assert module.supported_os('ID=ubuntu\n')
assert not module.supported_os('ID=fedora\nID_LIKE="rhel"\n')
assert not module.supported_os('ID=unknown\n')
# Execute the real read-only preflight entry point against a temporary payload,
# injecting a disk-full error and then a healthy host. No host paths are written.
# Python 3.11 (Debian 12, ASL3) implements Path.lstat through Path.stat, so the
# faked stat below would make absent ASRPlus installs look present. Keep lstat
# real, as it is on Python 3.12+.
real_lstat = lambda self: module.os.lstat(self)
with tempfile.TemporaryDirectory() as root:
    from contextlib import redirect_stdout, redirect_stderr
    from io import StringIO
    p = Path(root)
    (p / 'web').mkdir()
    (p / 'web' / 'index.html').write_text('test')
    argv = ['asr-install-preflight.py', '--payload', str(p)]
    fake_stat = SimpleNamespace(st_dev=1, st_size=4, st_mode=0o040755)
    with patch.dict(module.os.environ, {'ASR_STAGE_DIR': str(p)}), patch.object(module.sys, 'argv', argv), \
         patch.object(module.Path, 'stat', return_value=fake_stat), \
         patch.object(module.Path, 'lstat', real_lstat), \
         patch.object(module, 'package_health', return_value=[]), \
         patch.object(module, 'supported_os', return_value=True), \
         patch.object(module, 'temporary_mount_problems', return_value=[]), \
         patch.object(module, 'check', return_value=(1, 0, ['simulated disk full'])):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as err:
            assert module.main() == 1
            assert 'simulated disk full' in err.getvalue()
    # Doug's workaround used TMPDIR without ASR_STAGE_DIR. It must select the
    # alternate filesystem and entirely remove /var/tmp from the space budget.
    with patch.dict(module.os.environ, {'TMPDIR': str(p)}, clear=True), patch.object(module.sys, 'argv', argv), \
         patch.object(module.Path, 'stat', return_value=fake_stat), \
         patch.object(module.Path, 'lstat', real_lstat), \
         patch.object(module, 'package_health', return_value=[]), \
         patch.object(module, 'supported_os', return_value=True), \
         patch.object(module, 'temporary_mount_problems', return_value=[]), \
         patch.object(module, 'check', return_value=(1024 * module.MIB, 10000, [])):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
            assert module.main() == 0
        assert str(p) in out.getvalue()
        assert '/var/tmp' not in out.getvalue()
# Multiple destination directories on one filesystem must reserve their
# combined budget, not independently claim the same free bytes.
with tempfile.TemporaryDirectory() as root:
    p = Path(root)
    stats = SimpleNamespace(f_bavail=500, f_frsize=1024 * 1024, f_favail=10000, f_files=100000)
    with patch.object(module.os, 'statvfs', return_value=stats):
        assert module.check(p, 256 * module.MIB, 1024)[2] == []
        assert module.check(p, (256 + 128 + 128) * module.MIB, 3072)[2]
# Bootstrap and installer must propagate the same alternate staging directory
# into preflight and the official AllScan installer.
root = Path(__file__).resolve().parent.parent
# Release archives place scripts under payload/scripts, while bootstrap and
# install.sh remain at the archive root. Support both source and staged tests.
if not (root / 'bootstrap.sh').is_file():
    root = root.parent
bootstrap = (root / 'bootstrap.sh').read_text()
installer = (root / 'install.sh').read_text()
assert 'Installation resource preflight failed; free disk space/inodes and retry' not in installer
assert 'Installation preflight failed; correct the reported errors and retry' in installer
selection = '${ASR_STAGE_DIR:-${TMPDIR:-/var/tmp}}'
assert selection in bootstrap and selection in installer
assert 'export ASR_STAGE_DIR TMPDIR' in bootstrap
assert installer.index('export ASR_STAGE_DIR TMPDIR') < installer.index('asr-install-preflight.py')
assert '${ASR_STAGE_DIR:-/var/tmp}/allscan-official-installer' in installer
print('ASR installer resource preflight self-test: PASS')

# Reviewed projection compatibility is read-only, preserves exact runtime
# guard, and refuses an unrecognized or stale guard before API replacement.
import hashlib
with tempfile.TemporaryDirectory() as directory:
    p = Path(directory)
    native = p / 'api.php'
    projection = p / 'projection.php'
    native.write_bytes(b'<?php // reviewed native')
    digest = hashlib.sha256(native.read_bytes()).hexdigest()
    orig_lstat = Path.lstat
    # Simulate root-owned fixture files; the temporary /tmp ancestor is not
    # a production trust boundary and is mocked only for this fixture.
    def root_stat(path, *args, **kwargs):
        st = orig_lstat(path, *args, **kwargs)
        return SimpleNamespace(st_mode=st.st_mode & ~0o022 if path in p.parents else st.st_mode,
                               st_uid=0, st_size=st.st_size, st_dev=st.st_dev, st_ino=st.st_ino)
    def guard(deny, spacing):
        return f"<?php\nif (!hash_equals('{digest}', (string) @hash_file('sha256',{spacing}'/var/www/html/asr/asr-api.php'))) {deny}(503);\n"
    with patch.object(Path, 'lstat', root_stat):
        assert module.isolated_native_api_problems(native, [(projection, 'personalPasskeyDeny')]) == []
        for deny,spacing in [('personalPasskeyDeny',' '),('netoholicsPasskeyDeny','')]:
            projection.write_text(guard(deny,spacing))
            projection.chmod(0o644)
            assert module.isolated_native_api_problems(native, [(projection,deny)]) == []
            native.write_bytes(b'changed')
            assert module.isolated_native_api_problems(native, [(projection,deny)])
            native.write_bytes(b'<?php // reviewed native')
            projection.write_text(guard(deny,spacing)*2)
            assert module.isolated_native_api_problems(native, [(projection,deny)])
            projection.write_text(guard(deny,spacing))
            projection.chmod(0o666)
            assert module.isolated_native_api_problems(native, [(projection,deny)])
        projection.unlink()
        projection.symlink_to(native)
        assert module.isolated_native_api_problems(native, [(projection,'personalPasskeyDeny')])
print('ASRPlus isolated native API compatibility preflight: PASS')

# Durable review registry: both exact old/new projections must be present;
# exercise update, restart-style reconciliation, rollback, drift and partial
# write failure without privileged operations or production paths.
import json
import os
with tempfile.TemporaryDirectory() as directory:
    p=Path(directory)
    native=p/'api.php'
    old=b'<?php // old reviewed API\n'
    new=b'<?php // new reviewed API\n'
    native.write_bytes(old)
    h_old,h_new=map(module.sha256,(old,new))
    registry=p/'registry'
    registry.mkdir(mode=0o700)
    pairs=[]
    artifacts={}
    for deny,variant in module.VARIANTS.items():
        live=p/variant
        live.mkdir(mode=0o700)
        projection=live/'native-api.php'
        folder=registry/variant
        folder.mkdir(mode=0o700)
        entries={}
        for digest in (h_old,h_new):
            content=(f"<?php\nif (!hash_equals('{digest}', (string) @hash_file('sha256', '/var/www/html/asr/asr-api.php'))) {deny}(503);\n").encode()
            artifact=folder/('projection-'+digest+'.php')
            artifact.write_bytes(content)
            artifact.chmod(0o600)
            entries[digest]=module.sha256(content)
            artifacts[(projection,digest)]=content
        (folder/'manifest.json').write_text(json.dumps({'schema':1,'projections':entries}))
        (folder/'manifest.json').chmod(0o600)
        projection.write_bytes(artifacts[(projection,h_old)])
        projection.chmod(0o644)
        pairs.append((projection,deny))
    orig_lstat=Path.lstat
    def root_stat(path,*args,**kwargs):
        s=orig_lstat(path,*args,**kwargs)
        return SimpleNamespace(st_mode=s.st_mode & ~0o022 if path in p.parents else s.st_mode,
            st_uid=0,st_gid=s.st_gid,st_size=s.st_size,st_dev=s.st_dev,st_ino=s.st_ino)
    candidate=p/'target.php'
    candidate.write_bytes(new)
    def contents(digest):
        return all(path.read_bytes()==artifacts[(path,digest)] for path,_ in pairs)
    def rejects(action):
        try: action()
        except (ValueError,OSError): return
        raise AssertionError('unsafe projection accepted')
    with patch.object(Path,'lstat',root_stat),patch.object(module.os,'geteuid',return_value=0),patch.object(module.os,'chown'):
        assert module.isolated_native_api_problems(candidate,pairs,registry)==[]
        assert contents(h_old)
        native.write_bytes(new)
        assert module.isolated_native_api_problems(native,pairs,registry,require_live=True)
        assert module.reconcile_projections(native,pairs,registry)==2
        assert contents(h_new)
        assert module.isolated_native_api_problems(native,pairs,registry,require_live=True)==[]
        assert module.reconcile_projections(native,pairs,registry)==0
        # A guard matching the native hash is not enough once a review
        # registry is enrolled: altered executable projection bytes must fail.
        first=pairs[0][0]
        first.write_bytes(artifacts[(first,h_new)]+b'// same-guard drift')
        assert module.isolated_native_api_problems(native,pairs,registry,require_live=True)
        rejects(lambda:module.reconcile_projections(native,pairs,registry))
        assert first.read_bytes().endswith(b'// same-guard drift')
        first.write_bytes(artifacts[(first,h_new)])
        folder=registry/module.VARIANTS[pairs[0][1]]
        manifest=folder/'manifest.json'
        original_manifest=manifest.read_bytes()
        manifest.write_text('{}')
        assert module.isolated_native_api_problems(native,pairs,registry,require_live=True)
        manifest.write_bytes(original_manifest)
        assert module.isolated_native_api_problems(native,pairs,registry,require_live=True)==[]
        native.write_bytes(old)
        assert module.reconcile_projections(native,pairs,registry)==2 and contents(h_old)
        native.write_bytes(new)
        # Simulate process death after the first of two independently atomic writes.
        first=pairs[0][0]
        first.write_bytes(artifacts[(first,h_new)])
        assert module.reconcile_projections(native,pairs,registry)==1 and contents(h_new)
        native.write_bytes(old)
        atomic=module.atomic_projection
        second=pairs[1][0]
        def fail_second(path,data):
            if path==second and data==artifacts[(second,h_old)]:
                raise OSError('simulated replace failure')
            return atomic(path,data)
        with patch.object(module,'atomic_projection',side_effect=fail_second):
            rejects(lambda:module.reconcile_projections(native,pairs,registry))
        assert contents(h_new)
        assert module.reconcile_projections(native,pairs,registry)==2
        # Registry is a review record, not an automatic hash-learning scheme.
        native.write_bytes(b'<?php // unreviewed')
        rejects(lambda:module.reconcile_projections(native,pairs,registry))
        assert contents(h_old)
        native.write_bytes(new)
        first.write_bytes(artifacts[(first,h_old)]+b'// drift')
        rejects(lambda:module.reconcile_projections(native,pairs,registry))
        assert first.read_bytes().endswith(b'// drift')
        first.write_bytes(artifacts[(first,h_old)])
        folder=registry/module.VARIANTS[pairs[0][1]]
        (folder/('projection-'+h_new+'.php')).write_bytes(b'<?php // tampered')
        rejects(lambda:module.reconcile_projections(native,pairs,registry))
        assert contents(h_old)
# The installer rollback must use the verified new payload when an older
# reapply manager cannot reconcile the isolated projection itself.
rollback_body = installer[installer.index('rollback_on_error()'):installer.index("trap 'rollback_on_error")]
assert 'scripts/asr-install-preflight.py" --isolated-api-reconcile' in rollback_body
assert rollback_body.index('bash "$CURRENT_LINK_PREVIOUS/scripts/asr-reapply.sh"') < rollback_body.index('scripts/asr-install-preflight.py" --isolated-api-reconcile')
print('ASRPlus reviewed projection update, interruption, rollback and drift fixtures: PASS')
