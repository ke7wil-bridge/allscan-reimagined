#!/usr/bin/env python3
"""ASRPlus schedule control (off by default), offline.

Covers the switch (master file and each member's signed setting), what a node
lets the master touch (its own list only), pausing and resuming cron files
without losing anything, timer operations, the signed command to a member, the
agent's gates, and refusal of bad input. Documentation node numbers only.
Run: python3 asrplus/tests/test_schedules.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
import asrplus_schedules as schedules  # noqa: E402
from asrplus_command_integrity import sign_command  # noqa: E402

PHP = shutil.which("php")
KEY = bytes.fromhex("ab" * 32)
CRON_FILE = "# Monday net\nSHELL=/bin/sh\n0 18 * * 1 root /bin/true\n\n# keep\n30 18 * * 1 root /bin/true\n"


def load(name: str, path: str):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakeSystemd:
    def __init__(self):
        self.calls: list[list[str]] = []
        self.fail = False
        self.units = {"example.timer": "enabled"}

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if command[1] == "show":
            unit = command[-1]
            if unit not in self.units:
                return subprocess.CompletedProcess(command, 1, "", "")
            out = (f"UnitFileState={self.units[unit]}\nActiveState=active\n"
                   "NextElapseUSecRealtime=Sat 2026-12-19 15:00:00 UTC\nLastTriggerUSec=n/a\n")
            return subprocess.CompletedProcess(command, 0, out, "")
        if command[1] == "list-unit-files":
            rows = "example.timer enabled enabled\nasrplus-agent.timer enabled enabled\nother.timer disabled disabled\n"
            return subprocess.CompletedProcess(command, 0, rows, "")
        return subprocess.CompletedProcess(command, 1 if self.fail else 0, "", "")


class Schedules(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / "etc/cron.d").mkdir(parents=True)
        (self.root / "etc/cron.d/monday-net").write_text(CRON_FILE)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
            {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12", "actions": ["connect", "disconnect"]}]}))
        self.write_keys(("hub-b", "hub-c"))
        (self.root / capacity.ROLE).write_text("controller\n")
        self.systemd = FakeSystemd()
        self.env = capnet.Env(self.root, runner=self.systemd)

    def write_keys(self, hubs):
        folder = self.root / "etc/asrplus/keys"
        folder.mkdir(parents=True)
        entries = {}
        for hub in hubs:
            key = folder / f"{hub}.key"
            key.write_text(KEY.hex() + "\n")
            key.chmod(0o600)
            entries[hub] = {"keyFile": str(key), "keyId": f"{hub}-1", "mode": "required"}
        (self.root / "etc/asrplus/command-integrity.json").write_text(json.dumps({"hubs": entries}))

    def tearDown(self):
        self.temp.cleanup()

    def listed(self):
        schedules.allow_schedule(self.env, "monday-net", "monday-net")
        schedules.allow_timer(self.env, "example.timer")

    def setting(self, hub):
        return store.read(hub, self.env.policy).get("settings", {}).get("scheduleControl")

    def report(self, hub="hub-b", **extra):
        facts = {"schedules": [{"name": "monday-net", "state": "active", "jobs": 2}],
                 "timers": [{"unit": "example.timer", "enabled": True, "active": True, "found": True,
                             "next": "soon", "last": ""}], "problem": ""} | extra
        path = self.env.remote_status
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{hub}.json").write_text(json.dumps({"generated_epoch": int(self.env.clock()), "scheduleControl": facts}))

    def queued(self, hub="hub-b"):
        folder = self.env.queue / hub
        return [json.loads(item.read_text()) for item in folder.glob("*.json")] if folder.is_dir() else []

    # ----------------------------------------------------------- the master

    def test_off_by_default_and_nothing_is_sent_or_listed(self):
        view = schedules.overview(self.env)
        self.assertEqual(view["on"], False)
        self.assertTrue(all(node["scheduleControl"] is None for node in view["nodes"]))
        self.assertEqual([self.setting("hub-b"), self.setting("hub-c")], [None, None])
        with self.assertRaises(schedules.CronError):
            schedules.act(self.env, "hub-a", "schedule", "monday-net", "pause")
        self.assertEqual(self.systemd.calls, [])

    def test_turning_on_signs_each_member_setting_and_off_revokes_it(self):
        self.assertTrue(schedules.save(self.env, on=True, actor="op")["on"])
        self.assertEqual([self.setting("hub-b"), self.setting("hub-c")], [1, 1])
        self.assertEqual(next(n for n in schedules.overview(self.env)["nodes"] if n["id"] == "hub-c")["allowed"], False)
        schedules.save(self.env, on=False)
        self.assertEqual([self.setting("hub-b"), self.setting("hub-c")], [0, 0])

    def test_turning_off_an_untouched_network_changes_nothing(self):
        schedules.save(self.env, on=False)
        self.assertEqual([self.setting("hub-b"), self.setting("hub-c")], [None, None])

    def test_switch_must_be_a_boolean(self):
        for bad in (None, "yes", 1):
            with self.assertRaises(schedules.CronError):
                schedules.save(self.env, on=bad)

    def test_master_node_is_changed_directly_and_a_pause_is_undone_exactly(self):
        self.listed()
        schedules.save(self.env, on=True)
        view = schedules.act(self.env, "hub-a", "schedule", "monday-net", "pause", "op")
        text = (self.root / "etc/cron.d/monday-net").read_text()
        self.assertIn("#asrplus-paused# 0 18 * * 1 root /bin/true\n", text)
        self.assertIn("SHELL=/bin/sh\n", text)
        self.assertNotIn("#asrplus-paused# #", text)
        self.assertEqual(view["nodes"][0]["scheduleControl"]["schedules"][0]["state"], "paused")
        schedules.act(self.env, "hub-a", "schedule", "monday-net", "pause")  # again: no change
        self.assertEqual((self.root / "etc/cron.d/monday-net").read_text().count("#asrplus-paused#"), 2)
        schedules.act(self.env, "hub-a", "schedule", "monday-net", "resume")
        self.assertEqual((self.root / "etc/cron.d/monday-net").read_text(), CRON_FILE)

    def test_a_member_gets_one_signed_command_and_only_for_what_it_reported(self):
        self.listed()
        schedules.save(self.env, on=True)
        with self.assertRaisesRegex(schedules.CronError, "has not listed"):
            schedules.act(self.env, "hub-b", "schedule", "monday-net", "pause")
        self.assertEqual(self.queued(), [])
        self.report()
        result = schedules.act(self.env, "hub-b", "schedule", "monday-net", "pause", "op")
        [command] = self.queued()
        self.assertEqual((command["action"], command["kind"], command["name"], command["op"], command["hub"]),
                         ("schedule-set", "schedule", "monday-net", "pause", "hub-b"))
        self.assertIn("signature", command)
        self.assertIn("Hub B", result["message"])
        with self.assertRaisesRegex(schedules.CronError, "does not accept"):
            self.report("hub-c")
            schedules.act(self.env, "hub-c", "schedule", "monday-net", "pause")
        self.assertEqual(self.queued("hub-c"), [])

    def test_bad_requests_are_refused_before_anything_is_queued(self):
        self.listed()
        schedules.save(self.env, on=True)
        self.report()
        for args in (("hub-b", "schedule", "monday-net", "enable"), ("hub-b", "timer", "example.timer", "wipe"),
                     ("hub-b", "other", "x", "pause"), ("hub-b", "schedule", "../etc", "pause"),
                     ("hub-b", "timer", "ssh.service", "disable"), ("hub-z", "schedule", "monday-net", "pause"),
                     ("hub-b", "schedule", None, "pause"), ("hub-b", "timer", "a b.timer", "disable")):
            with self.assertRaises(schedules.CronError, msg=args):
                schedules.act(self.env, *args)
        self.assertEqual(self.queued(), [])

    def test_a_members_report_is_cut_down_to_what_the_page_shows(self):
        facts = schedules.clean_facts({
            "schedules": [{"name": "ok-name", "state": "paused", "jobs": 2}, {"name": "Bad Name", "state": "paused"},
                          {"name": "x", "state": "weird"}] + [{"name": f"s{i}", "state": "active", "jobs": 1} for i in range(40)],
            "timers": [{"unit": "a.timer", "enabled": True, "next": "<script>x</script>", "extra": 1},
                       {"unit": "asrplus-agent.timer", "enabled": True}, {"unit": "bad;rm.timer"}, "x"],
            "problem": "bad <b>"})
        self.assertEqual(len(facts["schedules"]), schedules.MOST)
        self.assertEqual([row["unit"] for row in facts["timers"]], ["a.timer"])
        self.assertNotIn("<", json.dumps(facts))
        self.assertIsNone(schedules.clean_facts("x"))

    # ---------------------------------------------------------------- a node

    def test_only_listed_things_can_be_touched(self):
        with self.assertRaisesRegex(schedules.CronError, "does not list"):
            schedules.apply(self.env, "schedule", "monday-net", "pause")
        with self.assertRaisesRegex(schedules.CronError, "does not list"):
            schedules.apply(self.env, "timer", "example.timer", "disable")
        self.assertEqual(self.systemd.calls, [])
        self.assertEqual((self.root / "etc/cron.d/monday-net").read_text(), CRON_FILE)

    def test_timer_operations_use_fixed_systemctl_arguments(self):
        self.listed()
        for op, expected in {"enable": ["enable", "--now"], "disable": ["disable", "--now"],
                             "pause": ["stop"], "resume": ["start"]}.items():
            self.systemd.calls.clear()
            self.assertTrue(schedules.apply(self.env, "timer", "example.timer", op)["ok"])
            self.assertEqual(self.systemd.calls, [["systemctl", *expected, "--", "example.timer"]])
        self.systemd.fail = True
        with self.assertRaisesRegex(schedules.CronError, "could not disable"):
            schedules.apply(self.env, "timer", "example.timer", "disable")

    def test_the_timers_that_keep_a_node_reachable_can_never_be_listed(self):
        for unit in ("asrplus-agent.timer", "asrplus-puller.timer", "asrplus-capacity-apply.timer",
                     "asrplus-update-manager.timer"):
            with self.assertRaises(schedules.CronError):
                schedules.allow_timer(self.env, unit)
        (self.root / schedules.ALLOW_LIST).write_text(json.dumps(
            {"schedules": {}, "timers": ["asrplus-agent.timer", "example.timer"]}))
        self.assertEqual(schedules.status(self.env)["timers"][0]["unit"], "example.timer")
        self.assertEqual(len(schedules.status(self.env)["timers"]), 1)

    def test_status_reports_state_next_run_and_missing_things(self):
        self.listed()
        schedules.allow_timer(self.env, "gone.timer")
        result = schedules.status(self.env)
        self.assertEqual(result["schedules"], [{"name": "monday-net", "state": "active", "jobs": 2}])
        self.assertEqual(result["timers"][0]["next"], "Sat 2026-12-19 15:00:00 UTC")
        self.assertFalse(result["timers"][1]["found"])
        self.assertIn("gone.timer", result["problem"])

    def test_a_schedule_must_be_a_plain_file_directly_in_cron_d(self):
        outside = self.root / "outside"
        outside.write_text("0 * * * * root /bin/true\n")
        (self.root / "etc/cron.d/link").symlink_to(outside)
        (self.root / "etc/cron.d/sub").mkdir()
        for file in ("link", "sub", "missing"):
            with self.assertRaises(schedules.CronError, msg=file):
                schedules.allow_schedule(self.env, "x", file)
        for name, file in (("Bad", "monday-net"), ("ok", "../outside"), ("ok", "a.b"), ("", "monday-net")):
            with self.assertRaises(schedules.CronError, msg=(name, file)):
                schedules.allow_schedule(self.env, name, file)
        (self.root / schedules.ALLOW_LIST).write_text(json.dumps({"schedules": {"evil": "../outside"}, "timers": []}))
        self.assertEqual(schedules.status(self.env)["schedules"], [])

    def test_suggest_and_forget(self):
        self.assertEqual(schedules.suggest(self.env), {"files": ["monday-net"], "timers": ["example.timer", "other.timer"]})
        self.listed()
        self.assertEqual(schedules.suggest(self.env), {"files": [], "timers": ["other.timer"]})
        schedules.forget(self.env, "monday-net")
        schedules.forget(self.env, "example.timer")
        self.assertEqual(schedules.status(self.env)["schedules"] + schedules.status(self.env)["timers"], [])

    def test_root_unit_does_one_request_and_the_agent_reads_the_result(self):
        self.listed()
        env = self.env

        def start():
            schedules.run_pending(env)
        result = schedules.delegate(env, "schedule", "monday-net", "pause", start)
        self.assertEqual((result["ok"], result["message"]), (True, "Schedule monday-net is now paused."))
        self.assertFalse(env.path(schedules.REQUEST).exists() or env.path(schedules.RESULT).exists())
        self.assertFalse(schedules.delegate(env, "schedule", "other", "pause", start)["ok"])
        self.assertEqual(schedules.delegate(env, "schedule", "monday-net", "resume", lambda: None)["exitCode"], 75)
        self.assertEqual(schedules.delegate(env, "timer", "example.timer", "format", start)["exitCode"], 2)
        # A result left by an older request never counts.
        env.path(schedules.RESULT).write_text(json.dumps({"id": "0" * 16, "ok": True, "message": "old"}))
        self.assertEqual(schedules.delegate(env, "schedule", "monday-net", "resume", lambda: None)["exitCode"], 75)

    # ------------------------------------------------------------ timed pauses

    def at(self, seconds: int):
        """This node, that many seconds after a fixed start."""
        return capnet.Env(self.root, clock=lambda: 1_800_000_000 + seconds, runner=self.systemd)

    def resume_timer(self):
        return [call[1] for call in self.systemd.calls if call[-1] == schedules.RESUME_TIMER]

    def cron_text(self):
        return (self.root / "etc/cron.d/monday-net").read_text()

    def test_a_timed_pause_ends_by_itself_and_the_check_runs_only_while_waiting(self):
        self.listed()
        result = schedules.apply(self.at(0), "schedule", "monday-net", "pause-60")
        self.assertEqual(result["message"], "Schedule monday-net is now paused for 1 hour.")
        self.assertEqual(schedules.status(self.at(1))["schedules"][0]["until"], 1_800_003_600)
        self.assertEqual(schedules.resume_due(self.at(3599)), 0)
        self.assertIn("#asrplus-paused#", self.cron_text())
        self.assertEqual(schedules.resume_due(self.at(3600)), 0)
        self.assertEqual(self.cron_text(), CRON_FILE)
        self.assertFalse(self.env.path(schedules.UNTIL).exists())
        self.assertNotIn("until", schedules.status(self.env)["schedules"][0])
        self.assertEqual((self.resume_timer()[0], self.resume_timer()[-1]), ("enable", "disable"))

    def test_resuming_or_pausing_again_replaces_the_end(self):
        self.listed()
        schedules.apply(self.at(0), "schedule", "monday-net", "pause-30")
        schedules.apply(self.at(60), "schedule", "monday-net", "pause-240")
        schedules.resume_due(self.at(1800))
        self.assertIn("#asrplus-paused#", self.cron_text())  # the longer pause counts
        schedules.apply(self.at(1900), "schedule", "monday-net", "pause")  # now until resumed by hand
        schedules.resume_due(self.at(90_000))
        self.assertIn("#asrplus-paused#", self.cron_text())
        schedules.apply(self.at(90_001), "schedule", "monday-net", "pause-30")
        schedules.apply(self.at(90_002), "schedule", "monday-net", "resume")
        self.assertEqual(self.cron_text(), CRON_FILE)
        self.assertFalse(self.env.path(schedules.UNTIL).exists())

    def test_a_timed_timer_pause_starts_it_again_unless_it_was_disabled_since(self):
        self.listed()
        for state, starts in (("enabled", 1), ("disabled", 0)):
            self.systemd.units["example.timer"] = "enabled"
            schedules.apply(self.at(0), "timer", "example.timer", "pause-30")
            self.systemd.units["example.timer"] = state
            self.systemd.calls.clear()
            self.assertEqual(schedules.resume_due(self.at(1800)), 0)
            self.assertEqual(self.systemd.calls.count(["systemctl", "start", "--", "example.timer"]), starts)
        with self.assertRaisesRegex(schedules.CronError, "is disabled"):
            schedules.apply(self.at(0), "timer", "example.timer", "pause-30")

    def test_nothing_is_paused_when_the_automatic_resume_cannot_start(self):
        self.listed()
        self.systemd.fail = True
        with self.assertRaisesRegex(schedules.CronError, "nothing was paused"):
            schedules.apply(self.at(0), "schedule", "monday-net", "pause-60")
        self.assertEqual(self.cron_text(), CRON_FILE)
        self.assertFalse(self.env.path(schedules.UNTIL).exists())

    def test_a_failed_resume_is_retried_for_a_day_and_resume_all_ends_it_early(self):
        self.listed()
        schedules.apply(self.at(0), "schedule", "monday-net", "pause-30")
        cron = self.root / "etc/cron.d/monday-net"
        saved = cron.read_text()
        cron.unlink()
        self.assertEqual(schedules.resume_due(self.at(1800)), 1)
        cron.write_text(saved)
        self.assertEqual(schedules.resume_due(self.at(1860)), 0)
        self.assertEqual(self.cron_text(), CRON_FILE)
        schedules.apply(self.at(0), "schedule", "monday-net", "pause-1440")
        self.assertEqual(schedules.resume_due(self.at(5), early=True), 0)
        self.assertEqual(self.cron_text(), CRON_FILE)
        schedules.apply(self.at(0), "schedule", "monday-net", "pause-30")
        cron.unlink()
        self.assertEqual(schedules.resume_due(self.at(1800 + schedules.GIVE_UP)), 1)
        self.assertFalse(self.env.path(schedules.UNTIL).exists())

    def test_a_member_without_timed_pauses_is_never_sent_one(self):
        schedules.save(self.env, on=True)
        self.report()
        with self.assertRaisesRegex(schedules.CronError, "needs a newer ASRPlus"):
            schedules.act(self.env, "hub-b", "schedule", "monday-net", "pause-60")
        self.assertEqual(self.queued(), [])
        self.report(timed=True)
        schedules.act(self.env, "hub-b", "schedule", "monday-net", "pause-60")
        self.assertEqual(self.queued()[0]["op"], "pause-60")
        with self.assertRaises(schedules.CronError):
            schedules.act(self.env, "hub-b", "schedule", "monday-net", "pause-61")

    # ----------------------------------------------------- agent and endpoint

    def agent(self, on: bool):
        agent = load("asrplus_agent_schedules", "member/asrplus-agent")
        agent.active_policy = lambda config: {"settings": {"scheduleControl": 1 if on else 0}}
        agent.collect = lambda config: {}
        return agent

    def command(self, **extra):
        payload = {"id": os.urandom(16).hex(), "hub": "hub-b", "localNode": "1998", "action": "schedule-set",
                   "kind": "schedule", "name": "monday-net", "op": "pause"} | extra
        return sign_command(payload, KEY, "hub-b-1")

    def agent_config(self):
        key = self.root / "agent.key"
        key.write_text("ab" * 32)
        key.chmod(0o600)
        return {"hub": "hub-b", "node": "1998", "commandLedger": str(self.root / "ledger/executed.json"),
                "commandIntegrity": {"keyFile": str(key), "keyId": "hub-b-1", "mode": "required"}}

    def test_agent_refuses_while_off_and_does_it_through_the_root_unit_while_on(self):
        self.listed()
        for on, expect in ((False, "off on this node"), (True, "paused")):
            agent = self.agent(on)
            os.environ["ASRPLUS_ROOT"] = str(self.root)
            try:
                started = []
                real = subprocess.run
                subprocess.run = lambda cmd, **kw: (started.append(cmd), schedules.run_pending(self.env),
                                                    subprocess.CompletedProcess(cmd, 0, "", ""))[2]
                try:
                    ack = agent.execute_once(self.agent_config(), self.command())
                finally:
                    subprocess.run = real
            finally:
                os.environ.pop("ASRPLUS_ROOT")
            self.assertEqual(ack["ok"], on)
            self.assertIn(expect, ack["message"])
            self.assertEqual(started, [["systemctl", "start", "asrplus-schedules-apply.service"]] if on else [])
        self.assertIn("#asrplus-paused#", (self.root / "etc/cron.d/monday-net").read_text())

    def test_agent_needs_a_signed_command_and_its_own_identity_and_reports_only_while_on(self):
        agent = self.agent(False)
        self.assertEqual(agent.schedule_facts(self.agent_config()), {})
        ack = agent.execute_once(self.agent_config(), self.command(hub="hub-b", localNode="1998"))
        self.assertFalse(ack["ok"])
        config = self.agent_config() | {"allowedActions": ["connect"]}
        self.assertIn("not installed", self.agent(True).schedule_set(config, self.command())["message"])

    def test_endpoint_keeps_only_the_cleaned_report(self):
        endpoint = load("asrplus_endpoint_schedules", "controller/asrplus-remote-endpoint")
        facts = endpoint.update_facts({"scheduleControl": {"schedules": [{"name": "ok", "state": "active", "jobs": 1,
                                                                          "evil": "x"}], "timers": [], "problem": ""}})
        self.assertEqual(facts["scheduleControl"]["schedules"], [{"name": "ok", "state": "active", "jobs": 1}])
        self.assertNotIn("scheduleControl", endpoint.update_facts({"scheduleControl": "x"}))
        self.assertNotIn("scheduleControl", endpoint.update_facts({}))

    def test_schedule_set_is_never_a_request_the_control_helper_takes(self):
        control = load("asrplus_control_schedules", "controller/asrplus-control")
        self.assertNotIn("schedule-set", control.REQUEST_ACTIONS)

    # ------------------------------------------------------------------- cli

    def test_web_requests_are_validated(self):
        cli = load("asrplus_schedules_cli", "setup/asrplus-schedules")
        self.assertFalse(cli.web(self.env, "[]")["ok"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "save", "on": True, "extra": 1}))["ok"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "wipe"}))["ok"])
        self.assertTrue(cli.web(self.env, json.dumps({"action": "save", "on": True, "actor": "op"}))["on"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "act", "node": "hub-a", "kind": "timer",
                                                       "name": "nope.timer", "op": "pause"}))["ok"])
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertIn("master", cli.web(self.env, "{}")["error"])

    def test_policy_and_actions_knowledge(self):
        import asrplus_network
        import asrplus_policy
        self.assertEqual(asrplus_policy.SETTINGS["scheduleControl"], (int, 0, 1, 0))
        self.assertIn("schedule-set", asrplus_network.CONTROL_ACTIONS)

    @unittest.skipUnless(PHP, "php is not installed")
    def test_php_syntax(self):
        for name in ("index.php", "api.php"):
            result = subprocess.run([PHP, "-l", str(ROOT / "web" / "schedules" / name)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
