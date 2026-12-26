"""Offline tests for network-share (SMB/NFS) and rclone off-node copies (#327).

Fake mount/umount/rclone programs only: nothing is mounted and no network is used.
"""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "common"))
sys.path.insert(0, str(BASE / "tests"))
import asrplus_backup_destination as dest
import asrplus_backup_offnode_restore as offnode
import asrplus_backup_share as share
from test_backup_destination import Base, NAME1, NAME2
import asrplus_full_backup as full
import test_full_backup as fulltests

PASSWORD = "Sh4reP@ss-fixture-9876"
SMB = {"enabled": True, "type": "smb", "host": "nas.local", "share": "backups", "user": "bk",
       "password": PASSWORD, "path": "asrplus"}
NFS = {"enabled": True, "type": "nfs", "host": "192.168.1.20", "export": "/volume1/backups", "path": ""}


class Share(Base):
    def setUp(self):
        super().setUp()
        self.calls, self.creds = [], []
        self.fail = None

        self.store = self.root / "fake-share-contents"
        self.store.mkdir()

        def move(src, dst):
            for item in list(src.iterdir()):
                item.rename(dst / item.name)

        def run(command, **kw):
            self.calls.append(command)
            if command[0].endswith("/umount"):
                move(Path(command[-1]), self.store)   # the share keeps its files after unmount
            if command[0].endswith("/mount"):
                if self.fail:
                    return subprocess.CompletedProcess(command, 32, b"", self.fail.encode())
                move(self.store, Path(command[command.index("-o") - 1]))
                options = command[command.index("-o") + 1].split(",")
                for item in options:
                    if item.startswith("credentials="):
                        self.creds.append(Path(item.split("=", 1)[1]).read_text())
            return subprocess.CompletedProcess(command, 0, b"", b"")
        self.place.runner = run
        patch = mock.patch.object(share, "find_tool", side_effect=lambda name, bin_dirs=None: "/usr/bin/" + name)
        patch.start()
        self.addCleanup(patch.stop)

    def mount_commands(self):
        return [c for c in self.calls if c[0].endswith("/mount")]


class Validation(Share):
    def test_smb_and_nfs_normalize(self):
        smb = dest.validate(SMB)
        self.assertEqual((smb["host"], smb["share"], smb["smbVersion"], smb["path"]), ("nas.local", "backups", "3.0", "asrplus"))
        self.assertEqual(dest.validate(NFS)["export"], "/volume1/backups")

    def test_rejects_unsafe_values(self):
        bad = [SMB | {"host": "-oevil"}, SMB | {"share": "a,b"}, SMB | {"share": "../x"}, SMB | {"user": "a,b"},
               SMB | {"password": "x\ny" * 8}, SMB | {"password": " lead-space-pass1"}, SMB | {"password": ""},
               SMB | {"smbVersion": "1.0"}, SMB | {"path": "../up"}, SMB | {"path": "/abs"},
               NFS | {"export": "rel/path"}, NFS | {"export": "/a/../b"}, NFS | {"host": "fe80::1"},
               {"enabled": True, "type": "rclone", "remote": "bad name", "path": "x"},
               {"enabled": True, "type": "rclone", "remote": "good", "path": "../x"}]
        for request in bad:
            with self.assertRaises(dest.DestinationError, msg=request):
                dest.validate(request)

    def test_guest_smb_has_no_password(self):
        guest = dest.validate(SMB | {"user": "", "password": ""})
        self.assertEqual((guest["user"], guest["password"]), ("", ""))

    def test_blank_password_keeps_saved_one_and_page_never_sees_it(self):
        self.place.save(SMB)
        self.place.save(SMB | {"password": "", "path": "other"})
        self.assertEqual(self.place.config()["password"], PASSWORD)
        view = self.place.view()["destination"]
        self.assertNotIn("password", view)
        self.assertTrue(view["passwordSaved"])
        self.assertNotIn(PASSWORD, self.files_text())

    def test_changing_user_requires_new_password(self):
        self.place.save(SMB)
        with self.assertRaises(dest.DestinationError):
            self.place.save(SMB | {"user": "other", "password": ""})


class Mounting(Share):
    def test_smb_upload_writes_into_mount_and_unmounts(self):
        self.place.save(SMB)
        self.archive(NAME1)
        self.assertEqual(self.place.upload()["state"], "uploaded")
        mount = self.mount_commands()[0]
        self.assertEqual(mount[1:3], ["-t", "cifs"])
        self.assertEqual(mount[3], "//nas.local/backups")
        self.assertNotIn(PASSWORD, " ".join(mount))
        self.assertIn("password=" + PASSWORD, self.creds[0])
        options = mount[mount.index("-o") + 1]
        for word in ("nosuid", "nodev", "noexec", "soft", "vers=3.0"):
            self.assertIn(word, options)
        self.assertTrue(any(c[0].endswith("/umount") for c in self.calls))
        self.assertTrue((self.store / "asrplus/node-a" / NAME1).is_file())
        self.assertEqual(list((self.root / "run/asrplus-share").glob("c-*")), [])   # credentials file removed
        self.assertNotIn(PASSWORD, self.files_text())

    def test_nfs_options_and_no_credentials(self):
        self.place.save(NFS)
        self.archive(NAME1)
        self.assertEqual(self.place.upload()["state"], "uploaded")
        mount = self.mount_commands()[0]
        self.assertEqual(mount[1:4], ["-t", "nfs", "192.168.1.20:/volume1/backups"])
        self.assertIn("noexec", mount[mount.index("-o") + 1])
        self.assertEqual(self.creds, [])

    def test_mount_failures_are_plain_and_secret_free(self):
        self.place.save(SMB)
        self.archive(NAME1)
        for text, phrase in (("mount error(13): Permission denied", "refused the user name"),
                             ("mount error(2): No such file or directory", "not found"),
                             ("mount error(113): No route to host", "Could not reach")):
            self.fail = text + " " + PASSWORD
            with self.assertRaises(dest.DestinationError) as caught:
                self.place.test()
            self.assertIn(phrase, str(caught.exception))
            self.assertNotIn(PASSWORD, str(caught.exception))
        self.assertEqual(self.place.upload()["state"], "failed")
        self.assertNotIn(PASSWORD, self.files_text())

    def test_missing_mount_tool_is_explained(self):
        self.place.save(SMB)
        with mock.patch.object(share, "find_tool", return_value=""):
            with self.assertRaises(dest.DestinationError) as caught:
                self.place.test()
        self.assertIn("cifs-utils", str(caught.exception))

    def test_unmounts_even_when_write_fails(self):
        self.place.save(SMB | {"path": ""})
        with mock.patch.object(dest.Destination, "send_folder", side_effect=dest.DestinationError("boom")):
            with self.assertRaises(dest.DestinationError):
                self.place.test()
        self.assertTrue(any(c[0].endswith("/umount") for c in self.calls))

    def test_test_leaves_no_file_on_share(self):
        self.place.save(NFS)
        self.place.test()
        self.assertEqual(list(self.store.glob("node-a/*")), [])

    def test_offnode_list_and_fetch_through_share(self):
        self.place.save(NFS)
        self.archive(NAME1, b"ONE")
        self.archive(NAME2, b"TWO")
        self.place.upload()   # copies the newest only
        found = offnode.OffNode(self.place).list_share(self.place.config())
        self.assertEqual([n for n, _ in found], [NAME2])
        self.assertEqual(offnode.OffNode(self.place).fetch_share(self.place.config(), NAME2), b"TWO")


class Rclone(Share):
    def setUp(self):
        super().setUp()
        (self.state / dest.RCLONE_NAME).write_text("[mydrive]\ntype = drive\n")
        (self.state / dest.RCLONE_NAME).chmod(0o600)
        self.rcalls, self.listing = [], b""

        def run(command, **kw):
            self.rcalls.append((command, kw.get("input")))
            if "lsf" in command:
                return subprocess.CompletedProcess(command, 0, self.listing, b"")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        self.place.runner = run
        patch = mock.patch.object(dest.shutil, "which", return_value="/usr/bin/rclone")
        patch.start()
        self.addCleanup(patch.stop)
        self.place.save({"enabled": True, "type": "rclone", "remote": "mydrive", "path": "asrplus"})

    def test_upload_sends_bytes_and_never_overwrites(self):
        self.archive(NAME1, b"BYTES")
        self.assertEqual(self.place.upload()["state"], "uploaded")
        rcat = [c for c in self.rcalls if "rcat" in c[0]]
        self.assertEqual(rcat[0][0][-1], f"mydrive:asrplus/node-a/{NAME1}")
        self.assertEqual(rcat[0][1], b"BYTES")
        self.rcalls.clear()
        self.listing = (NAME1 + "\n").encode()
        self.place.save({"enabled": True, "type": "rclone", "remote": "mydrive", "path": "asrplus"})
        self.place.send(self.place.config(), NAME1, b"BYTES", False)
        self.assertFalse([c for c in self.rcalls if "rcat" in c[0]])

    def test_unknown_remote_and_missing_tool(self):
        self.place.save({"enabled": True, "type": "rclone", "remote": "nope", "path": "asrplus"})
        with self.assertRaises(dest.DestinationError) as caught:
            self.place.test()
        self.assertIn("not found", str(caught.exception))
        with mock.patch.object(dest.shutil, "which", return_value=None):
            with self.assertRaises(dest.DestinationError) as caught:
                self.place.test()
        self.assertIn("not installed", str(caught.exception))

    def test_offnode_list(self):
        self.listing = f"{NAME2}|40\n{NAME1}|39\nother.txt|3\n".encode()
        found = offnode.OffNode(self.place).list_rclone(self.place.config())
        self.assertEqual(found, [(NAME2, 40), (NAME1, 39)])

    def test_offnode_fetch_uses_count_not_max_size(self):
        # rclone refuses --max-size when cat reads one named file (real rclone 1.60 test).
        offnode.OffNode(self.place).fetch_rclone(self.place.config(), NAME1)
        cat = [c[0] for c in self.rcalls if "cat" in c[0]][0]
        self.assertNotIn("--max-size", cat)
        self.assertIn("--count", cat)


class FullBackupOverShare(fulltests.Base):
    def setUp(self):
        super().setUp()
        self.mounts = []

        def run(command, **kw):
            if command[0].endswith(("/mount", "/umount")):
                self.mounts.append(command)
                return subprocess.CompletedProcess(command, 0, b"", b"")
            return subprocess.run(command, **kw)
        self.job = self.make_job(run)
        self.job.setup()
        patch = mock.patch.object(share, "find_tool", side_effect=lambda name, bin_dirs=None: "/usr/bin/" + name)
        patch.start()
        self.addCleanup(patch.stop)

    def test_restic_runs_inside_a_mounted_share_and_it_is_unmounted(self):
        result = self.job.save({"enabled": True, "type": "nfs", "host": "nas.local", "export": "/vol/backups",
                                "path": "full", "hour": 4})
        self.assertEqual(result["full"]["type"], "nfs")
        self.tick_at(3, 4)
        self.assertEqual(self.status()["state"], "ok")
        repos = [call["argv"][call["argv"].index("-r") + 1] for call in self.calls()]
        self.assertTrue(all(r.startswith("/run/asrplus-share/m-") and r.endswith("/full/node-a") for r in repos), repos)
        mounted = [m for m in self.mounts if m[0].endswith("/mount")]
        unmounted = [m for m in self.mounts if m[0].endswith("/umount")]
        self.assertEqual(len(mounted), len(unmounted))
        self.assertGreaterEqual(len(mounted), 2)

    def test_smb_password_never_reaches_restic_or_status(self):
        self.job.save({"enabled": True, "type": "smb", "host": "nas.local", "share": "backups", "user": "bk",
                       "password": PASSWORD, "hour": 4})
        self.tick_at(3, 4)
        self.assertNotIn(PASSWORD, json.dumps(self.calls()))
        for path in self.status_dir.rglob("*"):
            if path.is_file():
                self.assertNotIn(PASSWORD, path.read_text())
        self.assertNotIn("password", self.job.view()["full"])


if __name__ == "__main__":
    unittest.main()


class SharedRuntimeDirectoryTest(unittest.TestCase):
    def test_units_sharing_run_dir_keep_it(self):
        base = Path(__file__).resolve().parents[1] / "package/systemd"
        for name in ("asrplus-full-backup.service", "asrplus-settings-backup-upload.service"):
            text = (base / name).read_text(encoding="utf-8")
            self.assertIn("RuntimeDirectory=asrplus-share", text)
            self.assertIn("RuntimeDirectoryPreserve=yes", text, name)
