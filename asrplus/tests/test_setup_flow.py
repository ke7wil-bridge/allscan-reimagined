#!/usr/bin/env python3
"""ASRPlus own-network setup: create, join, approve, finish, remove, off; enroll; clean package.

Offline: each node is a temporary root (ASRPLUS_ROOT) and ASRPLUS_NO_SYSTEM=1
skips systemctl, ssh and Asterisk. Documentation node numbers only.
Run: python3 asrplus/tests/test_setup_flow.py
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
SETUP = ROOT / "setup" / "asrplus"
sys.path.insert(0, str(ROOT / "common"))
import asrplus_network  # noqa: E402

# Captured at import: other suites patch subprocess.run during their own runs.
RUN = subprocess.run
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5" + "B" * 48


def run(root: Path, *args: str, enroll: dict | None = None,
        resources: dict | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"ASRPLUS_ROOT": str(root), "ASRPLUS_NO_SYSTEM": "1"}
    if enroll is not None:
        env["ASRPLUS_TEST_ENROLL"] = json.dumps(enroll)
    if resources is not None:
        env["ASRPLUS_TEST_RESOURCES"] = json.dumps(resources)
    return RUN([sys.executable, str(SETUP), *args], capture_output=True, text=True,
                          env=env, check=False, timeout=30)


def code_from(output: str, command: str) -> str:
    line = next(line for line in output.splitlines() if line.strip().startswith(f"sudo asrplus {command} "))
    return line.strip().split(" ", 3)[3]


def load_endpoint():
    path = ROOT / "controller" / "asrplus-remote-endpoint"
    loader = importlib.machinery.SourceFileLoader("asrplus_endpoint_enroll_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class SetupFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.master, self.member = base / "master", base / "member"
        key = self.member / "etc/ssh/ssh_host_ed25519_key.pub"
        key.parent.mkdir(parents=True)
        key.write_text(HOST_KEY + " root@member\n")

    def tearDown(self):
        self.temp.cleanup()

    def network(self) -> dict:
        return json.loads((self.master / "etc/allscan-reimagined/asrplus-network.json").read_text())

    def join_member(self, node: str = "2001", address: str = "192.0.2.11") -> str:
        joined = run(self.member, "join", "--node", node, "--address", address, "--label", "Shack")
        self.assertEqual(joined.returncode, 0, joined.stderr)
        approved = run(self.master, "approve", code_from(joined.stdout, "approve"))
        self.assertEqual(approved.returncode, 0, approved.stderr)
        return code_from(approved.stdout, "finish")

    def test_full_flow_master_reaches_member_with_a_locked_down_key(self):
        created = run(self.master, "create", "--node", "2000", "--name", "Test Net")
        self.assertEqual(created.returncode, 0, created.stderr)
        finish = self.join_member()
        finished = run(self.member, "finish", finish, "--allow-from", "192.0.2.10")
        self.assertEqual(finished.returncode, 0, finished.stderr)

        network = asrplus_network.parse(self.network())
        self.assertEqual(network.controller.node, "2000")
        member = network.resolve("n2001")
        self.assertEqual((member.node, member.label, member.address, member.restricted),
                         ("2001", "Shack", "192.0.2.11", True))
        self.assertEqual(member.actions, frozenset({"connect", "disconnect", "ban", "unban", "ban-list", "schedule-set"}))

        # The master pins the member's host key and opens the enrollment window.
        self.assertEqual((self.master / "etc/asrplus/known_hosts").read_text(), f"192.0.2.11 {HOST_KEY}\n")
        self.assertTrue((self.master / "var/lib/asrplus/enroll/n2001").is_file())
        self.assertEqual((self.master / "etc/asrplus/master-ssh-key").stat().st_mode & 0o077, 0)
        # Nothing on the master is reachable by a member: no authorized_keys at all.
        self.assertFalse((self.master / "root/.ssh/authorized_keys").exists())

        # The member trusts only the master's key, for one fixed command.
        line = (self.member / "var/lib/asrplus-ssh/.ssh/authorized_keys").read_text().strip()
        self.assertTrue(line.startswith(
            'from="192.0.2.10",restrict,command="sudo -n /usr/local/sbin/asrplus-agent '
            '--config /etc/asrplus-agent.json --endpoint" ssh-ed25519 '), line)
        # The same master key is pinned (root-only) for the signed exemption list.
        pinned = self.member / "etc/asrplus/master-signing.pub"
        self.assertEqual(pinned.read_text().split(), line.split()[-3:-1])
        self.assertEqual(pinned.stat().st_mode & 0o777, 0o600)
        sudoers = (self.member / "etc/sudoers.d/asrplus-member").read_text()
        self.assertEqual(sudoers, "asrplus ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-agent "
                                  "--config /etc/asrplus-agent.json --endpoint\n")
        agent = json.loads((self.member / "etc/asrplus-agent.json").read_text())
        self.assertEqual((agent["hub"], agent["node"], agent["eventPublishMode"]),
                         ("n2001", "2001", "masterhub-pull"))
        self.assertNotIn("bridge-control", agent["allowedActions"])
        self.assertNotIn("server", agent)
        self.assertEqual(agent["commandIntegrity"]["mode"], "required")
        self.assertTrue((self.member / "etc/asrplus/enroll-open").is_file())
        self.assertFalse((self.member / "etc/asrplus/command.key").exists())  # delivered later, over SSH
        self.assertEqual((self.member / "etc/asrplus-agent.json").stat().st_mode & 0o077, 0)
        status = run(self.master, "status")
        self.assertIn("Shack (node 2001): approved, not heard from yet", status.stdout)

    def test_bridge_control_requires_member_opt_in(self):
        run(self.master, "create", "--node", "2000", "--name", "Test Net")
        joined = run(self.member, "join", "--node", "2001", "--address", "192.0.2.11",
                     "--allow-bridge-control")
        self.assertEqual(joined.returncode, 0, joined.stderr)
        approved = run(self.master, "approve", code_from(joined.stdout, "approve"))
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertIn("bridge-control", asrplus_network.parse(self.network()).resolve("n2001").actions)
        code = code_from(approved.stdout, "finish")
        state_file = self.member / "etc/asrplus/join.json"
        saved = json.loads(state_file.read_text())
        state_file.write_text(json.dumps(dict(saved, bridgeControl=False)))
        self.assertNotEqual(run(self.member, "finish", code).returncode, 0)
        state_file.write_text(json.dumps(saved))
        self.assertEqual(run(self.member, "finish", code).returncode, 0)
        agent = json.loads((self.member / "etc/asrplus-agent.json").read_text())
        self.assertIn("bridge-control", agent["allowedActions"])

    def test_create_warns_below_master_minimum_without_blocking(self):
        created = run(self.master, "create", "--node", "2000", "--name", "Small Net",
                      resources={"cpus": 1, "memoryBytes": 1024**3, "diskBytes": 16 * 1024**3})
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertIn("Warning: only 1 logical CPU", created.stderr)
        self.assertIn("only 1.0 GB RAM", created.stderr)
        self.assertIn("root filesystem is only 16.0 GB", created.stderr)
        self.assertTrue((self.master / "etc/allscan-reimagined/asrplus-network.json").is_file())

    def test_each_member_gets_its_own_key_and_reapproval_rotates_it(self):
        run(self.master, "create", "--node", "2000", "--name", "Test Net")

        def key(hub):
            integrity = json.loads((self.master / "etc/asrplus/command-integrity.json").read_text())["hubs"][hub]
            return (self.master / integrity["keyFile"].lstrip("/")).read_text().strip()

        self.join_member("2001")
        first = key("n2001")
        second_member = Path(self.temp.name) / "member2"
        (second_member / "etc/ssh").mkdir(parents=True)
        (second_member / "etc/ssh/ssh_host_ed25519_key.pub").write_text(HOST_KEY + " r\n")
        self.member, original = second_member, self.member
        self.join_member("2002", "192.0.2.12")
        self.assertNotEqual(first, key("n2002"))
        self.member = original
        (self.member / "etc/asrplus/join.json").unlink()
        self.join_member("2001")
        self.assertNotEqual(first, key("n2001"))
        known = (self.master / "etc/asrplus/known_hosts").read_text().splitlines()
        self.assertEqual(sum(line.startswith("192.0.2.11 ") for line in known), 1)

    def test_approving_a_member_says_when_rolling_updates_leave_it_out(self):
        self.assertEqual(run(self.master, "create", "--node", "2000", "--name", "Example Net").returncode, 0)
        joined = run(self.member, "join", "--node", "2001", "--address", "192.168.1.11")
        code = code_from(joined.stdout, "approve")
        self.assertNotIn("Rolling updates", run(self.master, "approve", code).stdout)   # off: nothing to say
        self.assertEqual(run(self.master, "update", "on").returncode, 0)
        self.assertNotIn("Rolling updates", run(self.master, "approve", code).stdout)   # already in the order
        self.assertEqual(run(self.master, "update", "order", "2000").returncode, 0)
        self.assertIn("this node is not in them yet", run(self.master, "approve", code).stdout)

    def test_bad_codes_and_wrong_roles_are_refused(self):
        run(self.master, "create", "--node", "2000", "--name", "Test Net")
        self.assertNotEqual(run(self.master, "approve", "ASRPLUS-JOIN-1:notbase64!").returncode, 0)
        self.assertNotEqual(run(self.master, "approve", "ASRPLUS-OK-1:e30").returncode, 0)
        self.assertNotEqual(run(self.master, "create", "--node", "2000", "--name", "Again").returncode, 0)
        self.assertNotEqual(run(self.master, "join", "--node", "2003", "--address", "x").returncode, 0)
        finish = self.join_member()
        other = Path(self.temp.name) / "other"
        run(other, "join", "--node", "2009", "--address", "192.0.2.19")
        refused = run(other, "finish", finish)
        self.assertIn("not 2009", refused.stderr)
        injected = run(self.member, "join", "--node", "2001; rm", "--address", "192.0.2.11")
        self.assertNotEqual(injected.returncode, 0)
        badaddress = run(self.member, "join", "--node", "2001", "--address", "x y;z")
        self.assertNotEqual(badaddress.returncode, 0)
        badfrom = run(self.member, "finish", finish, "--allow-from", 'x",command="sh')
        self.assertNotEqual(badfrom.returncode, 0)

    def test_policy_commands_write_signed_revisions_and_refuse_bad_input(self):
        run(self.master, "create", "--node", "2000", "--name", "Test Net")
        self.join_member()
        self.assertEqual(run(self.master, "policy", "set", "2001", "talkerHistoryRows=5").returncode, 0)
        self.assertEqual(run(self.master, "policy", "set", "all", "statusMinIntervalSeconds=7").returncode, 0)
        record = json.loads((self.master / "var/lib/asrplus/policy/n2001.json").read_text())
        self.assertEqual(record["revision"], 2)
        self.assertEqual(record["settings"], {"talkerHistoryRows": 5, "statusMinIntervalSeconds": 7})
        self.assertEqual(run(self.master, "policy", "rollback", "2001").returncode, 0)
        record = json.loads((self.master / "var/lib/asrplus/policy/n2001.json").read_text())
        self.assertEqual((record["revision"], record["settings"]), (3, {"talkerHistoryRows": 5}))
        shown = run(self.master, "policy", "show")
        self.assertIn("Shack (node 2001): pending (wanted revision 3, node has 0)", shown.stdout)
        for bad in (["set", "2001", "bogus=1"], ["set", "2001", "talkerHistoryRows=99"],
                    ["set", "2001", "talkerHistoryRows"], ["set", "2001"], ["set", "9999", "talkerHistoryRows=2"]):
            self.assertEqual(run(self.master, "policy", *bad).returncode, 2, bad)
        self.assertEqual(json.loads((self.master / "var/lib/asrplus/policy/n2001.json").read_text())["revision"], 3)

    def test_remove_and_off_clean_up(self):
        run(self.master, "create", "--node", "2000", "--name", "Test Net")
        self.join_member()
        run(self.master, "policy", "set", "2001", "talkerHistoryRows=5")
        removed = run(self.master, "remove", "2001")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(len(self.network()["hubs"]), 1)
        self.assertEqual((self.master / "etc/asrplus/known_hosts").read_text(), "")
        self.assertFalse((self.master / "var/lib/asrplus/policy/n2001.json").exists())
        self.join_member()
        self.assertEqual(run(self.master, "off").returncode, 2)  # needs --yes
        self.assertEqual(run(self.master, "off", "--yes").returncode, 0)
        self.assertFalse((self.master / "etc/allscan-reimagined/asrplus-network.json").exists())
        self.assertFalse((self.master / "etc/asrplus/master-ssh-key").exists())
        self.assertIn("off", run(self.master, "status").stdout)
        run(self.member, "finish", self.join_member_code_for_off())
        self.assertEqual(run(self.member, "off", "--yes").returncode, 0)
        self.assertFalse((self.member / "etc/sudoers.d/asrplus-member").exists())
        self.assertFalse((self.member / "etc/asrplus/master-signing.pub").exists())
        self.assertFalse((self.member / "var/lib/asrplus-ssh/.ssh/authorized_keys").exists())

    def join_member_code_for_off(self) -> str:
        run(self.master, "create", "--node", "2000", "--name", "Test Net")
        (self.member / "etc/asrplus/join.json").unlink(missing_ok=True)
        return self.join_member()


class EnrollTests(unittest.TestCase):
    def test_enroll_hands_out_the_key_once_and_expires(self):
        endpoint = load_endpoint()
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            key = base / "n2001.key"
            key.write_text("ab" * 32)
            os.chmod(key, 0o600)
            endpoint.INTEGRITY_CONFIG = base / "integrity.json"
            endpoint.INTEGRITY_CONFIG.write_text(json.dumps(
                {"hubs": {"n2001": {"keyFile": str(key), "keyId": "n2001-1", "mode": "required"}}}))
            endpoint.ENROLL_ROOT = base / "enroll"
            endpoint.ENROLL_ROOT.mkdir()
            with self.assertRaises(ValueError):
                endpoint.enroll("n2001")
            (endpoint.ENROLL_ROOT / "n2001").touch()
            self.assertEqual(endpoint.enroll("n2001"), {"ok": True, "keyId": "n2001-1", "key": "ab" * 32})
            with self.assertRaises(ValueError):
                endpoint.enroll("n2001")
            (endpoint.ENROLL_ROOT / "n2001").touch()
            with self.assertRaisesRegex(ValueError, "expired"):
                endpoint.enroll("n2001", now=int(time.time()) + 7200)
            self.assertEqual(endpoint.command_name("asrplus-enroll"), "enroll")


class CleanPackageTests(unittest.TestCase):
    CHECK = ROOT / "package" / "check-clean.sh"

    def test_shipped_sources_are_clean(self):
        for part in ("common", "controller", "member", "setup", "package/systemd"):
            result = RUN(["sh", str(self.CHECK), str(ROOT / part)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_site_names_and_keys_are_caught(self):
        with tempfile.TemporaryDirectory() as temp:
            for planted in ("hub = 'masterhub'\n", "node 674982\n", "-----BEGIN OPENSSH PRIVATE KEY-----\n",
                            "kentucky_received_epoch_ms on Kentucky\n"):
                Path(temp, "file.py").write_text(planted)
                result = RUN(["sh", str(self.CHECK), temp], capture_output=True, text=True)
                self.assertEqual(result.returncode, 1, planted)
            Path(temp, "file.py").write_text("kentucky_received_epoch_ms\n")
            self.assertEqual(RUN(["sh", str(self.CHECK), temp], capture_output=True).returncode, 0)
            Path(temp, "n2001.key").write_text("x")
            self.assertEqual(RUN(["sh", str(self.CHECK), temp], capture_output=True).returncode, 1)


if __name__ == "__main__":
    unittest.main()
