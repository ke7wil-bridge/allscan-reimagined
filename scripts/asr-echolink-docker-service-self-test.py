import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
spec=importlib.util.spec_from_file_location('service',Path(__file__).with_name('asr-echolink-docker-service.py'))
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
class Service(unittest.TestCase):
    def test_host_disabled(self):
        with patch.object(m.transport,'authority_enabled') as a:
            self.assertEqual(m.run(lambda:False,lambda:False),0);a.assert_not_called()
    def test_container_disabled(self):
        with patch.object(m.transport,'authority_enabled',return_value=False),patch.object(m,'logging_ready') as logger:
            self.assertEqual(m.run(lambda:False,lambda:True),0);logger.assert_not_called()
    def test_logging_required(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'logging_ready',return_value=False),patch.object(m.transport,'publish_once') as p:
            with self.assertRaises(RuntimeError):m.run(lambda:False,lambda:True)
            p.assert_not_called()
    def test_disarm(self):
        with patch.object(m.transport,'authority_enabled',side_effect=[True,True,False]),patch.object(m,'logging_ready',return_value=True),patch.object(m.transport,'publish_once',return_value={}) as p,patch.object(m.time,'sleep'):
            self.assertEqual(m.run(lambda:False,lambda:True),1);p.assert_called_once_with({})
    def test_failure_exits(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'logging_ready',return_value=True),patch.object(m.transport,'publish_once',side_effect=OSError) as p:
            with self.assertRaises(OSError):m.run(lambda:False,lambda:True)
            p.assert_called_once_with({})
    def test_failure_disarms_trusted_marker(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'enabled';p.write_text('1\n');p.chmod(0o600)
            m.remove_activation_marker(p,owner=os.geteuid())
            self.assertFalse(p.exists())
            m.remove_activation_marker(p,owner=os.geteuid())
    def test_failure_rejects_symlink_marker(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'enabled';target=Path(d)/'target';target.write_text('keep');p.symlink_to(target)
            with self.assertRaises(PermissionError):m.remove_activation_marker(p,owner=os.geteuid())
            self.assertEqual(target.read_text(),'keep')
    def test_failure_rejects_unsafe_markers(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);p=root/'enabled';p.write_text('1\n')
            p.chmod(0o666)
            with self.assertRaises(PermissionError):m.remove_activation_marker(p,owner=os.geteuid())
            self.assertTrue(p.exists())
            p.chmod(0o600)
            os.link(p,root/'alias')
            with self.assertRaises(PermissionError):m.remove_activation_marker(p,owner=os.geteuid())
            (root/'alias').unlink()
            root.chmod(0o777)
            try:
                with self.assertRaises(PermissionError):m.remove_activation_marker(p,owner=os.geteuid())
            finally:root.chmod(0o700)
            self.assertTrue(p.exists())
    def test_failure_uses_root_ownership(self):
        with patch.object(m,'remove_activation_marker') as remove:
            m.disarm_on_failure(RuntimeError('test'))
            remove.assert_called_once_with(m.HOST_FLAG)
    def test_main_failure_invalidates_even_if_disarm_fails(self):
        for disarm_error in (None,PermissionError('marker')):
            with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'host_enabled',return_value=True),patch.object(m.transport,'producer_lock',return_value=99),patch.object(m.os,'close'),patch.object(m.signal,'signal'),patch.object(m,'verify_legacy_handoff'),patch.object(m,'await_existing_pair',return_value=True),patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'run',side_effect=RuntimeError('producer')),patch.object(m,'disarm_on_failure',side_effect=disarm_error) as disarm,patch.object(m.transport,'invalidate_feed') as clear:
                with self.assertRaises((RuntimeError,PermissionError)):m.main()
                disarm.assert_called_once()
                clear.assert_called_once()
    def test_graceful_stop_preserves_inflight_docker_probe(self):
        # SIGTERM must reach the Python signal handler, not its active Docker
        # child. Timeout escalation must still cover the whole control group.
        unit=Path(__file__).resolve().parent.parent/'ops/talker-authority/allscan-reimagined-echolink-docker-641890.service'
        settings=dict(line.split('=',1) for line in unit.read_text().splitlines()
                      if '=' in line and not line.startswith('#'))
        self.assertEqual(settings['KillMode'],'mixed')
        self.assertEqual(settings['TimeoutStopSec'],'25s')
        self.assertEqual(settings.get('SendSIGKILL','yes'),'yes')
        self.assertEqual(settings['Restart'],'no')
        self.assertIn('--cleanup-failed-service',unit.read_text())
    def test_failure_alert_hook(self):
        import subprocess, shlex
        unit=Path(__file__).resolve().parent.parent/'ops/talker-authority/allscan-reimagined-echolink-docker-641890.service'
        command=next(line.split('=',1)[1] for line in unit.read_text().splitlines() if line.startswith('ExecStopPost='))
        argv=shlex.split(command.replace('$$','$'))
        self.assertEqual(argv[:2],['/bin/sh','-c'])
        with tempfile.TemporaryDirectory() as d:
            mock=Path(d)/'logger'
            mock.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$ALERT_CAPTURE"\n')
            mock.chmod(0o700)
            capture=Path(d)/'capture'
            argv[2]=argv[2].replace('/usr/bin/logger',str(mock))
            for result in ('success','exit-code','signal','timeout'):
                capture.unlink(missing_ok=True)
                env=dict(os.environ,SERVICE_RESULT=result,ALERT_CAPTURE=str(capture))
                subprocess.run(argv,env=env,check=True)
                if result=='success':self.assertFalse(capture.exists())
                else:
                    self.assertIn('daemon.crit',capture.read_text())
                    self.assertIn('result='+result,capture.read_text())
    def test_post_stop_failure_cleanup(self):
        for result in ('success','signal','exit-code','timeout'):
            with patch.dict(m.os.environ,{'SERVICE_RESULT':result}),patch.object(m.os,'geteuid',return_value=0),patch.object(m.transport,'producer_lock',return_value=99) as lock,patch.object(m.os,'close'),patch.object(m,'disarm_on_failure') as disarm,patch.object(m.transport,'invalidate_feed') as clear:
                m.cleanup_failed_service()
                self.assertEqual(lock.call_count,int(result!='success'))
                self.assertEqual(disarm.call_count,int(result!='success'))
                self.assertEqual(clear.call_count,int(result!='success'))
    def test_post_stop_does_not_disarm_another_producer(self):
        with patch.dict(m.os.environ,{'SERVICE_RESULT':'signal'}),patch.object(m.os,'geteuid',return_value=0),patch.object(m.transport,'producer_lock',side_effect=BlockingIOError),patch.object(m,'disarm_on_failure') as disarm,patch.object(m.transport,'invalidate_feed') as clear:
            with self.assertRaises(BlockingIOError):m.cleanup_failed_service()
            disarm.assert_not_called()
            clear.assert_not_called()
    def test_boot_wait_is_bounded_and_read_only(self):
        with patch.object(m.transport,'containers_ready',side_effect=[False,True]) as ready,patch.object(m.time,'sleep') as sleep,patch.object(m.time,'monotonic',side_effect=[0,1]):
            self.assertTrue(m.await_existing_pair(lambda:False,lambda:True))
            self.assertEqual(ready.call_count,2)
            sleep.assert_called_once_with(1)
        with patch.object(m.transport,'containers_ready',return_value=False),patch.object(m.time,'sleep') as sleep,patch.object(m.time,'monotonic',side_effect=[0,30]):
            with self.assertRaises(RuntimeError):m.await_existing_pair(lambda:False,lambda:True)
            sleep.assert_not_called()
        with patch.object(m.transport,'containers_ready') as ready:
            self.assertFalse(m.await_existing_pair(lambda:True,lambda:True))
            ready.assert_not_called()
    def test_existing_pair_inspect_only(self):
        import subprocess
        for raw,expected in [('true\ntrue\n',True),('true\nfalse\n',False),('true\n',False)]:
            with patch.object(m.transport.subprocess,'run',return_value=subprocess.CompletedProcess([],0,raw,'')) as run:
                self.assertEqual(m.transport.containers_ready(),expected)
                self.assertEqual(run.call_args.args[0],['/usr/bin/docker','inspect','--format','{{.State.Running}}',m.transport.ASL,m.transport.WEB])
    def test_remote_alert_configuration(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'recipient';p.write_text('operator@example.invalid\n');p.chmod(0o600)
            self.assertEqual(m.read_alert_recipient(p,owner=os.geteuid()),'operator@example.invalid')
            for content in ('operator@example.invalid\nBcc: other@example.invalid','-bad@example.invalid','no address'):
                p.write_text(content)
                with self.assertRaises(ValueError):m.read_alert_recipient(p,owner=os.geteuid())
            p.write_text('operator@example.invalid')
            p.chmod(0o644)
            with self.assertRaises(PermissionError):m.read_alert_recipient(p,owner=os.geteuid())
            p.chmod(0o600);link=Path(d)/'link';link.symlink_to(p)
            with self.assertRaises(OSError):m.read_alert_recipient(link,owner=os.geteuid())
    def test_remote_alert_delivery_mock(self):
        recipient=MagicMock(return_value='operator@example.invalid')
        smtp=MagicMock()
        smtp.return_value.__enter__.return_value.send_message.return_value={}
        self.assertFalse(m.notify_failed_service('success',recipient,smtp))
        recipient.assert_not_called();smtp.assert_not_called()
        self.assertTrue(m.notify_failed_service('signal',recipient,smtp))
        smtp.assert_called_once_with('127.0.0.1',25,timeout=3)
        msg=smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(msg['To'],'operator@example.invalid')
        self.assertIn('signal',msg.get_content())
        self.assertIn('641890',msg['Subject'])
        smtp.return_value.__enter__.return_value.send_message.return_value={'operator@example.invalid':(550,'rejected')}
        self.assertFalse(m.notify_failed_service('timeout',recipient,smtp))
        smtp.side_effect=OSError('private relay response')
        with self.assertLogs(level='CRITICAL') as logs:
            self.assertFalse(m.notify_failed_service('exit-code',recipient,smtp))
        self.assertNotIn('private relay response',' '.join(logs.output))
    def test_legacy_inventory_validation(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'inventory';p.touch(mode=0o600)
            base={'node':'641890','reviewed':True,'hostLegacyUnits':['legacy-echolink.service']}
            p.write_text(json.dumps(base))
            self.assertEqual(m.read_legacy_inventory(p,owner=os.geteuid()),['legacy-echolink.service'])
            for bad in (dict(base,node='674982'),dict(base,reviewed=False),dict(base,hostLegacyUnits=['asterisk.service']),dict(base,hostLegacyUnits=[m.SERVICE_UNIT]),dict(base,hostLegacyUnits=['legacy-echolink.service']*2)):
                p.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):m.read_legacy_inventory(p,owner=os.geteuid())
            p.write_text(json.dumps(dict(base,hostLegacyUnits=[])))
            self.assertEqual(m.read_legacy_inventory(p,owner=os.geteuid()),[])
    def test_legacy_handoff_fail_closed(self):
        good={'LoadState':'masked','ActiveState':'inactive','UnitFileState':'masked'}
        with patch.object(m,'read_legacy_inventory',return_value=['legacy-echolink.service']):
            for state in (dict(good,LoadState='loaded'),dict(good,ActiveState='active'),dict(good,UnitFileState='masked-runtime'),good):
                with patch.object(m,'legacy_unit_state',return_value=state):
                    if state==good:m.verify_legacy_handoff()
                    else:
                        with self.assertRaises(RuntimeError):m.verify_legacy_handoff()
        with patch.object(m,'read_legacy_inventory',side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):m.verify_legacy_handoff()
    def test_legacy_alias_refused(self):
        import subprocess
        unit='legacy-echolink.service'
        runner=MagicMock(return_value=subprocess.CompletedProcess([],0,'Id=asterisk.service\nLoadState=loaded\n',''))
        with self.assertRaises(RuntimeError):m.legacy_unit_state(unit,runner)
    def test_explicit_legacy_retirement_only_reviewed_units(self):
        unit='legacy-echolink.service'
        loaded={'Id':unit,'LoadState':'loaded','ActiveState':'active','UnitFileState':'enabled'}
        masked={'Id':unit,'LoadState':'masked','ActiveState':'inactive','UnitFileState':'masked'}
        runner=MagicMock()
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'read_legacy_inventory',return_value=[unit]),patch.object(m,'legacy_unit_state',side_effect=[loaded,masked]):
            m.retire_reviewed_legacy_units(runner)
        self.assertEqual([c.args[0] for c in runner.call_args_list],[['/usr/bin/systemctl','disable','--now',unit],['/usr/bin/systemctl','mask',unit]])
        runner.reset_mock()
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'read_legacy_inventory',return_value=[unit]),patch.object(m,'legacy_unit_state',return_value=masked):
            m.retire_reviewed_legacy_units(runner)
        runner.assert_not_called()
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'read_legacy_inventory',return_value=[unit,'another-echolink.service']),patch.object(m,'legacy_unit_state',side_effect=[loaded,RuntimeError('alias')]):
            with self.assertRaises(RuntimeError):m.retire_reviewed_legacy_units(runner)
        runner.assert_not_called()
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'read_legacy_inventory',return_value=[unit]),patch.object(m,'legacy_unit_state',side_effect=[loaded,loaded]):
            with self.assertRaises(RuntimeError):m.retire_reviewed_legacy_units(runner)
        self.assertEqual(runner.call_count,2)
    def test_signal_stop(self):
        with patch.object(m.transport,'authority_enabled') as p:
            self.assertEqual(m.run(lambda:True,lambda:True),0);p.assert_not_called()
    def test_logger_match(self):
        full=m.LOGGER_PATH+b' File default Enabled - DEBUG'
        short=m.LOGGER_PATH[:35]+b' File default Enabled - DEBUG'
        for value,proof,expected in [
            (full,b'EXACT_OPEN_LOG\n',True),
            (short,b'EXACT_OPEN_LOG\n',True),
            (short,b'',False),
            (full,b'',False),
            (short+b'\n'+short,b'EXACT_OPEN_LOG\n',False),
            (short.replace(b'Enabled',b'Disabled'),b'EXACT_OPEN_LOG\n',False),
            (short.replace(b'DEBUG',b'NOTICE'),b'EXACT_OPEN_LOG\n',False),
            (b'/var/log/asterisk/messages.log File default Enabled - DEBUG',b'EXACT_OPEN_LOG\n',False),
        ]:
            with patch.object(m.transport,'_exec',side_effect=[value,proof]) as probe:
                self.assertEqual(m.logging_ready(),expected)
                if expected: self.assertEqual(probe.call_count,2)
    def test_logger_probe_failure(self):
        import subprocess
        row=m.LOGGER_PATH[:35]+b' File default Enabled - DEBUG'
        with patch.object(m.transport,'_exec',side_effect=[row,subprocess.CalledProcessError(1,'probe')]):
            self.assertFalse(m.logging_ready())
    def test_exclusive_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'lock'; fd=m.transport.acquire_lock(p)
            try:
                with self.assertRaises(BlockingIOError):m.transport.acquire_lock(p)
            finally:os.close(fd)
            fd=m.transport.acquire_lock(p);os.close(fd)
    def test_unsafe_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'lock';p.symlink_to('/dev/null')
            with self.assertRaises(OSError):m.transport.acquire_lock(p)
            p.unlink();Path(d).chmod(0o777)
            with self.assertRaises(PermissionError):m.transport.acquire_lock(p)
    def test_service_uses_shared_producer_lock(self):
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'host_enabled',return_value=True),patch.object(m.transport,'producer_lock',side_effect=BlockingIOError),patch.object(m,'run') as run:
            with self.assertRaises(BlockingIOError):m.main()
            run.assert_not_called()
    def test_managed_main_shutdown_invalidates_and_cleans(self):
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'host_enabled',return_value=True),patch.object(m.transport,'producer_lock',return_value=99),patch.object(m.os,'close'),patch.object(m.signal,'signal'),patch.object(m,'verify_legacy_handoff'),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'await_managed_ready',return_value=True),patch.object(m,'run') as run,patch.object(m.transport,'invalidate_feed') as clear,patch.object(m,'cleanup_managed_logging') as cleanup:
            m.main();self.assertTrue(run.call_args.kwargs['managed']);clear.assert_called_once();cleanup.assert_called_once()
    def test_managed_invalid_marker_refuses_legacy_fallback(self):
        with patch.object(m.os,'geteuid',return_value=0),patch.object(m,'host_enabled',return_value=True),patch.object(m.transport,'producer_lock',return_value=99),patch.object(m.os,'close'),patch.object(m.signal,'signal'),patch.object(m,'verify_legacy_handoff'),patch.object(m.os.path,'lexists',return_value=True),patch.object(m,'managed_logging_enabled',return_value=False),patch.object(m,'run') as run,patch.object(m,'disarm_on_failure') as disarm,patch.object(m.transport,'invalidate_feed') as clear:
            with self.assertRaises(PermissionError):m.main()
            run.assert_not_called();disarm.assert_called_once();clear.assert_called_once()
    def test_managed_logger_exact_distinct_path(self):
        row=m.MANAGED_LOGGER_PATH[:35]+b' File default Enabled - DEBUG'
        with patch.object(m.transport,'_exec',side_effect=[row,b'EXACT_OPEN_LOG\n']) as probe:
            self.assertTrue(m.logging_ready(managed=True))
            command=probe.call_args.args[1][-1]
            self.assertIn(m.MANAGED_LOGGER_PATH.decode(),command)
            self.assertNotIn(m.LOGGER_PATH.decode(),command)
        with patch.object(m.transport,'_exec',return_value=m.LOGGER_PATH[:35]+b' File default Enabled - DEBUG'):
            self.assertFalse(m.logging_ready(managed=True))
    def test_managed_name_excluded_from_package_logrotate_glob(self):
        import fnmatch
        for name in (m.LOG_NAME,m.LOG_NAME+'.1'):
            self.assertFalse(fnmatch.fnmatch(name,'*.log'))
            self.assertNotIn(name,('queue_log','mmlog'))
    def test_managed_prepare_requires_authorization(self):
        with patch.object(m,'managed_logging_enabled',return_value=False),patch.object(m,'ast_cli') as cli:
            with self.assertRaises(PermissionError):m.prepare_managed_logging()
            cli.assert_not_called()
    def test_managed_boot_sets_only_scoped_debug(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'ast_cli',return_value=b'Debug level: 0') as cli,patch.object(m,'logging_ready',side_effect=[False,True]),patch.object(m,'logger_matches',return_value=[]),patch.object(m,'add_logger') as add:
            m.prepare_managed_logging();add.assert_called_once();self.assertEqual([c.args[0] for c in cli.call_args_list],['core show settings','core set debug 1 chan_echolink.c'])
    def test_managed_rejects_global_debug(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'ast_cli',return_value=b'Debug level: 2'),patch.object(m,'add_logger') as add,patch.object(m,'set_module_debug') as debug:
            with self.assertRaises(RuntimeError):m.prepare_managed_logging()
            with self.assertRaises(RuntimeError):m.cleanup_managed_logging()
            add.assert_not_called();debug.assert_not_called()
    def test_managed_rotation_only_dedicated_log(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logging_ready',return_value=True),patch.object(m,'log_file',side_effect=[m.LOG_SOFT_LIMIT,0]) as file,patch.object(m,'ast_cli',return_value=b'') as cli,patch.object(m,'logger_matches',return_value=[]),patch.object(m,'add_logger') as add,patch.object(m.transport,'invalidate_feed') as clear,patch.object(m.time,'time',return_value=123.9):
            self.assertEqual(m.maintain_managed_logging(),123);clear.assert_called_once();self.assertEqual([c.args[0] for c in file.call_args_list],['size','rotate']);self.assertEqual([c.args[0] for c in cli.call_args_list],['core show channels concise','logger remove channel '+m.LOG_NAME]);add.assert_called_once()
    def test_managed_rotation_defers_active_session_then_fails_closed_at_limit(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logging_ready',return_value=True),patch.object(m,'log_file',side_effect=[m.LOG_SOFT_LIMIT,m.LOG_HARD_LIMIT]) as file,patch.object(m,'ast_cli',return_value=b'EchoLink/el0-1!') as cli,patch.object(m,'add_logger') as add:
            m.maintain_managed_logging()
            with self.assertRaises(RuntimeError):m.maintain_managed_logging()
            self.assertEqual([c.args[0] for c in file.call_args_list],['size','size']);self.assertTrue(all(c.args[0]=='core show channels concise' for c in cli.call_args_list));add.assert_not_called()
    def test_managed_logger_loss_never_rearms(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logging_ready',return_value=False),patch.object(m,'ast_cli') as cli:
            with self.assertRaises(RuntimeError):m.maintain_managed_logging()
            cli.assert_not_called()
    def test_recovery_only_absent_verified_channel(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',return_value=[]),patch.object(m,'ast_cli',return_value=b'Debug level: 0'),patch.object(m,'log_file',return_value=100),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m,'add_logger') as add,patch.object(m,'set_module_debug') as debug,patch.object(m,'logging_ready',return_value=True),patch.object(m.time,'time',return_value=123.9),patch.object(m.time,'monotonic',return_value=50):
            self.assertEqual(m.recover_missing_logger(None),(50,123));clear.assert_called_once();add.assert_called_once();debug.assert_called_once_with(1)
            with self.assertRaises(RuntimeError):m.recover_missing_logger(49)
            add.assert_called_once()
    def test_quick_mode_changes_recover_but_unexplained_loss_stops(self):
        def attempt(uptime,elapsed):
            uptime=iter(uptime);clock=[1000.0+elapsed]
            def cli(command):
                if command=='core show uptime seconds': return next(uptime)
                self.assertEqual(command,'core show settings');return b'Debug level: 0'
            def sleep(seconds): clock[0]+=seconds
            with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',return_value=[]),patch.object(m,'ast_cli',side_effect=cli),patch.object(m,'log_file',return_value=100),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m,'add_logger') as add,patch.object(m,'set_module_debug'),patch.object(m,'logging_ready',return_value=True),patch.object(m.time,'monotonic',side_effect=lambda:clock[0]),patch.object(m.time,'sleep',side_effect=sleep):
                try: m.recover_missing_logger(1000.0)
                except RuntimeError as error:
                    self.assertIn('repeated dedicated logger loss',str(error));add.assert_not_called();return False
                clear.assert_called_once();add.assert_called_once();return True
        seen=lambda age:b'System uptime: 8568991\nLast reload: %d\n'%age
        # 641890, 2026-12-24: two mode changes 19 seconds apart.
        self.assertTrue(attempt([seen(2)],19))
        # The reload time can appear a moment after the channel closes.
        self.assertTrue(attempt([seen(600),seen(0)],19))
        # No reload since boot, an old one, or the one already repaired.
        self.assertFalse(attempt([b'System uptime: 90\n']*3,19))
        self.assertFalse(attempt([seen(600),seen(601),seen(602)],19))
        self.assertFalse(attempt([seen(21),seen(22),seen(23)],19))
        self.assertFalse(attempt([seen(19),seen(20),seen(21)],19))
        self.assertFalse(attempt([seen(40),seen(41),seen(42)],50))
        self.assertFalse(attempt([b'No such command']*3,19))
        # Past the cooldown the reload evidence is not needed.
        self.assertTrue(attempt([],60))
    def test_recovery_rejects_changed_channel_and_unsafe_file(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',return_value=[b'conflict']),patch.object(m,'add_logger') as add:
            with self.assertRaises(RuntimeError):m.recover_missing_logger(None)
            add.assert_not_called()
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',return_value=[]),patch.object(m,'ast_cli',return_value=b'Debug level: 0'),patch.object(m,'log_file',side_effect=PermissionError),patch.object(m,'add_logger') as add:
            with self.assertRaises(PermissionError):m.recover_missing_logger(None)
            add.assert_not_called()
    def test_recovery_refuses_unrecognized_cli(self):
        with patch.object(m,'ast_cli',return_value=b'No such command'):
            with self.assertRaises(RuntimeError):m.logger_matches()
    def test_transient_unrecognized_logger_then_exact_channel(self):
        row=m.MANAGED_LOGGER_PATH[:35]+b' File default Enabled - DEBUG'
        row=row.split()
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',side_effect=[m.LoggerStatusUnavailable('empty'),[row]]),patch.object(m,'logging_ready',return_value=True),patch.object(m,'ast_cli',return_value=b'Debug level: 0'),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m,'recover_missing_logger') as recover,patch.object(m.time,'sleep'),patch.object(m.time,'time',return_value=123.9):
            self.assertEqual(m.reverify_logger_gap(50,lambda:False,lambda:True),(50,123));clear.assert_called_once();recover.assert_not_called()
    def test_gap_requires_two_confirmed_absent_listings(self):
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',side_effect=[m.LoggerStatusUnavailable('bad'),[],[]]) as probe,patch.object(m.transport,'invalidate_feed'),patch.object(m,'recover_missing_logger',return_value=(50,123)) as recover,patch.object(m.time,'sleep'):
            self.assertEqual(m.reverify_logger_gap(None,lambda:False,lambda:True),(50,123));self.assertEqual(probe.call_count,3);recover.assert_called_once_with(None)
    def test_gap_exhaustion_and_conflict_never_mutate(self):
        for responses in ([m.LoggerStatusUnavailable('bad')]*3,[[],m.LoggerStatusUnavailable('bad'),[]],[[b'conflict']]):
            with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',side_effect=responses),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m,'recover_missing_logger') as recover,patch.object(m.time,'sleep'):
                with self.assertRaises(RuntimeError):m.reverify_logger_gap(None,lambda:False,lambda:True)
                clear.assert_called_once();recover.assert_not_called()
    def test_gap_stop_does_not_mutate(self):
        with patch.object(m.transport,'invalidate_feed') as clear,patch.object(m,'logger_matches') as probe,patch.object(m,'recover_missing_logger') as recover:
            self.assertIsNone(m.reverify_logger_gap(None,lambda:True,lambda:True));clear.assert_called_once();probe.assert_not_called();recover.assert_not_called()
    def test_gap_rejects_nonzero_global_debug(self):
        row=(m.MANAGED_LOGGER_PATH[:35]+b' File default Enabled - DEBUG').split()
        with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'logger_matches',return_value=[row]),patch.object(m,'logging_ready',return_value=True),patch.object(m,'ast_cli',return_value=b'Debug level: 2'),patch.object(m.transport,'invalidate_feed'),patch.object(m,'recover_missing_logger') as recover,patch.object(m.time,'sleep') as delay:
            with self.assertRaisesRegex(RuntimeError,'global debug changed'):m.reverify_logger_gap(None,lambda:False,lambda:True)
            recover.assert_not_called();delay.assert_not_called()
    def test_loop_maintenance_probe_gap_requires_size_check(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'prepare_managed_logging'),patch.object(m,'logging_ready',return_value=True),patch.object(m,'maintain_managed_logging',side_effect=[m.MaintenanceProbeUnavailable('bad'),None]) as maintenance,patch.object(m,'reverify_logger_gap',return_value=(None,123)) as verify,patch.object(m.transport,'invalidate_feed'),patch.object(m.time,'time',return_value=100),patch.object(m.transport,'publish_once',return_value={}) as publish,patch.object(m.time,'sleep'):
            states=iter([False,False,False,True,True]);self.assertEqual(m.run(lambda:next(states),lambda:True,managed=True),1)
            self.assertEqual(maintenance.call_count,2);verify.assert_called_once();publish.assert_called_once_with({},managed=True,evidence_after=123)
    def test_loop_maintenance_second_uncertain_probe_never_publishes(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'prepare_managed_logging'),patch.object(m,'logging_ready',return_value=True),patch.object(m,'maintain_managed_logging',side_effect=m.MaintenanceProbeUnavailable('bad')),patch.object(m,'reverify_logger_gap',return_value=(None,123)) as verify,patch.object(m.transport,'invalidate_feed'),patch.object(m.transport,'publish_once') as publish:
            with self.assertRaises(m.MaintenanceProbeUnavailable):m.run(lambda:False,lambda:True,managed=True)
            verify.assert_called_once();publish.assert_not_called()
    def test_header_only_is_not_absence_proof(self):
        with patch.object(m,'ast_cli',return_value=b'Channel Type Formatter Status Configuration\n'):
            with self.assertRaises(m.LoggerStatusUnavailable):m.logger_matches()
    def test_managed_loop_resets_previous_and_passes_boundary(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'prepare_managed_logging'),patch.object(m,'logging_ready',side_effect=[True,True,False]),patch.object(m,'maintain_managed_logging',return_value=None),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m.time,'time',return_value=100),patch.object(m,'reverify_logger_gap',return_value=(42,123)) as recover,patch.object(m.transport,'publish_once',side_effect=[{'old':{}},{}]) as publish,patch.object(m.time,'sleep'):
            states=iter([False,False,False,False,True,True]);self.assertEqual(m.run(lambda:next(states),lambda:True,managed=True),2)
            clear.assert_called_once();self.assertEqual(recover.call_count,1);self.assertIsNone(recover.call_args.args[0])
            self.assertEqual(publish.call_args_list[0].kwargs,{'managed':True,'evidence_after':100})
            self.assertEqual(publish.call_args_list[1].args,({},));self.assertEqual(publish.call_args_list[1].kwargs,{'managed':True,'evidence_after':123})
    def test_managed_loop_honors_stop_after_interrupted_logger_probe(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'prepare_managed_logging'),patch.object(m,'logging_ready',side_effect=[True,False]),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m.time,'time',return_value=100),patch.object(m,'reverify_logger_gap') as recover,patch.object(m.transport,'publish_once') as publish:
            states=iter([False,False,True,True]);self.assertEqual(m.run(lambda:next(states),lambda:True,managed=True),0)
            clear.assert_called_once();recover.assert_not_called();publish.assert_not_called()
    def test_managed_rotation_resets_sessions_and_advances_boundary(self):
        with patch.object(m.transport,'authority_enabled',return_value=True),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'prepare_managed_logging'),patch.object(m,'logging_ready',return_value=True),patch.object(m,'maintain_managed_logging',side_effect=[None,150]),patch.object(m.transport,'invalidate_feed') as clear,patch.object(m.time,'time',return_value=100),patch.object(m.time,'monotonic',side_effect=[0,0,0,20,20]),patch.object(m.transport,'publish_once',side_effect=[{'old':{}},{}]) as publish,patch.object(m.time,'sleep'):
            states=iter([False,False,False,True,True]);self.assertEqual(m.run(lambda:next(states),lambda:True,managed=True),2)
            clear.assert_called_once()
            self.assertEqual(publish.call_args_list[0].kwargs,{'managed':True,'evidence_after':100})
            self.assertEqual(publish.call_args_list[1].args,({},));self.assertEqual(publish.call_args_list[1].kwargs,{'managed':True,'evidence_after':150})
    def test_managed_boot_wait_checks_fresh_opted_in_pair(self):
        import json
        raw=json.dumps({'updated':100,'current':{'641890':{}}}).encode()
        with patch.object(m.transport,'containers_ready',return_value=True),patch.object(m.transport,'authority_enabled',side_effect=[False,True]),patch.object(m.transport,'_exec',return_value=raw),patch.object(m,'ast_cli',return_value=b'Debug level: 0'),patch.object(m.time,'time',return_value=102),patch.object(m.time,'monotonic',side_effect=[0,1]),patch.object(m.time,'sleep'):
            self.assertTrue(m.await_managed_ready(lambda:False,lambda:True))
        with patch.object(m.transport,'containers_ready',return_value=True),patch.object(m.transport,'authority_enabled',return_value=False),patch.object(m.time,'monotonic',side_effect=[0,60]),patch.object(m.time,'sleep'):
            with self.assertRaises(RuntimeError):m.await_managed_ready(lambda:False,lambda:True)
    def test_dedicated_file_helper_retains_only_previous_generation(self):
        import subprocess,sys
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);name=root/m.LOG_NAME;other=root/'messages.log';other.write_text('untouched')
            helper=m.LOG_FILE_HELPER.replace('/var/log/asterisk',d).replace('st.st_uid!=0','st.st_uid!=os.geteuid()')
            def run(action):return subprocess.run([sys.executable,'-I','-B','-c',helper,action],capture_output=True,text=True)
            self.assertEqual(run('prepare').returncode,0);name.write_text('first');self.assertEqual(run('rotate').returncode,0);self.assertEqual((root/(m.LOG_NAME+'.1')).read_text(),'first');name.write_text('second');self.assertEqual(run('rotate').returncode,0);self.assertEqual((root/(m.LOG_NAME+'.1')).read_text(),'second');self.assertEqual(other.read_text(),'untouched');self.assertEqual(name.stat().st_size,0)
            name.unlink();name.symlink_to(other);self.assertNotEqual(run('prepare').returncode,0);self.assertEqual(other.read_text(),'untouched')
    def _restart(self,states,run_effects):
        with patch.object(m,'await_managed_ready',return_value=True) as ready,patch.object(m,'run',side_effect=run_effects) as run,patch.object(m,'asterisk_generation',side_effect=states),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m.transport,'invalidate_feed'),patch.object(m,'cleanup_managed_logging') as cleanup,patch.object(m.time,'sleep'),patch.object(m.time,'monotonic',side_effect=range(0,10000,5)):
            try: m.run_managed(lambda:False,lambda:True)
            finally: self.calls=(ready.call_count,run.call_count,cleanup.call_count)
    def test_container_restart_recovers(self):
        old=(('a','1'),True);new=(('a','2'),True)
        self._restart([old,old,new,new],[RuntimeError('lost'),None])
        self.assertEqual(self.calls,(2,2,1))
    def test_lost_evidence_without_restart_still_fails_closed(self):
        same=(('a','1'),True)
        with self.assertRaises(RuntimeError):self._restart([same]*10,[RuntimeError('lost')])
        self.assertEqual(self.calls,(1,1,1))
        with self.assertRaises(RuntimeError):self._restart([same]+[None]*10,[RuntimeError('lost')])
    def test_repeated_restarts_fail_closed(self):
        states=[(('a',str(n//2+n%2)),True) for n in range(20)]
        with self.assertRaises(RuntimeError):self._restart(states,[RuntimeError('lost')]*9)
        self.assertEqual(self.calls[1],m.RESTART_LIMIT+1)
    def test_not_ready_after_restart_fails_closed(self):
        with patch.object(m,'await_managed_ready',side_effect=[True,RuntimeError('not ready')]),patch.object(m,'run',side_effect=RuntimeError('lost')),patch.object(m,'asterisk_generation',side_effect=[(('a','1'),True),(('a','1'),False)]),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m.transport,'invalidate_feed'):
            with self.assertRaisesRegex(RuntimeError,'not ready'):m.run_managed(lambda:False,lambda:True)
    def _outage(self,effects,clock_step=1):
        clock=iter(range(0,10**9,clock_step))
        with patch.object(m,'await_managed_ready',return_value=True),patch.object(m,'run',side_effect=effects) as run,patch.object(m,'asterisk_generation',return_value=(('a','1'),True)),patch.object(m,'restart_observed',return_value=False),patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'cleanup_managed_logging') as clean,patch.object(m.transport,'invalidate_feed'),patch.object(m,'pause') as wait,patch.object(m.time,'monotonic',side_effect=lambda:next(clock)):
            m.run_managed(lambda:False,lambda:True)
        return run,wait,clean
    def test_unreadable_probes_pause_and_retry(self):
        timeout=m.transport.subprocess.TimeoutExpired(['docker'],3)
        run,wait,clean=self._outage([m.LoggerStatusUnavailable('slow'),timeout,m.MaintenanceProbeUnavailable('slow'),None])
        self.assertEqual(run.call_count,4)
        self.assertEqual([call.args[0] for call in wait.call_args_list],[1,2,4])
        self.assertEqual(clean.call_count,1)
    def test_outage_past_limit_fails_closed(self):
        with self.assertRaises(m.LoggerStatusUnavailable):
            self._outage([m.LoggerStatusUnavailable('down')]*50,clock_step=100)
    def test_permission_failure_is_never_retried(self):
        with self.assertRaises(PermissionError):self._outage([PermissionError('untrusted'),None])
    def test_publication_ends_the_outage(self):
        calls=[]
        def run(stop,enabled,managed,on_publish):
            calls.append(1)
            if len(calls)>40: return
            on_publish(); raise m.LoggerStatusUnavailable('slow')
        _,wait,_=self._outage(run,clock_step=100)
        self.assertEqual({call.args[0] for call in wait.call_args_list},{1})
    def test_prepare_treats_unproven_expected_logger_as_transient(self):
        row=[m.MANAGED_LOGGER_PATH[:35],b'File',b'default',b'Enabled',b'-',b'DEBUG']
        for rows,error in (([row],m.LoggerStatusUnavailable),([row,row],RuntimeError)):
            with patch.object(m,'managed_logging_enabled',return_value=True),patch.object(m,'ast_cli',return_value=b'Debug level: 0'),patch.object(m,'logging_ready',return_value=False),patch.object(m,'logger_matches',return_value=rows):
                with self.assertRaises(error) as caught:m.prepare_managed_logging()
            self.assertEqual(m.transient(caught.exception),error is m.LoggerStatusUnavailable)
    def test_logger_probe_finds_only_the_exact_open_file(self):
        with tempfile.TemporaryDirectory() as d:
            log=Path(d)/'log';log.touch();log.chmod(0o640);fds=Path(d)/'fd';fds.mkdir()
            probe=m.LOGGER_PROBE.replace(m.LOGGER_PATH.decode(),str(log)).replace('/proc/1/fd',str(fds)).replace('test "$(cat /proc/1/comm)" = asterisk','true').replace('= 0:640',f'= {os.getuid()}:640')
            def check():return m.transport.subprocess.run(['/bin/sh','-ec',probe],capture_output=True,timeout=10)
            self.assertEqual(check().returncode,1)
            (fds/'3').symlink_to(log)
            self.assertEqual(check().stdout,b'EXACT_OPEN_LOG\n')
if __name__=='__main__':unittest.main()
