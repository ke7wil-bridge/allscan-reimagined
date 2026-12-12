#!/usr/bin/env python3
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("checker", Path(__file__).with_name("asr-beacon-update-check.py"))
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

class Tests(unittest.TestCase):
    def test_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "beacon"
            path.write_bytes(b"installed")
            digest = hashlib.sha256(b"installed").hexdigest()
            valid = (digest + "  beacon-link-amd64\n").encode()
            def status(data):
                return checker.check(path, "x86_64", lambda: data)["status"]
            self.assertEqual(status(valid), "current")
            self.assertEqual(status(b"0"*64 + b"  beacon-link-amd64\n"), "artifact_changed")
            for data in (b"", valid+valid, b"invalid", b"x"*65537, b"\xff"):
                self.assertEqual(status(data), "invalid_manifest")
            def unavailable():
                raise OSError("private detail")
            result = checker.check(path, "x86_64", unavailable)
            self.assertEqual(result["status"], "upstream_unavailable")
            self.assertNotIn("private detail", str(result))
            self.assertFalse(result["automatic_install"])
            self.assertEqual(checker.check(path, "unknown")["status"], "unsupported_architecture")
            cache = Path(tmp) / "status.json"
            checker.write_status(result, cache)
            self.assertEqual(json.loads(cache.read_text()), result)
            self.assertEqual(cache.stat().st_mode & 0o777, 0o644)
            checker.write_status({"status": "current"}, cache)
            self.assertEqual(json.loads(cache.read_text()), {"status": "current"})
            self.assertFalse(list(Path(tmp).glob(".status-*")))
            path.unlink()
            self.assertEqual(checker.check(path, "x86_64", unavailable)["status"], "not_installed")

if __name__ == "__main__":
    unittest.main()
