#!/usr/bin/env python3
"""Guarded update transactions for an already enrolled Beacon link.

`vendor_apply` runs QSO One's keyless update (the official, checksum-verified
artifact's own `update` command, the same step the vendor installer's
`update` mode performs). `apply` is the older ASR binary-only swap. Both need
a caller-supplied fresh maintenance guard. Neither reads enrollment or the key.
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
VENDOR_TIMEOUT = 180
RETRY_SECONDS = 24 * 3600

def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()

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

def private_regular(path, mode):
    try:
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == mode)
    except OSError:
        return False

def baseline_fingerprint(old):
    # Room and target stay local, and no vendor configuration is opened.
    return hashlib.sha256(json.dumps([old["room"], old["target"]],
                                      separators=(",", ":")).encode()).hexdigest()

def matches_baseline(snapshot, record):
    return (snapshot["version"] == record["old_version"]
            and baseline_fingerprint(snapshot) == record["transport_fingerprint"])

def read_pending(path):
    if not private_regular(path, 0o600) or path.stat().st_size > 4096:
        raise ValueError("invalid recovery marker")
    value = json.loads(path.read_text())
    expected = {"schema", "old_sha256", "new_sha256", "old_version", "transport_fingerprint"}
    if not isinstance(value, dict) or value.get("schema") not in (2, 3):
        raise ValueError("invalid recovery marker")
    if value["schema"] == 2:
        expected = expected | {"new_version"}
    if set(value) != expected:
        raise ValueError("invalid recovery marker")
    for key in ("old_sha256", "new_sha256", "transport_fingerprint"):
        if not isinstance(value[key], str) or not HEX.fullmatch(value[key]):
            raise ValueError("invalid recovery marker")
    for key in ("old_version", "new_version"):
        if key in value and (not isinstance(value[key], str) or not VERSION.fullmatch(value[key])):
            raise ValueError("invalid recovery marker")
    if value["old_sha256"] == value["new_sha256"]:
        raise ValueError("invalid recovery marker")
    return value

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

    def asterisk_pid(self):
        return int(command("/usr/bin/systemctl", "show", "-p", "MainPID", "--value", "asterisk.service"))

    def service_state(self):
        return command("/usr/bin/systemctl", "show", "-p", "ActiveState", "--value",
                       "beacon-link.service")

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

    def verify_upgrade(self, old, timeout=90):
        """Newer version, new Beacon PID, same Asterisk PID, room and target."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                s = self.snapshot()
                if (VERSION.fullmatch(s["version"]) and newer(s["version"], old["version"])
                        and s["pid"] != old["pid"] and s["asterisk_pid"] == old["asterisk_pid"]
                        and s["room"] == old["room"] and s["target"] == old["target"]):
                    return True
            except (ValueError, KeyError, OSError, TypeError, subprocess.SubprocessError):
                pass
            time.sleep(1)
        return False

def newer(candidate, current):
    return tuple(map(int, candidate.split("."))) > tuple(map(int, current.split(".")))

def run_vendor_update(stage):
    """QSO One keyless update: the verified artifact updates the installed link.

    Output is discarded so nothing the vendor prints reaches ASR logs.
    """
    subprocess.run([str(stage), "update"], check=True, timeout=VENDOR_TIMEOUT, cwd="/",
                   env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                        "LANG": "C.UTF-8"},
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def locked_operation(state, operation):
    """Serialize both updates and recovery; never accept a symlink state directory."""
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
        return operation()
    finally:
        os.close(fd)

def apply(binary, state, arch, checksum, version, approved, guard, runtime, fetch=download):
    return locked_operation(state, lambda: _apply(
        binary, state, arch, checksum, version, approved, guard, runtime, fetch))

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
            fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"schema": 2, "old_sha256": installed, "new_sha256": checksum,
                           "old_version": old["version"], "new_version": version,
                           "transport_fingerprint": baseline_fingerprint(old)}, f)
                f.flush()
                os.fsync(f.fileno())
            syncdir(state)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            return "preflight_failed"
        try:
            if not guard() or runtime.snapshot() != old:
                pending.unlink()
                syncdir(state)
                return "maintenance_blocked"
        except Exception:
            # The binary was never changed; keep the marker if cleanup fails.
            return "recovery_required"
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


def _restore(binary, backup, installed, old, runtime):
    """Put the previous verified binary back and prove the old link recovered."""
    try:
        runtime.stop()
        if digest(backup) != installed:
            raise ValueError("backup checksum failed")
        durable_copy(backup, binary, 0o755)
        runtime.start()
        return digest(binary) == installed and runtime.verify(old, old["version"])
    except Exception:
        return False

def retry_deferred(state, checksum, now):
    path = state / "vendor-retry.json"
    try:
        if not private_regular(path, 0o600) or path.stat().st_size > 512:
            return False
        row = json.loads(path.read_text())
        return row.get("sha256") == checksum and 0 <= now - float(row["at"]) < RETRY_SECONDS
    except (OSError, ValueError, KeyError, TypeError):
        return False

def write_private(path, row):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".beacon-", delete=False) as f:
        temporary = Path(f.name)
        try:
            os.fchmod(f.fileno(), 0o600)
            json.dump(row, f)
            f.flush()
            os.fsync(f.fileno())
            os.replace(temporary, path)
            syncdir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)

def keep_mode(binary, mode):
    """The vendor update leaves 0700; keep the mode the site had before it,
    so ASR's unprivileged checker can still read the installed binary."""
    info = binary.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        return False
    if stat.S_IMODE(info.st_mode) != mode:
        os.chmod(binary, mode)
    return True

def vendor_apply(binary, state, arch, checksum, guard, runtime, fetch=download,
                 update=run_vendor_update, now=time.time):
    return locked_operation(state, lambda: _vendor_apply(
        binary, state, arch, checksum, guard, runtime, fetch, update, now))

def _vendor_apply(binary, state, arch, checksum, guard, runtime, fetch, update, now):
    """Keyless vendor update inside ASR's guarded transaction.

    ASR stages and checksum-verifies the official artifact, keeps a verified
    backup and a durable pending marker, then lets that artifact run its own
    `update`. Success needs the official digest installed and a newer,
    reconnected link on the same room/target with Asterisk untouched.
    Anything else restores the backup. A rolled-back digest waits 24 hours.
    """
    if arch not in ARCHES or not isinstance(checksum, str) or not HEX.fullmatch(checksum):
        return "no_candidate"
    if state.is_symlink() or binary.is_symlink():
        return "unsafe_path"
    st = state.stat()
    bs = binary.stat()
    if (st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700
        or bs.st_uid != os.geteuid() or not stat.S_ISREG(bs.st_mode)
        or stat.S_IMODE(bs.st_mode) not in (0o755, 0o700)):
        # 0700 is what the vendor's own update leaves; the prior mode is kept below.
        return "unsafe_path"
    pending, backup = state / "pending.json", state / "beacon-link.prev"
    if pending.exists() or pending.is_symlink():
        return "recovery_required"
    installed = digest(binary)
    if installed == checksum:
        return "current"
    if retry_deferred(state, checksum, now()):
        return "retry_deferred"
    if not guard():
        return "maintenance_blocked"
    with tempfile.TemporaryDirectory(prefix="beacon-stage-", dir=state) as directory:
        stage = Path(directory) / "beacon-link"
        try:
            fetch(stage, arch)
            if digest(stage) != checksum:
                return "checksum_failed"
            stage.chmod(0o700)
            old = runtime.snapshot()
            if old["tx"] is not False or not VERSION.fullmatch(old["version"]):
                return "health_or_version_blocked"
            durable_copy(binary, backup, 0o700)
            if digest(backup) != installed or digest(binary) != installed:
                return "backup_failed"
            if not guard() or runtime.snapshot() != old:
                return "maintenance_blocked"
            fd = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"schema": 3, "old_sha256": installed, "new_sha256": checksum,
                           "old_version": old["version"],
                           "transport_fingerprint": baseline_fingerprint(old)}, f)
                f.flush()
                os.fsync(f.fileno())
            syncdir(state)
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            return "preflight_failed"
        try:
            if not guard() or runtime.snapshot() != old:
                pending.unlink()
                syncdir(state)
                return "maintenance_blocked"
        except Exception:
            return "recovery_required"
        try:
            update(stage)
            ran = True
        except Exception:
            ran = False
        try:
            final = digest(binary)
            if ran and final == installed:
                # Vendor reported nothing to do: the old link must be untouched.
                s = runtime.snapshot()
                if s["version"] == old["version"] and matches_baseline(
                        s, {"old_version": old["version"],
                            "transport_fingerprint": baseline_fingerprint(old)}):
                    pending.unlink()
                    syncdir(state)
                    return "no_candidate"
            elif ran and final == checksum and keep_mode(binary, stat.S_IMODE(bs.st_mode)) and runtime.verify_upgrade(old):
                pending.unlink()
                (state / "vendor-retry.json").unlink(missing_ok=True)
                syncdir(state)
                return "updated"
        except Exception:
            pass
        if not _restore(binary, backup, installed, old, runtime):
            return "recovery_required"
        try:
            write_private(state / "vendor-retry.json", {"sha256": checksum, "at": now()})
        except OSError:
            pass
        pending.unlink()
        syncdir(state)
        return "rolled_back"


def recover(binary, state, guard, runtime, *, timeout=45, sleep=time.sleep):
    """Explicit interrupted-update recovery; never automatically clear ambiguity.

    No caller is wired to production. A healthy old runtime can be reconciled
    without disruption. Any service stop/start requires fresh authorization.
    """
    return locked_operation(state, lambda: _recover(binary, state, guard, runtime, timeout, sleep))

def _recover(binary, state, guard, runtime, timeout, sleep):
    pending, backup = state / "pending.json", state / "beacon-link.prev"
    if not pending.exists() and not pending.is_symlink():
        return "no_pending"
    try:
        record = read_pending(pending)
        if not private_regular(backup, 0o700) or digest(backup) != record["old_sha256"]:
            return "recovery_required"
        if not private_regular(binary, 0o755):
            return "recovery_required"
        current = digest(binary)
        if current not in (record["old_sha256"], record["new_sha256"]):
            return "recovery_required"
        try:
            snapshot = runtime.snapshot()
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            snapshot = None
        if current == record["old_sha256"] and snapshot and matches_baseline(snapshot, record):
            pending.unlink()
            syncdir(state)
            return "reconciled_old"
        if not guard():
            return "maintenance_blocked"
        ast = runtime.asterisk_pid()
        if ast <= 0:
            return "recovery_required"
        # Refuse to stop a running link whose idle/room state cannot be proven.
        service_state = runtime.service_state()
        if service_state not in ("active", "inactive", "failed"):
            return "recovery_required"
        if service_state == "active":
            if (not snapshot or snapshot["tx"] is not False
                or baseline_fingerprint(snapshot) != record["transport_fingerprint"]):
                return "recovery_required"
            if not guard():
                return "maintenance_blocked"
            runtime.stop()
        elif not guard():
            return "maintenance_blocked"
        if current != record["old_sha256"]:
            durable_copy(backup, binary, 0o755)
        runtime.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                snapshot = runtime.snapshot()
                if (digest(binary) == record["old_sha256"] and matches_baseline(snapshot, record)
                    and snapshot["asterisk_pid"] == ast):
                    pending.unlink()
                    syncdir(state)
                    return "rolled_back"
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                pass
            sleep(1)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return "recovery_required"
