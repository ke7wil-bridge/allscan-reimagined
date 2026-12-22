"""Offline tests for the admin "Back up now" request (settings and full backups).

Fake restic and synthetic files only; systemctl is replaced by a recorder.
"""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
sys.path.insert(0, str(BASE / "tests"))
import asrplus_capacity_network as network
import asrplus_settings_backup as backup
import test_backup_destination as tbd
import test_full_backup as tfb

UTC = tfb.UTC


class Request(tfb.Base):
    def at(self, minutes=0):
        return self.now + dt.timedelta(minutes=minutes)

    def test_request_is_consumed_once_and_expires(self):
        backup.request_now(self.state, "full", os.getuid(), self.at())
        self.assertTrue(backup.take_now(self.state, "full", os.getuid(), self.at(1)))
        self.assertFalse(backup.take_now(self.state, "full", os.getuid(), self.at(2)))
        backup.request_now(self.state, "settings", os.getuid(), self.at())
        self.assertFalse(backup.take_now(self.state, "settings", os.getuid(), self.at(120)))   # stale
        self.assertFalse((self.state / backup.NOW_FILES["settings"]).exists())

    def test_rate_limit_and_queue_are_per_kind(self):
        backup.request_now(self.state, "full", os.getuid(), self.at())
        with self.assertRaisesRegex(backup.NowError, "just requested"):
            backup.request_now(self.state, "full", os.getuid(), self.at(5))
        backup.request_now(self.state, "settings", os.getuid(), self.at(5))
        backup.take_now(self.state, "full", os.getuid(), self.at(6))
        backup.request_now(self.state, "full", os.getuid(), self.at(11))   # gap passed
        backup.cancel_now(self.state, "full", os.getuid())
        backup.request_now(self.state, "full", os.getuid(), self.at(12))   # cancelled: no lockout

    def test_files_are_root_only(self):
        backup.request_now(self.state, "full", os.getuid(), self.at())
        for name in (backup.NOW_FILES["full"], backup.NOW_LAST):
            self.assertEqual((self.state / name).stat().st_mode & 0o777, 0o600)

    def test_full_backup_runs_outside_the_schedule_once(self):
        self.now = dt.datetime(2026, 1, 2, 1, 0, tzinfo=dt.timezone.utc)   # before the 04:00 hour
        self.enable()
        self.assertEqual(self.job.run()["state"], "waiting")
        self.assertEqual(self.calls(), [])
        backup.request_now(self.state, "full", os.getuid(), self.now)
        self.assertEqual(self.job.run()["state"], "ok")
        self.assertEqual(self.verbs().count("backup"), 1)
        self.assertEqual(self.job.run()["state"], "ok")   # request used up; today is done
        self.assertEqual(self.verbs().count("backup"), 1)

    def test_full_backup_again_the_same_day_and_after_failures(self):
        self.now = dt.datetime(2026, 1, 2, 1, 0, tzinfo=dt.timezone.utc)
        self.enable()
        self.assertEqual(self.tick_at(2, 4)["state"], "ok")
        backup.request_now(self.state, "full", os.getuid(), self.now)
        self.assertEqual(self.job.run()["state"], "ok")
        self.assertEqual(self.verbs().count("backup"), 2)
        self.control(backup_rc=1, stderr="connection refused")
        backup.request_now(self.state, "full", os.getuid(), self.at(30))
        self.now = self.at(30)
        self.assertEqual(self.job.run()["state"], "failed")
        self.assertIn("Could not reach", self.status()["message"])

    def test_missing_restic_is_still_reported_and_the_request_is_used_up(self):
        self.enable()
        self.job.bin_dirs = ()
        backup.request_now(self.state, "full", os.getuid(), self.now)
        self.assertEqual(self.job.run()["state"], "notinstalled")
        self.assertFalse((self.state / backup.NOW_FILES["full"]).exists())

    def test_no_request_changes_nothing(self):
        self.now = dt.datetime(2026, 1, 2, 1, 0, tzinfo=dt.timezone.utc)
        self.enable()
        self.assertEqual(self.job.run()["state"], "waiting")
        self.assertEqual(self.calls(), [])


class Web(tfb.Base):
    def setUp(self):
        super().setUp()
        tbd.web_fixture(self, "backup_cli_now")
        self.env = network.Env(self.root)
        (self.root / "media/usb").mkdir(parents=True)
        original = tfb.full.FullBackup

        def factory(*args, **kwargs):
            return original(*args, **kwargs | {"zone": UTC, "bin_dirs": (str(self.bin),), "clock": lambda: self.now})
        for patcher in (mock.patch.object(self.cli.full, "FullBackup", factory),
                        mock.patch.object(self.cli.subprocess, "run", self.fake_systemctl)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.started = []
        self.start_rc = 0

    def fake_systemctl(self, command, **kwargs):
        self.started.append(command)
        return subprocess.CompletedProcess(command, self.start_rc, b"", b"")

    def call(self, **request):
        return self.cli.web(self.env, json.dumps(request))

    def turn_on_settings(self):
        manager = self.cli.local_manager(self.env)
        manager.setup()
        backup.atomic(manager.state / "settings.json", backup.json_bytes({"enabled": True, "keep": 7, "hour": 3}))

    def test_refused_while_off_and_nothing_is_started(self):
        for target in ("settings", "full"):
            result = self.call(action="backupNow", target=target)
            self.assertFalse(result["ok"])
            self.assertIn("Turn them on first", result["error"])
        self.assertEqual(self.started, [])
        status = self.call(action="backupNowStatus", target="settings")
        self.assertEqual((status["ok"], status["enabled"], status["status"]["state"]), (True, False, "off"))

    def test_settings_backup_queues_the_existing_service_once(self):
        self.turn_on_settings()
        result = self.call(action="backupNow", target="settings")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.started, [["/usr/bin/systemctl", "start", "--no-block", "asrplus-settings-backup.service"]])
        self.assertEqual(self.call(action="backupNowStatus", target="settings")["status"]["state"], "queued")
        again = self.call(action="backupNow", target="settings")
        self.assertFalse(again["ok"])
        self.assertEqual(len(self.started), 1)

    def test_full_backup_queues_the_existing_service(self):
        self.enable()
        result = self.call(action="backupNow", target="full")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.started, [["/usr/bin/systemctl", "start", "--no-block", "asrplus-full-backup.service"]])
        self.assertTrue(self.call(action="backupNowStatus", target="full")["enabled"])

    def test_full_backup_refused_while_one_is_running_or_restic_is_missing(self):
        self.enable()
        with self.job.lock(wait=False):
            result = self.call(action="backupNow", target="full")
            self.assertIn("running right now", result["error"])
            self.assertEqual(self.call(action="backupNowStatus", target="full")["status"]["state"], "running")
        self.assertEqual(self.started, [])
        (self.bin / "restic").unlink()
        self.job.run()
        self.assertFalse(self.call(action="backupNow", target="full")["ok"])

    def test_failed_start_changes_nothing_and_does_not_lock_the_button(self):
        self.enable()
        self.start_rc = 5
        self.assertIn("could not be started", self.call(action="backupNow", target="full")["error"])
        self.assertFalse((self.state / backup.NOW_FILES["full"]).exists())
        self.start_rc = 0
        self.assertTrue(self.call(action="backupNow", target="full")["ok"])

    def test_bad_requests_are_refused(self):
        self.enable()
        for request in [{"action": "backupNow"}, {"action": "backupNow", "target": "disk"},
                        {"action": "backupNow", "target": "full", "node": "hub-a"},
                        {"action": "backupNowStatus", "target": ["full"]},
                        {"action": "backupNow", "target": "full", "path": "/etc"}]:
            with self.subTest(request=request):
                self.assertFalse(self.call(**request)["ok"])
        self.assertEqual(self.started, [])

    def test_answers_carry_no_stored_secrets(self):
        self.enable()
        text = json.dumps([self.call(action="backupNow", target="full"),
                           self.call(action="backupNowStatus", target="full")])
        self.assertNotIn(tfb.CANARY, text)
        self.assertNotIn(str(self.state), text)


if __name__ == "__main__":
    unittest.main()
