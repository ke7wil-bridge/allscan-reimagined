#!/usr/bin/env python3
"""Orphaned atomic-write temp file cleanup selection, offline (temporary directories only).

Run: python3 asrplus/tests/test_orphan_temp.py
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_orphan_temp as orphan  # noqa: E402

DAY = 24 * 3600


class OrphanTempTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "remote-status"
        self.root.mkdir()
        self.now = time.time()

    def make(self, name, age=3 * DAY, content="{}"):
        path = self.root / name
        path.write_text(content)
        os.utime(path, (self.now - age, self.now - age))
        return path

    def test_selects_only_old_exact_pattern_files(self):
        old = self.make(".1998.json.k2x9ab_q")
        self.make(".1998.json.fresh123", age=60)           # too fresh
        self.make("1998.json")                             # the real status file
        self.make(".1998.json.k2x9ab_q.bak")               # not the exact pattern
        self.make(".1998.json.SHORT")                      # wrong suffix shape
        self.make(".notes.txt.k2x9ab_q")                     # not a .json target
        self.make("x.1998.json.k2x9ab_q")                  # no leading dot
        found = orphan.find_orphans(self.root, now=self.now)
        self.assertEqual(found, [old.name])

    def test_age_threshold_has_a_floor(self):
        self.make(".1998.json.k2x9ab_q", age=1800)
        self.assertEqual(orphan.find_orphans(self.root, now=self.now, min_age=1), [])
        self.make(".1997.json.k2x9ab_q", age=7200)
        self.assertEqual(orphan.find_orphans(self.root, now=self.now, min_age=1), [".1997.json.k2x9ab_q"])

    def test_symlinks_directories_and_hardlinks_are_kept(self):
        target = Path(self.temp.name) / "precious.json"
        target.write_text("keep me")
        link = self.root / ".1998.json.aaaaaaaa"
        link.symlink_to(target)
        os.utime(link, (self.now - 3 * DAY,) * 2, follow_symlinks=False)
        folder = self.root / ".1998.json.bbbbbbbb"
        folder.mkdir()
        os.utime(folder, (self.now - 3 * DAY,) * 2)
        linked = self.make(".1998.json.cccccccc")
        os.link(linked, Path(self.temp.name) / "other-name")
        self.assertEqual(orphan.find_orphans(self.root, now=self.now), [])
        orphan.clean([self.root], now=self.now, apply=True)
        self.assertTrue(link.is_symlink() and target.read_text() == "keep me")
        self.assertTrue(folder.is_dir() and linked.exists())

    def test_symlinked_directory_is_not_followed(self):
        real = Path(self.temp.name) / "real"
        real.mkdir()
        victim = real / ".1998.json.dddddddd"
        victim.write_text("{}")
        os.utime(victim, (self.now - 3 * DAY,) * 2)
        link_root = Path(self.temp.name) / "link-status"
        link_root.symlink_to(real, target_is_directory=True)
        self.assertEqual(orphan.clean([link_root], now=self.now, apply=True), {str(link_root): []})
        self.assertTrue(victim.exists())

    def test_dry_run_lists_without_removing_and_apply_removes(self):
        old = self.make(".1998.json.k2x9ab_q")
        kept = self.make("1998.json")
        dry = orphan.clean([self.root], now=self.now)
        self.assertEqual(dry, {str(self.root): [old.name]})
        self.assertTrue(old.exists())
        done = orphan.clean([self.root], now=self.now, apply=True)
        self.assertEqual(done, {str(self.root): [old.name]})
        self.assertFalse(old.exists())
        self.assertTrue(kept.exists())

    def test_missing_directory_is_quietly_skipped(self):
        missing = Path(self.temp.name) / "nope"
        self.assertEqual(orphan.clean([missing], now=self.now, apply=True), {str(missing): []})

    def test_default_roots_are_only_the_known_status_directories(self):
        self.assertEqual([str(p) for p in orphan.DEFAULT_ROOTS],
                         ["/var/lib/asrplus/remote-status", "/var/lib/asrplus/update-status"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
