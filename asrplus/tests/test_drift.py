#!/usr/bin/env python3
"""ASRPlus settings file guard (config drift), offline.

Covers: off by default, setting checks, files approved when added, nothing is
said while files match, an alert for changed / permission / removed / new files,
the alert clears when the file is restored, "Accept current files", removed
files are forgotten, files are never changed, and the CLI/web entry.
Run: python3 asrplus/tests/test_drift.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
sys.path.insert(0, str(ROOT / "tests"))

import asrplus_alerts as alerts  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_drift as drift  # noqa: E402
from test_alerts import FakeTransport, load_cli  # noqa: E402

PHONE = {"type": "ntfy", "name": "Phone", "topic": "net-alerts"}
RPT = "/etc/asterisk/rpt.conf"
EXT = "/etc/asterisk/extensions.conf"


class Drift(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for folder in ("etc/allscan-reimagined", "etc/asrplus", "etc/asterisk"):
            (self.root / folder).mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "name": "Example Net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True}]}))
        (self.root / capacity.ROLE).write_text("controller\n")
        (self.root / RPT[1:]).write_text("[1999]\nrxchannel=dahdi\n")
        (self.root / EXT[1:]).write_text("[default]\n")
        self.now = 1_800_000_000
        self.calls: list[list[str]] = []
        self.env = capnet.Env(self.root, clock=lambda: self.now,
                              runner=lambda command, **kw: self.calls.append(list(command)) or
                              subprocess.CompletedProcess(command, 0, "", ""))
        self.net = FakeTransport()
        self.env.alert_transport = self.net

    def tearDown(self):
        self.temp.cleanup()

    def on(self, files=None):
        change = {"on": True, "channels": [PHONE], "events": {"stale": False, "down": False}, "drift": {"on": True, "files": files or [RPT, EXT]}}
        return alerts.save(self.env, change, "op")

    def tick(self, seconds=60):
        self.now += seconds
        return alerts.check(self.env)

    def active(self, view=None):
        return [line for line in (view or alerts.overview(self.env))["active"] if "approved" in line]

    def texts(self):
        return [post[1].decode() for post in self.net.posts]

    def test_off_by_default_and_silent(self):
        view = alerts.overview(self.env)
        self.assertFalse(view["drift"]["on"])
        self.assertEqual(view["drift"]["files"], drift.SUGGESTED)
        (self.root / RPT[1:]).write_text("changed")
        self.assertEqual(alerts.check(self.env)["skipped"], "off")
        self.assertEqual(self.net.posts, [])

    def test_settings_are_checked(self):
        for change in ({"drift": {"on": "yes"}}, {"drift": {"files": ["etc/passwd"]}},
                       {"drift": {"files": ["/root/x"]}}, {"drift": {"files": ["/etc/../root/x"]}},
                       {"drift": {"files": ["/etc/asterisk/"]}}, {"drift": {"files": "/etc/a"}},
                       {"drift": {"files": [f"/etc/f{n}" for n in range(21)]}},
                       {"drift": {"unknown": 1}}):
            with self.assertRaises(alerts.AlertsError, msg=change):
                alerts.save(self.env, {"on": True, "channels": [PHONE]} | change)
        with self.assertRaises(alerts.AlertsError):  # needs alerts on
            alerts.save(self.env, {"channels": [PHONE], "events": {"stale": False, "down": False}, "drift": {"on": True}})

    def test_matching_files_say_nothing(self):
        self.on()
        for _ in range(3):
            self.assertEqual(self.tick()["sent"], 0)
        self.assertEqual(self.net.posts, [])

    def test_changed_file_alerts_once_then_clears_when_restored(self):
        self.on()
        path = self.root / RPT[1:]
        path.write_text("[1999]\nrxchannel=other\n")
        self.assertEqual(self.tick()["sent"], 1)
        self.assertIn("rpt.conf changed since it was approved", self.texts()[0])
        self.assertEqual(self.tick()["sent"], 0)  # not repeated
        path.write_text("[1999]\nrxchannel=dahdi\n")
        self.assertEqual(self.tick()["sent"], 1)
        self.assertIn("Cleared", self.texts()[-1])

    def test_permissions_removal_and_new_file(self):
        self.on()
        os.chmod(self.root / RPT[1:], 0o600)
        (self.root / EXT[1:]).unlink()
        self.tick()
        joined = " ".join(self.texts())
        self.assertIn("rpt.conf has different permissions or owner", joined)
        self.assertIn("extensions.conf was removed", joined)
        self.on([RPT, EXT])  # saving again does not approve an existing change
        self.assertEqual(len(self.active()), 2)

    def test_file_that_was_missing_when_added_alerts_when_it_appears(self):
        (self.root / EXT[1:]).unlink()
        self.on()
        self.assertEqual(self.tick()["sent"], 0)
        (self.root / EXT[1:]).write_text("[default]\n")
        self.tick()
        self.assertIn("extensions.conf appeared", self.texts()[-1])

    def test_accept_approves_everything_and_clears(self):
        self.on()
        (self.root / RPT[1:]).write_text("new")
        self.tick()
        view = alerts.accept_drift(self.env)
        self.assertEqual(self.active(view), [])
        self.assertEqual(self.tick()["sent"], 1)  # "Cleared" notice only
        self.assertEqual(self.tick()["sent"], 0)

    def test_unwatched_files_are_forgotten_and_new_ones_approved_as_they_are(self):
        self.on()
        alerts.save(self.env, {"drift": {"files": [EXT]}})
        (self.root / RPT[1:]).write_text("changed while unwatched")
        alerts.save(self.env, {"drift": {"files": [EXT, RPT]}})
        self.assertEqual(self.tick()["sent"], 0)

    def test_files_are_never_changed(self):
        self.on()
        path = self.root / RPT[1:]
        path.write_text("edited")
        before = (path.read_text(), path.stat().st_mtime_ns)
        self.tick()
        alerts.accept_drift(self.env)
        self.assertEqual((path.read_text(), path.stat().st_mtime_ns), before)

    def test_cli_and_web(self):
        cli = load_cli()
        self.assertTrue(cli.web(self.env, json.dumps({"action": "overview"}))["drift"]["on"] is False)
        self.on()
        (self.root / RPT[1:]).write_text("x")
        answer = cli.web(self.env, json.dumps({"action": "driftaccept"}))
        self.assertTrue(answer["ok"] and self.active(answer) == [])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "driftaccept", "extra": 1}))["ok"])
        member = capnet.Env(self.root / "elsewhere")
        self.assertFalse(cli.web(member, json.dumps({"action": "driftaccept"}))["ok"])


if __name__ == "__main__":
    unittest.main()
