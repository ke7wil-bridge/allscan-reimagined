#!/usr/bin/python3 -I
"""Candidate admission for the existing distribution APT timer workers.

A completed receipt proves quiescent package maintenance, not that every
repository refreshed or every package upgraded. The distribution script
and its own logs retain their existing outcome semantics.
"""
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import uuid

UNITS = {"update": "apt-daily.service", "install": "apt-daily-upgrade.service"}
NAMESPACE = uuid.UUID("8d38fb18-1090-4603-a8b2-b33d81b44c37")
CGROUP = Path("/proc/self/cgroup")
CGROUP_ROOT = Path("/sys/fs/cgroup/system.slice")
INVOCATION = re.compile(r"[a-f0-9]{32}")


def identity(mode, invocation, group):
    if mode not in UNITS or not isinstance(invocation, str) or not INVOCATION.fullmatch(invocation):
        raise ValueError("Invalid scheduled package operation")
    if group.strip() != "0::/system.slice/" + UNITS[mode]:
        raise ValueError("Expected existing system-manager package service")
    ref = "apt-" + mode + "-" + invocation
    return str(uuid.uuid5(NAMESPACE, ref)), ref


def trusted_core():
    path = Path(__file__).resolve().with_name("asr-maintenance-coordinator.py")
    for item in (path, *path.parents):
        info = item.lstat()
        expected = stat.S_ISREG if item == path else stat.S_ISDIR
        if (not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or (item == path and info.st_nlink != 1)):
            raise PermissionError("Untrusted coordinator")
    return runpy.run_path(str(path))


def group_quiet(mode):
    group = CGROUP_ROOT / UNITS[mode]
    # The wrapper itself is still running. No descendant process or nested
    # cgroup may remain when we release exclusion.
    if any(item.is_dir() for item in group.iterdir()):
        return False
    pids = {int(pid) for pid in (group/"cgroup.procs").read_text().split()}
    return pids == {os.getpid()}


def audit(run):
    result = run(["/usr/bin/dpkg", "--audit"], check=False, capture_output=True,
                 text=True, timeout=60, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LANG":"C"})
    return result.returncode == 0 and not result.stdout.strip() and not result.stderr.strip()


def execute(coordinator, blocked, mode, invocation, group, *,
            run=subprocess.run, quiet=group_quiet):
    request, ref = identity(mode, invocation, group)
    started = False
    try:
        with coordinator.admit("system_maintenance", request, reference=ref) as op:
            if not quiet(mode) or not audit(run):
                op.cancel_before_start()
                return {"ok":False,"status":"package_review_required"}
            op.start()
            started = True
            # Preserve the distribution's existing apt configuration and
            # internal locks. No forced install, lock removal or auto-reboot.
            result = run(["/usr/lib/apt/apt.systemd.daily", mode], check=False,
                         timeout=4*3600)
            if result.returncode != 0 or not quiet(mode) or not audit(run) or not quiet(mode):
                raise RuntimeError("Package maintenance did not reach verified quiescence")
            op.finish_verified()
            return {"ok":True,"status":"maintenance_completed",
                    "packageUpgradeVerified":False}
    except blocked as exc:
        # Contention and replay do not start a package worker. Missing or
        # corrupt coordinator state is not a routine deferral.
        if started:
            raise
        if str(exc) in (
                "Another maintenance operation is in progress.",
                "An interrupted operation needs verification before maintenance can continue.",
                "This maintenance request was already recorded; it will not run again."):
            return {"ok":False,"status":"deferred"}
        raise


def main():
    if os.geteuid()!=0 or len(sys.argv)!=2 or sys.argv[1] not in UNITS:
        return 1
    try:
        core=trusted_core()
        result=execute(core["Coordinator"](),core["Blocked"],sys.argv[1],
                       os.environ.get("INVOCATION_ID",""),CGROUP.read_text())
        print(json.dumps(result,separators=(",",":")),flush=True)
        return 0 if result["status"] in ("maintenance_completed","deferred") else 1
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
        print('{"ok":false,"status":"package_review_required"}',flush=True)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
