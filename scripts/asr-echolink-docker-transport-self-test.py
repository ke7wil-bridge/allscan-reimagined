#!/usr/bin/env python3
import importlib.machinery, importlib.util, json, os, subprocess, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
p=Path(__file__).with_name('asr-echolink-docker-transport.py')
l=importlib.machinery.SourceFileLoader('transport',str(p)); s=importlib.util.spec_from_loader(l.name,l); m=importlib.util.module_from_spec(s); l.exec_module(m)
class Transport(unittest.TestCase):
    def setUp(self):
        self.t=1796683161; self.node='3872568'; self.now=self.t+5
        self.channels='!'.join(['EchoLink/el0-1','','','','Up','','',self.node,'','','','','',f'{self.t}.1918']).encode()
        self.line=b'[2026-12-07 22:39:21.088] DEBUG[65] chan_echolink.c: New Call - Callsign KE7WIL, IP Address 192.0.2.1, Node 872568, Name Test.'
        self.snapshot={'updated':self.now,'current':{'641890':{'current_talker':{'node':self.node,'source':'EchoLink','started_epoch':self.t+3}}}}
    def fake(self, container, args, limit, data=None):
        if container==m.WEB: return json.dumps(self.snapshot).encode()
        if args[0].endswith('asterisk'): return self.channels
        if args[-1].endswith('.1'): raise subprocess.CalledProcessError(3,args)
        return self.line
    def test_live_shape(self):
        with patch.object(m,'_exec',side_effect=self.fake):
            p=m.build_snapshot({},self.now)
        self.assertEqual(p['current'][self.node]['call'],'KE7WIL'); self.assertEqual(p['current'][self.node]['talkStarts'],[self.t+3]); self.assertEqual(p['node'],'641890')
    def test_managed_transport_reads_only_managed_generations(self):
        with patch.object(m,'_exec',side_effect=self.fake) as execute:
            p=m.build_snapshot({},self.now,managed=True)
        self.assertEqual(p['current'][self.node]['call'],'KE7WIL')
        reads=[c.args[1][-1] for c in execute.call_args_list if c.args[0]==m.ASL and c.args[1][0].endswith('python3')]
        self.assertEqual(reads,[m.MANAGED_LOG_NAME+'.1',m.MANAGED_LOG_NAME])
    def test_recovery_boundary_rejects_old_session_and_accepts_fresh(self):
        with patch.object(m,'_exec',side_effect=self.fake):
            old=m.build_snapshot({},self.now,managed=True)
            self.assertTrue(old['current'])
            blocked=m.build_snapshot(old['sessions'],self.now,managed=True,evidence_after=self.t)
            self.assertEqual(blocked['current'],{});self.assertEqual(blocked['sessions'],{})
            fresh=m.build_snapshot({},self.now,managed=True,evidence_after=self.t-1)
            self.assertEqual(fresh['current'][self.node]['call'],'KE7WIL')
    def test_wrong_node(self):
        with patch.object(m,'_exec') as call:
            with self.assertRaises(ValueError): m.collect_inputs('674982')
            call.assert_not_called()
    def test_wrong_snapshot(self):
        self.snapshot={'current':{'641893':{}}}
        with patch.object(m,'_exec',side_effect=self.fake):
            with self.assertRaises(ValueError): m.build_snapshot({},self.now)
    def test_missing_log_fails_closed(self):
        def missing(container,args,limit,data=None):
            if args[0].endswith('python3'): raise subprocess.CalledProcessError(3,args)
            return self.fake(container,args,limit,data)
        with patch.object(m,'_exec',side_effect=missing):
            with self.assertRaises(subprocess.CalledProcessError): m.build_snapshot({},self.now)
    def test_unsafe_rotated_log_fails_closed(self):
        def unsafe(container,args,limit,data=None):
            if args[-1].endswith('.1'):raise subprocess.CalledProcessError(1,args)
            return self.fake(container,args,limit,data)
        with patch.object(m,'_exec',side_effect=unsafe):
            with self.assertRaises(subprocess.CalledProcessError):m.build_snapshot({},self.now)
    def test_pinned_log_reader(self):
        import sys
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);name=root/'asr-echolink-identity.log';other=root/'messages.log';other.write_text('untouched')
            helper=m.READ_LOG.replace('/var/log/asterisk',d).replace('st.st_uid!=0','st.st_uid!=os.geteuid()')
            def run(n):return subprocess.run([sys.executable,'-I','-B','-c',helper,n],capture_output=True)
            self.assertEqual(run(name.name).returncode,3);name.write_bytes(b'x'*140000+b'END');name.chmod(0o640);r=run(name.name);self.assertEqual(r.returncode,0);self.assertEqual(len(r.stdout),131072);self.assertTrue(r.stdout.endswith(b'END'))
            name.chmod(0o666);self.assertNotEqual(run(name.name).returncode,0);name.unlink();name.symlink_to(other);self.assertNotEqual(run(name.name).returncode,0);self.assertNotEqual(run(other.name).returncode,0)
    def test_stale_snapshot_does_not_bind_tx(self):
        self.snapshot['updated']=self.now-10
        with patch.object(m,'_exec',side_effect=self.fake): p=m.build_snapshot({},self.now)
        self.assertEqual(p['current'][self.node]['talkStarts'],[])
    def test_disabled_never_publishes(self):
        with patch.object(m,'authority_enabled',return_value=False),patch.object(m,'publish_once') as publish:
            self.assertEqual(m.run_bounded(10),0);publish.assert_not_called()
    def test_stop_on_disable(self):
        with patch.object(m,'authority_enabled',side_effect=[True,True,False]),patch.object(m,'producer_lock',side_effect=lambda:os.open(os.devnull,os.O_RDONLY)),patch.object(m,'publish_once',return_value={'session':{}}) as publish,patch.object(m.time,'sleep'):
            self.assertEqual(m.run_bounded(10),1);publish.assert_called_once_with({})
    def test_publish_failure_exits(self):
        with patch.object(m,'authority_enabled',return_value=True),patch.object(m,'producer_lock',side_effect=lambda:os.open(os.devnull,os.O_RDONLY)),patch.object(m,'publish_once',side_effect=OSError) as publish:
            with self.assertRaises(OSError):m.run_bounded(10)
            publish.assert_called_once_with({})
    def test_flag_probe(self):
        with patch.object(m,'_exec',side_effect=subprocess.CalledProcessError(3,[])):
            self.assertFalse(m.authority_enabled())
        with patch.object(m,'_exec',side_effect=subprocess.CalledProcessError(1,[])):
            with self.assertRaises(subprocess.CalledProcessError):m.authority_enabled()
    def test_invalid_window(self):
        for value in [0,241,True,None]:
            with self.assertRaises(ValueError):m.run_bounded(value)
    def test_lock_contention_prevents_publish(self):
        with patch.object(m,'authority_enabled',return_value=True),patch.object(m,'producer_lock',side_effect=BlockingIOError),patch.object(m,'publish_once') as publish:
            with self.assertRaises(BlockingIOError):m.run_bounded(10)
            publish.assert_not_called()
    def test_active_requires_root(self):
        with patch.object(m.os,'geteuid',return_value=1000):
            with self.assertRaises(PermissionError):m.producer_lock()
class Channel(unittest.TestCase):
    """_exec over one reused exec per container, run against a local server instead of Docker."""
    def setUp(self):
        import sys
        self.opened=[]; self.real_open=m._open_channel
        def local(container):
            self.opened.append(container)
            proc=subprocess.Popen([sys.executable,'-I','-B','-c',m.CHANNEL_SERVER],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
            m._channels[container]=proc
            return proc
        p=patch.object(m,'_open_channel',side_effect=local); p.start(); self.addCleanup(p.stop); self.addCleanup(m.close_channels)
        self.d=tempfile.mkdtemp(); self.runs=Path(self.d)/'runs'
    def sh(self,script): return ['/bin/sh','-c',f'echo x >> {self.runs}; {script}']
    def count(self): return len(self.runs.read_text().splitlines()) if self.runs.exists() else 0
    def test_reuses_one_exec_per_container(self):
        for _ in range(5): self.assertEqual(m._exec(m.ASL,self.sh('printf ok'),16),b'ok')
        self.assertEqual(m._exec(m.WEB,['/bin/echo','web'],16),b'web\n')
        self.assertEqual(self.opened,[m.ASL,m.WEB]); self.assertEqual(self.count(),5)
    def test_exit_status_and_command_match_docker_exec(self):
        with self.assertRaises(subprocess.CalledProcessError) as e: m._exec(m.WEB,self.sh('printf out; printf err >&2; exit 3'),16)
        self.assertEqual((e.exception.returncode,e.exception.output,e.exception.stderr),(3,b'out',b'err'))
        self.assertEqual(e.exception.cmd,['/usr/bin/docker','exec',m.WEB,*self.sh('printf out; printf err >&2; exit 3')])
        with self.assertRaises(subprocess.CalledProcessError) as e: m._exec(m.ASL,['/nonexistent/binary'],16)
        self.assertEqual(e.exception.returncode,127)
        with self.assertRaises(subprocess.CalledProcessError) as e: m._exec(m.ASL,['/bin/sh','-c','kill -TERM $$'],16)
        self.assertEqual(e.exception.returncode,143)
        self.assertEqual(self.opened,[m.WEB,m.ASL])
    def test_stdin_only_when_data_given(self):
        self.assertEqual(m._exec(m.WEB,['/bin/cat'],64,data=b'feed\x00bytes'),b'feed\x00bytes')
        self.assertEqual(m._exec(m.WEB,['/bin/cat'],64),b'')
        with self.assertRaises(subprocess.CalledProcessError) as e: m._exec(m.WEB,['/bin/sh','-c','exit 4'],64,data=b'x')
        self.assertEqual(e.exception.cmd,['/usr/bin/docker','exec','-i',m.WEB,'/bin/sh','-c','exit 4'])
    def test_timeout_kills_channel_and_never_retries(self):
        with patch.object(m,'TIMEOUT',0.5):
            with self.assertRaises(subprocess.TimeoutExpired) as e: m._exec(m.ASL,self.sh('sleep 5'),16)
        self.assertEqual(e.exception.timeout,0.5); self.assertNotIn(m.ASL,m._channels); self.assertEqual(self.count(),1)
        self.assertEqual(m._exec(m.ASL,self.sh('printf again'),16),b'again'); self.assertEqual(self.opened,[m.ASL,m.ASL]); self.assertEqual(self.count(),2)
    def test_oversized_output_rejected(self):
        with self.assertRaises(ValueError): m._exec(m.ASL,['/bin/sh','-c','printf 12345'],4)
        self.assertEqual(m._exec(m.ASL,['/bin/sh','-c','printf 1234'],4),b'1234')
    def test_unapproved_container_never_opens(self):
        with self.assertRaises(ValueError): m._exec('other',['/bin/true'],4)
        self.assertEqual(self.opened,[])
    def test_exited_channel_replaced_before_request(self):
        m._exec(m.ASL,['/bin/true'],4); m._channels[m.ASL].kill(); m._channels[m.ASL].wait()
        self.assertEqual(m._exec(m.ASL,self.sh('printf ok'),4),b'ok'); self.assertEqual(self.count(),1); self.assertEqual(self.opened,[m.ASL,m.ASL])
    def test_channel_lost_mid_request_fails_once(self):
        m._exec(m.ASL,['/bin/true'],4); pid=m._channels[m.ASL].pid
        with self.assertRaises(subprocess.CalledProcessError) as e: m._exec(m.ASL,self.sh(f'kill -9 {pid}; sleep 1'),4)
        self.assertEqual(e.exception.returncode,125); self.assertEqual(self.count(),1); self.assertNotIn(m.ASL,m._channels)
    def test_real_channel_command(self):
        with patch.object(m.subprocess,'Popen') as popen: self.real_open(m.WEB)
        m._channels.pop(m.WEB,None)
        args,kw=popen.call_args
        self.assertEqual(args[0],['/usr/bin/docker','exec','-i',m.WEB,'/usr/bin/python3','-I','-B','-c',m.CHANNEL_SERVER])
        self.assertEqual(kw['env']['GOMAXPROCS'],'1'); self.assertIs(kw['stderr'],subprocess.DEVNULL)
if __name__=='__main__': unittest.main()
