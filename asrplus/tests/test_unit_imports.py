"""A unit run with python3 -I drops the script folder from the import path, so a
script that imports its sibling modules must not be started that way."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIBLING = re.compile(r"^(?:import|from) asrplus_\w+", re.M)


class UnitImportTests(unittest.TestCase):
    def test_isolated_python_never_starts_a_script_with_sibling_imports(self):
        for unit in sorted((ROOT / "package" / "systemd").glob("*.service")):
            for line in unit.read_text().splitlines():
                match = re.search(r"python3 (-\w+ )*?(/usr/local/lib/asrplus/(\w+\.py))", line)
                if not match or " -I " not in line:
                    continue
                script = ROOT / "common" / match.group(3)
                if not script.exists():
                    script = ROOT / "member" / match.group(3)
                if script.exists():
                    self.assertFalse(SIBLING.search(script.read_text()),
                                     f"{unit.name} starts {script.name} with -I but it imports sibling modules")


if __name__ == "__main__":
    unittest.main()
