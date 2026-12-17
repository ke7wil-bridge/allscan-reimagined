#!/usr/bin/python3 -I
"""Install an inert root-owned qualification tree, never production services.

The fixed destination is a new directory under /opt. No canonical coordinator
state, systemd units, timers, updater, or radio configuration is changed.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[2]
DEST = Path("/opt/asr-maintenance-568-qualification-v3")
MODULES = (
    "asr-maintenance-coordinator.py",
    "asr-maintenance-adapters.py",
    "asr-maintenance-backup-schedule.py",
    "asr-maintenance-backup-supervisor.py",
    "asr-maintenance-reboot-proof.py",
    "asr-maintenance-status.py",
    "asr-maintenance-coordinator-self-test.py",
    "asr-maintenance-adapters-self-test.py",
    "asr-maintenance-interactive-backup.py",
    "asr-maintenance-interactive-self-test.py",
    "asr-maintenance-writer.py",
    "asr-maintenance-writer-self-test.py",
    "asr-maintenance-apt.py",
    "asr-maintenance-apt-self-test.py",
    "asr-maintenance-m17-proof.py",
    "asr-maintenance-m17-proof-self-test.py",
    "asr-maintenance-m17-adapter.py",
    "asr-maintenance-m17-adapter-self-test.py",
    "asr-m17-bridge-control.py",
    "asr-m17-usrp-connector.py",
    "asr-net-bridge-mode-control.py",
    "asr-bridge-setup-helper.py",
    "asr-bridge-lifecycle.py",
    "asr-rollback.py",
    "asr-container-host-broker.py",
    "asr-container-host-install.py",
    "asr-container-updater.py",
    "asr-container-bridge-recovery.py",
    "asr-beacon-automatic-update.py",
    # Exact reviewed source files used by the read-only authority tests.
    "asr-echolink-session-identity.py",
    "asr-echolink-docker-transport.py",
    "asr-echolink-docker-feed-writer.py",
    "asr-echolink-docker-service.py",
)
FIXTURES = ("qualify-systemd-fixture.py", "qualify-crash-recovery.py",
            "qualify-interactive-fixture.py")
# Systemd candidates are staged only as reference files, outside its unit path.
UNITS = (
    "asr-maintenance-backup-retry.service",
    "asr-maintenance-backup-retry.timer",
    "asr-maintenance-backup-supervisor.service",
    "asr-maintenance-encrypted-backup@.service",
    "asr-maintenance-reboot-recovery.service",
    "asr-maintenance-reboot-recovery.timer",
    "asr-maintenance-monitoring-copy.service",
    "asr-maintenance-monitoring-copy.timer",
    "asr-maintenance-monitoring-copy@.service",
    "asr-maintenance-monitoring-verify.service",
    "asr-maintenance-monitoring-verify.timer",
    "asr-maintenance-monitoring-verify@.service",
    "asr-maintenance-manual-source.service",
    "asr-maintenance-manual-source@.service",
    "apt-daily.service.d/95-asr-maintenance.conf",
    "apt-daily-upgrade.service.d/95-asr-maintenance.conf",
    "allscan-reimagined-beacon-runtime-update.service.d/95-asr-maintenance.conf",
)
FILES = tuple("scripts/" + name for name in MODULES) + tuple(
    "ops/maintenance-coordinator/" + name for name in FIXTURES + UNITS) + (
    "ops/talker-authority/allscan-reimagined-echolink-docker-641890.service",
)


def secure(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or (not directory and info.st_nlink != 1)):
        raise PermissionError("Unsafe staged path: " + str(path))


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise PermissionError("Explicit authorized root execution required")
    for parent in DEST.parents:
        secure(parent, True)
    if os.path.lexists(DEST):
        raise FileExistsError("Qualification destination already exists; do not overwrite")
    # Read the exact reviewed source files before creating the destination.
    content = {}
    for name in FILES:
        source = SOURCE / name
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 2_000_000:
            raise ValueError("Invalid qualification source: " + name)
        content[name] = source.read_bytes()
    DEST.mkdir(mode=0o700)
    try:
        manifest = {}
        for name, data in content.items():
            path = DEST / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            secure(path)
            digest = hashlib.sha256(data).hexdigest()
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise RuntimeError("Staged digest mismatch")
            manifest[name] = digest
        fd = os.open(DEST / "manifest.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(manifest, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        # Include nested reference-only systemd drop-in directories.
        directories = {DEST, DEST.parent}
        for name in FILES:
            directories.update(parent for parent in (DEST / name).parents
                               if parent == DEST or DEST in parent.parents)
        for path in sorted(directories, key=lambda item: (-len(item.parts), str(item))):
            secure(path, True)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        for name in ("asr-maintenance-coordinator-self-test.py", "asr-maintenance-adapters-self-test.py",
                     "asr-maintenance-interactive-self-test.py", "asr-maintenance-writer-self-test.py",
                     "asr-maintenance-apt-self-test.py", "asr-maintenance-m17-proof-self-test.py",
                     "asr-maintenance-m17-adapter-self-test.py"):
            subprocess.run([sys.executable, "-I", str(DEST / "scripts" / name)],
                           check=True, timeout=30)
        subprocess.run([sys.executable, "-I", str(DEST / "ops/maintenance-coordinator/qualify-crash-recovery.py")],
                       check=True, timeout=45)
        subprocess.run([sys.executable, "-I", str(DEST / "ops/maintenance-coordinator/qualify-systemd-fixture.py"), "--system"],
                       check=True, timeout=60)
        if all(os.isatty(fd) for fd in (0,1,2)):
            subprocess.run([sys.executable, "-I", str(DEST / "ops/maintenance-coordinator/qualify-interactive-fixture.py")],
                           check=True, timeout=60)
        else:
            print("Interactive PTY fixture: NOT RUN (requires a root terminal)")

    except Exception:
        # This newly created inert tree is the only directory we can remove.
        shutil.rmtree(DEST)
        raise
    print("Root-owned staged coordinator: PASS")
    print("Production units and schedules unchanged")
    print("Qualification directory:", DEST)


if __name__ == "__main__":
    main()
