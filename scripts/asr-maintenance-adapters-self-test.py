#!/usr/bin/env python3
"""Test proposed trusted entry-point contracts; no real host commands."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
import uuid

def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

core = load("asr-maintenance-coordinator")
a = load("asr-maintenance-adapters")
JOB = "20261216-031000-abcdef12"
SNAP = "a" * 64


class Backend:
    def __init__(self):
        self.state = "queued"
        self.runs = 0
        self.recoveries = 0
        self.valid = True
        self.exit_code = 0
        self.recovery_job = JOB

    def read_status(self, job):
        return {"state": self.state, "jobId": job}

    def run_job(self, job):
        self.runs += 1
        self.state = "complete" if self.exit_code == 0 else "installing"
        return self.exit_code

    def public_completion_evidence(self, job):
        return {"ok": self.valid, "node": "641890", "jobId": job,
                "installedVersion": "test", "sha256": SNAP,
                **{k: True for k in ("healthVerified", "storageVerified",
                     "backupVerified", "echoLinkVerified", "configurationVerified")}}

    def requires_recovery(self, status):
        return status["state"] == "installing"

    def recover(self, *, expected_job):
        self.recoveries += 1
        assert expected_job == JOB
        if self.recovery_job != expected_job:
            return {"ok": False}
        self.state = "failed"
        return {"ok": True, "jobId": expected_job, "status": "restored"}

    def active_jobs(self):
        return self.state == "installing"


class AdapterTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "state"
        self.c = core.Coordinator(self.path)
        self.c.initialize()
        self.backend = Backend()

    def test_update_proof_and_replay(self):
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 0)
        rid = a.request_id("install", JOB)
        self.assertEqual(self.c.receipt(rid)["state"], "succeeded")
        with self.assertRaises(core.Blocked):
            a.run_public_virtual_update(self.c, self.backend, JOB)
        self.assertEqual(self.backend.runs, 1)

    def test_backup_first_blocks_update(self):
        def execute():
            with self.assertRaises(core.Blocked):
                a.run_public_virtual_update(self.c, self.backend, JOB)
            return {"ok": True, "status": "verified", "snapshot_id": SNAP}
        a.run_verified_backup(self.c, "scheduled-20261216", execute, lambda ref, result: SNAP)
        self.assertEqual(self.backend.runs, 0)
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 0)

    def test_update_first_blocks_backup_and_reboot(self):
        orig = self.backend.run_job
        def run(job):
            with self.assertRaises(core.Blocked):
                a.run_verified_backup(self.c, "scheduled-20261216", self.fail, self.fail)
            with self.assertRaises(core.Blocked):
                a.run_scheduled_reboot(self.c, "weekly", str(uuid.uuid4()), self.fail, self.fail)
            return orig(job)
        self.backend.run_job = run
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 0)

    def test_lost_completion_proof_recovers_without_replay(self):
        self.backend.valid = False
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 1)
        handlers = {"install": lambda job: a.recover_public_virtual_update(self.backend, job)}
        restarted = core.Coordinator(self.path)
        with self.assertRaises(core.Blocked):
            restarted.recover_verified(handlers)
        self.backend.valid = True
        self.assertEqual(restarted.recover_verified(handlers), "succeeded")
        self.assertEqual(self.backend.runs, 1)

    def test_failed_update_recovers_exact_job_only(self):
        self.backend.exit_code = 1
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 1)
        handlers = {"install": lambda job: a.recover_public_virtual_update(self.backend, job)}
        self.backend.recovery_job = "other"
        with self.assertRaises(core.Blocked):
            self.c.recover_verified(handlers)
        self.assertEqual(self.c.status()["state"], "recovery_required")
        self.backend.recovery_job = JOB
        self.assertEqual(self.c.recover_verified(handlers), "recovered")
        self.assertEqual(self.c.receipt(a.request_id("install", JOB))["state"], "recovered")
        self.assertEqual(self.backend.runs, 1)
        a.run_verified_backup(self.c, "after-recovery",
                              lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP},
                              lambda ref, result: SNAP)

    def test_invalid_backup_proof_blocks_and_preserves_reference(self):
        with self.assertRaises(RuntimeError):
            a.run_verified_backup(self.c, "scheduled-20261216",
                                  lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP},
                                  lambda ref, result: False)
        self.assertEqual(self.c.status()["operation"], "backup")
        self.assertEqual(self.c.receipt(a.request_id("backup", "scheduled-20261216"))["reference"],
                         "scheduled-20261216")
        with self.assertRaises(core.Blocked):
            self.c.recover_verified({"install": self.fail})
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_short_backup_id_must_resolve_to_matching_full_id(self):
        a.run_verified_backup(self.c, "short-good",
            lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP[:8]},
            lambda ref, result: SNAP)
        with self.assertRaises(RuntimeError):
            a.run_verified_backup(self.c, "short-bad",
                lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP[:8]},
                lambda ref, result: "b" * 64)
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_reboot_deferred_and_changed_boot_verified(self):
        previous, current = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertEqual(a.run_scheduled_reboot(self.c, "weekly-deferred", previous,
                                               lambda: ["Radio busy"], self.fail)["status"], "deferred")
        self.assertEqual(self.c.status()["state"], "ready")
        self.assertEqual(a.run_scheduled_reboot(self.c, "weekly-next", previous,
                                               lambda: [], lambda: None)["status"], "requested")
        self.assertEqual(self.c.status()["state"], "recovery_required")
        for boot, health in ((previous, True), (current, False)):
            with self.assertRaises(core.Blocked):
                self.c.recover_verified({"reboot": lambda ref: a.recover_reboot(
                    ref, boot, lambda *args: health)})
        self.assertEqual(self.c.recover_verified({"reboot": lambda ref: a.recover_reboot(
            ref, current, lambda *args: True)}), "succeeded")
        self.assertEqual(self.c.status()["state"], "ready")

    def test_recovery_handler_failure_never_clears(self):
        with self.c.admit("backup", str(uuid.uuid4()), reference="exact") as op:
            op.start()
        def bad(ref):
            raise OSError("unavailable")
        with self.assertRaises(core.Blocked):
            self.c.recover_verified({"backup": bad})
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_recovery_holds_exclusion_and_is_idempotent(self):
        rid = str(uuid.uuid4())
        with self.c.admit("backup", rid, reference="exact") as op:
            op.start()
        def recover(ref):
            self.assertEqual(ref, "exact")
            self.assertEqual(self.c.status()["state"], "busy")
            with self.assertRaises(core.Blocked):
                with self.c.admit("install", str(uuid.uuid4())):
                    self.fail("overlap")
            return "recovered"
        self.assertEqual(self.c.recover_verified({"backup": recover}), "recovered")
        self.assertEqual(self.c.recover_verified({"backup": self.fail}), "nothing_pending")
        self.assertEqual(self.c.receipt(rid)["state"], "recovered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
