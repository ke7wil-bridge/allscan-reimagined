#!/usr/bin/env python3
"""Record the DMR network profile on existing DMR bridges (#123).

Before #123 every ASR DMR bridge was TGIF and the bridge entry carried no
network profile.  This migration adds the explicit profile fields
(dmrNetwork, dmrNetworkLabel, dmrCapabilities, dmrNetworkSchema) so each DMR
bridge has its own network identity.  It changes nothing else: no runtime
file, unit, credential or Asterisk configuration is touched, and a
pre-existing dmrNetwork value is kept.

Exit status: 0 changed, 3 already current, 1 error.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = Path("/etc/allscan-reimagined/config.json")
BACKUPS = Path("/var/lib/allscan-reimagined/bridge-setup/backups")
UNCHANGED = 3


def planner():
    spec = importlib.util.spec_from_file_location("asr_dmr_network_migrate_plan", HERE / "asr-bridge-setup-dmr.py")
    if not spec or not spec.loader:
        raise RuntimeError("DMR planner is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def is_dmr(bridge: object) -> bool:
    if not isinstance(bridge, dict):
        return False
    mode = str(bridge.get("mode") or "").lower()
    return mode == "dmr" or str(bridge.get("cardType") or "") == "dmr_net"


def migrate_config(config: dict, plan=None) -> tuple[dict, list[str]]:
    """Return the migrated config and the IDs of the bridges that changed."""
    plan = plan or planner()
    changed: list[str] = []
    bridges = config.get("bridges")
    if not isinstance(bridges, list):
        return config, changed
    for bridge in bridges:
        if not is_dmr(bridge):
            continue
        network = plan.bridge_network(bridge)
        if network not in plan.NETWORKS:
            # Unknown value from a newer or hand-edited config: leave it.
            continue
        wanted = {"dmrNetwork": network, "dmrNetworkLabel": plan.network_label(network),
                  "dmrCapabilities": plan.network_capabilities(network),
                  "dmrNetworkSchema": plan.NETWORK_SCHEMA}
        if any(bridge.get(key) != value for key, value in wanted.items()):
            bridge.update(wanted)
            changed.append(str(bridge.get("id") or ""))
    return config, changed


def atomic_replace(path: Path, data: bytes) -> None:
    details = path.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), details.st_mode & 0o777)
            if os.geteuid() == 0:
                os.fchown(handle.fileno(), details.st_uid, details.st_gid)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def run(config_path: Path, backup_root: Path, check: bool = False) -> int:
    if config_path.is_symlink() or not config_path.is_file():
        return UNCHANGED
    original = config_path.read_bytes()
    config = json.loads(original)
    if not isinstance(config, dict):
        raise ValueError("ASR configuration is invalid")
    config, changed = migrate_config(config)
    if not changed:
        return UNCHANGED
    if check:
        print(json.dumps({"ok": True, "pending": changed}))
        return 0
    backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup = backup_root / f"{time.time_ns()}-dmr-network-migrate-config.json"
    backup.write_bytes(original)
    backup.chmod(0o600)
    atomic_replace(config_path, json.dumps(config, indent=2, sort_keys=True).encode() + b"\n")
    print(json.dumps({"ok": True, "migrated": changed, "backup": str(backup)}))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--backup-dir", type=Path, default=BACKUPS)
    parser.add_argument("--check", action="store_true", help="report pending changes without writing")
    args = parser.parse_args()
    try:
        return run(args.config, args.backup_dir, args.check)
    except (OSError, ValueError, RuntimeError) as error:
        print(f"DMR network migration failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
