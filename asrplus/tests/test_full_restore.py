"""Offline tests for restoring settings from a full (restic) backup snapshot.

Fake restic and synthetic files only: no network, no real repository, no installed node paths.
"""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
sys.path.insert(0, str(BASE / "tests"))
import asrplus_capacity_network as network
import asrplus_full_restore as fr
import test_backup_destination as tbd
import test_full_backup as tfb

SNAP_A = "a" * 8 + "1" * 56
SNAP_B = "b" * 8 + "2" * 56
LISTING = [{"id": SNAP_A, "time": "2026-01-01T04:00:01.123456789Z", "tags": ["asrplus-full"]},
           {"id": SNAP_B, "time": "2026-01-02T04:00:01.987654321+00:00", "tags": ["asrplus-full"]},
           {"id": "not-an-id", "time": "2026-01-03T04:00:01Z"}, {"id": SNAP_A, "time": "junk"}, "junk"]
TREE = {"etc/asterisk/rpt.conf": b"[1999]\nrestored=1\n", "etc/asterisk/custom/extra.conf": b"restored=1\n",
        "etc/allscan-reimagined/config.json": b'{"title":"Same"}', "etc/allscan-reimagined/secrets.json": b'{"token":"snap"}',
        "etc/asrplus/policy.json": b'{"settings":{}}',
        # Never restored: outside the settings scope.
        "etc/passwd": b"root:x:0:0\n", "etc/asrplus/keys/hub.key": b"key", "etc/asterisk/evil.sh": b"#!/bin/sh\n",
        "usr/local/bin/tool": b"binary"}
NOW = {"etc/asterisk/rpt.conf": b"[1999]\nlocal=1\n", "etc/allscan-reimagined/config.json": b'{"title":"Same"}',
       "etc/allscan-reimagined/secrets.json": b'{"token":"local"}'}
SCOPE = {"etc/asterisk/rpt.conf", "etc/asterisk/custom/extra.conf", "etc/allscan-reimagined/config.json",
         "etc/allscan-reimagined/secrets.json", "etc/asrplus/policy.json"}


class Restore(tfb.Base):
    def setUp(self):
        super().setUp()
        self.enable()
        self.control(snapshots=LISTING)
        self.write_tree(self.bin / "tree", TREE)
        (self.bin / "tree/etc/asterisk/link.conf").symlink_to("/etc/passwd")
        self.write_tree(self.root, NOW)
        os.chmod(self.root / "etc/asterisk/rpt.conf", 0o640)
        self.calls_before = len(self.calls())
        self.restore = fr.FullRestore(self.job)

    @staticmethod
    def write_tree(base, files):
        for name, data in files.items():
            path = Path(base) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def live(self):
        return {name: (self.root / name).read_bytes() for name in sorted(TREE) if (self.root / name).is_file()}

    def new_verbs(self):
        return self.verbs()[self.calls_before:]

    def test_lists_newest_first_in_local_time_and_skips_junk(self):
        listed = self.restore.snapshots()["snapshots"]
        self.assertEqual([item["id"] for item in listed], [SNAP_B[:12], SNAP_A[:12]])
        self.assertEqual(listed[0]["label"], "2026-01-02 04:00 UTC")
        self.assertNotIn(SNAP_B, json.dumps(listed))

    def test_check_changes_nothing_and_clears_staging(self):
        before = self.live()
        result = self.restore.check(SNAP_B[:12])
        self.assertIn("Nothing was changed", result["message"])
        self.assertEqual(sorted(result["changed"]), sorted(SCOPE - {"etc/allscan-reimagined/config.json"}))
        self.assertEqual(self.live(), before)
        self.assertFalse((self.state / fr.STAGING).exists())
        self.assertEqual(self.new_verbs(), ["snapshots", "restore"])

    def test_restore_asks_restic_for_settings_paths_only(self):
        self.restore.check(SNAP_B[:12])
        args = next(call["argv"] for call in self.calls() if "restore" in call["argv"])
        includes = [args[i + 1] for i, value in enumerate(args) if value == "--include"]
        self.assertEqual(includes, list(fr.INCLUDES))
        self.assertTrue(all(path.startswith("/etc/") for path in includes))

    def test_apply_restores_only_settings_files_keeps_mode_and_saves_a_safety_snapshot_first(self):
        result = self.restore.apply(SNAP_B[:12], True)
        self.assertEqual((result["restored"], result["files"]), (True, 4))
        for name in SCOPE:
            self.assertEqual((self.root / name).read_bytes(), TREE[name])
        for name in ("etc/passwd", "etc/asrplus/keys/hub.key", "etc/asterisk/evil.sh", "usr/local/bin/tool",
                     "etc/asterisk/link.conf"):
            self.assertFalse((self.root / name).exists() or (self.root / name).is_symlink(), name)
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.new_verbs(), ["snapshots", "restore", "backup", "forget"])
        safety = next(call["argv"] for call in self.calls() if "asrplus-prerestore" in call["argv"] and "backup" in call["argv"])
        self.assertEqual(sorted(a for a in safety if a.startswith(str(self.root))),
                         sorted(str(self.root / n) for n in ("etc/asterisk/rpt.conf", "etc/allscan-reimagined/secrets.json")))
        self.assertFalse((self.state / fr.STAGING).exists())

    def test_apply_needs_confirmation_and_changes_nothing_without_it(self):
        for confirm in (None, False, "yes", 1):
            with self.assertRaisesRegex(fr.RestoreError, "Confirm"):
                self.restore.apply(SNAP_B[:12], confirm)
        self.assertEqual(self.live(), {n: NOW[n] for n in NOW})
        self.assertEqual(self.new_verbs(), [])

    def test_failure_puts_every_file_back(self):
        before = self.live()
        original, count = fr.restoring._put, []

        def flaky(path, data, meta):
            count.append(path)
            if len(count) == 3:
                raise OSError("disk full")
            return original(path, data, meta)
        with mock.patch.object(fr.restoring, "_put", flaky):
            with self.assertRaisesRegex(fr.RestoreError, "previous settings were put back"):
                self.restore.apply(SNAP_B[:12], True)
        self.assertEqual(self.live(), before)
        self.assertFalse((self.state / fr.STAGING).exists())

    def test_safety_snapshot_failure_stops_before_any_change(self):
        before = self.live()
        real = self.restore.capture

        def capture(config, args, timeout=0):
            return (1, b"", "boom") if "backup" in args else real(config, args, timeout or fr.full.STEP_TIMEOUT)
        with mock.patch.object(self.restore, "capture", capture):
            with self.assertRaisesRegex(fr.RestoreError, "safety snapshot"):
                self.restore.apply(SNAP_B[:12], True)
        self.assertEqual(self.live(), before)

    def test_already_matching_node_is_left_alone(self):
        self.restore.apply(SNAP_B[:12], True)
        count = len(self.calls())
        result = self.restore.apply(SNAP_B[:12], True)
        self.assertEqual(result["files"], 0)
        self.assertNotIn("backup", self.verbs()[count:])

    def test_refusals_are_plain_and_change_nothing(self):
        before = self.live()
        for short in ("zzzz", "", None, SNAP_B, "c" * 12, ["x"]):
            with self.subTest(short=short):
                with self.assertRaises(fr.RestoreError):
                    self.restore.check(short)
        self.control(snapshots=LISTING, restore_rc=1, stderr="wrong password")
        with self.assertRaisesRegex(fr.RestoreError, "different password"):
            self.restore.apply(SNAP_B[:12], True)
        self.control(snapshots=[], snapshots_rc=1, stderr="connection refused")
        with self.assertRaisesRegex(fr.RestoreError, "Could not reach"):
            self.restore.snapshots()
        self.assertEqual(self.live(), before)

    def test_snapshot_without_settings_is_refused(self):
        import shutil
        shutil.rmtree(self.bin / "tree")
        self.write_tree(self.bin / "tree", {"usr/bin/x": b"x", "etc/passwd": b"x"})
        with self.assertRaisesRegex(fr.RestoreError, "holds none"):
            self.restore.apply(SNAP_B[:12], True)

    def test_not_set_up_restic_missing_or_backup_running(self):
        with self.job.lock(wait=False):
            with self.assertRaisesRegex(fr.full.FullError, "running right now"):
                self.restore.snapshots()
        job = self.make_job()
        job.bin_dirs = ()
        with self.assertRaisesRegex(fr.RestoreError, "restic is not installed"):
            fr.FullRestore(job).snapshots()
        (self.state / fr.full.CONFIG_NAME).unlink()
        with self.assertRaisesRegex(fr.RestoreError, "not been set up"):
            self.restore.snapshots()

    def test_missing_password_is_explained_and_never_replaced(self):
        (self.state / fr.full.PASSWORD_NAME).unlink()
        with self.assertRaisesRegex(fr.RestoreError, "no full backup password"):
            self.restore.snapshots()
        self.assertFalse((self.state / fr.full.PASSWORD_NAME).exists())

    def test_password_and_keys_never_reach_the_command_line(self):
        self.restore.apply(SNAP_B[:12], True)
        password = (self.state / fr.full.PASSWORD_NAME).read_text().strip()
        for call in self.calls():
            self.assertNotIn(password, json.dumps(call["argv"]))
            self.assertEqual(call["env"]["RESTIC_PASSWORD_FILE"], str(self.state / fr.full.PASSWORD_NAME))


class Web(tfb.Base):
    def setUp(self):
        super().setUp()
        tbd.web_fixture(self, "backup_cli_restore")
        self.env = network.Env(self.root)
        (self.root / "media/usb").mkdir(parents=True)
        original = tfb.full.FullBackup

        def factory(*args, **kwargs):
            return original(*args, **kwargs | {"zone": tfb.UTC, "bin_dirs": (str(self.bin),), "clock": lambda: self.now})
        patcher = mock.patch.object(self.cli.full, "FullBackup", factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.enable()
        self.control(snapshots=LISTING)
        Restore.write_tree(self.bin / "tree", TREE)
        Restore.write_tree(self.root, NOW)

    def call(self, **request):
        return self.cli.web(self.env, json.dumps(request))

    def test_list_check_and_restore_through_the_helper(self):
        listed = self.call(action="fullSnapshots")
        self.assertTrue(listed["ok"], listed)
        pick = listed["snapshots"][0]["id"]
        self.assertEqual(self.call(action="fullRestoreCheck", snapshot=pick)["ok"], True)
        self.assertEqual((self.root / "etc/asrplus/policy.json").exists(), False)
        self.assertFalse(self.call(action="fullRestoreApply", snapshot=pick, confirm=False)["ok"])
        done = self.call(action="fullRestoreApply", snapshot=pick, confirm=True)
        self.assertTrue(done["ok"], done)
        self.assertEqual((self.root / "etc/asrplus/policy.json").read_bytes(), TREE["etc/asrplus/policy.json"])
        self.assertFalse((self.root / "etc/passwd").exists())

    def test_bad_requests_are_refused(self):
        pick = self.call(action="fullSnapshots")["snapshots"][0]["id"]
        for request in [{"action": "fullSnapshots", "snapshot": pick}, {"action": "fullRestoreCheck"},
                        {"action": "fullRestoreCheck", "snapshot": pick, "confirm": True},
                        {"action": "fullRestoreApply", "snapshot": pick},
                        {"action": "fullRestoreApply", "snapshot": pick, "confirm": True, "path": "/etc"},
                        {"action": ["fullSnapshots"]}, {"action": "fullRestoreCheck", "snapshot": "../../etc"}]:
            with self.subTest(request=request):
                self.assertFalse(self.call(**request)["ok"])
        self.assertFalse((self.root / "etc/asrplus/policy.json").exists())

    def test_answers_carry_no_secrets_or_state_paths(self):
        pick = self.call(action="fullSnapshots")["snapshots"][0]["id"]
        text = json.dumps([self.call(action="fullRestoreCheck", snapshot=pick),
                           self.call(action="fullRestoreApply", snapshot=pick, confirm=True)])
        self.assertNotIn(str(self.state), text)
        self.assertNotIn("token", text)


if __name__ == "__main__":
    unittest.main()
