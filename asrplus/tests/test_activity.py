#!/usr/bin/env python3
"""ASRPlus activity log (who pressed which button), offline.

Covers the log file itself (fields, clean-up of odd input, size limit, never
raising) and the page helpers' logging of button presses only (not reads).
The dashboard's connect/disconnect logging is in test_network_control.py, the
Bans page's in test_bans.py and the Reports tab in test_web_reports.py.
Run: python3 asrplus/tests/test_activity.py
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_activity as activity  # noqa: E402


class ActivityLog(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "activity" / "activity.jsonl"

    def tearDown(self):
        self.temp.cleanup()

    def test_entry_has_every_field_and_is_private_to_the_web_group(self):
        moment = datetime(2026, 12, 19, 22, 5, 7, tzinfo=timezone.utc)
        self.assertTrue(activity.record(actor="op", page="dashboard", action="connect",
                                        summary="Connect 2000 to Hub A", outcome="done", hub="Hub A",
                                        node="1999", target="2000", detail="ok", path=self.path, now=moment))
        [entry] = activity.read(self.path)
        self.assertEqual(entry, {"utc": "2026-12-19T22:05:07Z", "account": "op", "page": "dashboard",
                                 "action": "connect", "summary": "Connect 2000 to Hub A", "outcome": "done",
                                 "hub": "Hub A", "node": "1999", "target": "2000", "detail": "ok"})
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    def test_odd_input_is_cleaned(self):
        activity.record(actor="o p<script>\n", page="bans", action="ban", summary="Ban\x00 N0CALL\nnow",
                        outcome="exploded", detail="x" * 999, path=self.path)
        [entry] = activity.read(self.path)
        self.assertEqual(entry["account"], "opscript")
        self.assertEqual(entry["summary"], "Ban  N0CALL now")
        self.assertEqual(entry["outcome"], "failed")
        self.assertEqual(len(entry["detail"]), 240)
        self.assertEqual(len(self.path.read_text().splitlines()), 1)

    def test_size_limit_keeps_one_older_file(self):
        old_limit = activity.MAX_BYTES
        activity.MAX_BYTES = 600
        self.addCleanup(setattr, activity, "MAX_BYTES", old_limit)
        for index in range(30):
            activity.record(actor="op", page="dashboard", action="connect", summary=f"press {index}",
                            outcome="done", path=self.path)
        rotated = self.path.with_name("activity.jsonl.1")
        self.assertTrue(rotated.is_file())
        self.assertLess(self.path.stat().st_size, 600 + 400)
        entries = activity.read(self.path)
        self.assertEqual(entries[-1]["summary"], "press 29")
        self.assertLess(len(entries), 30)  # the oldest are gone
        summaries = [entry["summary"] for entry in entries]
        self.assertEqual(summaries, sorted(summaries, key=lambda s: int(s.split()[1])))

    def test_a_write_failure_never_raises(self):
        blocker = Path(self.temp.name) / "file"
        blocker.write_text("not a folder")
        self.assertFalse(activity.record(actor="op", page="dashboard", action="connect", summary="x",
                                         outcome="done", path=blocker / "activity.jsonl"))

    def test_outcomes(self):
        self.assertEqual(activity.outcome_of({"ok": True}), "done")
        self.assertEqual(activity.outcome_of({"ok": True, "queued": True}), "queued")
        self.assertEqual(activity.outcome_of({"ok": False, "outcome": "uncertain"}), "uncertain")
        self.assertEqual(activity.outcome_of({"ok": False, "outcome": "rejected"}), "refused")
        self.assertEqual(activity.outcome_of({"ok": False}), "failed")
        self.assertEqual(activity.outcome_of(None), "failed")

    def test_page_requests_log_presses_not_reads(self):
        summaries = {"save": lambda r: "Save settings " + str(r["missing"]), "start": lambda r: "Start"}
        activity.log_web("updates", json.dumps({"action": "overview", "actor": "op"}), {"ok": True},
                         summaries, self.path)
        activity.log_web("updates", "not json", {"ok": True}, summaries, self.path)
        self.assertFalse(self.path.exists())
        activity.log_web("updates", json.dumps({"action": "start", "actor": "op"}),
                         {"ok": True, "message": "Started."}, summaries, self.path)
        activity.log_web("updates", json.dumps({"action": "save", "actor": "op2"}),
                         {"ok": False, "error": "Bad window."}, summaries, self.path)
        first, second = activity.read(self.path)
        self.assertEqual((first["account"], first["summary"], first["outcome"], first["detail"]),
                         ("op", "Start", "done", "Started."))
        # A summary that cannot be built falls back to the action name.
        self.assertEqual((second["account"], second["summary"], second["outcome"], second["detail"]),
                         ("op2", "save", "failed", "Bad window."))

    def test_helper_env_root_is_used_for_tests(self):
        class Env:
            root = Path(self.temp.name)
        self.assertEqual(activity.env_path(Env()),
                         Path(self.temp.name) / "var/lib/asrplus/activity/activity.jsonl")

    def test_default_path_follows_the_environment(self):
        old = os.environ.pop("ASRPLUS_ACTIVITY_LOG", None)
        try:
            self.assertEqual(activity.path_from_env(), activity.DEFAULT_PATH)
            os.environ["ASRPLUS_ACTIVITY_LOG"] = str(self.path)
            self.assertEqual(activity.path_from_env(), self.path)
        finally:
            os.environ.pop("ASRPLUS_ACTIVITY_LOG", None)
            if old is not None:
                os.environ["ASRPLUS_ACTIVITY_LOG"] = old

    def test_every_page_helper_names_its_presses(self):
        """Each page's button actions have a plain-words summary."""
        import importlib.machinery
        import importlib.util
        expected = {
            "setup/asrplus-bans": {"save", "ban", "unban"},
            "setup/asrplus-dtmf": {"save"},
            "setup/asrplus-nodes": {"submit", "approve", "dismiss", "remove", "join-start", "finish",
                                    "leave", "cancel-join"},
            "setup/asrplus-alerts": {"save", "test", "reporttest"},
            "setup/asrplus-capacity": {"save", "restart", "idle-save", "exempt-save", "recording-text",
                                       "recording-upload", "recording-on", "recording-off"},
            "controller/asrplus-update-manager": {"check", "enable", "disable", "order", "window", "start",
                                                  "pause", "resume", "skip", "cancel"},
        }
        for relative, actions in expected.items():
            loader = importlib.machinery.SourceFileLoader("cli_" + relative.replace("/", "_").replace("-", "_"),
                                                          str(ROOT / relative))
            spec = importlib.util.spec_from_loader(loader.name, loader)
            module = importlib.util.module_from_spec(spec)
            loader.exec_module(module)
            self.assertEqual(set(module.ACTIVITY), actions, relative)
            for action, describe in module.ACTIVITY.items():
                text = describe({"action": action, "on": True, "kind": "node", "value": "2000",
                                 "duration": "1h", "enforce": True, "limit": 60, "node": "1999",
                                 "channel": "email"})
                self.assertTrue(text and text[0].isupper(), (relative, action, text))


if __name__ == "__main__":
    unittest.main()
