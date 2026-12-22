#!/usr/bin/env python3
"""ASRPlus report email delivery (off by default), offline.

Covers: off by default, settings checks and the timer switch, nothing old is
sent when it is turned on, one daily report per day at the chosen time (in the
recorder's time zone), the weekly summary, retries and giving up, only email
channels carry reports, the test report, and the CLI/web entry.
Documentation addresses only.
Run: python3 asrplus/tests/test_report_mail.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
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
import asrplus_report_mail as mail  # noqa: E402
from test_alerts import FakeTransport, load_cli  # noqa: E402

MAIL = {"type": "email", "name": "Ops mail", "to": "ops@example.com", "from": "asrplus@example.com",
        "host": "mail.example.com", "port": 465, "security": "ssl"}
PHONE = {"type": "ntfy", "name": "Phone", "topic": "net-alerts"}
DAY1 = dt.datetime(2026, 1, 1, 7, 5, tzinfo=dt.timezone.utc)  # a Thursday, just after 07:00


def epoch(value: dt.datetime) -> int:
    return int(value.timestamp())


class ReportMail(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / "etc/asrplus").mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "name": "Example Net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"}]}))
        (self.root / capacity.ROLE).write_text("controller\n")
        self.now = epoch(DAY1)
        self.calls: list[list[str]] = []
        self.env = capnet.Env(self.root, clock=lambda: self.now, runner=self.runner)
        self.net = FakeTransport()
        self.env.alert_transport = self.net
        folder = self.root / "var/lib/asrplus/reports"
        folder.mkdir(parents=True)
        self.db = sqlite3.connect(folder / "analytics.sqlite3")
        self.db.executescript("""
            CREATE TABLE reports (day TEXT PRIMARY KEY, generated_at TEXT, timezone TEXT, coverage_complete INTEGER,
              unique_connections INTEGER, peak INTEGER, keyups INTEGER, airtime_seconds REAL, critical_errors INTEGER,
              raw_json TEXT, imported_at TEXT);
            CREATE TABLE stations (day TEXT, hub TEXT, callsign TEXT, node_id TEXT, mode TEXT, direction TEXT,
              location TEXT, connected_seconds REAL, keyups INTEGER, airtime_seconds REAL);""")

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def runner(self, command, **kwargs):
        if command[:3] == ["systemctl", "show", "asterisk.service"]:  # a read-only look, not a change
            return subprocess.CompletedProcess(command, 0, "ActiveState=active\n", "")
        self.calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    def record(self, day, zone="UTC", complete=True, peak=5, keyups=40, airtime=3600.0):
        report = {"day": day, "timezone": zone, "summary": {
            "coverage_complete": complete, "unique_connections": 9, "peak": peak, "keyups": keyups,
            "airtime_seconds": airtime}, "coverage_notes": [] if complete else ["About 90 minutes were not recorded."],
            "hubs": [{"name": "Hub A", "node": "1999", "available": True, "peak": peak, "keyups": keyups,
                      "airtime_seconds": airtime}], "stations": [
            {"callsign": "W1AW", "keyups": 20, "airtime_seconds": 1800.0, "hub": "Hub A"},
            {"callsign": "K7ABC", "keyups": 5, "airtime_seconds": 300.0, "hub": "Hub A"},
            {"callsign": "Unidentified 12", "keyups": 9, "airtime_seconds": 9000.0, "hub": "Hub A"}]}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (day, "x", zone, int(complete), 9, peak, keyups, airtime, 0, json.dumps(report), "x"))
            self.db.execute("DELETE FROM stations WHERE day=?", (day,))
            for item in report["stations"]:
                self.db.execute("INSERT INTO stations VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (day, "Hub A", item["callsign"], "1", "ASL", "IN", "", 0, item["keyups"], item["airtime_seconds"]))

    def turn_on(self, reports=None, **extra):
        change = {"channels": [MAIL, PHONE], "reports": {"on": True} | (reports or {})} | extra
        return alerts.save(self.env, change, "op")

    def at(self, value: dt.datetime):
        self.now = epoch(value)
        return mail.check(self.env)

    # -- settings ------------------------------------------------------------
    def test_off_by_default_and_sends_nothing(self):
        self.record("2025-12-31")
        view = alerts.overview(self.env)
        self.assertFalse(view["reports"]["on"])
        self.assertEqual(mail.check(self.env)["skipped"], "off")
        self.assertEqual(self.net.mails, [])
        self.assertFalse((self.root / alerts.SETTINGS).exists())

    def test_turning_on_needs_an_email_channel_and_runs_the_timer(self):
        for change in ({"reports": {"on": True}}, {"channels": [PHONE], "reports": {"on": True}},
                       {"channels": [MAIL], "reports": {"on": True, "daily": False}},
                       {"channels": [MAIL], "reports": {"on": True, "time": "25:00"}},
                       {"channels": [MAIL], "reports": {"on": True, "weekday": 7}},
                       {"channels": [MAIL], "reports": {"on": True, "top": 26}},
                       {"channels": [MAIL], "reports": {"on": True, "channels": ["deadbeef"]}},
                       {"channels": [MAIL], "reports": {"unknown": 1}}, {"reports": "on"}):
            with self.assertRaises(alerts.AlertsError, msg=change):
                alerts.save(self.env, change)
        self.assertEqual(self.calls, [])
        self.turn_on()
        self.assertEqual(self.calls[-1], ["systemctl", "enable", "--now", alerts.TIMER])
        self.assertEqual(os.stat(self.root / alerts.SETTINGS).st_mode & 0o777, 0o600)
        alerts.save(self.env, {"reports": {"on": False}})
        self.assertEqual(self.calls[-1], ["systemctl", "disable", "--now", alerts.TIMER])

    def test_the_timer_stays_while_either_feature_is_on(self):
        self.turn_on(on=True)
        alerts.save(self.env, {"on": False})
        self.assertEqual(self.calls[-1][:2], ["systemctl", "enable"])
        alerts.save(self.env, {"on": True})
        alerts.save(self.env, {"reports": {"on": False}})
        self.assertEqual(self.calls[-1][:2], ["systemctl", "enable"])

    def test_picked_channels_are_kept_and_dropped_with_the_channel(self):
        view = alerts.save(self.env, {"channels": [MAIL, MAIL | {"name": "Second", "to": "b@example.com"}]})
        first, second = view["channels"]
        alerts.save(self.env, {"reports": {"on": True, "channels": [second["id"]]}})
        self.assertEqual([item["name"] for item in alerts.report_channels(alerts.load(self.env))], ["Second"])
        alerts.save(self.env, {"channels": [{"id": first["id"], "type": "email", "to": "ops@example.com",
                                             "from": "asrplus@example.com", "host": "mail.example.com", "port": 465,
                                             "security": "ssl"}]})
        # the picked channel is gone: reports fall back to every email channel that is on
        saved = alerts.load(self.env)
        self.assertEqual(saved["reports"]["channels"], [])
        self.assertEqual([item["id"] for item in alerts.report_channels(saved)], [first["id"]])

    # -- daily ---------------------------------------------------------------
    def test_nothing_old_is_sent_and_the_first_report_comes_the_next_morning(self):
        self.record("2025-12-31")
        self.turn_on()  # turned on Jan 1, 07:05, after the 07:00 send time
        self.assertEqual(mail.check(self.env)["sent"], 0)
        self.record("2026-01-01")
        self.assertEqual(self.at(DAY1 + dt.timedelta(hours=10))["sent"], 0)
        self.assertEqual(self.at(DAY1 + dt.timedelta(days=1, minutes=-6))["sent"], 0)
        self.assertEqual(self.at(DAY1 + dt.timedelta(days=1))["sent"], 1)
        self.assertEqual(len(self.net.mails), 1)
        self.assertEqual(self.net.posts, [])  # the phone channel never gets reports
        _, message = self.net.mails[0]
        self.assertEqual(message["Subject"], "Example Net: daily report for 2026-01-01")
        body = message.get_content()
        self.assertIn("Most connected at once: 5", body)
        self.assertIn("W1AW", body)
        self.assertLess(body.index("W1AW"), body.index("K7ABC"))
        self.assertNotIn("Unidentified", body)
        self.assertEqual(alerts.overview(self.env)["reportState"]["lastDaily"], "2026-01-01")

    def test_each_day_is_sent_once_and_missed_days_are_not_made_up(self):
        self.turn_on()
        self.record("2026-01-01")
        self.at(DAY1 + dt.timedelta(days=1))
        self.assertEqual(self.at(DAY1 + dt.timedelta(days=1, hours=6))["sent"], 0)
        self.record("2026-01-02")
        # the master was off for two days: only the newest finished day goes out
        self.assertEqual(self.at(DAY1 + dt.timedelta(days=4))["sent"], 0)  # no report for Jan 4 yet
        self.record("2026-01-04")
        self.assertEqual(self.at(DAY1 + dt.timedelta(days=4, minutes=20))["sent"], 1)  # retry finds it
        self.assertEqual([m["Subject"][-10:] for _, m in self.net.mails], ["2026-01-01", "2026-01-04"])

    def test_a_partial_day_is_flagged(self):
        self.turn_on()
        self.record("2026-01-01", complete=False)
        self.at(DAY1 + dt.timedelta(days=1))
        body = self.net.mails[0][1].get_content()
        self.assertIn("part of this day was not recorded", body)
        self.assertIn("About 90 minutes", body)

    def test_the_send_time_follows_the_recorders_time_zone(self):
        # 07:05 UTC is 01:05 in Chicago, so Dec 31 is still waiting for its 07:00 (13:00 UTC) send time
        self.record("2025-12-31", zone="America/Chicago")
        self.turn_on({"time": "07:00"})
        self.assertEqual(self.at(dt.datetime(2026, 1, 1, 12, 59, tzinfo=dt.timezone.utc))["sent"], 0)
        self.assertEqual(self.at(dt.datetime(2026, 1, 1, 13, 0, tzinfo=dt.timezone.utc))["sent"], 1)
        self.assertIn("2025-12-31", self.net.mails[0][1]["Subject"])

    def test_a_failed_send_is_retried_then_given_up_once(self):
        self.turn_on()
        self.record("2026-01-01")
        self.net.fail = OSError("down")
        start = DAY1 + dt.timedelta(days=1)
        self.assertEqual(self.at(start)["sent"], 0)
        self.assertEqual(self.at(start + dt.timedelta(minutes=5))["sent"], 0)  # not retried yet
        self.assertEqual(self.net.mails, [])
        self.net.fail = None
        self.assertEqual(self.at(start + dt.timedelta(minutes=15))["sent"], 1)
        self.assertEqual(len(self.net.mails), 1)
        # a report that never goes out is given up after eight tries, with one note
        self.record("2026-01-02")
        self.net.fail = OSError("down")
        step = DAY1 + dt.timedelta(days=2)
        for index in range(12):
            self.at(step + dt.timedelta(minutes=15 * index))
        failures = [item for item in alerts.overview(self.env)["history"] if "could not be sent" in item["title"]]
        self.assertEqual(len(failures), 1)
        self.assertEqual(alerts.overview(self.env)["reportState"]["lastDaily"], "2026-01-02")

    def test_a_missing_report_is_given_up_after_the_retries(self):
        self.turn_on()
        start = DAY1 + dt.timedelta(days=1)
        for index in range(10):
            self.at(start + dt.timedelta(minutes=15 * index))
        self.assertEqual(self.net.mails, [])
        history = alerts.overview(self.env)["history"]
        self.assertEqual(len(history), 1)
        self.assertIn("no report was recorded", json.dumps(history))

    def test_no_database_yet_sends_nothing(self):
        self.db.close()
        (self.root / mail.REPORTS_DB).unlink()
        self.turn_on()
        self.assertEqual(self.at(DAY1 + dt.timedelta(days=1))["skipped"], "no report database yet")
        self.db = sqlite3.connect(":memory:")

    # -- weekly --------------------------------------------------------------
    def test_the_weekly_summary_covers_the_seven_days_before_the_chosen_day(self):
        self.now = epoch(dt.datetime(2026, 1, 6, 9, 0, tzinfo=dt.timezone.utc))
        self.turn_on({"daily": False, "weekly": True, "weekday": 0})  # Mondays
        for number in range(5, 12):  # Jan 5 (Mon) .. Jan 11 (Sun)
            self.record(f"2026-01-{number:02d}", peak=number, keyups=10)
        monday = dt.datetime(2026, 1, 12, 7, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(self.at(monday - dt.timedelta(minutes=1))["sent"], 0)
        self.assertEqual(self.at(monday)["sent"], 1)
        self.assertEqual(self.at(monday + dt.timedelta(hours=3))["sent"], 0)
        subject = self.net.mails[0][1]["Subject"]
        body = self.net.mails[0][1].get_content()
        self.assertEqual(subject, "Example Net: weekly report for the week ending 2026-01-11")
        self.assertIn("Days recorded: 7 of 7", body)
        self.assertIn("Transmissions (keyups): 70", body)
        self.assertIn("Most connected at once: 11", body)
        self.assertIn("Different stations heard: 2", body)
        self.assertNotIn("Unidentified", body)
        self.assertEqual(alerts.overview(self.env)["reportState"]["lastWeekly"], "2026-01-11")

    # -- test + entry points -------------------------------------------------
    def test_the_test_report_uses_the_newest_report_and_never_the_phone(self):
        self.turn_on()
        result = mail.test(self.env)
        self.assertTrue(result["testOk"])
        self.assertIn("No daily report has been recorded yet", self.net.mails[0][1].get_content())
        self.record("2026-01-01")
        mail.test(self.env)
        self.assertIn("This is a test", self.net.mails[1][1].get_content())
        self.assertIn("W1AW", self.net.mails[1][1].get_content())
        self.assertEqual(self.net.posts, [])
        self.assertEqual(alerts.overview(self.env)["reportState"]["lastDaily"], "")  # a test is not a report
        self.net.fail = OSError("down")
        self.assertFalse(mail.test(self.env)["testOk"])

    def test_the_cli_and_web_entry(self):
        cli = load_cli()
        answer = cli.web(self.env, json.dumps({"action": "save", "settings": {"channels": [MAIL]}}))
        self.assertTrue(answer["ok"])
        answer = cli.web(self.env, json.dumps({"action": "save", "settings": {"reports": {"on": True}}}))
        self.assertTrue(answer["reports"]["on"])
        answer = cli.web(self.env, json.dumps({"action": "reporttest"}))
        self.assertTrue(answer["ok"] and answer["testOk"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "reporttest", "extra": 1}))["ok"])
        member = capnet.Env(self.root / "elsewhere")
        self.assertFalse(cli.web(member, json.dumps({"action": "reporttest"}))["ok"])


if __name__ == "__main__":
    unittest.main()
