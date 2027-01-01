#!/usr/bin/env python3
"""Keep ASL3 connect/disconnect voice announcements the way ASR Admin set them (#610).

app_rpt speaks "node NNNN connected", "disconnected", "connection failed",
"already connected" and "function complete" through VARCMD telemetry. That
playback is gated only by the node's telemetry mode, which rpt.conf sets with
`telemdefault` (0 off, 1 always on, 2 timed after commands) and which COP
33-35 can change at runtime while `telemdynamic` is yes. IDs and courtesy
tones are not affected by either setting.

ASR stores the operator's choice in config.json:

    "connectAnnouncements": {"main": "off" | "on" | "",
                             "bridges": "off" | "on" | ""}

"" (or a missing key) leaves rpt.conf alone. The main node defaults to "",
so an update never changes a hub the operator has not chosen for. Bridge
nodes default to "off". "off" writes telemdefault = 0 / telemdynamic = no
so a stray COP 33/35 cannot turn them back on; "on" writes the ASL3 stock
telemdefault = 2 / telemdynamic = yes.

Stanzas inside ASR-owned bridge blocks are never edited: those installers
already render telemdefault = 0 / telemdynamic = 0 and record digests of
their blocks. Runs from asr-reapply (after updates and settings saves).

Exit status: 0 changed, 3 already current, 1 error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CONFIG = Path("/etc/allscan-reimagined/config.json")
RPT = Path("/etc/asterisk/rpt.conf")
BACKUP_ROOT = Path("/var/lib/allscan-reimagined/announcement-backups")
KEEP_BACKUPS = 8
ASTERISK = "/usr/sbin/asterisk"
VALUES = {"off": ("0", "no"), "on": ("2", "yes")}
MARKERS = (
    (re.compile(r"^[ \t]*; BEGIN ASR BRIDGE "), re.compile(r"^[ \t]*; END ASR BRIDGE ")),
    (re.compile(r"^[ \t]*; ASR BRIDGE SETUP BEGIN "), re.compile(r"^[ \t]*; ASR BRIDGE SETUP END ")),
    (re.compile(r"^[ \t]*; ASR MANAGED BEGIN "), re.compile(r"^[ \t]*; ASR MANAGED END ")),
    # The Beacon planner owns its block exactly; never rewrite it (#867).
    (re.compile(r"^[ \t]*; >>> QSO One Beacon link"), re.compile(r"^[ \t]*; <<< QSO One Beacon link")),
)
HEADER = re.compile(r"^[ \t]*\[([0-9]{1,7})\]")
ANY_HEADER = re.compile(r"^[ \t]*\[")


def choice(value: object, default: str) -> str:
    text = str(value if value is not None else default).strip().lower()
    return text if text in VALUES else ""


def wanted_modes(config: dict) -> dict[str, str]:
    """Node number -> "off"/"on" for every node ASR should enforce."""
    settings = config.get("connectAnnouncements")
    settings = settings if isinstance(settings, dict) else {}
    result: dict[str, str] = {}
    bridge_mode = choice(settings.get("bridges"), "off")
    if bridge_mode:
        for bridge in config.get("bridges", []) or []:
            node = str(bridge.get("node") or "").strip() if isinstance(bridge, dict) else ""
            if re.fullmatch(r"[0-9]{1,7}", node):
                result[node] = bridge_mode
    main_mode = choice(settings.get("main"), "")
    main = str(config.get("node") or "").strip()
    if main_mode and re.fullmatch(r"[0-9]{1,7}", main):
        result[main] = main_mode
    return result


def set_key(lines: list[str], start: int, end: int, key: str, value: str) -> bool:
    """Set `key = value` in lines[start+1:end]; insert after the header if absent."""
    pattern = re.compile(rf"^([ \t]*){key}[ \t]*=[ \t]*([^;\n]*?)([ \t]*;.*)?$")
    found = False
    changed = False
    for index in range(start + 1, end):
        match = pattern.match(lines[index].rstrip("\n"))
        if not match:
            continue
        found = True
        if match.group(2).strip().lower() != value:
            comment = match.group(3) or ""
            lines[index] = f"{match.group(1)}{key} = {value}{comment}\n"
            changed = True
    if not found:
        lines.insert(start + 1, f"{key} = {value}                    ; ASR #610 connect announcements\n")
        changed = True
    return changed


def apply_text(text: str, modes: dict[str, str]) -> tuple[str, list[str]]:
    """Return (new text, nodes changed). Pure function; used by the self-test."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    changed_nodes: list[str] = []
    index = 0
    owned = None
    while index < len(lines):
        line = lines[index]
        if owned is None:
            for begin, end in MARKERS:
                if begin.match(line):
                    owned = end
                    break
        elif owned.match(line):
            owned = None
            index += 1
            continue
        header = HEADER.match(line)
        if owned is None and header and header.group(1) in modes:
            node = header.group(1)
            stop = index + 1
            while stop < len(lines) and not ANY_HEADER.match(lines[stop]) and not any(
                    begin.match(lines[stop]) for begin, _ in MARKERS):
                stop += 1
            telemdefault, telemdynamic = VALUES[modes[node]]
            before = len(lines)
            changed = set_key(lines, index, stop, "telemdynamic", telemdynamic)
            stop += len(lines) - before
            changed = set_key(lines, index, stop, "telemdefault", telemdefault) or changed
            if changed:
                changed_nodes.append(node)
        index += 1
    return "".join(lines), changed_nodes


def backup(path: Path) -> None:
    BACKUP_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = BACKUP_ROOT / f"rpt.conf.{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(path, target)
    os.chmod(target, 0o600)
    for old in sorted(BACKUP_ROOT.glob("rpt.conf.*"))[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)


def write_atomic(path: Path, text: str) -> None:
    info = path.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=".rpt.conf.", dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(text)
        os.chmod(temporary, info.st_mode & 0o777)
        os.chown(temporary, info.st_uid, info.st_gid)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main(argv: list[str] | None = None, *, config_path: Path = CONFIG, rpt_path: Path = RPT) -> int:
    # Paths are fixed for the root helper; only the self-test passes others.
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report only; change nothing")
    parser.add_argument("--no-reload", action="store_true")
    args = parser.parse_args(argv)
    try:
        config = json.loads(config_path.read_text())
        text = rpt_path.read_text()
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)[:200]}))
        return 1
    modes = wanted_modes(config if isinstance(config, dict) else {})
    updated, changed = apply_text(text, modes)
    if not changed:
        print(json.dumps({"ok": True, "changed": []}))
        return 3
    if args.check:
        print(json.dumps({"ok": True, "pending": changed}))
        return 0
    backup(rpt_path)
    write_atomic(rpt_path, updated)
    reloaded = False
    if not args.no_reload and os.access(ASTERISK, os.X_OK):
        # Re-reads node settings without dropping links (as #160 EchoLink gains).
        try:
            reloaded = subprocess.run([ASTERISK, "-rx", "module reload app_rpt.so"],
                                      capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            reloaded = False
    print(json.dumps({"ok": True, "changed": changed, "reloaded": reloaded}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
