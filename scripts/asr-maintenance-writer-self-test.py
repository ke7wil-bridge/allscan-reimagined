#!/usr/bin/python3
"""No real configuration writes or privileged operations."""
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+".py"))
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core=load("asr-maintenance-coordinator")
writer=load("asr-maintenance-writer")
PROFILE=SimpleNamespace(web_container="allscan-reimagined-layered-allscan-1",asterisk_container="allstarlink3")
SETUP={"kind":"control","program":"managed-dmr","args":["--bridge","dmr_test","--connect","123"]}
READ={"kind":"control","program":"service-status","args":[]}
QUEUED={"kind":"control","program":"m17","args":["--bridge","m17_test","connect"]}
OK={"exitCode":0,"stdout":'{"ok":true}'}


class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c=core.Coordinator(Path(tmp.name)/"state")
        self.c.initialize()

    def run_writer(self,req,fn):
        with mock.patch.object(writer,"enrolled",return_value=True):
            return writer.run(req,PROFILE,fn,coordinator=self.c)

    def test_legacy_route_unchanged(self):
        with mock.patch.object(writer,"enrolled",return_value=False):
            self.assertEqual(writer.run(QUEUED,PROFILE,lambda:OK),OK)

    def test_writer_holds_guard_until_verified(self):
        def call():
            self.assertEqual(self.c.status()["state"],"busy")
            return OK
        self.assertEqual(self.run_writer(SETUP,call),OK)
        self.assertEqual(self.c.status()["state"],"ready")

    def test_busy_writer_denied_read_allowed(self):
        import uuid
        with self.c.admit("backup",str(uuid.uuid4())) as op:
            op.start()
            with self.assertRaises(core.Blocked):
                self.run_writer(SETUP,lambda:self.fail("writer executed"))
            self.assertEqual(self.run_writer(READ,lambda:OK),OK)

    def test_direct_setup_owns_single_admission_and_fails_closed(self):
        def execute():
            with writer.setup_admission(self.c,"dmr-install",{"bridgeRole":"standard"}) as finish:
                self.assertEqual(self.c.status()["state"],"busy")
                finish({"ok":True})
            return OK
        self.assertEqual(self.run_writer({"kind":"setup","command":"dmr-install"},execute),OK)
        self.assertEqual(self.c.status()["state"],"ready")
        for cmd,payload in (("m17-install",{}),("net-bridge-install",{}),
                            ("dmr-install",{"bridgeRole":"net"})):
            with self.assertRaises(RuntimeError):
                with writer.setup_admission(self.c,cmd,payload):
                    self.fail("Unqualified nested setup admitted")
        self.assertEqual(self.c.status()["state"],"ready")
        with self.assertRaises(RuntimeError):
            with writer.setup_admission(self.c,"dmr-install",{}) as finish:
                finish({"ok":True,"queued":True})
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_direct_net_mode_uses_single_admission(self):
        result={"ok":True,"ready":True,"mode":"ysf","node":1999}
        def execute():
            self.assertEqual(self.c.status()["state"],"busy")
            return result
        self.assertEqual(writer.run_net_mode(self.c,"dmr","ysf",execute),result)
        self.assertEqual(self.c.status()["state"],"ready")
        for current,target in (("m17","dmr"),("dmr","m17"),("unknown","ysf")):
            with self.assertRaises(RuntimeError):
                writer.run_net_mode(self.c,current,target,lambda:self.fail("unsafe transition"))
        req={"kind":"control","program":"net-mode","args":["--mode","ysf"]}
        self.assertEqual(self.run_writer(req,lambda:writer.run_net_mode(self.c,"dmr","ysf",execute)),result)
        with self.assertRaises(RuntimeError):
            writer.run_net_mode(self.c,"dmr","ysf",lambda:{"ok":True,"ready":False})
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_standard_link_direct_and_broker_share_single_admission(self):
        req = {"kind":"control","program":"standard-link","args":["--manual-link","connect","dmr_test"]}
        result = {"ok":True,"bridgeId":"dmr_test","linked":True,"manualDisconnect":False}
        def execute():
            self.assertEqual(self.c.status()["state"],"busy")
            return result
        def direct():
            return writer.run_standard_link(self.c,"connect","dmr_test",execute)
        self.assertEqual(direct(),result)
        self.assertEqual(self.run_writer(req,direct),result)
        self.assertEqual(self.c.status()["state"],"ready")
        import uuid
        with self.c.admit("backup",str(uuid.uuid4())) as op:
            op.start()
            with self.assertRaises(core.Blocked):
                direct()
            op.finish_verified()
        for verb, identity in (("unknown","dmr_test"),("connect","bad/id")):
            with self.assertRaises(RuntimeError):
                writer.run_standard_link(self.c,verb,identity,lambda:self.fail("invalid request ran"))
        self.assertEqual(self.c.status()["state"],"ready")
        with self.assertRaises(RuntimeError):
            writer.run_standard_link(self.c,"disconnect","dmr_test",lambda:result)
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_async_not_admitted(self):
        for req in (QUEUED,{"kind":"update","update":"queue"},{"kind":"update","update":"recover"}):
            with self.assertRaises(RuntimeError):
                self.run_writer(req,lambda:self.fail("async operation executed"))
        self.assertEqual(self.c.status()["state"],"ready")

    def test_unverified_exit_retains_admission(self):
        with self.assertRaises(RuntimeError):
            self.run_writer(SETUP,lambda:{"exitCode":0,"stdout":'{"ok":true,"queued":true}'})
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_wrong_profile_denied(self):
        with mock.patch.object(writer,"enrolled",return_value=True):
            with self.assertRaises(RuntimeError):
                writer.run(SETUP,SimpleNamespace(web_container="other",asterisk_container="other"),
                           lambda:self.fail("wrong profile executed"),coordinator=self.c)


if __name__=="__main__":
    unittest.main(verbosity=2)
