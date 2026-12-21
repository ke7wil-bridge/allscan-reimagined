"""Offline master/member toggle tests using the existing signed-policy fixtures."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
import asrplus_capacity as capacity
import asrplus_capacity_network as network
import asrplus_policy_store as store
import asrplus_settings_backup as backup

loader = importlib.machinery.SourceFileLoader("backup_cli", str(BASE / "setup/asrplus-backups"))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


class Toggle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / capacity.NETWORK).parent.mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"}]}))
        keys = self.root / "etc/asrplus/keys"
        keys.mkdir(parents=True)
        key = keys / "hub-b.key"
        key.write_text("ab" * 32 + "\n")
        key.chmod(0o600)
        (keys.parent / "command-integrity.json").write_text(json.dumps({"hubs": {
            "hub-b": {"keyFile": str(key), "keyId": "hub-b-1", "mode": "required"}}}))
        (self.root / capacity.ROLE).write_text("controller\n")
        (self.root / "var/lib").mkdir(parents=True)
        self.env = network.Env(self.root)

    def call(self, **request):
        return cli.web(self.env, json.dumps(request))

    def test_members_default_off_and_signed_toggle_preserves_other_settings(self):
        self.assertEqual([row["enabled"] for row in self.call(action="overview")["nodes"]], [False, False])
        store.change("hub-b", "1998", bytes.fromhex("ab" * 32), "hub-b-1",
                     {"settingsBackupHour": 4, "settingsBackupRetention": 14}, root=self.env.policy)
        for enabled in (True, False):
            result = self.call(action="save", node="hub-b", enabled=enabled)
            self.assertTrue(result["ok"], result)
            record = store.read("hub-b", self.env.policy)
            self.assertEqual(record["document"]["settings"], {"settingsBackup": int(enabled),
                             "settingsBackupHour": 4, "settingsBackupRetention": 14})
            self.assertEqual(result["nodes"][1]["enabled"], enabled)
        self.assertFalse(cli.local_manager(self.env).settings()["enabled"])

    def test_master_toggle_does_not_create_member_policy(self):
        crypto = mock.Mock()
        with mock.patch.object(backup, "load_asr_crypto", return_value=crypto):
            self.assertTrue(self.call(action="save", node="hub-a", enabled=True)["ok"])
            self.assertTrue(cli.local_manager(self.env).settings()["enabled"])
            self.assertTrue(self.call(action="save", node="hub-a", enabled=False)["ok"])
        self.assertFalse(cli.local_manager(self.env).settings()["enabled"])
        self.assertEqual(store.read("hub-b", self.env.policy), {})

    def test_reject_untrusted_controls(self):
        for bad in [{"action": "save", "node": "../hub-a", "enabled": True},
                    {"action": "save", "node": "hub-a", "enabled": "yes"},
                    {"action": "save", "node": "hub-a", "enabled": True, "hour": 5}]:
            self.assertFalse(self.call(**bad)["ok"])
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertFalse(self.call(action="save", node="hub-a", enabled=True)["ok"])


if __name__ == "__main__":
    unittest.main()
