import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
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
if __name__=='__main__':unittest.main()
