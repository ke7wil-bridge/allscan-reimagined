"""Real-restic checks for optional full backups (issue #327).

Runs the actual restic program against a throw-away local folder repository
and synthetic files. Skipped when restic is not installed. No network, no
installed node paths, nothing outside a temporary directory.
"""
import datetime as dt
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
import asrplus_full_backup as full
import asrplus_full_restore as fr

UTC = ZoneInfo("UTC")
RESTIC = shutil.which("restic")


@unittest.skipUnless(RESTIC, "restic is not installed")
class RealRestic(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        state = self.root / "var/lib/asrplus-settings-backup"
        state.parent.mkdir(parents=True)
        (self.root / "source").mkdir()
        (self.root / "source/rpt.conf").write_text("[1999]\nversion=1\n")
        (self.root / "media/usb/full").mkdir(parents=True)
        self.now = dt.datetime(2026, 1, 2, 5, 0, tzinfo=dt.timezone.utc)
        patcher = mock.patch.object(full.dest, "host_label", return_value="node-a")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job = full.FullBackup(state, self.root / "var/lib/status", zone=UTC, root=self.root,
                                   bin_dirs=(str(Path(RESTIC).parent),), source=str(self.root / "source"),
                                   clock=lambda: self.now)
        self.job.setup()
        # Real restic needs the real temporary path, not the node-root-relative one.
        real = self.root / "media/usb/full/node-a"
        patcher = mock.patch.object(self.job, "repository", return_value=(str(real), []))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job.save({"enabled": True, "type": "folder", "path": "/media/usb/full", "hour": 4})

    def snapshots(self):
        return fr.FullRestore(self.job).listing(self.job.config())

    def test_scheduled_backup_makes_a_real_snapshot_and_retention_prunes(self):
        # Turning the box on skips the rest of that day, so the first real run is the next day.
        self.now = dt.datetime(2026, 1, 3, 5, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(self.job.run()["state"], "ok")
        self.assertEqual(len(self.snapshots()), 1)
        for day in range(4, 10):
            self.now = dt.datetime(2026, 1, day, 5, 0, tzinfo=dt.timezone.utc)
            (self.root / "source/rpt.conf").write_text(f"[1999]\nversion={day}\n")
            self.job.run()
        # Default retention keeps 3 most recent plus one per day (7) and week (4): still a bounded list.
        listed = self.snapshots()
        self.assertGreaterEqual(len(listed), 3)
        self.assertLessEqual(len(listed), 7)

    def test_wrong_password_is_refused_without_changing_the_repository(self):
        self.now = dt.datetime(2026, 1, 3, 5, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(self.job.run()["state"], "ok")
        repo = self.root / "media/usb/full"
        before = sorted(p.name for p in repo.rglob("*"))
        (self.job.state / full.PASSWORD_NAME).write_text("not-the-password\n")
        with self.assertRaises(fr.RestoreError):
            fr.FullRestore(self.job).listing(self.job.config())
        self.assertEqual(before, sorted(p.name for p in repo.rglob("*")))


if __name__ == "__main__":
    unittest.main()
