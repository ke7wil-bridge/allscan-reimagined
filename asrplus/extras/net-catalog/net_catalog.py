#!/usr/bin/env python3
"""Publish only destination designators and names from ASR's installed host lists."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

CONFIG = Path("/etc/allscan-reimagined/config.json")
OUTPUT = Path("/run/asrplus/net-catalog.json")
MODES = ("dmr", "ysf", "p25", "nxdn", "m17")
PATHS = {
    "ysf": Path("/var/lib/allscan-reimagined/ysf-hosts/ysf_net-YSFHosts.txt"),
    "p25": Path("/opt/P25Gateway_p25_net/P25GatewayHosts.json"),
    "nxdn": Path("/opt/NXDNGateway_nxdn_net/NXDNGatewayHosts.json"),
    "m17": Path("/var/lib/allscan-reimagined/m17/M17Hosts.json"),
}
LIMIT = 4096


def read_catalog(path: Path) -> str:
    """A root-owned, not group or world writable regular file; otherwise empty."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or info.st_size > 4 * 1024 * 1024):
            return ""
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def fixed_destinations(config: dict) -> dict:
    """Destinations that a fixed (standard) bridge already uses."""
    out = {mode: set() for mode in MODES}
    for bridge in config.get("bridges", []):
        mode = bridge.get("mode")
        if mode not in out or bridge.get("cardType") != "standard":
            continue
        if mode == "m17":
            value = "%s %s" % (str(bridge.get("m17Reflector", "")).upper(), str(bridge.get("m17Module", "")).upper())
        else:
            value = str(bridge.get("fixedDestination", ""))
        if value.strip():
            out[mode].add(value)
    return out


def valid(mode: str, value: str) -> bool:
    if mode == "m17":
        return bool(re.fullmatch(r"M17-[A-Z0-9]{3} [A-Z]", value))
    if mode == "ysf":
        return bool(re.fullmatch(r"[0-9]{5}", value))
    if not re.fullmatch(r"[0-9]{1,5}", value) or not 11 <= int(value) <= 65534:
        return False
    return int(value) not in (20, 9999) and not (mode == "p25" and int(value) == 10999)


class Catalog:
    def __init__(self, config: dict):
        self.deny = fixed_destinations(config)
        self.modes = {mode: {} for mode in MODES}

    def add(self, mode: str, value: object, label: object) -> None:
        value = str(value).strip().upper()
        label = " ".join(str(label).split())[:80]
        if not label or not valid(mode, value) or value in self.deny[mode]:
            return
        if mode != "m17" and any(x.isdigit() and int(x) == int(value) for x in self.deny[mode]):
            return
        if len(self.modes[mode]) < LIMIT:
            self.modes[mode].setdefault(value, label)


def reflectors(text: str) -> list:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    rows = data.get("reflectors", []) if isinstance(data, dict) else []
    return [r for r in rows[:LIMIT] if isinstance(r, dict)] if isinstance(rows, list) else []


def add_m17(catalog: Catalog, row: dict) -> None:
    designator = str(row.get("designator", ""))
    modules, encrypted = row.get("modules", []), row.get("encrypted", [])
    if not isinstance(modules, list) or not isinstance(encrypted, list):
        return
    for module in modules[:26]:
        if isinstance(module, str) and module not in encrypted:
            catalog.add("m17", designator + " " + module, designator + " " + module)


def build(config: dict, texts: dict) -> dict:
    catalog = Catalog(config)
    for line in texts.get("ysf", "").splitlines():
        fields = line.split(";")
        if len(fields) >= 5:
            catalog.add("ysf", fields[0], fields[1])
    for mode in ("p25", "nxdn"):
        for row in reflectors(texts.get(mode, "")):
            catalog.add(mode, row.get("designator", ""), row.get("designator", ""))
    for row in reflectors(texts.get("m17", "")):
        add_m17(catalog, row)
    return {"schema": 1, "generated": int(time.time()),
            "modes": {mode: [{"value": v, "label": n} for v, n in rows.items()]
                      for mode, rows in catalog.modes.items()},
            "source": "Installed ASR host lists; M17 reflector data: DVRef (CC BY 4.0)."}


def main() -> int:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    payload = build(config, {mode: read_catalog(path) for mode, path in PATHS.items()})
    raw = json.dumps(payload, separators=(",", ":")).encode()
    if len(raw) > 512 * 1024:
        raise SystemExit("catalog too large")
    descriptor, temporary = tempfile.mkstemp(prefix=".net-catalog-", dir=OUTPUT.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(raw)
            os.fchmod(handle.fileno(), 0o644)  # public host list names; the web page may read it
        os.replace(temporary, OUTPUT)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print({mode: len(rows) for mode, rows in payload["modes"].items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
