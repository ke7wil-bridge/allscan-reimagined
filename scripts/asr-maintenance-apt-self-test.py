#!/usr/bin/python3
"""Isolated package-maintenance contract tests: never run APT or dpkg."""
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import uuid


def load(name):
    spec=importlib.util.spec_from_file_location(name,Path(__file__).with_name(name+".py"))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core=load("asr-maintenance-coordinator")
apt=load("asr-maintenance-apt")
INV="a"*32
GROUP="0::/system.slice/apt-daily-upgrade.service\n"


class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c=core.Coordinator(Path(tmp.name)/"state")
        self.c.initialize()
        self.commands=[]

    def fake(self,argv,**kwargs):
        self.commands.append(argv)
        self.assertEqual(self.c.status()["state"],"busy")
        return SimpleNamespace(returncode=0,stdout="",stderr="")

    def execute(self,run=None,quiet=lambda _:True):
        return apt.execute(self.c,core.Blocked,"install",INV,GROUP,
                           run=run or self.fake,quiet=quiet)

    def test_fixed_existing_service_and_replay(self):
        result=self.execute()
        self.assertEqual(result["status"],"maintenance_completed")
        self.assertFalse(result["packageUpgradeVerified"])
        self.assertEqual(self.commands,[["/usr/bin/dpkg","--audit"],
            ["/usr/lib/apt/apt.systemd.daily","install"],["/usr/bin/dpkg","--audit"]])
        self.assertEqual(self.execute()["status"],"deferred")
        self.assertEqual(len(self.commands),3)

    def test_wrong_mode_or_service_denied(self):
        for mode,inv,group in (("remove",INV,GROUP),("update",INV,GROUP),
                               ("install","bad",GROUP),("install",INV,"0::/user.slice")):
            with self.assertRaises(ValueError):
                apt.execute(self.c,core.Blocked,mode,inv,group,run=self.fake,quiet=lambda _:True)
        self.assertEqual(self.commands,[])

    def test_busy_or_unresolved_backup_defers(self):
        with self.c.admit("backup",str(uuid.uuid4())) as op:
            op.start()
            self.assertEqual(self.execute()["status"],"deferred")
        self.assertEqual(self.execute()["status"],"deferred")
        self.assertEqual(self.commands,[])

    def test_failed_preflight_never_runs_package_work(self):
        self.assertEqual(self.execute(quiet=lambda _:False)["status"],"package_review_required")
        self.assertEqual(self.commands,[])
        self.assertEqual(self.c.status()["state"],"ready")

    def test_missing_journal_is_not_a_normal_deferral(self):
        self.c.database.unlink()
        with self.assertRaises(core.Blocked):
            self.execute()
        self.assertEqual(self.commands,[])

    def test_worker_failure_remains_unresolved(self):
        def fail(argv,**kwargs):
            if argv[0].endswith("apt.systemd.daily"):
                return SimpleNamespace(returncode=1)
            return self.fake(argv,**kwargs)
        with self.assertRaises(RuntimeError):
            self.execute(run=fail)
        self.assertEqual(self.c.status()["operation"],"system_maintenance")
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_nonempty_post_audit_remains_unresolved(self):
        def fail(argv,**kwargs):
            result=self.fake(argv,**kwargs)
            if len(self.commands)==3:
                result.stdout="Unconfigured package"
            return result
        with self.assertRaises(RuntimeError):
            self.execute(run=fail)
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_residual_worker_remains_unresolved(self):
        checks=iter((True,False))
        with self.assertRaises(RuntimeError):
            self.execute(quiet=lambda _:next(checks))
        self.assertEqual(self.c.status()["state"],"recovery_required")


if __name__=="__main__":
    unittest.main(verbosity=2)
