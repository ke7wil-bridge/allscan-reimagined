"""Offline tests for settings-backup verify and restore. Synthetic fixtures only."""
import json
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock
from zoneinfo import ZoneInfo

import test_settings_backup as _engine
import test_backup_toggle as _toggle
backup, BASE, store = _engine.backup, _engine.BASE, _toggle.store

sys.path.insert(0, str(BASE / "common"))
import asrplus_settings_restore as restoring


class RestoreEngine(_engine.SettingsBackupTest):
    def saved(self):
        self.manager.configure(True, 3)
        self.assertEqual(self.manager.run(self.day(1))["state"], "saved")
        return self.manager.archives()[0]

    def test_verify_records_result_without_changing_anything(self):
        self.assertFalse(restoring.verify_latest(self.manager)["ok"])
        self.manager.configure(True, 3)
        self.assertFalse(restoring.verify_latest(self.manager)["ok"])  # no copy yet
        first = self.saved()
        before = (self.root / "etc/asterisk/rpt.conf").read_bytes()
        self.assertTrue(restoring.verify_latest(self.manager)["ok"])
        status = json.loads(self.status.read_text())
        self.assertEqual(status["verify"]["result"], "ok")
        self.assertRegex(status["verify"]["atLocal"], r"MST$")
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), before)
        # A later scheduled report keeps the verify light.
        self.manager.run(self.day(1))
        self.assertEqual(json.loads(self.status.read_text())["verify"]["result"], "ok")
        raw = first.read_bytes()
        first.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        self.assertFalse(restoring.verify_latest(self.manager)["ok"])
        self.assertEqual(json.loads(self.status.read_text())["verify"]["result"], "failed")

    def test_restore_needs_backups_on(self):
        self.saved()
        self.manager.configure(False)
        result = restoring.restore(self.manager)
        self.assertFalse(result["ok"])
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"[123456]\npassword=fixture-secret\n")

    def test_restore_replaces_adds_keeps_extras_and_saves_safety_copy(self):
        self.saved()
        rpt = self.root / "etc/asterisk/rpt.conf"
        rpt.chmod(0o640)
        rpt.write_bytes(b"changed")
        (self.root / "etc/asterisk/custom/link.conf").unlink()
        extra = self.write("etc/asterisk/new.conf", b"new")
        result = restoring.restore(self.manager)
        self.assertTrue(result["ok"], result)
        self.assertEqual(rpt.read_bytes(), b"[123456]\npassword=fixture-secret\n")
        self.assertEqual(rpt.stat().st_mode & 0o777, 0o640)
        self.assertEqual((self.root / "etc/asterisk/custom/link.conf").read_bytes(), b"test=1")
        self.assertEqual(extra.read_bytes(), b"new")
        self.assertEqual(self.write("etc/asrplus/command.key", b"excluded-fixture-key").read_bytes(), b"excluded-fixture-key")
        safety = [p for p in self.state.iterdir() if p.name.startswith("prerestore-")]
        self.assertEqual(len(safety), 1)
        self.assertNotIn(b"changed", safety[0].read_bytes())
        self.assertEqual(len(self.manager.archives()), 1)  # safety copy is not a scheduled copy
        self.assertEqual(json.loads(self.status.read_text())["restore"]["result"], "ok")

    def test_failure_rolls_back_every_file(self):
        self.saved()
        for name in ("etc/asterisk/rpt.conf", "etc/asterisk/custom/link.conf", "etc/allscan-reimagined/config.json"):
            (self.root / name).write_bytes(b"current " + name.encode())
        want = {n: (self.root / n).read_bytes() for n in backup.collect(self.root, False)}
        real, calls = restoring._write, []
        def flaky(*args):
            calls.append(1)
            if len(calls) == 3:
                raise OSError("disk full")
            return real(*args)
        with mock.patch.object(restoring, "_write", flaky):
            result = restoring.restore(self.manager)
        self.assertFalse(result["ok"])
        self.assertEqual({n: (self.root / n).read_bytes() for n in want}, want)
        self.assertEqual(json.loads(self.status.read_text())["restore"]["result"], "rolledback")

    def test_unsafe_target_and_bad_name_change_nothing(self):
        self.saved()
        (self.root / "etc/asterisk/custom/link.conf").unlink()
        self.write("outside", b"keep")
        (self.root / "etc/asterisk/custom/link.conf").symlink_to(self.root / "outside")
        self.assertFalse(restoring.restore(self.manager)["ok"])
        self.assertEqual((self.root / "outside").read_bytes(), b"keep")
        with self.assertRaises(ValueError):
            restoring.restore(self.manager, "../../outside")

    def test_member_request_runs_once(self):
        self.saved()
        (self.root / "etc/asterisk/rpt.conf").write_bytes(b"changed")
        self.assertIsNone(restoring.apply_request(self.manager, 0))
        self.assertTrue(restoring.apply_request(self.manager, 77)["ok"])
        (self.root / "etc/asterisk/rpt.conf").write_bytes(b"changed again")
        self.assertIsNone(restoring.apply_request(self.manager, 77))
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"changed again")


RestoreEngine.__test__ = True


class RestoreHelper(_toggle.Toggle):
    def test_member_restore_sends_signed_request_only_when_backups_on(self):
        self.assertFalse(self.call(action="restore", node="hub-b")["ok"])
        self.call(action="save", node="hub-b", enabled=True)
        result = self.call(action="restore", node="hub-b")
        self.assertTrue(result["ok"], result)
        settings = store.read("hub-b", self.env.policy)["document"]["settings"]
        self.assertEqual(settings["settingsBackup"], 1)
        self.assertGreater(settings["settingsRestoreRequest"], 0)

    def test_requests_are_validated(self):
        for bad in ({"action": "restore"}, {"action": "verify", "node": "hub-b"},
                    {"action": "restore", "node": "nope"}, {"action": "restore", "node": "hub-b", "x": 1}):
            self.assertFalse(self.call(**bad)["ok"], bad)


if __name__ == "__main__":
    unittest.main()
