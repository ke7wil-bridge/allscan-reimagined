"""Settings backups on a Docker node: files live in ASR's container folders, archives stay portable."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import test_settings_backup as _engine
backup, BASE, crypto = _engine.backup, _engine.BASE, _engine.crypto

sys.path.insert(0, str(BASE / "common"))
import asrplus_settings_restore as restoring
import asrplus_runtime


class DockerSettingsBackup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.host, self.ast, self.asr = self.top / "host", self.top / "asterisk_conf", self.top / "asr_config"
        for name, value in (("host/etc/machine-id", b"b" * 32), ("host/etc/asrplus/policy.json", b'{"settings":{}}'),
                            ("host/etc/asrplus/command.key", b"excluded-fixture-key"),
                            ("asterisk_conf/rpt.conf", b"[641897]\npassword=fixture-secret\n"),
                            ("asterisk_conf/custom/link.conf", b"test=1"),
                            ("asr_config/config.json", b'{"title":"Docker"}'),
                            ("asr_config/secrets.json", b'{"token":"fixture-secret"}')):
            path = self.top / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(value)
        self.root = backup.MappedRoot({"etc/asterisk": self.ast, "etc/allscan-reimagined": self.asr}, self.host)
        self.state, self.status = self.top / "state", self.top / "public" / "status.json"
        self.manager = backup.Backup(self.root, self.state, self.status, crypto, zone=ZoneInfo("UTC"))

    def day(self, n):
        return datetime(2026, 1, n, 3, tzinfo=timezone.utc)

    def test_mapping_sends_two_prefixes_to_the_container_folders(self):
        self.assertEqual(self.root / "etc/asterisk/rpt.conf", self.ast / "rpt.conf")
        self.assertEqual(self.root / "etc/asterisk", self.ast)
        self.assertEqual(self.root / "etc/allscan-reimagined/config.json", self.asr / "config.json")
        self.assertEqual(self.root / "etc/machine-id", self.host / "etc/machine-id")
        self.assertEqual(self.root / "etc/asterisk-other/x", self.host / "etc/asterisk-other/x")

    def test_archive_uses_native_names_and_excludes_keys(self):
        names = set(backup.collect(self.root))
        self.assertEqual(names, {"etc/asterisk/rpt.conf", "etc/asterisk/custom/link.conf",
                                 "etc/allscan-reimagined/config.json", "etc/allscan-reimagined/secrets.json",
                                 "etc/asrplus/policy.json"})

    def test_backup_verify_and_restore_round_trip(self):
        self.manager.configure(True, 3)
        self.assertEqual(self.manager.run(self.day(1))["state"], "saved")
        self.assertTrue(restoring.verify_latest(self.manager)["ok"])
        (self.ast / "rpt.conf").write_bytes(b"changed")
        (self.ast / "custom/link.conf").unlink()
        (self.asr / "config.json").write_bytes(b"changed")
        result = restoring.restore(self.manager)
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.ast / "rpt.conf").read_bytes(), b"[641897]\npassword=fixture-secret\n")
        self.assertEqual((self.ast / "custom/link.conf").read_bytes(), b"test=1")
        self.assertEqual((self.asr / "config.json").read_bytes(), b'{"title":"Docker"}')
        self.assertFalse((self.host / "etc/asterisk").exists())  # nothing leaked onto the host's own /etc

    def test_restore_refuses_a_symlinked_target_inside_the_container_folder(self):
        self.manager.configure(True, 3)
        self.manager.run(self.day(1))
        (self.ast / "rpt.conf").unlink()
        (self.ast / "rpt.conf").symlink_to(self.top / "elsewhere")
        self.assertFalse(restoring.restore(self.manager)["ok"])
        self.assertFalse((self.top / "elsewhere").exists())


class NodeRoot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        for name in ("ast", "asr"):
            (self.top / name).mkdir()
        self.profile = self.top / "profile.json"
        self.mode = self.top / "runtime.json"

    def write(self, **extra):
        value = {"schema": 1, "backend": "container-host", "webContainer": "web", "asteriskContainer": "ast",
                 "asrConfig": str(self.top / "asr"), "asteriskConfig": str(self.top / "ast")} | extra
        self.profile.write_text(json.dumps(value))
        self.profile.chmod(0o644)
        self.mode.write_text('{"mode": "docker"}')

    def patched(self):
        import os
        uid = os.getuid()
        real = asrplus_runtime._safe_root_file
        return (mock.patch.object(asrplus_runtime, "PROFILE", self.profile),
                mock.patch.object(asrplus_runtime, "MODE_FILE", self.mode),
                mock.patch.object(asrplus_runtime, "docker_mode", lambda f=self.mode: asrplus_runtime.json.loads(f.read_text()).get("mode") == "docker" if f.exists() else False),
                mock.patch.object(asrplus_runtime, "_safe_root_file", lambda path, owner: real(path, uid)))

    def test_native_node_and_test_roots_are_unchanged(self):
        self.assertEqual(backup.node_root(Path("/")), Path("/"))
        self.assertEqual(backup.node_root(self.top), self.top)

    def test_docker_node_maps_to_the_profile_folders(self):
        self.write()
        a, b, c, d = self.patched()
        with a, b, c, d:
            root = backup.node_root(Path("/"))
        self.assertIsInstance(root, backup.MappedRoot)
        self.assertEqual(root / "etc/asterisk/rpt.conf", self.top / "ast/rpt.conf")
        self.assertEqual(root / "etc/allscan-reimagined/config.json", self.top / "asr/config.json")

    def test_bad_profile_folder_is_refused(self):
        self.write(asteriskConfig="/etc/../tmp/x")
        a, b, c, d = self.patched()
        with a, b, c, d, self.assertRaises(ValueError):
            backup.node_root(Path("/"))

    def test_packaged_helper_is_trusted_only_at_its_installed_path(self):
        self.assertEqual(backup.ASR_HELPERS[-1], Path("/usr/local/lib/asrplus/asr-config-export.py"))


if __name__ == "__main__":
    unittest.main()
