#!/usr/bin/env python3
"""Prove URF reflector support is absent from shipped ASR code (#177).

Only exact removal of previously installed files and aliases may mention
the retired implementation. Historical documentation and negative tests
are not active runtime support.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORD = re.compile(r"urf", re.I)
BENIGN = re.compile(r"surface", re.I)

# path -> regexes that a URF-mentioning line must match to be allowed
ALLOWED = {'scripts/asr-reapply.sh': ['^\\ \\ if\\ \\[\\ \\-L\\ "\\$GLOBAL_BAN_DIR/urfd\\.blacklist"\\ \\]\\ \\&\\&\\ \\[\\ "\\$\\(readlink\\ "\\$GLOBAL_BAN_DIR/urfd\\.blacklist"\\)"\\ =\\ global\\-bans\\.list\\ \\];\\ then$', '^\\ \\ \\ \\ rm\\ \\-f\\ "\\$GLOBAL_BAN_DIR/urfd\\.blacklist"$', '^\\ \\ if\\ \\[\\ \\-L\\ /run/urf\\-wil\\-config\\ \\]\\ \\&\\&\\ \\[\\ "\\$\\(readlink\\ \\-f\\ /run/urf\\-wil\\-config\\)"\\ =\\ "\\$GLOBAL_BAN_DIR"\\ \\];\\ then$', '^\\ \\ \\ \\ rm\\ \\-f\\ /run/urf\\-wil\\-config$', '^rm\\ \\-f\\ /usr/local/sbin/allscan\\-reimagined\\-urf\\-admin$', '^rm\\ \\-rf\\ /usr/local/share/allscan\\-reimagined/runtime/urf$', '^rm\\ \\-f\\ /usr/local/libexec/allscan\\-reimagined/asr\\-bridge\\-setup\\-urf\\.py\\ \\\\$', '^\\ \\ /usr/local/libexec/allscan\\-reimagined/asr\\-bridge\\-setup\\-urf\\-install\\.py\\ \\\\$', '^\\ \\ /usr/local/libexec/allscan\\-reimagined/asr\\-bridge\\-urf\\-native\\-runtime\\.py\\ \\\\$', '^\\ \\ /usr/local/libexec/allscan\\-reimagined/asr\\-tgif\\-urf\\-dmr\\-bridge\\.py$'], 'docker/layered-reapply.sh': ['^rm\\ \\-f\\ /usr/local/sbin/allscan\\-reimagined\\-urf\\-admin$'], 'build-release.sh': ['^python3\\ "\\$ROOT/scripts/asr\\-urf\\-absence\\-self\\-test\\.py"$'], 'scripts/asr-m17-usrp-connector.py': ['URF921', 'urf_outbound']}
SETTINGS = []
SKIP_PREFIXES = ("release-notes/", "docs/", "qa/", "CODEX_HANDOFF_147.md", "public/img/", "public/favicon")


def shipped_files() -> list[str]:
    listing = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [path for path in listing.splitlines()
            if not path.startswith(SKIP_PREFIXES) and "self-test" not in path
            and not path.endswith((".png", ".gif", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".md"))]


failures = []
for path in shipped_files():
    if WORD.search(Path(path).name):
        failures.append(f"URF-named file is still shipped: {path}")
        continue
    try:
        text = (ROOT / path).read_text(encoding="utf-8")
    except (UnicodeDecodeError, FileNotFoundError):
        continue
    allowed = ALLOWED.get(path, SETTINGS if path.endswith("asr-settings/settings-controller.php") else [])
    for number, line in enumerate(text.splitlines(), 1):
        if not WORD.search(BENIGN.sub("", line)):
            continue
        if any(re.search(pattern, line) for pattern in allowed):
            continue
        failures.append(f"{path}:{number}: {line.strip()[:120]}")

for directory in ("runtime/urf",):
    if (ROOT / directory).exists():
        failures.append(f"retired runtime directory still present: {directory}")
build = (ROOT / "build-release.sh").read_text(encoding="utf-8")
if "runtime/dmr" not in build or "asr-global-ban.py" not in build:
    failures.append("release does not package the direct DMR runtime and Global Ban helper")

if failures:
    raise SystemExit("URF absence check failed:\n  " + "\n  ".join(failures[:60]))
print("URF reflector absence self-test: ok")
