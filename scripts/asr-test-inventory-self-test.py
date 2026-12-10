#!/usr/bin/env python3
"""Every regression test in scripts/ must actually run.

A test that nothing runs protects nothing: by December 2026, 30 of 193 test
files had silently fallen out of the release gate. Starting from
build-release.sh and the GitHub workflows, follow every script they
(transitively) reference. Each test file must be reached, or be reached from
a script listed in docs/qualification/manual-tests.txt with the reason it
cannot run in CI (for example, it needs real Docker).
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
MANUAL = ROOT / "docs/qualification/manual-tests.txt"
TEST_NAME = re.compile(r"(self-test|selftest|acceptance)[^/]*\.(py|mjs|js|php|sh)$")
REFERENCE = re.compile(r"[A-Za-z0-9_.-]+\.(?:py|mjs|js|php|sh)\b")


def is_test(path: Path) -> bool:
    return bool(TEST_NAME.search(path.name))


def script_index() -> dict[str, list[Path]]:
    index: dict[str, list[Path]] = {}
    for path in sorted(SCRIPTS.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            index.setdefault(path.name, []).append(path)
    return index


def reached_from(index: dict[str, list[Path]], roots: list[Path]) -> set[Path]:
    seen: set[Path] = set(roots)
    queue = list(roots)
    while queue:
        current = queue.pop()
        try:
            text = current.read_text(errors="replace")
        except OSError:
            continue
        for name in set(REFERENCE.findall(text)):
            for target in index.get(name, []):
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
    return seen


def manual_list() -> dict[str, str]:
    entries: dict[str, str] = {}
    if not MANUAL.is_file():
        return entries
    for number, raw in enumerate(MANUAL.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, _, reason = line.partition(" ")
        if not reason.strip():
            raise SystemExit(f"{MANUAL.relative_to(ROOT)}:{number}: give a reason after the file name")
        entries[name] = reason
    return entries


def main() -> None:
    index = script_index()
    tests = {path for paths in index.values() for path in paths if is_test(path)}
    gate_roots = [ROOT / "build-release.sh", *sorted((ROOT / ".github/workflows").glob("*.yml"))]
    reached = reached_from(index, gate_roots)
    manual = manual_list()
    stale = sorted(name for name in manual if name not in index)
    if stale:
        raise SystemExit("manual-tests.txt lists files that no longer exist: " + ", ".join(stale))
    gated_manual = sorted(name for name in manual if any(path in reached for path in index[name]))
    if gated_manual:
        raise SystemExit("manual-tests.txt lists scripts the gate already runs; remove them: "
                         + ", ".join(gated_manual))
    manual_reached = reached_from(index, [path for name in manual for path in index[name]])
    orphans = sorted(str(path.relative_to(ROOT)) for path in tests - reached - manual_reached)
    if orphans:
        raise SystemExit("Regression tests that nothing runs (add them to the gate, or to "
                         "docs/qualification/manual-tests.txt with a reason):\n  " + "\n  ".join(orphans))
    print(f"Test inventory: {len(tests & reached)} run by the gate, "
          f"{len(tests & manual_reached - reached)} manual-only, 0 orphaned")


if __name__ == "__main__":
    main()
