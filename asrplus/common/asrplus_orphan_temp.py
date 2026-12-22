"""Remove orphaned atomic-write temp files (".<member>.json.<random>").

An atomic JSON write that is killed between creating its temp file and renaming
it leaves a file like ".1998.json.k2x9ab_q" behind. This module lists and
removes only those, and only:

* in the fixed directories the controller writes member JSON into,
* when the name matches the exact mkstemp pattern for a "<member>.json" target,
* when the entry is a plain regular file (never a symlink or directory),
* when it is older than the age threshold (never less than one hour).

It never follows symlinks (directories are opened with O_NOFOLLOW and entries are
checked and removed relative to that open directory).
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import sys
import time

# Same shape as tempfile.mkstemp(prefix=".<id>.json.") from the controller writers.
PATTERN = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9_-]{0,31}\.json\.[a-z0-9_]{8}$")
DEFAULT_ROOTS = (Path("/var/lib/asrplus/remote-status"), Path("/var/lib/asrplus/update-status"))
MIN_AGE_SECONDS = 3600
DEFAULT_AGE_SECONDS = 24 * 3600
MAX_REMOVED_PER_RUN = 1000


def _open_root(root: Path) -> int | None:
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    return fd


def find_orphans(root: Path, *, now: float | None = None,
                 min_age: int = DEFAULT_AGE_SECONDS) -> list[str]:
    """Names of orphaned temp files directly inside root (a dry-run listing)."""
    min_age = max(int(min_age), MIN_AGE_SECONDS)
    now = time.time() if now is None else now
    fd = _open_root(root)
    if fd is None:
        return []
    found: list[str] = []
    try:
        for name in sorted(os.listdir(fd)):
            if not PATTERN.fullmatch(name):
                continue
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                continue
            if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and now - info.st_mtime >= min_age):
                found.append(name)
    finally:
        os.close(fd)
    return found


def clean(roots=DEFAULT_ROOTS, *, now: float | None = None, min_age: int = DEFAULT_AGE_SECONDS,
          apply: bool = False) -> dict[str, list[str]]:
    """Return {root: [names]} of orphans; delete them only when apply is True."""
    result: dict[str, list[str]] = {}
    budget = MAX_REMOVED_PER_RUN
    for root in roots:
        root = Path(root)
        names = find_orphans(root, now=now, min_age=min_age)[:max(budget, 0)]
        if apply and names:
            fd = _open_root(root)
            if fd is not None:
                try:
                    removed = []
                    for name in names:
                        try:
                            # Re-check right before removal; unlink never follows a symlink.
                            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                                os.unlink(name, dir_fd=fd)
                                removed.append(name)
                        except OSError:
                            continue
                    names = removed
                finally:
                    os.close(fd)
            else:
                names = []
            budget -= len(names)
        result[str(root)] = names
    return result


def main(argv: list[str] | None = None) -> int:
    """Dry run by default: python3 asrplus_orphan_temp.py [--apply] [--age-hours N]."""
    argv = list(sys.argv[1:] if argv is None else argv)
    apply = "--apply" in argv
    age = DEFAULT_AGE_SECONDS
    if "--age-hours" in argv:
        age = int(float(argv[argv.index("--age-hours") + 1]) * 3600)
    for root, names in clean(apply=apply, min_age=age).items():
        for name in names:
            print(("removed " if apply else "would remove ") + f"{root}/{name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
