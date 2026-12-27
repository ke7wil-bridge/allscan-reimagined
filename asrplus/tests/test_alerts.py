#!/usr/bin/env python3
"""ASRPlus network alerts (off by default), offline.

Covers settings checks and secret handling, the timer switch, every alert kind
(not reporting, stale feed, capacity, refused callers, idle disconnects), one
notice per problem with a cleared notice, quiet hours, reminders, failed
delivery, test-send, each channel's message shape, and the CLI's web entry.
Documentation node numbers and addresses only.
Run: python3 asrplus/tests/test_alerts.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_alerts as alerts  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402

NOON = 1_767_268_800  # 2026-01-01 12:00 UTC
TELEGRAM = "123456789:" + "A" * 35


def load_cli():
    loader = importlib.machinery.SourceFileLoader("asrplus_alerts_cli", str(ROOT / "setup" / "asrplus-alerts"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakeTransport:
    def __init__(self):
        self.posts: list[tuple[str, bytes, dict]] = []
        self.mails: list = []
        self.fail: Exception | None = None

    def post(self, url, data, headers):
        if self.fail:
            raise self.fail
        self.posts.append((url, data, headers))
        return 200

    def mail(self, channel, message):
        if self.fail:
            raise self.fail
        self.mails.append((channel, message))


class Alerts(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / "etc/asrplus").mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "name": "Example Net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
            {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12"}]}))
        (self.root / capacity.ROLE).write_text("controller\n")
        (self.root / capnet.SETTINGS).write_text(json.dumps({"limit": 10, "nodes": ["hub-b", "hub-c"]}))
        self.now = NOON
        self.asterisk = "active"
        self.app_rpt: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.env = capnet.Env(self.root, clock=lambda: self.now, runner=self.runner)
        self.net = FakeTransport()
        self.env.alert_transport = self.net
        self.feed(0)
        self.members = {}
        self.member("hub-b", 0, connected=2)
        self.member("hub-c", 0, connected=2)

    def tearDown(self):
        self.temp.cleanup()

    def runner(self, command, **kwargs):
        if command[:3] == ["systemctl", "show", "asterisk.service"]:  # a read-only look, not a change
            return subprocess.CompletedProcess(command, 0, "ActiveState=" + self.asterisk + "\n", "")
        self.calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    def feed(self, age):
        path = self.root / alerts.MASTER_FEED
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"generatedEpoch": self.now - age}))

    def test_stale_alert_reads_the_key_the_status_service_writes(self):
        producer = (ROOT / "controller" / "asrplus-status").read_text()
        self.assertIn('"generatedEpoch": now', producer)
        self.feed(0)
        active, _ = alerts.problems(self.env, alerts.load(self.env))
        self.assertNotIn("stale:hub-a", active)

    def member(self, hub, age, connected=0, limit=10, refused=0, idle_at=None):
        self.members[hub] = (age, connected, limit, refused, idle_at)
        self.write_member(hub)

    def write_member(self, hub):
        age, connected, limit, refused, idle_at = self.members[hub]
        live = {"connected": connected, "exempt": 0, "limit": limit, "enforce": True,
                "refused24h": refused, "overLimit24h": 0, "available": True}
        node = {"phase": "installed", "live": live}
        if idle_at:
            node["idle"] = {"mode": "on", "live": {"mode": "on", "lastDisconnected":
                                                   {"node": "2001", "at": idle_at, "idleMinutes": 130}}}
        folder = self.env.remote_status
        folder.mkdir(parents=True, exist_ok=True)
        body = {"generated_epoch": self.now - age, "capacity": node}
        if self.app_rpt.get(hub):
            body["app_rpt"] = self.app_rpt[hub]
        if getattr(self, "self_update", {}).get(hub):
            body["asrplus_self_update"] = self.self_update[hub]
        (folder / f"{hub}.json").write_text(json.dumps(body))

    def rollout(self, nodes, run=True):
        folder = self.root / "var/lib/asrplus/update-manager"
        folder.mkdir(parents=True, exist_ok=True)
        entry = {"nodes": nodes}
        state = {"schema": 1, "run": entry if run else None, "history": [] if run else [entry]}
        (folder / "state.json").write_text(json.dumps(state))

    def turn_on(self, **extra):
        change = {"on": True, "channels": [{"type": "ntfy", "name": "Phone", "topic": "net-alerts"}]} | extra
        return alerts.save(self.env, change, "op")

    def bodies(self):
        return [data.decode() for _, data, _ in self.net.posts]

    def tick(self, seconds=60):
        self.now += seconds
        self.feed(0)
        for hub in self.members:
            self.write_member(hub)  # ages stay as set; the clock moves
        return alerts.check(self.env)

    # -- settings ------------------------------------------------------------
    def test_off_by_default_sends_nothing(self):
        view = alerts.overview(self.env)
        self.assertEqual((view["on"], view["channels"]), (False, []))
        self.assertEqual(alerts.check(self.env)["skipped"], "off")
        self.assertEqual(self.net.posts, [])
        self.assertFalse((self.root / alerts.SETTINGS).exists())

    def test_turning_on_needs_a_channel_and_starts_the_timer(self):
        with self.assertRaises(alerts.AlertsError):
            alerts.save(self.env, {"on": True})
        self.turn_on()
        self.assertEqual(self.calls[-1], ["systemctl", "enable", "--now", alerts.TIMER])
        self.assertEqual(os.stat(self.root / alerts.SETTINGS).st_mode & 0o777, 0o600)
        alerts.save(self.env, {"on": False})
        self.assertEqual(self.calls[-1], ["systemctl", "disable", "--now", alerts.TIMER])

    def test_bad_settings_are_refused(self):
        bad = [
            {"on": "yes"}, {"events": {"explode": True}}, {"thresholds": {"capacityPercent": 101}},
            {"thresholds": {"downMinutes": "5"}}, {"quiet": {"on": True, "start": "25:00"}},
            {"quiet": {"on": True, "start": "07:00", "end": "07:00"}},
            {"channels": [{"type": "sms"}]},
            {"channels": [{"type": "discord", "url": "http://discord.example/hook"}]},
            {"channels": [{"type": "slack", "url": "https://user:pw@hooks.example/x"}]},
            {"channels": [{"type": "ntfy", "topic": "bad topic"}]},
            {"channels": [{"type": "ntfy", "topic": "ok", "server": "file:///etc/passwd"}]},
            {"channels": [{"type": "telegram", "token": "nope", "chat": "1"}]},
            {"channels": [{"type": "email", "to": "a@example.com", "from": "b@example.com",
                           "host": "mail.example.com", "port": 25, "security": "none"}]},
            {"channels": [{"type": "email", "to": "a@example.com", "from": "b@example.com",
                           "host": "localhost", "port": 25, "security": "none"}]},
            {"channels": [{"type": "email", "to": "a@example.com\r\nBcc: c@example.com", "from": "b@example.com",
                           "host": "mail.example.com", "port": 587}]},
            {"channels": [{"type": "ntfy", "topic": "t"}] * 9},
        ]
        for change in bad:
            with self.assertRaises(alerts.AlertsError, msg=change):
                alerts.save(self.env, change)

    def test_secrets_are_never_shown_and_a_blank_keeps_the_saved_one(self):
        view = alerts.save(self.env, {"channels": [
            {"type": "telegram", "token": TELEGRAM, "chat": "-100123"},
            {"type": "discord", "url": "https://discord.example/api/webhooks/1/abc"},
            {"type": "email", "to": "a@example.com", "from": "b@example.com", "host": "localhost",
             "port": 465, "security": "ssl", "user": "relay", "password": "pw"}]})
        text = json.dumps(view)
        for secret in (TELEGRAM, "webhooks/1/abc", '"pw"'):
            self.assertNotIn(secret, text)
        telegram, discord, mail = view["channels"]
        self.assertTrue(telegram["tokenSet"] and discord["urlSet"] and mail["passwordSet"])
        self.assertEqual(discord["urlHost"], "discord.example")
        kept = [{"id": telegram["id"], "type": "telegram", "chat": "-100123", "name": "Group"},
                {"id": discord["id"], "type": "discord"},
                {"id": mail["id"], "type": "email", "to": "a@example.com", "from": "b@example.com",
                 "host": "localhost", "port": 465, "security": "ssl", "user": "relay"}]
        alerts.save(self.env, {"channels": kept})
        saved = alerts.load(self.env)["channels"]
        self.assertEqual([saved[0]["token"], saved[0]["name"], saved[1]["url"], saved[2]["password"]],
                         [TELEGRAM, "Group", "https://discord.example/api/webhooks/1/abc", "pw"])
        # A saved secret never moves to a channel of another type.
        with self.assertRaises(alerts.AlertsError):
            alerts.save(self.env, {"channels": [{"id": discord["id"], "type": "slack"}]})

    # -- watching ------------------------------------------------------------
    def test_a_silent_node_alerts_once_then_clears(self):
        self.turn_on()
        self.assertEqual(alerts.check(self.env)["sent"], 0)
        self.member("hub-b", 6 * 60)
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("Hub B (1998): not reporting", self.bodies()[0])
        self.assertEqual(self.net.posts[0][2]["Priority"], "high")
        self.tick()
        self.member("hub-b", 7 * 60)
        self.tick()
        self.assertEqual(len(self.net.posts), 1)  # no repeat
        self.member("hub-b", 0)
        self.tick()
        self.assertEqual(len(self.net.posts), 2)
        self.assertIn("Cleared: Hub B (1998): not reporting", self.bodies()[1])
        self.tick()
        self.assertEqual(len(self.net.posts), 2)

    def test_stale_master_feed_and_never_reported_nodes(self):
        self.turn_on()
        (self.env.remote_status / "hub-c.json").unlink()
        self.now += 60
        self.feed(11 * 60)
        alerts.check(self.env)
        body = self.bodies()[0]
        self.assertIn("Hub A (1999): dashboard status feed is stale", body)
        self.assertIn("Hub C (1997): not reporting (last report never reported)", body)

    def test_capacity_alert_has_a_margin_before_it_clears(self):
        self.turn_on()
        self.member("hub-c", 0, connected=9)
        self.tick()
        self.assertIn("Hub C (1997): 9 of 10 connected (90%)", self.bodies()[0])
        self.member("hub-c", 0, connected=8)  # 80 %: under the 85 % floor, so it clears
        self.tick()
        self.assertIn("Cleared: Hub C", self.bodies()[-1])
        self.member("hub-c", 0, connected=9)
        self.tick()
        count = len(self.net.posts)
        self.member("hub-c", 0, connected=8, limit=9)  # 88 %: inside the margin, stays on
        self.tick()
        self.assertEqual(len(self.net.posts), count)

    def test_capacity_is_judged_only_on_nodes_with_the_limit(self):
        self.turn_on()
        (self.root / capnet.SETTINGS).write_text(json.dumps({"limit": 10, "nodes": ["hub-b"]}))
        self.member("hub-c", 0, connected=10)
        self.tick()
        self.assertEqual(self.net.posts, [])

    def test_refused_and_idle_events_need_a_baseline_and_are_spaced(self):
        self.turn_on(events={"idle": True})
        self.member("hub-b", 0, refused=3, idle_at=NOON - 500)
        self.tick()
        self.assertEqual(self.net.posts, [])  # first sight is only a baseline
        self.member("hub-b", 0, refused=5, idle_at=self.now)
        self.tick()
        body = self.bodies()[0]
        self.assertIn("2 more caller(s) refused at the limit (5 in 24 h)", body)
        self.assertIn("idle station 2001 disconnected after 130 idle minutes", body)
        self.member("hub-b", 0, refused=6, idle_at=self.now)
        self.tick()
        self.assertEqual(len(self.net.posts), 1)  # within the hour
        self.member("hub-b", 0, refused=7, idle_at=self.now)
        self.tick(alerts.EVENT_GAP)
        self.assertEqual(len(self.net.posts), 2)

    def test_idle_events_are_off_by_default(self):
        self.turn_on()
        self.member("hub-b", 0, idle_at=NOON - 500)
        self.tick()
        self.member("hub-b", 0, idle_at=self.now)
        self.tick()
        self.assertEqual(self.net.posts, [])

    def test_app_rpt_down_alerts_once_and_clears_on_recovery(self):
        self.turn_on(events={"apprpt": True})
        self.app_rpt = {"hub-b": "running"}
        self.tick()
        self.assertEqual(self.net.posts, [])
        self.app_rpt = {"hub-b": "down"}
        self.tick()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)  # once, not every minute
        self.assertIn("Hub B (1998): its radio software (app_rpt) is not running", self.bodies()[0])
        self.assertEqual(self.net.posts[0][2]["Priority"], "high")
        self.app_rpt = {"hub-b": "running"}
        self.tick()
        self.assertEqual(len(self.net.posts), 2)
        self.assertIn("Cleared: Hub B (1998)", self.bodies()[1])
        self.tick()
        self.assertEqual(len(self.net.posts), 2)

    def test_app_rpt_down_on_the_master_itself(self):
        self.turn_on(events={"apprpt": True})
        self.tick()
        self.assertEqual(self.net.posts, [])
        self.asterisk = "inactive"
        self.tick()
        self.assertIn("Hub A (1999): its radio software (Asterisk/app_rpt) is not running", self.bodies()[0])
        self.asterisk = "active"
        self.tick()
        self.assertIn("Cleared: Hub A", self.bodies()[1])

    def test_update_failed_comes_from_the_update_record_and_clears(self):
        self.turn_on(events={"update": True})
        self.rollout([{"id": "hub-b", "state": "done"}, {"id": "hub-c", "state": "failed", "message": "disk full"}])
        self.tick()
        self.tick()
        self.assertEqual(len(self.net.posts), 1)
        self.assertIn("Hub C (1997): the last ASR update failed: disk full.", self.bodies()[0])
        self.assertNotIn("Hub B", self.bodies()[0])
        self.rollout([{"id": "hub-c", "state": "done"}], run=False)  # a newer good rollout
        self.tick()
        self.assertIn("Cleared: Hub C (1997)", self.bodies()[1])

    def test_a_failed_asrplus_self_update_counts(self):
        self.turn_on(events={"update": True})
        self.self_update = {"hub-b": {"result": "failed", "from": "0.4.0", "to": "0.5.0"}}
        self.tick()
        self.assertIn("Hub B (1998): its last ASRPlus self-update failed.", self.bodies()[0])

    def test_app_rpt_and_update_checks_are_off_by_default_and_send_nothing(self):
        self.turn_on()
        self.asterisk = "inactive"
        self.app_rpt = {"hub-b": "down"}
        self.self_update = {"hub-c": {"result": "failed"}}
        self.rollout([{"id": "hub-b", "state": "failed", "message": "x"}])
        self.tick()
        self.tick()
        self.assertEqual(self.net.posts, [])
        self.assertEqual(alerts.load(self.env)["events"]["apprpt"], False)
        self.assertEqual(alerts.load(self.env)["events"]["update"], False)

    def test_quiet_hours_hold_problems_until_they_end(self):
        self.turn_on(quiet={"on": True, "start": "11:00", "end": "13:00"})  # the clock starts at 12:00
        self.member("hub-b", 10 * 60)
        self.tick()
        self.member("hub-b", 0)  # back before quiet hours end: nobody is ever told
        self.tick()
        self.member("hub-c", 10 * 60)
        self.tick()
        self.assertEqual(self.net.posts, [])
        self.tick(3600)  # 13:03
        self.assertEqual(self.bodies(), ["Hub C (1997): not reporting (last report 10 min ago)."])
        overnight = {"quiet": {"on": True, "start": "22:00", "end": "07:00"}}
        self.assertTrue(alerts.quiet_now(overnight, NOON - 9 * 3600))
        self.assertFalse(alerts.quiet_now(overnight, NOON))

    def test_reminders_repeat_a_problem_that_stays(self):
        self.turn_on(thresholds={"reminderHours": 1})
        self.member("hub-b", 10 * 60)
        self.tick()
        self.member("hub-b", 20 * 60)
        self.tick(1800)
        self.assertEqual(len(self.net.posts), 1)
        self.member("hub-b", 90 * 60)
        self.tick(1800)
        self.assertIn("Still: Hub B (1998)", self.bodies()[1])

    def test_failed_delivery_is_tried_again_and_names_no_secret(self):
        alerts.save(self.env, {"on": True, "channels": [{"type": "telegram", "token": TELEGRAM, "chat": "42"}]})
        self.net.fail = urllib.error.URLError("api.telegram.org/bot" + TELEGRAM)
        self.member("hub-b", 10 * 60)
        result = self.tick()
        self.assertEqual(result["sent"], 0)
        view = alerts.overview(self.env)
        self.assertNotIn(TELEGRAM, json.dumps(view))
        self.assertIn("could not reach", view["channels"][0]["lastError"])
        self.net.fail = None
        self.tick()
        url, data, _ = self.net.posts[0]
        self.assertEqual(url, f"https://api.telegram.org/bot{TELEGRAM}/sendMessage")
        self.assertEqual(json.loads(data)["chat_id"], "42")

    def test_only_the_master_watches(self):
        self.turn_on()
        (self.root / capacity.ROLE).write_text("member\n")
        self.member("hub-b", 10 * 60)
        self.assertEqual(self.tick()["skipped"], "not the master")
        self.assertEqual(self.net.posts, [])

    # -- sending -------------------------------------------------------------
    def test_test_send_reaches_each_channel_type(self):
        alerts.save(self.env, {"channels": [
            {"type": "ntfy", "topic": "t1", "token": "tk"},
            {"type": "discord", "url": "https://discord.example/api/webhooks/1/abc"},
            {"type": "slack", "url": "https://hooks.example/services/x"},
            {"type": "email", "to": "a@example.com, b@example.com", "from": "net@example.com",
             "host": "smtp.example.com", "port": 587, "security": "starttls"},
            {"type": "telegram", "token": TELEGRAM, "chat": "@examplenet", "on": False}]})
        view = alerts.test(self.env)
        self.assertTrue(view["testOk"], view["message"])
        urls = [url for url, _, _ in self.net.posts]
        self.assertEqual(urls, ["https://ntfy.sh/t1", "https://discord.example/api/webhooks/1/abc",
                                "https://hooks.example/services/x"])
        self.assertEqual(self.net.posts[0][2]["Authorization"], "Bearer tk")
        self.assertEqual(json.loads(self.net.posts[1][1])["allowed_mentions"], {"parse": []})
        _, message = self.net.mails[0]
        self.assertEqual(message["To"], "a@example.com, b@example.com")
        self.assertIn("Test from the Example Net alerts page", message.get_content())
        self.assertEqual(view["history"][0]["title"], "Test alert")
        telegram = view["channels"][4]["id"]
        alerts.test(self.env, telegram)
        self.assertEqual(len(self.net.posts), 4)  # one channel, even while it is off
        with self.assertRaises(alerts.AlertsError):
            alerts.test(self.env, "00000000")

    def test_http_errors_are_reported_plainly(self):
        alerts.save(self.env, {"channels": [{"type": "slack", "url": "https://hooks.example/x"}]})
        self.net.fail = urllib.error.HTTPError("https://hooks.example/x", 403, "no", {}, None)
        self.addCleanup(self.net.fail.close)
        view = alerts.test(self.env)
        self.assertFalse(view["testOk"])
        self.assertIn("HTTP 403", view["message"])

    def test_mail_is_never_sent_unencrypted(self):
        channel = {"type": "email", "security": "none", "host": "localhost", "port": 25,
                   "to": ["a@example.com"], "from": "b@example.com"}
        self.env.alert_transport = alerts.Transport()
        self.assertIn("could not reach", alerts.send_one(self.env, channel, "t", ["x"]))

    def test_redirects_are_not_followed(self):
        handler = alerts._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example/"))

    # -- CLI -----------------------------------------------------------------
    def test_web_entry_checks_its_request_and_role(self):
        cli = load_cli()
        self.assertFalse(cli.web(self.env, '{"action": "save", "x": 1}')["ok"])
        self.assertFalse(cli.web(self.env, '{"action": "check"}')["ok"])
        result = cli.web(self.env, json.dumps({"action": "save", "actor": "op", "settings": {
            "channels": [{"type": "ntfy", "topic": "t"}], "on": True}}))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message"], "Saved. Alerts are on.")
        self.assertEqual(json.loads((self.root / alerts.SETTINGS).read_text())["changedBy"], "op")
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertEqual(cli.web(self.env, "{}")["error"], "Network alerts are managed on the master.")


if __name__ == "__main__":
    unittest.main()
