"""Storage tests use temporary roots and the real ASR parser/lock/writer."""
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "asrplus/common"))
import asrplus_favorites as fav
import asrplus_favorites_storage as storage

MANAGER = runpy.run_path(str(ROOT / "scripts/asr-favorites-manager.py"))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = storage.Storage(self.root, "54321", MANAGER)
        self.store.ini.parent.mkdir(parents=True)
        self.store.ini.write_text('label[] = "Old"\ncmd[] = "rpt cmd %node% ilink 3 12345"\n')
        self.store.ini.chmod(0o664)
        self.store.metadata.write_text(json.dumps({"version": 1, "files": {
            "favorites.ini": {"nodes": {}, "lastImport": {"added": 2}},
            "favorites-other.ini": {"nodes": {"33333": {"color": "#abcdef"}}}
        }}))
        self.old = self.store.read()
        self.wanted = [self.old[0] | {"description": "Local club", "color": "#aabbcc"}]
        self.update = {"expected": fav.fingerprint(self.old), "desired": self.wanted}

    def test_write_readback_and_unrelated_metadata(self):
        self.assertEqual(self.store.compare_and_apply(True, self.update)["status"], "in sync")
        self.assertEqual(self.store.read(), self.wanted)
        self.assertEqual(self.store.ini.stat().st_mode & 0o777, 0o664)
        metadata = json.loads(self.store.metadata.read_text())
        self.assertEqual(metadata["files"]["favorites-other.ini"]["nodes"]["33333"]["color"], "#abcdef")
        self.assertEqual(metadata["files"]["favorites.ini"]["lastImport"], {"added": 2})
        self.assertFalse(self.store.journal.exists())

    def test_stale_and_disabled_do_not_write(self):
        raw = self.store.ini.read_bytes()
        self.assertEqual(self.store.compare_and_apply(False, None), {"status": "off"})
        self.assertEqual(self.store.compare_and_apply(True, self.update | {"expected": "0"*64})["status"], "differs")
        self.assertEqual(self.store.ini.read_bytes(), raw)
        self.assertFalse(self.store.journal.exists())

    def test_interrupted_transaction_halts_further_writes(self):
        real = self.store.manager["atomic_write"]
        def fail_meta(path, *args, **kwargs):
            if path == self.store.metadata:
                raise OSError("injected disk failure")
            return real(path, *args, **kwargs)
        self.store.manager = MANAGER | {"atomic_write": fail_meta}
        with self.assertRaises(OSError):
            self.store.compare_and_apply(True, self.update)
        self.assertTrue(self.store.journal.is_file())
        self.assertEqual(self.store.journal.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(fav.FavoritesError):
            self.store.read()
        with self.assertRaises(fav.FavoritesError):
            self.store.compare_and_apply(True, self.update)

    def test_missing_metadata_inherits_directory_ownership(self):
        self.store.metadata.unlink()
        self.assertEqual(self.store.compare_and_apply(True, self.update)["status"], "in sync")
        self.assertEqual(self.store.read(), self.wanted)
        self.assertEqual(self.store.metadata.stat().st_uid, self.store.ini.parent.stat().st_uid)

    def test_symlink_is_refused(self):
        original = self.store.ini.with_suffix(".original")
        self.store.ini.rename(original)
        self.store.ini.symlink_to(original)
        with self.assertRaises(OSError):
            self.store.compare_and_apply(True, self.update)
        self.assertFalse(self.store.journal.exists())


if __name__ == "__main__":
    unittest.main()
