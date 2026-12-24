#!/usr/bin/env python3
"""Restart only owned bridge units after the Asterisk netns is replaced."""
from __future__ import annotations

import importlib.util
import argparse
import json
import os
import re
import subprocess
import sys
import stat
import runpy
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = Path("/var/lib/allscan-reimagined/container-asterisk-state.json")
INSTALLATIONS = Path("/var/lib/allscan-reimagined/bridge-setup/installations")
BRIDGE_ID = re.compile(r"[a-z][a-z0-9_-]{1,31}")


def backend():
    spec = importlib.util.spec_from_file_location("asr_backend_recovery", HERE / "asr-provisioning-backend.py")
    if not spec or not spec.loader:
        raise RuntimeError("backend unavailable")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module


def recover_standard_links(profile) -> dict:
    spec = importlib.util.spec_from_file_location("asr_container_timer_standard_link", HERE / "asr-container-standard-link.py")
    if not spec or not spec.loader:
        raise RuntimeError("Standard Bridge recovery module unavailable")
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name] = module; spec.loader.exec_module(module)
    return module.recover_periodic(profile)


def expected_units(record: dict) -> list[str]:
    bridge_id = record.get("bridgeId")
    bridge_type = record.get("bridgeType")
    if not isinstance(bridge_id, str) or not BRIDGE_ID.fullmatch(bridge_id):
        return []
    if bridge_type == "dmr":
        expected = [f"asr-dmr-{part}-{bridge_id}.service" for part in ("vocoder", "mmdvm", "analog", "admin")]
    elif bridge_type == "m17":
        if record.get("qualificationRequired") is True:
            return []
        expected = [f"allscan-reimagined-m17-bridge@{bridge_id}.service"]
    elif bridge_type in {"p25", "nxdn", "ysf"}:
        expected = [] if bridge_type == "p25" else [f"md380-emu-{bridge_id}.service"]
        if bridge_type in {"p25", "nxdn"}:
            expected.append(f"asr-mqtt-{bridge_id}.service")
        expected += [f"{bridge_type}gateway-{bridge_id}.service",
                     f"mmdvm-bridge-{bridge_id}.service",
                     f"analog-bridge-{bridge_id}.service"]
    elif bridge_type == "dstar":
        # The USB AMBE stick server takes the software vocoder's place.
        expected = [f"asr-ambe-{bridge_id}.service", f"dstargateway-{bridge_id}.service",
                    f"mmdvm-bridge-{bridge_id}.service", f"analog-bridge-{bridge_id}.service"]
    else:
        return []
    recorded = record.get("services")
    if recorded is None and len(expected) == 1:
        recorded = [record.get("service")]
    if bridge_type == "m17" and recorded == [None]:
        recorded = expected
    return expected if isinstance(recorded, list) and (
        recorded == expected or set(recorded) == set(expected)
    ) else []


def owned_units() -> list[str]:
    if not INSTALLATIONS.is_dir() or INSTALLATIONS.is_symlink():
        return []
    directory = INSTALLATIONS.stat()
    if directory.st_uid != 0 or directory.st_mode & 0o022:
        return []
    result: list[str] = []
    for path in sorted(INSTALLATIONS.glob("*.json")):
        if path.is_symlink() or not BRIDGE_ID.fullmatch(path.stem):
            continue
        info = path.stat()
        if info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022:
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            result.extend(expected_units(record))
    return result


def recovery_units(profile) -> list[str]:
    """Exclude every inactive member of the mutually exclusive Net Bridge."""
    units = owned_units()
    try:
        config = json.loads((profile.asr_config / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    active_mode = str(config.get("netBridgeMode", "")).lower()
    # Each DMR network is its own Net mode; only the selected one may run.
    dmr_net = [bridge for bridge in config.get("bridges", [])
               if isinstance(bridge, dict) and bridge.get("cardType") == "dmr_net"]
    network = str(config.get("netBridgeDmrNetwork") or ("tgif" if len(dmr_net) > 1 else "")).lower()

    def selected(bridge: dict) -> bool:
        return (str(bridge.get("mode", "")).lower() == active_mode
                and (bridge.get("cardType") != "dmr_net" or not network
                     or str(bridge.get("dmrNetwork") or "tgif").lower() == network))

    inactive_ids = {
        str(bridge.get("id")) for bridge in config.get("bridges", [])
        if isinstance(bridge, dict)
        and bridge.get("cardType") in {"dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"}
        and not selected(bridge)
        and BRIDGE_ID.fullmatch(str(bridge.get("id", "")))
    }
    return [unit for unit in units if not any(
        unit.endswith(f"-{bridge_id}.service") or unit.endswith(f"@{bridge_id}.service")
        for bridge_id in inactive_ids
    )]


def m17_in_current_namespace(unit: str, container_pid: int, *, execute=subprocess.run,
                             proc_root: Path = Path("/proc")) -> bool:
    """Avoid restarting a connector that already joined the new namespace.

    On cold boot systemd may launch M17 before the recovery timer runs.
    A previous container identity alone does not prove this process is stale.
    Unknown or disappearing process evidence retains normal recovery behavior.
    """
    if not re.fullmatch(r"allscan-reimagined-m17-bridge@[a-z][a-z0-9_-]{1,31}\.service", unit):
        return False
    try:
        result = execute(["/usr/bin/systemctl", "show", unit, "-p", "MainPID", "--value"],
                         capture_output=True, text=True, timeout=3, check=False)
        pid = int(result.stdout.strip())
        if result.returncode or pid < 2 or container_pid < 2:
            return False
        return os.path.samestat((proc_root / str(pid) / "ns/net").stat(),
                               (proc_root / str(container_pid) / "ns/net").stat())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def container_identity(name: str) -> dict:
    result = subprocess.run(
        ["/usr/bin/docker", "inspect", "--format", "{{json .State}}", name],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise RuntimeError("Asterisk container is unavailable")
    state = json.loads(result.stdout)
    if state.get("Running") is not True or int(state.get("Pid", 0)) < 2:
        raise RuntimeError("Asterisk container is not running")
    return {"pid": int(state["Pid"]), "startedAt": str(state.get("StartedAt", ""))}


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(temporary, 0o600); os.replace(temporary, path)


def main() -> int:
    # The timer retains its existing 15-second cadence. On an enrolled host,
    # idempotent runtime repair shares exclusion without writing a receipt
    # every tick. No enrollment flag is accepted from the caller.
    marker = Path("/etc/asr-maintenance/maintenance-writers-enrolled")
    if not os.path.lexists(marker):
        return repair_main()
    try:
        path = HERE / "asr-maintenance-writer.py"
        for item in (path, *path.parents):
            info = item.lstat()
            expected = stat.S_ISREG if item == path else stat.S_ISDIR
            if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise RuntimeError("Untrusted maintenance module")
        writer = runpy.run_path(str(path))
        if not writer["enrolled"]():
            raise RuntimeError("Maintenance enrollment changed")
        if sys.argv[1:]:
            raise RuntimeError("Explicit host reapply is not enrolled")
        coordinator = writer["trusted_core"]()
        with coordinator.routine_exclusion():
            return repair_main()
    except (OSError, RuntimeError, ValueError) as exc:
        # Contention is an expected deferral, not a service failure flood.
        if str(exc) in ("Another maintenance operation is in progress.",
                        "Maintenance recovery is pending; routine repair deferred."):
            print(json.dumps({"ok":True,"deferred":"host maintenance"}))
            return 0
        print(json.dumps({"ok":False,"error":"Maintenance repair admission unavailable"}))
        return 1


def repair_main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--restart-owned", action="store_true",
                        help="restart recorded ASR bridge units during an explicit host reapply")
    args = parser.parse_args()
    profile = backend().load_profile()
    if profile is None:
        raise SystemExit("container profile unavailable")
    backend().validate_active_profile(profile)
    # /run is volatile; restore watcher inputs even when the Asterisk identity is unchanged.
    backend().refresh_watch_snapshots(profile)
    current = container_identity(profile.asterisk_container)
    try:
        previous = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    changed = bool(previous and previous != current)
    if args.restart_owned or changed:
        units = recovery_units(profile)
        if changed and not args.restart_owned:
            units = [unit for unit in units if not m17_in_current_namespace(unit, current["pid"])]
        if units:
            # Submit one transaction so dependency restarts are coalesced.
            subprocess.run(["/usr/bin/systemctl", "try-restart", *units], check=True)
    atomic_json(STATE, current)
    # Explicit host installation/reapply may already own the update lock.
    # The ordinary timer handles links after that transaction completes.
    standard = {"deferred": "explicit host reapply"}
    if not args.restart_owned:
        try:
            standard = recover_standard_links(profile)
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            standard = {"deferred": str(exc)[:240]}
    print(json.dumps({"ok": True, "changed": changed,
                      "explicitRestart": args.restart_owned,
                      "ownedUnits": owned_units(), "recoveryUnits": recovery_units(profile),
                      "standardLinkRecovery": standard}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
