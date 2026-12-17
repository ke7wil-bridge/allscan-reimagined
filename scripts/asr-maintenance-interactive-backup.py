#!/usr/bin/python3 -I
"""Candidate local administrator-only backup admission; no remote/API entry point.

The fixed existing user scripts retain their own local authorization and
verification. A lost or failed worker remains blocked for administrator
review. Cold archive creation is not a qualified archive restore.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import subprocess
import sys
import uuid

PROJECT = Path("/home/josh/repos/ke7wil-dev-control-center/scripts")
VOLUME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def trusted_core():
    path = Path(__file__).resolve().with_name("asr-maintenance-coordinator.py")
    for item in (path, *path.parents):
        info = item.lstat()
        expected = stat.S_ISREG if item == path else stat.S_ISDIR
        if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Untrusted coordinator path")
    return runpy.run_path(str(path))["Coordinator"]()


def worker_command(kind, names, confirmed):
    if kind in ("verify-vms", "verify-volumes"):
        if not confirmed or not names or not re.fullmatch(r"[a-f0-9]{64}", names[0]):
            raise ValueError("Explicit confirmation and exact full snapshot ID required")
        volumes = names[1:]
        if (kind == "verify-volumes") != bool(volumes) or len(volumes) > 32 or len(set(volumes)) != len(volumes):
            raise ValueError("Invalid restore verification selection")
        if any(not VOLUME.fullmatch(name) for name in volumes):
            raise ValueError("Invalid volume name")
        script = "verify-cold-vm-archive.py" if kind == "verify-vms" else "verify-cold-volume-archive.py"
        return ["/usr/bin/python3", str(PROJECT/script), *names]
    if kind == "credential":
        if names or not confirmed:
            raise ValueError("Local credential capture confirmation required")
        return ["/usr/bin/python3", str(PROJECT/"backup-credential-recovery.py"), "--locally-authorized"]
    if kind not in ("config","vms","volumes") or not confirmed:
        raise ValueError("Explicit cold backup confirmation required")
    if (kind == "volumes") != bool(names) or len(names) > 32 or len(set(names)) != len(names):
        raise ValueError("Invalid volume selection")
    if any(not VOLUME.fullmatch(name) for name in names):
        raise ValueError("Invalid volume name")
    return ["/usr/bin/python3", str(PROJECT/"backup-cold-recovery.py"), kind, *names, "--maintenance-confirmed"]


def execute(coordinator, kind, names, confirmed, *, run=subprocess.run):
    command = worker_command(kind, names, confirmed)
    request = str(uuid.uuid4())
    reference = "interactive-" + kind + "-" + request.replace("-", "")
    unit = "asr-maintenance-" + reference + ".service"
    # Root does not run backup code or receive repository credentials. The
    # transient PTY preserves the existing worker's local sudo/TTY checks.
    # No automatic restart or recovery from an unverified exit.
    argv = ["/usr/bin/systemd-run", "--quiet", "--pty", "--wait",
            "--unit="+unit, "--property=Type=exec", "--property=User=josh",
            "--property=Group=josh", "--property=Slice=system.slice",
            "--property=KillMode=control-group", "--property=Restart=no",
            "--property=RuntimeMaxSec=3h", "--property=UMask=0077",
            "--setenv=HOME=/home/josh", "--", *command]
    with coordinator.admit("backup", request, reference=reference) as op:
        op.start()
        result = run(argv, check=False, timeout=10860)
        if result.returncode != 0:
            raise RuntimeError("Interactive worker did not complete; maintenance requires review")
        # systemd-run --wait reports the service's terminal result. For cold
        # captures this means archive transfer and repository check only.
        # Refuse residual workers before releasing maintenance exclusion.
        status = run(["/usr/bin/systemctl","show",unit,"--property=ActiveState",
                      "--property=MainPID","--property=ControlPID","--property=Job",
                      "--property=ControlGroup"], check=True,capture_output=True,text=True,timeout=10)
        props = dict(line.split("=",1) for line in status.stdout.splitlines() if "=" in line)
        if (props.get("ActiveState") != "inactive" or props.get("MainPID") != "0"
                or props.get("ControlPID") != "0" or props.get("Job") != ""
                or props.get("ControlGroup") not in ("","/system.slice/"+unit)):
            raise RuntimeError("Interactive worker termination not verified")
        group = Path("/sys/fs/cgroup/system.slice") / unit
        try:
            if "populated 0" not in (group/"cgroup.events").read_text().splitlines():
                raise RuntimeError("Interactive worker still populated")
        except FileNotFoundError:
            if group.exists():
                raise RuntimeError("Interactive worker state unavailable")
        op.finish_verified()
    status = ("verified" if kind == "credential" else
              "archive_verified_startup_not_tested" if kind in ("verify-vms","verify-volumes") else
              "archive_created_restore_pending")
    return {"ok":True,"status":status}


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("kind", choices=["credential","config","vms","volumes","verify-vms","verify-volumes"])
    parser.add_argument("names", nargs="*")
    parser.add_argument("--locally-confirmed",action="store_true")
    args=parser.parse_args()
    if os.geteuid()!=0 or not all(os.isatty(fd) for fd in (0,1,2)):
        parser.error("Run only from an authorized interactive root terminal")
    if pwd.getpwnam("josh").pw_dir!="/home/josh":
        parser.error("Unexpected backup account")
    try:
        print(json.dumps(execute(trusted_core(),args.kind,args.names,args.locally_confirmed)))
        return 0
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as exc:
        print("Interactive backup not confirmed:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
