#!/usr/bin/env python3
"""A released ASRPlus VERSION never changes content; a content change needs a higher VERSION.

Run: python3 asrplus/tests/test_release_guard.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "package"))
import release_guard as guard  # noqa: E402

SUMS = "aaa  ./lib/x.py\nbbb  ./VERSION\nccc  ./web/index.html\n"


class ReleaseGuardTests(unittest.TestCase):
    def test_digest_ignores_version_line_only(self):
        same = guard.content_digest(SUMS.replace("bbb", "zzz"))
        self.assertEqual(guard.content_digest(SUMS), same)
        self.assertNotEqual(guard.content_digest(SUMS), guard.content_digest(SUMS.replace("aaa", "aab")))

    def test_released_version_with_changed_content_fails(self):
        # The 12-26 failure: rc.1 and a later build both said 0.4.0 with different files.
        released = {"0.4.0": "old"}
        self.assertIn("never reuse", guard.problem("0.4.0", "new", released))

    def test_unchanged_released_version_passes(self):
        self.assertEqual(guard.problem("0.4.0", "old", {"0.4.0": "old"}), "")

    def test_new_content_needs_a_higher_version(self):
        released = {"0.4.0": "old", "0.4.1": "mid"}
        self.assertIn("higher", guard.problem("0.4.0.5", "x", released))
        self.assertEqual(guard.problem("0.4.2", "x", released), "")
        self.assertEqual(guard.problem("0.10.0", "x", released), "")  # numeric, not text, order

    def test_this_tree_is_consistent_with_released_versions(self):
        version, digest = guard.tree_digest()
        released = guard.read_released(guard.MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(guard.problem(version, digest, released), "")
        # Editing a shipped file without raising VERSION must be caught.
        released[version] = "different-from-this-tree"
        self.assertNotEqual(guard.problem(version, digest, released), "")


if __name__ == "__main__":
    unittest.main()
