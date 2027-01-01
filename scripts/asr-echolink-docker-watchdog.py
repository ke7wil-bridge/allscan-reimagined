#!/usr/bin/env python3
"""Brings the 641890 EchoLink identity service back after it fails (Josh, 2027-01-01).

Intentional stops leave the unit inactive, not failed, and are left alone.
"""
import os
import subprocess
from pathlib import Path

UNIT = "allscan-reimagined-echolink-docker-641890.service"


def main() -> None:
    directory = Path(os.environ.get("ASR_ECHOLINK_DIR", "/etc/asr-talker-authority"))
    hold = Path(os.environ.get(
        "ASR_ECHOLINK_HOLD", "/var/lib/allscan-reimagined/container-updates/641890-authority-hold.json"))
    flag = directory / "echolink-docker-service-641890-enabled"
    # Remembers a failure across a reboot, until the service is seen running again.
    retry = directory / "echolink-docker-service-641890-retry"

    def run(*command: str, check: bool = True) -> str:
        return subprocess.run(command, capture_output=True, text=True, check=check, timeout=30).stdout.strip()

    state = run("systemctl", "show", UNIT, "--property=ActiveState", "--value")
    if state == "active":
        retry.unlink(missing_ok=True)
        return
    if state == "failed":
        retry.touch()
    elif state != "inactive" or not retry.exists():
        return
    if run("systemctl", "is-enabled", UNIT, check=False) != "enabled" or hold.exists():
        return
    if subprocess.run(["docker", "exec", "allstarlink3", "/usr/sbin/asterisk", "-rx", "core show uptime"],
                      capture_output=True, check=False, timeout=20).returncode:
        return
    pending = flag.with_name(flag.name + ".new")
    pending.write_text("1\n")
    pending.chmod(0o644)
    pending.replace(flag)
    print("EchoLink identity service had failed; starting it again")
    run("systemctl", "reset-failed", UNIT, check=False)
    run("systemctl", "start", UNIT)


if __name__ == "__main__":
    main()
