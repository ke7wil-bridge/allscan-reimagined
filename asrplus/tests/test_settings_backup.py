"""Offline, synthetic settings backup tests. Never access installed node files."""
import importlib.util
import hashlib
import hmac
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
import asrplus_settings_backup as backup

spec = importlib.util.spec_from_file_location("fixture_asr_export", BASE.parent / "scripts/asr-config-export.py")
crypto = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crypto)
try:
    crypto.encryption_backend()
except ValueError:
    class SyntheticCrypto:
        """Authenticated test envelope for hosts without python3-cryptography."""
        ENCRYPTED_MAGIC = b"ASRPLUS-TEST\0"

        @staticmethod
        def encryption_backend():
            return True

        @classmethod
        def encrypt_archive(cls, raw, key):
            mask = hashlib.sha256(key).digest()
            body = bytes(value ^ mask[index % len(mask)] for index, value in enumerate(raw))
            return cls.ENCRYPTED_MAGIC + hmac.new(key, body, hashlib.sha256).digest() + body

        @classmethod
        def decrypt_archive(cls, value, key):
            if not value.startswith(cls.ENCRYPTED_MAGIC):
                raise ValueError("bad test envelope")
            tag_at = len(cls.ENCRYPTED_MAGIC)
            tag, body = value[tag_at:tag_at + 32], value[tag_at + 32:]
            if not hmac.compare_digest(tag, hmac.new(key, body, hashlib.sha256).digest()):
                raise ValueError("test envelope authentication failed")
            mask = hashlib.sha256(key).digest()
            return bytes(item ^ mask[index % len(mask)] for index, item in enumerate(body)), True

    crypto = SyntheticCrypto


class SettingsBackupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"
        self.status = self.root / "public" / "status.json"
        self.manager = backup.Backup(self.root, self.state, self.status, crypto, zone=ZoneInfo("America/Phoenix"))
        self.write("etc/machine-id", b"a" * 32)
        self.write("etc/asterisk/rpt.conf", b"[123456]\npassword=fixture-secret\n")
        self.write("etc/asterisk/custom/link.conf", b"test=1")
        self.write("etc/allscan-reimagined/config.json", b'{"title":"Fixture"}')
        self.write("etc/allscan-reimagined/secrets.json", b'{"token":"fixture-secret"}')
        self.write("etc/asrplus/policy.json", b'{"settings":{}}')
        self.write("etc/asrplus/command.key", b"excluded-fixture-key")
        self.write("etc/asterisk/audio.wav", b"not settings")

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        return path

    def day(self, n):
        return datetime(2026, 1, n, 10, tzinfo=timezone.utc)  # 03:00 in fixture node zone

    def test_verify_is_silent_when_backups_are_off(self):
        # The timer runs "verify" after every check; with backups off and no ASR
        # encryption helper installed it must not print a failure.
        import contextlib, io
        from unittest import mock
        real, out = backup.Backup, io.StringIO()
        local = lambda root, state, status, crypto, owner=None: real(self.root, state, status, crypto, zone=ZoneInfo("UTC"))
        with mock.patch.object(backup, "STATE", self.state), mock.patch.object(backup, "STATUS", self.status), \
                mock.patch.object(backup.os, "geteuid", return_value=0), mock.patch.object(backup, "Backup", local), \
                mock.patch.object(backup, "load_asr_crypto", side_effect=ValueError("not installed")), \
                mock.patch.object(sys, "argv", ["x", "verify"]), contextlib.redirect_stdout(out):
            self.assertEqual(backup.main(), 0)
        self.assertEqual(out.getvalue(), "")

    def test_defaults_off_no_key_no_archive(self):
        self.assertEqual(self.manager.run(self.day(1))["state"], "off")
        self.assertFalse((self.state / "encryption.key").exists())
        self.assertEqual(self.manager.archives(), [])

    def test_schedule_and_bounded_retry_windows(self):
        self.manager.configure(True, 2, 4)
        outside = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        self.assertEqual(self.manager.run(outside)["state"], "waiting")
        first = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
        self.assertEqual(self.manager.run(first)["state"], "saved")
        archive = self.manager.archives()[0]
        self.assertEqual(self.manager.run(first.replace(minute=15))["state"], "saved")
        self.assertEqual(self.manager.archives(), [archive])

    def test_back_up_now_ignores_the_schedule_and_the_once_a_day_rule(self):
        self.manager.configure(True, 3, 4)
        early = datetime(2026, 1, 1, 7, 30, tzinfo=timezone.utc)   # 00:30 node local, outside the window
        self.assertEqual(self.manager.run(early)["state"], "waiting")
        self.assertEqual(self.manager.archives(), [])
        self.assertEqual(self.manager.run(early, force=True)["state"], "saved")
        self.assertEqual(len(self.manager.archives()), 1)
        self.assertEqual(self.manager.run(early.replace(minute=45), force=True)["state"], "saved")
        self.assertEqual(len(self.manager.archives()), 2)
        self.assertEqual(self.manager.run(self.day(1).replace(hour=11))["state"], "saved")   # scheduled run adds none
        self.assertEqual(len(self.manager.archives()), 2)
        self.manager.configure(True, 2, 4)
        self.manager.run(early.replace(minute=50), force=True)
        self.assertEqual(len(self.manager.archives()), 2)   # retention still applies

    def test_local_zone_dst_and_utc_archive_order(self):
        self.manager.zone = ZoneInfo("America/New_York")
        self.manager.configure(True, 7, 2)
        # 02:00 is skipped on Mar 8, so 03:00 EDT is the retry hour.
        self.assertEqual(self.manager.run(datetime(2026, 3, 8, 7, tzinfo=timezone.utc))["state"], "saved")
        self.assertEqual(self.manager.archives()[0].name[:15], "20260308T070000")
        self.manager.configure(True, 7, 1)
        first = datetime(2026, 11, 1, 5, tzinfo=timezone.utc)
        result = self.manager.run(first)
        self.assertEqual(result["latestLocal"], "2026-11-01 01:00 EDT")
        count = len(self.manager.archives())
        self.assertEqual(self.manager.run(first.replace(hour=6))["state"], "saved")
        self.assertEqual(len(self.manager.archives()), count)

    def test_east_of_utc_local_day_uses_previous_utc_date(self):
        self.manager.zone = ZoneInfo("Asia/Tokyo")
        self.manager.configure(True, 7)
        now = datetime(2026, 1, 1, 18, tzinfo=timezone.utc)
        result = self.manager.run(now)
        self.assertEqual(result["state"], "saved")
        self.assertEqual(result["latestLocal"], "2026-01-02 03:00 JST")
        self.assertEqual(self.manager.run(now.replace(minute=15))["state"], "saved")
        self.assertEqual(len(self.manager.archives()), 1)

    def test_encrypted_capture_retention_preview_and_tamper(self):
        self.manager.configure(True, 1)
        self.assertEqual(self.manager.run(self.day(1))["state"], "saved")
        first = self.manager.archives()[0]
        self.assertEqual(first.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.state / "encryption.key").stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b"fixture-secret", first.read_bytes())
        self.assertTrue(first.read_bytes().startswith(crypto.ENCRYPTED_MAGIC))
        self.assertEqual(self.manager.run(self.day(1))["state"], "saved")
        self.assertEqual(self.manager.archives(), [first])
        changed = self.write("etc/asterisk/rpt.conf", b"new-secret")
        self.write("etc/asterisk/new.conf", b"new")
        (self.root / "etc/asterisk/custom/link.conf").unlink()
        preview = self.manager.preview(first.name)
        changes = {item["file"]: item["change"] for item in preview["changes"]}
        self.assertEqual(changes["etc/asterisk/rpt.conf"], "Would replace")
        self.assertEqual(changes["etc/asterisk/custom/link.conf"], "Would add")
        self.assertEqual(changes["etc/asterisk/new.conf"], "Not in backup; would leave alone")
        self.assertNotIn("etc/asrplus/command.key", changes)
        self.assertNotIn("etc/asterisk/audio.wav", changes)
        self.assertNotIn("secret", json.dumps(preview).replace("secrets.json", ""))
        self.assertEqual(changed.read_bytes(), b"new-secret")
        self.assertEqual(self.manager.run(self.day(2))["state"], "saved")
        self.assertFalse(first.exists())
        second = self.manager.archives()[0]
        raw = second.read_bytes()
        second.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaises(ValueError):
            self.manager.preview(second.name)
        self.assertEqual(self.manager.run(self.day(2))["state"], "failed")
        self.assertEqual(self.manager.archives(), [second])
        self.assertEqual(self.manager.configure(False)["state"], "off")
        self.assertEqual(self.manager.run(self.day(3))["state"], "off")
        self.assertEqual(self.manager.archives(), [second])

    def test_capture_failure_keeps_previous_and_key_loss_fails_closed(self):
        self.manager.configure(True, 1)
        self.assertEqual(self.manager.run(self.day(1))["state"], "saved")
        first = self.manager.archives()[0]
        (self.root / "etc/asterisk/rpt.conf").unlink()
        self.assertEqual(self.manager.run(self.day(2))["state"], "failed")
        self.assertEqual(self.manager.archives(), [first])
        self.assertEqual(self.manager.run(self.day(2).replace(hour=12))["state"], "failed")
        (self.state / "encryption.key").unlink()
        with self.assertRaises(ValueError):
            self.manager.configure(True)
        self.assertFalse((self.state / "encryption.key").exists())

    def test_bad_settings_paths_and_symlink(self):
        for keep in (0, 31, True, "7"):
            with self.assertRaises(ValueError):
                self.manager.configure(True, keep)
        self.manager.configure(True)
        self.write("outside", b"must not follow")
        (self.root / "etc/asterisk/leak.conf").symlink_to(self.root / "outside")
        self.assertEqual(self.manager.run(self.day(1))["state"], "failed")
        self.assertEqual(self.manager.archives(), [])
        with self.assertRaises(ValueError):
            self.manager.preview("../../outside")

    def test_bundle_identity_and_member_validation(self):
        raw = backup.payload("x", self.day(1), {"etc/asterisk/rpt.conf": b"a"})
        with self.assertRaises(ValueError):
            backup.unpack(raw, "y")
        raw = backup.payload("x", self.day(1), {"../../bad": b"a"})
        with self.assertRaises(ValueError):
            backup.unpack(raw, "x")


class IsolatedModeImportTests(unittest.TestCase):
    def test_sibling_restore_module_imports_under_python_dash_I(self):
        """The timer and the documented diagnostics run `python3 -I`, which drops the script's
        own folder from sys.path. verify/restore must still find asrplus_settings_restore."""
        import subprocess
        code = ("import importlib.util as u,sys;"
                "s=u.spec_from_file_location('m',sys.argv[1]);m=u.module_from_spec(s);s.loader.exec_module(m);"
                "import asrplus_settings_restore;print('ok')")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(BASE / "common/asrplus_settings_backup.py")],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "ok"), out.stderr)


if __name__ == "__main__":
    unittest.main()
