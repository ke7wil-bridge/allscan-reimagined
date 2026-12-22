#!/usr/bin/env python3
"""ASRPlus settings-backup alerts (#327), offline.

A missed or failed backup, judged from each node's reported status, alerts
through the existing channels; nothing for nodes with backups off; a cleared
notice on recovery; node-local wording; quiet hours and the event switch.
Documentation node numbers only.
Run: python3 asrplus/tests/test_backup_alerts.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
sys.path.insert(0, str(ROOT / "tests"))

import asrplus_alerts as alerts  # noqa: E402
import asrplus_backup_alerts as backup_alerts  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
from test_alerts import FakeTransport, NOON  # noqa: E402


def utc(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(epoch))


class BackupAlerts(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for folder in ("etc/allscan-reimagined", "etc/asrplus"):
            (self.root / folder).mkdir(parents=True)
        hubs = [dict(id="hub-a", node="1999", label="Hub A", controller=True),
                dict(id="hub-b", node="1998", label="Hub B", address="192.0.2.11")]
        document = dict(schema=1, networkId="example-net", name="Example Net", hubs=hubs)
        (self.root / capacity.NETWORK).write_text(json.dumps(document))
        (self.root / capacity.ROLE).write_text("controller\n")
        self.now = NOON
        quiet_run = lambda command, **kwargs: subprocess.CompletedProcess(command, 0, "", "")  # noqa: E731
        self.env = capnet.Env(self.root, clock=lambda: self.now, runner=quiet_run)
        self.net = self.env.alert_transport = FakeTransport()
        self.backup = None
        self.age = 0

    def tearDown(self):
        self.temp.cleanup()

    def report(self, **fields):
        """What hub-b reports: node-local clock is EST, 5 hours behind UTC."""
        base = {"state": "saved", "enabled": True, "hour": 3, "keep": 7, "copies": 3, "zone": "EST",
                "checkedUtc": utc(self.now), "checkedLocal": "2026-01-01 07:00 EST",
                "latestUtc": "2026-01-01T08:15:00+00:00", "latestLocal": "2026-01-01 03:15 EST"}
        self.backup = base | fields
        self.write()

    def write(self):
        feed = self.root / alerts.MASTER_FEED
        feed.parent.mkdir(parents=True, exist_ok=True)
        feed.write_text(json.dumps({"generated_epoch": self.now}))
        self.env.remote_status.mkdir(parents=True, exist_ok=True)
        status = {"generated_epoch": self.now - self.age}
        if self.backup is not None:
            status["settings_backup"] = self.backup
        (self.env.remote_status / "hub-b.json").write_text(json.dumps(status))

    def turn_on(self, **extra):
        alerts.save(self.env, {"on": True, "channels": [{"type": "ntfy", "name": "Phone", "topic": "net-alerts"}]} | extra, "op")

    def tick(self, seconds=60, **fields):
        self.now += seconds
        if fields is not None and self.backup is not None:
            self.backup = self.backup | {"checkedUtc": utc(self.now)} | fields
        self.write()
        return alerts.check(self.env)

    def bodies(self):
        return [data.decode() for _, data, _ in self.net.posts]

    def test_off_by_default_and_nothing_for_backups_off(self):
        self.assertFalse(alerts.load(self.env)["on"])
        self.assertTrue(alerts.load(self.env)["events"]["backup"])
        self.report(state="off", enabled=False, latestLocal="", latestUtc="", copies=0)
        self.turn_on()
        self.tick()
        self.tick(36 * 3600)
        self.assertEqual(self.net.posts, [])
        self.assertEqual(backup_alerts.problems(self.env, alerts.load(self.env), {}, []), {})

    def test_a_healthy_backup_stays_quiet(self):
        self.report()
        self.turn_on()
        self.tick()
        self.assertEqual(self.net.posts, [])

    def test_a_failed_backup_alerts_once_then_clears(self):
        self.report(state="failed")
        self.turn_on()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("Hub B (1998): the settings backup failed (scheduled for 03:00 node local time EST)", self.bodies()[0])
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.tick(state="saved")
        self.assertEqual(len(self.net.posts), 2)
        self.assertIn("Cleared: Hub B (1998): the settings backup failed", self.bodies()[1])

    def test_a_missed_backup_waits_for_the_window_then_alerts_and_clears(self):
        yesterday = {"latestLocal": "2025-12-31 03:15 EST", "latestUtc": "2025-12-31T08:15:00+00:00"}
        self.report(checkedLocal="2026-01-01 03:30 EST", **yesterday)
        self.turn_on()
        self.tick()
        self.assertEqual(self.net.posts, [])  # still inside the hour the timer is trying
        self.tick(checkedLocal="2026-01-01 04:10 EST")
        self.assertEqual(self.net.posts, [])  # the last window (:45) plus slack has not passed (75 min)
        self.tick(checkedLocal="2026-01-01 05:00 EST")
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("did not run at its 03:00 node local time EST", self.bodies()[0])
        self.assertIn("Last saved copy: 2025-12-31 03:15 EST", self.bodies()[0])
        self.assertNotIn("UTC", self.bodies()[0])
        self.tick(latestLocal="2026-01-01 05:10 EST", checkedLocal="2026-01-01 05:10 EST")
        self.assertIn("Cleared: Hub B (1998)", self.bodies()[-1])

    def test_a_late_hour_is_judged_across_midnight(self):
        self.report(hour=23, checkedLocal="2026-01-01 00:30 EST", latestLocal="2025-12-30 23:15 EST")
        self.turn_on()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("23:00 node local time", self.bodies()[0])

    def test_a_new_first_backup_is_not_missed_until_it_is_overdue(self):
        self.report(state="waiting", copies=0, latestLocal="", latestUtc="", checkedLocal="2026-01-01 07:00 EST")
        self.turn_on()
        self.tick()
        self.tick(12 * 3600)
        self.assertEqual(self.net.posts, [])
        self.tick(14 * 3600, checkedLocal="2026-01-02 08:00 EST")
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("No copy has been saved yet.", self.bodies()[0])

    def test_turning_backups_off_and_on_restarts_the_first_copy_wait(self):
        self.report(state="waiting", copies=0, latestLocal="", latestUtc="")
        self.turn_on()
        self.tick()
        self.tick(30 * 3600, state="off", enabled=False)
        self.tick(60, state="waiting", enabled=True, checkedLocal="2026-01-02 14:00 EST")
        self.assertEqual(self.net.posts, [])

    def test_a_backup_that_stopped_checking_in_is_named(self):
        self.report()
        self.turn_on()
        self.tick()
        self.now += 3 * 3600
        self.write()  # the node still reports, but its backup timer's check is old
        alerts.check(self.env)
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("has not checked in since 2026-01-01 07:00 EST", self.bodies()[0])

    def test_a_silent_node_gets_only_the_not_reporting_alert(self):
        self.report(state="failed")
        self.age = 20 * 60
        self.write()
        self.turn_on()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("not reporting", self.bodies()[0])
        self.assertNotIn("backup", self.bodies()[0])

    def test_the_master_is_judged_from_its_own_status(self):
        path = self.root / backup_alerts.MASTER_STATUS
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"state": "failed", "enabled": True, "hour": 4, "zone": "EST",
                                    "checkedUtc": utc(self.now), "checkedLocal": "2026-01-01 07:00 EST"}))
        self.report()
        self.turn_on()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("Hub A (1999): the settings backup failed (scheduled for 04:00", self.bodies()[0])

    def test_quiet_hours_hold_it_and_the_event_can_be_switched_off(self):
        self.report(state="failed")
        self.turn_on(quiet={"on": True, "start": "00:00", "end": "23:59"})
        self.tick()
        self.assertEqual(self.net.posts, [])
        alerts.save(self.env, {"quiet": {"on": False}}, "op")
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.tick(state="saved")
        alerts.save(self.env, {"events": {"backup": False}}, "op")
        self.tick(state="failed")
        self.assertEqual(len(self.net.posts), 2)  # cleared only; no new backup alert

    def test_reminders_use_the_existing_setting(self):
        self.report(state="failed")
        self.turn_on(thresholds={"reminderHours": 1})
        self.tick()
        self.tick(3600)
        self.assertEqual(len(self.net.posts), 2)
        self.assertIn("Still: Hub B (1998): the settings backup failed", self.bodies()[1])


    def test_a_failed_full_backup_alerts_even_with_settings_backups_off_and_clears(self):
        off = {"state": "off", "enabled": False, "keep": 7, "hour": 3, "copies": 0, "checkedUtc": "", "latestUtc": ""}
        full = {"state": "failed", "enabled": True, "hour": 4, "zone": "EST", "checkedUtc": utc(self.now),
                "checkedLocal": "2026-01-01 07:00 EST", "lastOkLocal": "2025-12-31 04:30 EST",
                "lastOkUtc": "2025-12-31T09:30:00+00:00"}
        self.backup = off | {"full": full}
        self.write()
        self.turn_on()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("Hub B (1998): the full backup failed (scheduled for 04:00 node local time EST)", self.bodies()[0])
        self.assertIn("Last full backup: 2025-12-31 04:30 EST", self.bodies()[0])
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.tick(full=dict(full, state="ok", lastOkUtc=utc(self.now), lastOkLocal="2026-01-01 07:00 EST"))
        self.assertIn("Cleared: Hub B (1998): the full backup failed", self.bodies()[-1])

    def test_full_backups_off_or_event_switch_off_raise_nothing(self):
        self.backup = {"state": "off", "enabled": False, "full": {"state": "off", "enabled": False}}
        self.write()
        self.turn_on()
        self.tick()
        self.assertEqual(self.net.posts, [])
        self.backup = {"state": "off", "enabled": False, "full": {"state": "failed", "enabled": True}}
        alerts.save(self.env, {"events": {"backup": False}}, "op")
        self.tick()
        self.assertEqual(self.net.posts, [])


if __name__ == "__main__":
    unittest.main()
