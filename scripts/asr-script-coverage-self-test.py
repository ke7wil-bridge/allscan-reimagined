#!/usr/bin/env python3
"""Run the built-in self-tests of release and repair scripts the gate skipped.

Each script below carries its own behavioral self-test but nothing in the
release gate ran it (Dec 2026 coverage audit). Every one must pass here.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
TESTS = (
    ("asr-release-check.py", "python3", "--self-test"),
    ("asr-migrate-tgif-environment.py", "python3", "--self-test"),
    ("asr-patch-allscan-index.py", "python3", "--self-test"),
    ("asr-patch-connected-clients.py", "python3", "--self-test"),
    ("asr-node-db-link.sh", "bash", "--self-test"),
    ("asr-favorites-permissions.sh", "bash", "--self-test"),
)


def main() -> int:
    failed = []
    for name, interpreter, flag in TESTS:
        result = subprocess.run([interpreter, str(SCRIPTS / name), flag],
                                capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            failed.append(name)
            print(f"FAIL {name}\n{result.stdout}{result.stderr}", file=sys.stderr)
    if failed:
        print("Self-test failures: " + ", ".join(failed), file=sys.stderr)
        return 1
    print(f"script coverage self-test: {len(TESTS)} scripts ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
