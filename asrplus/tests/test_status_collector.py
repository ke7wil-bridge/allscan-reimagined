#!/usr/bin/env python3
"""ASRPlus dashboard status collector, offline.

Uses documentation node numbers and temporary files; never touches Asterisk or
a live feed. Run: python3 asrplus/tests/test_status_collector.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_network  # noqa: E402

COLLECTOR = ROOT / "controller" / "asrplus-status"
EXAMPLE = {
    "schema": 1, "networkId": "example-net", "name": "Example Network",
    "hubs": [
        {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
        {"id": "hub-b", "node": "1998", "label": "Hub B"},
        {"id": "hub-c", "node": "1997", "label": "Hub C",
         "actions": ["connect", "disconnect", "ban", "unban", "ban-list"], "permanentLinks": False},
        {"id": "hub-d", "node": "1996", "label": "Hub D",
         "actions": ["connect", "disconnect", "drop-client"]},
    ],
}


def load_collector():
    loader = importlib.machinery.SourceFileLoader("asrplus_status_under_test", str(COLLECTOR))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.collector = load_collector()
        self.network = asrplus_network.parse(EXAMPLE)
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.collector.STATUS_ROOT = self.base / "remote-status"
        self.collector.DEFAULT_COLLECTOR_HOOKS = self.base / "site" / "asrplus_collector_hooks.py"
        self.settings = {"hubs": {"hub-a": {"statusFile": str(self.base / "local.json")}}}

    def tearDown(self):
        self.temp.cleanup()

    def test_hubs_come_from_the_network(self):
        config = self.collector.collector_config(self.network, self.settings)
        hubs = config["hubs"]
        self.assertEqual([hub["id"] for hub in hubs], ["hub-a", "hub-b", "hub-c", "hub-d"])
        self.assertEqual([hub["local"] for hub in hubs], [True, False, False, False])
        self.assertEqual(hubs[1]["name"], "Hub B")
        self.assertEqual(hubs[1]["statusFile"], str(self.base / "remote-status" / "hub-b.json"))
        self.assertEqual(config["stateFile"], "")
        # Restricted without drop-client: no moderation; with it: allowed.
        self.assertIs(hubs[2]["moderationAvailable"], False)
        self.assertNotIn("moderationAvailable", hubs[3])
        self.assertNotIn("moderationAvailable", hubs[1])

    def test_settings_fail_closed(self):
        bad = [
            {"hubs": {"hub-z": {}, **self.settings["hubs"]}},
            {"hubs": {"hub-a": {"statusFile": "relative.json"}}},
            {"hubs": {"hub-a": {"statusFile": "/x", "unknown": 1}}},
            {"hubs": {"hub-a": {"statusFile": "/x"}, "hub-b": {"staleAfterSeconds": "60"}}},
            {"hubs": {"hub-a": {"statusFile": "/x"}}, "stateFile": "state.json"},
        ]
        for settings in bad:
            with self.subTest(settings=settings), self.assertRaises(self.collector.ConfigError):
                self.collector.collector_config(self.network, settings)
        path = self.base / "dashboard.json"
        path.write_text(json.dumps({"surprise": True}))
        with self.assertRaises(self.collector.ConfigError):
            self.collector.read_settings(path)
        self.assertEqual(self.collector.read_settings(self.base / "absent.json"), {})

    def test_stock_controller_needs_no_settings(self):
        # A stock controller reads its own links from ASR's live cache.
        hubs = self.collector.collector_config(self.network, {})["hubs"]
        self.assertTrue(hubs[0]["local"])
        self.assertNotIn("statusFile", hubs[0])
        self.assertNotIn("statusUrl", hubs[0])

    def test_stock_site_settings(self):
        self.collector.configure(self.network, {})
        self.assertEqual(set(self.collector.BRIDGE_DESTINATIONS.values()), {""})
        self.assertEqual(self.collector.IAX_CLIENT_CONTEXT, "")
        self.assertIsNone(self.collector.EXTERNAL_M17)
        self.assertIsNone(self.collector.SITE_HOOKS)
        self.assertEqual(self.collector.NETWORK_NODES, {"1999", "1998", "1997", "1996"})

    def test_site_settings_validated(self):
        good = {"bridgeDestinations": {"dmr": "TG 1"}, "iaxClientContext": "iax-web",
                "externalM17": {"relay": "1998", "origin": "1990", "bridge": "1005",
                                "evidence": "/var/lib/example/m17.json"}}
        self.collector.configure(self.network, good)
        self.assertEqual(self.collector.BRIDGE_DESTINATIONS["dmr"], "TG 1")
        self.assertEqual(self.collector.EXTERNAL_M17["relay"], "1998")
        for bad in ({"bridgeDestinations": {"zello": "x"}}, {"iaxClientContext": "bad context"},
                    {"externalM17": {"relay": "1998"}},
                    {"externalM17": dict(good["externalM17"], evidence="m17.json")},
                    {"extraWatchedFiles": ["relative"]}, {"siteHooks": "hooks.py"}):
            with self.subTest(settings=bad), self.assertRaises(self.collector.ConfigError):
                self.collector.configure(self.network, bad)

    def external_fixture(self, now):
        hub = {"id": "hub-a", "local": True, "stale": False, "connections": [{"node": "1998"}],
               "talkers": [{"node": "1998", "source": "AllStar", "current": True,
                            "startedEpoch": now - 5, "eventEpoch": now}]}
        evidence = {"schema": 1, "origin": "1990", "bridge": "1005", "relay": "1998",
                    "generated": now, "events": [{"current": True, "callsign": "N0CALL",
                                                  "start": now - 5, "end": 0,
                                                  "relayStart": now - 5, "relayEnd": 0}]}
        return hub, evidence

    def test_external_m17_needs_site_settings(self):
        now = int(time.time())
        hub, evidence = self.external_fixture(now)
        self.collector.configure(self.network, {})
        self.assertEqual(self.collector.reconcile_external_m17([hub], now, evidence), 0)
        self.collector.configure(self.network, {"externalM17": {
            "relay": "1998", "origin": "1990", "bridge": "1005", "evidence": "/nonexistent"}})
        self.assertEqual(self.collector.reconcile_external_m17([hub], now, evidence), 1)
        self.assertEqual(hub["talkers"][0]["displayNode"], "1990/1005")
        self.assertEqual(hub["talkers"][0]["callsign"], "N0CALL")

    def test_talker_labels(self):
        label = self.collector.talker_hub_label
        self.assertEqual(label({"id": "hub-a", "local": True, "name": ""}), "Controller")
        self.assertEqual(label({"id": "hub-a", "local": True, "name": "Hub A"}), "Hub A")
        self.assertEqual(label({"id": "hub-b", "name": "West Hub"}), "West")
        self.assertEqual(label({"id": "hub-b", "name": "West Hub", "talkerLabel": "W"}), "W")

    def test_snapshot_from_network(self):
        network_path = self.base / "network.json"
        network_path.write_text(json.dumps(EXAMPLE))
        settings_path = self.base / "dashboard.json"
        settings_path.write_text(json.dumps(self.settings))
        now = int(time.time())
        (self.base / "local.json").write_text(json.dumps({"generated_epoch": now}))
        self.collector.STATUS_ROOT.mkdir()
        (self.collector.STATUS_ROOT / "hub-b.json").write_text(json.dumps({
            "generated_epoch": now, "talker_authority": "asr", "talker_source_epoch": now,
            "connection_status": {"nodes": [{"node": "2001", "mode": "T", "direction": "IN"}],
                                  "pending_nodes": []},
            "bridge_inventory": {"activeMode": "dmr", "cards": [{
                "id": "dmr_main", "mode": "dmr", "node": "1999", "title": "DMR Net",
                "cardType": "dmr_net", "selected": True, "linkControl": True, "kickControl": True,
                "destinations": [{"value": "3100", "label": "TG 3100"}],
                "clients": [{"identity": "N0CALL", "connectedSinceEpoch": now - 60}],
            }]}}))
        config = self.collector.load_config(settings_path, network_path)
        self.assertIn(str(network_path), self.collector.watched_files(config, settings_path))
        snapshot = self.collector.build_snapshot(config, persist_echo=False)
        hubs = {hub["id"]: hub for hub in snapshot["hubs"]}
        self.assertEqual(list(hubs), ["hub-a", "hub-b", "hub-c", "hub-d"])
        self.assertTrue(hubs["hub-a"]["local"])
        self.assertTrue(hubs["hub-b"]["available"])
        self.assertEqual([row["node"] for row in hubs["hub-b"]["connections"]], ["2001"])
        self.assertEqual(hubs["hub-b"]["bridgeCards"][0]["destinations"][0]["value"], "3100")
        self.assertEqual(hubs["hub-b"]["bridgeCards"][0]["clients"][0]["identity"], "N0CALL")
        self.assertFalse(hubs["hub-c"]["available"])
        self.assertFalse(hubs["hub-c"]["moderationAvailable"])
        self.assertIn("controllerReceivedEpochMs", snapshot["telemetry"])

    def test_site_admission_hook_is_trust_checked(self):
        site = self.collector.DEFAULT_COLLECTOR_HOOKS
        site.parent.mkdir()
        os.chmod(site.parent, 0o700)
        site.write_text("CALLS = []\n"
                        "def admission_summary(node, now=None):\n"
                        "    CALLS.append(node)\n    return {}\n")
        os.chmod(site, 0o600)
        self.collector.SITE_HOOKS_OWNER = os.geteuid()
        self.collector.configure(self.network, {})
        hub = {"id": "hub-a", "node": "1999", "local": True, "statusFile": str(self.base / "x.json")}
        self.collector.build_hub(hub, {}, {}, {}, int(time.time()), persist_echo=False)
        self.assertEqual(self.collector.SITE_HOOKS.CALLS, ["1999"])
        self.collector.SITE_HOOKS_OWNER = os.geteuid() + 1
        with self.assertRaises(PermissionError):
            self.collector.configure(self.network, {})

    def test_dashboard_shows_each_nodes_settings_state(self):
        import asrplus_policy_store as store
        store.STORE = self.base / "policy"
        self.collector.configure(self.network, {})
        key = bytes.fromhex("ab" * 32)
        member = {"id": "hub-b", "node": "1998", "local": False, "statusFile": str(self.base / "b.json")}
        built = lambda hub: self.collector.build_hub(hub, {}, {}, {}, int(time.time()), persist_echo=False)
        self.assertEqual(built(member)["settingsState"], "default")
        store.change("hub-b", "1998", key, "hub-b-k1", {"talkerHistoryRows": 5})
        self.assertEqual(built(member)["settingsState"], "pending")
        self.assertEqual(built({"id": "hub-a", "node": "1999", "local": True,
                                "statusFile": str(self.base / "x.json")})["settingsState"], "")

    def test_dashboard_projects_read_only_backup_status(self):
        self.collector.configure(self.network, {})
        status = self.base / "b.json"
        status.write_text(json.dumps({"generated_epoch": int(time.time()), "settings_backup": {
            "state": "saved", "enabled": True, "keep": 14, "hour": 4, "copies": 3,
            "checkedUtc": "2026-12-20T10:00:00+00:00", "latestUtc": "2026-12-20T10:00:00+00:00",
            "zone": "EST", "latestLocal": "2026-12-20 05:00 EST"}}))
        member = {"id": "hub-b", "node": "1998", "local": False, "statusFile": str(status)}
        backup = self.collector.build_hub(member, {}, {}, {}, int(time.time()), persist_echo=False)["settingsBackup"]
        self.assertEqual((backup["state"], backup["retention"], backup["copies"]), ("stale", 14, 3))
        self.assertEqual((backup["zone"], backup["latestLocal"]), ("EST", "2026-12-20 05:00 EST"))

    def test_missing_network_fails_closed(self):
        with self.assertRaises(asrplus_network.NetworkError):
            self.collector.load_config(self.base / "dashboard.json", self.base / "absent.json")

    def test_no_site_specific_identifiers(self):
        source = COLLECTOR.read_text(encoding="utf-8")
        for pattern in (r"\b6749[0-9]{2}\b", r"\b6418[0-9]{2}\b", r"\b53430\b", r"masterhub",
                        r"netoholics", r"kn4ewt", r"-hub\"", r"/opt/netoholics"):
            with self.subTest(pattern=pattern):
                self.assertIsNone(re.search(pattern, source, re.I))


if __name__ == "__main__":
    unittest.main()
