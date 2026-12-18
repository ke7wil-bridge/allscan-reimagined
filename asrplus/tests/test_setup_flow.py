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


def run(root: Path, *args: str, enroll: dict | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"ASRPLUS_ROOT": str(root), "ASRPLUS_NO_SYSTEM": "1"}
    if enroll is not None:
        env["ASRPLUS_TEST_ENROLL"] = json.dumps(enroll)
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
        self.controller, self.member = base / "controller", base / "member"
        key = self.controller / "etc/ssh/ssh_host_ed25519_key.pub"
        key.parent.mkdir(parents=True)
        key.write_text(HOST_KEY + " root@hub\n")

    def tearDown(self):
        self.temp.cleanup()

    def network(self) -> dict:
        return json.loads((self.controller / "etc/allscan-reimagined/asrplus-network.json").read_text())

    def enroll_reply(self, hub: str) -> dict:
        integrity = json.loads((self.controller / "etc/asrplus/command-integrity.json").read_text())[
            "hubs"][hub]
        key = (self.controller / integrity["keyFile"].lstrip("/")).read_text().strip()
        return {"ok": True, "keyId": integrity["keyId"], "key": key}

    def join_member(self, node: str = "2001") -> str:
        joined = run(self.member, "join", "--node", node, "--controller", "192.0.2.10", "--label", "Shack")
        self.assertEqual(joined.returncode, 0, joined.stderr)
        approved = run(self.controller, "approve", code_from(joined.stdout, "approve"))
        self.assertEqual(approved.returncode, 0, approved.stderr)
        return code_from(approved.stdout, "finish")

    def test_full_flow_builds_a_valid_network_with_scoped_keys(self):
        created = run(self.controller, "create", "--node", "2000", "--name", "Test Net")
        self.assertEqual(created.returncode, 0, created.stderr)
        finish = self.join_member()
        finished = run(self.member, "finish", finish, enroll=self.enroll_reply("n2001"))
        self.assertEqual(finished.returncode, 0, finished.stderr)

        network = asrplus_network.parse(self.network())
        self.assertEqual(network.controller.node, "2000")
        member = network.resolve("n2001")
        self.assertEqual((member.node, member.label, member.restricted), ("2001", "Shack", True))
        self.assertEqual(member.actions, frozenset({"connect", "disconnect"}))

        line = (self.controller / "root/.ssh/authorized_keys").read_text().strip()
        self.assertTrue(line.startswith('restrict,command="/usr/local/sbin/asrplus-remote-endpoint n2001" ssh-ed25519 '))
        self.assertEqual(oct((self.controller / "root/.ssh/authorized_keys").stat().st_mode & 0o777), "0o600")
        self.assertTrue((self.controller / "var/lib/asrplus/enroll/n2001").is_file())

        agent = json.loads((self.member / "etc/asrplus-agent.json").read_text())
        self.assertEqual((agent["hub"], agent["node"], agent["server"]), ("n2001", "2001", "root@192.0.2.10"))
        self.assertEqual(agent["commandIntegrity"]["mode"], "required")
        self.assertEqual((self.member / "etc/asrplus/known_hosts").read_text(), f"192.0.2.10 {HOST_KEY}\n")
        self.assertEqual((self.member / "etc/asrplus/command.key").read_text().strip(),
                         self.enroll_reply("n2001")["key"])
        for secret in ("etc/asrplus/command.key", "etc/asrplus-agent.json"):
            self.assertEqual((self.member / secret).stat().st_mode & 0o077, 0)
        status = run(self.controller, "status")
        self.assertIn("Shack (node 2001): approved, not heard from yet", status.stdout)

    def test_each_member_gets_its_own_key_and_reapproval_rotates_it(self):
        run(self.controller, "create", "--node", "2000", "--name", "Test Net")
        self.join_member("2001")
        first = self.enroll_reply("n2001")["key"]
        second_member = Path(self.temp.name) / "member2"
        self.member, original = second_member, self.member
        self.join_member("2002")
        self.assertNotEqual(first, self.enroll_reply("n2002")["key"])
        self.member = original
        (self.member / "etc/asrplus/join.json").unlink()
        self.join_member("2001")
        self.assertNotEqual(first, self.enroll_reply("n2001")["key"])
        lines = (self.controller / "root/.ssh/authorized_keys").read_text().splitlines()
        self.assertEqual(sum("n2001" in line for line in lines), 1)

    def test_bad_codes_and_wrong_roles_are_refused(self):
        run(self.controller, "create", "--node", "2000", "--name", "Test Net")
        self.assertNotEqual(run(self.controller, "approve", "ASRPLUS-JOIN-1:notbase64!").returncode, 0)
        self.assertNotEqual(run(self.controller, "approve", "ASRPLUS-OK-1:e30").returncode, 0)
        self.assertNotEqual(run(self.controller, "create", "--node", "2000", "--name", "Again").returncode, 0)
        self.assertNotEqual(run(self.controller, "join", "--node", "2003", "--controller", "x").returncode, 0)
        finish = self.join_member()
        other = Path(self.temp.name) / "other"
        run(other, "join", "--node", "2009", "--controller", "192.0.2.10")
        refused = run(other, "finish", finish, enroll=self.enroll_reply("n2001"))
        self.assertIn("not 2009", refused.stderr)
        injected = run(self.member, "join", "--node", "2001; rm", "--controller", "192.0.2.10")
        self.assertNotEqual(injected.returncode, 0)

    def test_remove_and_off_clean_up(self):
        run(self.controller, "create", "--node", "2000", "--name", "Test Net")
        self.join_member()
        removed = run(self.controller, "remove", "2001")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(len(self.network()["hubs"]), 1)
        self.assertEqual((self.controller / "root/.ssh/authorized_keys").read_text().strip(), "")
        (self.controller / "root/.ssh/authorized_keys").write_text("ssh-ed25519 KEEP me@laptop\n")
        self.join_member()
        self.assertEqual(run(self.controller, "off").returncode, 2)  # needs --yes
        self.assertEqual(run(self.controller, "off", "--yes").returncode, 0)
        self.assertEqual((self.controller / "root/.ssh/authorized_keys").read_text(), "ssh-ed25519 KEEP me@laptop\n")
        self.assertFalse((self.controller / "etc/allscan-reimagined/asrplus-network.json").exists())
        self.assertIn("off", run(self.controller, "status").stdout)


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
