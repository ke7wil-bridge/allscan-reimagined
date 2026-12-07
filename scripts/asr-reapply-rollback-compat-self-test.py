#!/usr/bin/env python3
"""Rollback runs the installed (newer) reapply against an older release tree.

The isolated Zello staging block must skip files the older release does not
ship instead of aborting the rollback (#341: 8.8.2 -> 8.7.2 failed with
"install: cannot stat .../asr-zello-service-manager.py").
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START = "install -d -o root -g root -m 755 /usr/local/libexec/allscan-reimagined/zello-isolated\n"
END_MARKER = "allscan-reimagined-zello-isolated.service\n"


def staging_block() -> str:
    text = (ROOT / "scripts/asr-reapply.sh").read_text(encoding="utf-8")
    start = text.index(START) + len(START)
    service_line = text.index("/zello-isolated/allscan-reimagined-zello-isolated.service", start)
    end = text.index("\n", service_line) + 1
    block = text[start:end]
    # Include a closing "fi" when the service install is guarded.
    rest = text[end:]
    if rest.startswith("fi\n"):
        block += "fi\n"
    return block


def run(master: Path, record: Path) -> subprocess.CompletedProcess[str]:
    # Replace install with a recorder that still fails on a missing source,
    # exactly like coreutils install does.
    script = (
        'install() { src="${@: -2:1}"; [ -e "$src" ] || { echo "install: cannot stat '
        "'$src'\" >&2; return 1; }; echo \"$src\" >> \"$RECORD\"; }\n"
        "set -euo pipefail\n" + staging_block()
    )
    return subprocess.run(
        ["bash", "-c", script],
        env={"MASTER_DIR": str(master), "RECORD": str(record), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-reapply-rollback-") as tmp:
        base = Path(tmp)
        # Older release (e.g. Beta 8.7.2): no isolated Zello files at all.
        old = base / "old"
        (old / "scripts/systemd").mkdir(parents=True)
        result = run(old, base / "old.rec")
        assert result.returncode == 0, f"older tree aborted reapply: {result.stderr.strip()}"
        assert not (base / "old.rec").exists(), "nothing should be staged from an older tree"

        # Current release: every listed file present is still staged.
        new = base / "new"
        (new / "scripts/systemd").mkdir(parents=True)
        block = staging_block()
        names = block.split("for zello_script in ", 1)[1].split("; do", 1)[0].split()
        assert len(names) >= 10, names
        for name in names:
            (new / "scripts" / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (new / "scripts/systemd/allscan-reimagined-zello-isolated.service").write_text("[Unit]\n", encoding="utf-8")
        result = run(new, base / "new.rec")
        assert result.returncode == 0, result.stderr
        staged = (base / "new.rec").read_text(encoding="utf-8").split()
        assert len(staged) == len(names) + 1, staged
    print("ASR reapply rollback compatibility self-test: ok")


if __name__ == "__main__":
    main()
