#!/usr/bin/env python3
"""Issue #408: disposable migration and explicit recovery regression tests."""
import argparse
from contextlib import closing
from pathlib import Path
import runpy
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
manager = runpy.run_path(str(ROOT / "asr-favorites-manager.py"))
source = runpy.run_path(str(ROOT / "asr-favorites-source.py"))


def favorites(count=19, offset=10000):
    return ("[general]\n"
            'label[] = " === SELECT ==="\ncmd[] = " "\n' +
            "".join(f'label[] = "Custom favorite {n}"\ncmd[] = "rpt cmd %node% ilink 3 {n}"\n'
                    for n in range(offset, offset + count))).encode()


class LegacyRecovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="asr-408-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.web = self.root / "web"
        self.stock = self.web / "allscan" / "favorites.ini"
        self.stock.parent.mkdir(parents=True)
        self.etc = self.root / "etc"
        self.etc.mkdir()
        self.primary = self.etc / "favorites.ini"
        self.migrations = self.root / "migrations"
        self.old = self.web / "allscan.bak.1.01" / "favorites-Sample.ini"
        self.old.parent.mkdir()
        self.old.write_bytes(favorites())
        self.db = self.etc / "allscan.db"
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE cfg (cfg_id INTEGER PRIMARY KEY, val TEXT NOT NULL, updated INTEGER NOT NULL)")
            db.execute("INSERT INTO cfg VALUES (2, 'favorites.ini', 0)")
            db.execute("INSERT INTO cfg VALUES (9, 'unrelated', 0)")

    def preview(self, path=None, target=None):
        return self.recover("preview-recovery", path, target=target)

    def recover(self, action, path=None, token="", target=None):
        args = argparse.Namespace(action=action, file=str(target or self.primary),
                                  source=str(path or self.old), value=token)
        return manager["manage_recovery"](args, self.etc, self.web, self.migrations)

    def inventory(self):
        return manager["recovery_inventory"](self.etc, self.migrations, (self.web,))

    def capture(self):
        return source["legacy_recovery_candidates"](self.stock, self.migrations, capture=True)

    def migrate(self):
        return source["apply_source_policy"](self.db, self.primary, self.stock, self.migrations)

    def test_reported_19_entries_and_explicit_restore(self):
        result = self.migrate()
        self.assertEqual(result["canonicalSource"], "new-empty")
        self.assertEqual(result["recoveryCandidates"][0]["entryCount"], 19)
        original = self.primary.read_bytes()
        self.primary.chmod(0o640)
        preview = self.preview()
        self.assertEqual(preview["entryCount"], 19)
        self.assertEqual(len(preview["entries"]), 19)
        self.assertEqual(self.primary.read_bytes(), original)  # preview/skip is read-only
        with self.assertRaises(ValueError):
            self.recover("restore-backup", token="wrong")
        restored = self.recover("restore-backup", token=preview["token"])
        self.assertEqual(self.primary.read_bytes(), self.old.read_bytes())
        self.assertEqual(Path(restored["backup"]).read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.primary.stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE(Path(restored["backup"]).stat().st_mode), 0o600)
        self.assertTrue(source["source_policy_ready"](self.db, self.primary))
        with closing(sqlite3.connect(self.db)) as db, db:
            self.assertEqual(db.execute("SELECT val FROM cfg WHERE cfg_id=9").fetchone()[0], "unrelated")
        self.assertFalse(self.recover("restore-backup", token=self.preview()["token"])["changed"])

    def test_preserve_populated_and_intentionally_empty(self):
        self.stock.write_bytes(favorites(2))
        for raw in (b"", b"; intentionally empty\n", favorites(3)):
            self.primary.write_bytes(raw)
            self.migrate()
            self.assertEqual(self.primary.read_bytes(), raw)

    def test_live_snapshot_survives_interrupted_upgrade(self):
        live = self.stock.with_name("favorites-Sample.ini")
        live.write_bytes(favorites())
        captured = self.capture()
        snapshots = list(self.migrations.glob("favorites-legacy-sample-before-*.ini"))
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(stat.S_IMODE(snapshots[0].stat().st_mode), 0o600)
        self.assertEqual(snapshots[0].read_bytes(), live.read_bytes())
        live.unlink()
        self.capture()
        self.assertEqual(len(list(self.migrations.glob("favorites-legacy-sample-before-*.ini"))), 1)
        self.assertEqual(len(captured["recoveryCandidates"]), 2)
        self.assertEqual(self.preview(snapshots[0])["entryCount"], 19)

    def test_multiple_candidates_require_selection(self):
        second = self.web / "allscan.bak.1.02" / "favorites.ini"
        second.parent.mkdir()
        second.write_bytes(favorites(4, 20000))
        result = self.migrate()
        self.assertEqual(result["canonicalSource"], "new-empty")
        self.assertEqual({item["entryCount"] for item in self.inventory()}, {4, 19})
        preview = self.preview(second)
        with self.assertRaises(ValueError):
            self.recover("restore-backup", token=preview["token"])
        self.recover("restore-backup", second, preview["token"])
        self.assertEqual(self.primary.read_bytes(), second.read_bytes())

    def test_pristine_fingerprint_is_excluded_even_with_comments(self):
        # A synthetic fingerprint exercises the same classifier used by the
        # ten verified upstream sample revisions embedded in the manager.
        fingerprint = manager["sample_fingerprint"](manager["recovery_entries"](favorites()))
        pristine = manager["recovery_payload"].__globals__["PRISTINE_SAMPLE_FINGERPRINTS"]
        pristine.add(fingerprint)
        self.addCleanup(pristine.discard, fingerprint)
        self.old.write_bytes(b"; local comment only\r\n" + favorites())
        self.assertEqual(self.inventory(), [])
        with self.assertRaisesRegex(ValueError, "pristine"):
            self.preview()
        self.assertEqual(self.migrate()["canonicalSource"], "new-empty")

    def test_invalid_structure_commands_and_oversize(self):
        invalid = (
            b'label[] = "orphan"\n',
            b'label[] = "danger"\ncmd[] = "shell cat /etc/shadow"\n',
            b'label[] = "danger"\ncmd[] = "rpt cmd %node% ilink 3 12345; shell"\n',
            b'label[] = "unsafe\x00"\ncmd[] = "rpt cmd %node% ilink 3 12345"\n',
            b'\xff\xfe',
            b'x' * (manager["MAX_BYTES"] + 1),
        )
        for raw in invalid:
            with self.subTest(raw=raw[:50]):
                self.old.write_bytes(raw)
                self.assertEqual(self.inventory(), [])
                with self.assertRaises((ValueError, UnicodeError)):
                    self.preview()

    def test_symlinks_traversal_hardlinks_and_target_scope(self):
        real = self.root / "other.ini"
        real.write_bytes(favorites())
        self.old.unlink()
        self.old.symlink_to(real)
        self.assertEqual(self.inventory(), [])
        with self.assertRaises(OSError):
            self.preview()
        self.old.unlink()
        self.old.hardlink_to(real)
        with self.assertRaises(ValueError):
            self.preview()
        self.old.unlink()
        self.old.write_bytes(favorites())
        other = self.web / "allscan.bak.1.02"
        other.symlink_to(self.old.parent, target_is_directory=True)
        with self.assertRaises(OSError):
            self.preview(other / self.old.name)
        with self.assertRaises(ValueError):
            self.preview(self.old.parent / ".." / "allscan.bak.1.01" / self.old.name)
        with self.assertRaises(ValueError):
            self.preview(target=self.root / "favorites.ini")
        self.primary.symlink_to(real)
        with self.assertRaises(ValueError):
            self.preview()
        self.assertEqual(real.read_bytes(), favorites())

    def test_stale_token_when_source_or_target_changes(self):
        self.primary.write_bytes(favorites(1))
        preview = self.preview()
        self.old.write_bytes(favorites(2))
        with self.assertRaises(ValueError):
            self.recover("restore-backup", token=preview["token"])
        preview = self.preview()
        self.primary.write_bytes(b"; new edit\n")
        with self.assertRaises(ValueError):
            self.recover("restore-backup", token=preview["token"])
        self.assertEqual(self.primary.read_bytes(), b"; new edit\n")

    def test_restore_storage_failure_retains_original_and_rollback(self):
        self.primary.write_bytes(favorites(1))
        preview = self.preview()
        with patch.dict(manager["manage_recovery"].__globals__,
                        {"atomic_write": lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full"))}):
            with self.assertRaises(OSError):
                self.recover("restore-backup", token=preview["token"])
        self.assertEqual(self.primary.read_bytes(), favorites(1))
        self.assertEqual(list(self.etc.glob("favorites.ini.asr-backup-*"))[0].read_bytes(), favorites(1))

    def test_snapshot_storage_failure_does_not_modify_source(self):
        live = self.stock.with_name("favorites-Sample.ini")
        live.write_bytes(favorites())
        self.migrations.write_bytes(b"not a directory")
        with self.assertRaises(OSError):
            self.capture()
        self.assertEqual(live.read_bytes(), favorites())

    def test_explicit_empty_rollback(self):
        self.primary.write_bytes(b"")
        restore = self.recover("restore-backup", token=self.preview()["token"])
        rollback = Path(restore["backup"])
        self.assertEqual(rollback.read_bytes(), b"")
        preview = self.preview(rollback)
        self.assertEqual(preview["entryCount"], 0)
        self.recover("restore-backup", rollback, preview["token"])
        self.assertEqual(self.primary.read_bytes(), b"")
        self.old.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.preview()

    def test_missing_target_creation(self):
        preview = self.preview()
        self.recover("restore-backup", token=preview["token"])
        self.assertEqual(self.primary.read_bytes(), favorites())
        self.assertEqual(stat.S_IMODE(self.primary.stat().st_mode), 0o664)


if __name__ == "__main__":
    unittest.main(verbosity=2)

