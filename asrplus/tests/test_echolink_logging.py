"""Offline tests: no Asterisk, systemd, SSH, network, installation or real nodes."""
import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'common'))
import asrplus_echolink_logging as logging

loader = importlib.machinery.SourceFileLoader('echo_setup_test', str(ROOT / 'setup/asrplus'))
spec = importlib.util.spec_from_loader(loader.name, loader)
setup = importlib.util.module_from_spec(spec)
loader.exec_module(setup)


class LoggingTests(unittest.TestCase):
    def test_only_module_debug_changes_after_preflight(self):
        with mock.patch.object(logging, 'check_ready') as check, mock.patch.object(logging, 'ast') as ast:
            logging.start()
            check.assert_called_once_with()
            ast.assert_called_once_with('core set debug 1 chan_echolink.c')
        with mock.patch.object(logging, 'legacy_owns_logging', return_value=False), mock.patch.object(logging, 'ast') as ast:
            logging.stop()
            ast.assert_called_once_with('core set debug 0 chan_echolink.c')

    def test_failed_preflight_alters_nothing(self):
        with mock.patch.object(logging, 'check_ready', side_effect=RuntimeError('unavailable')), mock.patch.object(logging, 'ast') as ast:
            with self.assertRaises(RuntimeError): logging.start()
            ast.assert_not_called()
        with mock.patch.object(logging, 'legacy_owns_logging', return_value=True), mock.patch.object(logging, 'ast') as ast:
            with self.assertRaises(RuntimeError): logging.stop()
            ast.assert_not_called()

    def test_existing_legacy_service_blocks_start(self):
        with mock.patch.object(logging, 'legacy_owns_logging', return_value=True), mock.patch.object(logging, 'ast') as ast:
            with self.assertRaisesRegex(RuntimeError, 'Another EchoLink'): logging.check_ready()
            ast.assert_not_called()

    def test_check_ready_refuses_global_debug_and_extra_debug_channels(self):
        with mock.patch.object(logging, 'legacy_owns_logging', return_value=False), \
             mock.patch.object(logging, 'trusted_file'), mock.patch.object(logging.os, 'access', return_value=True), \
             mock.patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=0o40755, st_uid=0)), \
             mock.patch.object(logging, 'ast', return_value='Debug level: 2') as ast:
            with self.assertRaisesRegex(RuntimeError, 'Global Asterisk debug'): logging.check_ready()
            ast.assert_called_once_with('core show settings')
            ast.side_effect = ['Debug level: 0', 'chan_echolink.so EchoLink',
                               str(logging.LOG)[:35] + ' File default Enabled DEBUG\nconsole Console default Enabled DEBUG']
            with self.assertRaisesRegex(RuntimeError, 'dedicated EchoLink log'): logging.check_ready()

    def test_check_ready_verifies_exact_open_log_even_when_channel_label_truncated(self):
        inode = SimpleNamespace(st_dev=1, st_ino=3)
        fd = mock.Mock(); fd.stat.return_value = inode
        with mock.patch.object(logging, 'legacy_owns_logging', return_value=False), \
             mock.patch.object(logging, 'trusted_file', return_value=inode), \
             mock.patch.object(logging.os, 'access', return_value=True), \
             mock.patch.object(Path, 'lstat', return_value=SimpleNamespace(st_mode=0o40755, st_uid=0)), \
             mock.patch.object(Path, 'iterdir', return_value=iter([fd])), \
             mock.patch.object(logging.os, 'readlink', return_value=str(logging.LOG)), \
             mock.patch.object(logging, 'command', return_value='123'), \
             mock.patch.object(logging, 'ast', side_effect=['Debug level: 0', 'chan_echolink.so EchoLink',
                     str(logging.LOG)[:35] + ' File default Enabled DEBUG']):
            logging.check_ready()
            fd.stat.assert_called_once_with()

    def test_cli_rejects_asterisk_error_even_with_exit_zero(self):
        with mock.patch.object(logging, 'command', return_value='No such command'):
            with self.assertRaises(RuntimeError): logging.ast('core set debug 1 chan_echolink.c')
        with mock.patch.object(logging, 'command', return_value='file File default Enabled NOTICE WARNING ERROR DEBUG'):
            self.assertIn('DEBUG', logging.ast('logger show channels'))

    def test_symlink_and_world_writable_log_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'log'; target.write_text(''); target.chmod(0o666)
            link = Path(tmp) / 'link'; link.symlink_to(target)
            with self.assertRaises(RuntimeError): logging.trusted_file(target, private=True)
            with self.assertRaises(RuntimeError): logging.trusted_file(link, private=True)

    def test_package_stages_unit_without_enabling_it(self):
        name = logging.UNIT
        unit = (ROOT / 'package/systemd' / name).read_text()
        self.assertIn('core', (ROOT / 'common/asrplus_echolink_logging.py').read_text())
        self.assertIn('ExecStart=/usr/bin/python3 -I', unit)
        self.assertIn('ExecStop=/usr/bin/python3 -I', unit)
        self.assertIn(name, (ROOT / 'package/install.sh').read_text())
        self.assertIn(name, (ROOT / 'package/upgrade.py').read_text())
        self.assertNotIn(name, setup.CONTROLLER_UNITS + setup.MEMBER_UNITS)
        self.assertNotIn(name, (ROOT / 'web/asrplus-web.sudoers').read_text())
        self.assertTrue((ROOT.parent / 'scripts/asr-echolink-session-identity.py').is_file())

    def test_local_switch_authorizes_only_package_owned_unit(self):
        with mock.patch.object(setup, 'require_root'), mock.patch.object(setup, 'owns_echo_logging_unit', return_value=False), mock.patch.object(setup, 'systemctl') as ctl:
            for action in ('on', 'off'):
                with self.assertRaises(setup.SetupError): setup.echo_logging(SimpleNamespace(action=action))
            ctl.assert_not_called()

    def test_local_switch_checks_before_enabling_and_can_disable(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(setup, 'ROOT', Path(tmp)), \
             mock.patch.object(setup, 'SYSTEM', True), mock.patch.object(setup, 'require_root'), \
             mock.patch.object(setup, 'owns_echo_logging_unit', return_value=True), mock.patch.object(setup, 'role', return_value='member'), \
             mock.patch.object(logging, 'check_ready') as check, mock.patch.object(setup, 'systemctl') as ctl, \
             mock.patch.object(setup, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')):
            setup.echo_logging(SimpleNamespace(action='on'))
            check.assert_called_once_with()
            ctl.assert_called_once_with('enable', '--now', logging.UNIT)
            check.side_effect = RuntimeError('unavailable'); ctl.reset_mock()
            with self.assertRaises(setup.SetupError): setup.echo_logging(SimpleNamespace(action='on'))
            ctl.assert_not_called()
            setup.echo_logging(SimpleNamespace(action='off'))
            ctl.assert_called_once_with('disable', '--now', logging.UNIT)


if __name__ == '__main__':
    unittest.main()
