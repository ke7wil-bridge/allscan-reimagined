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
        import subprocess,sys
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
        import subprocess,sys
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
class HostRefresh(unittest.TestCase):
    """A host install brings an installed service up to date, and only that."""
    def setUp(self):
        from unittest.mock import patch
        hs=importlib.util.spec_from_file_location('host_install',Path(__file__).with_name('asr-container-host-install.py'));self.h=importlib.util.module_from_spec(hs);hs.loader.exec_module(self.h)
        self.assertEqual((self.h.ECHOLINK_SERVICE_FILES,self.h.ECHOLINK_SERVICE_DEST,self.h.ECHOLINK_SERVICE_UNIT),(m.FILES,m.DEST,m.UNIT))
        def write(path,content,mode):path.write_bytes(content);path.chmod(mode)
        self.enterContext(patch.object(self.h,'atomic_bytes',write))
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);root=Path(self.temp.name)
        self.src=root/'new/scripts';old=root/'old';self.dest=root/'installed'
        for base in (self.src,old/'scripts'):
            base.mkdir(parents=True)
            for name in m.FILES:(base/name).write_text(name);(base/name).chmod(0o644)
        (old/'ops/talker-authority').mkdir(parents=True);unit=old/'ops/talker-authority'/m.UNIT;unit.write_text('unit');unit.chmod(0o644)
        m.install(old,self.dest,root/m.UNIT,Mock(),Mock())
        self.record=(self.dest/m.MANIFEST).read_bytes();self.calls=[];self.state='active';self.crash=False
    def run_systemctl(self,command,**_):
        from types import SimpleNamespace
        self.calls.append(command[1])
        if command[1]=='stop':self.state='inactive'
        if command[1]=='start':self.state='failed' if self.crash else 'active'
        return SimpleNamespace(stdout=self.state+'\n')
    def refresh(self):
        import os
        return self.h.refresh_echolink_service(self.src,self.dest,self.run_systemctl,lambda _:None,os.geteuid())
    def change(self):(self.src/m.FILES[3]).write_text('fixed')
    def test_absent_or_current_is_untouched(self):
        self.assertEqual(self.h.refresh_echolink_service(self.src,self.dest/'absent',self.run_systemctl),[])
        self.assertEqual(self.refresh(),[]);self.assertEqual(self.calls,[])
    def test_running_service_is_updated_and_restarted(self):
        self.change();self.assertEqual(self.refresh(),[m.FILES[3]])
        self.assertEqual((self.dest/m.FILES[3]).read_text(),'fixed')
        self.assertEqual([c for c in self.calls if c!='show'],['stop','start'])
        import json
        manifest=json.loads((self.dest/m.MANIFEST).read_text());self.assertEqual(manifest[m.FILES[3]],m.sha(b'fixed'));self.assertIn(m.UNIT,manifest)
        self.assertEqual({p.name for p in self.dest.iterdir()},{*m.FILES,m.MANIFEST})
    def test_stopped_service_is_never_started(self):
        for state in ('inactive','failed'):
            self.state=state;self.change();(self.src/m.FILES[3]).write_text(state);self.calls.clear()
            self.assertEqual(self.refresh(),[m.FILES[3]]);self.assertEqual(self.calls,['show'])
    def test_failed_start_restores_the_old_files(self):
        self.change();self.crash=True
        with self.assertRaisesRegex(RuntimeError,'did not stay running'):self.refresh()
        self.assertEqual((self.dest/m.FILES[3]).read_text(),m.FILES[3]);self.assertEqual((self.dest/m.MANIFEST).read_bytes(),self.record)
    def test_changed_or_unsafe_installation_is_left_alone(self):
        self.change();target=self.dest/m.FILES[0];target.write_text('edited')
        with self.assertRaisesRegex(RuntimeError,'changed after installation'):self.refresh()
        target.write_text(m.FILES[0]);target.chmod(0o666)
        with self.assertRaisesRegex(RuntimeError,'unsafe'):self.refresh()
        self.assertEqual(self.calls,[]);self.assertEqual((self.dest/m.FILES[3]).read_text(),m.FILES[3])
class Watchdog(unittest.TestCase):
    """A failed service comes back; one stopped on purpose stays stopped."""
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        bin=self.root/'bin';bin.mkdir()
        (bin/'systemctl').write_text('#!/bin/sh\ncase "$1 $3" in "show --property=ActiveState") cat "$T/state";; is-enabled*) cat "$T/enabled";; *) echo "$1" >>"$T/calls";; esac\n')
        (bin/'docker').write_text('#!/bin/sh\nexit 0\n')
        for f in bin.iterdir():f.chmod(0o755)
        self.flag=self.root/'echolink-docker-service-641890-enabled';self.retry=self.root/'echolink-docker-service-641890-retry'
    def run_watchdog(self,state,enabled='enabled',hold=False):
        import subprocess,sys
        (self.root/'state').write_text(state+'\n');(self.root/'enabled').write_text(enabled+'\n');(self.root/'calls').write_text('')
        env={'PATH':f'{self.root}/bin:/usr/bin:/bin','T':str(self.root),'ASR_ECHOLINK_DIR':str(self.root),'ASR_ECHOLINK_HOLD':str(self.root/('state' if hold else 'nohold'))}
        subprocess.run([sys.executable,'-I',str(Path(__file__).with_name('asr-echolink-docker-watchdog.py'))],env=env,check=True,capture_output=True,timeout=30)
        return (self.root/'calls').read_text().split()
    def test_failed_service_is_armed_and_started(self):
        self.assertEqual(self.run_watchdog('failed'),['reset-failed','start']);self.assertEqual(self.flag.read_text(),'1\n')
    def test_intentional_stop_is_left_alone(self):
        self.assertEqual(self.run_watchdog('inactive'),[]);self.assertFalse(self.flag.exists())
    def test_failure_is_remembered_across_a_reboot_until_running(self):
        self.run_watchdog('failed');self.assertEqual(self.run_watchdog('inactive'),['reset-failed','start'])
        self.assertEqual(self.run_watchdog('active'),[]);self.assertFalse(self.retry.exists())
        self.assertEqual(self.run_watchdog('inactive'),[])
    def test_disabled_or_held_service_is_not_started(self):
        self.assertEqual(self.run_watchdog('failed',enabled='disabled'),[]);self.assertEqual(self.run_watchdog('failed',hold=True),[])
        self.assertFalse(self.flag.exists())
    def test_host_install_adds_the_watchdog_only_beside_the_service(self):
        from unittest.mock import patch,Mock
        hs=importlib.util.spec_from_file_location('host_install',Path(__file__).with_name('asr-container-host-install.py'));h=importlib.util.module_from_spec(hs);hs.loader.exec_module(h)
        def write(path,content,mode):path.write_bytes(content);path.chmod(mode)
        run=Mock();units=self.root/'units';units.mkdir();source=Path(__file__).resolve().parent
        with patch.object(h,'atomic_bytes',write):
            self.assertFalse(h.install_echolink_watchdog(source,self.root/'absent',self.root/'dest',units,run));run.assert_not_called()
            self.assertTrue(h.install_echolink_watchdog(source,self.root,self.root/'dest',units,run))
        self.assertEqual(sorted(p.name for p in units.iterdir()),[h.ECHOLINK_WATCHDOG+'.service',h.ECHOLINK_WATCHDOG+'.timer'])
        self.assertTrue((self.root/'dest'/h.ECHOLINK_WATCHDOG_SCRIPT).exists());self.assertEqual(run.call_args.args[0][1],'enable')
if __name__=='__main__':unittest.main()
