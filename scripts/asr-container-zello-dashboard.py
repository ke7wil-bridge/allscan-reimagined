#!/usr/bin/env python3
"""Read-only: print the isolated Zello dashboard snapshot for the web tier.

Runs on the Docker host under the provisioning broker. The web container has no
mount of the Zello runtime directory, so the broker hands over this one file
after the same safety checks the web tier applies to a native node (regular
file, single link, not group/other writable, at most 2 MiB). Prints nothing and
exits non-zero if the snapshot is missing or unsafe.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOGICAL = "/opt/allscan-reimagined-bridges/zello/dashboard"
NAME = "external-dashboard.json"
MAX_BYTES = 2 * 1024 * 1024


PENDING_FILES = ("zello-install-pending.json", "zello-retire-pending.json")


def pending() -> int:
    """Plain yes/no: is a Zello install or removal journal left on the host?

    The journals stay root-only at the real host /etc/allscan-reimagined; only
    their presence is reported, never their contents.
    """
    base = "/etc/allscan-reimagined"
    found = any(os.path.lexists(os.path.join(base, name)) for name in PENDING_FILES)
    sys.stdout.write("yes\n" if found else "no\n")
    return 0


def main() -> int:
    if sys.argv[1:] == ["--pending"]:
        return pending()
    if sys.argv[1:]:
        return 2
    import importlib.util
    spec = importlib.util.spec_from_file_location("asr_provisioning_backend_zello_dash", HERE / "asr-provisioning-backend.py")
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    spec.loader.exec_module(backend)
    try:
        directory = backend.map_path(Path("/"), LOGICAL)
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (OSError, backend.BackendError):
        return 1
    try:
        dinfo = os.fstat(dfd)
        if dinfo.st_mode & 0o022:
            return 1
        fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:
        os.close(dfd)
        return 1
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != dinfo.st_uid
                or info.st_mode & 0o022 or info.st_size > MAX_BYTES):
            return 1
        data = os.read(fd, MAX_BYTES + 1)
    finally:
        os.close(fd)
        os.close(dfd)
    if len(data) > MAX_BYTES:
        return 1
    sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
