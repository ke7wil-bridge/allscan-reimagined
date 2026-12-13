#!/usr/bin/env python3
"""Vendor-approved binary-only replacement for an already enrolled Beacon link.

This transaction library deliberately has no autonomous apply entry point.
The caller must supply trusted maintenance admission, approved release
metadata, and a fresh quiet-network guard. It never accesses enrollment.
"""
import hashlib
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = "https://tiles.qso1.net/beacon-link/"
BINARY = Path("/usr/local/bin/beacon-link")
STATUS = Path("/run/beacon-link/status.json")
HEX = re.compile(r"[a-f0-9]{64}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
ARCHES = frozenset(("amd64", "arm64", "armv6"))
MAX_BINARY = 100 * 1024 * 1024

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def durable_copy(source, destination, mode):
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".beacon-", delete=False) as f:
        temporary = Path(f.name)
        try:
            with source.open("rb") as inp:
                shutil.copyfileobj(inp, f)
            os.fchmod(f.fileno(), mode)
            f.flush()
            os.fsync(f.fileno())
            os.replace(temporary, destination)
            syncdir(destination.parent)
        finally:
            temporary.unlink(missing_ok=True)

def release_ok(arch, checksum, version, approved):
    return (arch in ARCHES and isinstance(checksum, str) and HEX.fullmatch(checksum)
            and isinstance(version, str) and VERSION.fullmatch(version)
            and approved == {"arch": arch, "sha256": checksum, "version": version,
                             "binary_swap_reviewed": True})

def download(path, arch):
    subprocess.run(["/usr/bin/curl", "-q", "--fail", "--silent",
                    "--proto", "=https", "--max-time", "60", "--max-filesize",
                    str(MAX_BINARY), "--output", str(path), BASE + "beacon-link-" + arch],
                   check=True, timeout=65, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not 0 < path.stat().st_size <= MAX_BINARY:
        raise ValueError("invalid artifact size")

def command(*args):
    return subprocess.run(args, check=True, timeout=20, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout.strip()

def read_status():
    with STATUS.open("rb") as f:
        raw = f.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("oversized status")
    s = json.loads(raw)
    stamp = datetime.fromisoformat(s["heartbeat"].replace("Z", "+00:00"))
    age = (datetime.now(timezone.utc) - stamp).total_seconds()
    if s["schema"] != 1 or not -1 <= age <= 5:
        raise ValueError("stale Beacon status")
    return s

class Runtime:
    def snapshot(self):
        s = read_status()
        r, b = s["runtime"], s["bridge"]
        pid = int(command("/usr/bin/systemctl", "show", "-p", "MainPID", "--value", "beacon-link.service"))
        ast = int(command("/usr/bin/systemctl", "show", "-p", "MainPID", "--value", "asterisk.service"))
        if (pid <= 0 or ast <= 0 or r["pid"] != pid or r["running"] is not True
                or b["connected"] is not True or b["held"] is not False or b["paused"] is not False):
            raise ValueError("Beacon not healthy and unheld")
        return {"version": r["version"], "pid": pid, "asterisk_pid": ast,
                "room": b["room"]["id"], "target": b["target"],
                "tx": s["transmission"]["active"]}

    def stop(self):
        command("/usr/bin/systemctl", "stop", "beacon-link.service")

    def start(self):
        command("/usr/bin/systemctl", "start", "beacon-link.service")

    def verify(self, old, version, timeout=45):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                s = self.snapshot()
                if (s["version"] == version and s["pid"] != old["pid"]
                    and s["asterisk_pid"] == old["asterisk_pid"]
                    and s["room"] == old["room"] and s["target"] == old["target"]):
                    return True
            except (ValueError, KeyError, OSError, TypeError, subprocess.SubprocessError):
                pass
            time.sleep(1)
        return False

def apply(binary, state, arch, checksum, version, approved, guard, runtime, fetch=download):
    if state.is_symlink() or not state.is_dir():
        return "unsafe_path"
    st = state.stat()
    if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
        return "unsafe_path"
    fd = os.open(state / "transaction.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
        return _apply(binary, state, arch, checksum, version, approved, guard, runtime, fetch)
    finally:
        os.close(fd)

def _apply(binary, state, arch, checksum, version, approved, guard, runtime, fetch):
    """Caller serializes lifecycle work and supplies a fail-closed admission guard.

    State directory must be root-owned 0700; never auto-clear a pending marker.
    Returns a sanitized outcome. On a failed rollback, leaves durable recovery
    evidence and requires operator recovery.
    """
    if not release_ok(arch, checksum, version, approved):
        return "release_review_required"
    if state.is_symlink() or binary.is_symlink():
        return "unsafe_path"
    st = state.stat()
    bs = binary.stat()
    if (st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700
        or bs.st_uid != os.geteuid() or not stat.S_ISREG(bs.st_mode)
        or stat.S_IMODE(bs.st_mode) != 0o755):
        return "unsafe_path"
    pending, backup = state / "pending.json", state / "beacon-link.prev"
    if pending.exists() or pending.is_symlink():
        return "recovery_required"
    installed = digest(binary)
    if installed == checksum:
        return "current"
    if not guard():
        return "maintenance_blocked"
    with tempfile.TemporaryDirectory(prefix="beacon-stage-", dir=state) as directory:
        stage = Path(directory) / "beacon-link"
        try:
            fetch(stage, arch)
            if digest(stage) != checksum:
                return "checksum_failed"
            old = runtime.snapshot()
            if (old["tx"] is not False or not VERSION.fullmatch(old["version"])
                or tuple(map(int, version.split("."))) <= tuple(map(int, old["version"].split(".")))):
                return "health_or_version_blocked"
            durable_copy(binary, backup, 0o700)
            if digest(backup) != installed or digest(binary) != installed:
                return "backup_failed"
            if not guard() or runtime.snapshot() != old:
                return "maintenance_blocked"
            with pending.open("x", encoding="utf-8") as f:
                json.dump({"old_sha256": installed, "new_sha256": checksum,
                           "old_version": old["version"], "new_version": version}, f)
                f.flush()
                os.fsync(f.fileno())
            syncdir(state)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            return "preflight_failed"
        try:
            runtime.stop()
            durable_copy(stage, binary, 0o755)
            runtime.start()
            if digest(binary) != checksum or not runtime.verify(old, version):
                raise ValueError("verification failed")
        except Exception:
            try:
                runtime.stop()
                if digest(backup) != installed:
                    raise ValueError("backup checksum failed")
                durable_copy(backup, binary, 0o755)
                runtime.start()
                if digest(binary) != installed or not runtime.verify(old, old["version"]):
                    raise ValueError("rollback verification failed")
            except Exception:
                return "recovery_required"
            pending.unlink()
            syncdir(state)
            return "rolled_back"
        pending.unlink()
        syncdir(state)
        return "updated"
