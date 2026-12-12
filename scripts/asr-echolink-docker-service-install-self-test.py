import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
spec=importlib.util.spec_from_file_location('installer',Path(__file__).with_name('asr-echolink-docker-service-install.py'));m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Installer(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name);self.src=self.root/'source';(self.src/'scripts').mkdir(parents=True);(self.src/'ops/talker-authority').mkdir(parents=True)
        for name in m.FILES:
            p=self.src/'scripts'/name;p.write_text(name);p.chmod(0o644)
        p=self.src/'ops/talker-authority'/m.UNIT;p.write_text('unit');p.chmod(0o644);self.dest=self.root/'installed';self.unit=self.root/m.UNIT;self.guard=Mock();self.reload=Mock()
    def install(self):m.install(self.src,self.dest,self.unit,self.guard,self.reload)
    def remove(self):m.remove(self.dest,self.unit,self.guard,self.reload)
    def test_roundtrip(self):
        self.install();self.assertTrue(self.unit.is_file());self.assertEqual(len(list(self.dest.iterdir())),5);self.remove();self.assertFalse(self.unit.exists());self.assertFalse(self.dest.exists());self.assertEqual(self.reload.call_count,2)
    def test_no_overwrite(self):
        self.install();before=self.unit.read_bytes()
        with self.assertRaises(FileExistsError):self.install()
        self.assertEqual(self.unit.read_bytes(),before)
    def test_failed_install_reload(self):
        self.reload.side_effect=RuntimeError('reload failed')
        with self.assertRaises(RuntimeError):self.install()
        self.assertFalse(self.dest.exists());self.assertFalse(self.unit.exists());self.assertEqual(list(self.root.glob('.asr-echo-stage-*')),[])
    def test_failed_remove_reload(self):
        self.install();self.reload.side_effect=RuntimeError('reload failed')
        with self.assertRaises(RuntimeError):self.remove()
        self.assertTrue(self.unit.exists());self.assertTrue(self.dest.exists())
    def test_tampering(self):
        self.install();(self.dest/m.FILES[0]).write_text('modified')
        with self.assertRaises(ValueError):self.remove()
        self.assertTrue(self.unit.exists())
    def test_extra_file(self):
        self.install();(self.dest/'unrelated').touch()
        with self.assertRaises(ValueError):self.remove()
        self.assertTrue((self.dest/'unrelated').exists())
    def test_disarm_guard(self):
        self.guard.side_effect=PermissionError('active')
        with self.assertRaises(PermissionError):self.install()
        self.assertFalse(self.dest.exists())
    def test_unsafe_source(self):
        p=self.src/'scripts'/m.FILES[0];p.unlink();p.symlink_to('/dev/null')
        with self.assertRaises(PermissionError):self.install()
        self.assertFalse(self.dest.exists())
    def test_incompatible_updater_refused(self):
        source=self.src/'scripts/asr-container-updater.py';source.write_text('source');source.chmod(0o644)
        installed=self.root/'updater.py';installed.write_text('old');installed.chmod(0o644)
        from unittest.mock import patch
        with patch.object(m,'secure_parent'):
            with self.assertRaises(RuntimeError):m.load_updater(self.src,installed,True)
    def test_pending_update_refused(self):
        updater=Mock();updater.active_jobs.return_value=True
        with self.assertRaises(RuntimeError):m.require_idle_updater(updater)
        updater.active_jobs.return_value=False;m.require_idle_updater(updater)
    def test_boot_enabled_guard(self):
        from unittest.mock import patch
        import subprocess
        for state in ('enabled','enabled-runtime','linked','masked','disabled','static',''):
            with patch.object(m.os.path,'lexists',return_value=False),patch.object(m.subprocess,'run',side_effect=[subprocess.CompletedProcess([],0,'inactive', ''),subprocess.CompletedProcess([],0,state,''),subprocess.CompletedProcess([],0,'','')]) as run:
                if state in ('disabled','static',''):
                    m.guard()
                    self.assertEqual(run.call_count,3)
                else:
                    with self.assertRaises(RuntimeError):m.guard()
                    self.assertEqual(run.call_count,2)
    def test_dangling_boot_link_refused(self):
        from unittest.mock import patch
        import subprocess
        with patch.object(m.os.path,'lexists',side_effect=[False,False,True]),patch.object(m.subprocess,'run',side_effect=[subprocess.CompletedProcess([],0,'inactive',''),subprocess.CompletedProcess([],0,'disabled','')]):
            with self.assertRaises(RuntimeError):m.guard()
    def test_managed_logging_marker_blocks_removal(self):
        from unittest.mock import patch
        with patch.object(m.os.path,'lexists',side_effect=[False,True]),patch.object(m.subprocess,'run') as run:
            with self.assertRaises(PermissionError):m.guard()
            run.assert_not_called()
    def test_unit_boot_wiring_without_restart(self):
        source=Path(__file__).resolve().parent.parent
        unit=(source/'ops/talker-authority'/m.UNIT).read_text()
        self.assertIn('[Install]\nWantedBy=multi-user.target',unit)
        self.assertIn('Restart=no',unit)
        self.assertIn('ConditionPathExists='+str(m.FLAG),unit)
    def test_legacy_handoff_exact_package_guard(self):
        from unittest.mock import patch
        self.install()
        with patch.object(m,'secure_parent'),patch.object(m.importlib.util,'spec_from_file_location') as load:
            self.guard.side_effect=PermissionError('active')
            with self.assertRaises(PermissionError):m.prepare_legacy_handoff(self.src,self.dest,self.unit,self.guard)
            load.assert_not_called()
            self.guard.side_effect=None
            (self.dest/m.FILES[0]).write_text('wrong source')
            with self.assertRaises(RuntimeError):m.prepare_legacy_handoff(self.src,self.dest,self.unit,self.guard)
            load.assert_not_called()
            (self.dest/m.FILES[0]).write_bytes((self.src/'scripts'/m.FILES[0]).read_bytes())
            self.unit.write_text('wrong unit')
            with self.assertRaises(RuntimeError):m.prepare_legacy_handoff(self.src,self.dest,self.unit,self.guard)
            load.assert_not_called()
    def test_actual_package_roundtrip(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        source=Path(__file__).resolve().parent.parent
        for name in (*m.FILES,'asr-container-updater.py'):
            target=self.src/'scripts'/name;target.write_bytes((source/'scripts'/name).read_bytes());target.chmod(0o644)
        unit=self.src/'ops/talker-authority'/m.UNIT;unit.write_bytes((source/'ops/talker-authority'/m.UNIT).read_bytes());unit.chmod(0o644)
        installed=self.root/'updater.py';installed.write_bytes((self.src/'scripts/asr-container-updater.py').read_bytes());installed.chmod(0o644)
        with patch.object(m,'secure_parent'):
            updater=m.load_updater(self.src,installed,True)
        self.install()
        for name in m.FILES:self.assertEqual((self.dest/name).read_bytes(),(source/'scripts'/name).read_bytes())
        self.assertEqual(self.unit.read_bytes(),unit.read_bytes())
        # Use the real updater guard against the actual installed inventory.
        disarmed=self.root/'disarmed-consumer';disarmed.mkdir()
        with patch.object(updater,'ECHOLINK_DOCKER_SERVICE_PATHS',(self.dest,self.unit)):
            with self.assertRaises(updater.UpdateError):updater.require_echolink_service_removed('allscan-reimagined-layered-allscan-1')
            self.remove()
            with patch.object(updater,'ECHOLINK_CONSUMER_SOURCE',disarmed),patch.object(
                    updater.Path,'lstat',return_value=SimpleNamespace(st_mode=0o40755,st_uid=0)):
                updater.require_echolink_service_removed('allscan-reimagined-layered-allscan-1')
        self.assertFalse(self.dest.exists());self.assertFalse(self.unit.exists())
if __name__=='__main__':unittest.main()
