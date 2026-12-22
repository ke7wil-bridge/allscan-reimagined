#!/usr/bin/env python3
"""ASRPlus member agent: per-node config flags, signing, ledger and site hooks, offline.

Uses documentation node numbers and a temporary filesystem; never touches
SSH, Asterisk or a real ban helper. Run: python3 asrplus/tests/test_member_agent.py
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
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from site_trust import writable_by_others  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

from asrplus_command_integrity import IntegrityError, sign_command, verify_acknowledgment  # noqa: E402

KEY = bytes.fromhex("ef" * 32)


def load_agent():
    path = ROOT / "member" / "asrplus-agent"
    loader = importlib.machinery.SourceFileLoader("asrplus_agent_under_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module



class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = self.base = Path(self.temp.name)
        key = base / "hub.key"
        key.write_text(KEY.hex())
        os.chmod(key, 0o600)
        self.agent = load_agent()
        self.agent.DEFAULT_SITE_HOOKS = base / "site" / "asrplus_agent_hooks.py"
        self.config = {
            "hub": "hub-b", "node": "1998", "server": "asrplus@controller.example",
            "key": str(base / "ssh-key"), "knownHosts": str(base / "known_hosts"),
            "controlPath": str(base / "ssh-%C"),
            "commandLedger": str(base / "ledger" / "executed.json"),
            "commandIntegrity": {"keyFile": str(key), "keyId": "hub-b-k1", "mode": "required"},
        }
        self.links = []
        self.agent.execute_native_link = lambda args: (
            self.links.append(list(args)) or {"ok": True, "exitCode": 0, "message": "ok"})
        self.ssh = []
        self.agent.collect = lambda config: {"hub": config["hub"], "node": str(config["node"]),
                                             "connections": []}

    def tearDown(self):
        self.temp.cleanup()

    def command(self, action="connect", **extra):
        payload = {"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z", "hub": "hub-b",
                   "localNode": "1998", "action": action, "node": "2000", "permanent": False,
                   "actor": "op"} | extra
        return sign_command(payload, KEY, "hub-b-k1")

    def fake_ssh(self, replies):
        def run_ssh(config, name, stdin=""):
            self.ssh.append((name, stdin))
            reply = replies.get(name.split(" ")[0], {"ok": True})
            return subprocess.CompletedProcess([name], 0, json.dumps(reply), "")
        self.agent.run_ssh = run_ssh

    def test_signed_connect_runs_once(self):
        command = self.command(permanent=True)
        ack = self.agent.execute_once(self.config, command)
        verify_acknowledgment(ack, command, KEY, "hub-b-k1", "hub-b")
        self.assertTrue(ack["ok"])
        self.assertEqual(self.links, [["/usr/sbin/asterisk", "-rx", "rpt cmd 1998 ilink 13 2000"]])
        again = self.agent.execute_once(self.config, command)
        self.assertEqual(again, ack)
        self.assertEqual(len(self.links), 1)
        tampered = dict(command, node="2001")
        with self.assertRaises(IntegrityError):
            self.agent.execute_once(self.config, tampered)

    def test_signed_link_modes_run_the_matching_ilink(self):
        cases = [("monitor", False, "2"), ("monitor", True, "12"),
                 ("local-monitor", False, "8"), ("local-monitor", True, "18")]
        for mode, permanent, number in cases:
            self.links.clear()
            ack = self.agent.execute_once(self.config, self.command(linkMode=mode, permanent=permanent))
            self.assertTrue(ack["ok"], ack)
            self.assertEqual(self.links, [["/usr/sbin/asterisk", "-rx", f"rpt cmd 1998 ilink {number} 2000"]])

    def test_link_mode_refused_when_invalid_or_not_a_connect(self):
        for extra in ({"linkMode": "listen"}, {"linkMode": "monitor", "_action": "disconnect"}):
            self.links.clear()
            action = extra.pop("_action", "connect")
            ack = self.agent.execute_once(self.config, self.command(action, **extra))
            self.assertFalse(ack["ok"])
            self.assertEqual(self.links, [])

    def test_monitor_permanent_still_needs_permanent_authorization(self):
        config = self.config | {"permanentLinks": False}
        ack = self.agent.execute_once(config, self.command(linkMode="monitor", permanent=True))
        self.assertFalse(ack["ok"])
        self.assertEqual(self.links, [])
        self.assertTrue(self.agent.execute_once(config, self.command(linkMode="monitor"))["ok"])
        self.assertEqual(self.links[-1][-1], "rpt cmd 1998 ilink 2 2000")

    def test_custom_helper_gets_link_mode_argument(self):
        config = self.config | {"controlHelper": ["/usr/local/sbin/custom-link"]}
        self.agent.execute_once(config, self.command(linkMode="monitor"))
        self.assertEqual(self.links[-1], ["/usr/local/sbin/custom-link", "connect", "1998", "2000",
                                          "temporary", "--link-mode", "monitor"])
        self.agent.execute_once(config, self.command())
        self.assertNotIn("--link-mode", self.links[-1])

    def test_bridge_doorway_drop_holds(self):
        # #685: the member's own ASR bridge doorway gets a durable hold, not a raw ilink 11.
        import asrplus_bridge_hold
        asr = self.base / "asr-config.json"
        asr.write_text(json.dumps({"node": "1998", "bridges": [
            {"id": "dmr", "mode": "dmr", "node": "1001", "cardType": "standard", "fixedBridgeRecovery": True}]}))
        holds = []

        def hold_run(arguments, **kwargs):
            holds.append(list(arguments))
            return subprocess.CompletedProcess(arguments, 0, json.dumps(
                {"ok": True, "bridgeId": "dmr", "manualDisconnect": True}) + "\n", "")
        with mock.patch.object(asrplus_bridge_hold, "ASR_CONFIG", asr), \
                mock.patch.object(asrplus_bridge_hold.subprocess, "run", hold_run):
            ack = self.agent.execute_once(self.config, self.command("disconnect", node="1001"))
        self.assertTrue(ack["ok"], ack)
        self.assertEqual(holds, [[asrplus_bridge_hold.RECOVERY, "--manual-link", "disconnect", "dmr"]])
        self.assertEqual(self.links, [])

    def test_wrong_member_refused(self):
        command = sign_command({"id": os.urandom(16).hex(), "hub": "hub-c", "localNode": "1997",
                                "action": "connect", "node": "2000"}, KEY, "hub-b-k1")
        with self.assertRaises(IntegrityError):
            self.agent.execute_once(self.config, command)
        self.assertEqual(self.links, [])

    def test_allowed_actions_and_permanent_links(self):
        config = self.config | {"allowedActions": ["connect", "disconnect", "ban", "unban", "ban-list"],
                                "permanentLinks": False}
        ack = self.agent.execute_once(config, self.command("drop-client", node="N0CALL"))
        self.assertFalse(ack["ok"])
        self.assertIn("accepts", ack["message"])
        ack = self.agent.execute_once(config, self.command(permanent=True))
        self.assertFalse(ack["ok"])
        self.assertIn("permanent links not authorized", ack["message"])
        ack = self.agent.execute_once(config, self.command())
        self.assertTrue(ack["ok"])
        self.assertEqual(self.links, [["/usr/sbin/asterisk", "-rx", "rpt cmd 1998 ilink 3 2000"]])

    def test_control_helper(self):
        config = self.config | {"controlHelper": ["/usr/local/sbin/link-helper"]}
        self.agent.execute_once(config, self.command("disconnect"))
        self.assertEqual(self.links, [["/usr/local/sbin/link-helper", "disconnect", "1998", "2000", "temporary"]])

    def test_bans_refused_unless_policy_turns_them_on(self):
        command = self.command("ban", kind="allstar-call", value="N0CALL", duration="1h", reason="x")
        with mock.patch.object(self.agent, "active_policy", return_value={"settings": {"banSharing": 0}}), \
                mock.patch.object(self.agent.subprocess, "run", side_effect=AssertionError("must not run")):
            result = self.agent.execute_action(self.config, command)
        self.assertEqual((result["ok"], result["message"]), (False, "network bans are off on this node"))

    def test_ban_broker(self):
        requests, results = self.base / "requests", self.base / "results"
        requests.mkdir()
        results.mkdir()
        config = self.config | {"banBroker": {"requests": str(requests), "results": str(results)}}
        command = self.command("ban", kind="allstar-call", value="N0CALL", duration="1h", reason="x")
        (results / f"{command['id']}.json").write_text(json.dumps(
            {"id": command["id"], "ok": True, "exitCode": 0, "message": "banned"}))
        with mock.patch.object(self.agent, "active_policy", return_value={"settings": {"banSharing": 1}}), \
                mock.patch.object(self.agent.subprocess, "run",
                                  side_effect=AssertionError("ban helper must not run directly")):
            ack = self.agent.execute_once(config, command)
        self.assertEqual((ack["ok"], ack["message"]), (True, "banned"))
        request = json.loads((requests / f"{command['id']}.json").read_text())
        self.assertEqual(request["command"]["id"], command["id"])

    def test_bridge_control_default_off(self):
        command = self.command("bridge-control", node="", operation="disconnect",
                               bridgeId="ysf_wide", destination="", client="", bridgeMode="")
        with mock.patch.object(self.agent, "broker_bridge", side_effect=AssertionError("broker called")):
            self.assertFalse(self.agent.execute_once(self.config, command)["ok"])

    def test_bridge_control_uses_verified_broker(self):
        requests, results = self.base / "bridge-requests", self.base / "bridge-results"
        requests.mkdir()
        results.mkdir()
        config = self.config | {"allowedActions": ["bridge-control"], "bridgeBroker": {"requests": str(requests), "results": str(results)}}
        command = self.command("bridge-control", node="", operation="disconnect",
                               bridgeId="ysf_wide", destination="", client="", bridgeMode="")
        (results / f"{command['id']}.json").write_text(json.dumps(
            {"id": command["id"], "ok": True, "exitCode": 0, "message": "disconnected"}))
        with mock.patch.object(self.agent.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            ack = self.agent.execute_once(config, command)
        self.assertEqual((ack["ok"], ack["message"]), (True, "disconnected"))
        self.assertEqual(run.call_args.args[0],
                         ["/usr/bin/systemctl", "start", "--no-block", "asrplus-bridge-broker.service"])
        request = json.loads((requests / f"{command['id']}.json").read_text())
        self.assertEqual(request["command"]["bridgeId"], "ysf_wide")

    def test_update_action_without_update_manager_fails_closed(self):
        with mock.patch.dict(sys.modules, {"asrplus_update_executor": None}):
            with self.assertRaises(IntegrityError):
                self.agent.execute_once(self.config, self.command("asr-update-start"))

    def test_push_status_false_polls_only(self):
        command = self.command()
        self.fake_ssh({"asrplus-poll": {"ok": True, "command": command}})
        self.assertEqual(self.agent.sync_once(self.config | {"pushStatus": False}), 0)
        self.assertEqual([name.split(" ")[0] for name, _ in self.ssh], ["asrplus-poll", "asrplus-ack"])
        self.assertEqual(len(self.links), 1)

    def test_control_polling_false_pushes_status_only(self):
        self.fake_ssh({})
        self.assertEqual(self.agent.sync_once(self.config | {"controlPolling": False}), 0)
        self.assertEqual([name for name, _ in self.ssh], ["asrplus-status"])
        self.assertEqual(self.links, [])

    def test_default_sync_executes_and_acknowledges(self):
        command = self.command("disconnect")
        self.fake_ssh({"asrplus-sync": {"ok": True, "command": command}})
        self.agent.sync_once(self.config)
        names = [name.split(" ")[0] for name, _ in self.ssh]
        self.assertEqual(names[:2], ["asrplus-sync", "asrplus-ack"])

    def test_site_hooks(self):
        site = self.agent.DEFAULT_SITE_HOOKS
        site.parent.mkdir()
        site.write_text(
            "AGENT_ACTIONS = {'site-check'}\n"
            "CHECKED = []\n"
            "def agent_check(command, config):\n    CHECKED.append(command['id'])\n"
            "def agent_ack(command, config, integrity, integrity_module, central):\n"
            "    return integrity_module.sign_acknowledgment({'ok': True, 'exitCode': 0, 'message': 'site'},\n"
            "        command, integrity['key'], integrity['keyId'])\n"
            "def status_extra(config):\n    return {'site_extra': config['node']}\n")
        os.chmod(site.parent, 0o700)
        os.chmod(site, 0o600)
        self.agent.SITE_HOOKS_OWNER = os.geteuid()
        command = self.command("site-check")
        ack = self.agent.execute_once(self.config, command)
        self.assertEqual(ack["message"], "site")
        hooks = self.agent.site_hooks(self.config)
        self.assertEqual(hooks.CHECKED, [command["id"]])
        self.assertEqual(self.agent.stamped_status(self.config)["site_extra"], "1998")
        self.assertEqual(self.links, [])

    def test_untrusted_site_hooks_refused(self):
        site = self.agent.DEFAULT_SITE_HOOKS
        site.parent.mkdir()
        site.write_text("AGENT_ACTIONS = {'site-check'}\n")
        os.chmod(site.parent, 0o700)
        self.agent.SITE_HOOKS_OWNER = os.geteuid()
        with writable_by_others(site.parent), self.assertRaises(PermissionError):
            self.agent.execute_once(self.config, self.command("site-check"))

    def test_no_site_hooks_site_action_is_refused(self):
        ack = self.agent.execute_once(self.config, self.command("site-check"))
        self.assertFalse(ack["ok"])
        self.assertEqual(self.links, [])

    def test_settings_backup_policy_is_applied_and_reported_without_archive_names(self):
        root = self.base.resolve() / "node"
        root.mkdir()
        state = root / "backup"
        status = root / "status" / "status.json"
        config = self.config | {"settingsBackupRoot": str(root),
                                "settingsBackupState": str(state),
                                "settingsBackupStatus": str(status)}
        class Crypto:
            @staticmethod
            def encryption_backend(): return True
        settings = self.agent.asrplus_policy.effective({"settingsBackup": 1,
            "settingsBackupHour": 4, "settingsBackupRetention": 14})
        document = {"settings": {"settingsBackup": 1, "settingsBackupHour": 4,
                                  "settingsBackupRetention": 14}}
        with mock.patch.object(self.agent.asrplus_settings_backup, "load_asr_crypto", return_value=Crypto):
            result = self.agent.apply_settings_backup_policy(config, document, settings)
        self.assertEqual((result["state"], result["hour"], result["keep"]), ("waiting", 4, 14))
        projected = self.agent.settings_backup_status(config)
        self.assertEqual((projected["state"], projected["copies"]), ("waiting", 0))
        self.assertNotIn("encryption", json.dumps(projected).lower())
        self.assertEqual(projected["checkedLocal"], result["checkedLocal"])
        self.assertEqual(projected["zone"], result["zone"])
        # Off-node copy status is reported as a bounded, detail-free projection.
        self.assertEqual(projected["upload"]["state"], "off")
        self.assertNotIn("host", projected["upload"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
