#!/usr/bin/env python3
"""Updater refreshes the staged Zello runtime files only where they exist (#891)."""
import os
import runpy
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
up = runpy.run_path(str(HERE / "asr-container-updater.py"))
g = up["host_inventory"].__globals__

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    host, control, zdir = root / "libexec", root / "sbin", root / "libexec" / "zello-isolated"
    for d in (host, control, zdir, host / "bridge-relays"):
        d.mkdir(parents=True, mode=0o755)
    g.update(HOST_DEST=host, CONTROL_DEST=control, ZELLO_DIR=zdir,
             refresh_host_activity_publisher=lambda: None, refresh_bridge_proxies=lambda *a, **k: [])
    names = up["ZELLO_NAMES"]
    inv = up["host_inventory"](zello_names=names)
    assert all(inv[n][1].parent == zdir for n in names)
    assert inv["zello-isolated.allscan-reimagined-zello-isolated.service"][2] == 0o644
    staged = root / "stage"
    (staged / "scripts" / "systemd").mkdir(parents=True)
    # Older release: no Zello files -> pruned, nothing else affected.
    for key, (relative, _, _) in inv.items():
        if not key.startswith("zello-isolated."):
            p = staged / relative.removeprefix("payload/")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x = 1\n")
    older = dict(inv)
    payload = up["host_payload"](staged, older, local_checkout=True)
    assert not any(k.startswith("zello-isolated.") for k in older) and set(payload) == set(older)
    # Newer release: Zello files refreshed, backed up and restorable.
    inv = up["host_inventory"](zello_names=names)
    for key, (relative, _, _) in inv.items():
        if key.startswith("zello-isolated."):
            # The real unit file is not Python; it must still pass (#891).
            content = (HERE / "systemd" / up["ZELLO_UNIT"]).read_text() if key.endswith(".service") else "x = 2\n"
            (staged / relative.removeprefix("payload/")).write_text(content)
    for key, (_, target, _) in inv.items():
        if key.startswith("zello-isolated."):
            target.write_text("x = 1\n")
            os.chmod(target, 0o700)
    payload = up["host_payload"](staged, inv, local_checkout=True)
    backup = root / "backup"
    backup.mkdir(mode=0o700)
    up["backup_host_helpers"](backup, inv)
    up["install_host_helpers"](payload, inv)
    egress = zdir / "asr-zello-egress.py"
    assert egress.read_text() == "x = 2\n"
    up["restore_host_helpers"](backup)
    assert egress.read_text() == "x = 1\n"
    # Hosts that never ran the root host install keep no Zello inventory.
    g["ZELLO_DIR"] = root / "absent"
    assert not any(k.startswith("zello-isolated.") for k in up["release_inventory"](HERE.parent, local_checkout=True))
print("Zello updater refresh: older-release prune, newer-release refresh, backup and restore PASS")
