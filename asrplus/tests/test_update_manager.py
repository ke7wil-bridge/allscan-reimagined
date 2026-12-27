#!/usr/bin/env python3
"""ASRPlus Update Manager, offline: node order, fast check, rolling run, holds.

No network, systemd or real updater: the release lookup, the master's own
updater and the member's updater are fakes, and members' answers are written
where the puller would store them. Documentation node numbers only.
Run: python3 asrplus/tests/test_update_manager.py
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
import asrplus_update_broker_client as broker  # noqa: E402
import asrplus_update_executor as executor  # noqa: E402
import asrplus_update_manager as manager  # noqa: E402
from asrplus_command_integrity import IntegrityError, verify_command  # noqa: E402

KEY = bytes.fromhex("ab" * 32)
SHA = "c" * 64
NETWORK = {"schema": 1, "networkId": "example-net", "hubs": [
    {"id": "master", "node": "1999", "label": "Master", "controller": True},
    {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
    {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12"}]}


class Clock:
    def __init__(self, value=1_800_000_000):
        self.value = value

    def __call__(self):
        return self.value


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.clock = Clock()
        (self.base / "etc/allscan-reimagined").mkdir(parents=True)
        (self.base / "etc/allscan-reimagined/asrplus-network.json").write_text(json.dumps(NETWORK))
        keys = self.base / "keys"
        keys.mkdir()
        hubs = {}
        for hub in ("hub-b", "hub-c"):
            (keys / f"{hub}.key").write_text(KEY.hex() + "\n")
            os.chmod(keys / f"{hub}.key", 0o600)
            hubs[hub] = {"keyFile": str(keys / f"{hub}.key"), "keyId": f"{hub}-k1", "mode": "required"}
        (self.base / "etc/asrplus").mkdir(parents=True)
        (self.base / "etc/asrplus/command-integrity.json").write_text(json.dumps({"hubs": hubs}))
        api = self.base / "opt/allscan-reimagined/current/server/asr-api.php"
        api.parent.mkdir(parents=True)
        self.set_master_version("1.2.0")
        self.lookups = 0
        self.local_calls = []
        self.systemctl = []
        self.env = self.make_env()

    def make_env(self):
        env = manager.Env(self.base, clock=self.clock, system=False)

        def lookup():
            self.lookups += 1
            return {"version": "1.3.0", "sha256": SHA}

        def local(arguments, stdin):
            self.local_calls.append((arguments, stdin))
            if arguments == ["--queue-update"]:
                return {"ok": True, "jobId": "20260101-000000-abcdef01", "state": "queued"}
            self.set_master_version("1.3.0")
            record = self.env.self_update
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps(self.self_update_record()))
            self.env.asrplus_version_file.parent.mkdir(parents=True, exist_ok=True)
            self.env.asrplus_version_file.write_text("0.4.0\n")
            return {"ok": True, "jobId": arguments[1], "state": "complete"}

        env.release_lookup = lookup
        env.local_updater = local
        env.systemctl = lambda *args: self.systemctl.append(args)
        return env

    def tearDown(self):
        self.temp.cleanup()

    # helpers
    def set_master_version(self, version):
        api = self.base / "opt/allscan-reimagined/current/server/asr-api.php"
        api.write_text(f"<?php\nconst ASR_VERSION = '{version}';\n")
        os.chmod(api, 0o600)

    def self_update_record(self, result="updated", to="0.4.0"):
        """What the package's own updater records after ASR's installer runs it."""
        at = datetime.fromtimestamp(self.clock.value, timezone.utc).isoformat(timespec="seconds")
        return {"result": result, "from": "0.4.0", "to": to, "at": at}

    def report(self, hub, version, **extra):
        path = self.base / "var/lib/asrplus/remote-status" / f"{hub}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        facts = {"generated_epoch": self.clock.value, "asr_version": version,
                 "asrplus_version": "0.4.0", "asrplus_managed": "package"}
        if version == "1.3.0":   # an updated node also reports its ASRPlus update result
            facts["asrplus_self_update"] = self.self_update_record()
        path.write_text(json.dumps(facts | extra))

    def apply_policies(self):
        """What the member does on its next pull: apply the signed settings and report them."""
        root = self.env.policy
        for hub in ("hub-b", "hub-c"):
            record = store.read(hub, root)
            if record.get("document"):
                store.note_reported(hub, {"revision": record["revision"], "hash": record["document"]["digest"],
                                          "source": "applied"}, root=root)

    def queued(self, hub):
        folder = self.env.queue / hub
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def answer(self, hub, state, job="20260101-000000-abcdef02", **extra):
        """The member's signed acknowledgment, as the puller stores it."""
        source = self.queued(hub)[-1]
        command = json.loads(source.read_text())
        source.unlink()
        ack = {"batchId": command["batchId"], "targetVersion": command["targetVersion"],
               "targetSha256": command["targetSha256"], "updateState": state, "jobId": job} | extra
        path = self.env.results / hub / f"{command['id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(command | {"remoteResult": {"ok": state != "failed", "updateAcknowledgment": ack}}))
        return command

    def ready(self):
        manager.set_enabled(self.env, True, "tester")
        manager.set_order(self.env, ["1998", "hub-c", "master"], "tester")
        self.apply_policies()
        self.report("hub-b", "1.2.0")
        self.report("hub-c", "1.2.0")

    def update_member(self, hub):
        manager.tick(self.env)
        command = self.answer(hub, "queued")
        self.assertEqual(command["action"], "asr-update-start")
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        observe = self.answer(hub, "complete")
        self.assertEqual(observe["action"], "asr-update-observe")
        manager.tick(self.env)
        self.clock.value += manager.GRACE_DEFAULT
        self.report(hub, "1.3.0")
        manager.tick(self.env)

    # tests
    def test_off_by_default_and_tick_does_nothing(self):
        self.assertFalse(manager.load_plan(self.env)["enabled"])
        self.assertEqual(manager.tick(self.env), {"ok": True, "idle": True})
        with self.assertRaisesRegex(manager.UpdateManagerError, "Turn the Update Manager on"):
            manager.start(self.env)

    def test_refuses_to_turn_on_where_another_update_system_runs(self):
        foreign = self.base / "etc/asrplus/update-runner.json"
        foreign.write_text("{}")
        with self.assertRaisesRegex(manager.UpdateManagerError, "Another update system"):
            manager.set_enabled(self.env, True)
        self.assertFalse(self.env.marker.exists())
        self.assertEqual(self.systemctl, [])

    def test_another_sites_update_runner_unit_is_found_by_pattern(self):
        unit = self.base / "etc/systemd/system/example-asr-update-runner.timer"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Timer]\n")
        with self.assertRaisesRegex(manager.UpdateManagerError, "Another update system"):
            manager.set_enabled(self.env, True)

    def test_enable_writes_marker_and_timer_disable_removes_them(self):
        manager.set_enabled(self.env, True)
        self.assertEqual(self.env.marker.read_text(), manager.MARKER_TEXT)
        self.assertEqual(self.env.marker.stat().st_mode & 0o077, 0)
        self.assertEqual(manager.load_plan(self.env)["order"], ["master", "hub-b", "hub-c"])
        manager.set_enabled(self.env, False)
        self.assertFalse(self.env.marker.exists())
        self.assertEqual(self.systemctl, [("enable", "--now", manager.TIMER), ("disable", "--now", manager.TIMER)])

    def test_order_sets_each_members_signed_setting(self):
        manager.set_enabled(self.env, True)
        manager.set_order(self.env, ["hub-c", "master"])
        settings = {hub: asrplus_policy.effective(store.read(hub, self.env.policy).get("settings"))["fleetUpdates"]
                    for hub in ("hub-b", "hub-c")}
        self.assertEqual(settings, {"hub-b": 0, "hub-c": 1})
        revision = store.read("hub-c", self.env.policy)["revision"]
        manager.set_order(self.env, ["hub-c", "master"])   # unchanged: no new revision
        self.assertEqual(store.read("hub-c", self.env.policy)["revision"], revision)
        for bad in (["hub-c", "hub-c"], ["nowhere"], ["1997", "hub-c"]):
            with self.assertRaises(manager.UpdateManagerError):
                manager.set_order(self.env, bad)

    def test_check_is_one_lookup_for_the_whole_network(self):
        self.ready()
        first = manager.check(self.env)
        manager.check(self.env)
        view = manager.overview(self.env)
        self.assertEqual(self.lookups, 1)
        self.assertTrue(first["ok"])
        self.assertLess(first["checkSeconds"], 5)
        self.assertEqual([node["needsUpdate"] for node in view["nodes"]], [True, True, True])
        manager.check(self.env, force=True)
        self.assertEqual(self.lookups, 2)

    def test_rolling_run_in_operator_order_when_master_is_moved_last(self):
        self.ready()
        run = manager.start(self.env, "tester")
        self.assertEqual([node["id"] for node in run["nodes"]], ["hub-b", "hub-c", "master"])
        manager.tick(self.env)
        self.assertEqual(len(self.queued("hub-b")), 1)
        self.assertEqual(self.queued("hub-c"), [])      # one node at a time
        command = json.loads(self.queued("hub-b")[0].read_text())
        verify_command(command, KEY, "hub-b-k1", "hub-b", "1998", now=self.clock.value)
        self.assertEqual((command["targetVersion"], command["targetSha256"]), ("1.3.0", SHA))
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer("hub-b", "complete")
        manager.tick(self.env)
        state = manager.load_state(self.env)["run"]["nodes"][0]["state"]
        self.assertEqual(state, "verifying")
        self.report("hub-b", "1.3.0")
        manager.tick(self.env)   # still settling
        self.assertEqual(manager.load_state(self.env)["run"]["nodes"][0]["state"], "verifying")
        self.clock.value += manager.GRACE_DEFAULT
        self.report("hub-b", "1.3.0")
        manager.tick(self.env)
        self.assertEqual(manager.load_state(self.env)["run"]["nodes"][0]["state"], "done")
        self.update_member("hub-c")
        manager.tick(self.env)       # master: local updater
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.clock.value += manager.GRACE_DEFAULT
        manager.tick(self.env)
        state = manager.load_state(self.env)
        self.assertTrue(state["run"]["finishedEpoch"])
        self.assertEqual(state["run"]["status"], "complete")
        self.assertEqual([node["state"] for node in state["run"]["nodes"]], ["done", "done", "done"])
        self.assertEqual(json.loads(self.local_calls[0][1]), {"version": "1.3.0", "sha256": SHA})
        self.assertEqual(state["history"][0]["status"], "complete")

    def test_default_order_is_master_first_then_members(self):
        self.assertEqual(manager.default_order(manager.network(self.env)), ["master", "hub-b", "hub-c"])
        manager.set_enabled(self.env, True, "tester")      # no order chosen: the default is stored
        self.assertEqual(manager.load_plan(self.env)["order"], ["master", "hub-b", "hub-c"])
        self.assertEqual([node["id"] for node in manager.overview(self.env)["nodes"]], ["master", "hub-b", "hub-c"])
        self.apply_policies()
        self.report("hub-b", "1.2.0")
        self.report("hub-c", "1.2.0")
        run = manager.start(self.env, "tester")
        self.assertEqual([node["id"] for node in run["nodes"]], ["master", "hub-b", "hub-c"])
        manager.tick(self.env)
        self.assertTrue(self.local_calls)                   # the master starts first
        self.assertEqual(self.queued("hub-b"), [])

    def test_operator_can_still_reorder_after_the_default(self):
        manager.set_enabled(self.env, True, "tester")
        manager.set_order(self.env, ["hub-c", "master", "hub-b"], "tester")
        self.assertEqual(manager.load_plan(self.env)["order"], ["hub-c", "master", "hub-b"])

    def light(self, hub_id="hub-b"):
        view = manager.overview(self.env)
        return next(node for node in view["nodes"] if node["id"] == hub_id)["light"]["state"]

    def test_light_up_to_date_available_and_unknown(self):
        self.ready()
        self.assertEqual(self.light(), "unknown")           # no release checked yet
        manager.check(self.env)
        self.assertEqual(self.light(), "available")
        self.report("hub-b", "1.3.0")
        self.assertEqual(self.light(), "current")
        self.clock.value += manager.STATUS_FRESH + 5        # stopped reporting
        self.assertEqual(self.light(), "unknown")
        self.assertEqual(manager.overview(self.env)["nodes"][1]["light"]["text"], "Not known yet")

    def progress(self, hub_id="hub-b"):
        view = manager.overview(self.env)
        row = next(node for node in view["run"]["nodes"] if node["id"] == hub_id)["progress"]
        joined = next(node for node in view["nodes"] if node["id"] == hub_id)["progress"]
        if view["run"]["status"] in manager.ACTIVE:
            self.assertEqual(joined, row)      # the node table and the rollout agree
        return row, view["run"]["progress"]

    def test_install_steps_are_asrs_own_updater_steps(self):
        source = (Path(__file__).resolve().parents[2] / "src/lib/updateProgress.ts").read_text(encoding="utf-8")
        rows = re.findall(r"\{ label: '([^']+)', states: \[([^\]]+)\] \}", source)
        self.assertEqual(manager.INSTALL_STEPS,
                         tuple((label, tuple(re.findall(r"'([^']+)'", states))) for label, states in rows))

    def test_progress_per_node_and_overall_through_a_whole_rollout(self):
        self.ready()
        manager.start(self.env)
        node, overall = self.progress()
        self.assertEqual((node["percent"], node["step"], overall["percent"], overall["nodes"]), (0, 0, 0, 3))
        manager.tick(self.env)
        self.assertEqual(self.progress()[0]["label"], "Send the update")
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        seen = [(self.progress()[0]["label"], self.progress()[0]["percent"], self.progress()[1]["percent"])]
        for state in ("downloading", "verifying", "staging", "backup", "installing", "health", "complete"):
            self.observe(state)
            node, overall = self.progress()
            seen.append((node["label"], node["percent"], overall["percent"]))
        self.assertEqual(seen, [
            ("Get ready", 11, 3), ("Download", 22, 7), ("Check the download", 33, 11),
            ("Prepare the install", 44, 14), ("Back up", 55, 18), ("Install", 66, 22), ("Test", 77, 25),
            ("Check the node and its ASRPlus", 88, 29)])
        self.assertEqual((node["step"], node["steps"], overall["currentNode"]), (9, 9, "hub-b"))
        self.assertEqual(self.progress("hub-c")[0]["percent"], 0)
        self.clock.value += manager.GRACE_DEFAULT
        self.report("hub-b", "1.3.0")
        manager.tick(self.env)
        node, overall = self.progress()
        self.assertEqual((node["percent"], overall["percent"], overall["finished"]), (100, 33, 1))
        self.update_member("hub-c")
        self.assertEqual(self.progress()[1]["percent"], 66)
        manager.tick(self.env)       # master
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.assertLess(self.progress()[1]["percent"], 100)
        self.clock.value += manager.GRACE_DEFAULT
        manager.tick(self.env)
        node, overall = self.progress("master")
        self.assertEqual((node["percent"], overall["percent"], overall["finished"], overall["currentNode"]),
                         (100, 100, 3, ""))

    def test_checking_a_node_says_what_it_waits_for(self):
        def message():
            return manager.load_state(self.env)["run"]["nodes"][0]["message"]
        self.start_install()
        self.observe("complete")
        manager.tick(self.env)
        self.assertEqual(message(), "Waiting for the node to come back on 1.3.0.")
        self.report("hub-b", "1.3.0")
        manager.tick(self.env)
        self.assertIn("make sure it stays healthy", message())

    def test_progress_of_a_slow_node_stays_put_but_shows_it_is_alive(self):
        self.start_install()
        self.observe("installing")
        first = self.progress()[0]
        for _ in range(100):                                # about 17 minutes on one step
            self.observe("installing")
        node = self.progress()[0]
        self.assertEqual((node["percent"], node["stepEpoch"]), (66, first["stepEpoch"]))
        self.assertEqual(node["checkedEpoch"], self.clock.value)
        self.assertFalse(node["stopped"])
        self.observe("downloading")                         # an out-of-order answer never moves it back
        self.assertEqual(self.progress()[0]["percent"], 66)

    def test_an_older_updaters_restoring_step_is_not_shown_as_a_failure(self):
        self.start_install()
        state = manager.load_state(self.env)
        state["run"]["nodes"][0]["fromVersion"] = "1.0.0-rc.1"   # says "restoring" in a normal install
        manager.save_state(self.env, state)
        self.observe("installing")
        self.observe("restoring")
        self.assertEqual(self.progress()[0]["label"], "Install")

    def test_progress_when_a_node_fails_is_retried_and_is_skipped(self):
        self.start_install()
        self.observe("installing")
        self.observe("restoring")
        node = self.progress()[0]
        self.assertEqual((node["label"], node["percent"]), ("Putting the previous version back", 66))
        self.observe("failed", restoration="succeeded", message="Health check failed")
        node, overall = self.progress()
        self.assertEqual((node["label"], node["percent"], node["stopped"]), ("Install", 66, True))
        self.assertEqual((overall["percent"], overall["failed"], overall["finished"]), (22, 1, 0))
        manager.control(self.env, "resume")
        self.assertEqual(self.progress()[0]["percent"], 0)  # the retry starts over
        manager.tick(self.env)
        self.answer("hub-b", "failed", job="", message="Release check unavailable")
        manager.tick(self.env)
        manager.control(self.env, "skip")
        overall = self.progress()[1]
        self.assertEqual((overall["percent"], overall["skipped"], overall["finished"]), (33, 1, 0))
        manager.control(self.env, "cancel")
        self.assertEqual(self.progress()[1]["percent"], 0)  # cancelled nodes never count as done

    def test_progress_of_a_rollout_begun_by_an_older_version(self):
        self.start_install()
        state = manager.load_state(self.env)
        for key in ("step", "stepEpoch", "checkedEpoch", "restoring"):
            state["run"]["nodes"][0].pop(key)
        manager.save_state(self.env, state)
        self.assertEqual(self.progress()[0]["label"], "Get ready")
        self.observe("installing")
        self.assertEqual(self.progress()[0]["label"], "Install")

    def test_light_updating_then_failed_during_a_rollout(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        self.assertEqual(self.light(), "updating")
        self.assertEqual(self.light("hub-c"), "available")
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer("hub-b", "failed", restoration="succeeded", message="Health check failed")
        manager.tick(self.env)
        self.assertEqual(self.light(), "failed")
        manager.control(self.env, "cancel")
        self.assertEqual(self.light(), "available")         # no longer in a rollout

    def test_light_failed_after_asrplus_self_update_problem(self):
        self.ready()
        manager.check(self.env)
        self.report("hub-b", "1.3.0", asrplus_self_update={"result": "failed", "from": "0.4.0", "to": "0.5.0",
                                                            "at": "2030-01-01T00:00:00+00:00"})
        self.assertEqual(self.light(), "failed")

    def test_light_makes_no_remote_calls(self):
        self.ready()
        manager.check(self.env)
        before = (self.lookups, len(self.local_calls))
        manager.overview(self.env)
        self.assertEqual((self.lookups, len(self.local_calls)), before)

    def test_failed_install_holds_then_retry_or_skip(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer("hub-b", "failed", restoration="succeeded", message="Health check failed")
        manager.tick(self.env)
        run = manager.load_state(self.env)["run"]
        self.assertEqual(run["status"], "held")
        self.assertIn("previous version was put back", run["nodes"][0]["message"])
        manager.tick(self.env)
        self.assertEqual(self.queued("hub-c"), [])      # held: nothing else starts
        manager.control(self.env, "resume")
        manager.tick(self.env)
        self.assertEqual(len(self.queued("hub-b")), 1)  # retried
        self.answer("hub-b", "failed", job="", message="Release check unavailable")
        manager.tick(self.env)
        self.assertEqual(manager.load_state(self.env)["run"]["status"], "held")
        manager.control(self.env, "skip")
        manager.tick(self.env)
        self.assertEqual(len(self.queued("hub-c")), 1)

    def test_pause_stops_new_nodes_and_window_waits(self):
        self.ready()
        manager.start(self.env)
        manager.control(self.env, "pause")
        manager.tick(self.env)
        self.assertEqual(self.queued("hub-b"), [])
        manager.control(self.env, "resume")
        # 1_800_000_000 is 08:00 UTC: a 15:00-16:00 Chicago window is closed.
        manager.set_window(self.env, {"start": "15:00", "end": "16:00", "timezone": "America/Chicago"})
        manager.tick(self.env)
        self.assertEqual(self.queued("hub-b"), [])
        self.assertEqual(manager.load_state(self.env)["run"]["reason"], "Waiting for the update window.")
        manager.set_window(self.env, None)
        manager.tick(self.env)
        self.assertEqual(len(self.queued("hub-b")), 1)
        with self.assertRaises(manager.UpdateManagerError):
            manager.set_window(self.env, {"start": "25:00", "end": "16:00", "timezone": "America/Chicago"})

    def test_busy_node_is_retried_not_failed(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "busy", job="", message="Another maintenance operation is running")
        manager.tick(self.env)
        run = manager.load_state(self.env)["run"]
        self.assertEqual((run["status"], run["nodes"][0]["state"]), ("running", "pending"))
        manager.tick(self.env)
        self.assertEqual(self.queued("hub-b"), [])
        self.clock.value += manager.BUSY_RETRY
        manager.tick(self.env)
        self.assertEqual(len(self.queued("hub-b")), 1)

    def test_unreachable_member_holds(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.clock.value += manager.DELIVERY_TIMEOUT + 1
        manager.tick(self.env)
        run = manager.load_state(self.env)["run"]
        self.assertEqual(run["status"], "held")
        self.assertIn("could not reach", run["reason"])

    def test_failed_asrplus_self_update_holds(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer("hub-b", "complete")
        manager.tick(self.env)
        self.clock.value += manager.GRACE_DEFAULT
        self.report("hub-b", "1.3.0", asrplus_self_update={"result": "restored", "from": "0.4.0", "to": "0.5.0",
                                                            "at": "2030-01-01T00:00:00+00:00"})
        manager.tick(self.env)
        run = manager.load_state(self.env)["run"]
        self.assertEqual(run["status"], "held")
        self.assertIn("ASRPlus update", run["reason"])

    def finish_install(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer("hub-b", "complete")
        manager.tick(self.env)
        self.clock.value += manager.GRACE_DEFAULT

    def node_state(self):
        return manager.load_state(self.env)["run"]["nodes"][0]["state"]

    def test_done_needs_this_rollouts_asrplus_result(self):
        self.finish_install()
        self.report("hub-b", "1.3.0", asrplus_self_update={})   # ASRPlus never reported a result
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "verifying")
        self.assertIn("Waiting for this node to confirm its ASRPlus update",
                      manager.load_state(self.env)["run"]["nodes"][0]["message"])
        self.report("hub-b", "1.3.0", asrplus_self_update={"result": "updated", "from": "0.3.0", "to": "0.4.0",
                                                            "at": "2001-01-01T00:00:00+00:00"})   # an old result
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "verifying")
        self.clock.value += manager.GRACE_DEFAULT + manager.VERIFY_TIMEOUT
        self.report("hub-b", "1.3.0", asrplus_self_update={})
        manager.tick(self.env)
        run = manager.load_state(self.env)["run"]
        self.assertEqual((run["status"], run["nodes"][0]["state"]), ("held", "failed"))
        self.assertIn("never confirmed its ASRPlus update", run["reason"])

    def test_done_needs_the_reported_asrplus_version_to_match_the_update(self):
        self.finish_install()
        self.report("hub-b", "1.3.0", asrplus_self_update=self.self_update_record("updated", to="0.5.0"))
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "verifying")   # still reports 0.4.0
        self.report("hub-b", "1.3.0", asrplus_version="0.5.0",
                    asrplus_self_update=self.self_update_record("updated", to="0.5.0"))
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "done")

    def test_unchanged_asrplus_counts_when_the_node_says_so(self):
        self.finish_install()
        self.report("hub-b", "1.3.0", asrplus_self_update=self.self_update_record("current"))
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "done")

    def start_install(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "queued")
        manager.tick(self.env)

    def observe(self, state, **extra):
        """One progress check: due, asked, answered, read."""
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer("hub-b", state, **extra)
        manager.tick(self.env)

    def test_retry_never_passes_over_a_failed_asrplus_update(self):
        self.finish_install()
        failed = self.self_update_record("restored", to="0.5.0")
        self.report("hub-b", "1.3.0", asrplus_self_update=failed)
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "failed")
        manager.control(self.env, "resume")            # ASR is current now, ASRPlus still is not
        manager.tick(self.env)
        manager.tick(self.env)
        run = manager.load_state(self.env)["run"]
        self.assertEqual((run["status"], run["nodes"][0]["state"]), ("held", "failed"))
        self.assertEqual(self.queued("hub-c"), [])
        manager.control(self.env, "resume")            # repaired on the node, then retried
        manager.tick(self.env)
        self.clock.value += manager.GRACE_DEFAULT
        self.report("hub-b", "1.3.0")
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "done")

    def test_failed_asrplus_text_only_claims_a_restore_that_happened(self):
        for result, text in (("restored", "was put back"), ("failed", "check ASRPlus on it")):
            with self.subTest(result=result):
                self.tearDown()
                self.setUp()
                self.finish_install()
                self.report("hub-b", "1.3.0", asrplus_self_update=self.self_update_record(result, to="0.5.0"))
                manager.tick(self.env)
                self.assertIn(text, manager.load_state(self.env)["run"]["reason"])

    def test_retry_after_a_lost_install_still_checks_the_node(self):
        self.start_install()
        self.clock.value += manager.INSTALL_TIMEOUT + 1
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "failed")
        manager.control(self.env, "resume")
        manager.tick(self.env)                          # sent again
        self.answer("hub-b", "current", job="", message="ASR is up to date")
        manager.tick(self.env)
        self.assertEqual(self.node_state(), "verifying")   # it finished meanwhile: check it, do not assume

    def test_retry_after_an_unclear_start_still_checks_the_node(self):
        self.ready()
        manager.start(self.env)
        manager.tick(self.env)
        self.answer("hub-b", "failed", job="", message="ASR's updater did not answer")   # but it had begun
        manager.tick(self.env)
        self.report("hub-b", "1.3.0", asrplus_self_update=self.self_update_record("failed", to="0.5.0"))
        manager.control(self.env, "resume")
        manager.tick(self.env)
        manager.tick(self.env)
        self.assertEqual((self.node_state(), manager.load_state(self.env)["run"]["status"]), ("failed", "held"))

    def test_unreadable_progress_is_asked_again_before_it_holds(self):
        self.start_install()
        self.observe("failed", message="ASR's updater did not answer")
        self.assertEqual((self.node_state(), manager.load_state(self.env)["run"]["status"]), ("installing", "running"))
        self.observe("installing")                      # a good answer starts the count again
        for _ in range(manager.UNREADABLE_LIMIT - 1):
            self.observe("failed", message="ASR's updater did not answer")
        self.assertEqual(self.node_state(), "installing")
        self.observe("failed", message="ASR's updater did not answer")
        run = manager.load_state(self.env)["run"]
        self.assertEqual((run["status"], run["nodes"][0]["state"]), ("held", "failed"))
        self.assertIn("could not be read", run["reason"])

    def test_a_node_already_current_says_its_last_asrplus_update_failed(self):
        self.ready()
        self.report("hub-b", "1.3.0", asrplus_self_update=self.self_update_record("failed", to="0.5.0"))
        run = manager.start(self.env)
        self.assertEqual(run["nodes"][0]["state"], "current")
        self.assertIn("last ASRPlus update failed", run["nodes"][0]["message"])

    def test_previews_are_never_offered_unless_chosen(self):
        self.env.release_lookup = lambda: {"version": "1.3.0-rc.1", "sha256": SHA}
        offer = manager.check(self.env, force=True)
        self.assertFalse(offer["ok"])
        self.assertIn("No final release", offer["error"])
        manager.set_window(self.env, None, channel="preview")
        offer = manager.check(self.env)   # a cached refusal is not reused for the new choice
        self.assertEqual((offer["ok"], offer["version"], offer["channel"]), (True, "1.3.0-rc.1", "preview"))
        manager.set_window(self.env, None, channel="final")
        self.assertFalse(manager.check(self.env)["ok"])
        with self.assertRaises(manager.UpdateManagerError):
            manager.set_window(self.env, None, channel="beta")

    def test_up_to_date_and_unincluded_nodes_are_passed_over(self):
        self.ready()
        self.report("hub-b", "1.3.0")
        store.note_reported("hub-c", {"revision": 0, "hash": "", "source": "default"}, root=self.env.policy)
        run = manager.start(self.env)
        self.assertEqual(run["nodes"][0]["state"], "current")
        manager.tick(self.env)
        state = manager.load_state(self.env)["run"]["nodes"]
        self.assertEqual(state[1]["state"], "excluded")

    def test_disabling_pauses_a_running_rollout(self):
        self.ready()
        manager.start(self.env)
        manager.set_enabled(self.env, False)
        manager.tick(self.env)
        self.assertEqual(manager.load_state(self.env)["run"]["status"], "paused")
        with self.assertRaises(manager.UpdateManagerError):
            manager.control(self.env, "resume")

    def test_order_locked_during_rollout_and_cancel(self):
        self.ready()
        manager.start(self.env)
        with self.assertRaisesRegex(manager.UpdateManagerError, "Finish or cancel"):
            manager.set_order(self.env, ["hub-b"])
        manager.control(self.env, "cancel")
        state = manager.load_state(self.env)
        self.assertEqual(state["run"]["status"], "cancelled")
        manager.set_order(self.env, ["hub-b"])


class MemberTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        (base / "command.key").write_text(KEY.hex() + "\n")
        os.chmod(base / "command.key", 0o600)
        self.config = {"hub": "hub-b", "node": "1998",
                       "commandIntegrity": {"keyFile": str(base / "command.key"), "keyId": "hub-b-k1"},
                       "policyFile": str(base / "policy.json"), "policyLastGoodFile": str(base / "lg.json")}
        self.base = base
        self.command = {"action": "asr-update-start", "batchId": "a" * 32, "targetVersion": "1.3.0",
                        "targetSha256": SHA}

    def tearDown(self):
        self.temp.cleanup()

    def allow(self, value=1):
        document = asrplus_policy.sign_policy("hub-b", "1998", "hub-b-k1", 1, {"fleetUpdates": value}, KEY)
        asrplus_policy.apply_policy(document, KEY, "hub-b-k1", "hub-b", "1998", audit_path=self.base / "a.jsonl",
                                    policy_path=self.base / "policy.json", last_good_path=self.base / "lg.json")

    def test_node_refuses_unless_its_own_settings_allow(self):
        with self.assertRaisesRegex(IntegrityError, "do not accept"):
            executor.validate(self.command, self.config, 0, foreign=())
        self.allow(0)
        with self.assertRaisesRegex(IntegrityError, "do not accept"):
            executor.validate(self.command, self.config, 0, foreign=())

    def test_node_checks_fields_and_other_update_systems(self):
        self.allow()
        executor.validate(self.command, self.config, 0, foreign=())
        for change in ({"targetVersion": "latest"}, {"targetSha256": "x"}, {"batchId": "1"}):
            with self.assertRaises(IntegrityError):
                executor.validate(self.command | change, self.config, 0, foreign=())
        with self.assertRaisesRegex(IntegrityError, "jobId"):
            executor.validate(self.command | {"action": "asr-update-observe"}, self.config, 0, foreign=())
        other = self.base / "runner.json"
        other.write_text("{}")
        with self.assertRaisesRegex(IntegrityError, "another update system"):
            executor.validate(self.command, self.config, 0, foreign=(other,))

    def fake_updater(self, reply):
        script = self.base / "updater"
        script.write_text(textwrap.dedent(f"""\
            #!{sys.executable}
            import json, sys
            data = sys.stdin.read()
            reply = {reply!r}
            reply["argv"] = sys.argv[1:]
            reply["stdin"] = data
            print(json.dumps(reply))
            """))
        os.chmod(script, 0o700)
        return script

    def test_broker_passes_exact_offer_and_maps_answers(self):
        updater = self.fake_updater({"ok": True, "jobId": "20260101-000000-abcdef01", "state": "queued",
                                     "offer": {"version": "1.3.0", "sha256": SHA}})
        result = broker.broker_update({}, self.command, updater=updater)
        self.assertEqual((result["updateState"], result["jobId"], result["ok"]),
                         ("queued", "20260101-000000-abcdef01", True))
        busy = self.fake_updater({"ok": False, "error": broker.BUSY})
        self.assertEqual(broker.broker_update({}, self.command, updater=busy)["updateState"], "busy")
        current = self.fake_updater({"ok": False, "error": broker.UP_TO_DATE})
        self.assertEqual(broker.broker_update({}, self.command, updater=current)["updateState"], "current")
        other = self.fake_updater({"ok": True, "jobId": "20260101-000000-abcdef01", "state": "installing",
                                   "offer": {"version": "9.9.9", "sha256": SHA}})
        self.assertEqual(broker.broker_update({}, self.command, updater=other)["updateState"], "failed")

    def test_broker_observe_reports_restoration(self):
        updater = self.fake_updater({"ok": False, "jobId": "20260101-000000-abcdef01", "state": "failed",
                                     "restoration": "succeeded", "failureReason": "Health check failed"})
        result = broker.broker_update({}, self.command | {"action": "asr-update-observe",
                                                          "jobId": "20260101-000000-abcdef01"}, updater=updater)
        self.assertEqual((result["updateState"], result["restoration"], result["message"]),
                         ("failed", "succeeded", "Health check failed"))
        allowed = {"batchId", "targetVersion", "targetSha256", "updateState", "jobId", "installedVersion",
                   "restoration", "manualInterventionRequired", "message", "ok"}
        self.assertLessEqual(set(result), allowed)


class LookupWithInstalledUpdaterTests(unittest.TestCase):
    """The lookup works with both ASR updater generations (8.9.7 has no final_only)."""

    class _Error(Exception):
        pass

    def lookup(self, release_for_update, channel):
        fake = type("Updater", (), {"UpdateError": self._Error, "release_for_update": staticmethod(release_for_update)})
        original = manager._load_updater_module
        manager._load_updater_module = lambda env: fake
        try:
            env = type("E", (), {"release_lookup": None})()
            return manager.lookup_release(env, channel)
        finally:
            manager._load_updater_module = original

    def test_old_updater_without_final_only(self):
        calls = []

        def old(installed):
            calls.append(installed)
            return {"version": "1.0.0-rc.1", "sha256": SHA}
        self.assertEqual(self.lookup(old, "preview")["version"], "1.0.0-rc.1")
        self.assertEqual(self.lookup(old, "final")["version"], "1.0.0-rc.1")   # check() holds previews back on final
        self.assertEqual(calls, ["0.0.0", "0.0.0"])

    def test_new_updater_gets_final_only(self):
        seen = []

        def new(installed, pinned=None, final_only=False):
            seen.append(final_only)
            return {"version": "1.0.0", "sha256": SHA}
        self.lookup(new, "final")
        self.lookup(new, "preview")
        self.assertEqual(seen, [True, False])


if __name__ == "__main__":
    unittest.main(verbosity=1)
