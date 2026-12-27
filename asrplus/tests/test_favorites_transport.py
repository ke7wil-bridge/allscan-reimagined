"""Master/member signed Favorites exchange using temporary ASR files only."""
import json
import io
import os
import importlib.machinery
import importlib.util
from pathlib import Path
import runpy
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "asrplus/common"))
import asrplus_capacity as capacity
import asrplus_capacity_network as capnet
import asrplus_favorites as fav
import asrplus_favorites_master as master
import asrplus_favorites_storage as storage
import asrplus_favorites_transport as wire
import asrplus_policy as policy
import asrplus_policy_store as store
from asrplus_command_integrity import IntegrityError

MANAGER = runpy.run_path(str(ROOT / "scripts/asr-favorites-manager.py"))
KEY = bytes.fromhex("ab" * 32)
INTEGRITY = {"key": KEY, "keyId": "hub-b-k1"}
CFG = {"hub": "hub-b", "node": "1998"}
NETWORK = {"schema": 1, "networkId": "example-net", "hubs": [
    {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
    {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"}]}


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.env = capnet.Env(base / "master")
        self.remote = base / "member"
        net = self.env.path(capacity.NETWORK)
        net.parent.mkdir(parents=True)
        net.write_text(json.dumps(NETWORK))
        self.hub = capnet.network(self.env).resolve("hub-b")
        self.a = storage.Storage(self.env.root, "1999", MANAGER)
        self.b = storage.Storage(self.remote, "1998", MANAGER)
        for local in (self.a, self.b):
            local.ini.parent.mkdir(parents=True)
            local.ini.write_text('label[] = "Club"\ncmd[] = "rpt cmd %node% ilink 3 12345"\n')
        self.paths = {"policy_path": self.remote / "policy.json", "last_good_path": self.remote / "last-good.json"}

    def active(self):
        return policy.load_active(KEY, INTEGRITY["keyId"], "hub-b", "1998", **self.paths)

    def settings(self):
        return store.read("hub-b", self.env.policy).get("settings", {})

    def deliver(self):
        previous = self.active()
        doc = store.read("hub-b", self.env.policy)["document"]
        result = policy.apply_policy(doc, KEY, INTEGRITY["keyId"], "hub-b", "1998",
                                     audit_path=self.remote / "audit", **self.paths)
        self.assertTrue(result["ok"])
        if result["message"] == "applied":
            return wire.apply(CFG, self.active(), previous, root=self.remote, manager=MANAGER)
        return {"status": "already applied"}

    def report(self, transform=lambda x: x):
        active = self.active()
        status = {"policy": {k: active[k] for k in ("revision", "hash", "source")}}
        obs = wire.observation(CFG, active, INTEGRITY, root=self.remote, manager=MANAGER)
        if obs is not None:
            status["favorites"] = transform(obs)
        master.tick(self.env, self.hub, INTEGRITY, status, manager=MANAGER)
        return status

    def edit(self, local, label):
        local.ini.write_text(f'label[] = "{label}"\ncmd[] = "rpt cmd %node% ilink 3 12345"\n')

    def view(self):
        return master.overview(self.env, manager=MANAGER)["nodes"][0]

    def enable(self):
        self.assertTrue(master.toggle(self.env, True, manager=MANAGER)["on"])
        self.report()
        self.assertEqual(self.deliver()["status"], "observing")
        self.report()

    def test_off_initial_match_master_edit_and_signed_confirmation(self):
        self.report()
        self.assertFalse(self.env.path(master.STATE).exists())
        self.assertEqual(self.settings(), {})
        self.enable()
        self.assertEqual(self.view()["status"], "in sync")
        self.edit(self.a, "New")
        self.report()
        self.assertEqual(self.view()["status"], "pending")
        self.assertIsNotNone(self.settings()[wire.UPDATE])
        self.assertEqual(self.deliver()["status"], "in sync")
        self.assertEqual(self.deliver()["status"], "already applied")
        self.report()
        self.assertIsNone(self.settings()[wire.UPDATE])
        self.assertEqual(self.view()["status"], "in sync")
        self.assertEqual(self.a.read(), self.b.read())
        master.toggle(self.env, False, manager=MANAGER)
        self.report()
        self.assertEqual(self.deliver()["status"], "off")
        self.assertEqual(self.a.read(), self.b.read())

    def test_old_manager_member_gets_plain_error_and_apply_does_not_crash(self):
        old = {k: v for k, v in MANAGER.items() if k != "open_lock"}
        self.assertTrue(master.toggle(self.env, True, manager=MANAGER)["on"])
        self.report()
        self.assertEqual(self.deliver()["status"], "observing")
        active = self.active()
        obs = wire.observation(CFG, active, INTEGRITY, root=self.remote, manager=old)
        reported = {k: active[k] for k in ("revision", "hash", "source")}
        record = wire.verify_observation(obs, "hub-b", "1998", INTEGRITY, reported, int(time.time()))
        self.assertIn("too old", record["error"])
        self.assertIn("Update ASR", record["error"])
        self.assertNotIn("open_lock", record["error"])
        with self.assertRaises(fav.FavoritesError):
            storage.Storage(self.remote, "1998", old)

    def test_initial_difference_tampered_status_and_stale_decision(self):
        self.edit(self.b, "Member")
        self.enable()
        self.assertEqual(self.view()["status"], "differs")
        preview = self.view()["preview"]
        self.assertIsNone(self.settings()[wire.UPDATE])
        self.report(lambda obs: obs | {"rows": []})
        self.assertEqual(self.view()["status"], "offline")
        self.report()
        self.edit(self.a, "Changed")
        with self.assertRaises(fav.FavoritesError):
            master.resolve(self.env, "hub-b", preview["token"], "master", manager=MANAGER)
        token = self.view()["preview"]["token"]
        master.resolve(self.env, "hub-b", token, "member", manager=MANAGER)
        self.assertEqual(self.a.read(), self.b.read())
        self.report()
        self.assertEqual(self.view()["status"], "in sync")

    def test_race_and_replayed_delivery_do_not_overwrite(self):
        self.enable()
        self.edit(self.a, "Master")
        self.report()
        old = self.settings()[wire.UPDATE]
        self.edit(self.b, "Independent")
        self.assertEqual(self.deliver()["status"], "differs")
        self.report()
        self.assertEqual(self.view()["status"], "differs")
        self.assertIsNone(self.settings()[wire.UPDATE])
        previous = self.active()
        # Re-issuing an old envelope in a newer policy (e.g. settings rollback)
        # cannot execute its CAS again, regardless of local file state.
        doc = policy.sign_policy("hub-b", "1998", INTEGRITY["keyId"], previous["revision"]+1,
                                 {wire.ON: 1, wire.UPDATE: old}, KEY)
        self.assertTrue(policy.apply_policy(doc, KEY, INTEGRITY["keyId"], "hub-b", "1998",
                       audit_path=self.remote / "audit", **self.paths)["ok"])
        self.assertEqual(wire.apply(CFG, self.active(), previous, root=self.remote, manager=MANAGER)["status"], "stale")
        self.assertEqual(self.b.read()[0]["label"], "Independent")

    def test_authentication_freshness_and_policy_validation(self):
        self.enable()
        active = self.active()
        obs = wire.observation(CFG, active, INTEGRITY, root=self.remote, manager=MANAGER)
        now = int(time.time())
        self.assertEqual(wire.verify_observation(obs, "hub-b", "1998", INTEGRITY, active, now)["rows"], self.b.read())
        for item, hub, node, reported, epoch in [
                (obs | {"observed": "0"*64}, "hub-b", "1998", active, now),
                (obs, "hub-c", "1998", active, now),
                (obs, "hub-b", "1997", active, now),
                (obs, "hub-b", "1998", active | {"revision": 99}, now),
                (obs, "hub-b", "1998", active, now + wire.MAX_AGE + 1)]:
            with self.assertRaises(IntegrityError):
                wire.verify_observation(item, hub, node, INTEGRITY, reported, epoch)
        for value in ({"expected":"0"*64, "desired":[]}, {"revision": True}, []):
            with self.assertRaises(IntegrityError):
                policy.validate_settings({wire.UPDATE: value})

    def test_other_policy_settings_preserved(self):
        store.change("hub-b", "1998", KEY, INTEGRITY["keyId"], {"talkerHistoryRows": 4}, root=self.env.policy)
        self.enable()
        self.edit(self.a, "New")
        self.report()
        self.assertEqual(self.settings()["talkerHistoryRows"], 4)
        store.change("hub-b", "1998", KEY, INTEGRITY["keyId"], {"statusMinIntervalSeconds": 2}, root=self.env.policy)
        self.assertIsNotNone(self.settings()[wire.UPDATE])
        self.assertEqual(self.settings()["statusMinIntervalSeconds"], 2)


    def test_real_endpoint_signed_delivery_and_same_revision_noop(self):
        loader = importlib.machinery.SourceFileLoader("favorites_member_agent", str(ROOT / "asrplus/member/asrplus-agent"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        agent = importlib.util.module_from_spec(spec)
        loader.exec_module(agent)
        key = self.remote / "key"
        key.write_text(KEY.hex())
        key.chmod(0o600)
        config = CFG | {"commandIntegrity": {"keyFile": str(key), "keyId": INTEGRITY["keyId"], "mode": "required"},
                        "keyIdFile": str(self.remote / "key-id"),
                        "policyFile": str(self.paths["policy_path"]), "policyLastGoodFile": str(self.paths["last_good_path"]),
                        "policyAudit": str(self.remote / "audit"), "statusCache": str(self.remote / "cache")}
        def cached(_):
            active = self.active()
            return {"policy": {k: active[k] for k in ("revision", "hash", "source")}}
        real_apply = wire.apply
        real_observe = wire.observation
        def endpoint(verb, body=None):
            return agent.endpoint(config, io.StringIO(verb + "\n" + (json.dumps(body) if body else "")))
        with mock.patch.object(agent, "cached_status", cached), mock.patch.object(agent, "capacity_apply_soon"), \
                mock.patch.object(agent, "dtmf_apply", return_value={"ok": True}), \
                mock.patch.object(wire, "apply", side_effect=lambda cfg, active, prev: real_apply(cfg, active, prev, root=self.remote, manager=MANAGER)), \
                mock.patch.object(wire, "observation", side_effect=lambda cfg, active, key: real_observe(cfg, active, key, root=self.remote, manager=MANAGER)):
            master.toggle(self.env, True, manager=MANAGER)
            master.tick(self.env, self.hub, INTEGRITY, endpoint("status")["status"], manager=MANAGER)
            doc = store.read("hub-b", self.env.policy)["document"]
            ack = endpoint("policy", doc)["ack"]
            self.assertTrue(policy.verify_policy_ack(ack, KEY, INTEGRITY["keyId"], "hub-b")["ok"])
            master.tick(self.env, self.hub, INTEGRITY, endpoint("status")["status"], manager=MANAGER)
            self.edit(self.a, "Updated")
            master.tick(self.env, self.hub, INTEGRITY, endpoint("status")["status"], manager=MANAGER)
            doc = store.read("hub-b", self.env.policy)["document"]
            forged = doc | {"signature": "0"*64}
            self.assertFalse(endpoint("policy", forged)["ack"]["ok"])
            self.assertEqual(self.b.read()[0]["label"], "Club")
            ack = endpoint("policy", doc)["ack"]
            self.assertEqual(policy.verify_policy_ack(ack, KEY, INTEGRITY["keyId"], "hub-b")["favorites"]["confirmed"], fav.fingerprint(self.a.read()))
            self.edit(self.b, "Independent")
            self.assertEqual(endpoint("policy", doc)["ack"]["message"], "already applied")
            self.assertEqual(self.b.read()[0]["label"], "Independent")


if __name__ == "__main__":
    unittest.main()
