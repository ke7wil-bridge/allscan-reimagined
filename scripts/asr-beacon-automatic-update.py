#!/usr/bin/env python3
"""Fail-closed automatic Beacon binary update entry point.

The updater acts only on a fresh changed-artifact result, an exact root-owned
compatibility approval, and a fresh positive answer from the local maintenance
admission helper. It never reads Beacon enrollment configuration.
"""
import argparse
import importlib.util
import fcntl
import json
import os
import platform
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import runpy
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location(
    "asr_beacon_runtime_update", HERE / "asr-beacon-runtime-update.py")
UPDATER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPDATER)
CHECK_SPEC = importlib.util.spec_from_file_location("beacon_check", HERE / "asr-beacon-update-check.py")
CHECKER = importlib.util.module_from_spec(CHECK_SPEC)
CHECK_SPEC.loader.exec_module(CHECKER)

CHECK = Path("/run/allscan-reimagined-beacon-update-check/status.json")
APPROVAL = Path("/etc/allscan-reimagined/beacon-update-approval.json")
ADMISSION = Path("/usr/local/sbin/allscan-reimagined-beacon-update-admission")
BINARY = Path("/usr/local/bin/beacon-link")
STATE = Path("/var/lib/allscan-reimagined-beacon-runtime-update")
RESULT = Path("/run/allscan-reimagined-beacon-runtime-update/status.json")
MAX_JSON = 4096
INSTALL_LOCK = Path("/run/lock/allscan-reimagined-rollback.lock")
LIFECYCLE_LOCK = Path("/run/lock/allscan-reimagined-bridge-setup.lock")
LIFECYCLE_STATE = Path("/var/lib/allscan-reimagined/bridge-setup")
FAILURES = frozenset(("unsafe_path", "checksum_failed", "backup_failed",
                      "preflight_failed", "health_or_version_blocked",
                      "recovery_required"))


def read_secure_json(path, *, owner=0, max_bytes=MAX_JSON):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or stat.S_IMODE(info.st_mode) & 0o022):
            raise ValueError("unsafe JSON source")
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("oversized JSON source")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid JSON source")
    return value


def candidate(record, now, machine=None):
    mapped = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64",
              "arm64": "arm64", "armv6l": "armv6", "armv7l": "armv6"}.get(
                  machine or platform.machine())
    if record.get("status") not in ("current", "artifact_changed") or mapped not in UPDATER.ARCHES:
        return "no_candidate", None
    checksum = record.get("upstream_sha256")
    local = record.get("installed_sha256")
    if (record.get("automatic_install") is not False or not isinstance(checksum, str)
            or not UPDATER.HEX.fullmatch(checksum) or not isinstance(local, str)
            or not UPDATER.HEX.fullmatch(local)):
        return "no_candidate", None
    try:
        checked = datetime.fromisoformat(str(record["checked_at"]).replace("Z", "+00:00"))
        age = (now - checked).total_seconds()
    except (KeyError, TypeError, ValueError, OverflowError):
        return "no_candidate", None
    if not -2 <= age <= 600:
        return "no_candidate", None
    if record["status"] == "current":
        return ("current" if local == checksum else "no_candidate"), None
    if local == checksum:
        return "no_candidate", None
    return "candidate", {"arch": mapped, "sha256": checksum}


def compatible(approval, offer):
    required = {"schema", "arch", "sha256", "version", "binary_swap_reviewed",
                "release_notes_reviewed", "requires_asterisk_restart",
                "requires_configuration_change"}
    return (set(approval) == required and approval.get("schema") == 1
            and approval.get("arch") == offer["arch"]
            and approval.get("sha256") == offer["sha256"]
            and approval.get("binary_swap_reviewed") is True
            and approval.get("release_notes_reviewed") is True
            and approval.get("requires_asterisk_restart") is False
            and approval.get("requires_configuration_change") is False
            and UPDATER.release_ok(offer["arch"], offer["sha256"],
                                   approval.get("version"), {
                "arch": approval.get("arch"), "sha256": approval.get("sha256"),
                "version": approval.get("version"), "binary_swap_reviewed": True}))


def admission(digest, command=ADMISSION, now=None):
    if not isinstance(digest,str) or not UPDATER.HEX.fullmatch(digest):
        return False
    try:
        info = command.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or not info.st_mode & 0o100):
            return False
        result = subprocess.run([str(command), digest], check=True, timeout=5, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if len(result.stdout.encode()) > MAX_JSON:
            return False
        row = json.loads(result.stdout)
        checked = datetime.fromisoformat(str(row["checked_at"]).replace("Z", "+00:00"))
        age = ((datetime.now(timezone.utc) if now is None else now) - checked).total_seconds()
        expected = {"schema", "action", "authorized", "continuous_quiet_verified",
                    "scheduled_net_clear", "backup_clear", "other_maintenance_clear",
                    "checked_at", "sha256"}
        return (isinstance(row, dict) and set(row) == expected and row["schema"] == 2
                and row["sha256"] == digest
                and row["action"] == "beacon-binary-update" and -2 <= age <= 10
                and all(row.get(key) is True for key in (
                    "authorized", "continuous_quiet_verified", "scheduled_net_clear",
                    "backup_clear", "other_maintenance_clear")))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False


def write_result(status, path=RESULT, *, offer=None, version=None, sha256=None):
    row = {"schema": 1, "checked_at": datetime.now(timezone.utc).isoformat(),
           "status": status}
    invocation = os.environ.get("INVOCATION_ID", "")
    if re.fullmatch(r"[a-f0-9]{32}", invocation):
        row["invocation_id"] = invocation
    if offer:
        row.update({"arch": offer["arch"], "sha256": offer["sha256"]})
    elif isinstance(sha256,str) and UPDATER.HEX.fullmatch(sha256):
        row["sha256"] = sha256
    if version:
        row["version"] = version
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".status-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), 0o644)
            json.dump(row, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return row


def execute(check, approval, binary, state, runtime, guard, *, fetch=UPDATER.download,
            now=None):
    now = datetime.now(timezone.utc) if now is None else now
    pending = state / "pending.json"
    if pending.exists() or pending.is_symlink():
        # Recovery must not depend on the latest discovery or approval file.
        recovered = UPDATER.recover(binary, state, guard, runtime)
        return ("recovered_old" if recovered in ("rolled_back", "reconciled_old")
                else recovered), None, None
    status, offer = candidate(check, now)
    if status != "candidate":
        if status == "current" and UPDATER.digest(binary) != check["installed_sha256"]:
            return "no_candidate", None, None
        return status, offer, None
    if not compatible(approval, offer):
        return "release_review_required", offer, None
    if UPDATER.digest(binary) != check["installed_sha256"]:
        return "no_candidate", offer, None
    outcome = UPDATER.apply(binary, state, offer["arch"], offer["sha256"],
                            approval["version"], {
        "arch": offer["arch"], "sha256": offer["sha256"],
        "version": approval["version"], "binary_swap_reviewed": True},
        guard, runtime, fetch)
    return outcome, offer, approval["version"]


COORDINATOR_MARKER = Path("/etc/allscan-reimagined/maintenance-writers-enrolled")
COORDINATOR_DIR = Path("/usr/local/libexec/allscan-reimagined")
NO_RUNTIME_CHANGE = frozenset({"current", "no_candidate", "release_review_required",
                               "maintenance_blocked", "checksum_failed",
                               "health_or_version_blocked", "backup_failed",
                               "preflight_failed", "busy"})


def coordinated_execute(coordinator, blocked, check, approval, binary, state,
                        runtime, guard, *, fetch=UPDATER.download, now=None):
    """Admit only a reviewed candidate or an existing exact pending record.

    Existing lifecycle locks are held by the caller. Coordinator admission
    is nonblocking, so contention with an updater cannot deadlock. Keep the
    existing digest-bound quiet/net/backup permission checks intact.
    """
    now = datetime.now(timezone.utc) if now is None else now
    pending = state / "pending.json"
    recovery = os.path.lexists(pending)
    if recovery:
        try:
            record = UPDATER.read_pending(pending)
            expected = record["new_sha256"]
            old = record["old_sha256"]
        except (OSError, ValueError, KeyError, TypeError):
            return "recovery_required", None, None
    else:
        status, offer = candidate(check, now)
        if status != "candidate" or not compatible(approval, offer):
            # Pure discovery/no reviewed candidate never consumes history.
            return execute(check, approval, binary, state, runtime, guard,
                           fetch=fetch, now=now)
        expected = offer["sha256"]
        old = check["installed_sha256"]
        if UPDATER.digest(binary) != old:
            return "no_candidate", None, None
        if not guard():
            return "maintenance_blocked", offer, None
    if not UPDATER.private_regular(binary, 0o755):
        return "unsafe_path", None, None
    request = str(uuid.uuid4())
    started = False
    try:
        with coordinator.admit("system_maintenance", request,
                               reference="beacon-"+expected) as op:
            op.start()
            started = True
            result = execute(check, approval, binary, state, runtime, guard,
                             fetch=fetch, now=now)
            outcome = result[0]
            if os.path.lexists(pending):
                return "recovery_required", result[1], result[2]
            if outcome == "updated" and UPDATER.digest(binary) == expected:
                op.finish_verified()
            elif outcome in {"rolled_back", "recovered_old"} and UPDATER.digest(binary) == old:
                op.finish_recovered()
            elif not recovery and outcome in NO_RUNTIME_CHANGE and UPDATER.digest(binary) == old:
                # No runtime swap was attempted for these documented outcomes.
                op.finish_recovered()
            else:
                return "recovery_required", result[1], result[2]
            return result
    except blocked as exc:
        if started:
            raise
        if str(exc) in ("Another maintenance operation is in progress.",
                        "An interrupted operation needs verification before maintenance can continue."):
            return "maintenance_blocked", None, None
        return "recovery_required", None, None


def dispatch(check, approval, binary, state, runtime, guard):
    if not os.path.lexists(COORDINATOR_MARKER):
        return execute(check, approval, binary, state, runtime, guard)
    try:
        for name in ("asr-maintenance-writer.py", "asr-maintenance-coordinator.py"):
            path = COORDINATOR_DIR / name
            for item in (path, *path.parents):
                info = item.lstat()
                expected = stat.S_ISREG if item == path else stat.S_ISDIR
                if (not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                        or (item == path and info.st_nlink != 1)):
                    raise PermissionError("Untrusted coordinator source")
        writer = runpy.run_path(str(COORDINATOR_DIR / "asr-maintenance-writer.py"))
        if not writer["enrolled"]():
            raise RuntimeError("Maintenance enrollment changed")
        core = runpy.run_path(str(COORDINATOR_DIR / "asr-maintenance-coordinator.py"))
        return coordinated_execute(core["Coordinator"](), core["Blocked"],
                                   check, approval, binary, state, runtime, guard)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return "recovery_required", None, None


def lifecycle_execute():
    # Acquire in the same order as installation/reapply (install, then lifecycle).
    fd = os.open(INSTALL_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy", None, None
        return bridge_lifecycle_execute()
    finally:
        os.close(fd)

def bridge_lifecycle_execute():
    # Share the native bridge lifecycle lock and refuse any pending manual action.
    fd = os.open(LIFECYCLE_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy", None, None
        if any((LIFECYCLE_STATE / name).exists() or (LIFECYCLE_STATE / name).is_symlink()
               for name in ("beacon-fresh-pending.json", "beacon-update-pending.json",
                            "beacon-remove-pending.json")):
            return "recovery_required", None, None
        # Always consider durable recovery, even if the checker is missing.
        try:
            check = read_secure_json(CHECK, owner=pwd.getpwnam("asr-beacon-check").pw_uid)
        except (OSError, ValueError, KeyError):
            check = {}
        try:
            approval = read_secure_json(APPROVAL, owner=0)
        except (OSError, ValueError):
            approval = {}
        # Re-fetch official manifest before staging an approved new artifact.
        status, offer = candidate(check, datetime.now(timezone.utc))
        if status == "candidate" and not (STATE / "pending.json").exists():
            try:
                expected = CHECKER.expected_checksum(CHECKER.fetch_manifest(), offer["arch"])
            except (OSError, ValueError, subprocess.SubprocessError):
                return "no_candidate", None, None
            if expected != offer["sha256"]:
                return "no_candidate", None, None
        # The maintenance permit must be bound to the exact candidate or the
        # durable interrupted transaction, not just any approved action.
        digest = offer["sha256"] if offer else None
        pending = STATE / "pending.json"
        if pending.exists() or pending.is_symlink():
            try:
                digest = UPDATER.read_pending(pending)["new_sha256"]
            except (OSError, ValueError, KeyError):
                return "recovery_required", None, None
        return dispatch(check, approval, BINARY, STATE, UPDATER.Runtime(),
                        lambda: admission(digest))
    finally:
        os.close(fd)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(arguments)
    offer = version = None
    pending_digest = None
    try:
        pending_digest = UPDATER.read_pending(STATE / "pending.json")["new_sha256"]
    except (OSError,ValueError,KeyError,TypeError):
        pass
    try:
        outcome, offer, version = lifecycle_execute()
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError):
        outcome = "preflight_failed"
    write_result(outcome, offer=offer, version=version, sha256=pending_digest)
    print(json.dumps({"status": outcome}, sort_keys=True))
    return 1 if outcome in FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
