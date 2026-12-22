"""Offline tests for optional off-node copies of settings backups.

Synthetic files and fake transports only: no network, no real SFTP server,
no installed node paths.
"""
import datetime as dt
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
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
import asrplus_backup_destination as dest
import asrplus_capacity as capacity
import asrplus_capacity_network as network

SECRET = "SuperSecretFixtureValue1234567890abcd"
ACCESS = "AKIAFIXTURE0001"
NAME1 = "20260101T100000000000Z-0123abcd.asrplus"
NAME2 = "20260102T100000000000Z-4567cdef.asrplus"


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def read(self, _limit):
        return b"<Error>details that must not be shown</Error>"


class FakeConnection:
    calls = []
    status = 200

    def __init__(self, host, timeout, context):
        self.host = host

    def request(self, method, path, body=None, headers=None):
        FakeConnection.calls.append({"host": self.host, "method": method, "path": path,
                                     "body": body, "headers": dict(headers)})

    def getresponse(self):
        return FakeResponse(FakeConnection.status)

    def close(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "var/lib/asrplus-settings-backup"
        self.status_dir = self.root / "var/lib/asrplus-settings-backup-status"
        self.state.parent.mkdir(parents=True)
        FakeConnection.calls, FakeConnection.status = [], 200
        self.runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, b"", b""))
        self.place = dest.Destination(self.state, self.status_dir, zone=ZoneInfo("UTC"), runner=self.runner,
                                      connection=FakeConnection, root=self.root)
        self.place.setup()
        patcher = mock.patch.object(dest, "host_label", return_value="node-a")
        patcher.start()
        self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(dest.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def archive(self, name, data=b"ENCRYPTED-FIXTURE"):
        path = self.state / name
        path.write_bytes(data)
        path.chmod(0o600)
        return path

    def files_text(self):
        # Everything except the one root-only credential file itself.
        out = []
        for folder in (self.state, self.status_dir):
            for path in folder.rglob("*"):
                if path.is_file() and path != self.state / dest.CONFIG_NAME:
                    out.append(path.read_bytes().decode("utf-8", "replace"))
        return "\n".join(out)

    def status(self):
        return json.loads((self.status_dir / dest.STATUS_NAME).read_text())


class Validation(Base):
    def test_off_by_default_and_hidden_secret_fields(self):
        view = self.place.view()
        self.assertEqual(view["destination"], {"enabled": False})
        self.assertEqual(view["uploadStatus"]["state"], "off")
        self.assertEqual(self.place.upload()["state"], "off")

    def test_rejects_unsafe_settings(self):
        bad = [
            {"enabled": True, "type": "folder", "path": "/etc/cron.d"},
            {"enabled": True, "type": "folder", "path": "/media/../etc"},
            {"enabled": True, "type": "folder", "path": "/media"},
            {"enabled": True, "type": "folder", "path": "relative/path"},
            {"enabled": True, "type": "sftp", "host": "-oProxyCommand=x", "port": 22, "user": "bk", "directory": "b"},
            {"enabled": True, "type": "sftp", "host": "h.example", "port": 22, "user": "bk", "directory": 'a"\nrm x'},
            {"enabled": True, "type": "sftp", "host": "h.example", "port": "22", "user": "bk", "directory": "b"},
            {"enabled": True, "type": "s3", "endpoint": "http://s3.example.com", "region": "us-east-1",
             "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET},
            {"enabled": True, "type": "s3", "endpoint": "https://user:pw@s3.example.com", "region": "us-east-1",
             "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET},
            {"enabled": True, "type": "s3", "endpoint": "https://s3.example.com/evil", "region": "us-east-1",
             "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET},
            {"enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
             "bucket": "bkt", "accessKey": ACCESS, "secretKey": ""},
            {"enabled": "yes", "type": "folder", "path": "/media/usb"},
            {"enabled": True, "type": "ftp"},
        ]
        for request in bad:
            with self.subTest(request=request):
                with self.assertRaises(dest.DestinationError):
                    dest.validate(request)

    def test_secrets_saved_root_only_never_returned_and_kept_when_blank(self):
        request = {"enabled": True, "type": "s3", "endpoint": "https://s3.us-west-004.example.com",
                   "region": "us-west-004", "bucket": "net-backups", "prefix": "",
                   "accessKey": ACCESS, "secretKey": SECRET}
        result = self.place.save(request)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(ACCESS, json.dumps(result))
        self.assertTrue(result["destination"]["secretSaved"])
        self.assertEqual(result["destination"]["accessKeyHint"], "…0001")
        config = self.state / dest.CONFIG_NAME
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        # Blank secret fields keep the saved ones for the same storage type.
        self.place.save(request | {"accessKey": "", "secretKey": "", "bucket": "other-bucket"})
        stored = json.loads(config.read_text())
        self.assertEqual((stored["accessKey"], stored["secretKey"], stored["bucket"], stored["prefix"]),
                         (ACCESS, SECRET, "other-bucket", "asrplus"))
        self.assertNotIn(SECRET, self.files_text())
        # Turning off keeps the settings for later but stops copies.
        self.assertFalse(self.place.save({"enabled": False})["destination"]["enabled"])
        self.assertEqual(json.loads(config.read_text())["secretKey"], SECRET)
        self.assertEqual(self.place.upload()["state"], "off")

    def test_secret_not_reused_across_types(self):
        self.place.save({"enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
                         "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET})
        (self.root / "media/usb").mkdir(parents=True)
        self.place.save({"enabled": True, "type": "folder", "path": "/media/usb"})
        self.assertNotIn(SECRET, (self.state / dest.CONFIG_NAME).read_text())

    def test_sigv4_matches_published_example(self):
        headers = dest.sigv4_headers(
            "GET", "examplebucket.s3.amazonaws.com", "/test.txt", "us-east-1", "AKIAIOSFODNN7EXAMPLE",
            "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc), {"Range": "bytes=0-9"})
        self.assertTrue(headers["authorization"].endswith(
            "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"))


class Folder(Base):
    def setUp(self):
        super().setUp()
        self.target = self.root / "media/usb/asrplus"
        self.target.mkdir(parents=True)
        self.place.save({"enabled": True, "type": "folder", "path": "/media/usb/asrplus"})

    def test_copies_newest_once_and_then_the_next(self):
        self.assertEqual(self.place.upload()["state"], "waiting")
        self.archive(NAME1, b"one")
        self.assertEqual(self.place.upload()["state"], "uploaded")
        copied = self.target / "node-a" / NAME1
        self.assertEqual(copied.read_bytes(), b"one")
        self.assertEqual(copied.stat().st_mode & 0o777, 0o600)
        copied.write_bytes(b"changed")
        status = self.place.upload()
        self.assertEqual(status["state"], "uploaded")
        self.assertTrue(status["lastUploadLocal"].endswith("UTC"))
        self.assertEqual(copied.read_bytes(), b"changed")  # not re-sent
        self.archive(NAME2, b"two")
        self.assertEqual(self.place.upload()["state"], "uploaded")
        self.assertEqual((self.target / "node-a" / NAME2).read_bytes(), b"two")
        self.assertEqual(sorted(p.name for p in (self.target / "node-a").iterdir()), [NAME1, NAME2])

    def test_failure_never_touches_local_backup_and_retries_are_bounded(self):
        self.archive(NAME1, b"one")
        self.place.save({"enabled": True, "type": "folder", "path": "/media/usb/asrplus", "removable": True})
        send = mock.patch.object(self.place, "send", wraps=self.place.send)
        with send as spy:
            for _ in range(dest.MAX_ATTEMPTS + 3):
                self.assertEqual(self.place.upload()["state"], "failed")
        self.assertEqual(spy.call_count, dest.MAX_ATTEMPTS * dest.TRIES_PER_RUN)
        self.assertEqual(self.status()["message"], "The backup drive is not plugged in or not mounted.")
        self.assertEqual((self.state / NAME1).read_bytes(), b"one")
        self.assertFalse((self.target / "node-a").exists())
        # A new local copy gets a fresh set of attempts.
        self.archive(NAME2)
        with mock.patch.object(os.path, "ismount", return_value=True):
            self.assertEqual(self.place.upload()["state"], "uploaded")

    def test_symlinked_folder_is_refused(self):
        outside = self.root / "etc"
        outside.mkdir()
        (self.root / "media/link").symlink_to(outside)
        self.place.save({"enabled": True, "type": "folder", "path": "/media/link"})
        self.archive(NAME1)
        self.assertEqual(self.place.upload()["state"], "failed")
        self.assertEqual(list(outside.iterdir()), [])

    def test_destination_test_leaves_no_file(self):
        result = self.place.test()
        self.assertIn("Test passed", result["message"])
        self.assertEqual(list((self.target / "node-a").iterdir()), [])


class S3(Base):
    def setUp(self):
        super().setUp()
        self.place.save({"enabled": True, "type": "s3", "endpoint": "https://s3.us-west-004.example.com",
                         "region": "us-west-004", "bucket": "net-backups", "prefix": "asrplus",
                         "accessKey": ACCESS, "secretKey": SECRET})

    def test_signed_put_without_secret_in_request_or_status(self):
        self.archive(NAME1, b"payload")
        self.assertEqual(self.place.upload()["state"], "uploaded")
        [call] = FakeConnection.calls
        self.assertEqual((call["host"], call["method"], call["path"], call["body"]),
                         ("s3.us-west-004.example.com", "PUT", f"/net-backups/asrplus/node-a/{NAME1}", b"payload"))
        self.assertIn(f"Credential={ACCESS}/", call["headers"]["authorization"])
        self.assertNotIn(SECRET, json.dumps(call, default=repr))
        self.assertNotIn(SECRET, self.files_text())
        self.assertNotIn(ACCESS, (self.status_dir / dest.STATUS_NAME).read_text())

    def test_refused_keys_report_plainly_without_service_body(self):
        FakeConnection.status = 403
        self.archive(NAME1)
        status = self.place.upload()
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["message"], "The storage service refused the key ID or secret key.")
        self.assertNotIn("details that must not be shown", json.dumps(self.status()))

    def test_destination_test_puts_then_deletes(self):
        self.place.test()
        self.assertEqual([c["method"] for c in FakeConnection.calls], ["PUT", "DELETE"])
        self.assertTrue(FakeConnection.calls[0]["path"].startswith("/net-backups/asrplus/node-a/.asrplus-test-"))


class Sftp(Base):
    def setUp(self):
        super().setUp()

        def keygen(command, **kwargs):
            if "ed25519" in command:
                key = Path(command[command.index("-f") + 1])
                key.write_text("PRIVATE-FIXTURE")
                key.chmod(0o600)
                key.with_name(key.name + ".pub").write_text("ssh-ed25519 " + "A" * 68 + " asrplus-backup@node-a\n")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        self.runner.side_effect = keygen
        with mock.patch.object(dest.shutil, "which", side_effect=lambda tool: "/usr/bin/" + tool):
            self.view = self.place.save({"enabled": True, "type": "sftp", "host": "Backup.Example.org", "port": 2222,
                                         "user": "asrbackup", "directory": "backups/asrplus"})

    def run_upload(self, test=False):
        with mock.patch.object(dest.shutil, "which", side_effect=lambda tool: "/usr/bin/" + tool):
            return self.place.test() if test else self.place.upload()

    def test_key_made_on_save_and_only_public_key_shown(self):
        self.assertTrue(self.view["destination"]["publicKey"].startswith("ssh-ed25519 "))
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(self.view))
        self.assertEqual((self.state / dest.KEY_NAME).stat().st_mode & 0o777, 0o600)

    def test_scheduled_copy_requires_pinned_server_and_test_pins_it(self):
        self.archive(NAME1)
        self.assertEqual(self.run_upload()["state"], "uploaded")
        command = self.runner.call_args.args[0]
        batch = self.runner.call_args.kwargs["input"].decode()
        self.assertIn("StrictHostKeyChecking=yes", command)
        self.assertIn("BatchMode=yes", command)
        self.assertEqual(command[-3:], ["-P", "2222", "asrbackup@backup.example.org"])
        self.assertIn(f'rename "backups/asrplus/node-a/.part-{NAME1}" "backups/asrplus/node-a/{NAME1}"', batch)
        self.run_upload(test=True)
        self.assertIn("StrictHostKeyChecking=accept-new", self.runner.call_args.args[0])
        self.assertIn("rm ", self.runner.call_args.kwargs["input"].decode())

    def test_refused_key_message(self):
        self.archive(NAME1)
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess([], 255, b"", b"user@host: Permission denied (publickey).")
        status = self.run_upload()
        self.assertEqual(status["state"], "failed")
        self.assertIn("refused this node's key", status["message"])


def web_fixture(case, name):
    """Load the backups web helper and a two-node network under case.root (shared by tests)."""
    root = case.root
    loader = importlib.machinery.SourceFileLoader(name, str(BASE / "setup/asrplus-backups"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    case.cli = importlib.util.module_from_spec(spec)
    loader.exec_module(case.cli)
    (root / capacity.NETWORK).parent.mkdir(parents=True, exist_ok=True)
    (root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
        {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
        {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"}]}))
    (root / capacity.ROLE).parent.mkdir(parents=True, exist_ok=True)
    (root / capacity.ROLE).write_text("member\n")


class WebHelper(Base):
    def setUp(self):
        super().setUp()
        web_fixture(self, "backup_cli_dest")
        self.env = network.Env(self.root)
        (self.root / "media/usb").mkdir(parents=True)

    def call(self, **request):
        with mock.patch.object(dest.backup, "node_timezone", return_value=ZoneInfo("UTC")):
            return self.cli.web(self.env, json.dumps(request))

    def test_member_node_can_set_its_own_destination_without_secret_echo(self):
        self.assertEqual(self.call(action="destination")["destination"], {"enabled": False})
        result = self.call(action="destinationSave", destination={
            "enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
            "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET})
        self.assertTrue(result["ok"], result)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertTrue(self.call(action="destinationSave", destination={"enabled": True, "type": "folder",
                                                                          "path": "/media/usb"})["ok"])
        self.assertTrue(self.call(action="destinationTest")["ok"])

    def test_bad_requests_are_refused(self):
        for request in [{"action": "destinationSave"},
                        {"action": "destinationSave", "destination": {"enabled": True, "type": "folder", "path": "/etc"}},
                        {"action": "destinationTest", "node": "hub-a"},
                        {"action": "destinationDrop"}]:
            with self.subTest(request=request):
                self.assertFalse(self.call(**request)["ok"])
        self.assertFalse(self.call(action="destinationTest")["ok"])  # off: nothing to test

    def test_master_overview_shows_upload_light_per_node(self):
        (self.root / capacity.ROLE).write_text("controller\n")
        live = self.root / "run/allscan-reimagined/asrplus-status.json"
        live.parent.mkdir(parents=True)
        live.write_text(json.dumps({"hubs": [{"id": "hub-b", "settingsBackup": {"upload": {
            "state": "uploaded", "type": "sftp", "lastUploadLocal": "2026-01-02 03:00 UTC",
            "host": "must-not-pass"}}}]}))
        rows = self.call(action="overview")["nodes"]
        self.assertEqual(rows[0]["upload"]["state"], "off")
        self.assertEqual((rows[1]["upload"]["state"], rows[1]["upload"]["lastUploadLocal"]),
                         ("uploaded", "2026-01-02 03:00 UTC"))
        self.assertNotIn("host", rows[1]["upload"])


class Projection(unittest.TestCase):
    def test_projection_is_bounded(self):
        value = dest.project_status({"state": "uploaded", "type": "s3", "secretKey": SECRET,
                                     "lastUploadUtc": "x" * 50, "checkedLocal": "<script>"})
        self.assertEqual(set(value), {"state", "type", "message", "checkedUtc", "lastUploadUtc",
                                      "checkedLocal", "lastUploadLocal", "zone"})
        self.assertEqual((value["lastUploadUtc"], value["checkedLocal"]), ("", ""))
        self.assertEqual(dest.project_status({"state": "weird"})["state"], "off")


if __name__ == "__main__":
    unittest.main()
