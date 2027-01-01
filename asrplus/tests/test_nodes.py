#!/usr/bin/env python3
"""ASRPlus Nodes page helper: request, approve, remove, join and finish, and every refusal.

Offline: each node is a temporary root (ASRPLUS_ROOT, ASRPLUS_NO_SYSTEM=1).
Run: python3 asrplus/tests/test_nodes.py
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
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
RUN = subprocess.run
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5" + "B" * 48
SETUP, HELPER = ROOT / "setup" / "asrplus", ROOT / "setup" / "asrplus-nodes"


def setup(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"ASRPLUS_ROOT": str(root), "ASRPLUS_NO_SYSTEM": "1"}
    return RUN([sys.executable, str(SETUP), *args], capture_output=True, text=True, env=env, check=False, timeout=30)


def load_helper(root: Path):
    """The helper as the page would run it on that node (its root is fixed when it loads)."""
    old = {k: os.environ.get(k) for k in ("ASRPLUS_ROOT", "ASRPLUS_NO_SYSTEM")}
    os.environ.update(ASRPLUS_ROOT=str(root), ASRPLUS_NO_SYSTEM="1")
    try:
        loader = importlib.machinery.SourceFileLoader(f"nodes_{abs(hash(str(root)))}", str(HELPER))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module
    finally:
        for key, value in old.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)


class NodesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.master_root, self.member_root = base / "master", base / "member"
        key = self.member_root / "etc/ssh/ssh_host_ed25519_key.pub"
        key.parent.mkdir(parents=True)
        key.write_text(HOST_KEY + " root@member\n")
        created = setup(self.master_root, "create", "--node", "2000", "--name", "Test Net")
        self.assertEqual(created.returncode, 0, created.stderr)
        self.master, self.member = load_helper(self.master_root), load_helper(self.member_root)

    def tearDown(self):
        self.temp.cleanup()

    def web(self, helper, **request):
        return helper.web(json.dumps(request))

    def join_code(self, bridge=False, node="2001"):
        out = self.web(self.member, action="join-start", node=node, address="192.168.1.11", label="Pi",
                       allowBridgeControl=bridge)
        self.assertTrue(out["ok"], out)
        return out

    def members(self):
        return json.loads((self.master_root / "etc/allscan-reimagined/asrplus-network.json").read_text())["hubs"]

    # -- the whole flow -----------------------------------------------------
    def test_join_request_approve_finish_and_remove(self):
        made = self.join_code()
        self.assertTrue(made["fingerprint"].startswith("SHA256:"))
        got = self.web(self.master, action="submit", code=made["code"])
        self.assertTrue(got["ok"], got)
        self.assertEqual([(p["node"], p["fingerprint"]) for p in got["pending"]], [("2001", made["fingerprint"])])
        self.assertEqual(len(self.members()), 1)  # nothing changes until approval
        pending = got["pending"][0]
        done = self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])
        self.assertTrue(done["ok"], done)
        self.assertEqual(done["pending"], [])
        self.assertIn("2001", [m["node"] for m in done["members"]])
        member = next(h for h in self.members() if h["node"] == "2001")
        self.assertNotIn("bridge-control", member["actions"])  # off unless the member asked
        self.assertFalse(next(m for m in done["members"] if m["node"] == "2001")["bridgeControl"])
        preview = self.web(self.member, action="finish-preview", code=done["approval"])
        self.assertEqual(preview["preview"]["masterFingerprint"], done["masterFingerprint"])
        self.assertEqual((preview["preview"]["network"], preview["preview"]["masterNode"]), ("Test Net", "2000"))
        self.assertEqual(self.web(self.member, action="overview")["role"], "none")  # a preview changes nothing
        for wrong in ({}, {"masterFingerprint": ""}, {"masterFingerprint": "SHA256:nope"}):
            refused = self.web(self.member, action="finish", code=done["approval"], **wrong)
            self.assertFalse(refused["ok"], wrong)
        self.assertEqual(self.web(self.member, action="overview")["role"], "none")
        finished = self.web(self.member, action="finish", code=done["approval"], masterFingerprint=done["masterFingerprint"])
        self.assertTrue(finished["ok"], finished)
        self.assertEqual(finished["role"], "member")
        # the one-use ledger and the stored requests never hold a code
        store = (self.master_root / "var/lib/asrplus/nodes-requests.json").read_text()
        self.assertNotIn(made["code"], store)
        self.assertNotIn(done["approval"], store)
        gone = self.web(self.master, action="remove", node="2001", confirm="2001")
        self.assertTrue(gone["ok"], gone)
        self.assertIn("Leave this network", gone["message"])
        self.assertNotIn("sudo", gone["message"])
        self.assertEqual([m["node"] for m in gone["members"]], ["2000"])

    def test_bridge_control_only_when_the_member_asked(self):
        made = self.join_code(bridge=True)
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        self.assertTrue(pending["bridgeControl"])
        done = self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])
        self.assertIn("bridge-control", next(h for h in self.members() if h["node"] == "2001")["actions"])
        self.assertTrue(done["bridgeControl"])

    # -- refusals -------------------------------------------------------------
    def test_a_code_works_once(self):
        made = self.join_code()
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        self.assertTrue(self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])["ok"])
        again = self.web(self.master, action="submit", code=made["code"])
        self.assertFalse(again["ok"])
        self.assertIn("already used", again["error"])

    def test_a_dismissed_code_cannot_come_back(self):
        made = self.join_code()
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        self.assertTrue(self.web(self.master, action="dismiss", id=pending["id"])["ok"])
        self.assertFalse(self.web(self.master, action="submit", code=made["code"])["ok"])

    def test_the_same_waiting_code_is_not_added_twice(self):
        made = self.join_code()
        self.assertTrue(self.web(self.master, action="submit", code=made["code"])["ok"])
        self.assertIn("already waiting", self.web(self.master, action="submit", code=made["code"])["error"])

    def test_expired_and_future_codes_are_refused(self):
        made = self.join_code()
        later = time.time() + 3601
        out = json.loads(json.dumps(self.master.web(json.dumps({"action": "submit", "code": made["code"]}), later)))
        self.assertIn("expired", out["error"])
        self.assertIn("date and time", out["error"])
        out = self.master.web(json.dumps({"action": "submit", "code": made["code"]}), time.time() - 1000)
        self.assertIn("date and time", out["error"])

    def test_a_request_expires_by_itself(self):
        made = self.join_code()
        self.assertEqual(len(self.web(self.master, action="submit", code=made["code"])["pending"]), 1)
        out = self.master.web(json.dumps({"action": "overview"}), time.time() + 3700)
        self.assertEqual(out["pending"], [])

    def test_wrong_fingerprint_approves_nothing(self):
        made = self.join_code()
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        for wrong in ("", "SHA256:nope", made["fingerprint"][:-1]):
            out = self.web(self.master, action="approve", id=pending["id"], fingerprint=wrong)
            self.assertFalse(out["ok"], wrong)
        self.assertEqual(len(self.members()), 1)
        self.assertEqual(len(self.web(self.master, action="overview")["pending"]), 1)

    def test_damaged_old_and_foreign_codes_are_refused(self):
        self.assertFalse(self.web(self.master, action="submit", code="hello")["ok"])
        self.assertFalse(self.web(self.master, action="submit", code="ASRPLUS-JOIN-1:@@@")["ok"])
        old = setup(self.member_root, "join", "--node", "2002", "--address", "10.0.0.2")
        self.assertEqual(old.returncode, 0, old.stderr)
        # a code with no nonce (made by an older ASRPlus) is turned away with a reason
        sys.path.insert(0, str(ROOT / "setup"))
        code = old.stdout.split("approve ")[1].split()[0]
        payload = self.master.S.decode(self.master.S.JOIN_PREFIX, code)
        payload.pop("nonce"); payload.pop("issuedAt")
        legacy = self.master.S.encode(self.master.S.JOIN_PREFIX, payload)
        self.assertIn("older", self.web(self.master, action="submit", code=legacy)["error"])
        payload.update(issuedAt=int(time.time()), nonce="zz")
        self.assertFalse(self.web(self.master, action="submit", code=self.master.S.encode(self.master.S.JOIN_PREFIX, payload))["ok"])
        payload.update(nonce="0123456789abcdef", node="x1", issuedAt=int(time.time()))
        self.assertFalse(self.web(self.master, action="submit", code=self.master.S.encode(self.master.S.JOIN_PREFIX, payload))["ok"])

    def test_this_master_cannot_be_added_as_a_member(self):
        made = self.join_code(node="2000")
        self.assertIn("this master", self.web(self.master, action="submit", code=made["code"])["error"])

    def test_remove_needs_the_number_typed_and_a_real_member(self):
        made = self.join_code()
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])
        self.assertFalse(self.web(self.master, action="remove", node="2001", confirm="")["ok"])
        self.assertFalse(self.web(self.master, action="remove", node="2001", confirm="2002")["ok"])
        self.assertFalse(self.web(self.master, action="remove", node="2000", confirm="2000")["ok"])  # the master itself
        self.assertFalse(self.web(self.master, action="remove", node="9999", confirm="9999")["ok"])
        self.assertEqual(len(self.members()), 2)

    def test_master_actions_are_refused_on_a_member_and_join_on_a_master(self):
        made = self.join_code()
        self.assertFalse(self.web(self.member, action="submit", code=made["code"])["ok"])
        self.assertFalse(self.web(self.member, action="approve", id="x", fingerprint="y")["ok"])
        self.assertFalse(self.web(self.master, action="join-start", node="2005", address="10.0.0.5")["ok"])
        self.assertFalse(self.web(self.master, action="finish", code="ASRPLUS-OK-1:abc")["ok"])

    def test_finish_refuses_a_wrong_or_old_approval(self):
        made = self.join_code()
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        done = self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])
        payload = self.member.S.decode(self.member.S.APPROVE_PREFIX, done["approval"])
        old = dict(payload, approvedAt=int(time.time()) - 7200)
        out = self.web(self.member, action="finish-preview", code=self.member.S.encode(self.member.S.APPROVE_PREFIX, old))
        self.assertIn("more than an hour", out["error"])
        self.assertIn("date and time", out["error"])
        other = dict(payload, node="2009", hub="n2009")
        self.assertFalse(self.web(self.member, action="finish-preview", code=self.member.S.encode(self.member.S.APPROVE_PREFIX, other))["ok"])
        self.assertEqual(self.web(self.member, action="overview")["role"], "none")

    def test_unknown_requests_are_refused(self):
        for raw in ("[]", "{", json.dumps({"action": "rm"}), json.dumps({"action": "overview", "path": "/etc"})):
            self.assertFalse(self.master.web(raw)["ok"], raw)


    # -- trust, replacement, leaving, failure between steps ----------------
    def approve_and_finish(self, made, member=None):
        member = member or self.member
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        done = self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])
        self.assertTrue(done["ok"], done)
        out = self.web(member, action="finish", code=done["approval"], masterFingerprint=done["masterFingerprint"])
        self.assertTrue(out["ok"], out)
        return done

    def test_a_code_naming_an_existing_member_says_it_replaces_it(self):
        self.approve_and_finish(self.join_code())
        base = Path(self.temp.name)
        other = base / "member2"
        key = other / "etc/ssh/ssh_host_ed25519_key.pub"
        key.parent.mkdir(parents=True)
        key.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5" + "C" * 48 + " root@other\n")
        again = load_helper(other)
        made = self.web(again, action="join-start", node="2001", address="10.9.9.9", label="Replacement")
        got = self.web(self.master, action="submit", code=made["code"])
        row = got["pending"][0]
        self.assertEqual(row["replaces"], {"label": "Pi", "address": "192.168.1.11"})
        self.assertTrue(self.web(self.master, action="approve", id=row["id"], fingerprint=made["fingerprint"])["ok"])
        mine = [h for h in self.members() if h["node"] == "2001"]
        self.assertEqual([(h["label"], h["address"]) for h in mine], [("Replacement", "10.9.9.9")])

    def test_a_new_node_does_not_say_replaces(self):
        made = self.join_code()
        self.assertIsNone(self.web(self.master, action="submit", code=made["code"])["pending"][0]["replaces"])

    def test_leave_works_on_a_member_after_the_master_removed_it(self):
        self.approve_and_finish(self.join_code())
        self.assertEqual(self.web(self.member, action="overview")["role"], "member")
        self.assertTrue(self.web(self.master, action="remove", node="2001", confirm="2001")["ok"])
        left = self.web(self.member, action="leave")
        self.assertTrue(left["ok"], left)
        self.assertEqual(self.web(self.member, action="overview")["role"], "none")
        self.assertTrue(self.web(self.member, action="join-start", node="2001", address="192.168.1.11")["ok"])

    def test_leave_is_refused_on_a_master_and_on_an_unset_node(self):
        self.assertFalse(self.web(self.master, action="leave")["ok"])
        self.assertEqual(len(self.members()), 1)
        self.assertTrue((self.master_root / "etc/allscan-reimagined/asrplus-network.json").exists())
        self.assertFalse(self.web(self.member, action="leave")["ok"])

    # -- the station limit and Leave / Approve ----------------------------------
    def joined_member(self):
        self.approve_and_finish(self.join_code())
        self.assertEqual(self.web(self.member, action="overview")["role"], "member")

    def fake_limit(self, installed=True, stations=0, fail_on=None):
        """Replace what touches Asterisk: the limit is 'installed' until the steps ran."""
        state = {"installed": installed, "calls": []}
        self.member.limit_installed = lambda: state["installed"]
        self.member.stations_connected = lambda: stations
        def step(*args):
            state["calls"].append(args)
            if fail_on == args[0]:
                return subprocess.CompletedProcess(args, 1, "", "systemctl failed\nmore")
            if args == ("restart",):
                state["installed"] = False
            return subprocess.CompletedProcess(args, 0, "", "")
        self.member.capacity_step = step
        return state

    def test_leave_with_the_limit_installed_asks_first_and_never_shows_sudo(self):
        self.joined_member()
        state = self.fake_limit()
        self.assertTrue(self.web(self.member, action="overview")["limitInstalled"])
        refused = self.web(self.member, action="leave")
        self.assertFalse(refused["ok"])
        self.assertIn("turns it off here and restarts Asterisk", refused["error"])
        self.assertNotIn("sudo", refused["error"]); self.assertNotIn("asrplus-capacity", refused["error"])
        self.assertEqual(state["calls"], [])
        self.assertEqual(self.web(self.member, action="overview")["role"], "member")

    def test_leave_turns_the_limit_off_then_leaves_even_after_the_master_removed_the_node(self):
        self.joined_member()
        self.assertTrue(self.web(self.master, action="remove", node="2001", confirm="2001")["ok"])
        state = self.fake_limit()
        left = self.web(self.member, action="leave", turnOffLimit=True)
        self.assertTrue(left["ok"], left)
        self.assertEqual([c[0] for c in state["calls"]], ["off", "apply", "restart", "apply"])
        self.assertEqual(self.web(self.member, action="overview")["role"], "none")

    def test_leave_is_refused_while_a_station_is_connected_or_when_that_cannot_be_told(self):
        self.joined_member()
        state = self.fake_limit(stations=2)
        busy = self.web(self.member, action="leave", turnOffLimit=True)
        self.assertFalse(busy["ok"])
        self.assertIn("2 stations are connected", busy["error"]); self.assertIn("Nothing was changed", busy["error"])
        self.assertEqual(state["calls"], [])
        self.member.stations_connected = lambda: None
        unknown = self.web(self.member, action="leave", turnOffLimit=True)
        self.assertFalse(unknown["ok"]); self.assertIn("nothing was changed", unknown["error"])
        self.assertEqual(state["calls"], [])
        self.assertEqual(self.web(self.member, action="overview")["role"], "member")

    def test_leave_stays_in_the_network_when_turning_the_limit_off_fails(self):
        self.joined_member()
        state = self.fake_limit(fail_on="restart")
        out = self.web(self.member, action="leave", turnOffLimit=True)
        self.assertFalse(out["ok"]); self.assertIn("You are still in the network", out["error"]); self.assertIn("systemctl failed", out["error"])
        self.assertNotIn("more", out["error"])
        self.assertEqual(self.web(self.member, action="overview")["role"], "member")

    def test_leave_without_a_limit_is_unchanged_and_the_flag_is_harmless(self):
        self.joined_member()
        state = self.fake_limit(installed=False)
        left = self.web(self.member, action="leave", turnOffLimit=True)
        self.assertTrue(left["ok"], left)
        self.assertEqual(state["calls"], [])

    def test_approve_notes_the_station_limit_only_when_it_will_be_installed_on_that_node(self):
        conf = self.master_root / "etc/asrplus/capacity.json"
        def pending_limit(settings):
            if settings is None: conf.unlink(missing_ok=True)
            else:
                conf.parent.mkdir(parents=True, exist_ok=True); conf.write_text(json.dumps(settings))
            made = self.join_code()
            row = self.web(self.master, action="submit", code=made["code"])["pending"][0]
            self.web(self.master, action="dismiss", id=row["id"])
            return row["limit"]
        self.assertIsNone(pending_limit(None))
        self.assertIsNone(pending_limit({"enforce": False, "limit": 2, "nodes": ["n2001"]}))
        self.assertIsNone(pending_limit({"enforce": True, "limit": 2, "nodes": ["n9999"]}))
        self.assertEqual(pending_limit({"enforce": True, "limit": 2, "nodes": ["n2001"]}), {"stations": 2})

    def test_an_unfinished_join_can_be_cancelled(self):
        self.join_code()
        self.assertEqual(self.web(self.member, action="overview")["joining"]["node"], "2001")
        self.assertTrue(self.web(self.member, action="cancel-join")["ok"])
        self.assertIsNone(self.web(self.member, action="overview")["joining"])
        self.assertFalse(self.web(self.member, action="cancel-join")["ok"])
        self.assertFalse(self.web(self.master, action="cancel-join")["ok"])

    def test_a_failure_while_approving_cannot_leave_a_code_that_works_twice(self):
        made = self.join_code()
        pending = self.web(self.master, action="submit", code=made["code"])["pending"][0]
        real = self.master.S.approve_join
        def boom(_join):
            raise self.master.S.SetupError("disk full")
        self.master.S.approve_join = boom
        try:
            out = self.web(self.master, action="approve", id=pending["id"], fingerprint=made["fingerprint"])
        finally:
            self.master.S.approve_join = real
        self.assertFalse(out["ok"])
        self.assertIn("make a new join code", out["error"])
        self.assertEqual(len(self.members()), 1)
        self.assertEqual(self.web(self.master, action="overview")["pending"], [])
        again = self.web(self.master, action="submit", code=made["code"])
        self.assertFalse(again["ok"])
        self.assertIn("already used", again["error"])
        # a fresh code from the node works
        fresh = self.join_code()
        self.approve_and_finish(fresh)

    # -- the activity log -----------------------------------------------------
    def test_every_action_is_logged_and_no_code_is_in_the_log(self):
        made = self.join_code()
        env = os.environ | {"ASRPLUS_ROOT": str(self.master_root), "ASRPLUS_NO_SYSTEM": "1"}
        def call(**request):
            out = RUN([sys.executable, str(HELPER), "--web"], input=json.dumps(request), capture_output=True, text=True, env=env, timeout=30)
            return json.loads(out.stdout)
        got = call(action="submit", code=made["code"], actor="josh")
        item = got["pending"][0]
        call(action="approve", id=item["id"], fingerprint="wrong", actor="josh")
        done = call(action="approve", id=item["id"], fingerprint=made["fingerprint"], actor="josh")
        call(action="remove", node="2001", confirm="2001", actor="josh")
        call(action="cancel-join", actor="josh")
        call(action="overview")
        logs = [p for p in self.master_root.rglob("*") if p.is_file() and "activity" in p.name]
        self.assertTrue(logs, "no activity log was written")
        log = "".join(p.read_text() for p in logs)
        self.assertIn("Receive a join request", log)
        self.assertIn("Approve a node", log)
        self.assertIn("Remove node 2001", log)
        self.assertIn('"outcome":"failed"', log.replace(" ", ""))
        self.assertNotIn(made["code"], log)
        self.assertNotIn(done["approval"], log)
        self.assertNotIn(made["fingerprint"], log)
        self.assertNotIn(item["id"], log)
        self.assertEqual(log.count("Approve a node"), 2)  # the refused try and the real one
        self.assertNotIn("overview", log)


if __name__ == "__main__":
    unittest.main()
