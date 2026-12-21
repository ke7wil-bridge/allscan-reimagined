#!/usr/bin/env python3
"""ASRPlus signed bridge-control adapter, offline."""
from __future__ import annotations

import json
import importlib.machinery
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_bridge_control as bridge  # noqa: E402
from asrplus_command_integrity import IntegrityError, sign_command  # noqa: E402


def load_broker():
    path = ROOT / "member/asrplus-bridge-broker"
    loader = importlib.machinery.SourceFileLoader("asrplus_bridge_broker_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BridgeControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Path(self.temp.name) / "config.json"
        self.config.write_text(json.dumps({"bridges": [
            {"id": "dmr_main", "mode": "dmr", "cardType": "dmr_net", "node": "1001"},
            {"id": "ysf_wide", "mode": "ysf", "cardType": "ysf_net", "node": "1002"},
            {"id": "m17_main", "mode": "m17", "cardType": "m17_net", "node": "1005"},
        ]}))

    def tearDown(self):
        self.temp.cleanup()

    def test_discovers_arbitrary_asr_bridge_ids(self):
        self.assertEqual(set(bridge.load_bridges(self.config)), {"dmr_main", "ysf_wide", "m17_main"})

    def test_builds_only_fixed_asr_helper_commands(self):
        dmr = bridge.load_bridges(self.config)["dmr_main"]
        request = bridge.clean_request({"operation": "connect", "bridgeId": "dmr_main",
                                        "destination": "3100"})
        self.assertEqual(bridge.arguments(request, dmr, "admin"),
                         [bridge.HELPERS["dmr"], "--connect", "dmr_main", "3100", "--user", "admin"])
        m17 = bridge.load_bridges(self.config)["m17_main"]
        request = bridge.clean_request({"operation": "connect", "bridgeId": "m17_main",
                                        "destination": "M17-USA A"})
        self.assertEqual(bridge.arguments(request, m17, "operator")[-4:],
                         ["--reflector", "M17-USA", "--module", "A"])

    def test_rejects_paths_extra_fields_and_wrong_target_shapes(self):
        bad = [
            {"operation": "connect", "bridgeId": "../../tmp/x", "destination": "3100"},
            {"operation": "connect", "bridgeId": "dmr_main", "destination": "3100; reboot"},
            {"operation": "disconnect", "bridgeId": "dmr_main", "destination": "3100"},
            {"operation": "kick", "bridgeId": "ysf_wide", "client": "N0CALL\nreboot"},
            {"operation": "mode", "bridgeId": "dmr_main", "bridgeMode": "zello"},
        ]
        for request in bad:
            with self.subTest(request=request), self.assertRaises(bridge.BridgeControlError):
                bridge.clean_request(request)

    def test_executes_current_asr_bridge_and_refuses_unknown_bridge(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, '{"ok":true,"message":"queued"}\n', "")

        command = {"operation": "disconnect", "bridgeId": "ysf_wide", "actor": "admin"}
        self.assertTrue(bridge.execute(command, config_path=self.config, runner=run)["ok"])
        self.assertEqual(calls[0][0], [bridge.HELPERS["ysf"], "--disconnect", "ysf_wide", "--user", "admin"])
        refused = bridge.execute({**command, "bridgeId": "not_configured"},
                                 config_path=self.config, runner=run)
        self.assertEqual((refused["ok"], refused["exitCode"]), (False, 2))
        self.assertEqual(len(calls), 1)


class BridgeBrokerTests(unittest.TestCase):
    def test_reverifies_signature_and_rejects_tampering(self):
        broker = load_broker()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            requests, results = root / "requests", root / "results"
            requests.mkdir()
            key = root / "node.key"
            key.write_text("ab" * 32)
            key.chmod(0o600)
            config = root / "agent.json"
            config.write_text(json.dumps({"hub": "hub-b", "node": "2002", "allowedActions": ["bridge-control"], "commandIntegrity": {
                "mode": "required", "keyId": "hub-b-k1", "keyFile": str(key)}}))
            now = int(time.time())
            unsigned = {"id": "a" * 32, "hub": "hub-b", "localNode": "2002",
                        "action": "bridge-control", "operation": "disconnect",
                        "bridgeId": "ysf_wide", "destination": "", "client": "",
                        "bridgeMode": "", "actor": "admin"}
            command = sign_command(unsigned, bytes.fromhex("ab" * 32), "hub-b-k1", now=now)
            (requests / ("a" * 32 + ".json")).write_text(json.dumps({"command": command}))
            calls = []
            original = broker.asrplus_bridge_control.execute
            broker.asrplus_bridge_control.execute = lambda *a, **k: (
                calls.append((a, k)) or {"ok": True, "exitCode": 0, "message": "done"})
            try:
                opted_in = json.loads(config.read_text())
                with self.assertRaises(IntegrityError):
                    broker.execute_request(requests / ("a" * 32 + ".json"),
                                           dict(opted_in, allowedActions=[]), now=now)
                self.assertEqual(broker.run_once(config, requests, results), 0)
                self.assertTrue(json.loads((results / ("a" * 32 + ".json")).read_text())["ok"])
                tampered = dict(command, bridgeId="other")
                (requests / ("b" * 32 + ".json")).write_text(json.dumps({
                    "command": dict(tampered, id="b" * 32)}))
                self.assertEqual(broker.run_once(config, requests, results), 1)
                self.assertFalse(json.loads((results / ("b" * 32 + ".json")).read_text())["ok"])
                self.assertEqual(len(calls), 1)
            finally:
                broker.asrplus_bridge_control.execute = original


if __name__ == "__main__":
    unittest.main()
