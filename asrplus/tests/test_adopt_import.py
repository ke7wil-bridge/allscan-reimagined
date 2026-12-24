#!/usr/bin/env python3
"""Adopt imports the network's own capacity and idle values, unchanged and not enforced.

Offline: a temporary root seeded with a Netoholics-style layout (a capacity
limit of 60, exempt stations, a pinned refusal recording, idle tiers at 54 and
58 stations, enforcing). Documentation node numbers and made-up names only.
Run: python3 asrplus/tests/test_adopt_import.py
"""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import os
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "common")]

import test_adopt  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_idle  # noqa: E402
import asrplus_policy  # noqa: E402
import asrplus_policy_store  # noqa: E402

KEY = bytes.fromhex("a" * 64)
AUDIO = bytes(range(256)) * 10  # 2,560 bytes of "u-law"
IDLE = {"mode": "enforce", "minimum_interval": 120, "maximum_hourly": 10, "approved_by": "operator"}
STATIONS = {"protected_nodes": {"2002": "net control", "2001": "repeater"},
            "whitelist": {"2004": {}, "2003": {}}}


class ImportTests(unittest.TestCase):
    put = test_adopt.AdoptTests.put
    run_setup = test_adopt.AdoptTests.run_setup

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.node = Path(self.temp.name) / "node"
        self.profile = Path(self.temp.name) / "profile.json"
        test_adopt.AdoptTests.seed(self, extras=True)
        # A third hub that has no command key yet.
        self.put("/etc/legacy/network.json", json.dumps({"hubs": [
            {"id": "alpha", "node": "1999", "name": "Alpha Hub"},
            {"id": "beta", "node": "1998", "name": "Beta Hub"},
            {"id": "gamma", "node": "1997", "name": "Gamma Hub"}]}))
        self.put("/etc/legacy-idle/config.json", json.dumps(IDLE), 0o600)
        self.put("/etc/legacy-maint/station-policy.json", json.dumps(STATIONS))
        sound = self.node / "var/lib/asterisk/sounds/custom/legacy-capacity.ulaw"
        sound.parent.mkdir(parents=True)
        sound.write_bytes(AUDIO)
        profile = json.loads(self.profile.read_text())
        profile["features"][1]["files"].append("/etc/legacy-maint/station-policy.json")
        profile["import"] = self.spec()
        self.write_profile(profile)
        # The master signs the exemption list, so the imported exemptions need its key.
        key = self.node / "etc/asrplus/master-ssh-key"
        key.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)], check=True)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def spec() -> dict:
        return {
            "limit": {"value": 60},
            "capacityMode": {"file": "/etc/legacy-capacity/config.json", "key": "mode"},
            "exemptBridges": {"value": ["1990"]},
            "exemptWhitelist": {"file": "/etc/legacy-maint/station-policy.json", "key": "whitelist", "keys": True},
            "recording": {"file": "/var/lib/asterisk/sounds/custom/legacy-capacity.ulaw",
                          "sha256": hashlib.sha256(AUDIO).hexdigest()},
            "idleMode": {"file": "/etc/legacy-idle/config.json", "key": "mode"},
            "idleTier1": {"stations": {"value": 54}, "seconds": {"value": 7200}},
            "idleTier2": {"stations": {"value": 58}, "seconds": {"value": 3600}},
            "idleMinInterval": {"file": "/etc/legacy-idle/config.json", "key": "minimum_interval"},
            "idleMaxPerHour": {"file": "/etc/legacy-idle/config.json", "key": "maximum_hourly"},
            "idleProtected": {"file": "/etc/legacy-maint/station-policy.json", "key": "protected_nodes",
                              "keys": True}}

    def write_profile(self, profile: dict) -> None:
        self.profile.write_text(json.dumps(profile))

    def edit_import(self, **changes) -> None:
        profile = json.loads(self.profile.read_text())
        profile["import"] |= changes
        self.write_profile(profile)

    def apply(self):
        return self.run_setup("adopt", "apply", "--profile", str(self.profile),
                              "--node", "1999", "--name", "Example Net", "--yes")

    def policy(self, hub: str) -> dict:
        record = asrplus_policy_store.read(hub, self.node / "var/lib/asrplus/policy")
        document = record["document"]
        asrplus_policy.verify_policy(document, KEY, "beta-1", hub, "1998")
        return asrplus_policy.effective(document["settings"])

    # ------------------------------------------------------------ tests

    def test_scan_previews_the_values_and_changes_nothing(self):
        before = test_adopt.tree_hashes(self.node)
        result = self.run_setup("adopt", "scan", "--profile", str(self.profile), "--node", "1999", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(test_adopt.tree_hashes(self.node), before)
        imported = json.loads(result.stdout)["import"]
        self.assertEqual(imported["problems"], [])
        values = imported["values"]
        self.assertEqual(values["limit"], 60)
        self.assertEqual(values["exempt"], {"bridges": ["1990"], "whitelist": {"on": True, "nodes": ["2003", "2004"]}})
        self.assertEqual(values["recording"]["sha256"], hashlib.sha256(AUDIO).hexdigest())
        idle = values["idle"]
        self.assertEqual(idle["mode"], 1)  # the existing system enforces; ASRPlus only watches
        self.assertEqual(asrplus_idle.tier_start(60, idle["tier1"]["percent"]), 54)
        self.assertEqual(asrplus_idle.tier_start(60, idle["tier2"]["percent"]), 58)
        self.assertEqual((idle["tier1"]["minutes"] * 60, idle["tier2"]["minutes"] * 60), (7200, 3600))
        self.assertEqual((idle["minInterval"], idle["maxPerHour"], idle["protected"]), (120, 10, ["2001", "2002"]))
        self.assertEqual(imported["legacy"], {"capacityEnforce": 1, "idleMode": 2})
        self.assertEqual(imported["held"], ["beta"])
        text = self.run_setup("adopt", "scan", "--profile", str(self.profile), "--node", "1999").stdout
        self.assertIn("Capacity limit: 60", text)
        self.assertIn("Idle tier 1: from 54 stations", text)
        self.assertIn("holds it as watch only", text)
        self.assertIn("Gamma Hub (node 1997): no command key yet", text)

    def test_apply_round_trips_the_values_with_nothing_enforced(self):
        before = test_adopt.tree_hashes(self.node)
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Imported the existing capacity and idle values unchanged", result.stdout)
        settings = self.policy("beta")
        # Nothing enforced: no capacity module, no refusals, idle at most watch-only.
        self.assertEqual((settings["capacity"], settings["capacityEnforce"], settings["idleMode"]), (0, 0, 1))
        # Identical values.
        self.assertEqual(settings["capacityLimit"], 60)
        self.assertTrue({"1990", "2003", "2004"} <= set(settings["capacityExempt"]))
        self.assertEqual(base64.b64decode(settings["capacityRecording"]["data"]), AUDIO)
        self.assertEqual(asrplus_idle.tier_start(60, settings["idleTier1Percent"]), 54)
        self.assertEqual(asrplus_idle.tier_start(60, settings["idleTier2Percent"]), 58)
        self.assertEqual((settings["idleTier1"], settings["idleTier1Minutes"]), (1, 120))
        self.assertEqual((settings["idleTier2"], settings["idleTier2Minutes"]), (1, 60))
        self.assertEqual((settings["idleMinInterval"], settings["idleMaxPerHour"]), (120, 10))
        self.assertEqual(settings["idleProtected"], ["2001", "2002"])
        # No signed settings for the hub without a key; master settings hold everyone.
        self.assertFalse((self.node / "var/lib/asrplus/policy/gamma.json").exists())
        network = json.loads((self.node / "etc/asrplus/capacity.json").read_text())
        self.assertEqual((network["enforce"], network["nodes"], network["held"]), (False, [], ["beta"]))
        # The existing system is untouched.
        after = test_adopt.tree_hashes(self.node)
        for name, digest in before.items():
            if name.startswith(("etc/legacy", "var/lib/asterisk", "etc/systemd")):
                self.assertEqual(after.get(name), digest, name)
        verify = self.run_setup("adopt", "verify")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_the_dashboard_keeps_the_held_values_and_enforces_nothing(self):
        self.assertEqual(self.apply().returncode, 0)
        revision = asrplus_policy_store.read("beta", self.node / "var/lib/asrplus/policy")["revision"]
        env = capnet.Env(self.node)
        # The dashboard's own push computes exactly what adopt signed: no new revision.
        net = capnet.network(env)
        self.assertEqual(capnet.load_settings(env, net)["held"], ["beta"])
        integrity = self.node / "etc/asrplus/command-integrity.json"
        original = integrity.read_text()
        payload = json.loads(original)
        payload["hubs"]["beta"]["keyFile"] = str(self.node / "etc/legacy/keys/beta.key")
        integrity.write_text(json.dumps(payload))
        capnet.push(env)
        self.assertEqual(asrplus_policy_store.read("beta", self.node / "var/lib/asrplus/policy")["revision"], revision)
        # A later limit change reaches the held member, still with nothing enforced.
        capnet.save(env, limit=61, actor="test")
        settings = self.policy("beta")
        self.assertEqual((settings["capacityLimit"], settings["capacity"], settings["capacityEnforce"],
                          settings["idleMode"]), (61, 0, 0, 1))
        self.assertEqual(base64.b64decode(settings["capacityRecording"]["data"]), AUDIO)

    def test_verify_catches_changed_values_and_tampered_settings(self):
        self.assertEqual(self.apply().returncode, 0)
        self.put("/etc/legacy-idle/config.json", json.dumps(IDLE | {"minimum_interval": 300}), 0o600)
        result = self.run_setup("adopt", "verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("capacity or idle values changed since adopting", result.stdout)
        self.put("/etc/legacy-idle/config.json", json.dumps(IDLE), 0o600)
        store = self.node / "var/lib/asrplus/policy/beta.json"
        record = json.loads(store.read_text())
        record["document"]["settings"]["capacityEnforce"] = 1
        store.write_text(json.dumps(record))
        result = self.run_setup("adopt", "verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("beta: its signed settings do not verify", result.stdout)

    def test_rollback_restores_the_node_exactly(self):
        before = test_adopt.tree_hashes(self.node)
        self.assertEqual(self.apply().returncode, 0)
        self.assertNotEqual(test_adopt.tree_hashes(self.node), before)
        result = self.run_setup("adopt", "rollback", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(test_adopt.tree_hashes(self.node), before)

    def refused(self, needle: str) -> None:
        before = test_adopt.tree_hashes(self.node)
        result = self.apply()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn(needle, result.stderr)
        self.assertIn("nothing was changed", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(test_adopt.tree_hashes(self.node), before)

    # ------------------------------------------------------------ members compared with the master

    def member_copy(self, name: str = "/etc/asrplus/adopt-values/1998.json", **files) -> dict:
        """What "adopt values" prints on Beta, whose own files are the master's plus the given changes."""
        original = {path: (self.node / path.lstrip("/")).read_bytes() for path in files}
        for path, content in files.items():
            (self.node / path.lstrip("/")).write_text(content)
        before = test_adopt.tree_hashes(self.node)
        result = self.run_setup("adopt", "values", "--profile", str(self.profile), "--node", "1998")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(test_adopt.tree_hashes(self.node), before)
        for path, content in original.items():
            (self.node / path.lstrip("/")).write_bytes(content)
        self.put(name, result.stdout, 0o600)
        self.edit_import(memberValues={"1998": name})
        return json.loads(result.stdout)

    def scan_text(self) -> str:
        return self.run_setup("adopt", "scan", "--profile", str(self.profile), "--node", "1999").stdout

    def test_a_member_without_a_copy_is_reported_as_not_compared(self):
        text = self.scan_text()
        self.assertIn("NOT COMPARED, these members may hold different values: Beta Hub (node 1998)", text)
        self.assertNotIn("different values: Beta Hub (node 1998), Gamma", text)  # Gamma gets no settings

    def test_a_member_with_the_same_values_is_imported(self):
        printed = self.member_copy()
        self.assertEqual((printed["node"], printed["values"]["limit"]), ("1998", 60))
        self.assertNotIn("signing_key", json.dumps(printed))
        text = self.scan_text()
        self.assertIn("Compared with Beta Hub (node 1998): the same", text)
        self.assertNotIn("NOT COMPARED", text)
        self.assertIn("Stated in the profile, so not read on any node: exemptBridges, idleTier1.seconds", text)
        self.assertEqual(self.apply().returncode, 0)
        self.assertEqual(self.run_setup("adopt", "verify").returncode, 0)

    def test_a_member_with_different_values_stops_the_import_and_names_them(self):
        self.member_copy(**{"/etc/legacy-idle/config.json": json.dumps(IDLE | {"minimum_interval": 300,
                                                                              "mode": "monitor"}),
                            "/etc/legacy-maint/station-policy.json": json.dumps(STATIONS | {"whitelist": {}})})
        self.refused("Beta Hub (node 1998) does not have the same values as this node: exempt stations, "
                     "idle disconnect mode, seconds between idle disconnects")

    def test_a_bad_member_copy_is_refused_plainly(self):
        printed = self.member_copy()
        name = "/etc/asrplus/adopt-values/1998.json"
        self.put(name, json.dumps(printed | {"node": "1997"}), 0o600)
        self.refused("is not what \"asrplus adopt values\" printed on node 1998")
        self.put(name, json.dumps({"schema": 1, "node": "1998", "values": [], "legacy": None}), 0o600)
        self.refused("does not have the same values")
        (self.node / name.lstrip("/")).unlink()
        self.refused(f"{name} is not on this node")
        self.edit_import(memberValues={"1234": name})
        self.refused("names node 1234, which is not a member")

    def test_malformed_idle_file_is_refused_plainly(self):
        self.put("/etc/legacy-idle/config.json", "{not json", 0o600)
        self.refused("/etc/legacy-idle/config.json is not valid JSON")

    def test_recording_that_does_not_match_its_pin_is_refused(self):
        (self.node / "var/lib/asterisk/sounds/custom/legacy-capacity.ulaw").write_bytes(AUDIO[:-1] + b"\0")
        self.refused("does not match its pinned hash")

    def test_tier_that_cannot_be_expressed_exactly_is_refused(self):
        self.edit_import(idleTier1={"stations": {"value": 20}, "minutes": {"value": 120}})
        self.refused("cannot express exactly as a percent")

    def test_non_node_exemption_and_bad_mode_are_refused(self):
        self.put("/etc/legacy-maint/station-policy.json",
                 json.dumps(STATIONS | {"whitelist": {"abc": {}}}))
        self.refused("not node numbers: abc")
        self.put("/etc/legacy-maint/station-policy.json", json.dumps(STATIONS))
        self.put("/etc/legacy-idle/config.json", json.dumps(IDLE | {"mode": "sometimes"}), 0o600)
        self.refused("Idle disconnect mode from /etc/legacy-idle/config.json mode is 'sometimes'")

    def test_existing_asrplus_capacity_settings_are_never_overwritten(self):
        self.put("/etc/asrplus/capacity.json", json.dumps({"limit": 40}), 0o600)
        self.refused("adopt never overwrites them")

    def test_malformed_import_block_in_profile_is_refused(self):
        self.edit_import(capacityCap={"value": 60})
        result = self.run_setup("adopt", "scan", "--profile", str(self.profile))
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown entries: capacityCap", result.stderr)
        self.edit_import(capacityCap=None)
        profile = json.loads(self.profile.read_text())
        del profile["import"]["capacityCap"]
        profile["import"]["limit"] = {"file": "relative/path.json", "key": "x"}
        self.write_profile(profile)
        result = self.run_setup("adopt", "scan", "--profile", str(self.profile))
        self.assertEqual(result.returncode, 2)
        self.assertIn("not a plain absolute path", result.stderr)
        profile["import"]["limit"] = {"file": "/etc/legacy-capacity/config.json", "key": "signing_key"}
        self.write_profile(profile)
        result = self.run_setup("adopt", "scan", "--profile", str(self.profile))
        self.assertEqual(result.returncode, 2)
        self.assertIn("never reads keys", result.stderr)
        self.assertNotIn("'secret'", result.stdout + result.stderr)  # the value itself

    def test_a_source_changing_during_apply_puts_everything_back(self):
        import asrplus_adopt
        before = test_adopt.tree_hashes(self.node)
        host = asrplus_adopt.Host(self.node, False)
        sound = self.node / "var/lib/asterisk/sounds/custom/legacy-capacity.ulaw"

        def save_network(payload: dict) -> None:
            target = self.node / "etc/allscan-reimagined/asrplus-network.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload))
            sound.write_bytes(AUDIO[::-1])  # changed after the scan, before the copy

        with self.assertRaises(asrplus_adopt.AdoptError) as caught:
            asrplus_adopt.apply(host, asrplus_adopt.load_profile(host, str(self.profile)),
                                "1999", "Example Net", save_network)
        self.assertIn("everything adopt had changed was put back", str(caught.exception))
        sound.write_bytes(AUDIO)
        self.assertEqual(test_adopt.tree_hashes(self.node), before)

    def test_no_import_block_keeps_the_old_behavior(self):
        profile = json.loads(self.profile.read_text())
        del profile["import"]
        self.write_profile(profile)
        self.assertEqual(self.apply().returncode, 0)
        self.assertFalse((self.node / "etc/asrplus/capacity.json").exists())
        self.assertFalse((self.node / "var/lib/asrplus/policy/beta.json").exists())


if __name__ == "__main__":
    os.umask(0o022)
    unittest.main()
