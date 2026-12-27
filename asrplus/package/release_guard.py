#!/usr/bin/env python3
"""Fail when the ASRPlus package changed since its last release without a VERSION increase.

Nodes decide "newer" by VERSION (upgrade.py never moves to an older VERSION).
Two different package contents under one VERSION let an older release replace
a newer build on a node, so a release must never reuse a VERSION.

asrplus/package/released-versions.txt records "<version> <content digest>" for
every released package. The content digest is the SHA-256 of the package's
SHA256SUMS without its VERSION line. Rules for the VERSION in asrplus/VERSION:
  - already recorded: the package content must match the recorded digest;
  - not recorded: it must be higher than every recorded version.
Add the new line to released-versions.txt when a release is built (release checklist).

Usage: release_guard.py [--print]   (--print shows this tree's version and digest)
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "package" / "released-versions.txt"


def version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) if part.isdigit() else 0 for part in value.replace("-", ".").split("."))


def content_digest(sums: str) -> str:
    kept = [line for line in sums.splitlines(keepends=True) if not line.rstrip().endswith(" ./VERSION")]
    return hashlib.sha256("".join(kept).encode()).hexdigest()


def tree_digest() -> tuple[str, str]:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    with tempfile.TemporaryDirectory() as temp:
        package = Path(temp) / "pkg"
        subprocess.run(["sh", str(ROOT / "package" / "assemble.sh"), version, str(package)],
                       check=True, capture_output=True, timeout=120)
        return version, content_digest((package / "SHA256SUMS").read_text(encoding="utf-8"))


def read_released(text: str) -> dict[str, str]:
    released: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            version, digest = line.split()[:2]
            released[version] = digest
    return released


def problem(version: str, digest: str, released: dict[str, str]) -> str:
    if version in released:
        if released[version] != digest:
            return (f"ASRPlus {version} was released with different content. Raise asrplus/VERSION "
                    f"above {version}; never reuse a released version.")
        return ""
    newest = max(released, key=version_key, default="")
    if newest and version_key(version) <= version_key(newest):
        return f"asrplus/VERSION {version} must be higher than the newest released version {newest}."
    return ""


def main() -> int:
    version, digest = tree_digest()
    if "--print" in sys.argv:
        print(version, digest)
        return 0
    error = problem(version, digest, read_released(MANIFEST.read_text(encoding="utf-8")))
    if error:
        print(f"release_guard: {error}", file=sys.stderr)
        return 1
    print(f"release_guard: ASRPlus {version} is consistent with released-versions.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
