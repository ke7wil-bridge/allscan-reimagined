#!/usr/bin/env python3
"""Constrained systemctl adapter used only inside the root host broker."""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVICE = re.compile(r"(?:allscan-reimagined-m17-bridge@[a-z][a-z0-9_-]{1,31}|asr-dmr-(?:vocoder|mmdvm|analog|admin)-[a-z][a-z0-9_-]{1,31}|(?:p25gateway|nxdngateway|ysfgateway|dstargateway|mmdvm-bridge|analog-bridge|md380-emu|asr-mqtt|asr-ambe)-[a-z][a-z0-9_-]{1,31})\.service")

# Read-only status of the isolated Zello unit (#891); never valid for start/stop.
SERVICE_READ = re.compile(SERVICE.pattern + r"|allscan-reimagined-zello-isolated\.service")


def backend():
    spec = importlib.util.spec_from_file_location("asr_backend_systemctl", HERE / "asr-provisioning-backend.py")
    if not spec or not spec.loader:
        raise RuntimeError("backend unavailable")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module


def allowed_runtime_operation(args: list[str]) -> bool:
    # Only the internal root adapter accepts multi-unit mode transactions.
    # The externally exposed broker service-status program remains read-only.
    if len(args) >= 4 and args[0] in {"enable", "disable"} and args[1] == "--now":
        units = args[2:]
        if len(units) > 5 or len(set(units)) != len(units):
            return False
        if not all(SERVICE.fullmatch(unit) for unit in units):
            return False
        # Every unit must belong to one bridge. Different bridge IDs cannot
        # be combined, nor can a DMR/M17 family be mixed with digital units.
        parts = [re.fullmatch(
            r"(asr-dmr-(?:vocoder|mmdvm|analog|admin)|p25gateway|nxdngateway|ysfgateway|mmdvm-bridge|analog-bridge|md380-emu|asr-mqtt)-([a-z][a-z0-9_-]{1,31})\.service",
            unit,
        ) for unit in units]
        if not all(parts) or len({part.group(2) for part in parts}) != 1:
            return False
        kinds = {part.group(1) for part in parts}
        if any(kind.startswith("asr-dmr-") for kind in kinds):
            return all(kind.startswith("asr-dmr-") for kind in kinds)
        return len(kinds & {"p25gateway", "nxdngateway", "ysfgateway"}) <= 1
    verbs = {"enable", "start", "restart", "disable", "is-active", "is-enabled", "reset-failed"}
    filtered = [arg for arg in args if arg not in {"--now", "--quiet"}]
    return len(filtered) == 2 and filtered[0] in verbs and SERVICE.fullmatch(filtered[1]) is not None


def batch_show_command(args: list[str]) -> list[str] | None:
    """Bounded read-only operation; no caller-supplied systemctl options."""
    if args[:1] != ["show-batch"]:
        return None
    units = args[1:]
    if not (2 <= len(units) <= 8 and len(set(units)) == len(units)
            and all(SERVICE_READ.fullmatch(unit) for unit in units)):
        raise ValueError("invalid service status batch")
    return ["/usr/bin/systemctl", "show", "--no-pager",
            "-p", "Id", "-p", "ActiveState", "-p", "NRestarts",
            "-p", "ActiveEnterTimestampMonotonic", "--", *units]


def main() -> int:
    args = sys.argv[1:]
    profile = backend().load_profile()
    if profile is None:
        raise SystemExit("container profile unavailable")
    try:
        batch = batch_show_command(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if batch is not None:
        return subprocess.run(batch).returncode
    if args == ["restart", "asterisk.service"]:
        return subprocess.run(["/usr/bin/docker", "restart", profile.asterisk_container]).returncode
    if args == ["daemon-reload"]:
        return subprocess.run(["/usr/bin/systemctl", *args]).returncode
    show_properties = [
        "-p", "ActiveState", "-p", "NRestarts",
        "-p", "ActiveEnterTimestampMonotonic",
    ]
    if (len(args) == 9 and args[0] == "show" and SERVICE_READ.fullmatch(args[1])
            and args[2] == "--no-pager" and args[3:] == show_properties):
        return subprocess.run(["/usr/bin/systemctl", *args]).returncode
    # The bridge installers confirm that a failed new unit stopped.
    if (len(args) == 5 and args[:4] == ["show", "-p", "ActiveState", "--value"]
            and SERVICE.fullmatch(args[4])):
        return subprocess.run(["/usr/bin/systemctl", *args]).returncode
    if not allowed_runtime_operation(args):
        raise SystemExit("systemctl operation is not allowed")
    return subprocess.run(["/usr/bin/systemctl", *args]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
