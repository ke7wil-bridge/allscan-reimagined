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
import tempfile
import uuid
from zoneinfo import ZoneInfo

REFERENCE = re.compile(r"[a-f0-9]{32}")
DIGEST = re.compile(r"[a-f0-9]{64}")
PREFIX = "ASR_MAINTENANCE_RECEIPT "
UNIT_PREFIX = "asr-maintenance-encrypted-backup@"
FIELDS = ("ActiveState", "SubState", "Result", "ExecMainCode", "ExecMainStatus",
          "MainPID", "ControlPID", "Job", "InvocationID", "ControlGroup", "User",
          "FragmentPath", "DropInPaths")
TEMPLATE = "/etc/systemd/system/asr-maintenance-encrypted-backup@.service"
PROOF_DIRECTORY = Path("/var/lib/asr-maintenance-backup-proofs")



MANUAL_PREFIX = "manual-source-"
MONITORING_PREFIXES = ("monitor-copy-", "monitor-verify-")
MONITORING_NAMESPACE = uuid.UUID("70dfbdc1-05d9-48d6-b0f9-812a4bb16a78")


def monitoring_reference(kind, now):
    if kind not in MONITORING_PREFIXES:
        raise ValueError("Unknown monitoring operation")
    day = now.astimezone(ZoneInfo("America/Phoenix")).date().isoformat()
    return kind + uuid.uuid5(MONITORING_NAMESPACE, kind + day).hex


def unit_name(reference):
    if not isinstance(reference, str):
        raise ValueError("Invalid backup reference")
    if REFERENCE.fullmatch(reference):
        return UNIT_PREFIX + reference + ".service"
    if reference.startswith(MANUAL_PREFIX) and REFERENCE.fullmatch(reference[len(MANUAL_PREFIX):]):
        return "asr-maintenance-manual-source@" + reference + ".service"
    for prefix in MONITORING_PREFIXES:
        if reference.startswith(prefix) and REFERENCE.fullmatch(reference[len(prefix):]):
            return "asr-maintenance-monitoring-" + prefix.removeprefix("monitor-").rstrip("-") + "@" + reference + ".service"
    raise ValueError("Invalid backup reference")


def template_for(reference):
    unit = unit_name(reference)
    if REFERENCE.fullmatch(reference):
        return TEMPLATE
    return "/etc/systemd/system/" + unit.split("@", 1)[0] + "@.service"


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
            or state["FragmentPath"] != template_for(reference) or state["DropInPaths"]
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


def proof_path(reference):
    unit_name(reference)
    for path in (PROOF_DIRECTORY, *PROOF_DIRECTORY.parents):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Untrusted backup proof directory")
    if stat.S_IMODE(PROOF_DIRECTORY.lstat().st_mode) != 0o700:
        raise PermissionError("Backup proof directory must be private")
    return PROOF_DIRECTORY / (reference + ".json")


def current_boot():
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
    if not REFERENCE.fullmatch(boot):
        raise ValueError("Invalid boot identity")
    return boot


def persisted_proof(reference):
    path = proof_path(reference)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_size > 2048):
            raise PermissionError("Untrusted backup proof")
        record = json.loads(source.read(2049))
    if (not isinstance(record, dict) or set(record) != {"schema", "boot", "proof"}
            or type(record["schema"]) is not int or record["schema"] != 1
            or not isinstance(record["boot"], str) or not REFERENCE.fullmatch(record["boot"])):
        raise ValueError("Invalid backup proof record")
    proof = record["proof"]
    if (not isinstance(proof, dict) or not isinstance(proof.get("invocation"), str)
            or not REFERENCE.fullmatch(proof["invocation"])
            or type(proof.get("checked_at")) is not int
            or not 0 <= int(time.time()) - proof["checked_at"] <= 7 * 86400):
        raise ValueError("Backup proof expired or invalid")
    # Reuse the exact schema validator; the root record contains only evidence
    # already independently verified from the original systemd invocation.
    uid = pwd.getpwnam("josh").pw_uid
    row = {"_SYSTEMD_UNIT":unit_name(reference), "_SYSTEMD_INVOCATION_ID":proof["invocation"],
           "_UID":str(uid), "_BOOT_ID":record["boot"], "MESSAGE":PREFIX+json.dumps(proof)}
    if read_receipt([row], reference, proof["invocation"], unit_name(reference), uid,
                    record["boot"], proof["checked_at"]) != proof:
        raise ValueError("Invalid persisted backup receipt")
    return record


def persist_completed(reference, proof):
    # Called only after completed() independently verified the exact worker.
    target = proof_path(reference)
    record = {"schema":1, "boot":current_boot(), "proof":proof}
    existing = persisted_proof(reference)
    if existing is not None:
        if existing != record:
            raise RuntimeError("Conflicting backup proof")
        return
    fd, name = tempfile.mkstemp(prefix=".verified-", dir=PROOF_DIRECTORY)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(record, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        # No replacement of a previously committed proof.
        os.link(name, target)
        os.unlink(name)
        directory_fd = os.open(PROOF_DIRECTORY, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    if persisted_proof(reference) != record:
        raise RuntimeError("Backup proof could not be verified")


def cleanup_verified(coordinator, adapters, reference):
    """Stop only the exact verified, idle terminal invocation; never replay."""
    receipt = coordinator.receipt(adapters.request_id("backup", reference))
    if receipt != {"kind":"backup", "state":"succeeded", "reference":reference}:
        return False
    record = persisted_proof(reference)
    if record is None or record["boot"] != current_boot():
        return False
    unit = unit_name(reference)
    state = properties(unit)
    if (state["ActiveState"] != "active" or state["SubState"] != "exited"
            or state["InvocationID"] != record["proof"]["invocation"]
            or state["FragmentPath"] != template_for(reference) or state["DropInPaths"]
            or state["User"] != "josh" or state["Result"] != "success"
            or not worker_idle(unit, state)):
        return False
    run("/usr/bin/systemctl", "stop", unit)
    return True


def is_root():
    return os.geteuid() == 0


def terminated(reference):
    """This exact worker failed or no longer exists, with nothing left running.

    A successful exit that still lacks proof (active/exited) is not included;
    it stays held so the proof can still be reconciled. Callers hold the coordinator guard, so no supervisor can be about to start
    it. A backup only reads sources and writes a new snapshot or archive, so a
    worker that has ended without proof leaves nothing to restore. It is
    released as "recovered", never recorded as success and never replayed.
    """
    unit = unit_name(reference)
    state = properties(unit)
    return state["ActiveState"] in ("failed", "inactive") and worker_idle(unit, state)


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
                or initial["User"] != "josh" or initial["FragmentPath"] != template_for(reference)
                or initial["DropInPaths"] or not worker_idle(unit, initial)):
            operation.cancel_before_start()
            raise RuntimeError("Backup worker is not a new idle invocation")
        operation.start()
        try:
            run("/usr/bin/systemctl", "start", unit, timeout=7260)
            proof = completed(reference)
            if proof is None:
                raise RuntimeError("Backup completion could not be verified")
            persist_completed(reference, proof)
        except Exception:
            # A finished failure must not block every later backup. An
            # unfinished or unreadable worker stays held.
            try:
                if terminated(reference):
                    operation.finish_recovered()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                pass
            raise
        operation.finish_verified()
    # Cleanup cannot change the already verified result. Preserve the root
    # proof for reconciliation if stopping a terminal unit fails.
    try:
        cleanup_verified(coordinator, adapters, reference)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    return {"ok": True, "status": "verified"}


def recover(reference):
    """Recover only a verified worker; never restart it.

    Cross-boot recovery requires a root proof committed before loss of the
    supervisor. Without it, previous-boot journal output alone is insufficient.
    """
    record = persisted_proof(reference)
    if record is not None:
        state = properties(unit_name(reference))
        if not worker_idle(unit_name(reference), state):
            return None
        if record["boot"] != current_boot():
            # No old terminal invocation survives a boot. A new invocation
            # for this unique reference is a conflict, not success.
            if state["ActiveState"] != "inactive" or state["InvocationID"] not in ("", "0"*32):
                return None
        elif not ((state["ActiveState"] == "inactive" and state["InvocationID"] in ("", "0"*32))
                  or (state["ActiveState"] == "active" and state["SubState"] == "exited"
                      and state["Result"] == "success"
                      and state["InvocationID"] == record["proof"]["invocation"]
                      and state["FragmentPath"] == template_for(reference) and not state["DropInPaths"]
                      and state["User"] == "josh")):
            return None
        return "succeeded"
    proof = completed(reference)
    if proof is None:
        return "recovered" if terminated(reference) else None
    persist_completed(reference, proof)
    return "succeeded"


def release_ended(coordinator, blocked):
    """Before a new attempt, close an earlier backup whose worker has ended."""
    try:
        coordinator.recover_verified({"backup": recover}, only_kind="backup")
    except (blocked, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass  # Still busy or unprovable: normal admission will defer.


def trusted_module(filename):
    path=Path(__file__).resolve().with_name(filename)
    for item in (path,path.parent):
        info=item.lstat()
        expected=stat.S_ISREG if item==path else stat.S_ISDIR
        if (not expected(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022
                or (item==path and info.st_nlink!=1)):
            raise PermissionError("Maintenance source is not trusted")
    return runpy.run_path(str(path))


def run_monitoring(coordinator, adapters, blocked, kind, now, publish, worker=supervise):
    """One daily attempt, with a truthful notice even when admission fails."""
    reference = monitoring_reference(kind, now)
    day = now.astimezone(ZoneInfo("America/Phoenix")).date().isoformat()
    filename = "monitoring-copy.json" if kind == "monitor-copy-" else "monitoring-verify.json"

    def notice(status):
        publish(day, status, filename=filename)

    try:
        receipt = coordinator.receipt(adapters.request_id("backup", reference))
        if receipt is not None:
            if receipt != {"kind":"backup","state":"succeeded","reference":reference}:
                notice("review_required")
                return {"ok":False,"status":"review_required"}
            notice("verified")
            return {"ok":True,"status":"verified"}
        if coordinator.status()["state"] != "ready":
            notice("deferred")
            return {"ok":False,"status":"deferred"}
        notice("attempting")
        result = worker(coordinator, adapters, reference)
        if result.get("status") != "verified":
            notice("not_verified")
            return {"ok":False,"status":"not_verified"}
        notice("verified")
        return result
    except blocked:
        notice("deferred")
        return {"ok":False,"status":"deferred"}
    except Exception:
        notice("not_verified")
        raise


def main():
    if not is_root() or sys.argv[1:] not in ([],["--scheduled"],["--retry"],["--recover"],["--monitoring-copy"],["--monitoring-verify"],["--manual-source"]):
        return 1
    try:
        from types import SimpleNamespace
        core=trusted_module("asr-maintenance-coordinator.py")
        adapters=SimpleNamespace(request_id=trusted_module("asr-maintenance-adapters.py")["request_id"])
        coordinator=core["Coordinator"]()
        if sys.argv[1:] == ["--recover"]:
            references = []
            def reconcile(reference):
                result = recover(reference)
                if result == "succeeded":
                    references.append(reference)
                return result
            result = {"ok": True, "status": coordinator.recover_verified(
                {"backup": reconcile}, only_kind="backup")}
            for reference in references:
                try:
                    cleanup_verified(coordinator, adapters, reference)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    pass
            print(json.dumps(result, separators=(",", ":")))
            return 0
        release_ended(coordinator, core["Blocked"])
        if sys.argv[1:] == ["--manual-source"]:
            invocation = os.environ.get("INVOCATION_ID", "")
            if not REFERENCE.fullmatch(invocation):
                raise ValueError("Manual backup requires the fixed system-manager service")
            result = supervise(coordinator, adapters, MANUAL_PREFIX + invocation)
        elif sys.argv[1:] in (["--monitoring-copy"], ["--monitoring-verify"]):
            kind = "monitor-copy-" if sys.argv[1] == "--monitoring-copy" else "monitor-verify-"
            schedule=trusted_module("asr-maintenance-backup-schedule.py")
            result=run_monitoring(coordinator,adapters,core["Blocked"],kind,
                                  dt.datetime.now(dt.timezone.utc),schedule["publish_notice"])
        elif sys.argv[1:]:
            schedule=trusted_module("asr-maintenance-backup-schedule.py")
            policy=schedule["Schedule"]("/var/lib/asr-maintenance-schedule")
            mode="scheduled" if sys.argv[1]=="--scheduled" else "retry"
            result=policy.tick(dt.datetime.now(dt.timezone.utc),mode,coordinator,adapters,core["Blocked"],supervise,notify=schedule["publish_notice"])
        else:
            reference=os.environ.get("INVOCATION_ID","")
            result=supervise(coordinator,adapters,reference)
        if result.get("status") == "verified":
            # A verified run supersedes earlier failed workers of its kind, as
            # the replaced single user unit did; their journal is retained.
            kinds = {"--monitoring-copy": "monitoring-copy", "--monitoring-verify": "monitoring-verify"}
            names = ([kinds[sys.argv[1]]] if sys.argv[1:] and sys.argv[1] in kinds
                     else ["encrypted-backup", "manual-source"])
            try:
                run("/usr/bin/systemctl", "reset-failed",
                    *("asr-maintenance-" + name + "@*.service" for name in names))
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        print(json.dumps(result,separators=(",",":")))
        return 0 if result.get("status") in {"verified","already_checked","not_scheduled","outside_window"} else 1
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
        # Keep the old backup result and notices truthful; never silently
        # treat deferral or uncertain completion as success.
        print('{"ok":false,"status":"not_verified"}')
        return 1


if __name__=="__main__":
    raise SystemExit(main())
