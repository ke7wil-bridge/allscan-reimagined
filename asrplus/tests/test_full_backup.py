"""Offline tests for optional full (restic) backups.

Fake restic, rclone and ssh-keygen programs and synthetic files only: no
network, no real destination, no installed node paths.
"""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
import asrplus_backup_alerts as balerts
import asrplus_capacity as capacity
import asrplus_capacity_network as network
import asrplus_full_backup as full

SECRET = "SuperSecretFixtureValue1234567890abcd"
ACCESS = "AKIAFIXTURE0001"
UTC = ZoneInfo("UTC")
FAKE_RESTIC = """#!/usr/bin/python3
import json, os, sys
from pathlib import Path
here = Path(__file__).resolve().parent
control = json.loads((here / "control.json").read_text()) if (here / "control.json").exists() else {}
with (here / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ)}) + "\\n")
args = sys.argv[1:]
verb = next(a for a in args if a in ("cat", "init", "backup", "forget"))
repo = here / "repo.ok"
if verb == "cat":
    if repo.exists():
        sys.exit(0)
    sys.stderr.write("Fatal: unable to open config file: Is there a repository at the following location?\\n")
    sys.exit(10)
if verb == "init":
    if control.get("init_rc"):
        sys.stderr.write(control.get("stderr", ""))
        sys.exit(control["init_rc"])
    repo.write_text("ok")
    sys.exit(0)
rc = control.get(verb + "_rc", 0)
if rc:
    sys.stderr.write(control.get("stderr", ""))
sys.exit(rc)
"""
FAKE_KEYGEN = """#!/usr/bin/python3
import sys
args = sys.argv[1:]
path = args[args.index("-f") + 1]
open(path, "w").write("PRIVATE-KEY-FIXTURE\\n")
open(path + ".pub", "w").write("ssh-ed25519 " + "A" * 68 + " asrplus-full@node-a\\n")
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "var/lib/asrplus-settings-backup"
        self.status_dir = self.root / "var/lib/asrplus-settings-backup-status"
        self.state.parent.mkdir(parents=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.now = dt.datetime(2026, 1, 2, 5, 0, tzinfo=dt.timezone.utc)
        self.make_tool("restic", FAKE_RESTIC)
        self.make_tool("ssh-keygen", FAKE_KEYGEN)
        patcher = mock.patch.object(full.dest, "host_label", return_value="node-a")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job = self.make_job()
        self.job.setup()

    def make_job(self, runner=subprocess.run):
        return full.FullBackup(self.state, self.status_dir, zone=UTC, runner=runner, root=self.root,
                               bin_dirs=(str(self.bin),), source=str(self.root / "source"),
                               clock=lambda: self.now)

    def make_tool(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def control(self, **values):
        (self.bin / "control.json").write_text(json.dumps(values))

    def calls(self):
        log = self.bin / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def verbs(self):
        return [next(a for a in call["argv"] if a in ("cat", "init", "backup", "forget")) for call in self.calls()]

    def status(self):
        return json.loads((self.status_dir / "full.json").read_text())

    def enable(self, **extra):
        request = {"enabled": True, "type": "folder", "path": "/media/usb/full", "hour": 4} | extra
        (self.root / "media/usb/full").mkdir(parents=True, exist_ok=True)
        return self.job.save(request)

    def tick_at(self, day, hour, minute=0):
        self.now = dt.datetime(2026, 1, day, hour, minute, tzinfo=dt.timezone.utc)
        return self.job.run()


class Validation(Base):
    def test_off_by_default_and_view_is_secret_free(self):
        view = self.job.view()
        self.assertEqual(view["full"]["enabled"], False)
        self.assertEqual(view["fullStatus"]["state"], "off")
        self.assertEqual(view["tools"], {"restic": True, "rclone": False})
        self.assertFalse((self.state / full.CONFIG_NAME).exists())

    def test_rejects_unsafe_settings(self):
        bad = [{"enabled": True, "type": "folder", "path": "/etc"},
               {"enabled": True, "type": "folder", "path": "/media/usb", "hour": 24},
               {"enabled": True, "type": "folder", "path": "/media/usb", "hour": True},
               {"enabled": True, "type": "folder", "path": "/media/usb", "keep": {"last": 0, "daily": 0, "weekly": 0}},
               {"enabled": True, "type": "folder", "path": "/media/usb", "keep": {"last": 99, "daily": 1, "weekly": 1}},
               {"enabled": True, "type": "folder", "path": "/media/usb", "keep": {"last": 1}},
               {"enabled": True, "type": "ftp"},
               {"enabled": True, "type": "rclone", "remote": "../x"},
               {"enabled": True, "type": "rclone", "remote": "ok", "path": "../../etc"},
               {"enabled": True, "type": "sftp", "host": "-oProxyCommand=x", "user": "u", "directory": "d"},
               {"enabled": True, "type": "s3", "endpoint": "http://plain.example.com", "region": "us-east-1",
                "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET},
               {"enabled": "yes"}, "nope"]
        for request in bad:
            with self.subTest(request=request), self.assertRaises(full.FullError):
                full.validate(request)
        self.assertEqual(full.validate({"enabled": False}), {"enabled": False})

    def test_defaults_and_rclone(self):
        value = full.validate({"enabled": True, "type": "rclone", "remote": "mydrive"})
        self.assertEqual((value["hour"], value["keep"], value["path"]),
                         (4, {"last": 3, "daily": 7, "weekly": 4}, "asrplus-full"))

    def test_secrets_root_only_never_returned_and_kept_when_blank(self):
        s3 = {"enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
              "bucket": "bkt", "accessKey": ACCESS, "secretKey": SECRET}
        result = self.job.save(s3)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(ACCESS, json.dumps(result))
        self.assertTrue(result["full"]["secretSaved"])
        for name in (full.CONFIG_NAME, full.PASSWORD_NAME, full.STATE_NAME):
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600, name)
        self.job.save(dict(s3, accessKey="", secretKey=""))
        self.assertEqual(json.loads((self.state / full.CONFIG_NAME).read_text())["secretKey"], SECRET)
        for name in (full.STATUS_NAME,):
            self.assertNotIn(SECRET, (self.status_dir / name).read_text())
        self.job.save({"enabled": True, "type": "folder", "path": "/media/usb/x"})
        with self.assertRaises(full.FullError):   # secrets are not carried across destination types
            self.job.save(dict(s3, accessKey="", secretKey=""))

    def test_password_is_made_once_and_never_replaced(self):
        self.enable()
        first = (self.state / full.PASSWORD_NAME).read_text()
        self.assertGreaterEqual(len(first.strip()), 32)
        self.enable(hour=5)
        self.assertEqual((self.state / full.PASSWORD_NAME).read_text(), first)

    def test_turning_off_keeps_settings_and_reports_off(self):
        self.enable()
        result = self.job.save({"enabled": False})
        self.assertEqual(result["fullStatus"]["state"], "off")
        self.assertEqual(result["full"]["type"], "folder")
        self.assertEqual(self.tick_at(2, 6)["state"], "off")
        self.assertEqual(self.calls(), [])


class NotInstalled(Base):
    def test_missing_restic_is_reported_plainly_and_nothing_is_installed_or_run(self):
        (self.bin / "restic").unlink()
        runner = mock.Mock()
        self.job = self.make_job(runner)
        self.enable()
        result = self.tick_at(2, 6)
        self.assertEqual(result["state"], "notinstalled")
        self.assertIn("restic is not installed", result["message"])
        runner.assert_not_called()
        self.assertFalse(self.job.view()["tools"]["restic"])

    def test_missing_rclone_is_reported_when_the_destination_uses_it(self):
        self.job.save({"enabled": True, "type": "rclone", "remote": "mydrive", "hour": 0})
        result = self.tick_at(3, 6)
        self.assertEqual(result["state"], "notinstalled")
        self.assertIn("rclone is not installed", result["message"])
        self.assertEqual(self.calls(), [])

    def test_test_button_explains_missing_restic(self):
        (self.bin / "restic").unlink()
        self.enable()
        with self.assertRaisesRegex(full.FullError, "restic is not installed"):
            self.job.test()


class Schedule(Base):
    def test_waits_for_the_hour_and_does_not_start_a_backup_when_first_turned_on(self):
        self.now = dt.datetime(2026, 1, 2, 13, 0, tzinfo=dt.timezone.utc)   # after today's 04:00
        self.enable()
        self.assertEqual(self.tick_at(2, 13, 15)["state"], "waiting")
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.tick_at(3, 3)["state"], "waiting")   # before the hour tomorrow
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.tick_at(3, 4)["state"], "ok")
        self.assertEqual(self.verbs(), ["cat", "init", "backup", "forget"])

    def test_backs_up_once_per_local_day_and_again_the_next(self):
        self.now = dt.datetime(2026, 1, 2, 1, 0, tzinfo=dt.timezone.utc)
        self.enable()
        self.assertEqual(self.tick_at(2, 4)["state"], "ok")
        count = len(self.calls())
        self.assertEqual(self.tick_at(2, 4, 15)["state"], "ok")
        self.assertEqual(self.tick_at(2, 22)["state"], "ok")
        self.assertEqual(len(self.calls()), count)
        self.assertEqual(self.tick_at(3, 4)["state"], "ok")
        self.assertGreater(len(self.calls()), count)
        self.assertEqual(self.verbs().count("backup"), 2)

    def test_uses_the_node_local_hour(self):
        self.job.zone = ZoneInfo("America/Phoenix")   # UTC-7
        self.now = dt.datetime(2026, 1, 2, 5, 0, tzinfo=dt.timezone.utc)   # 22:00 the day before, local
        self.enable()
        self.assertEqual(self.tick_at(2, 10)["state"], "waiting")   # 03:00 local
        self.assertEqual(self.tick_at(2, 11)["state"], "ok")        # 04:00 local
        self.assertIn("MST", self.status()["zone"])

    def test_commands_retention_and_excludes_without_secrets(self):
        self.now = dt.datetime(2026, 1, 2, 1, 0, tzinfo=dt.timezone.utc)
        self.enable(keep={"last": 2, "daily": 5, "weekly": 0})
        self.tick_at(2, 4)
        backup = next(call["argv"] for call in self.calls() if "backup" in call["argv"])
        self.assertIn("--one-file-system", backup)
        self.assertEqual(backup[backup.index("-r") + 1], "/media/usb/full/node-a")
        self.assertIn(full.STATE_EXCLUDE, backup)
        self.assertEqual(backup[-1], str(self.root / "source"))
        forget = next(call["argv"] for call in self.calls() if "forget" in call["argv"])
        self.assertEqual(forget[forget.index("--keep-last") + 1], "2")
        self.assertEqual(forget[forget.index("--keep-daily") + 1], "5")
        self.assertNotIn("--keep-weekly", forget)
        self.assertIn("--prune", forget)
        status = self.status()
        self.assertEqual(status["state"], "ok")
        self.assertEqual(status["lastOkLocal"], "2026-01-02 04:00 UTC")


class Failures(Base):
    def setUp(self):
        super().setUp()
        self.now = dt.datetime(2026, 1, 2, 1, 0, tzinfo=dt.timezone.utc)
        self.enable()

    def test_failure_is_plain_secret_free_and_retries_are_bounded(self):
        self.control(backup_rc=1, stderr=f"Fatal: leaked {SECRET} {ACCESS} connection refused")
        first = self.tick_at(2, 4)
        self.assertEqual(first["state"], "failed")
        self.assertEqual(first["message"], "Could not reach the backup destination.")
        self.assertNotIn(SECRET, (self.status_dir / full.STATUS_NAME).read_text())
        self.assertNotIn(SECRET, (self.state / full.STATE_NAME).read_text())
        runs = self.verbs().count("backup")
        self.tick_at(2, 4, 10)    # too soon: waits
        self.assertEqual(self.verbs().count("backup"), runs)
        for minute in range(30, 600, 30):
            self.tick_at(2, 4 + minute // 60, minute % 60)
        self.assertEqual(self.verbs().count("backup"), full.MAX_ATTEMPTS)   # bounded per day
        self.assertEqual(self.tick_at(2, 23)["state"], "failed")
        self.control()
        self.assertEqual(self.tick_at(3, 4)["state"], "ok")   # a new day starts fresh
        self.assertNotIn("error", json.loads((self.state / full.STATE_NAME).read_text()))

    def test_failed_backup_never_touches_local_settings_backups(self):
        name = "20260101T100000000000Z-0123abcd.asrplus"
        local = self.state / name
        local.write_bytes(b"ENCRYPTED-FIXTURE")
        local.chmod(0o600)
        self.control(backup_rc=1, stderr="boom")
        self.assertEqual(self.tick_at(2, 4)["state"], "failed")
        self.assertEqual(local.read_bytes(), b"ENCRYPTED-FIXTURE")
        self.assertFalse((self.state / ".lock").exists())   # the settings backup lock is never taken

    def test_files_that_changed_still_count_as_a_saved_backup(self):
        self.control(backup_rc=3, stderr="warning: could not read file")
        result = self.tick_at(2, 4)
        self.assertEqual(result["state"], "ok")
        self.assertIn("Some files changed", result["message"])

    def test_failed_cleanup_does_not_fail_the_backup(self):
        self.control(forget_rc=1, stderr="prune failed")
        result = self.tick_at(2, 4)
        self.assertEqual(result["state"], "ok")
        self.assertIn("could not be cleaned up", result["message"])

    def test_wrong_password_and_timeouts_are_explained(self):
        (self.bin / "repo.ok").write_text("ok")
        self.control(backup_rc=1, stderr="Fatal: wrong password or no key found")
        self.assertIn("different password", self.tick_at(2, 4)["message"])
        runner = mock.Mock(side_effect=subprocess.TimeoutExpired("restic", 1))
        self.job = self.make_job(runner)
        self.control()
        self.assertIn("took too long", self.tick_at(3, 4)["message"])

    def test_unexpected_errors_never_raise(self):
        runner = mock.Mock(side_effect=OSError("disk gone"))
        self.job = self.make_job(runner)
        self.assertEqual(self.tick_at(2, 4)["state"], "failed")

    def test_concurrent_run_reports_running_and_does_not_start_another(self):
        guard = self.job.lock(wait=False)
        try:
            self.assertEqual(self.tick_at(2, 4)["state"], "running")
            self.assertEqual(self.calls(), [])
            with self.assertRaisesRegex(full.FullError, "running"):
                self.job.save({"enabled": False})
        finally:
            guard.close()


class Destinations(Base):
    def test_credentials_only_in_environment_never_command_line_or_status(self):
        self.job.save({"enabled": True, "type": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
                       "bucket": "bkt", "prefix": "full", "accessKey": ACCESS, "secretKey": SECRET, "hour": 0})
        self.assertEqual(self.tick_at(3, 1)["state"], "ok")
        password = (self.state / full.PASSWORD_NAME).read_text().strip()
        for call in self.calls():
            line = " ".join(call["argv"])
            self.assertNotIn(SECRET, line)
            self.assertNotIn(ACCESS, line)
            self.assertNotIn(password, line)
            self.assertEqual(call["env"]["AWS_SECRET_ACCESS_KEY"], SECRET)
            self.assertEqual(call["env"]["RESTIC_PASSWORD_FILE"], str(self.state / full.PASSWORD_NAME))
            self.assertNotIn("RESTIC_PASSWORD", call["env"])
            self.assertEqual(call["argv"][call["argv"].index("-r") + 1], "s3:https://s3.example.com/bkt/full/node-a")
        for path in self.status_dir.iterdir():
            self.assertNotIn(SECRET, path.read_text())
            self.assertNotIn(password, path.read_text())

    def test_environment_is_not_inherited(self):
        with mock.patch.dict(os.environ, {"SOME_OTHER_SECRET": "leak-me"}):
            self.job.save({"enabled": True, "type": "folder", "path": "/media/usb/full", "hour": 0})
            (self.root / "media/usb/full").mkdir(parents=True)
            self.tick_at(3, 1)
        self.assertTrue(self.calls())
        self.assertTrue(all("SOME_OTHER_SECRET" not in call["env"] for call in self.calls()))

    def test_sftp_uses_its_own_key_and_pins_identity_on_test_only(self):
        result = self.job.save({"enabled": True, "type": "sftp", "host": "Backup.Example.org", "port": 2222,
                                "user": "asr", "directory": "backups/full", "hour": 0})
        self.assertEqual(result["full"]["publicKey"].split()[0], "ssh-ed25519")
        self.assertNotIn("PRIVATE-KEY", json.dumps(result))
        self.job.test()
        self.tick_at(3, 1)
        tests, runs = self.calls()[:2], self.calls()[2:]
        option = lambda call: call["argv"][call["argv"].index("-o") + 1]
        self.assertIn("StrictHostKeyChecking=accept-new", option(tests[0]))
        self.assertIn("StrictHostKeyChecking=yes", option(runs[0]))
        self.assertIn(str(self.state / full.KEY_NAME), option(runs[0]))
        self.assertIn(str(self.state / full.KNOWN_NAME), option(runs[0]))
        self.assertIn("sftp:asr@backup.example.org:backups/full/node-a", runs[0]["argv"])

    def test_sftp_without_ssh_keygen_is_explained(self):
        (self.bin / "ssh-keygen").unlink()
        with self.assertRaisesRegex(full.FullError, "ssh-keygen"):
            self.job.save({"enabled": True, "type": "sftp", "host": "backup.example.org", "user": "asr",
                           "directory": "backups"})

    def test_rclone_remote_must_exist_in_the_root_only_config(self):
        self.make_tool("rclone", "#!/bin/sh\nexit 0\n")
        self.job.save({"enabled": True, "type": "rclone", "remote": "mydrive", "path": "full", "hour": 0})
        self.assertIn("rclone remote was not found", self.tick_at(3, 1)["message"])
        conf = self.state / full.RCLONE_NAME
        conf.write_text("[mydrive]\ntype = drive\n")
        conf.chmod(0o600)
        self.now += dt.timedelta(hours=1)
        self.assertEqual(self.job.run()["state"], "ok")
        call = self.calls()[-1]
        self.assertEqual(call["env"]["RCLONE_CONFIG"], str(conf))
        self.assertEqual(call["argv"][call["argv"].index("-r") + 1], "rclone:mydrive:full/node-a")
        self.assertIn("rclone.program=" + str(self.bin / "rclone"), call["argv"])

    def test_world_readable_rclone_config_is_refused(self):
        self.make_tool("rclone", "#!/bin/sh\nexit 0\n")
        conf = self.state / full.RCLONE_NAME
        conf.write_text("[mydrive]\n")
        conf.chmod(0o644)
        self.job.save({"enabled": True, "type": "rclone", "remote": "mydrive", "hour": 0})
        self.assertEqual(self.tick_at(3, 1)["state"], "failed")
        self.assertEqual(self.calls(), [])

    def test_removable_drive_not_mounted_and_symlinks_are_refused(self):
        self.enable(removable=True)
        self.assertIn("not plugged in", self.tick_at(3, 5)["message"])
        self.assertEqual(self.calls(), [])
        (self.root / "media/link").symlink_to(self.root / "media/usb")
        self.job.save({"enabled": True, "type": "folder", "path": "/media/link/full", "hour": 0})
        self.assertIn("not a plain folder", self.tick_at(4, 5)["message"])
        self.assertEqual(self.calls(), [])

    def test_test_creates_the_repository_once_and_changes_nothing_else(self):
        self.enable()
        self.assertIn("new encrypted repository", self.job.test()["message"])
        self.assertNotIn("new encrypted", self.job.test()["message"])
        self.assertEqual(self.verbs(), ["cat", "init", "cat"])


class Web(Base):
    def setUp(self):
        super().setUp()
        loader = importlib.machinery.SourceFileLoader("backup_cli_full", str(BASE / "setup/asrplus-backups"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        self.cli = importlib.util.module_from_spec(spec)
        loader.exec_module(self.cli)
        (self.root / capacity.NETWORK).parent.mkdir(parents=True, exist_ok=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"}]}))
        (self.root / capacity.ROLE).parent.mkdir(parents=True, exist_ok=True)
        (self.root / capacity.ROLE).write_text("member\n")
        self.env = network.Env(self.root)
        (self.root / "media/usb").mkdir(parents=True)
        original = full.FullBackup

        def factory(*args, **kwargs):
            return original(*args, **kwargs | {"zone": UTC, "bin_dirs": (str(self.bin),), "clock": lambda: self.now})
        patcher = mock.patch.object(self.cli.full, "FullBackup", factory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, **request):
        return self.cli.web(self.env, json.dumps(request))

    def test_member_node_sets_its_own_full_backup_without_secret_echo(self):
        self.assertFalse(self.call(action="full")["full"]["enabled"])
        result = self.call(action="fullSave", full={"enabled": True, "type": "s3", "endpoint": "https://s3.example.com",
                                                    "region": "us-east-1", "bucket": "bkt", "accessKey": ACCESS,
                                                    "secretKey": SECRET})
        self.assertTrue(result["ok"], result)
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertTrue(self.call(action="fullSave", full={"enabled": True, "type": "folder", "path": "/media/usb"})["ok"])
        self.assertTrue(self.call(action="fullTest")["ok"])

    def test_bad_requests_are_refused(self):
        for request in [{"action": "fullSave"},
                        {"action": "fullSave", "full": {"enabled": True, "type": "folder", "path": "/etc"}},
                        {"action": "fullTest", "node": "hub-a"},
                        {"action": "fullSave", "full": {"enabled": True}, "extra": 1},
                        {"action": "fullDrop"}]:
            with self.subTest(request=request):
                self.assertFalse(self.call(**request)["ok"])
        self.assertFalse(self.call(action="fullTest")["ok"])   # off: nothing to test

    def test_master_overview_shows_a_light_per_node_without_extra_fields(self):
        (self.root / capacity.ROLE).write_text("controller\n")
        live = self.root / "run/allscan-reimagined/asrplus-status.json"
        live.parent.mkdir(parents=True)
        live.write_text(json.dumps({"hubs": [{"id": "hub-b", "settingsBackup": {"full": {
            "state": "ok", "enabled": True, "type": "sftp", "lastOkLocal": "2026-01-02 04:00 UTC",
            "host": "must-not-pass", "secretKey": SECRET}}}]}))
        rows = self.call(action="overview")["nodes"]
        self.assertEqual(rows[0]["full"]["state"], "off")
        self.assertEqual((rows[1]["full"]["state"], rows[1]["full"]["lastOkLocal"]), ("ok", "2026-01-02 04:00 UTC"))
        self.assertNotIn("host", rows[1]["full"])
        self.assertNotIn(SECRET, json.dumps(rows))


class Projection(unittest.TestCase):
    def test_projection_is_bounded(self):
        value = full.project_status({"state": "ok", "type": "s3", "secretKey": SECRET, "enabled": True,
                                     "lastOkUtc": "x" * 50, "checkedLocal": "<script>", "message": "m" * 500})
        self.assertEqual(set(value), {"state", "type", "enabled", "hour", "message", "checkedUtc", "lastOkUtc",
                                      "sinceUtc", "checkedLocal", "lastOkLocal", "zone"})
        self.assertEqual((value["lastOkUtc"], value["checkedLocal"], len(value["message"])), ("", "", 200))
        self.assertEqual(full.project_status({"state": "weird"})["state"], "off")
        self.assertNotIn(SECRET, json.dumps(value))


class Alerts(unittest.TestCase):
    NOW = 1767355200   # 2026-01-02 12:00 UTC

    def judge(self, **fields):
        base = {"state": "ok", "enabled": True, "hour": 4, "zone": "UTC", "checkedUtc": "2026-01-02T11:50:00+00:00",
                "checkedLocal": "2026-01-02 11:50 UTC", "lastOkUtc": "2026-01-02T04:30:00+00:00",
                "lastOkLocal": "2026-01-02 04:30 UTC", "sinceUtc": "2025-12-01T00:00:00+00:00"}
        return balerts._judge_full(base | fields, "Hub B (1998)", self.NOW)

    def test_quiet_when_off_healthy_or_running(self):
        self.assertIsNone(self.judge())
        self.assertIsNone(self.judge(state="off", enabled=False))
        self.assertIsNone(self.judge(state="running"))
        self.assertIsNone(self.judge(state="waiting"))

    def test_plain_english_alerts(self):
        self.assertIn("full backup failed", self.judge(state="failed"))
        self.assertIn("restic is not installed", self.judge(state="notinstalled"))
        self.assertIn("has not checked in", self.judge(checkedUtc="2026-01-02T08:00:00+00:00"))
        late = self.judge(lastOkUtc="2025-12-30T04:30:00+00:00", lastOkLocal="2025-12-30 04:30 UTC")
        self.assertIn("no full backup was saved at its 04:00 node local time UTC for two days", late)
        self.assertIn("Last full backup: 2025-12-30 04:30 UTC", late)

    def test_newly_enabled_is_not_late(self):
        self.assertIsNone(self.judge(lastOkUtc="", lastOkLocal="", sinceUtc="2026-01-01T10:00:00+00:00"))
        self.assertIn("No full backup has been saved yet",
                      self.judge(lastOkUtc="", lastOkLocal="", sinceUtc="2025-12-20T10:00:00+00:00"))


if __name__ == "__main__":
    unittest.main()
