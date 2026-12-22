"""Offline tests for restoring settings from an off-node copy (issue #327).

Fake destination fixtures only: temporary folders, a fake S3 connection and a
fake sftp runner. No network, no real keys, no installed node paths.
"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_settings_backup as _engine

backup, BASE, crypto = _engine.backup, _engine.BASE, _engine.crypto
sys.path.insert(0, str(BASE / "common"))
import asrplus_backup_destination as dest
import asrplus_backup_offnode_restore as offnode
import asrplus_capacity as capacity
import asrplus_capacity_network as network

SECRET = "SuperSecretFixtureValue1234567890abcd"
ACCESS = "AKIAFIXTURE0001"
RPT = b"[123456]\npassword=fixture-secret\n"


class FakeResponse:
    def __init__(self, status, body):
        self.status, self.body = status, body

    def read(self, limit):
        return self.body[:limit]


class FakeS3:
    """Serves the objects it is given; records every request."""
    objects = {}
    calls = []
    status = None

    def __init__(self, host, timeout, context):
        self.host = host

    def request(self, method, path, body=None, headers=None):
        FakeS3.calls.append({"method": method, "path": path, "headers": dict(headers or {})})
        self.path = path

    def getresponse(self):
        if FakeS3.status:
            return FakeResponse(FakeS3.status, b"<Error>secret detail</Error>")
        base, _, query = self.path.partition("?")
        if "list-type=2" in query:
            first = "continuation-token" not in query
            keys = sorted(FakeS3.objects)
            chosen = keys[:1] if first else keys[1:]
            xml = "".join(f"<Contents><Key>{k}</Key><Size>{len(FakeS3.objects[k])}</Size></Contents>" for k in chosen)
            more = "<IsTruncated>true</IsTruncated><NextContinuationToken>tok1</NextContinuationToken>" if first and len(keys) > 1 else "<IsTruncated>false</IsTruncated>"
            return FakeResponse(200, f"<ListBucketResult>{xml}{more}</ListBucketResult>".encode())
        key = base.split("/", 2)[2]
        return FakeResponse(200, FakeS3.objects[key]) if key in FakeS3.objects else FakeResponse(404, b"")

    def close(self):
        pass


class OffNodeCase(unittest.TestCase):
    write = _engine.SettingsBackupTest.write      # reuse the fixture without its inherited tests
    day = _engine.SettingsBackupTest.day

    def setUp(self):
        _engine.SettingsBackupTest.setUp(self)
        FakeS3.objects, FakeS3.calls, FakeS3.status = {}, [], None
        label = mock.patch.object(dest, "host_label", return_value="node-a")
        label.start()
        self.addCleanup(label.stop)
        self.runner = mock.Mock()
        self.place = dest.Destination(self.state, self.status.parent, zone=ZoneInfo("America/Phoenix"),
                                      runner=self.runner, connection=FakeS3, root=self.root)
        self.off = offnode.OffNode(self.place)
        self.manager.configure(True, 3)
        self.assertEqual(self.manager.run(self.day(1))["state"], "saved")
        self.name = self.manager.archives()[0].name
        self.blob = self.manager.archives()[0].read_bytes()
        (self.root / "media/usb/asrplus/node-a").mkdir(parents=True)
        self.folder = self.root / "media/usb/asrplus/node-a"

    def use_folder(self, enabled=True):
        self.place.save({"enabled": enabled, "type": "folder", "path": "/media/usb/asrplus"})

    def publish(self, data=None, name=None):
        (self.folder / (name or self.name)).write_bytes(data or self.blob)

    def lose_local_copies(self):
        for path in self.manager.archives():
            path.unlink()

    def damage_settings(self):
        (self.root / "etc/asterisk/rpt.conf").write_bytes(b"damaged")
        (self.root / "etc/asterisk/custom/link.conf").unlink()


class Folder(OffNodeCase):
    def test_off_unless_destination_enabled(self):
        with self.assertRaises(dest.DestinationError):
            self.off.list()
        self.use_folder(False)
        with self.assertRaises(dest.DestinationError):
            self.off.list()

    def test_lists_only_valid_names_newest_first_in_local_time(self):
        self.use_folder()
        self.publish()
        older = "20251231T100000000000Z-aaaa1111.asrplus"
        self.publish(b"x" * 10, older)
        for junk in ("notes.txt", "20260101T100000000000Z-zz.asrplus", ".part-abc", "..evil"):
            (self.folder / junk).write_bytes(b"x")
        (self.folder / "20260105T100000000000Z-bbbb2222.asrplus").symlink_to("/etc/passwd")
        (self.folder / "20260106T100000000000Z-cccc3333.asrplus").mkdir()
        (self.folder / "20260107T100000000000Z-dddd4444.asrplus").write_bytes(b"")
        listed = self.off.list()
        self.assertEqual([c["name"] for c in listed], [self.name, older])
        self.assertEqual(listed[0]["label"], "2026-01-01 03:00 MST")
        public = self.off.public_list()["copies"][0]
        self.assertEqual(set(public), {"id", "label", "sizeKb"})

    def test_restore_after_losing_local_copies_with_safety_copy_and_staging_cleared(self):
        self.use_folder()
        self.publish()
        self.lose_local_copies()
        self.manager.configure(False)       # local backups off: off-node restore still works
        self.damage_settings()
        result = self.off.restore(self.manager, self.name[:21])
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), RPT)
        self.assertEqual((self.root / "etc/asterisk/custom/link.conf").read_bytes(), b"test=1")
        safety = [p for p in self.state.iterdir() if p.name.startswith("prerestore-")]
        self.assertEqual(len(safety), 1)
        self.assertNotIn(b"damaged", safety[0].read_bytes())      # encrypted
        self.assertEqual(list((self.state / offnode.STAGING).iterdir()), [])
        self.assertEqual(json.loads(self.status.read_text())["restore"]["result"], "ok")

    def test_check_changes_nothing_and_clears_staging(self):
        self.use_folder()
        self.publish()
        self.damage_settings()
        self.assertTrue(self.off.check(self.manager, self.name[:21])["ok"])
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"damaged")
        self.assertEqual(list((self.state / offnode.STAGING).iterdir()), [])

    def test_lost_key_is_stated_plainly_and_nothing_changes(self):
        self.use_folder()
        self.publish()
        self.damage_settings()
        (self.state / "encryption.key").unlink()
        with self.assertRaises(offnode.OffNodeError) as caught:
            self.off.restore(self.manager, self.name[:21])
        self.assertIn("cannot be read", str(caught.exception))
        self.assertIn("key", str(caught.exception))
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"damaged")
        self.assertFalse(any(p.name.startswith("prerestore-") for p in self.state.iterdir()))
        self.assertFalse((self.state / "encryption.key").exists())   # never regenerated silently
        self.assertEqual(list((self.state / offnode.STAGING).iterdir()), [])

    def test_wrong_key_tampered_or_other_node_copy_refused(self):
        self.use_folder()
        self.damage_settings()
        bad = self.blob[:-1] + bytes([self.blob[-1] ^ 1])
        self.publish(bad)
        with self.assertRaises(offnode.OffNodeError) as caught:
            self.off.restore(self.manager, self.name[:21])
        self.assertIn("could not be opened", str(caught.exception))
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"damaged")
        # Same key, but a different machine identity: refused.
        self.publish()
        (self.root / "etc/machine-id").write_bytes(b"b" * 32)
        with self.assertRaises(offnode.OffNodeError):
            self.off.restore(self.manager, self.name[:21])
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"damaged")

    def test_failed_restore_rolls_back(self):
        self.use_folder()
        self.publish()
        self.damage_settings()
        real, calls = offnode.restoring._write, []

        def flaky(*args):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("disk")
            return real(*args)
        with mock.patch.object(offnode.restoring, "_write", flaky):
            result = self.off.restore(self.manager, self.name[:21])
        self.assertFalse(result["ok"])
        self.assertEqual(json.loads(self.status.read_text())["restore"]["result"], "rolledback")
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), b"damaged")

    def test_ids_and_names_are_validated_never_used_as_paths(self):
        self.use_folder()
        self.publish()
        for bad in ("../../etc/passwd", "20260101T100000000000/../x", "", None, 5, "20250101T000000000000"):
            with self.subTest(bad=bad):
                with self.assertRaises(offnode.OffNodeError):
                    self.off.select(bad)
        with self.assertRaises(offnode.OffNodeError):
            self.off.fetch("../" + self.name)

    def test_oversize_copy_refused(self):
        self.use_folder()
        self.publish(b"x" * (backup.MAX_ARCHIVE + 1))
        self.assertEqual(self.off.list(), [])

    def test_symlinked_folder_and_missing_folder_refused(self):
        self.use_folder()
        for child in self.folder.iterdir():
            child.unlink()
        self.folder.rmdir()
        (self.root / "media/usb/asrplus/node-a").symlink_to(self.root / "etc")
        with self.assertRaises(offnode.OffNodeError):
            self.off.list()
        (self.root / "media/usb/asrplus/node-a").unlink()
        with self.assertRaises(offnode.OffNodeError):
            self.off.list()

    def test_removable_drive_unmounted_is_plain_error(self):
        self.place.save({"enabled": True, "type": "folder", "path": "/media/usb/asrplus", "removable": True})
        with self.assertRaises(offnode.OffNodeError) as caught:
            self.off.list()
        self.assertIn("not plugged in", str(caught.exception))


class S3(OffNodeCase):
    def setUp(self):
        super().setUp()
        self.place.save({"enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
                         "bucket": "bkt", "prefix": "asrplus", "accessKey": ACCESS, "secretKey": SECRET})
        FakeS3.objects = {f"asrplus/node-a/{self.name}": self.blob,
                          "asrplus/node-a/20251231T100000000000Z-aaaa1111.asrplus": b"old",
                          "asrplus/node-a/sub/20260101T100000000000Z-eeee5555.asrplus": b"nested",
                          "asrplus/node-b/20260102T100000000000Z-ffff6666.asrplus": b"other"}

    def test_list_follows_pages_ignores_other_nodes_and_signs_without_leaking(self):
        names = [c["name"] for c in self.off.list()]
        self.assertEqual(names, [self.name, "20251231T100000000000Z-aaaa1111.asrplus"])
        lists = [c for c in FakeS3.calls if "list-type=2" in c["path"]]
        self.assertEqual(len(lists), 2)
        self.assertIn("continuation-token=tok1", lists[1]["path"])
        for call in FakeS3.calls:
            self.assertNotIn(SECRET, json.dumps(call))
            self.assertTrue(call["headers"]["authorization"].startswith("AWS4-HMAC-SHA256 Credential=" + ACCESS))

    def test_restore_from_s3(self):
        self.damage_settings()
        result = self.off.restore(self.manager, self.name[:21])
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), RPT)

    def test_service_errors_are_plain_and_secret_free(self):
        for status, text in ((403, "refused the key"), (404, "could not find")):
            FakeS3.status = status
            with self.assertRaises(offnode.OffNodeError) as caught:
                self.off.list()
            self.assertIn(text, str(caught.exception))
            self.assertNotIn("secret detail", str(caught.exception))

    def test_oversize_object_refused(self):
        FakeS3.objects[f"asrplus/node-a/{self.name}"] = b"x" * (backup.MAX_ARCHIVE + 5)
        with self.assertRaises(offnode.OffNodeError):
            self.off.fetch(self.name)


class Sftp(OffNodeCase):
    def setUp(self):
        super().setUp()
        self.place.ensure_key = lambda: None
        self.place.save({"enabled": True, "type": "sftp", "host": "backup.example.org", "port": 22,
                         "user": "bk", "directory": "backups"})
        (self.state / (dest.KEY_NAME + ".pub")).write_text("ssh-ed25519 " + "A" * 60 + " asrplus-backup@node-a\n")
        (self.state / dest.KEY_NAME).write_text("fixture-private\n")
        self.commands = []
        blob = self.blob

        def fake(command, input=None, **kwargs):
            self.commands.append((command, input.decode()))
            batch = input.decode()
            if batch.startswith("ls"):
                out = (f"-rw-------    1 0  0  {len(blob)} Jan  1 10:00 {self.name}\n"
                       f"-rw-------    1 0  0  5 Jan  1 10:00 notes.txt\n"
                       f"drwx------    2 0  0  4096 Jan  1 10:00 20260109T100000000000Z-aaaa9999.asrplus\n")
                return subprocess.CompletedProcess(command, 0, out.encode(), b"")
            local = re.search(r'get ".*?" "(.*?)"', batch).group(1)
            Path(local).write_bytes(blob)
            return subprocess.CompletedProcess(command, 0, b"", b"")
        self.runner.side_effect = fake

    def test_list_and_restore_pinned_host_key_no_secrets_on_command_line(self):
        self.assertEqual([c["name"] for c in self.off.list()], [self.name])
        self.damage_settings()
        self.assertTrue(self.off.restore(self.manager, self.name[:21])["ok"])
        for command, _ in self.commands:
            self.assertIn("StrictHostKeyChecking=yes", command)
            self.assertIn("BatchMode=yes", command)
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), RPT)

    def test_unknown_host_and_refused_key_are_plain_errors(self):
        for stderr, text in ((b"Host key verification failed.", "identity"), (b"Permission denied (publickey)", "refused")):
            self.runner.side_effect = None
            self.runner.return_value = subprocess.CompletedProcess([], 255, b"", stderr)
            with self.assertRaises(offnode.OffNodeError) as caught:
                self.off.list()
            self.assertIn(text, str(caught.exception))


class WebHelper(OffNodeCase):
    def setUp(self):
        super().setUp()
        loader = importlib.machinery.SourceFileLoader("backup_cli_offnode", str(BASE / "setup/asrplus-backups"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.cli = importlib.util.module_from_spec(spec)
        loader.exec_module(self.cli)
        (self.root / capacity.NETWORK).parent.mkdir(parents=True, exist_ok=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True}]}))
        (self.root / capacity.ROLE).parent.mkdir(parents=True, exist_ok=True)
        (self.root / capacity.ROLE).write_text("member\n")
        self.env = network.Env(self.root)
        self.helper_state = self.root / "var/lib/asrplus-settings-backup"
        self.helper_state.parent.mkdir(parents=True)
        self.state.rename(self.helper_state)
        self.helper_status = self.root / "var/lib/asrplus-settings-backup-status"
        self.helper_status.mkdir(parents=True)
        self.helper_status.chmod(0o755)
        (self.helper_status / "status.json").write_text(self.status.read_text())

    def call(self, **request):
        with mock.patch.object(dest.backup, "node_timezone", return_value=ZoneInfo("UTC")), \
                mock.patch.object(backup, "load_asr_crypto", return_value=crypto):
            return self.cli.web(self.env, json.dumps(request))

    def test_member_node_lists_checks_restores_without_secrets(self):
        self.assertFalse(self.call(action="offnodeList")["ok"])      # off by default
        self.assertTrue(self.call(action="destinationSave", destination={
            "enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
            "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET})["ok"])
        self.assertTrue(self.call(action="destinationSave", destination={
            "enabled": True, "type": "folder", "path": "/media/usb/asrplus"})["ok"])
        self.publish()
        listed = self.call(action="offnodeList")
        self.assertTrue(listed["ok"], listed)
        copy = listed["copies"][0]
        self.assertEqual(set(copy), {"id", "label", "sizeKb"})
        self.assertTrue(self.call(action="offnodeCheck", backup=copy["id"])["ok"])
        self.damage_settings()
        done = self.call(action="offnodeRestore", backup=copy["id"])
        self.assertTrue(done["ok"] and done["restored"], done)
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), RPT)
        self.assertNotIn(SECRET, json.dumps([listed, done]))

    def test_bad_requests_and_failures_are_plain(self):
        self.call(action="destinationSave", destination={"enabled": True, "type": "folder", "path": "/media/usb/asrplus"})
        self.publish()
        for request in [{"action": "offnodeRestore"}, {"action": "offnodeRestore", "backup": "../x"},
                        {"action": "offnodeRestore", "backup": self.name[:21], "node": "hub-a"},
                        {"action": "offnodeList", "backup": "x"}, {"action": "offnodeDrop"}]:
            with self.subTest(request=request):
                self.assertFalse(self.call(**request)["ok"])
        (self.helper_state / "encryption.key").unlink()
        result = self.call(action="offnodeRestore", backup=self.name[:21])
        self.assertFalse(result["ok"])
        self.assertIn("key", result["error"])
        self.assertEqual((self.root / "etc/asterisk/rpt.conf").read_bytes(), RPT)


if __name__ == "__main__":
    unittest.main()
