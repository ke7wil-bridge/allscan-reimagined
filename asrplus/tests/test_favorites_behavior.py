"""End-to-end behavior: one master, two members, the real signed exchange.

Walks the operator story from #326 on temporary ASR files only: sharing is
off by default, a master edit reaches every member, a member that is offline
is neither treated as empty nor overwritten and catches up on return, an
independently edited member prompts instead of being overwritten, and the
administrator's choice reconciles it without disturbing the other member.
"""
import json
from pathlib import Path
import runpy
import sys
import tempfile
import time
import unittest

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

MANAGER = runpy.run_path(str(ROOT / "scripts/asr-favorites-manager.py"))
NETWORK = {"schema": 1, "networkId": "example-net", "hubs": [
    {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
    {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
    {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12"}]}
LINE = 'cmd[] = "rpt cmd %node% ilink 3 12345"\n'


class Member:
    def __init__(self, test, hub_id, node, base):
        self.id, self.node = hub_id, node
        self.key = bytes.fromhex(("ab" if hub_id == "hub-b" else "cd") * 32)
        self.keyid = hub_id + "-k1"
        self.root = base / hub_id
        self.cfg = {"hub": hub_id, "node": node}
        self.paths = {"policy_path": self.root / "policy.json", "last_good_path": self.root / "last-good.json"}
        self.storage = storage.Storage(self.root, node, MANAGER)
        self.storage.ini.parent.mkdir(parents=True)
        self.set_label("Club")
        self.hub = capnet.network(test.env).resolve(hub_id)
        self.test = test

    def set_label(self, label):
        self.storage.ini.write_text(f'label[] = "{label}"\n' + LINE)

    def label(self):
        return self.storage.read()[0]["label"]

    def active(self):
        return policy.load_active(self.key, self.keyid, self.id, self.node, **self.paths)

    def report(self):
        active = self.active()
        status = {"policy": {k: active[k] for k in ("revision", "hash", "source")}}
        obs = wire.observation(self.cfg, active, {"key": self.key, "keyId": self.keyid},
                               root=self.root, manager=MANAGER)
        if obs is not None:
            status["favorites"] = obs
        master.tick(self.test.env, self.hub, {"key": self.key, "keyId": self.keyid}, status, manager=MANAGER)

    def deliver(self):
        previous = self.active()
        doc = store.read(self.id, self.test.env.policy)["document"]
        result = policy.apply_policy(doc, self.key, self.keyid, self.id, self.node,
                                     audit_path=self.root / "audit", **self.paths)
        assert result["ok"], result
        if result["message"] == "applied":
            return wire.apply(self.cfg, self.active(), previous, root=self.root, manager=MANAGER)
        return {"status": "already applied"}

    def cycle(self):
        """One member pull plus delivery, as the controller loop performs it."""
        self.report()
        self.deliver()
        self.report()


class FavoritesBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.skew = 0
        self.env = capnet.Env(base / "master", clock=lambda: time.time() + self.skew)
        net = self.env.path(capacity.NETWORK)
        net.parent.mkdir(parents=True)
        net.write_text(json.dumps(NETWORK))
        self.master = storage.Storage(self.env.root, "1999", MANAGER)
        self.master.ini.parent.mkdir(parents=True)
        self.master.ini.write_text('label[] = "Club"\n' + LINE)
        self.b = Member(self, "hub-b", "1998", base)
        self.c = Member(self, "hub-c", "1997", base)

    def status(self):
        return {n["id"]: n["status"] for n in master.overview(self.env, manager=MANAGER)["nodes"]}

    def enable(self):
        master.toggle(self.env, True, manager=MANAGER)
        for member in (self.b, self.c):
            member.cycle()
            member.cycle()

    def test_full_operator_story(self):
        # Off by default: nothing is read, written or reported.
        self.assertFalse(master.overview(self.env, manager=MANAGER)["on"])
        self.b.set_label("Local only")
        self.b.report()
        self.assertFalse(self.env.path(master.STATE).exists())
        self.assertEqual(self.b.label(), "Local only")
        self.b.set_label("Club")

        # Turning it on with matching lists: both in sync, nothing prompts.
        self.enable()
        self.assertEqual(self.status(), {"hub-b": "in sync", "hub-c": "in sync"})

        # A master edit reaches every member automatically.
        self.master.ini.write_text('label[] = "Net Night"\n' + LINE)
        for member in (self.b, self.c):
            member.cycle()
        self.assertEqual((self.b.label(), self.c.label()), ("Net Night", "Net Night"))
        self.assertEqual(self.status(), {"hub-b": "in sync", "hub-c": "in sync"})

        # Hub C goes quiet: it is offline, never empty, and is not touched.
        self.skew = 200
        self.assertEqual(self.status()["hub-c"], "offline")
        self.assertEqual(self.c.label(), "Net Night")
        self.skew = 0
        self.master.ini.write_text('label[] = "Weekend"\n' + LINE)
        self.b.cycle()
        self.assertEqual(self.b.label(), "Weekend")
        self.assertEqual(self.c.label(), "Net Night")

        # Hub C returns and catches up with no prompt.
        self.c.cycle()
        self.assertEqual((self.c.label(), self.status()["hub-c"]), ("Weekend", "in sync"))

        # Someone edits Hub B locally: it prompts, nothing is overwritten, and
        # Hub C is unaffected.
        self.b.set_label("Edited at B")
        self.master.ini.write_text('label[] = "Later"\n' + LINE)
        self.b.cycle()
        self.c.cycle()
        self.assertEqual(self.b.label(), "Edited at B")
        self.assertEqual(self.c.label(), "Later")
        self.assertEqual(self.status(), {"hub-b": "differs", "hub-c": "in sync"})

        # The administrator keeps the member's list: the master and the other
        # member follow it.
        token = next(n for n in master.overview(self.env, manager=MANAGER)["nodes"] if n["id"] == "hub-b")["preview"]["token"]
        master.resolve(self.env, "hub-b", token, "member", manager=MANAGER)
        self.assertEqual(self.master.read()[0]["label"], "Edited at B")
        self.c.cycle()
        self.b.cycle()
        self.assertEqual(self.c.label(), "Edited at B")
        self.assertEqual(self.status(), {"hub-b": "in sync", "hub-c": "in sync"})

        # Turning it off leaves every list exactly as it is.
        master.toggle(self.env, False, manager=MANAGER)
        self.b.cycle()
        self.c.cycle()
        self.assertEqual((self.b.label(), self.c.label()), ("Edited at B", "Edited at B"))

    def test_unsupported_master_list_is_refused_not_pushed(self):
        self.master.ini.write_text('label[] = "A"\n' + LINE + 'cmd[] = "second command"\n')
        with self.assertRaises(fav.FavoritesError):
            master.toggle(self.env, True, manager=MANAGER)
        self.assertFalse(master.overview(self.env, manager=MANAGER)["on"])
        self.assertEqual((self.b.label(), self.c.label()), ("Club", "Club"))


if __name__ == "__main__":
    unittest.main()
