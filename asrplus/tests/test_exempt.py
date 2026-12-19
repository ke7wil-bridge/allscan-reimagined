#!/usr/bin/env python3
"""ASRPlus exemptions (bridges and the optional whitelist), offline.

Covers the master's settings (bridges always exempt, whitelist off by default),
what each node and the master itself receive, revocation, refusal of bad
input, and that the admission service never counts an exempt node (idle
disconnect already protects every exempt node). Documentation node numbers only.
Run: python3 asrplus/tests/test_exempt.py
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError  # noqa: E402
from test_idle import FakeAsterisk  # noqa: E402


class Exemptions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
            {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12"}]}))
        keys = self.root / "etc/asrplus/keys"
        keys.mkdir(parents=True)
        hubs = {}
        for hub in ("hub-b", "hub-c"):
            (keys / f"{hub}.key").write_text(("ab" * 32) + "\n")
            (keys / f"{hub}.key").chmod(0o600)
            hubs[hub] = {"keyFile": str(keys / f"{hub}.key"), "keyId": f"{hub}-1", "mode": "required"}
        (self.root / "etc/asrplus/command-integrity.json").write_text(json.dumps({"hubs": hubs}))
        (self.root / capacity.ROLE).write_text("controller\n")
        self.env = capnet.Env(self.root, runner=FakeAsterisk())

    def tearDown(self):
        self.temp.cleanup()

    def exempt_of(self, hub: str) -> list:
        return store.read(hub, self.env.policy)["settings"]["capacityExempt"]

    def test_default_is_network_only_and_whitelist_off(self):
        view = capnet.overview(self.env)["exempt"]
        self.assertEqual((view["bridges"], view["whitelist"]), ([], {"on": False, "nodes": []}))
        self.assertEqual(view["network"], ["1997", "1998", "1999"])
        capnet.save(self.env, nodes=["hub-b"])
        self.assertEqual(self.exempt_of("hub-b"), ["1997", "1998", "1999"])

    def test_bridges_always_exempt_whitelist_only_while_on(self):
        capnet.save(self.env, nodes=["hub-a", "hub-b"], exempt={"bridges": ["1500"], "whitelist": {"nodes": ["2001"]}})
        self.assertEqual(self.exempt_of("hub-b"), ["1500", "1997", "1998", "1999"])      # whitelist still off
        self.assertEqual(capacity.desired(self.env)["exempt"], ["1500", "1997", "1998", "1999"])
        capnet.save(self.env, exempt={"whitelist": {"on": True}})
        self.assertEqual(self.exempt_of("hub-b"), ["1500", "1997", "1998", "1999", "2001"])
        self.assertEqual(capacity.desired(self.env)["exempt"], ["1500", "1997", "1998", "1999", "2001"])
        self.assertEqual(capnet.overview(self.env)["exempt"]["whitelist"], {"on": True, "nodes": ["2001"]})

    def test_revocation_reaches_every_node(self):
        capnet.save(self.env, nodes=["hub-a", "hub-b"],
                    exempt={"bridges": ["1500"], "whitelist": {"on": True, "nodes": ["2001", "2002"]}})
        before = store.read("hub-b", self.env.policy)["revision"]
        capnet.save(self.env, exempt={"whitelist": {"nodes": ["2002"]}, "bridges": []})
        self.assertEqual(self.exempt_of("hub-b"), ["1997", "1998", "1999", "2002"])
        self.assertEqual(capacity.desired(self.env)["exempt"], ["1997", "1998", "1999", "2002"])
        self.assertGreater(store.read("hub-b", self.env.policy)["revision"], before)
        capnet.save(self.env, exempt={"whitelist": {"on": False}})
        self.assertEqual(self.exempt_of("hub-b"), ["1997", "1998", "1999"])

    def test_exempt_list_is_a_signed_setting(self):
        key = bytes.fromhex("ab" * 32)
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"]})
        document = store.read("hub-b", self.env.policy)["document"]
        asrplus_policy.verify_policy(document, key, "hub-b-1", "hub-b", "1998")
        self.assertIn("1500", document["settings"]["capacityExempt"])
        document["settings"]["capacityExempt"] = document["settings"]["capacityExempt"] + ["2999"]
        with self.assertRaises(IntegrityError):
            asrplus_policy.verify_policy(document, key, "hub-b-1", "hub-b", "1998")

    def test_bad_changes_are_refused_and_nothing_is_saved(self):
        for bad in ({"bridges": ["abc"]}, {"bridges": ["12"]}, {"bridges": "1500"}, {"bridges": ["1" * 3] * 51},
                    {"whitelist": {"on": "yes"}}, {"whitelist": {"nodes": ["x"]}}, {"whitelist": {"nodes": ["1" * 3] * 201}},
                    {"whitelist": {"other": 1}}, {"other": 1}, ["1500"]):
            with self.assertRaises(capacity.CapacityError, msg=bad):
                capnet.save(self.env, exempt=bad)
        self.assertEqual(capnet.overview(self.env)["exempt"]["bridges"], [])

    def test_untouched_node_stays_untouched(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "nodes": ["2001"]}})
        self.assertEqual(store.read("hub-c", self.env.policy), {})

    def test_admission_service_never_counts_an_exempt_node(self):
        import importlib.machinery
        import importlib.util
        path = ROOT / "member" / "asrplus-capacityd"
        loader = importlib.machinery.SourceFileLoader("capd", str(path))
        spec = importlib.util.spec_from_loader("capd", loader)
        capd = importlib.util.module_from_spec(spec)
        loader.exec_module(capd)
        config = {"allowedUids": [0], "enforce": True, "limit": 1, "exempt": ["1500", "2001"]}
        value = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        value.write(json.dumps(config))
        value.close()
        loaded = capd.load_config(Path(value.name))
        self.assertEqual(loaded["exempt"], frozenset({"1500", "2001"}))
        service = capd.AdmissionService.__new__(capd.AdmissionService)
        service.config = loaded
        for ingress, identity, expected in (("native", "1500", "infrastructure"), ("native", "2001", "infrastructure"),
                                            ("outbound", "2001", "infrastructure"), ("native", "2002", "ordinary"),
                                            ("echolink", "2001", "ordinary")):
            self.assertEqual(service.classify({"ingress": ingress, "identity": identity, "identity_verified": True}),
                             expected, (ingress, identity))
        Path(value.name).unlink()


if __name__ == "__main__":
    unittest.main()
