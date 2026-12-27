#!/usr/bin/env python3
"""asrplus off: the member account is removed even when its killed sessions take a moment to go away."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
os.environ["ASRPLUS_NO_SYSTEM"] = "1"
loader = importlib.machinery.SourceFileLoader("asrplus_setup_under_test", str(ROOT / "setup" / "asrplus"))
S = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(S)


def done(code: int, err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], code, "", err)


class MemberAccountRemoval(unittest.TestCase):
    def run_with(self, userdel_codes, err="user asrplus is currently used by process 123"):
        calls, codes = [], list(userdel_codes)

        def fake(command, **_):
            calls.append(command[0])
            if command[0] == "userdel":
                code = codes.pop(0) if codes else 1
                return done(code, "" if code == 0 else err)
            return done(0)
        saved = (S.run, S.time.sleep)
        S.run, S.time.sleep = fake, lambda _s: None
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                result = S.remove_member_account()
        finally:
            S.run, S.time.sleep = saved
        return result, calls, out.getvalue()

    def test_removed_at_once(self):
        result, calls, out = self.run_with([0])
        self.assertTrue(result); self.assertEqual(calls, ["userdel"]); self.assertEqual(out, "")

    def test_retries_after_killing_sessions(self):
        result, calls, out = self.run_with([1, 1, 1, 0])
        self.assertTrue(result); self.assertEqual(calls, ["userdel", "pkill", "userdel", "userdel", "userdel"]); self.assertEqual(out, "")

    def test_still_there_says_so_with_the_reason(self):
        result, calls, out = self.run_with([])
        self.assertFalse(result); self.assertEqual(calls.count("userdel"), 11)
        self.assertIn("could not be removed", out); self.assertIn("currently used by process 123", out)


if __name__ == "__main__":
    unittest.main()
