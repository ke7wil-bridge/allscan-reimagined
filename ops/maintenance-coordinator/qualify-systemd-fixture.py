#!/usr/bin/python3 -I
"""Synthetic systemd worker qualification: no backup, install, reboot or radio work.

Default user-manager test is representative only. Explicit --system requires
root and tests the real system manager with a harmless transient josh worker.
Neither mode installs or enables a service. Run from reviewed source only.
"""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "supervisor", ROOT / "scripts/asr-maintenance-backup-supervisor.py")
SUPERVISOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SUPERVISOR)
WORKER = """import json,os,sys,time
reference=sys.argv[1]
stamp=int(time.time())
print('ASR_MAINTENANCE_RECEIPT '+json.dumps(dict(reference=reference,
    invocation=os.environ['INVOCATION_ID'],snapshot_id='a'*64,
    started_at=stamp,checked_at=stamp,ok=True,status='verified')),flush=True)
sys.exit(int(sys.argv[2]))
"""


def run(*args, check=True):
    result = subprocess.run(args, capture_output=True, text=True, timeout=15, check=check)
    if len(result.stdout) > 16384 or len(result.stderr) > 16384:
        raise RuntimeError("Oversized fixture output")
    return result


def qualify(system):
    mode = [] if system else ["--user"]
    uid = pwd.getpwnam("josh").pw_uid if system else os.getuid()
    ctl = ["/usr/bin/systemctl", *mode]
    journal_field = "_SYSTEMD_UNIT" if system else "_SYSTEMD_USER_UNIT"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
    for exit_code in (0, 17):
        reference = uuid.uuid4().hex
        unit = "asr568-qualification-" + reference + ".service"
        worker_options = ["--property=User=josh", "--property=Group=josh",
                          "--property=Slice=system.slice"] if system else []
        try:
            launch = run("/usr/bin/systemd-run", *mode, "--quiet", "--unit=" + unit,
                         "--property=Type=oneshot", "--property=RemainAfterExit=yes",
                         "--property=StandardOutput=journal", "--property=TimeoutStartSec=10s",
                         *worker_options, "/usr/bin/python3", "-I", "-c", WORKER,
                         reference, str(exit_code), check=False)
            fields = SUPERVISOR.FIELDS
            raw = run(*ctl, "show", unit, *("--property=" + key for key in fields)).stdout
            state = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
            if set(state) != set(fields):
                raise RuntimeError("Incomplete fixture state")
            inv = state["InvocationID"]
            if not re.fullmatch(r"[a-f0-9]{32}", inv):
                raise RuntimeError("Missing invocation identity")
            if exit_code:
                if launch.returncode == 0 or state["Result"] != "exit-code" or state["ExecMainStatus"] != str(exit_code):
                    raise RuntimeError("Failed worker did not fail closed")
                print("Nonzero worker exit: PASS")
                continue
            if (launch.returncode or state["ActiveState"] != "active" or state["SubState"] != "exited"
                    or state["Result"] != "success" or state["ExecMainCode"] != "1"
                    or state["ExecMainStatus"] != "0" or state["MainPID"] != "0"
                    or state["ControlPID"] != "0" or state["Job"]):
                raise RuntimeError("Unexpected completed worker state")
            if system:
                if state["User"] != "josh" or not SUPERVISOR.worker_idle(unit, state):
                    raise RuntimeError("System worker cgroup or account not verified")
            else:
                group = state["ControlGroup"]
                if group:
                    if not group.startswith("/user.slice/") or ".." in Path(group).parts:
                        raise RuntimeError("Unexpected user worker cgroup")
                    events = Path("/sys/fs/cgroup") / group.lstrip("/") / "cgroup.events"
                    if events.exists() and "populated 0" not in events.read_text().splitlines():
                        raise RuntimeError("User worker cgroup remains populated")
            rows = []
            for _ in range(3):
                # Bounded journal scope; allow short delivery lag.
                result = run("/usr/bin/journalctl", *mode, "--since=2 minutes ago",
                    "--no-pager", "--output=json", "--lines=2",
                    "--output-fields=MESSAGE," + journal_field + ",_SYSTEMD_INVOCATION_ID,_UID,_BOOT_ID",
                    "--grep=^ASR_MAINTENANCE_RECEIPT ", journal_field + "=" + unit,
                    "_SYSTEMD_INVOCATION_ID=" + inv, "_BOOT_ID=" + boot, check=False)
                rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
                if rows:
                    break
                time.sleep(.2)
            if not system:
                # Representative only: translate the user manager's trusted field
                # to exercise the same parser; not evidence of system-unit metadata.
                rows = [{**row, "_SYSTEMD_UNIT": row.get(journal_field)} for row in rows]
            proof = SUPERVISOR.read_receipt(rows, reference, inv, unit, uid, boot, int(time.time()))
            if proof is None:
                raise RuntimeError("Invocation-bound journal proof unavailable")
            print("Successful oneshot, exact invocation receipt and empty cgroup: PASS")
        finally:
            run(*ctl, "stop", unit, check=False)
            run(*ctl, "reset-failed", unit, check=False)
    print(("System" if system else "User") + " manager fixture qualification: PASS")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--system", action="store_true")
    args = parser.parse_args()
    if args.system != (os.geteuid() == 0):
        parser.error("Use --system only as an authorized root administrator; default requires non-root")
    qualify(args.system)


if __name__ == "__main__":
    main()
