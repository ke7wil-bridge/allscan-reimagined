#!/usr/bin/env python3
"""ASRPlus master pull and signed node settings, offline.

The master's SSH request is replaced by a direct call into the member endpoint
(the same code the pinned key runs), so every signature, window and file rule is
exercised without a network. Documentation node numbers only.
Run: python3 asrplus/tests/test_pull_policy.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_network  # noqa: E402
import asrplus_policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError, sign_command  # noqa: E402

KEY = bytes.fromhex("ab" * 32)
OTHER_KEY = bytes.fromhex("cd" * 32)
NETWORK = {"schema": 1, "networkId": "example-net", "hubs": [
    {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
    {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11",
     "actions": ["connect", "disconnect"]}]}


def load(name: str, relative: str):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.paths = {"policy_path": base / "policy.json", "last_good_path": base / "last-good.json"}
        self.audit = base / "audit.jsonl"

    def tearDown(self):
        self.temp.cleanup()

    def document(self, revision=1, settings=None, key=KEY, hub="hub-b", node="1998"):
        return asrplus_policy.sign_policy(hub, node, "hub-b-k1", revision, settings or {}, key)

    def apply(self, document, key=KEY):
        return asrplus_policy.apply_policy(document, key, "hub-b-k1", "hub-b", "1998",
                                           audit_path=self.audit, **self.paths)

    def active(self):
        return asrplus_policy.load_active(KEY, "hub-b-k1", "hub-b", "1998", **self.paths)

    def test_apply_keeps_last_good_and_reports_revision_and_hash(self):
        first = self.apply(self.document(1, {"talkerHistoryRows": 5}))
        self.assertEqual((first["ok"], first["revision"]), (True, 1))
        self.apply(self.document(2, {"talkerHistoryRows": 9}))
        active = self.active()
        self.assertEqual((active["revision"], active["source"], active["settings"]["talkerHistoryRows"]),
                         (2, "applied", 9))
        self.assertEqual(json.loads(self.paths["last_good_path"].read_text())["revision"], 1)
        self.assertEqual(self.paths["policy_path"].stat().st_mode & 0o077, 0)

    def test_bad_documents_are_rejected_and_change_nothing(self):
        self.apply(self.document(3, {"talkerHistoryRows": 5}))
        before = self.paths["policy_path"].read_text()
        tampered = self.document(4, {"talkerHistoryRows": 5})
        tampered["settings"] = {"talkerHistoryRows": 25}
        cases = {
            "wrong key": self.document(4, key=OTHER_KEY),
            "tampered settings": tampered,
            "other node": self.document(4, node="1997"),
            "other hub": self.document(4, hub="hub-z"),
            "replayed older revision": self.document(2),
            "reused revision, new content": self.document(3, {"talkerHistoryRows": 7}),
            "not a document": "nope",
        }
        for label, document in cases.items():
            result = self.apply(document)
            self.assertFalse(result["ok"], label)
            self.assertEqual(result["revision"], 3, label)
        self.assertEqual(self.paths["policy_path"].read_text(), before)
        self.assertEqual(self.active()["revision"], 3)
        events = [json.loads(line) for line in self.audit.read_text().splitlines()]
        self.assertEqual(sum(not item["ok"] for item in events), len(cases))

    def test_same_revision_same_content_is_acknowledged_again(self):
        document = self.document(1, {"talkerHistoryRows": 5})
        self.apply(document)
        again = self.apply(document)
        self.assertEqual((again["ok"], again["message"]), (True, "already applied"))

    def test_unknown_or_out_of_range_settings_cannot_even_be_signed_or_applied(self):
        for settings in ({"bogus": 1}, {"talkerHistoryRows": 0}, {"talkerHistoryRows": 26},
                         {"talkerHistoryRows": True}, {"talkerHistoryRows": "5"},
                         {"settingsBackup": 2}, {"settingsBackupHour": 24},
                         {"settingsBackupRetention": 31}, "x"):
            with self.assertRaises(IntegrityError):
                self.document(1, settings)
        forged = self.document(1, {"talkerHistoryRows": 5})
        forged["settings"] = {"statusMinIntervalSeconds": 600}
        forged["digest"] = asrplus_policy.digest(forged)
        self.assertFalse(self.apply(forged)["ok"])  # fails the signature, never reaching the setting

    def test_backup_policy_defaults_off_with_arizona_schedule_and_retention(self):
        active = asrplus_policy.effective({})
        self.assertEqual((active["settingsBackup"], active["settingsBackupHour"],
                          active["settingsBackupRetention"]), (0, 3, 7))
        document = self.document(1, {"settingsBackup": 1, "settingsBackupHour": 4,
                                     "settingsBackupRetention": 14})
        self.assertTrue(self.apply(document)["ok"])
        active = self.active()["settings"]
        self.assertEqual((active["settingsBackup"], active["settingsBackupHour"],
                          active["settingsBackupRetention"]), (1, 4, 14))

    def test_damaged_file_falls_back_to_last_good_then_defaults(self):
        self.apply(self.document(1, {"talkerHistoryRows": 5}))
        self.apply(self.document(2, {"talkerHistoryRows": 9}))
        self.paths["policy_path"].write_text(self.paths["policy_path"].read_text().replace("9", "3"))
        active = self.active()
        self.assertEqual((active["revision"], active["source"], active["settings"]["talkerHistoryRows"]),
                         (1, "last-good", 5))
        self.assertTrue(active["problem"])
        # A new, newer policy still applies and is not blocked by the damage.
        self.assertTrue(self.apply(self.document(3, {"talkerHistoryRows": 4}))["ok"])
        self.paths["policy_path"].write_text("not json")
        self.paths["last_good_path"].unlink()
        active = self.active()
        self.assertEqual((active["revision"], active["source"]), (0, "default"))
        self.assertEqual(active["settings"], asrplus_policy.DEFAULTS)

    def test_a_signed_command_is_not_a_policy_and_acks_are_bound(self):
        command = sign_command({"id": os.urandom(16).hex(), "hub": "hub-b", "localNode": "1998",
                                "action": "connect", "node": "2000"}, KEY, "hub-b-k1")
        self.assertFalse(self.apply(command)["ok"])
        ack = asrplus_policy.sign_policy_ack({"ok": True, "revision": 1, "hash": "x"}, "hub-b", KEY, "hub-b-k1")
        self.assertTrue(asrplus_policy.verify_policy_ack(ack, KEY, "hub-b-k1", "hub-b"))
        for bad in (ack | {"revision": 2}, ack | {"hub": "hub-c"}):
            with self.assertRaises(IntegrityError):
                asrplus_policy.verify_policy_ack(bad, KEY, "hub-b-k1", "hub-b")
        with self.assertRaises(IntegrityError):
            asrplus_policy.verify_policy_ack(ack, OTHER_KEY, "hub-b-k1", "hub-b")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_revisions_rollback_and_badges(self):
        args = ("hub-b", "1998", KEY, "hub-b-k1")
        self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "default")
        one = store.change(*args, {"talkerHistoryRows": 5}, root=self.root)
        two = store.change(*args, {"statusMinIntervalSeconds": 4}, root=self.root)
        self.assertEqual((one["revision"], two["revision"]), (1, 2))
        self.assertEqual(store.read("hub-b", self.root)["settings"],
                         {"talkerHistoryRows": 5, "statusMinIntervalSeconds": 4})
        self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "pending")
        reported = {"revision": 2, "hash": two["digest"], "source": "applied", "problem": ""}
        store.note_reported("hub-b", reported, root=self.root)
        self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "applied")
        three = store.rollback(*args, root=self.root)  # back to revision 1's settings, as revision 3
        self.assertEqual((three["revision"], three["settings"]), (3, {"talkerHistoryRows": 5}))
        self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "pending")
        store.note_result("hub-b", 3, {"ok": False, "message": "bad"}, root=self.root)
        self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "failed")
        store.note_reported("hub-b", reported | {"revision": 3, "hash": three["digest"]}, root=self.root)
        self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "applied")
        # What the node enforces differs from what the master issued: drift.
        for drifted in ({"hash": "0" * 64}, {"source": "last-good"}, {"problem": "policy signature is invalid"},
                        {"revision": 9}):
            store.note_reported("hub-b", {"revision": 3, "hash": three["digest"], "source": "applied",
                                          "problem": ""} | drifted, root=self.root)
            self.assertEqual(store.badge(store.read("hub-b", self.root))["state"], "drift", drifted)
        with self.assertRaises(IntegrityError):
            store.rollback("hub-x", "1998", KEY, "hub-b-k1", root=self.root)  # nothing to go back to
        self.assertEqual(store.summary(["hub-b"], self.root), "drift")


class MasterMemberTests(unittest.TestCase):
    """Master pull loop against the real member endpoint, no network."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = self.base = Path(self.temp.name)
        self.endpoint = endpoint = load("asrplus_pull_endpoint", "controller/asrplus-remote-endpoint")
        self.agent = load("asrplus_pull_agent", "member/asrplus-agent")
        for name, sub in (("QUEUE_ROOT", "m/queue"), ("STATUS_ROOT", "m/status"), ("UPDATE_STATUS_ROOT", "m/update"),
                          ("RESULT_ROOT", "m/results"), ("ARCHIVE_ROOT", "m/archive"),
                          ("STATUS_EVENT_PATH", "m/status-event"), ("SECURITY_AUDIT_PATH", "m/security.jsonl"),
                          ("LINK_TIMING_PATH", "m/timing.jsonl"), ("ENROLL_ROOT", "m/enroll"),
                          ("SITE_HOOKS_PATH", "m/site/hooks.py")):
            setattr(endpoint, name, base / sub)
        self.master_key = base / "m/hub-b.key"
        self.master_key.parent.mkdir(parents=True)
        self.master_key.write_text(KEY.hex())
        os.chmod(self.master_key, 0o600)
        endpoint.INTEGRITY_CONFIG = base / "m/integrity.json"
        endpoint.INTEGRITY_CONFIG.write_text(json.dumps({"hubs": {"hub-b": {
            "keyFile": str(self.master_key), "keyId": "hub-b-k1", "mode": "required"}}}))
        endpoint.NETWORK = asrplus_network.parse(NETWORK)
        endpoint.HUB_NODES = {"hub-b": "1998"}
        endpoint.SITE = None
        store.STORE = base / "m/policy"
        self.member_dir = base / "node"
        self.member_dir.mkdir()
        self.config = {
            "hub": "hub-b", "node": "1998", "allowedActions": ["connect", "disconnect"],
            "eventPublishMode": "masterhub-pull",
            "commandIntegrity": {"keyFile": str(self.member_dir / "command.key"), "keyId": "pending",
                                 "mode": "required"},
            "keyIdFile": str(self.member_dir / "command.key-id"),
            "enrollMarker": str(self.member_dir / "enroll-open"),
            "policyFile": str(self.member_dir / "policy.json"),
            "policyLastGoodFile": str(self.member_dir / "policy.last-good.json"),
            "policyAudit": str(self.member_dir / "audit.jsonl"),
            "statusCache": str(self.member_dir / "status-cache.json"),
            "commandLedger": str(self.member_dir / "ledger.json"),
        }
        self.links, self.requests = [], []
        self.agent.execute_native_link = lambda args: (
            self.links.append(list(args)) or {"ok": True, "exitCode": 0, "message": "ok"})
        self.collects = 0
        self.history = [{"node": str(2000 + i), "event_epoch": int(time.time())} for i in range(10)]

        def collect(config):
            self.collects += 1
            return {"hub": config["hub"], "node": str(config["node"]), "generated_epoch": int(time.time()),
                    "connections": [], "last_talkers": list(self.history)}
        self.agent.collect = collect
        self.member_online = True
        self.tamper_next_ack = False

        def member_request(definition, verb, body=None):
            self.requests.append(verb)
            if not self.member_online:
                raise RuntimeError("member did not answer")
            stdin = io.StringIO(verb + "\n" + (json.dumps(body) if body is not None else ""))
            response = self.agent.endpoint(self.config, stdin)
            if self.tamper_next_ack and "ack" in response:
                response["ack"]["message"] = "forged"
            return response
        endpoint.member_request = member_request
        self.definition = endpoint.NETWORK.resolve("hub-b")
        self.patches = [mock.patch.object(endpoint.subprocess, "run",
                                          lambda *a, **k: subprocess.CompletedProcess(a, 0))]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.temp.cleanup()

    def approve(self):
        (self.endpoint.ENROLL_ROOT).mkdir(parents=True, exist_ok=True)
        (self.endpoint.ENROLL_ROOT / "hub-b").touch()
        Path(self.config["enrollMarker"]).touch()

    def pull(self):
        return self.endpoint.pull_member(self.definition)

    def test_enroll_status_policy_and_command_over_the_pull(self):
        self.approve()
        self.pull()  # delivers the key, then reads status, sends nothing else yet
        self.assertFalse((self.endpoint.ENROLL_ROOT / "hub-b").exists())
        self.assertFalse(Path(self.config["enrollMarker"]).exists())  # window closed on use
        self.assertEqual(Path(self.config["commandIntegrity"]["keyFile"]).read_text().strip(), KEY.hex())
        self.assertEqual(Path(self.config["commandIntegrity"]["keyFile"]).stat().st_mode & 0o077, 0)
        self.assertEqual(self.requests[:2], ["enroll", "status"])
        stored = json.loads((self.endpoint.STATUS_ROOT / "hub-b.json").read_text())
        self.assertEqual(stored["connection_status"]["connected_node_count"], 0)

        # A policy change is delivered, applied by the node, and shown as applied.
        document = store.change("hub-b", "1998", KEY, "hub-b-k1", {"talkerHistoryRows": 3})
        self.pull()
        self.assertIn("policy", self.requests)
        active = self.agent.active_policy(self.agent.endpoint_config(self.config))
        self.assertEqual((active["revision"], active["hash"]), (1, document["digest"]))
        self.pull()  # the next status reports the new revision
        self.assertEqual(store.badge(store.read("hub-b"))["state"], "applied")
        self.requests.clear()
        self.pull()
        self.assertNotIn("policy", self.requests)  # nothing more to send
        stored = json.loads((self.endpoint.STATUS_ROOT / "hub-b.json").read_text())
        self.assertEqual(len(stored["connection_status"]["last_talkers"]), 3)  # history rows are cut on the node

        # A signed command is queued, run once on the node and acknowledged.
        command = sign_command({"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z", "hub": "hub-b",
                                "localNode": "1998", "action": "connect", "node": "2000",
                                "permanent": False, "actor": "op"}, KEY, "hub-b-k1")
        queue = self.endpoint.QUEUE_ROOT / "hub-b"
        queue.mkdir(parents=True, exist_ok=True)
        (queue / f"{command['id']}.json").write_text(json.dumps(command))
        self.pull()
        self.assertEqual(self.links, [["/usr/sbin/asterisk", "-rx", "rpt cmd 1998 ilink 3 2000"]])
        record = json.loads((self.endpoint.RESULT_ROOT / "hub-b" / f"{command['id']}.json").read_text())
        self.assertTrue(record["remoteResult"]["ok"])

    def queue_command(self, action="connect", node="2000"):
        command = sign_command({"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z", "hub": "hub-b",
                                "localNode": "1998", "action": action, "node": node,
                                "permanent": False, "actor": "op"}, KEY, "hub-b-k1")
        queue = self.endpoint.QUEUE_ROOT / "hub-b"
        queue.mkdir(parents=True, exist_ok=True)
        temporary = queue / f".{command['id']}"
        temporary.write_text(json.dumps(command))
        temporary.replace(queue / f"{command['id']}.json")
        return self.endpoint.RESULT_ROOT / "hub-b" / f"{command['id']}.json"

    def wait_for(self, check, seconds=5.0):
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            if check():
                return time.monotonic() - began
            time.sleep(0.005)
        self.fail("it never happened")

    def test_a_click_goes_out_at_once_even_while_a_status_request_is_slow(self):
        self.approve()
        self.pull()
        self.config["linkEvent"] = str(self.member_dir / "link-event")
        real, in_status = self.endpoint.member_request, threading.Event()

        def slow_status(definition, verb, body=None):
            if verb == "status":
                in_status.set()
                time.sleep(1.5)
            return real(definition, verb, body)
        self.endpoint.member_request = slow_status
        stop, wake = threading.Event(), threading.Event()
        status = threading.Thread(target=self.endpoint.pull_member, args=(self.definition, False), daemon=True)
        sender = threading.Thread(target=self.endpoint.command_loop, args=("hub-b", stop, wake), daemon=True)
        try:
            status.start()
            sender.start()
            self.assertTrue(in_status.wait(5))
            first, second = self.queue_command(), self.queue_command(node="2001")
            took = self.wait_for(lambda: first.exists() and second.exists())
            self.assertLess(took, 1.0)  # both, without waiting for the slow status
            self.assertTrue(status.is_alive())
            self.assertTrue(wake.wait(1))  # and a fresh status is asked for
            self.assertTrue(Path(self.config["linkEvent"]).exists())
        finally:
            stop.set()
            sender.join(3)
            status.join(5)
        self.assertEqual(len(self.links), 2)

    def test_an_unreachable_member_is_retried_gently_and_the_command_is_not_lost(self):
        self.approve()
        self.pull()
        self.member_online = False
        self.requests.clear()
        stop = threading.Event()
        sender = threading.Thread(target=self.endpoint.command_loop,
                                  args=("hub-b", stop, threading.Event()), daemon=True)
        result = self.queue_command()
        try:
            sender.start()
            time.sleep(0.6)
        finally:
            stop.set()
            sender.join(3)
        self.assertEqual(self.requests, ["command"])  # one try, then it waits for the lease
        self.assertFalse(result.exists())
        self.assertEqual(len(list((self.endpoint.QUEUE_ROOT / "hub-b").glob("*.inflight"))), 1)

    def test_no_command_goes_out_before_the_member_has_its_key(self):
        self.approve()
        self.requests.clear()
        self.queue_command()
        stop = threading.Event()
        sender = threading.Thread(target=self.endpoint.command_loop,
                                  args=("hub-b", stop, threading.Event()), daemon=True)
        try:
            sender.start()
            time.sleep(0.4)
        finally:
            stop.set()
            sender.join(3)
        self.assertEqual(self.requests, [])

    def test_history_rows_are_enforced_by_the_node_from_a_verified_policy(self):
        self.approve()
        self.pull()
        self.assertEqual(len(self.agent.stamped_status(self.agent.endpoint_config(self.config))["last_talkers"]), 10)
        store.change("hub-b", "1998", KEY, "hub-b-k1", {"talkerHistoryRows": 3})
        self.pull()
        self.assertEqual(len(self.agent.stamped_status(self.agent.endpoint_config(self.config))["last_talkers"]), 3)
        # With the master gone, the node keeps enforcing its last verified policy.
        self.member_online = False
        with self.assertRaises(RuntimeError):
            self.pull()
        self.assertEqual(len(self.agent.stamped_status(self.agent.endpoint_config(self.config))["last_talkers"]), 3)

    def test_status_is_rate_limited_by_the_node_policy(self):
        self.approve()
        self.pull()
        store.change("hub-b", "1998", KEY, "hub-b-k1", {"statusMinIntervalSeconds": 30})
        self.pull()
        self.pull()  # applied; now cached
        before = self.collects
        for _ in range(4):
            self.pull()
        self.assertEqual(self.collects, before)
        interval = self.pull()
        self.assertEqual(interval, 30.0)  # the master also polls gently

    def test_enrollment_is_one_shot_and_expires(self):
        endpoint_call = lambda body: self.agent.endpoint(self.config, io.StringIO("enroll\n" + json.dumps(body)))
        good = {"key": KEY.hex(), "keyId": "hub-b-k1"}
        self.assertFalse(endpoint_call(good)["ok"])  # window not open
        marker = Path(self.config["enrollMarker"])
        marker.touch()
        os.utime(marker, (time.time() - 7200,) * 2)
        self.assertIn("expired", endpoint_call(good)["message"])
        self.assertFalse(marker.exists())
        marker.touch()
        self.assertFalse(endpoint_call({"key": "short", "keyId": "hub-b-k1"})["ok"])
        self.assertFalse(Path(self.config["commandIntegrity"]["keyFile"]).exists())
        marker.touch()
        self.assertTrue(endpoint_call(good)["ok"])
        self.assertFalse(endpoint_call(good | {"key": OTHER_KEY.hex()})["ok"])  # second use refused
        self.assertEqual(Path(self.config["commandIntegrity"]["keyFile"]).read_text().strip(), KEY.hex())

    def test_endpoint_refuses_unsigned_or_unknown_requests(self):
        self.approve()
        self.pull()
        call = lambda text: self.agent.endpoint(self.config, io.StringIO(text))
        self.assertFalse(call("shell\n{}")["ok"])
        self.assertFalse(call("")["ok"])
        self.assertFalse(call("status\n[1]")["ok"])
        self.assertFalse(call("status\nnot json")["ok"])
        self.assertFalse(call("x" * 2_000_000)["ok"])
        for verb, body in (("command", {"id": os.urandom(16).hex(), "action": "connect", "node": "2000",
                                         "hub": "hub-b", "localNode": "1998"}),
                           ("command", sign_command({"id": os.urandom(16).hex(), "hub": "hub-b",
                                                     "localNode": "1998", "action": "connect",
                                                     "node": "2000"}, OTHER_KEY, "hub-b-k1")),
                           ("policy", {"revision": 99, "settings": {"talkerHistoryRows": 1}})):
            with self.assertRaises(IntegrityError):
                result = call(f"{verb}\n{json.dumps(body)}")
                if verb == "policy":  # policy errors come back as a rejected, signed result
                    self.assertFalse(result["ack"]["ok"])
                    raise IntegrityError("rejected")
        self.assertEqual(self.links, [])

    def test_forged_policy_ack_is_not_trusted_and_a_down_member_keeps_its_state(self):
        self.approve()
        self.pull()
        store.change("hub-b", "1998", KEY, "hub-b-k1", {"talkerHistoryRows": 3})
        self.tamper_next_ack = True
        self.pull()
        self.tamper_next_ack = False
        self.assertEqual(store.read("hub-b")["lastResult"]["ok"], False)
        audit = [json.loads(line) for line in self.endpoint.SECURITY_AUDIT_PATH.read_text().splitlines()]
        self.assertTrue(any(item["event"] == "policy-ack-rejected" for item in audit))
        self.member_online = False
        with self.assertRaises(RuntimeError):
            self.pull()
        self.assertEqual(store.badge(store.read("hub-b"))["state"], "failed")

    def test_command_in_flight_when_member_drops_is_delivered_once_after(self):
        self.approve()
        self.pull()
        command = sign_command({"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z", "hub": "hub-b",
                                "localNode": "1998", "action": "connect", "node": "2000",
                                "permanent": False, "actor": "op"}, KEY, "hub-b-k1")
        queue = self.endpoint.QUEUE_ROOT / "hub-b"
        queue.mkdir(parents=True, exist_ok=True)
        (queue / f"{command['id']}.json").write_text(json.dumps(command))
        real = self.endpoint.member_request

        def drop_after_status(definition, verb, body=None):
            if verb == "command":
                raise RuntimeError("member did not answer")
            return real(definition, verb, body)
        self.endpoint.member_request = drop_after_status
        with self.assertRaises(RuntimeError):
            self.pull()
        self.assertEqual(self.links, [])
        for inflight in (queue).glob("*.inflight"):
            os.utime(inflight, (time.time() - 60,) * 2)  # lease passed
        self.endpoint.member_request = real
        self.pull()
        self.pull()
        self.assertEqual(len(self.links), 1)

    def test_member_without_address_or_unknown_is_not_pulled(self):
        network = asrplus_network.parse({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "controller": True},
            {"id": "hub-b", "node": "1998", "actions": ["connect"]}]})
        with self.assertRaisesRegex(RuntimeError, "no address"):
            load("asrplus_pull_endpoint2", "controller/asrplus-remote-endpoint").member_request(
                network.resolve("hub-b"), "status")
        for bad in ("a b", "x;y", "-oProxyCommand=x", ""):
            if bad:
                with self.assertRaises(asrplus_network.NetworkError):
                    asrplus_network.parse({"schema": 1, "networkId": "example-net", "hubs": [
                        {"id": "hub-a", "node": "1999", "controller": True},
                        {"id": "hub-b", "node": "1998", "address": bad}]})


if __name__ == "__main__":
    unittest.main()
