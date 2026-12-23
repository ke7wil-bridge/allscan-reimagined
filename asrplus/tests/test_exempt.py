#!/usr/bin/env python3
"""ASRPlus exemptions (bridges and the optional whitelist, scoped per ingress), offline.

Covers the master's settings (bridges always exempt, whitelist off by default),
the separately Ed25519-signed list every node gets (and refuses when unsigned,
damaged, signed by another key or replayed, keeping its last verified list),
revocation, per-ingress scoping in the admission service, and EchoLink-style
callers end to end through the admission service and its ledger (no live
EchoLink). Documentation node numbers and example callsigns only.
Run: python3 asrplus/tests/test_exempt.py
"""
from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_ledger as ledger_module  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_exempt_list as exempt_list  # noqa: E402
import asrplus_policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError  # noqa: E402
from test_idle import network_fixture  # noqa: E402

KEYGEN = shutil.which("ssh-keygen")


def load_capd():
    loader = importlib.machinery.SourceFileLoader("capd_exempt", str(ROOT / "member" / "asrplus-capacityd"))
    spec = importlib.util.spec_from_loader("capd_exempt", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


capd = load_capd()


def make_key(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)], check=True)
    return " ".join(Path(str(path) + ".pub").read_text().split()[:2])


def member_env(case, key: str | None) -> capacity.Env:
    """A member node under its own root: joined, with the master's key pinned."""
    case.members = getattr(case, "members", 0) + 1
    root = Path(case.temp.name) / f"member{case.members}"
    (root / "etc/asrplus").mkdir(parents=True, exist_ok=True)
    (root / capacity.ROLE).write_text("member\n")
    (root / capacity.AGENT_CONFIG).write_text(json.dumps({"hub": "hub-b", "node": "1998"}))
    if key:
        (root / exempt_list.PINNED_KEY).write_text(key + "\n")
    return capacity.Env(root, runner=case.env.runner)


@unittest.skipUnless(KEYGEN, "ssh-keygen is needed")
class Exemptions(unittest.TestCase):
    def setUp(self):
        network_fixture(self)
        self.master_key = make_key(self.root / exempt_list.MASTER_KEY)

    def tearDown(self):
        self.temp.cleanup()

    def settings_of(self, hub: str) -> dict:
        return store.read(hub, self.env.policy)["settings"]

    def member_desired(self, settings: dict, key: str | None = "pinned") -> dict:
        env = member_env(self, self.master_key if key == "pinned" else key)
        self.member = env
        return capacity.desired(env, lambda config: {"settings": settings})

    def test_default_is_network_only_and_whitelist_off(self):
        view = capnet.overview(self.env)["exempt"]
        self.assertEqual((view["bridges"], view["whitelist"]),
                         ([], {"on": False, "nodes": [], "echolink": [], "iax": []}))
        self.assertEqual(view["network"], ["1997", "1998", "1999"])
        capnet.save(self.env, nodes=["hub-b"])
        self.assertEqual(self.settings_of("hub-b")["capacityExempt"], ["1997", "1998", "1999"])
        self.assertIsNone(self.settings_of("hub-b")["capacityExemptList"])
        self.assertFalse((self.root / exempt_list.SIGNED).exists())   # nothing to sign

    def test_bridges_travel_signed_and_in_the_older_form(self):
        capnet.save(self.env, nodes=["hub-a", "hub-b"], exempt={"bridges": ["1500"], "whitelist": {"nodes": ["2001"]}})
        settings = self.settings_of("hub-b")
        self.assertEqual(settings["capacityExempt"], ["1500", "1997", "1998", "1999"])   # same form as before
        self.assertEqual(settings["capacityNetwork"], ["1997", "1998", "1999"])
        document = exempt_list.verify(settings["capacityExemptList"], self.master_key)
        self.assertEqual(document["entries"]["bridges"], ["1500"])
        self.assertEqual(document["entries"]["whitelist"]["allstar"], [])      # whitelist still off
        self.assertEqual(capacity.desired(self.env)["exempt"], ["1500", "1997", "1998", "1999"])
        want = self.member_desired(settings)
        self.assertEqual(want["exempt"], ["1500", "1997", "1998", "1999"])
        self.assertEqual(want["exemptList"]["state"], "verified")

    def test_whitelist_scoped_per_ingress_only_while_on(self):
        capnet.save(self.env, nodes=["hub-a", "hub-b"], exempt={"whitelist": {
            "nodes": ["2001"], "echolink": ["n0call-l", " W1AW "], "iax": ["k1abc"]}})
        self.assertEqual(capacity.desired(self.env)["scoped"], {"echolink": [], "iax": []})
        capnet.save(self.env, exempt={"whitelist": {"on": True}})
        view = capnet.overview(self.env)["exempt"]["whitelist"]
        self.assertEqual(view, {"on": True, "nodes": ["2001"], "echolink": ["N0CALL-L", "W1AW"], "iax": ["K1ABC"]})
        want = self.member_desired(self.settings_of("hub-b"))
        self.assertEqual(want["exempt"], ["1997", "1998", "1999", "2001"])
        self.assertEqual(want["scoped"], {"echolink": ["N0CALL-L", "W1AW"], "iax": ["K1ABC"]})
        config = capacity.service_config(want, [0])
        self.assertEqual(config["scoped"], want["scoped"])
        capd.load_config(self.write(config))     # what apply writes, the service accepts

    def write(self, value) -> Path:
        path = Path(self.temp.name) / f"config-{time.time_ns()}.json"
        path.write_text(json.dumps(value))
        return path

    def test_revocation_reaches_every_node(self):
        capnet.save(self.env, nodes=["hub-a", "hub-b"],
                    exempt={"bridges": ["1500"], "whitelist": {"on": True, "nodes": ["2001", "2002"], "echolink": ["W1AW"]}})
        first = self.settings_of("hub-b")["capacityExemptList"]
        self.member_desired(self.settings_of("hub-b"))
        before = store.read("hub-b", self.env.policy)["revision"]
        capnet.save(self.env, exempt={"whitelist": {"nodes": ["2002"], "echolink": []}, "bridges": []})
        second = self.settings_of("hub-b")["capacityExemptList"]
        self.assertGreater(exempt_list.verify(second, self.master_key)["revision"],
                           exempt_list.verify(first, self.master_key)["revision"])
        want = capacity.desired(self.member, lambda config: {"settings": self.settings_of("hub-b")})
        self.assertEqual((want["exempt"], want["scoped"]["echolink"]), (["1997", "1998", "1999", "2002"], []))
        self.assertGreater(store.read("hub-b", self.env.policy)["revision"], before)
        # The old list replayed after the new one was verified is refused.
        replay = capacity.desired(self.member, lambda config: {"settings": self.settings_of("hub-b")
                                                               | {"capacityExemptList": first}})
        self.assertEqual((replay["exemptList"]["state"], replay["exempt"]), ("last-good", want["exempt"]))
        capnet.save(self.env, exempt={"whitelist": {"on": False}})
        self.assertIsNone(self.settings_of("hub-b")["capacityExemptList"])
        gone = capacity.desired(self.member, lambda config: {"settings": self.settings_of("hub-b")})
        self.assertEqual((gone["exempt"], gone["exemptList"]["state"]), (["1997", "1998", "1999"], "none"))
        self.assertFalse((self.member.root / exempt_list.LAST_GOOD).exists())

    def test_unchanged_list_is_not_resigned(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"]})
        blob = self.settings_of("hub-b")["capacityExemptList"]
        revision = store.read("hub-b", self.env.policy)["revision"]
        capnet.save(self.env, limit=50)
        capnet.push(self.env)
        self.assertEqual(self.settings_of("hub-b")["capacityExemptList"], blob)
        self.assertEqual(store.read("hub-b", self.env.policy)["revision"], revision + 1)   # the limit only

    def test_tampered_unsigned_or_foreign_lists_keep_the_last_good(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "echolink": ["W1AW"]}})
        settings = self.settings_of("hub-b")
        good = settings["capacityExemptList"]
        self.assertEqual(self.member_desired(settings)["exemptList"]["state"], "verified")
        document = json.loads(base64.b64decode(good["document"]))
        document["entries"]["bridges"] = ["1500", "2999"]
        forged = {"document": base64.b64encode(exempt_list.canonical(document)).decode(), "signature": good["signature"]}
        other = make_key(Path(self.temp.name) / "other" / "key")
        foreign = subprocess.run([KEYGEN, "-q", "-Y", "sign", "-f", str(Path(self.temp.name) / "other" / "key"),
                                  "-n", exempt_list.NAMESPACE], input=exempt_list.canonical(document),
                                 capture_output=True, check=True).stdout.decode()
        wrong_namespace = subprocess.run([KEYGEN, "-q", "-Y", "sign", "-f", str(self.root / exempt_list.MASTER_KEY),
                                          "-n", "file"], input=exempt_list.canonical(document),
                                         capture_output=True, check=True).stdout.decode()
        self.assertTrue(other)
        for bad in (forged,
                    {"document": forged["document"], "signature": foreign},
                    {"document": forged["document"], "signature": wrong_namespace}):
            want = capacity.desired(self.member, lambda config, bad=bad: {"settings": settings | {"capacityExemptList": bad}})
            self.assertEqual(want["exemptList"]["state"], "last-good")
            self.assertNotIn("2999", want["exempt"])
            self.assertEqual(want["exempt"], ["1500", "1997", "1998", "1999"])
            self.assertEqual(want["scoped"]["echolink"], ["W1AW"])
        # The channel itself refuses a list with no signature at all.
        with self.assertRaises(IntegrityError):
            asrplus_policy.validate_settings({"capacityExemptList": {"document": good["document"], "signature": ""}})
        with self.assertRaises(IntegrityError):
            asrplus_policy.validate_settings({"capacityExemptList": {"document": good["document"]}})

    def test_refused_with_no_last_good_means_no_extra_exemptions_not_everyone(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "iax": ["K1ABC"]}})
        settings = self.settings_of("hub-b")
        good = settings["capacityExemptList"]
        bad = {"document": good["document"], "signature": good["signature"].replace("A", "B", 3)}
        want = self.member_desired(settings | {"capacityExemptList": bad})
        self.assertEqual(want["exemptList"]["state"], "refused")
        self.assertEqual((want["exempt"], want["scoped"]), (["1997", "1998", "1999"], {"echolink": [], "iax": []}))
        # Capacity settings still apply: the limit stays in force for everyone else.
        self.assertEqual((want["capacity"], want["enforce"]), (settings["capacity"], settings["capacityEnforce"]))

    def test_master_outage_keeps_the_last_verified_list_and_it_is_not_forgotten(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "echolink": ["W1AW"]}})
        settings = self.settings_of("hub-b")
        before = self.member_desired(settings)
        self.assertEqual(before["exemptList"]["state"], "verified")
        saved = self.member.path(exempt_list.LAST_GOOD).read_bytes()

        def unreachable(config):
            raise OSError("master unreachable")

        # Several apply rounds with no settings at all: the node's verified list is never dropped
        # or rewritten, and nothing extra is admitted.
        for _ in range(3):
            want = capacity.desired(self.member, unreachable)
            self.assertNotIn("1500", want["exempt"])
            self.assertEqual(want["scoped"], {"echolink": [], "iax": []})
            self.assertEqual(self.member.path(exempt_list.LAST_GOOD).read_bytes(), saved)
        # A policy with no settings behaves the same way.
        capacity.desired(self.member, lambda config: {})
        self.assertEqual(self.member.path(exempt_list.LAST_GOOD).read_bytes(), saved)
        # The master comes back with the same list: back to exactly the earlier answer.
        again = capacity.desired(self.member, lambda config: {"settings": settings})
        self.assertEqual((again["exempt"], again["scoped"], again["exemptList"]["state"]),
                         (before["exempt"], before["scoped"], "verified"))

    def test_revocation_made_during_an_outage_applies_once_and_old_list_cannot_return(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "echolink": ["W1AW"]}})
        old = self.settings_of("hub-b")
        self.member_desired(old)
        # The master revokes while this node cannot be reached.
        capnet.save(self.env, exempt={"bridges": [], "whitelist": {"echolink": [], "nodes": ["2002"]}})
        new = self.settings_of("hub-b")
        self.assertEqual(capacity.desired(self.member, lambda config: (_ for _ in ()).throw(OSError("down")))["scoped"]["echolink"], [])
        # Reconnected: the newer list wins; a stale copy of the older list is then refused as a replay.
        fresh = capacity.desired(self.member, lambda config: {"settings": new})
        self.assertEqual((fresh["exemptList"]["state"], fresh["scoped"]["echolink"]), ("verified", []))
        stale = capacity.desired(self.member, lambda config: {"settings": new | {"capacityExemptList": old["capacityExemptList"]}})
        self.assertEqual((stale["exemptList"]["state"], stale["scoped"]["echolink"]), ("last-good", []))
        self.assertNotIn("1500", stale["exempt"])

    def test_old_list_cannot_return_after_every_exemption_was_revoked(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "echolink": ["W1AW"]}})
        old = self.settings_of("hub-b")
        self.member_desired(old)
        capnet.save(self.env, exempt={"whitelist": {"on": False}, "bridges": []})
        new = self.settings_of("hub-b")
        self.assertEqual(capacity.desired(self.member, lambda config: {"settings": new})["exemptList"]["state"], "none")
        replay = capacity.desired(self.member, lambda config: {"settings": new | {"capacityExemptList": old["capacityExemptList"]}})
        self.assertEqual((replay["exemptList"]["state"], replay["scoped"]["echolink"]), ("refused", []))
        self.assertNotIn("1500", replay["exempt"])
        # A genuinely newer list is still accepted afterwards.
        capnet.save(self.env, exempt={"bridges": ["1501"]})
        later = capacity.desired(self.member, lambda config: {"settings": self.settings_of("hub-b")})
        self.assertEqual(later["exemptList"]["state"], "verified")
        self.assertIn("1501", later["exempt"])

    def login_list(self, env, text: str) -> Path:
        login = env.path(exempt_list.AUTHORIZED)
        login.parent.mkdir(parents=True)
        login.write_text(text)
        for item in (login, *login.parents):
            if item == env.root.parent:
                break
            item.chmod(0o644 if item == login else 0o755)
        return login

    def test_member_pins_master_key_from_a_trusted_login_list_once(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"]})
        original = exempt_list.TRUSTED_UID
        exempt_list.TRUSTED_UID = os.getuid()   # stands in for root under the test root
        self.addCleanup(setattr, exempt_list, "TRUSTED_UID", original)
        env = member_env(self, None)
        self.login_list(env, f'restrict,command="x" {self.master_key} asrplus-member:master\n')
        self.assertEqual(exempt_list.signer_key(env, False), self.master_key)
        self.assertEqual(env.path(exempt_list.PINNED_KEY).read_text().strip(), self.master_key)
        self.assertEqual(oct(env.path(exempt_list.PINNED_KEY).stat().st_mode & 0o777), "0o600")
        want = capacity.desired(env, lambda config: {"settings": self.settings_of("hub-b")})
        self.assertEqual((want["exemptList"]["state"], want["exempt"]), ("verified", ["1500", "1997", "1998", "1999"]))
        other = member_env(self, None)
        second = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5" + "B" * 48
        self.login_list(other, f"{self.master_key} asrplus-member:master\n{second} asrplus-member:master\n")
        self.assertIsNone(exempt_list.signer_key(other, False))        # ambiguous: pin nothing

    def test_untrusted_login_list_pins_nothing_and_asks_for_a_rejoin(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"]})
        original = exempt_list.TRUSTED_UID
        self.addCleanup(setattr, exempt_list, "TRUSTED_UID", original)
        line = f"{self.master_key} asrplus-member:master\n"

        def check(env, why):
            self.assertIsNone(exempt_list.signer_key(env, False), why)
            self.assertFalse(env.path(exempt_list.PINNED_KEY).exists(), why)
            want = capacity.desired(env, lambda config: {"settings": self.settings_of("hub-b")})
            # Exactly as before this change: the older HMAC-carried list, no EchoLink/app scopes.
            self.assertEqual((want["exemptList"]["state"], want["exempt"]), ("legacy", ["1500", "1997", "1998", "1999"]), why)
            self.assertEqual(want["exemptList"]["problem"], capacity.LEGACY_PROBLEM, why)

        exempt_list.TRUSTED_UID = os.getuid()
        env = member_env(self, None)
        login = self.login_list(env, line)
        login.parent.chmod(0o777)                                   # a folder others can write
        check(env, "writable folder")
        env = member_env(self, None)
        login = self.login_list(env, line)
        login.chmod(0o664)                                          # a group-writable file
        check(env, "writable file")
        env = member_env(self, None)
        login = self.login_list(env, "")
        real = Path(self.temp.name) / "elsewhere"
        real.write_text(line)
        login.unlink()
        login.symlink_to(real)                                      # a symlink
        check(env, "symlink")
        env = member_env(self, None)
        folder = env.path("var/lib/asrplus-ssh")
        self.login_list(env, line)
        moved = Path(self.temp.name) / f"moved-{self.members}"
        folder.rename(moved)
        folder.symlink_to(moved)                                    # a symlinked folder
        check(env, "symlinked folder")
        exempt_list.TRUSTED_UID = 0                                 # owned by someone other than root
        env = member_env(self, None)
        self.login_list(env, line)
        check(env, "not root-owned")

    def test_trusted_path_on_the_real_file_system(self):
        self.assertTrue(exempt_list.trusted_path(Path("/etc/passwd")))
        self.assertFalse(exempt_list.trusted_path(Path(self.temp.name) / "missing"))
        sticky = Path("/tmp")
        if sticky.stat().st_mode & 0o002:
            self.assertFalse(exempt_list.trusted_path(sticky / "anything"))

    def test_unpinned_member_keeps_the_older_bridge_and_whitelist_exemptions(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {
            "on": True, "nodes": ["2001"], "echolink": ["W1AW"], "iax": ["K1ABC"]}})
        settings = self.settings_of("hub-b")
        want = self.member_desired(settings, key=None)
        self.assertEqual(want["exempt"], ["1500", "1997", "1998", "1999", "2001"])     # as main does today
        self.assertEqual(want["scoped"], {"echolink": [], "iax": []})                  # new scopes need the signed list
        self.assertEqual(want["exemptList"], {"state": "legacy", "revision": 0, "problem": capacity.LEGACY_PROBLEM})
        capacity.apply(self.member, want)
        self.assertEqual(capacity.status(self.member)["exemptList"]["problem"],
                         "Using the older settings check; join again to use the signed exemption list.")
        # A policy from main itself (no capacityExemptList, no capacityNetwork) works the same way.
        main_form = {key: value for key, value in settings.items() if key not in {"capacityExemptList", "capacityNetwork"}}
        self.assertEqual(self.member_desired(main_form, key=None)["exempt"], want["exempt"])

    def test_pinned_member_ignores_an_exemption_only_the_older_form_carries(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"]})
        settings = self.settings_of("hub-b")
        sneaky = settings | {"capacityExempt": sorted(settings["capacityExempt"] + ["2999"])}
        want = self.member_desired(sneaky)
        self.assertEqual(want["exemptList"]["state"], "verified")
        self.assertEqual(want["exempt"], ["1500", "1997", "1998", "1999"])            # 2999 is not in the signed list
        # Bridges and whitelist come only from the signed list: with that list refused, only the network's nodes.
        bad = {"document": settings["capacityExemptList"]["document"],
               "signature": settings["capacityExemptList"]["signature"].replace("A", "B", 3)}
        refused = self.member_desired(sneaky | {"capacityExemptList": bad})
        self.assertEqual((refused["exemptList"]["state"], refused["exempt"]), ("refused", ["1997", "1998", "1999"]))

    def test_unsignable_list_changes_nothing(self):
        capnet.save(self.env, nodes=["hub-b"])
        before = store.read("hub-b", self.env.policy)
        (self.root / exempt_list.MASTER_KEY).unlink()
        (self.root / (exempt_list.MASTER_KEY + ".pub")).unlink()
        with self.assertRaises(capacity.CapacityError):
            capnet.save(self.env, exempt={"bridges": ["1500"]})
        self.assertEqual(capnet.overview(self.env)["exempt"]["bridges"], [])
        self.assertEqual(store.read("hub-b", self.env.policy), before)

    def test_upgrade_from_unsigned_release_signs_once(self):
        capnet.save(self.env, nodes=["hub-a", "hub-b"], exempt={"bridges": ["1500"]})
        local = json.loads((self.root / capacity.LOCAL_SETTINGS).read_text())
        old = {key: value for key, value in local.items() if key != "capacityExemptList"} | {"capacityExtraExempt": ["1500"]}
        (self.root / capacity.LOCAL_SETTINGS).write_text(json.dumps(old))
        self.assertTrue(capnet.migrate_signed_list(self.env))
        self.assertFalse(capnet.migrate_signed_list(self.env))
        self.assertEqual(capacity.desired(self.env)["exempt"], ["1500", "1997", "1998", "1999"])

    def test_bad_changes_are_refused_and_nothing_is_saved(self):
        for bad in ({"bridges": ["abc"]}, {"bridges": ["12"]}, {"bridges": "1500"}, {"bridges": ["1" * 3] * 51},
                    {"whitelist": {"on": "yes"}}, {"whitelist": {"nodes": ["x"]}}, {"whitelist": {"nodes": ["1" * 3] * 201}},
                    {"whitelist": {"echolink": ["W1AW*"]}}, {"whitelist": {"echolink": ["*ECHOTEST*"]}},
                    {"whitelist": {"iax": ["a b"]}}, {"whitelist": {"iax": ["x" * 41]}},
                    {"whitelist": {"echolink": ["W1AW"] * 201}}, {"whitelist": {"echolink": "W1AW"}},
                    {"whitelist": {"other": 1}}, {"other": 1}, ["1500"]):
            with self.assertRaises(capacity.CapacityError, msg=bad):
                capnet.save(self.env, exempt=bad)
        self.assertEqual(capnet.overview(self.env)["exempt"]["bridges"], [])

    def test_untouched_node_stays_untouched(self):
        capnet.save(self.env, nodes=["hub-b"], exempt={"bridges": ["1500"], "whitelist": {"on": True, "nodes": ["2001"]}})
        self.assertEqual(store.read("hub-c", self.env.policy), {})

    def test_node_status_reports_list_state_without_stations(self):
        capnet.save(self.env, nodes=["hub-a"], exempt={"bridges": ["1500"]})
        capacity.apply(self.env, capacity.desired(self.env))
        listed = capacity.status(self.env)["exemptList"]
        self.assertEqual(listed["state"], "verified")
        self.assertNotIn("1500", json.dumps(listed))


class ListFormat(unittest.TestCase):
    def test_entries_are_checked_strictly(self):
        good = {"bridges": ["1500"], "whitelist": {"allstar": ["2001"], "echolink": ["W1AW"], "iax": ["K1ABC"]}}
        self.assertEqual(exempt_list.check_entries(good), good)
        for bad in ({"bridges": ["1500"]}, good | {"extra": []},
                    {"bridges": ["W1AW"], "whitelist": good["whitelist"]},
                    {"bridges": [], "whitelist": good["whitelist"] | {"allstar": ["W1AW"]}},
                    {"bridges": [], "whitelist": good["whitelist"] | {"echolink": ["w1aw"]}},   # stored in capitals
                    {"bridges": ["2001", "1500"], "whitelist": good["whitelist"]},              # not sorted
                    {"bridges": [], "whitelist": good["whitelist"] | {"any": []}}):
            with self.assertRaises(exempt_list.ListError, msg=bad):
                exempt_list.check_entries(bad)

    def test_no_wildcard_can_exist(self):
        for wildcard in ("*", "%", ".*", "?", ""):
            self.assertIsNone(exempt_list.STATION.fullmatch(wildcard), wildcard)


class Admission(unittest.TestCase):
    """Per-ingress scoping and EchoLink-style callers through the real admission service and ledger."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.db = base / "admission.db"
        ledger_module.initialize(self.db, limit=60)
        self.config = base / "config.json"
        self.uid = os.getuid()
        self.write_config()
        self.service = capd.AdmissionService(ledger_module.Ledger(self.db), self.config, base / "status.json")
        self.assertTrue(self.service.handle({"operation": "reconcile", "runtime_generation": "g1",
                                             "complete": True, "observed_channels": []}, self.uid)["ok"])
        self.n = 0

    def tearDown(self):
        self.temp.cleanup()

    def write_config(self, **changes):
        value = {"allowedUids": [self.uid], "enforce": True, "limit": 1, "exempt": ["1500", "1999", "2001"],
                 "scoped": {"echolink": ["N0CALL-L", "W1AW"], "iax": ["K1ABC"]}} | changes
        self.config.write_text(json.dumps(value))
        stamp = time.time_ns() + 10_000_000 * (getattr(self, "n", 0) + 1)
        os.utime(self.config, ns=(stamp, stamp))

    def reserve(self, identity: str, ingress: str, verified: bool = True) -> dict:
        self.n += 1
        return self.service.handle({"operation": "reserve", "token": f"t{self.n}", "channel_id": f"c{self.n}",
                                    "runtime_generation": "g1", "ingress": ingress,
                                    "identity": identity, "identity_verified": verified}, self.uid)

    def test_each_exemption_applies_only_to_its_own_way_in(self):
        table = (("native", "2001", "infrastructure"), ("outbound", "1500", "infrastructure"),
                 ("echolink", "2001", "ordinary"),        # a whitelisted node number is not an EchoLink exemption
                 ("public", "2001", "ordinary"),
                 ("echolink", "W1AW", "whitelist"), ("echolink", "w1aw", "whitelist"), ("echolink", "N0CALL-L", "whitelist"),
                 ("echolink", "N0CALL", "ordinary"),      # exact callsign, no suffix matching
                 ("native", "W1AW", "ordinary"), ("public", "W1AW", "ordinary"), ("iaxrpt", "W1AW", "ordinary"),
                 ("public", "K1ABC", "whitelist"), ("iaxrpt", "k1abc", "whitelist"), ("iax-client", "K1ABC", "whitelist"),
                 ("echolink", "K1ABC", "ordinary"),
                 ("system-iax", "allstar-sys:K1ABC", "ordinary"), ("system-iax", "K1ABC", "ordinary"))
        for ingress, identity, expected in table:
            self.assertEqual(self.service.classify({"ingress": ingress, "identity": identity, "identity_verified": True}),
                             expected, (ingress, identity))

    def test_echolink_callers_fill_the_limit_and_a_whitelisted_one_still_gets_in(self):
        self.assertTrue(self.reserve("KD0XYZ", "echolink")["ok"])                  # the one ordinary slot
        refused = self.reserve("KC1QRS-R", "echolink")
        self.assertEqual((refused["ok"], refused["reason"]), (False, "capacity"))
        self.assertTrue(self.reserve("W1AW", "echolink")["ok"])                    # whitelisted for EchoLink
        self.assertTrue(self.reserve("N0CALL-L", "echolink")["ok"])
        self.assertEqual(self.reserve("W1AW", "public")["reason"], "capacity")      # same call, other way in
        self.assertEqual(self.reserve("W1AW", "echolink", verified=False)["reason"], "identity_unverified")
        # EchoLink conferences ("*NAME*") never reach the service: app_rpt's identity check refuses '*'.
        self.assertEqual(self.service.classify({"ingress": "echolink", "identity": "*W1AW*", "identity_verified": True}),
                         "ordinary")
        status = self.service.status()
        self.assertEqual((status["connected"], status["exempt"], status["refused24h"]), (1, 2, 2))

    def test_revoked_echolink_station_counts_again(self):
        self.write_config(scoped={"echolink": [], "iax": []})
        self.n += 1
        self.assertTrue(self.reserve("KD0XYZ", "echolink")["ok"])
        self.assertEqual(self.reserve("W1AW", "echolink")["reason"], "capacity")

    def test_old_config_without_scopes_still_loads(self):
        self.write_config()
        value = json.loads(self.config.read_text())
        del value["scoped"]
        path = Path(self.temp.name) / "old.json"
        path.write_text(json.dumps(value))
        self.assertEqual(capd.load_config(path)["scoped"], {"echolink": frozenset(), "iax": frozenset()})

    def test_bad_scoped_config_keeps_last_good(self):
        for bad in ({"echolink": ["W1AW"]}, {"echolink": ["w1aw"], "iax": []}, {"echolink": ["*"], "iax": []},
                    {"echolink": "W1AW", "iax": []}, {"echolink": ["X" * 41], "iax": []}, [],
                    {"echolink": [], "iax": [], "native": ["1"]}):
            self.write_config(scoped=bad)
            self.n += 1
            self.service.refresh()
            self.assertIn("scoped", self.service.status()["problem"], bad)
            self.assertEqual(self.service.classify({"ingress": "echolink", "identity": "W1AW", "identity_verified": True}),
                             "whitelist", bad)
            self.assertEqual(self.service.classify({"ingress": "echolink", "identity": "KD0XYZ", "identity_verified": True}),
                             "ordinary", bad)


if __name__ == "__main__":
    unittest.main()
