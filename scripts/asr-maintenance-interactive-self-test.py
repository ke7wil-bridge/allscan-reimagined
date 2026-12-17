#!/usr/bin/python3
"""Isolated tests: no real backup or privileged command."""
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest


def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+".py"))
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core=load("asr-maintenance-coordinator")
m=load("asr-maintenance-interactive-backup")


class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c=core.Coordinator(Path(tmp.name)/"state")
        self.c.initialize()
        self.calls=[]

    def fake(self,argv,**kwargs):
        self.calls.append(argv)
        if argv[0].endswith("systemd-run"):
            self.assertEqual(self.c.status()["state"],"busy")
            self.assertIn("--pty",argv)
            self.assertIn("--property=User=josh",argv)
            self.assertIn("--property=Restart=no",argv)
            return SimpleNamespace(returncode=0)
        return SimpleNamespace(stdout="ActiveState=inactive\nMainPID=0\nControlPID=0\nJob=\nControlGroup=\n")

    def test_credential_local_confirmation_and_fixed_command(self):
        with self.assertRaises(ValueError):
            m.execute(self.c,"credential",[],False,run=self.fake)
        self.assertEqual(self.calls,[])
        result=m.execute(self.c,"credential",[],True,run=self.fake)
        self.assertEqual(result["status"],"verified")
        self.assertEqual(self.calls[0][-1],"--locally-authorized")
        self.assertEqual(self.c.status()["state"],"ready")

    def test_cold_repository_check_not_restore_qualification(self):
        result=m.execute(self.c,"volumes",["example-volume"],True,run=self.fake)
        self.assertEqual(result["status"],"archive_created_restore_pending")
        self.assertIn("example-volume",self.calls[0])
        self.assertEqual(self.c.status()["state"],"ready")

    def test_restore_verification_fixed_scope_and_exact_snapshot(self):
        for kind,script,names in (
            ("verify-vms","verify-cold-vm-archive.py",["a"*64]),
            ("verify-volumes","verify-cold-volume-archive.py",["b"*64,"volume-1"])):
            self.calls.clear()
            result=m.execute(self.c,kind,names,True,run=self.fake)
            self.assertEqual(result["status"],"archive_verified_startup_not_tested")
            self.assertIn(str(m.PROJECT/script),self.calls[0])
            self.assertEqual(self.calls[0][-len(names):],names)
            self.assertEqual(self.c.status()["state"],"ready")
        for kind,names in (("verify-vms",["a"*8]),("verify-vms",["a"*64,"volume-1"]),
                           ("verify-volumes",["a"*64]),("verify-volumes",["a"*64,"--help"])):
            with self.assertRaises(ValueError):
                m.worker_command(kind,names,True)
        with self.assertRaises(ValueError):
            m.worker_command("verify-vms",["a"*64],False)

    def test_no_arbitrary_arguments(self):
        for kind,names in (("volumes",["--help"]),("volumes",["../data"]),("vms",["guest"]),("credential",["extra"])):
            with self.assertRaises(ValueError):
                m.execute(self.c,kind,names,True,run=self.fake)
        self.assertEqual(self.calls,[])

    def test_failed_worker_blocks_without_replay(self):
        with self.assertRaises(RuntimeError):
            m.execute(self.c,"credential",[],True,run=lambda *a,**k:SimpleNamespace(returncode=1))
        self.assertEqual(self.c.status()["state"],"recovery_required")
        with self.assertRaises(core.Blocked):
            m.execute(self.c,"credential",[],True,run=self.fake)
        self.assertEqual(self.calls,[])

    def test_unverified_termination_blocks(self):
        def fail(argv,**kwargs):
            if argv[0].endswith("systemctl"):
                return SimpleNamespace(stdout="ActiveState=active\nMainPID=123\n")
            return self.fake(argv,**kwargs)
        with self.assertRaises(RuntimeError):
            m.execute(self.c,"config",[],True,run=fail)
        self.assertEqual(self.c.status()["state"],"recovery_required")


if __name__=="__main__":
    unittest.main(verbosity=2)
