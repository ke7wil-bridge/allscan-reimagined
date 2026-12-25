#!/usr/bin/env python3
"""ASR bridge discovery for the ASRPlus dashboard, offline."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
import asrplus_bridge_inventory as inventory  # noqa: E402


class InventoryTest(unittest.TestCase):
    def test_collects_only_bounded_asr_capabilities(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, clients, runtime = root / "config.json", root / "clients.json", root / "runtime"
            runtime.mkdir()
            config.write_text(json.dumps({"netBridgeMode": "ysf", "bridges": [
                {"id": "ysf_wide", "mode": "ysf", "node": "1999", "title": "Wide YSF",
                 "cardType": "ysf_net", "allowTune": True, "bridgePermission": "approved",
                 "approvedDestinations": ["12345"]},
                {"id": "bad/id", "mode": "dmr", "cardType": "dmr_net"},
            ]}))
            clients.write_text(json.dumps({"ysf_net": [
                {"callsign": "N0CALL", "connected_since_epoch": 123},
                {"callsign": "bad\nname"},
            ]}))
            (runtime / "destinations-ysf_wide.json").write_text(json.dumps({"destinations": [
                {"id": "54321", "name": "Reflector One"}, {"id": "x", "name": "bad"},
            ]}))
            result = inventory.collect(config_path=config, clients_path=clients, ysf_root=runtime)
            self.assertEqual(result["activeMode"], "ysf")
            self.assertEqual(len(result["cards"]), 1)
            card = result["cards"][0]
            self.assertTrue(card["selected"] and card["linkControl"])
            # Net Bridge cards have no Kick in ASR; never offer one remotely.
            self.assertFalse(card["kickControl"])
            self.assertEqual(card["clients"], [{"identity": "N0CALL", "connectedSinceEpoch": 123}])
            self.assertEqual([row["value"] for row in card["destinations"]], ["12345", "54321"])

    def test_only_the_selected_dmr_network_is_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            rows = [{"id": f"dmr_{name}_net", "mode": "dmr", "node": "1999", "cardType": "dmr_net",
                     "dmrNetwork": name} for name in ("tgif", "freedmr")]
            for saved, expected in (("freedmr", "dmr_freedmr_net"), ("", "dmr_tgif_net")):
                config.write_text(json.dumps({"netBridgeMode": "dmr", "netBridgeDmrNetwork": saved, "bridges": rows}))
                result = inventory.collect(config_path=config, clients_path=root / "none.json", ysf_root=root)
                self.assertEqual([card["id"] for card in result["cards"] if card["selected"]], [expected])
            config.write_text(json.dumps({"netBridgeMode": "dmr", "bridges": rows[1:]}))
            result = inventory.collect(config_path=config, clients_path=root / "none.json", ysf_root=root)
            self.assertTrue(result["cards"][0]["selected"])

    def test_member_payload_is_sanitized(self):
        result = inventory.sanitize({"activeMode": "dmr", "cards": [{
            "id": "dmr_main", "mode": "dmr", "node": "1999", "title": "DMR\nBridge",
            "cardType": "dmr_net", "selected": True, "linkControl": True, "kickControl": True,
            "destinations": [{"value": "3100", "label": "TG 3100"}, {"value": ";bad"}],
            "clients": [{"identity": "K7ABC", "connectedSinceEpoch": 10}, {"identity": "x\ny"}],
        }]})
        self.assertEqual(result["cards"][0]["title"], "DMR Bridge")
        self.assertEqual(result["cards"][0]["destinations"], [{"value": "3100", "label": "TG 3100"}])
        self.assertEqual(result["cards"][0]["clients"], [{"identity": "K7ABC", "connectedSinceEpoch": 10}])


if __name__ == "__main__":
    unittest.main()


class NetBridgeCatalogTests(unittest.TestCase):
    """ASRPlus mirrors ASR's Net Bridge keys, labels and card titles; no list of its own."""

    def test_dmr_networks_use_asr_keys_labels_and_titles(self):
        from asrplus_bridge_control import net_key, active_key, valid_net_key, plan
        import asrplus_bridge_inventory as inv
        rows = [{"id": "dmr_a", "mode": "dmr", "cardType": "dmr_net", "dmrNetwork": "freedmr",
                 "dmrNetworkLabel": "FreeDMR", "node": "1999", "title": "x"},
                {"id": "dmr_b", "mode": "dmr", "cardType": "dmr_net", "dmrNetwork": "tgif", "node": "1999"},
                {"id": "ysf", "mode": "ysf", "cardType": "ysf_net", "node": "1999"},
                {"id": "dmr_std", "mode": "dmr", "cardType": "standard", "dmrNetwork": "amcomm", "title": "DMR Bridge"}]
        import tempfile, json, pathlib
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "config.json")
            path.write_text(json.dumps({"netBridgeMode": "dmr", "netBridgeDmrNetwork": "freedmr", "bridges": rows}))
            result = inv.collect(config_path=path, clients_path=pathlib.Path(tmp, "none"),
                                 kick_supported=lambda row: False)
        cards = {c["id"]: c for c in result["cards"]}
        self.assertEqual(result["activeKey"], "dmr-freedmr")
        self.assertEqual(cards["dmr_a"]["netKey"], "dmr-freedmr")
        self.assertEqual(cards["dmr_a"]["netLabel"], "DMR \u2013 FreeDMR")
        self.assertTrue(cards["dmr_a"]["selected"])
        self.assertFalse(cards["dmr_b"]["selected"])
        self.assertEqual(cards["ysf"]["netLabel"], "YSF")
        self.assertEqual(cards["dmr_a"]["title"], "Net Bridge")
        self.assertEqual(cards["dmr_std"]["title"], "DMR AmComm")
        self.assertEqual(inv.sanitize(result)["cards"][0]["netKey"], "dmr-freedmr")
        self.assertTrue(valid_net_key("dmr-vkdmr") and not valid_net_key("dmr-../x"))
        self.assertEqual(plan({"operation": "mode", "bridgeMode": "dmr-vkdmr"}, rows[0], "a")[0][0][-1], "dmr-vkdmr")
        steps = plan({"operation": "connect", "bridgeId": "dmr_a", "destination": "91"}, rows[0], "a",
                     active_mode="dmr-tgif")
        self.assertEqual(steps[0][0][-1], "dmr-freedmr")
