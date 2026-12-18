#!/usr/bin/env python3
"""Regression guard for issue #154: atomic Settings writes after backup restore."""
from pathlib import Path
import re
import tempfile
import os
import subprocess

root = Path(__file__).resolve().parents[1]
installer = (root / 'install.sh').read_text()
reapply = (root / 'scripts/asr-reapply.sh').read_text()
configure = (root / 'scripts/asr-configure.sh').read_text()
controller = (root / 'compat/allscan-v1.06/asr-settings/settings-controller.php').read_text()

assert installer.index('WEB_GROUP="www-data"') < installer.index('CHANGES_STARTED=1'), 'web group must be initialized before rollback is armed'
assert installer.index('WEB_GROUP="www-data"') < installer.index('CHANGES_STARTED=1'), 'rollback must not be armed before web group is resolved'
restore = installer.split('restore_shared_backup() {', 1)[1].split('\n}\n', 1)[0]
assert re.search(r'install -d -o root -g "\$WEB_GROUP" -m 775 /etc/allscan-reimagined', restore), 'restore must preserve web-group directory writes'
for name, script in [('reapply', reapply), ('configure', configure)]:
    assert 'chown "root:$WEB_GROUP" "$CONFIG_DIR"' in script, name
    assert 'chmod 775 "$CONFIG_DIR"' in script, name
assert "ASR_SETTINGS_FILE . '.tmp.' . getmypid()" in controller
assert 'rename($tmp, ASR_SETTINGS_FILE)' in controller
with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    config = directory / 'config.json'
    config.write_text('{"headerText":"old"}\n')
    staged = directory / 'config.json.tmp.test'
    staged.write_text('{"headerText":"new"}\n')
    staged.replace(config)
    assert '"new"' in config.read_text()
# Exercise the actual directory-write behavior with a different uid/gid when root
# is available; static checks above run in unprivileged CI as well.
if os.geteuid() == 0:
    with tempfile.TemporaryDirectory() as tmp:
        os.chmod(tmp, 0o755)
        directory = Path(tmp) / 'etc'
        directory.mkdir(mode=0o775)
        os.chown(directory, 0, 33)
        os.chmod(directory, 0o775)
        def attempt():
            return subprocess.run(['setpriv', '--reuid=33', '--regid=33', '--clear-groups',
                'sh', '-c', 'printf test > "$1/config.json.tmp.test"', '_', str(directory)],
                capture_output=True).returncode
        assert attempt() == 0, 'web group must be able to write temp settings file'
        (directory / 'config.json.tmp.test').unlink()
        os.chmod(directory, 0o755)
        assert attempt() != 0, 'test must detect missing web-group write permission'
# Root maintenance must not follow links planted in the web-writable
# /etc/allscan, /etc/allscan-reimagined or /run/allscan-reimagined trees.
layered = (root / 'docker/layered-reapply.sh').read_text()
assert 'chown "$WEB_GROUP:$WEB_GROUP" /etc/allscan/allscan.db' not in reapply
assert 'chown "root:$WEB_GROUP" /etc/allscan/asdb.txt' not in reapply
assert 'secure_regular_file_metadata "$WEB_GROUP:$WEB_GROUP" 660 /etc/allscan/allscan.db' in reapply
assert 'secure_regular_file_metadata "root:$WEB_GROUP" 664 /etc/allscan/asdb.txt' in reapply
assert '> "$marker"\n' not in reapply and 'mv -Tf "$marker_tmp" "$marker"' in reapply
assert 'secure_regular_file_metadata "root:$WEB_GROUP" 664 "$user_content_file"' in reapply
assert 'secure_regular_file_metadata "root:$WEB_GROUP" 664 "$runtime_target"' in reapply
assert 'chown root:root "$file"' not in reapply and 'chown -h root:root "$file"' in reapply
assert 'chmod 664 "$CONFIG_FILE"' not in layered and 'chmod 640 "$CONFIG_DIR/secrets.json"' not in layered
assert 'secure_regular_file_metadata "root:$WEB_GROUP" 664 "$CONFIG_FILE"' in layered
assert 'secure_regular_file_metadata "root:$WEB_GROUP" 640 "$CONFIG_DIR/secrets.json"' in layered
assert 'mv -Tf "$tmp_marker" /run/allscan-reimagined/docker-reapply.json' in layered
import grp
import pwd
owner = f'{pwd.getpwuid(os.getuid()).pw_name}:{grp.getgrgid(os.getgid()).gr_name}'
for shell, source in (('bash', reapply), ('sh', layered)):
    start = source.index('secure_regular_file_metadata() {')
    helper = source[start:source.index('\nPY\n}\n', start) + len('\nPY\n}\n')]
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        private = directory / 'private'
        private.write_text('private\n')
        private.chmod(0o600)
        regular = directory / 'allscan.db'
        regular.write_text('db\n')
        regular.chmod(0o600)
        (directory / 'asdb.txt').symlink_to(private)
        os.link(private, directory / 'hardlinked')
        def apply(name, mode):
            return subprocess.run([shell, '-c', helper + '\nsecure_regular_file_metadata "$1" "$2" "$3"',
                                   '_', owner, mode, str(directory / name)], capture_output=True).returncode
        assert apply('allscan.db', '660') == 0, shell
        assert regular.stat().st_mode & 0o777 == 0o660, shell
        assert apply('asdb.txt', '664') != 0, shell
        assert apply('hardlinked', '664') != 0, shell
        assert apply('missing', '664') != 0, shell
        assert private.stat().st_mode & 0o777 == 0o600, f'{shell} helper followed a link'
print('Issue #154 settings permission and atomic-write regression guards: PASS')
