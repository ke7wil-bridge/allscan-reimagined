"""Offline conversion tests using the real ASR favorites parser."""
import json
from pathlib import Path
import runpy
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "asrplus/common"))
import asrplus_favorites as fav
import asrplus_favorites_format as fmt

MANAGER = runpy.run_path(str(ROOT / "scripts/asr-favorites-manager.py"))
READ = MANAGER["recovery_entries"]
ENCODE = MANAGER["encode_ini_value"]


def ini(node="12345", src="%node%", label="Test", mode=3):
    return f'label[] = "{label}"\ncmd[] = "rpt cmd {src} ilink {mode} {node}"\n'.encode()


def metadata(entry):
    return json.dumps({"version": 1, "files": {"favorites.ini": entry}}).encode()


class FormatTests(unittest.TestCase):
    def test_normalizes_local_origin_and_keeps_order_metadata(self):
        raw = ini(src="54321") + ini(node="22222", mode=2)
        state = metadata({"order": ["22222", "12345"],
                          "nodes": {"12345": {"color": "#ABCD00", "description": "Radio club"}}})
        rows = fmt.read_snapshot(raw, state, "54321", READ)
        self.assertEqual([row["node"] for row in rows], ["22222", "12345"])
        self.assertEqual(rows[0]["mode"], 2)
        self.assertEqual(rows[1]["color"], "#abcd00")
        self.assertEqual(rows[1]["description"], "Radio club")
        output = fmt.render_ini(rows, ENCODE).encode()
        self.assertNotIn(b"54321", output)
        self.assertEqual(fmt.read_snapshot(output, state, "54322", READ), rows)

    def test_empty_and_missing_metadata(self):
        self.assertEqual(fmt.read_snapshot(b"; empty\\n", None, "54321", READ), [])
        self.assertEqual(fmt.read_snapshot(fmt.render_ini([], ENCODE).encode(), None, "54321", READ), [])

    def test_fails_closed_on_unsupported_content(self):
        for raw, state in (
            (ini(src="11111"), None),
            (b"[12345]\n" + ini(), None),
            (ini() + ini(), None),
            (ini(), b"not JSON"),
            (ini(), metadata({"order": ["99999"]})),
            (ini(), metadata({"nodes": {"12345": {"command": "bad"}}})),
            (b'label[] = "bad"\ncmd[] = "shell rm test"\n', None),
        ):
            with self.subTest(raw=raw, state=state):
                with self.assertRaises(fav.FavoritesError):
                    fmt.read_snapshot(raw, state, "54321", READ)


if __name__ == "__main__":
    unittest.main()
