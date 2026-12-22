#!/usr/bin/env python3
"""ASRPlus network definition and controller dispatch, offline.

Uses documentation node numbers and a temporary filesystem; never touches
Asterisk, SSH or a real queue. Run: python3 asrplus/tests/test_network_control.py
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
import unittest
from contextlib import redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_network  # noqa: E402
from asrplus_command_integrity import verify_command  # noqa: E402

EXAMPLE = {
    "schema": 1, "networkId": "example-net", "name": "Example Network",
    "hubs": [
        {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True, "aliases": ["main"]},
        {"id": "hub-b", "node": "1998", "label": "Hub B", "aliases": ["hb"],
         "notify": {"identity": "/root/.ssh/asrplus-notify-hub-b",
                    "target": "root@hub-b.example", "hostKeyAlias": "hub-b"}},
        {"id": "hub-c", "node": "1997", "label": "Hub C",
         "actions": ["connect", "disconnect", "ban", "unban", "ban-list"], "permanentLinks": False},
        {"id": "hub-d", "node": "1996", "label": "Hub D", "actions": ["connect", "disconnect"]},
    ],
}


def load_control():
    path = ROOT / "controller" / "asrplus-control"
    loader = importlib.machinery.SourceFileLoader("asrplus_control_under_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class NetworkTests(unittest.TestCase):
    def test_parse_example(self):
        network = asrplus_network.parse(EXAMPLE)
        self.assertEqual(network.controller.id, "hub-a")
        self.assertEqual([hub.id for hub in network.members()], ["hub-b", "hub-c", "hub-d"])
        self.assertIs(network.resolve("MAIN"), network.controller)
        self.assertEqual(network.resolve("hb").node, "1998")
        self.assertIsNone(network.resolve("nope"))
        self.assertEqual(network.by_node("1997").id, "hub-c")

    def test_capabilities(self):
        network = asrplus_network.parse(EXAMPLE)
        c, d = network.resolve("hub-c"), network.resolve("hub-d")
        self.assertTrue(c.allows("connect"))
        self.assertFalse(network.resolve("hub-b").allows("bridge-control"))
        self.assertTrue(network.controller.allows("bridge-control"))
        self.assertFalse(c.allows("connect", permanent=True))
        self.assertFalse(c.allows("drop-client"))
        self.assertFalse(d.allows("ban"))
        self.assertTrue(d.allows("ban-result"))
        self.assertFalse(network.controller.allows("ban-result"))

    def test_restricted_and_endpoint_commands(self):
        network = asrplus_network.parse(EXAMPLE)
        self.assertTrue(network.resolve("hub-c").restricted)
        self.assertFalse(network.resolve("hub-b").restricted)
        self.assertTrue(network.resolve("hub-b").endpoint_allows("anything"))
        payload = json.loads(json.dumps(EXAMPLE))
        payload["hubs"][2]["endpointCommands"] = ["poll", "ack"]
        hub = asrplus_network.parse(payload).resolve("hub-c")
        self.assertTrue(hub.endpoint_allows("poll"))
        self.assertFalse(hub.endpoint_allows("status"))

    def test_rejects_bad_definitions(self):
        def broken(mutate):
            payload = json.loads(json.dumps(EXAMPLE))
            mutate(payload)
            with self.assertRaises(asrplus_network.NetworkError):
                asrplus_network.parse(payload)

        broken(lambda p: p.update(schema=2))
        broken(lambda p: p["hubs"][1].update(controller=True))
        broken(lambda p: p["hubs"][0].update(controller=False))
        broken(lambda p: p["hubs"][1].update(node="1999"))
        broken(lambda p: p["hubs"][1].update(aliases=["main"]))
        broken(lambda p: p["hubs"][1].update(id="Bad Id"))
        broken(lambda p: p["hubs"][1].update(node="12"))
        broken(lambda p: p["hubs"][1].update(actions=["connect", "reboot"]))
        broken(lambda p: p["hubs"][1].update(extra=True))
        broken(lambda p: p["hubs"][1]["notify"].update(target="root@host; rm -rf /"))
        broken(lambda p: p["hubs"][1]["notify"].update(identity="relative/key"))
        broken(lambda p: p["hubs"][0].update(notify=p["hubs"][1]["notify"]))
        broken(lambda p: p.update(hubs=[]))
        broken(lambda p: p["hubs"][1].update(endpointCommands=["poll", "Bad Cmd"]))
        broken(lambda p: p["hubs"][0].update(endpointCommands=["poll"]))

    def test_missing_file_fails_closed(self):
        with self.assertRaises(asrplus_network.NetworkError):
            asrplus_network.load("/nonexistent/asrplus-network.json")


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.control = load_control()
        self.control.load_network = lambda: asrplus_network.parse(EXAMPLE)
        self.control.QUEUE_ROOT = base / "queue"
        self.control.ARCHIVE_ROOT = base / "archive"
        self.control.RESULT_ROOT = base / "results"
        self.control.AUDIT_PATH = base / "audit.jsonl"
        self.control.ACTIVITY_PATH = base / "activity.jsonl"
        self.control.BANS_FILE = base / "bans.json"
        self.control.BANS_FILE.write_text(json.dumps({"on": True}))
        self.keys = {}
        hubs = {}
        for hub in ("hub-b", "hub-c", "hub-d"):
            key = base / f"{hub}.key"
            key.write_text("ab" * 32)
            os.chmod(key, 0o600)
            self.keys[hub] = bytes.fromhex("ab" * 32)
            hubs[hub] = {"keyFile": str(key), "keyId": f"{hub}-k1", "mode": "required"}
        (base / "integrity.json").write_text(json.dumps({"hubs": hubs}))
        self.control.INTEGRITY_CONFIG = base / "integrity.json"
        self.notified = []
        self.control.notify_member = lambda hub: self.notified.append(hub.id)
        self.local_runs = []

        def fake_run(arguments, **kwargs):
            self.local_runs.append((list(arguments), dict(kwargs.get("env") or {})))
            return subprocess.CompletedProcess(arguments, 0, json.dumps({"ok": True}) + "\n", "")

        # The control module shares the subprocess module with every other test:
        # keep the real run and always put it back (an exact restore, not a lookup).
        self.real_run = subprocess.run
        self.addCleanup(setattr, self.control.subprocess, "run", self.real_run)
        self.control.subprocess.run = fake_run
        self.control.execute_native_link = lambda args: (
            self.local_runs.append((list(args), {})) or {"ok": True, "exitCode": 0, "message": "ok"})

    def tearDown(self):
        self.temp.cleanup()

    def run_control(self, request):
        sys.stdin = io.StringIO(json.dumps(request))
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.control.main()
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def queued(self, hub):
        return [json.loads(path.read_text()) for path in sorted((self.control.QUEUE_ROOT / hub).glob("*.json"))]

    def test_controller_link_runs_locally(self):
        code, response = self.run_control({"hub": "main", "action": "connect", "node": "2000",
                                           "permanent": True, "actor": "op"})
        self.assertEqual(code, 0, response)
        self.assertFalse(response["queued"])
        self.assertEqual(self.local_runs[-1][0], ["/usr/sbin/asterisk", "-rx", "rpt cmd 1999 ilink 13 2000"])

    def test_link_modes_pick_the_asr_ilink_number(self):
        expected = {("monitor", False): "2", ("monitor", True): "12",
                    ("local-monitor", False): "8", ("local-monitor", True): "18",
                    ("transceive", False): "3", ("transceive", True): "13"}
        for (mode, permanent), number in expected.items():
            code, response = self.run_control({"hub": "main", "action": "connect", "node": "2000",
                                               "permanent": permanent, "linkMode": mode, "actor": "op"})
            self.assertEqual(code, 0, response)
            self.assertEqual(self.local_runs[-1][0][-1], f"rpt cmd 1999 ilink {number} 2000")

    def test_link_mode_is_validated(self):
        for bad in ({"linkMode": "listen"}, {"linkMode": "monitor", "action": "disconnect"},
                    {"linkMode": ["monitor"]}, {"linkMode": "monitor; reboot"}):
            before = len(self.local_runs)
            code, _ = self.run_control({"hub": "main", "action": "connect", "node": "2000",
                                        "actor": "op"} | bad)
            self.assertEqual(code, 1, bad)
            self.assertEqual(len(self.local_runs), before)

    def mark_member(self, hub, supported):
        root = self.control.REMOTE_STATUS_ROOT
        root.mkdir(parents=True, exist_ok=True)
        (root / f"{hub}.json").write_text(json.dumps({"link_modes": True} if supported else {}))

    def test_old_member_agent_is_refused_monitor_links(self):
        self.control.REMOTE_STATUS_ROOT = Path(self.temp.name) / "remote-status"
        for state in (None, False):  # no status at all, then status without the capability
            if state is False:
                self.mark_member("hub-b", False)
            code, response = self.run_control({"hub": "hb", "action": "connect", "node": "2000",
                                               "linkMode": "monitor", "actor": "op"})
            self.assertEqual(code, 1)
            self.assertIn("needs the ASRPlus update before monitor links", response["error"])
            self.assertEqual(self.queued("hub-b"), [])
        # A plain connect still works for the same old member.
        self.assertEqual(self.run_control({"hub": "hb", "action": "connect", "node": "2000",
                                           "actor": "op"})[0], 0)
        self.mark_member("hub-b", True)
        code, response = self.run_control({"hub": "hb", "action": "connect", "node": "2001",
                                           "linkMode": "monitor", "actor": "op"})
        self.assertEqual(code, 0, response)

    def test_member_monitor_is_signed_with_link_mode(self):
        self.control.REMOTE_STATUS_ROOT = Path(self.temp.name) / "remote-status"
        self.mark_member("hub-b", True)
        code, response = self.run_control({"hub": "hb", "action": "connect", "node": "2000",
                                           "linkMode": "local-monitor", "actor": "op"})
        self.assertEqual(code, 0, response)
        [command] = self.queued("hub-b")
        self.assertEqual(command["linkMode"], "local-monitor")
        verify_command(command, self.keys["hub-b"], "hub-b-k1", "hub-b", "1998")
        self.run_control({"hub": "hb", "action": "connect", "node": "2001", "actor": "op"})
        plain = [c for c in self.queued("hub-b") if c["node"] == "2001"]
        self.assertEqual(len(plain), 1)
        self.assertNotIn("linkMode", plain[0])

    def test_controller_bridge_doorway_drop_holds(self):
        # #685: a node-list drop of an ASR bridge doorway must not be relinked by recovery.
        import asrplus_bridge_hold
        asr = Path(self.temp.name) / "asr-config.json"
        asr.write_text(json.dumps({"node": "1999", "bridges": [
            {"id": "beacon", "mode": "beacon", "node": "1006", "cardType": "standard"}]}))
        self.addCleanup(setattr, asrplus_bridge_hold, "ASR_CONFIG", asrplus_bridge_hold.ASR_CONFIG)
        asrplus_bridge_hold.ASR_CONFIG = asr
        holds = []

        def hold_run(arguments, **kwargs):
            holds.append(list(arguments))
            return subprocess.CompletedProcess(arguments, 0, json.dumps(
                {"ok": True, "bridgeId": "beacon", "manualDisconnect": arguments[2] == "disconnect"}) + "\n", "")
        self.control.subprocess.run = hold_run
        before = len(self.local_runs)
        code, response = self.run_control({"hub": "main", "action": "disconnect", "node": "1006", "actor": "op"})
        self.assertEqual(code, 0, response)
        self.assertIn("stays down", response["message"])
        self.assertEqual(holds, [[asrplus_bridge_hold.RECOVERY, "--manual-link", "disconnect", "beacon"]])
        self.assertEqual(len(self.local_runs), before, "raw ilink 11 sent for a held doorway")
        code, response = self.run_control({"hub": "main", "action": "connect", "node": "1006", "actor": "op"})
        self.assertEqual(code, 0, response)
        self.assertEqual(holds[-1][2:], ["connect", "beacon"])
        code, response = self.run_control({"hub": "main", "action": "disconnect", "node": "2000", "actor": "op"})
        self.assertEqual(self.local_runs[-1][0], ["/usr/sbin/asterisk", "-rx", "rpt cmd 1999 ilink 11 2000"])
        self.assertEqual(len(holds), 2)

    def test_member_link_is_signed_and_queued(self):
        code, response = self.run_control({"hub": "hb", "action": "connect", "node": "2000", "actor": "op"})
        self.assertEqual(code, 0, response)
        [command] = self.queued("hub-b")
        self.assertEqual((command["hub"], command["localNode"]), ("hub-b", "1998"))
        verify_command(command, self.keys["hub-b"], "hub-b-k1", "hub-b", "1998")
        self.assertEqual(self.notified, ["hub-b"])

    def test_member_bridge_control_is_bounded_signed_and_queued(self):
        request = {"hub": "hb", "action": "bridge-control", "operation": "connect",
                   "bridgeId": "ysf_wide", "destination": "12345", "actor": "op"}
        code, response = self.run_control(request)
        self.assertEqual((code, response["ok"]), (1, False))
        self.assertEqual(self.queued("hub-b"), [])
        opted_in = json.loads(json.dumps(EXAMPLE))
        opted_in["hubs"][1]["actions"] = ["bridge-control"]
        self.control.load_network = lambda: asrplus_network.parse(opted_in)
        code, response = self.run_control({"hub": "hb", "action": "bridge-control",
                                           "operation": "connect", "bridgeId": "ysf_wide",
                                           "destination": "12345", "actor": "op"})
        self.assertEqual(code, 0, response)
        [command] = self.queued("hub-b")
        self.assertEqual((command["operation"], command["bridgeId"], command["destination"]),
                         ("connect", "ysf_wide", "12345"))
        verify_command(command, self.keys["hub-b"], "hub-b-k1", "hub-b", "1998")

        code, response = self.run_control({"hub": "hb", "action": "bridge-control",
                                           "operation": "connect", "bridgeId": "ysf_wide",
                                           "destination": "12345; reboot"})
        self.assertEqual((code, response["ok"]), (1, False))

    def activity(self):
        path = self.control.ACTIVITY_PATH
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_button_presses_name_the_account(self):
        self.run_control({"hub": "main", "action": "connect", "node": "2000", "permanent": True,
                          "actor": "op1"})
        self.run_control({"hub": "hb", "action": "disconnect", "node": "2000", "actor": "op2"})
        self.run_control({"hub": "hub-b", "action": "connect", "node": "1998", "actor": "op3"})
        local, member, refused = self.activity()
        self.assertEqual((local["account"], local["action"], local["outcome"], local["hub"], local["node"],
                          local["target"], local["page"]),
                         ("op1", "connect", "done", "Hub A", "1999", "2000", "dashboard"))
        self.assertEqual(local["summary"], "Connect 2000 to Hub A (permanent link)")
        self.assertEqual((member["account"], member["outcome"], member["summary"]),
                         ("op2", "queued", "Disconnect 2000 from Hub B"))
        self.assertEqual((refused["account"], refused["outcome"], refused["target"]), ("op3", "refused", "1998"))
        self.assertIn("invalid remote node", refused["detail"])

    def test_failed_local_link_is_logged_as_failed(self):
        self.control.execute_native_link = lambda args: {"ok": False, "exitCode": 1, "message": "busy"}
        code, _ = self.run_control({"hub": "main", "action": "disconnect", "node": "2000", "actor": "op"})
        self.assertEqual(code, 1)
        [entry] = self.activity()
        self.assertEqual((entry["outcome"], entry["detail"]), ("failed", "busy"))

    def test_ban_press_logged_once_and_fanout_and_results_not_at_all(self):
        self.run_control({"hub": "hub-c", "action": "ban", "kind": "allstar-call", "value": "n0call",
                          "duration": "1h", "reason": "test", "actor": "op"})
        self.run_control({"action": "fanout", "verb": "ban", "kind": "allstar-call", "value": "N0CALL",
                          "duration": "1h"})
        self.run_control({"hub": "hub-b", "action": "ban-result", "id": "a" * 32})
        [entry] = self.activity()
        self.assertEqual((entry["action"], entry["outcome"], entry["target"]), ("ban", "queued", "N0CALL"))
        self.assertEqual(entry["summary"], "Ban AllStar callsign N0CALL on every node (1h)")

    def test_member_capabilities_enforced(self):
        for request in ({"hub": "hub-c", "action": "connect", "node": "2000", "permanent": True},
                        {"hub": "hub-c", "action": "drop-client", "node": "N0CALL"},
                        {"hub": "hub-d", "action": "ban-list"},
                        {"hub": "unknown", "action": "connect", "node": "2000"},
                        {"hub": "hub-b", "action": "reboot"},
                        {"hub": "hub-b", "action": "connect", "node": "1998"}):
            code, response = self.run_control(request)
            self.assertEqual(code, 1, request)
            self.assertFalse(response["ok"], request)
        self.assertFalse((self.control.QUEUE_ROOT).exists() and any(self.control.QUEUE_ROOT.rglob("*.json")))

    def test_ban_applies_on_controller_and_fans_out(self):
        code, response = self.run_control({"hub": "hub-c", "action": "ban", "kind": "allstar-call",
                                           "value": "n0call", "duration": "1h", "reason": "test",
                                           "actor": "op"})
        self.assertEqual(code, 0, response)
        self.assertEqual(set(response["hubs"]), {"hub-a", "hub-b", "hub-c", "hub-d"})
        self.assertEqual(response["hubs"]["hub-d"]["skipped"], "moderation not allowed")
        self.assertTrue(response["id"] and response["id"] == response["hubs"]["hub-c"]["id"])
        self.assertIn("Hub A", response["message"])
        args, env = self.local_runs[0]
        self.assertEqual(args[:3], ["/usr/local/sbin/allscan-reimagined-global-ban", "ban", "N0CALL"])
        self.assertEqual(env.get("ASRPLUS_NO_FANOUT"), "1")
        for hub in ("hub-b", "hub-c"):
            [command] = self.queued(hub)
            self.assertEqual((command["action"], command["value"]), ("ban", "N0CALL"))
        self.assertEqual(self.queued("hub-d"), [])

    def test_bans_are_refused_and_not_shared_while_off(self):
        self.control.BANS_FILE.write_text(json.dumps({"on": False}))
        code, response = self.run_control({"hub": "hub-c", "action": "ban", "kind": "allstar-call",
                                           "value": "N0CALL", "duration": "1h"})
        self.assertEqual(code, 1, response)
        self.assertIn("off", response["error"])
        code, response = self.run_control({"action": "fanout", "verb": "ban", "kind": "allstar-call",
                                           "value": "N0CALL", "duration": "1h"})
        self.assertEqual((code, response["ok"], response["hubs"]), (0, True, {}))
        self.control.BANS_FILE.unlink()  # missing file also means off
        code, response = self.run_control({"hub": "hub-b", "action": "unban", "kind": "node", "value": "2000"})
        self.assertEqual(code, 1, response)
        self.assertEqual(self.local_runs, [])
        self.assertFalse(any(self.queued(hub) for hub in ("hub-b", "hub-c")))

    def test_unprovisioned_member_is_reported_not_failed(self):
        self.control.INTEGRITY_CONFIG.write_text(json.dumps({"hubs": {}}))
        code, response = self.run_control({"action": "fanout", "verb": "unban", "kind": "node",
                                           "value": "2000"})
        self.assertEqual(code, 0, response)
        self.assertTrue(response["ok"])
        self.assertEqual(response["hubs"]["hub-b"]["skipped"], "not provisioned")

    def test_disconnect_supersedes_queued_connect(self):
        self.run_control({"hub": "hub-b", "action": "connect", "node": "2000"})
        self.run_control({"hub": "hub-b", "action": "disconnect", "node": "2000"})
        actions = [command["action"] for command in self.queued("hub-b")]
        self.assertEqual(actions, ["disconnect"])
        self.assertEqual(len(list((self.control.ARCHIVE_ROOT / "hub-b").glob("*.superseded.json"))), 1)

    def test_ban_result_identity_checked(self):
        identifier = "a" * 32
        path = self.control.RESULT_ROOT / "hub-b" / f"{identifier}.json"
        code, response = self.run_control({"hub": "hub-b", "action": "ban-result", "id": identifier})
        self.assertEqual((code, response.get("pending")), (0, True))
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"id": identifier, "hub": "hub-b", "localNode": "1998",
                                    "action": "ban", "remoteResult": {"ok": True}}))
        code, response = self.run_control({"hub": "hb", "action": "ban-result", "id": identifier})
        self.assertEqual((code, response["result"]), (0, {"ok": True}))
        path.write_text(json.dumps({"id": identifier, "hub": "hub-c", "localNode": "1997",
                                    "action": "ban", "remoteResult": {"ok": True}}))
        code, _ = self.run_control({"hub": "hub-b", "action": "ban-result", "id": identifier})
        self.assertEqual(code, 1)
        code, _ = self.run_control({"hub": "main", "action": "ban-result", "id": identifier})
        self.assertEqual(code, 1)

    def test_missing_network_refuses_everything(self):
        self.control.load_network = lambda: asrplus_network.load("/nonexistent.json")
        code, response = self.run_control({"hub": "hub-b", "action": "connect", "node": "2000"})
        self.assertEqual(code, 1)
        self.assertIn("unavailable", response["error"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
