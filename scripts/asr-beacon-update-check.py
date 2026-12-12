#!/usr/bin/env python3
"""Read-only Beacon artifact discovery. Never install, restart or read credentials."""
import argparse
import hashlib
import json
import platform
import re
import sys
import subprocess
from datetime import datetime, timezone
from pathlib import Path

URL = "https://tiles.qso1.net/beacon-link/SHA256SUMS"
BINARY = Path("/usr/local/bin/beacon-link")
ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64",
          "arm64": "arm64", "armv6l": "armv6", "armv7l": "armv6", "armv8l": "armv6"}
MAX_MANIFEST = 65536

def fetch_manifest():
    # Use the same HTTPS transport as the vendor installer; no redirects or user config.
    result = subprocess.run(["/usr/bin/curl", "-q", "--fail", "--silent", "--proto", "=https",
                             "--max-time", "15", "--max-filesize", str(MAX_MANIFEST), URL],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
    if result.returncode or len(result.stdout) > MAX_MANIFEST:
        raise ValueError("manifest unavailable")
    return result.stdout

def expected_checksum(data, arch):
    if len(data) > MAX_MANIFEST:
        raise ValueError("manifest too large")
    matches = []
    target = "beacon-link-" + arch
    for line in data.decode("ascii").splitlines():
        match = re.fullmatch(r"([a-fA-F0-9]{64}) [ *](\S+)", line)
        if not match:
            raise ValueError("invalid manifest")
        if match[2] == target:
            matches.append(match[1].lower())
    if len(matches) != 1:
        raise ValueError("missing or ambiguous architecture")
    return matches[0]

def check(binary=BINARY, machine=None, fetch=fetch_manifest):
    result = {"checked_at": datetime.now(timezone.utc).isoformat(),
              "automatic_install": False}
    arch = ARCHES.get(machine or platform.machine())
    if not arch:
        return dict(result, status="unsupported_architecture")
    try:
        with binary.open("rb") as f:
            digest = hashlib.sha256()
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
    except FileNotFoundError:
        return dict(result, status="not_installed")
    except OSError:
        return dict(result, status="local_read_failed")
    try:
        data = fetch()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return dict(result, status="upstream_unavailable")
    try:
        expected = expected_checksum(data, arch)
    except (ValueError, UnicodeError):
        return dict(result, status="invalid_manifest")
    return dict(result, status="current" if digest.hexdigest() == expected else "artifact_changed",
                installed_sha256=digest.hexdigest(), upstream_sha256=expected)

def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    result = check()
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("current", "artifact_changed", "not_installed") else 1

if __name__ == "__main__":
    sys.exit(main())
