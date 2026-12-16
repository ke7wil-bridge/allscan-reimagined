"""Fixed Virtual backup supervisor candidate, not installed or enabled.

Root owns admission and systemd lifecycle; the backup account retains its
existing repository credentials and all capture/restore verification.
"""
import json
import datetime as dt
import os
from pathlib import Path
import pwd
import runpy
import stat
import sys
import re
import subprocess
import time

REFERENCE = re.compile(r"[a-f0-9]{32}")
DIGEST = re.compile(r"[a-f0-9]{64}")
PREFIX = "ASR_MAINTENANCE_RECEIPT "
UNIT_PREFIX = "asr-maintenance-encrypted-backup@"
FIELDS = ("ActiveState", "SubState", "Result", "ExecMainCode", "ExecMainStatus",
          "MainPID", "ControlPID", "Job", "InvocationID", "ControlGroup", "User",
          "FragmentPath", "DropInPaths")
TEMPLATE = "/etc/systemd/system/asr-maintenance-encrypted-backup@.service"


def unit_name(reference):
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        raise ValueError("Invalid backup reference")
    return UNIT_PREFIX + reference + ".service"


def read_receipt(rows, reference, invocation, unit, uid, boot, now):
    """Use system-manager invocation metadata, not a mutable status file."""
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    if (row.get("_SYSTEMD_UNIT") != unit or row.get("_SYSTEMD_INVOCATION_ID") != invocation
            or row.get("_UID") != str(uid) or row.get("_BOOT_ID") != boot):
        return None
    message = row.get("MESSAGE")
    if not isinstance(message, str) or len(message) > 1024 or not message.startswith(PREFIX):
        return None
    try:
        result = json.loads(message[len(PREFIX):])
    except ValueError:
        return None
    if not isinstance(result, dict) or set(result) != {
            "reference", "invocation", "snapshot_id", "started_at", "checked_at", "ok", "status"}:
        return None
    if (result["reference"] != reference or result["invocation"] != invocation
            or result["ok"] is not True or result["status"] != "verified"
            or not isinstance(result["snapshot_id"], str) or not DIGEST.fullmatch(result["snapshot_id"])
            or type(result["started_at"]) is not int or type(result["checked_at"]) is not int
            or not 0 <= now - result["checked_at"] <= 7200
            or not 0 <= result["checked_at"] - result["started_at"] <= 7200):
        return None
    return result


def run(*args, timeout=15):
    result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout,
                            env={"PATH": "/usr/bin:/bin", "LANG": "C"})
    if len(result.stdout) > 16384:
        raise ValueError("Oversized maintenance evidence")
    return result.stdout


def properties(unit):
    raw = run("/usr/bin/systemctl", "show", unit, *("--property=" + key for key in FIELDS))
    result = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    if set(result) != set(FIELDS):
        raise ValueError("Incomplete worker identity")
    return result


def worker_idle(unit, state, cgroup_root=Path("/sys/fs/cgroup")):
    expected = "/system.slice/" + unit
    if state["ControlGroup"] not in ("", expected):
        return False
    if state["Job"] or state["MainPID"] != "0" or state["ControlPID"] != "0":
        return False
    group = cgroup_root / expected.lstrip("/")
    try:
        events = dict(line.split() for line in (group / "cgroup.events").read_text().splitlines())
        return events.get("populated") == "0"
    except FileNotFoundError:
        return not group.exists()


def completed(reference, *, now=None):
    unit = unit_name(reference)
    state = properties(unit)
    invocation = state["InvocationID"]
    if (state["ActiveState"] != "active" or state["SubState"] != "exited"
            or state["Result"] != "success" or state["ExecMainCode"] != "1"
            or state["ExecMainStatus"] != "0" or state["User"] != "josh"
            or state["FragmentPath"] != TEMPLATE or state["DropInPaths"]
            or not REFERENCE.fullmatch(invocation) or not worker_idle(unit, state)):
        return None
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
    raw = run("/usr/bin/journalctl", "--since=2 hours ago", "--no-pager", "--output=json", "--lines=2",
              "--output-fields=MESSAGE,_SYSTEMD_UNIT,_SYSTEMD_INVOCATION_ID,_UID,_BOOT_ID",
              "--grep=^ASR_MAINTENANCE_RECEIPT ", "_SYSTEMD_UNIT=" + unit,
              "_SYSTEMD_INVOCATION_ID=" + invocation, "_BOOT_ID=" + boot)
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    proof = read_receipt(rows, reference, invocation, unit, pwd.getpwnam("josh").pw_uid,
                         boot, int(time.time()) if now is None else now)
    # Recheck the exact invocation and absence of residual workers after proof.
    if proof is None or properties(unit) != state or not worker_idle(unit, state):
        return None
    return proof


def is_root():
    return os.geteuid() == 0


def supervise(coordinator, adapters, reference):
    """Root-only caller, fixed template and UUID; no client-provided commands."""
    if not is_root():
        raise PermissionError("Root maintenance supervisor required")
    unit = unit_name(reference)
    with coordinator.admit("backup", adapters.request_id("backup", reference),
                           reference=reference) as operation:
        # Unique template instances must never be started a second time.
        initial = properties(unit)
        if (initial["ActiveState"] != "inactive" or initial["SubState"] != "dead"
                or initial["InvocationID"] not in ("","0"*32)
                or initial["User"] != "josh" or initial["FragmentPath"] != TEMPLATE
                or initial["DropInPaths"] or not worker_idle(unit, initial)):
            operation.cancel_before_start()
            raise RuntimeError("Backup worker is not a new idle invocation")
        operation.start()
        run("/usr/bin/systemctl", "start", unit, timeout=7260)
        proof = completed(reference)
        if proof is None:
            raise RuntimeError("Backup completion could not be verified")
        operation.finish_verified()
    # A verified terminal unit may be stopped after the durable commit.
    # Do not use cleanup as recovery or erase its journal evidence.
    return {"ok": True, "status": "verified"}


def recover(reference):
    """Reconcile a completed worker on this boot without restarting it."""
    return "succeeded" if completed(reference) is not None else None

def trusted_module(filename):
    path=Path(__file__).resolve().with_name(filename)
    for item in (path,path.parent):
        info=item.lstat()
        expected=stat.S_ISREG if item==path else stat.S_ISDIR
        if (not expected(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022
                or (item==path and info.st_nlink!=1)):
            raise PermissionError("Maintenance source is not trusted")
    return runpy.run_path(str(path))


def main():
    if not is_root() or sys.argv[1:] not in ([],["--scheduled"],["--retry"]):
        return 1
    try:
        from types import SimpleNamespace
        core=trusted_module("asr-maintenance-coordinator.py")
        adapters=SimpleNamespace(request_id=trusted_module("asr-maintenance-adapters.py")["request_id"])
        coordinator=core["Coordinator"]()
        if sys.argv[1:]:
            schedule=trusted_module("asr-maintenance-backup-schedule.py")
            policy=schedule["Schedule"]("/var/lib/asr-maintenance-schedule")
            mode="scheduled" if sys.argv[1]=="--scheduled" else "retry"
            result=policy.tick(dt.datetime.now(dt.timezone.utc),mode,coordinator,adapters,core["Blocked"],supervise,notify=schedule["publish_notice"])
        else:
            reference=os.environ.get("INVOCATION_ID","")
            result=supervise(coordinator,adapters,reference)
        print(json.dumps(result,separators=(",",":")))
        return 0 if result.get("status") in {"verified","already_checked","not_scheduled","outside_window"} else 1
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
        # Keep the old backup result and notices truthful; never silently
        # treat deferral or uncertain completion as success.
        print('{"ok":false,"status":"not_verified"}')
        return 1


if __name__=="__main__":
    raise SystemExit(main())
