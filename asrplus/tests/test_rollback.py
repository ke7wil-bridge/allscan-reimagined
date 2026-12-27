#!/usr/bin/env python3
"""Going back one ASR version on one node, and updating one node, offline.

ASR's own rollback helper is a small fake; the signed command travels through
the real manager, agent and endpoint code. Documentation node numbers only.
Run: python3 asrplus/tests/test_rollback.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "common"), str(ROOT / "tests")]

import asrplus_policy  # noqa: E402
import asrplus_rollback as rollback  # noqa: E402
import asrplus_runtime as runtime  # noqa: E402
import asrplus_update_executor as executor  # noqa: E402
import test_member_agent  # noqa: E402
import test_remote_endpoint  # noqa: E402
import test_update_manager  # noqa: E402
from asrplus_command_integrity import IntegrityError, sign_acknowledgment, verify_acknowledgment  # noqa: E402

manager = test_update_manager.manager
JOB = "20260101-000000-abcdef09"
HELPER = """#!/usr/bin/env python3
import json, pathlib, sys
log = pathlib.Path(__file__).with_name("calls.log")
log.open("a").write(" ".join(sys.argv[1:]) + "\\n")
reply = json.loads(pathlib.Path(__file__).with_name("reply.json").read_text())
if "stderr" in reply:
    print(reply["stderr"], file=sys.stderr); sys.exit(1)
print(json.dumps(reply))
"""


def native_node(base: Path, *backups: tuple[str, str], **change) -> Path:
    """Backups as install.sh leaves them: (id, version before that update)."""
    for identifier, version in backups:
        folder = base / rollback.NATIVE_BACKUPS / identifier
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(
            {"schema": 2, "id": identifier, "pre_update_version": version, "rollback_eligible": True} | change))
    helper = base / rollback.HELPER
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text(HELPER)
    helper.chmod(0o755)
    return helper


def docker_node(base: Path, job=JOB, current="1.3.0", previous="1.2.0", **change) -> None:
    jobs = base / rollback.DOCKER_JOBS
    jobs.mkdir(parents=True, exist_ok=True)
    (jobs / f"{job}.json").write_text(json.dumps({"jobId": job, "state": "complete", "currentVersion": current} | change))
    (jobs / f".{job}.transaction.json").write_text(json.dumps({"jobId": job, "previousVersion": previous}))
    backup = base / rollback.DOCKER_BACKUPS / job
    backup.mkdir(parents=True)
    (backup / "manifest.json").write_text("{}")


class Node(test_update_manager.ManagerTests):
    """The manager fixture without its own tests."""


for _name in [name for name in dir(Node) if name.startswith("test_")]:
    setattr(Node, _name, None)


class ModuleTests(Node):
    def answer_helper(self, helper: Path, reply: dict) -> None:
        helper.with_name("reply.json").write_text(json.dumps(reply))

    def test_native_offer_is_the_newest_older_usable_backup(self):
        native_node(self.base, ("20260101-000000", "1.1.0"), ("20260102-000000", "1.2.0"),
                    ("20260103-000000", "1.4.0"), ("20260104-000000", "1.3.0"))
        # 1.4.0 (kept by an earlier rollback) and the installed 1.3.0 are not "going back".
        self.assertEqual(rollback.offered("1.3.0", root=self.base), {"version": "1.2.0", "id": "20260102-000000"})
        self.assertEqual(rollback.offered("1.1.0", root=self.base), {})
        self.assertEqual(rollback.offered("", root=self.base), {})

    def test_native_offer_skips_backups_asr_would_refuse(self):
        native_node(self.base, ("20260101-000000", "1.2.0"), schema=1)
        native_node(self.base, ("20260102-000000", "1.2.0"), rollback_eligible=False)
        native_node(self.base, ("20260103-000000", "1.2.0"), id="other")
        self.assertEqual(rollback.offered("1.3.0", root=self.base), {})

    def test_docker_offer_only_undoes_the_last_update(self):
        docker_node(self.base)
        self.assertEqual(rollback.offered("1.3.0", docker=True, root=self.base)["version"], "1.2.0")
        self.assertEqual(rollback.offered("1.4.0", docker=True, root=self.base), {})   # changed since
        docker_node(self.base, job="20260102-000000-abcdef09", current="1.2.0", previous="1.3.0", rollback={"x": 1})
        self.assertEqual(rollback.offered("1.2.0", docker=True, root=self.base), {})   # already rolled back

    def test_native_queue_and_observe_use_asrs_helper(self):
        helper = native_node(self.base, ("20260102-000000", "1.2.0"))
        self.answer_helper(helper, {"ok": True, "jobId": JOB, "state": "queued"})
        self.assertEqual(rollback.queue("1.3.0", "1.3.0", "1.2.0", root=self.base)["updateState"], "queued")
        self.assertEqual(helper.with_name("calls.log").read_text(), "--queue-rollback 20260102-000000\n")
        for state, expected in (("running", "restoring"), ("succeeded", "complete")):
            self.answer_helper(helper, {"ok": True, "jobId": JOB, "state": state})
            self.assertEqual(rollback.observe(JOB, root=self.base)["updateState"], expected)
        self.answer_helper(helper, {"ok": True, "jobId": JOB, "state": "failed", "error": "Rollback failed. It was undone."})
        reply = rollback.observe(JOB, root=self.base)
        self.assertEqual((reply["updateState"], reply["restoration"]), ("failed", "not_needed"))
        self.answer_helper(helper, {"stderr": "ERROR: Rollback job was not found"})
        self.assertNotIn("restoration", rollback.observe(JOB, root=self.base))   # only the check failed

    def test_queue_refuses_anything_but_the_version_shown(self):
        helper = native_node(self.base, ("20260102-000000", "1.2.0"))
        self.assertEqual(rollback.queue("1.3.0", "1.3.0", "1.1.0", root=self.base)["message"], rollback.CHANGED)
        self.assertEqual(rollback.queue("1.4.0", "1.3.0", "1.2.0", root=self.base)["message"], rollback.CHANGED)
        self.assertEqual(rollback.queue("1.2.0", "1.3.0", "1.2.0", root=self.base)["updateState"], "current")
        self.assertFalse(helper.with_name("calls.log").exists())
        self.answer_helper(helper, {"stderr": "ERROR: Another maintenance operation is running"})
        self.assertEqual(rollback.queue("1.3.0", "1.3.0", "1.2.0", root=self.base)["updateState"], "busy")

    def test_docker_goes_through_the_host_container_updater(self):
        docker_node(self.base)
        seen = []

        def run(argv, stdin):
            seen.append(argv)
            return 0, json.dumps({"ok": True, "jobId": JOB, "state": "authority-restoring" if len(seen) > 1 else "queued"}), ""
        rt = runtime.Runtime(True, "web-1", "ast-1", Path("/srv/asr"), runner=run)
        self.assertEqual(rollback.queue("1.3.0", "1.3.0", "1.2.0", runtime=rt, root=self.base)["updateState"], "queued")
        self.assertIn(rollback.observe(JOB, runtime=rt, root=self.base)["updateState"], set(manager.INSTALL_STEP) | {"restoring"})
        self.assertEqual(seen, [[runtime.CONTAINER_UPDATER, "rollback"], [runtime.CONTAINER_UPDATER, "status", JOB]])


class ManagerRollbackTests(Node):
    def ready_to_go_back(self):
        self.ready()
        self.report("hub-b", "1.3.0", asr_rollback="1.2.0")
        self.report("hub-c", "1.2.0", asr_rollback="")

    def node(self, hub_id):
        return next(row for row in manager.overview(self.env)["nodes"] if row["id"] == hub_id)

    def test_one_member_goes_back_and_only_that_member(self):
        self.ready_to_go_back()
        manager.set_window(self.env, {"start": "15:00", "end": "16:00", "timezone": "America/Chicago"})   # closed now
        self.assertEqual(self.node("hub-b")["rollback"], {"available": True, "version": "1.2.0", "reason": ""})
        run = manager.rollback(self.env, "hub-b", "1.2.0", "tester")
        self.assertEqual([row["id"] for row in run["nodes"]], ["hub-b"])
        manager.tick(self.env)
        command = self.answer_back("hub-b", "queued")
        self.assertEqual((command["action"], command["fromVersion"], command["targetVersion"]),
                         ("asr-rollback-start", "1.3.0", "1.2.0"))
        manager.tick(self.env)
        view = manager.overview(self.env)
        progress = view["run"]["nodes"][0]["progress"]
        self.assertEqual((view["run"]["kind"], progress["label"], progress["step"], progress["steps"], progress["percent"]),
                         ("rollback", "Putting the previous version back", 2, 3, 33))
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.assertEqual(self.answer_back("hub-b", "complete")["action"], "asr-rollback-observe")
        manager.tick(self.env)
        self.assertEqual(manager.overview(self.env)["run"]["progress"]["percent"], 66)
        self.clock.value += manager.GRACE_DEFAULT
        self.report("hub-b", "1.2.0", asr_rollback="")      # its ASRPlus reports nothing new, and need not
        manager.tick(self.env)
        view = manager.overview(self.env)
        self.assertEqual((view["run"]["status"], view["run"]["progress"]["percent"]), ("complete", 100))
        self.assertEqual(view["run"]["nodes"][0]["stateText"], "Rolled back")
        self.assertEqual((view["history"][0]["kind"], view["history"][0]["reason"]),
                         ("rollback", "1 node(s) rolled back to 1.2.0."))
        self.assertEqual(self.queued("hub-c"), [])

    def answer_back(self, hub, state, **extra):
        source = self.queued(hub)[-1]
        command = json.loads(source.read_text())
        source.unlink()
        path = self.env.results / hub / f"{command['id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(command | {"remoteResult": {"updateAcknowledgment": {
            "updateState": state, "jobId": JOB} | extra}}))
        return command

    def test_failed_rollback_holds_with_plain_words(self):
        self.ready_to_go_back()
        manager.rollback(self.env, "hub-b", "1.2.0")
        manager.tick(self.env)
        self.answer_back("hub-b", "queued")
        manager.tick(self.env)
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.answer_back("hub-b", "failed", message="Health check failed", restoration="succeeded")
        manager.tick(self.env)
        run = manager.overview(self.env)["run"]
        self.assertEqual((run["status"], run["nodes"][0]["stateText"]), ("held", "Rollback failed"))
        self.assertEqual(self.node("hub-c")["updateNow"]["reason"],
                         "The last rollback is on hold. Try that node again or cancel it first.")
        self.assertIn("The rollback failed: Health check failed. The newer version was put back.", run["reason"])

    def test_long_messages_are_cut_between_words(self):
        text = "install: cannot stat '/opt/allscan-reimagined/current/scripts/asr-reboot-helper.sh' now"
        self.assertEqual(rollback.short(text, 200), text)
        self.assertEqual(rollback.short(text, 60), "install: cannot stat...")
        self.assertEqual(len(rollback.short("x" * 300, 200)), 200)

    def test_the_node_number_names_the_node_too(self):
        self.ready_to_go_back()                             # `asrplus update show` prints numbers, not ids
        run = manager.rollback(self.env, "1998", "1.2.0")
        self.assertEqual([row["id"] for row in run["nodes"]], ["hub-b"])
        with self.assertRaisesRegex(manager.UpdateManagerError, "not in this network"):
            manager.start(self.env, only=["1234"])

    def test_refusals_say_why(self):
        def refused(node, version, words):
            with self.assertRaisesRegex(manager.UpdateManagerError, words):
                manager.rollback(self.env, node, version)
        self.ready_to_go_back()
        refused("hub-b", "1.1.0", "can only go back to 1.2.0")
        refused("hub-b", "1.4.0", "can only go back to 1.2.0")
        refused("hub-b", "1.3.0", "already on 1.3.0")
        refused("hub-c", "", "no earlier version")
        refused("nowhere", "1.2.0", "not in this network")
        refused(None, "1.2.0", "not in this network")
        self.report("hub-b", "1.3.0")                       # an ASRPlus from before this feature
        refused("hub-b", "1.2.0", "Update this node's ASRPlus first")
        self.report("hub-b", "1.3.0", asr_rollback="../../etc")
        refused("hub-b", "1.2.0", "Update this node's ASRPlus first")
        self.report("hub-b", "1.3.0", asr_rollback="1.2.0", generated_epoch=1)
        refused("hub-b", "1.2.0", "not reporting")
        self.ready_to_go_back()
        manager.set_order(self.env, ["hub-c", "master"])
        refused("hub-b", "1.2.0", "Tick this node")
        manager.set_enabled(self.env, False)
        refused("hub-c", "1.2.0", "Turn the Update Manager on")

    def test_master_goes_back_through_its_own_helper(self):
        self.ready()
        self.set_master_version("1.3.0")
        helper = native_node(self.base, ("20260102-000000", "1.2.0"))
        helper.with_name("reply.json").write_text(json.dumps({"ok": True, "jobId": JOB, "state": "queued"}))
        manager.rollback(self.env, "master", "1.2.0")
        manager.tick(self.env)
        helper.with_name("reply.json").write_text(json.dumps({"ok": True, "jobId": JOB, "state": "succeeded"}))
        self.clock.value += manager.OBSERVE_INTERVAL
        manager.tick(self.env)
        self.set_master_version("1.2.0")
        self.clock.value += manager.GRACE_DEFAULT
        manager.tick(self.env)
        self.assertEqual(manager.overview(self.env)["run"]["status"], "complete")
        self.assertEqual(self.local_calls, [])              # never the updater

    def test_update_now_runs_one_node_outside_the_window(self):
        self.ready()
        manager.check(self.env)
        manager.set_window(self.env, {"start": "15:00", "end": "16:00", "timezone": "America/Chicago"})
        self.assertEqual(self.node("hub-c")["updateNow"], {"available": True, "reason": ""})
        run = manager.start(self.env, "tester", ["hub-c"])
        self.assertEqual(([row["id"] for row in run["nodes"]], run["kind"]), (["hub-c"], "update"))
        self.assertEqual(self.node("hub-b")["updateNow"], {"available": False, "reason": "An update is already running."})
        manager.tick(self.env)
        self.assertEqual((len(self.queued("hub-c")), self.queued("hub-b")), (1, []))

    def test_update_now_refusals(self):
        self.ready()
        manager.check(self.env)
        for bad in ([], "hub-c", ["nowhere"], [1], ["hub-b"] * 9):
            with self.assertRaises(manager.UpdateManagerError):
                manager.start(self.env, "tester", bad)
        self.report("hub-c", "1.3.0")
        with self.assertRaisesRegex(manager.UpdateManagerError, "Hub C: Already up to date"):
            manager.start(self.env, "tester", ["hub-c"])
        self.assertIsNone(manager.load_state(self.env)["run"])


class SignedPathTests(test_member_agent.AgentTests):
    """The member side: signed settings, signed command, signed answer."""

    def setUp(self):
        super().setUp()
        self.config |= {"policyFile": str(self.base / "policy.json"), "policyLastGoodFile": str(self.base / "lg.json")}
        self.fields = {"batchId": "a" * 32, "fromVersion": "1.3.0", "targetVersion": "1.2.0"}
        patch = mock.patch.object(executor, "foreign_updater", lambda *_: "")
        patch.start()
        self.addCleanup(patch.stop)

    def allow(self):
        document = asrplus_policy.sign_policy("hub-b", "1998", "hub-b-k1", 1, {"fleetUpdates": 1}, test_member_agent.KEY)
        asrplus_policy.apply_policy(document, test_member_agent.KEY, "hub-b-k1", "hub-b", "1998",
                                    audit_path=self.base / "a.jsonl", policy_path=self.base / "policy.json",
                                    last_good_path=self.base / "lg.json")

    def test_member_refuses_until_its_settings_allow_and_never_unsigned(self):
        command = self.command("asr-rollback-start", **self.fields)
        with self.assertRaisesRegex(IntegrityError, "do not accept"):
            self.agent.execute_once(self.config, command)
        self.allow()
        with self.assertRaisesRegex(IntegrityError, "must be signed"):
            self.agent.execute_once(self.config, {key: value for key, value in command.items() if key != "signature"})
        for change in ({"fromVersion": "latest"}, {"targetVersion": "x"}, {"batchId": "1"}):
            with self.assertRaises(IntegrityError):
                self.agent.execute_once(self.config, self.command("asr-rollback-start", **self.fields | change))
        with self.assertRaisesRegex(IntegrityError, "jobId"):
            self.agent.execute_once(self.config, self.command("asr-rollback-observe", **self.fields))

    def test_member_answer_is_accepted_by_the_master(self):
        self.allow()
        self.agent.update_facts = lambda rt: {"asr_version": "1.3.0"}
        seen = []
        fake = {"updateState": "queued", "jobId": JOB, "message": ""}
        with mock.patch.object(rollback, "queue", lambda *a, **k: seen.append(a) or fake):
            command = self.command("asr-rollback-start", **self.fields)
            ack = self.agent.execute_once(self.config, command)
            self.assertEqual(self.agent.execute_once(self.config, command), ack)   # a redelivery runs nothing again
        self.assertEqual(seen, [("1.3.0", "1.3.0", "1.2.0")])
        verify_acknowledgment(ack, command, test_member_agent.KEY, "hub-b-k1", "hub-b")
        # The same answer through the master's endpoint, with the real field check.
        master = test_remote_endpoint.EndpointTests()
        master.setUp()
        self.addCleanup(master.tearDown)
        key = test_remote_endpoint.KEY
        command = master.enqueue("hub-b", "1998", "asr-rollback-start", **self.fields)
        plain = {name: ack[name] for name in ("ok", "batchId", "fromVersion", "targetVersion", "updateState", "jobId", "message")}

        def answer(fields):
            return master.call("hub-b", f"asrplus-ack {command['id']}", sign_acknowledgment(fields, command, key, "hub-b-k1"))
        master.endpoint.update_execution_enabled = lambda: True
        self.assertEqual(master.call("hub-b", "asrplus-poll")[1]["command"]["id"], command["id"])
        self.assertFalse(answer({name: value for name, value in plain.items() if name != "fromVersion"})[1]["ok"])
        master.endpoint.update_execution_enabled = lambda: False
        self.assertFalse(answer(plain)[1]["ok"])                 # nothing runs while the Update Manager is off
        master.endpoint.update_execution_enabled = lambda: True
        self.assertEqual(answer(plain), (0, {"ok": True}))
        record = json.loads((master.endpoint.RESULT_ROOT / "hub-b" / f"{command['id']}.json").read_text())
        self.assertEqual(record["remoteResult"]["updateAcknowledgment"]["jobId"], JOB)

    def test_status_carries_a_bounded_rollback_version(self):
        master = test_remote_endpoint.load_endpoint()
        self.assertEqual(master.update_facts({"asr_rollback": "1.2.0"})["asr_rollback"], "1.2.0")
        self.assertEqual(master.update_facts({"asr_rollback": ""})["asr_rollback"], "")
        for bad in ({}, {"asr_rollback": "1.2.0; rm"}, {"asr_rollback": 5}):
            self.assertNotIn("asr_rollback", master.update_facts(bad))


for _name in [name for name in dir(test_member_agent.AgentTests) if name.startswith("test_")]:
    setattr(SignedPathTests, _name, None)


def load_tests(loader, _tests, _pattern):
    """Only this file's tests, not the fixtures it borrows."""
    return unittest.TestSuite(loader.loadTestsFromTestCase(case)
                              for case in (ModuleTests, ManagerRollbackTests, SignedPathTests))


if __name__ == "__main__":
    unittest.main()
