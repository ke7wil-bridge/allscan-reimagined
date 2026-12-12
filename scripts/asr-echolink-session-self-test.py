#!/usr/bin/env python3
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_loader, module_from_spec
from pathlib import Path
from datetime import datetime
import unittest
import tempfile
from unittest.mock import patch
p=Path(__file__).with_name('asr-echolink-session-identity.py')
loader=SourceFileLoader('session_identity',str(p))
spec=spec_from_loader(loader.name,loader)
m=module_from_spec(spec); loader.exec_module(m)
class SessionTest(unittest.TestCase):
    def test_opt_in_flag_rejects_missing_symlink_and_writable(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            flag=root/'enabled'
            self.assertFalse(m.trusted_flag(flag))
            flag.write_text('1\n')
            flag.chmod(0o666)
            self.assertFalse(m.trusted_flag(flag))
            flag.chmod(0o644)
            link=root/'link'
            link.symlink_to(flag)
            self.assertFalse(m.trusted_flag(link))
            # Positive test only when actually running as root; never change
            # host permissions or require elevated privileges for this suite.
            if root.stat().st_uid==0:
                self.assertTrue(m.trusted_flag(flag))
    def test_marker_and_reuse(self):
        stamp='2026-12-07 04:00:11.756'; t=int(datetime.fromisoformat(stamp).timestamp())
        node='3939269'
        def line(call): return f'[{stamp}] DEBUG[42] chan_echolink.c: New Call - Callsign {call}, IP Address 192.0.2.1, Node 939269, Name Test.'
        marker=m.parse_events([line('OUTBOUND')])
        good=m.parse_events([line('N0REAL')])
        active={node:[f'{t}.1']}
        self.assertEqual(m.reconcile(active,marker,{},t+2),({},{}))
        self.assertEqual(m.reconcile(active,good+marker,{},t+2),({},{}))
        current,saved=m.reconcile(active,good,{},t+2.5)
        self.assertIs(type(current[node]['last']),int)
        self.assertEqual(current[node]['call'],'N0REAL')
        self.assertEqual(m.reconcile(active,good+marker,saved,t+3),({},{}))
        current,saved=m.reconcile(active,good,{},t+3)
        current,saved=m.reconcile({node:[f'{t+20}.2']},[],saved,t+21)
        self.assertEqual(current,{})
        self.assertEqual(len(saved),1)
        current,saved=m.reconcile({node:[f'{t}.1',f'{t}.2']},good,{},t+3)
        self.assertEqual(current,{})
if __name__=='__main__': unittest.main()
