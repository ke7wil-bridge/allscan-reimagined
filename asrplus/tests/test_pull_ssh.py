#!/usr/bin/env python3
"""The master's real SSH requests against a real, throw-away sshd on loopback.

Checks what the offline tests cannot: that the master's exact ssh options work,
the pinned host key is enforced, the member's pinned key can run only the one
forced command, and stdin/stdout framing survives SSH. The member answers with
its real endpoint code; only Asterisk is faked. Skips when ssh/sshd are absent.
Run: python3 asrplus/tests/test_pull_ssh.py
"""
from __future__ import annotations

import getpass
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_network  # noqa: E402
import asrplus_policy  # noqa: E402

SSHD = shutil.which("sshd") or "/usr/sbin/sshd"
KEYGEN = shutil.which("ssh-keygen")
RUN = subprocess.run
KEY = bytes.fromhex("ab" * 32)
NETWORK = {"schema": 1, "networkId": "example-net", "hubs": [
    {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
    {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "127.0.0.1",
     "actions": ["connect", "disconnect"]}]}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def load_endpoint():
    loader = importlib.machinery.SourceFileLoader("asrplus_ssh_endpoint", str(ROOT / "controller/asrplus-remote-endpoint"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@unittest.skipUnless(os.path.exists(SSHD) and KEYGEN, "ssh and sshd are needed")
class LoopbackSshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        base = cls.base = Path(cls.temp.name)
        os.chmod(base, 0o700)
        for name in ("host", "master", "other"):
            RUN([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-f", str(base / name)], check=True)
        cls.config = base / "agent.json"
        cls.node = base / "node"
        cls.node.mkdir()
        cls.config.write_text(json.dumps({
            "hub": "hub-b", "node": "1998", "allowedActions": ["connect", "disconnect"],
            "eventPublishMode": "masterhub-pull",
            "commandIntegrity": {"keyFile": str(cls.node / "command.key"), "keyId": "pending", "mode": "required"},
            "keyIdFile": str(cls.node / "command.key-id"), "enrollMarker": str(cls.node / "enroll-open"),
            "policyFile": str(cls.node / "policy.json"), "policyLastGoodFile": str(cls.node / "last-good.json"),
            "policyAudit": str(cls.node / "audit.jsonl"), "statusCache": str(cls.node / "cache.json"),
            "commandLedger": str(cls.node / "ledger.json")}))
        # The member endpoint as the forced command: real code, Asterisk faked.
        runner = base / "run-endpoint.py"
        runner.write_text(textwrap.dedent(f"""
            import importlib.machinery, importlib.util, json, sys, time
            sys.path.insert(0, {str(ROOT / "common")!r})
            loader = importlib.machinery.SourceFileLoader("agent", {str(ROOT / "member/asrplus-agent")!r})
            spec = importlib.util.spec_from_loader(loader.name, loader)
            agent = importlib.util.module_from_spec(spec); loader.exec_module(agent)
            agent.collect = lambda config: {{"hub": config["hub"], "node": str(config["node"]),
                "generated_epoch": int(time.time()), "connections": [], "last_talkers": []}}
            config = json.load(open({str(cls.config)!r}))
            print(json.dumps(agent.endpoint(config)))
        """))
        forced = f"{sys.executable} {runner}"
        authorized = base / "authorized_keys"
        authorized.write_text(f'restrict,command="{forced}" {(base / "master.pub").read_text().strip()}\n')
        os.chmod(authorized, 0o600)
        cls.port = free_port()
        (base / "sshd_config").write_text(textwrap.dedent(f"""
            Port {cls.port}
            ListenAddress 127.0.0.1
            HostKey {base / "host"}
            PidFile {base / "sshd.pid"}
            AuthorizedKeysFile {authorized}
            PasswordAuthentication no
            KbdInteractiveAuthentication no
            UsePAM no
            StrictModes no
            AllowUsers {getpass.getuser()}
            LogLevel ERROR
        """))
        cls.server = subprocess.Popen([SSHD, "-D", "-e", "-f", str(base / "sshd_config")],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise unittest.SkipTest("a user-run sshd could not start here")
        host_pub = " ".join((base / "host.pub").read_text().split()[:2])
        cls.known_hosts = base / "known_hosts"
        cls.known_hosts.write_text(f"[127.0.0.1]:{cls.port} {host_pub}\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=10)
        cls.temp.cleanup()

    def setUp(self):
        self.endpoint = endpoint = load_endpoint()
        endpoint.MASTER_KEY = self.base / "master"
        endpoint.MASTER_KNOWN_HOSTS = self.known_hosts
        endpoint.MEMBER_USER = getpass.getuser()
        endpoint.MEMBER_SSH_OPTIONS = ["-p", str(self.port)]
        endpoint.CONTROL_DIR = self.base / "ctl"
        self.definition = asrplus_network.parse(NETWORK).resolve("hub-b")
        for name in ("command.key", "command.key-id", "policy.json", "last-good.json", "cache.json"):
            (self.node / name).unlink(missing_ok=True)
        (self.node / "enroll-open").write_text("")

    def test_enroll_status_and_signed_policy_over_real_ssh(self):
        self.assertTrue(self.endpoint.member_request(self.definition, "enroll",
                                                     {"key": KEY.hex(), "keyId": "hub-b-k1"})["ok"])
        self.assertFalse(self.endpoint.member_request(self.definition, "enroll",
                                                      {"key": "cd" * 32, "keyId": "hub-b-k1"})["ok"])
        status = self.endpoint.member_request(self.definition, "status")
        self.assertEqual((status["ok"], status["status"]["hub"], status["status"]["policy"]["source"]),
                         (True, "hub-b", "default"))
        document = asrplus_policy.sign_policy("hub-b", "1998", "hub-b-k1", 1, {"talkerHistoryRows": 4}, KEY)
        ack = self.endpoint.member_request(self.definition, "policy", document)["ack"]
        self.assertTrue(asrplus_policy.verify_policy_ack(ack, KEY, "hub-b-k1", "hub-b")["ok"])
        forged = asrplus_policy.sign_policy("hub-b", "1998", "hub-b-k1", 2, {}, bytes.fromhex("cd" * 32))
        ack = self.endpoint.member_request(self.definition, "policy", forged)["ack"]
        self.assertFalse(ack["ok"])
        self.assertEqual(self.endpoint.member_request(self.definition, "status")["status"]["policy"]["revision"], 1)

    def test_the_pinned_key_runs_only_the_forced_command(self):
        ssh = ["ssh", "-i", str(self.base / "master"), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
               "-o", f"UserKnownHostsFile={self.known_hosts}", "-o", "StrictHostKeyChecking=yes",
               "-p", str(self.port), f"{getpass.getuser()}@127.0.0.1"]
        marker = self.base / "owned"
        result = RUN([*ssh, f"touch {marker}"], input="status\n", capture_output=True, text=True, timeout=20)
        self.assertFalse(marker.exists())  # the command line is ignored; the forced command ran
        self.assertIn('"ok"', result.stdout)
        tty = RUN([*ssh, "-tt"], input="status\n", capture_output=True, text=True, timeout=20)
        self.assertNotIn("\r", tty.stdout)
        other = RUN([*ssh[:2], str(self.base / "other"), *ssh[3:], "true"], capture_output=True, text=True, timeout=20)
        self.assertNotEqual(other.returncode, 0)  # any other key is refused

    def test_a_changed_host_key_is_refused(self):
        wrong = self.base / "wrong_known_hosts"
        RUN([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-f", str(self.base / "impostor")], check=True)
        pub = " ".join((self.base / "impostor.pub").read_text().split()[:2])
        wrong.write_text(f"[127.0.0.1]:{self.port} {pub}\n")
        self.endpoint.MASTER_KNOWN_HOSTS = wrong
        with self.assertRaises(RuntimeError):
            self.endpoint.member_request(self.definition, "status")
        self.assertFalse((self.node / "cache.json").exists())  # nothing reached the member


if __name__ == "__main__":
    unittest.main()
