#!/usr/bin/env python3
"""Isolated source tests. No real host operations or service changes."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

MODULE = Path(__file__).with_name("asr-maintenance-coordinator.py")
spec = importlib.util.spec_from_file_location("maintenance", MODULE)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state"
        self.c = m.Coordinator(self.path)
        self.c.initialize()

    def request(self):
        return str(uuid.uuid4())

    def test_routine_exclusion_does_not_fill_history_or_bypass_pending(self):
        for _ in range(50):
            with self.c.routine_exclusion():
                self.assertEqual(self.c.status()["state"], "busy")
                with self.assertRaises(m.Blocked):
                    with self.c.admit("backup", self.request()):
                        self.fail("Admitted during routine repair")
        with self.c._guard(), self.c._connect(read_only=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM operations").fetchone()[0],0)
        with self.c.admit("backup", self.request()) as op:
            op.start()
            with self.assertRaises(m.Blocked):
                with self.c.routine_exclusion():
                    self.fail("Repair ran during backup")
        with self.assertRaises(m.Blocked):
            with self.c.routine_exclusion():
                self.fail("Repair bypassed unresolved receipt")

    def test_recovery_prefix_preserves_unrelated_prepared_and_running(self):
        rid=self.request()
        with self.c.admit("configuration_write",rid,reference="broker-other"):
            pass
        handler=lambda ref:self.fail("Unrelated recovery invoked")
        self.assertEqual(self.c.recover_verified({"configuration_write":handler},
            only_kind="configuration_write",only_reference_prefix="m17:"),"other_pending")
        self.assertEqual(self.c.receipt(rid)["state"],"prepared")
        rid=self.request()
        with self.c.admit("configuration_write",rid,reference="broker-other") as op:
            op.start()
        self.assertEqual(self.c.recover_verified({"configuration_write":handler},
            only_kind="configuration_write",only_reference_prefix="m17:"),"other_pending")
        self.assertEqual(self.c.receipt(rid)["state"],"running")

    def test_status_connection_cannot_write(self):
        with self.c._guard(read_only=True), self.c._connect(read_only=True) as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone(), (1,))
            with self.assertRaises(m.sqlite3.OperationalError):
                db.execute("DELETE FROM operations")
        self.assertEqual(self.c.status()["state"], "ready")

    def test_all_types_and_exclusion(self):
        for kind in m.OPERATIONS:
            with self.c.admit(kind, self.request()) as operation:
                operation.start()
                self.assertEqual(self.c.status()["state"], "busy")
                for other in m.OPERATIONS:
                    with self.assertRaises(m.Blocked):
                        with self.c.admit(other, self.request()):
                            self.fail("conflicting admission")
                operation.finish_verified()
            self.assertEqual(self.c.status()["state"], "ready")

    def test_replay_and_invalid_transition(self):
        rid = self.request()
        with self.c.admit("install", rid) as op:
            with self.assertRaises(m.Blocked):
                op.finish_verified()
            op.start()
            with self.assertRaises(m.Blocked):
                op.start()
            op.finish_verified()
        with self.assertRaises(m.Blocked):
            op.start()
        with self.assertRaises(m.Blocked):
            with self.c.admit("backup", rid):
                pass

    def crash(self, start):
        rid = self.request()
        code = """import runpy,sys,os
m=runpy.run_path(sys.argv[1])
c=m['Coordinator'](sys.argv[2])
with c.admit('backup',sys.argv[3]) as op:
    if sys.argv[4]=='1': op.start()
    os._exit(42)
"""
        result = subprocess.run([sys.executable, "-c", code, str(MODULE),
                                 str(self.path), rid, str(int(start))], check=False)
        self.assertEqual(result.returncode, 42)
        return rid

    def test_crash_before_work_can_cancel(self):
        rid = self.crash(False)
        restarted = m.Coordinator(self.path)
        self.assertEqual(restarted.status()["state"], "recovery_required")
        with restarted.admit("install", self.request()) as op:
            op.start()
            op.finish_verified()
        with self.assertRaises(m.Blocked):
            with restarted.admit("backup", rid):
                pass

    def test_crash_after_start_fails_closed(self):
        self.crash(True)
        restarted = m.Coordinator(self.path)
        self.assertEqual(restarted.status()["state"], "recovery_required")
        for kind in m.OPERATIONS:
            with self.assertRaises(m.Blocked):
                with restarted.admit(kind, self.request()):
                    self.fail("unsafe recovery")
        self.assertEqual(restarted.status()["operation"], "backup")

    def test_lost_acknowledgment_after_verified_completion(self):
        rid = self.request()
        code = """import runpy,sys,os
m=runpy.run_path(sys.argv[1])
with m['Coordinator'](sys.argv[2]).admit('backup',sys.argv[3]) as op:
    op.start()
    op.finish_verified()
    os._exit(42)
"""
        result = subprocess.run([sys.executable, "-c", code, str(MODULE),
                                 str(self.path), rid], check=False)
        self.assertEqual(result.returncode, 42)
        self.assertEqual(self.c.status()["state"], "ready")
        with self.assertRaises(m.Blocked):
            with self.c.admit("backup", rid):
                self.fail("duplicate after lost acknowledgment")

    def test_history_limit_is_fail_closed(self):
        old = m.MAX_RECEIPTS
        try:
            m.MAX_RECEIPTS = 1
            with self.c.admit("backup", self.request()) as op:
                op.start()
                op.finish_verified()
            self.assertEqual(self.c.status()["state"], "blocked")
            with self.assertRaises(m.Blocked):
                with self.c.admit("backup", self.request()):
                    pass
        finally:
            m.MAX_RECEIPTS = old

    def test_exception_after_start_is_not_success(self):
        with self.assertRaisesRegex(ValueError, "failure"):
            with self.c.admit("rollback", self.request()) as op:
                op.start()
                raise ValueError("failure")
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_missing_or_corrupt_journal_never_recreated(self):
        self.c.database.unlink()
        self.assertEqual(self.c.status()["state"], "blocked")
        with self.assertRaises(m.Blocked):
            with self.c.admit("backup", self.request()):
                pass
        self.assertFalse(self.c.database.exists())
        self.c.database.write_bytes(b"not sqlite")
        self.c.database.chmod(0o600)
        self.assertEqual(self.c.status()["state"], "blocked")

    def test_symlink_and_untrusted_permissions(self):
        self.c.lock.chmod(0o666)
        self.assertEqual(self.c.status()["state"], "blocked")
        self.c.lock.unlink()
        self.c.lock.symlink_to(self.c.database)
        self.assertEqual(self.c.status()["state"], "blocked")

    def test_cancel_and_bad_input(self):
        with self.c.admit("backup", self.request()) as op:
            op.cancel_before_start()
        self.assertEqual(self.c.status()["state"], "ready")
        for kind, rid in [("shell", self.request()), ("backup", "bad")]:
            with self.assertRaises(m.Blocked):
                with self.c.admit(kind, rid):
                    pass

    def test_cross_process_contention(self):
        code = """import runpy,sys,uuid
m=runpy.run_path(sys.argv[1])
try:
    with m['Coordinator'](sys.argv[2]).admit('backup',str(uuid.uuid4())): pass
except m['Blocked']: sys.exit(23)
"""
        with self.c.admit("install", self.request()) as op:
            op.start()
            result = subprocess.run([sys.executable, "-c", code, str(MODULE),
                                     str(self.path)], check=False)
            self.assertEqual(result.returncode, 23)
            op.finish_verified()


if __name__ == "__main__":
    unittest.main(verbosity=2)
