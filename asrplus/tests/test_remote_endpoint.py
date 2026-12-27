#!/usr/bin/env python3
"""ASRPlus remote endpoint (controller side of a member's pinned SSH key), offline.

Uses documentation node numbers and a temporary filesystem; never touches
SSH, systemd or a real queue. Run: python3 asrplus/tests/test_remote_endpoint.py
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
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from site_trust import writable_by_others  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_network  # noqa: E402
from asrplus_command_integrity import sign_acknowledgment, sign_command  # noqa: E402

KEY = bytes.fromhex("cd" * 32)
REAL_LOAD = asrplus_network.load
NETWORK = {
    "schema": 1, "networkId": "example-net",
    "hubs": [
        {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
        {"id": "hub-b", "node": "1998", "label": "Hub B"},
        {"id": "hub-c", "node": "1997", "label": "Hub C",
         "actions": ["connect", "disconnect", "ban", "unban", "ban-list"], "permanentLinks": False,
         "endpointCommands": ["status", "sync", "poll", "ack"]},
    ],
}


def load_endpoint():
    path = ROOT / "controller" / "asrplus-remote-endpoint"
    loader = importlib.machinery.SourceFileLoader("asrplus_endpoint_under_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module



class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = self.base = Path(self.temp.name)
        endpoint = self.endpoint = load_endpoint()
        for name, sub in (("QUEUE_ROOT", "queue"), ("STATUS_ROOT", "status"),
                          ("UPDATE_STATUS_ROOT", "update"), ("RESULT_ROOT", "results"),
                          ("ARCHIVE_ROOT", "archive"), ("STATUS_EVENT_PATH", "status-event"),
                          ("SECURITY_AUDIT_PATH", "security.jsonl"), ("LINK_TIMING_PATH", "timing.jsonl"),
                          ("SITE_HOOKS_PATH", "site/asrplus_site_hooks.py")):
            setattr(endpoint, name, base / sub)
        hubs = {}
        for hub in ("hub-b", "hub-c"):
            key = base / f"{hub}.key"
            key.write_text(KEY.hex())
            os.chmod(key, 0o600)
            hubs[hub] = {"keyFile": str(key), "keyId": f"{hub}-k1", "mode": "required"}
        endpoint.INTEGRITY_CONFIG = base / "integrity.json"
        endpoint.INTEGRITY_CONFIG.write_text(json.dumps({"hubs": hubs}))
        self.patches = [mock.patch.object(endpoint.asrplus_network, "load",
                                          lambda *a: asrplus_network.parse(NETWORK)),
                        mock.patch.object(endpoint.subprocess, "run",
                                          lambda *a, **k: subprocess.CompletedProcess(a, 0))]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        self.temp.cleanup()

    def call(self, hub, command, payload=None):
        sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload or {}).encode()))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": command}), \
                mock.patch.object(sys, "argv", ["asrplus-remote-endpoint", hub]), redirect_stdout(out):
            code = self.endpoint.main()
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def enqueue(self, hub, node, action="connect", **extra):
        command = {"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z", "hub": hub,
                   "localNode": node, "action": action, "node": "2000", "permanent": False,
                   "actor": "op"} | extra
        signed = sign_command(command, KEY, f"{hub}-k1")
        queue = self.endpoint.QUEUE_ROOT / hub
        queue.mkdir(parents=True, exist_ok=True)
        (queue / f"{signed['id']}.json").write_text(json.dumps(signed))
        return signed

    def status(self, hub, node, **extra):
        now = int(time.time())
        return {"hub": hub, "node": node, "generated_epoch": now,
                "connections": [{"node": "2000", "label": "Test", "direction": "IN"}]} | extra

    def test_poll_then_ack_round_trip(self):
        command = self.enqueue("hub-b", "1998")
        code, response = self.call("hub-b", "asrplus-poll")
        self.assertEqual(code, 0, response)
        self.assertEqual(response["command"]["id"], command["id"])
        ack = sign_acknowledgment({"ok": True, "exitCode": 0, "message": "done"}, command, KEY, "hub-b-k1")
        code, response = self.call("hub-b", f"asrplus-ack {command['id']}", ack)
        self.assertEqual((code, response), (0, {"ok": True}))
        record = json.loads((self.endpoint.RESULT_ROOT / "hub-b" / f"{command['id']}.json").read_text())
        self.assertTrue(record["remoteResult"]["ok"])
        code, response = self.call("hub-b", f"asrplus-ack {command['id']}", ack)
        self.assertEqual(response, {"ok": True, "duplicate": True})

    def test_update_facts_keep_a_current_self_update_result(self):
        """A node whose ASRPlus is already current must say so; the master's Update Manager counts it."""
        for result in ("updated", "current", "restored", "failed"):
            facts = self.endpoint.update_facts({"asr_version": "1.0.0-rc.1", "asrplus_self_update": {
                "result": result, "from": "0.4.0", "to": "0.4.0"}})
            self.assertEqual(facts["asrplus_self_update"]["result"], result)
        facts = self.endpoint.update_facts({"asrplus_self_update": {"result": "bogus"}})
        self.assertNotIn("asrplus_self_update", facts)

    def test_command_for_other_member_is_archived(self):
        self.enqueue("hub-b", "1997")  # wrong node for hub-b
        code, response = self.call("hub-b", "asrplus-poll")
        self.assertEqual((code, response["command"]), (0, None))
        self.assertEqual(len(list((self.endpoint.ARCHIVE_ROOT / "hub-b").glob("*.json"))), 1)

    def test_restricted_member_refuses_other_actions(self):
        self.enqueue("hub-c", "1997", action="drop-client")
        self.enqueue("hub-c", "1997", permanent=True)
        self.enqueue("hub-c", "1997", action="maintenance-probe")
        code, response = self.call("hub-c", "asrplus-poll")
        self.assertEqual((code, response["command"]), (0, None))
        self.assertEqual(len(list((self.endpoint.ARCHIVE_ROOT / "hub-c").glob("*.json"))), 3)
        allowed = self.enqueue("hub-c", "1997", action="ban", kind="node", value="2000")
        code, response = self.call("hub-c", "asrplus-poll")
        self.assertEqual(response["command"]["id"], allowed["id"])

    def test_bridge_command_requires_explicit_member_permission(self):
        self.enqueue("hub-b","1998",action="bridge-control",operation="disconnect",
                     bridgeId="ysf_wide",destination="",client="",bridgeMode="")
        code, response = self.call("hub-b","asrplus-poll")
        self.assertEqual((code,response["command"]),(0,None))
        self.assertEqual(len(list((self.endpoint.ARCHIVE_ROOT / "hub-b").glob("*.json"))),1)

    def test_unrestricted_member_accepts_site_actions(self):
        command = self.enqueue("hub-b", "1998", action="maintenance-probe")
        code, response = self.call("hub-b", "asrplus-poll")
        self.assertEqual(response["command"]["id"], command["id"])

    def test_endpoint_command_limits(self):
        code, response = self.call("hub-c", "asrplus-update-status", {})
        self.assertEqual(code, 1)
        self.assertIn("does not accept update-status", response["error"])
        for hub in ("hub-a", "nope", "HUB-B"):
            code, response = self.call(hub, "asrplus-poll")
            self.assertEqual((code, response["error"]), (1, "unknown member"))
        code, response = self.call("hub-b", "", {})
        self.assertEqual((code, response["error"]), (1, "command not allowed"))
        code, response = self.call("hub-b", "maintenance-clearance", {})
        self.assertEqual((code, response["error"]), (1, "command not allowed"))

    def test_status_identity_is_bound_to_key(self):
        backup = {"state": "saved", "enabled": True, "keep": 14, "hour": 4, "copies": 3,
                  "checkedUtc": "2026-12-20T10:00:00+00:00", "latestUtc": "2026-12-20T10:00:00+00:00",
                  "zone": "EST", "checkedLocal": "2026-12-20 05:00 EST",
                  "latestLocal": "<invalid>", "archive": "must-not-pass"}
        code, response = self.call("hub-b", "asrplus-status",
                                   self.status("hub-b", "1998", settings_backup=backup,
                                               bridge_inventory={"activeMode": "dmr", "cards": [{
                                                   "id": "dmr_main", "mode": "dmr", "node": "1999",
                                                   "title": "DMR Net", "cardType": "dmr_net",
                                                   "selected": True, "linkControl": True, "kickControl": True,
                                                   "destinations": [{"value": "3100", "label": "TG 3100"}],
                                                   "clients": [{"identity": "N0CALL", "connectedSinceEpoch": 10}],
                                               }]}))
        self.assertEqual((code, response), (0, {"ok": True}))
        stored = json.loads((self.endpoint.STATUS_ROOT / "hub-b.json").read_text())
        self.assertEqual(stored["connection_status"]["nodes"][0]["node"], "2000")
        self.assertNotIn("maintenance_capacity", stored)
        self.assertEqual(stored["settings_backup"]["copies"], 3)
        self.assertNotIn("archive", stored["settings_backup"])
        self.assertEqual(stored["settings_backup"]["checkedLocal"], "2026-12-20 05:00 EST")
        self.assertEqual(stored["settings_backup"]["latestLocal"], "")
        self.assertEqual(stored["bridge_inventory"]["cards"][0]["clients"][0]["identity"], "N0CALL")
        code, response = self.call("hub-b", "asrplus-status", self.status("hub-c", "1997"))
        self.assertEqual((code, response["error"]), (1, "status identity mismatch"))

    def test_site_hooks_extend_and_are_trust_checked(self):
        site = self.endpoint.SITE_HOOKS_PATH
        site.parent.mkdir()
        site.write_text(
            "COMMANDS = {'state': lambda: b'{\"state\": 1}', 'site-ping': lambda hub, payload: {'ok': True, 'hub': hub}}\n"
            "def status_extra(hub, node, payload):\n    return {'site_extra': node}\n")
        os.chmod(site.parent, 0o700)
        os.chmod(site, 0o600)
        self.endpoint.SITE_HOOKS_OWNER = os.geteuid()
        code, response = self.call("hub-b", "site-ping", {})
        self.assertEqual(response, {"ok": True, "hub": "hub-b"})
        self.call("hub-b", "asrplus-status", self.status("hub-b", "1998"))
        stored = json.loads((self.endpoint.STATUS_ROOT / "hub-b.json").read_text())
        self.assertEqual(stored["site_extra"], "1998")
        code, response = self.call("hub-c", "site-ping", {})
        self.assertIn("does not accept site-ping", response["error"])
        with writable_by_others(site):
            code, response = self.call("hub-b", "site-ping", {})
        self.assertEqual(code, 1)
        self.assertIn("untrusted site hooks", response["error"])
        self.endpoint.SITE_HOOKS_OWNER = os.geteuid() + 1
        code, response = self.call("hub-b", "site-ping", {})
        self.assertIn("untrusted site hooks", response["error"])

    def test_missing_network_refuses(self):
        with mock.patch.object(self.endpoint.asrplus_network, "load",
                               lambda *a: REAL_LOAD(self.base / "missing.json")):
            code, response = self.call("hub-b", "asrplus-poll")
        self.assertEqual(code, 1)
        self.assertIn("unavailable", response["error"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
