#!/usr/bin/env python3
"""Beacon controls are for ASR administrators only, on the server and the page.

Every beacon-control verb (connect, disconnect, kick, bans, gain) must pass
asr_require_admin() before anything runs; a node-control account must not be
able to drop or relink the shared room by calling the API directly. The page
shows the Beacon link button to administrators only.
"""
from pathlib import Path
import re
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
api = (ROOT / "asr-api.php").read_text(encoding="utf-8")
app = (ROOT / "src/App.tsx").read_text(encoding="utf-8")

match = re.search(r"^if \(\$action === 'beacon-control'\) \{\n(.*?)^\}", api, re.S | re.M)
assert match, "beacon-control handler not found"
block = match.group(1)
admin = block.find("asr_require_admin();\n")
helper = block.find("proc_open(")
assert 0 <= admin < helper, "beacon-control must require an administrator before running the helper"
assert "asr_require_modify" not in block, "beacon-control must not accept node-control accounts"

assert "card.mode === 'beacon' && authStatus.isAdmin ? (" in app, "Beacon link button must be admin-only"
assert "card.mode === 'beacon' && authStatus.canModify" not in app
print("beacon control permission self-test: ok")
