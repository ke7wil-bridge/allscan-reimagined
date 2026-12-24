#!/usr/bin/env python3
"""Behavior of remote ASRPlus bridge controls, end to end and offline.

Pins the three faults that held PRs 727-730:
1. Kick went to the Zello-only Global Ban helper for every bridge.
2. An operation longer than the master's 15 s lease was redelivered and the
   duplicate answered "uncertain" before the real result existed.
3. Connect on a Net Bridge card skipped the Net Bridge mode switch.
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
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_bridge_control as bridge  # noqa: E402
import asrplus_bridge_inventory as inventory  # noqa: E402
from asrplus_command_integrity import sign_command  # noqa: E402


def load_agent():
    path = ROOT / "member/asrplus-agent"
    loader = importlib.machinery.SourceFileLoader("asrplus_agent_behavior_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Recorder:
    """Stands in for ASR's helpers; answers like them and records each run."""

    def __init__(self, replies=None):
        self.calls: list[list[str]] = []
        self.replies = replies or {}

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        code, payload = self.replies.get(argv[0], (0, {"ok": True, "message": "done"}))
        return subprocess.CompletedProcess(argv, code, json.dumps(payload) + "\n", "")


class BridgeBehaviorBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "config.json"
        self.ysf = self.root / "ysf"
        self.ysf.mkdir()
        self.write_config("dmr")
        (self.ysf / "destinations-ysf_net.json").write_text(json.dumps({
            "bridgeId": "ysf_net", "destinations": [
                {"id": "54321", "name": "America Link"}, {"id": "11111", "name": "Twin"},
                {"id": "22222", "name": "Twin"}]}))
        self.original_kick = bridge.kick_supported

    def tearDown(self):
        bridge.kick_supported = self.original_kick
        self.temp.cleanup()

    def write_config(self, active):
        self.config.write_text(json.dumps({"netBridgeMode": active, "bridges": [
            {"id": "dmr_net", "mode": "dmr", "cardType": "dmr_net", "node": "1999"},
            {"id": "ysf_net", "mode": "ysf", "cardType": "ysf_net", "node": "1999"},
            {"id": "p25_net", "mode": "p25", "cardType": "p25_net", "node": "1999"},
            {"id": "managed", "mode": "dmr", "cardType": "dmr_net", "node": "1999",
             "managedNetControl": True},
            {"id": "dmr_std", "mode": "dmr", "cardType": "standard", "node": "1002"},
            {"id": "ysf_std", "mode": "ysf", "cardType": "standard", "node": "1003"},
            {"id": "zello", "mode": "zello", "cardType": "standard", "node": "1004"},
            {"id": "dstar_std", "mode": "dstar", "cardType": "standard", "node": "1006"},
        ]}))

    def run_request(self, request, recorder=None, kick=True):
        bridge.kick_supported = lambda row, **_: kick
        recorder = recorder or Recorder()
        result = bridge.execute({"actor": "admin", **request}, config_path=self.config,
                                ysf_runtime=self.ysf, runner=recorder)
        return result, recorder.calls


class KickTests(BridgeBehaviorBase):
    def test_standalone_bridges_kick_through_asr_per_bridge_helper(self):
        reply = {bridge.STANDALONE_KICK_HELPER: (0, {"ok": True, "verified": True, "removed": 1})}
        result, calls = self.run_request({"operation": "kick", "bridgeId": "ysf_std",
                                          "client": "n0call"}, Recorder(reply))
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [[bridge.STANDALONE_KICK_HELPER, "kick", "ysf_std", "N0CALL",
                                  "--actor", "admin"]])
        self.assertNotIn(bridge.ZELLO_KICK_HELPER, [call[0] for call in calls])

    def test_dstar_kicks_through_standalone_helper_but_has_no_link_or_mode_control(self):
        reply = {bridge.STANDALONE_KICK_HELPER: (0, {"ok": True, "verified": True, "removed": 1})}
        result, calls = self.run_request({"operation": "kick", "bridgeId": "dstar_std",
                                          "client": "n0call"}, Recorder(reply))
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [[bridge.STANDALONE_KICK_HELPER, "kick", "dstar_std", "N0CALL",
                                  "--actor", "admin"]])
        with self.assertRaises(bridge.BridgeControlError):
            bridge.clean_request({"operation": "mode", "bridgeId": "dmr_net", "bridgeMode": "dstar"})
        with self.assertRaises(bridge.BridgeControlError):
            bridge.plan(bridge.clean_request({"operation": "connect", "bridgeId": "dstar_std",
                                              "destination": "REF001"}),
                        {"id": "dstar_std", "mode": "dstar", "cardType": "standard"}, "admin")

    def test_dmr_kick_needs_and_passes_the_current_client_id(self):
        reply = {bridge.STANDALONE_KICK_HELPER: (0, {"ok": True, "verified": True, "removed": 1})}
        refused, calls = self.run_request({"operation": "kick", "bridgeId": "dmr_std",
                                           "client": "K7ABC"}, Recorder(reply))
        self.assertEqual((refused["ok"], calls), (False, []))
        result, calls = self.run_request({"operation": "kick", "bridgeId": "dmr_std",
                                          "client": "K7ABC B", "clientId": "3101234"}, Recorder(reply))
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [[bridge.STANDALONE_KICK_HELPER, "kick", "dmr_std", "K7ABC",
                                  "--actor", "admin", "--client-id", "3101234"]])

    def test_unverified_standalone_kick_is_reported_as_failed(self):
        for payload in ({"ok": True, "verified": False, "removed": 1},
                        {"ok": True, "verified": True, "removed": 0}, {"ok": True}):
            with self.subTest(payload=payload):
                result, _ = self.run_request({"operation": "kick", "bridgeId": "ysf_std", "client": "N0CALL"},
                                             Recorder({bridge.STANDALONE_KICK_HELPER: (0, payload)}))
                self.assertFalse(result["ok"])

    def test_zello_kick_uses_global_ban_helper_with_exact_name_encoding(self):
        result, calls = self.run_request({"operation": "kick", "bridgeId": "zello",
                                          "client": "Jo Ham"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [[bridge.ZELLO_KICK_HELPER, "kick",
                                  "ZELLO_EXACT_HEX_" + b"JO HAM".hex().upper(), "ZELLO",
                                  "--actor", "admin"]])

    def test_no_kick_where_asr_has_no_verified_backend(self):
        result, calls = self.run_request({"operation": "kick", "bridgeId": "ysf_std",
                                          "client": "N0CALL"}, kick=False)
        self.assertEqual((result["ok"], result["exitCode"], calls), (False, 2, []))
        net_card = json.loads(self.config.read_text())["bridges"][0]
        self.assertFalse(self.original_kick(net_card))

    def test_kick_capability_mirrors_asr_manifest_rules(self):
        root = self.root / "standalone"
        (root / "ysf_std").mkdir(parents=True)
        now = int(time.time())
        manifest = {"schema": 1, "bridgeId": "ysf_std", "mode": "ysf", "healthy": True,
                    "heartbeatEpoch": now, "adapter": "ysf-native", "kickClient": True,
                    "enforcementEvidence": "relay-observed-v1", "kickRequiresCurrentSession": True,
                    "kickContract": "disconnect-hold-v1", "kickAllowsImmediateReconnect": False,
                    "kickHoldSeconds": 60}
        path = root / "ysf_std/capabilities.json"
        row = {"id": "ysf_std", "mode": "ysf", "cardType": "standard"}
        owned_by_root = os.geteuid() == 0

        def supported(value):
            path.write_text(json.dumps(value))
            return bridge.kick_supported(row, now=now, standalone_root=root, executable=lambda _: True)

        # Offline runs are not root, so the root-owned manifest rule refuses.
        self.assertEqual(supported(manifest), owned_by_root)
        self.assertFalse(supported(dict(manifest, kickClient=False)))
        self.assertFalse(supported(dict(manifest, heartbeatEpoch=now - 300)))
        self.assertFalse(supported(dict(manifest, bridgeId="other")))
        self.assertFalse(bridge.kick_supported(row, now=now, standalone_root=root,
                                               executable=lambda _: False))

    def test_inventory_offers_kick_only_where_supported_and_carries_dmr_ids(self):
        clients = self.root / "clients.json"
        clients.write_text(json.dumps({"dmr_std": [{"callsign": "K7ABC", "dmrid": "3101234"}],
                                       "ysf_std": [{"callsign": "N0CALL"}]}))
        result = inventory.collect(config_path=self.config, clients_path=clients, ysf_root=self.ysf,
                                   kick_supported=lambda row: row["id"] == "dmr_std")
        cards = {card["id"]: card for card in result["cards"]}
        self.assertTrue(cards["dmr_std"]["kickControl"])
        self.assertFalse(cards["ysf_std"]["kickControl"])
        self.assertEqual(cards["dmr_std"]["clients"][0]["clientId"], "3101234")
        copied = inventory.sanitize(result)
        self.assertEqual({card["id"]: card["clients"] for card in copied["cards"]}["dmr_std"],
                         cards["dmr_std"]["clients"])


class NetBridgeModeTests(BridgeBehaviorBase):
    def test_connect_switches_net_bridge_mode_first(self):
        result, calls = self.run_request({"operation": "connect", "bridgeId": "p25_net",
                                          "destination": "10200"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls[0], [bridge.MODE_HELPER, "--mode", "p25"])
        self.assertEqual(calls[1][:3], [bridge.HELPERS["p25"], "connect", "p25_net"])

    def test_connect_in_active_mode_does_not_switch(self):
        _, calls = self.run_request({"operation": "connect", "bridgeId": "dmr_net",
                                     "destination": "3100"})
        self.assertEqual(calls, [[bridge.HELPERS["dmr"], "--connect", "dmr_net", "3100",
                                  "--user", "admin"]])

    def test_failed_mode_switch_never_connects(self):
        result, calls = self.run_request(
            {"operation": "connect", "bridgeId": "ysf_net", "destination": "54321"},
            Recorder({bridge.MODE_HELPER: (1, {"ok": False, "error": "busy"})}))
        self.assertFalse(result["ok"])
        self.assertIn("mode switch failed", result["message"])
        self.assertEqual([call[0] for call in calls], [bridge.MODE_HELPER])

    def test_managed_dmr_and_ysf_names_use_asr_helpers(self):
        _, calls = self.run_request({"operation": "connect", "bridgeId": "managed",
                                     "destination": "3100"})
        self.assertEqual(calls, [[bridge.MANAGED_DMR_HELPER, "--bridge", "managed",
                                  "--connect", "3100"]])
        self.write_config("ysf")
        _, calls = self.run_request({"operation": "connect", "bridgeId": "ysf_net",
                                     "destination": "america link"})
        self.assertEqual(calls[0][:4], [bridge.HELPERS["ysf"], "--connect", "ysf_net", "54321"])
        ambiguous, calls = self.run_request({"operation": "connect", "bridgeId": "ysf_net",
                                             "destination": "Twin"})
        self.assertEqual((ambiguous["ok"], calls), (False, []))


class SlowOperationTests(unittest.TestCase):
    """A bridge change slower than the master's 15 s lease keeps its real result."""

    def setUp(self):
        self.agent = load_agent()
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        key = root / "node.key"
        key.write_text("ab" * 32)
        key.chmod(0o600)
        self.config = {"hub": "hub-b", "node": "2002", "allowedActions": ["bridge-control"],
                       "commandLedger": str(root / "ledger.json"),
                       "bridgeBroker": {"requests": str(root / "requests"),
                                        "results": str(root / "results")},
                       "commandIntegrity": {"mode": "required", "keyId": "hub-b-k1",
                                            "keyFile": str(key)}}
        self.command = sign_command({
            "id": "c" * 32, "hub": "hub-b", "localNode": "2002", "action": "bridge-control",
            "node": "", "permanent": False, "actor": "admin", "operation": "connect",
            "bridgeId": "p25_net", "destination": "10200", "client": "", "clientId": "",
            "bridgeMode": ""}, bytes.fromhex("ab" * 32), "hub-b-k1")

    def tearDown(self):
        self.temp.cleanup()

    def test_waits_long_enough_for_mode_switch_plus_connect(self):
        self.assertGreaterEqual(self.agent.BRIDGE_WAIT_SECONDS, 2 * bridge.STEP_TIMEOUT)
        unit = (ROOT / "package/systemd/asrplus-agent.service").read_text()
        timeout = int(unit.split("TimeoutStartSec=")[1].split()[0])
        self.assertGreater(timeout, self.agent.BRIDGE_WAIT_SECONDS)
        broker_unit = (ROOT / "package/systemd/asrplus-bridge-broker.service").read_text()
        self.assertGreater(int(broker_unit.split("TimeoutStartSec=")[1].split()[0]), bridge.MAX_SECONDS - 1)

    def test_broker_start_does_not_block_or_crash_on_systemctl_timeout(self):
        seen = []

        def slow_systemctl(argv, **kwargs):
            seen.append(argv)
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

        original = self.agent.subprocess.run
        self.agent.subprocess.run = slow_systemctl
        try:
            outcome = self.agent.broker_bridge(self.config, self.command, wait_seconds=0.1)
        finally:
            self.agent.subprocess.run = original
        self.assertEqual((outcome["ok"], outcome["exitCode"]), (False, 75))
        self.assertIn("--no-block", seen[0])

    def test_redelivery_while_running_waits_for_the_real_result(self):
        release = threading.Event()
        first: dict = {}

        def slow_broker(config, command, **_):
            release.wait(10)  # stands in for a connect longer than the 15 s lease
            return {"ok": True, "exitCode": 0, "message": "connected"}

        self.agent.broker_bridge = slow_broker
        worker = threading.Thread(target=lambda: first.update(
            self.agent.execute_once(self.config, self.command)))
        worker.start()
        deadline = time.monotonic() + 5
        while not Path(self.config["commandLedger"]).exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        # The master's lease ran out and it delivered the same command again.
        with self.assertRaises(self.agent.CommandBusy):
            self.agent.execute_once(self.config, self.command)
        release.set()
        worker.join(10)
        self.assertTrue(first["ok"])
        # The next redelivery gets the stored real result, not "uncertain".
        again = self.agent.execute_once(self.config, self.command)
        self.assertEqual((again["ok"], again["message"]), (True, "connected"))

    def test_master_gives_commands_time_and_treats_busy_as_still_in_flight(self):
        source = (ROOT / "controller/asrplus-remote-endpoint").read_text()
        timeout = int(source.split("COMMAND_TIMEOUT = ")[1].split()[0])
        self.assertGreater(timeout, self.agent.BRIDGE_WAIT_SECONDS)
        self.assertIn('response.get("busy") is True', source)


if __name__ == "__main__":
    unittest.main()
