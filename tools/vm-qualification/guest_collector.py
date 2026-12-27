#!/usr/bin/env python3
"""Guest-side helper for the ASRPlus VM harness (run on a test VM only).

Subcommands (the functions take paths so they can be tested offline):
  inject   append synthetic RXKEY/RXUNKEY lines for one synthetic caller to the
           node's app_rpt archivedir file and record the exact lines in an
           inventory file so cleanup can remove only what was added.
  collect  print one evidence JSON document (schema 1) for vm_harness.py;
           rpt.conf is read from standard input.
  cleanup  remove exactly the inventoried lines, then delete the inventory.

Refuses non-synthetic callers and never touches real node numbers.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path("/var/lib/asrplus-harness")  # root-only (0700), created by the runner
ARCHIVE = BASE / "archive"
STATE = BASE / "inventory.json"
DAY = re.compile(r"[0-9]{8}\Z")
SYNTHETIC = re.compile(r"1[89][0-9]{2,4}\Z")


def stamp(now: float) -> str:
    return datetime.fromtimestamp(now).strftime("%Y%m%d%H%M%S") + f"{int(now % 1 * 100):02d}"


def day_file(root: Path, node: str, now: float) -> Path:
    return root / node / (datetime.fromtimestamp(now).strftime("%Y%m%d") + ".txt")


def inject(root: Path, state: Path, node: str, caller: str, now: float | None = None, hold: float = 1.0) -> list[str]:
    if not SYNTHETIC.fullmatch(node) or not SYNTHETIC.fullmatch(caller):
        raise SystemExit("refused: node and caller must be synthetic (18xx/19xx)")
    if state.exists():
        raise SystemExit("refused: inventory exists; run cleanup first")
    now = time.time() if now is None else now
    lines = [f"{stamp(now - hold)},RXKEY,{caller}", f"{stamp(now)},RXUNKEY,{caller}"]  # never in the future
    target = day_file(root, node, now)
    target.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"node": node, "day": target.stem, "lines": lines}))
    with target.open("a") as fh:
        fh.write("".join(line + "\n" for line in lines))
    return lines


def cleanup(root: Path, state: Path) -> int:
    if not state.exists():
        return 0
    inv = json.loads(state.read_text())
    # The inventory names a node and a day, never a path.
    if not SYNTHETIC.fullmatch(str(inv["node"])) or not DAY.fullmatch(str(inv["day"])):
        raise SystemExit("refused: inventory is not a synthetic node and day")
    target = root / inv["node"] / (inv["day"] + ".txt")
    remove = list(inv["lines"])
    kept, removed = [], 0
    if target.exists():
        for line in target.read_text().splitlines():
            if line in remove:
                remove.remove(line)
                removed += 1
            else:
                kept.append(line)
        target.write_text("".join(line + "\n" for line in kept))
    state.unlink()
    return removed


def archivedir_configured(rpt_conf: str, root: Path) -> bool:
    """True only if the rpt.conf text has an uncommented archivedir equal to the root."""
    for line in rpt_conf.splitlines():
        m = re.match(r"\s*archivedir\s*=\s*([^;\s]+)", line)
        if m and Path(m.group(1)) == root:
            return True
    return False


def collect(root: Path, node: str, caller: str, role: str, members: list[str], now: float | None = None,
            rpt_conf: str = "", hostname: str | None = None) -> dict:
    now = int(time.time() if now is None else now)
    directory = root / node
    events, latest = [], 0
    target = day_file(root, node, now)
    if target.exists():
        for line in target.read_text(errors="replace").splitlines():
            parts = line.split(",")
            if len(parts) >= 3 and parts[1] in ("RXKEY", "RXUNKEY") and parts[2] == caller:
                events.append({"event": parts[1], "remote": parts[2]})
                latest = max(latest, int(time.mktime(datetime.strptime(parts[0][:14], "%Y%m%d%H%M%S").timetuple())))
    return {
        "schema": 1, "hostname": hostname or socket.gethostname(), "role": role, "node_number": node,
        "collected_at": now, "visible_members": sorted(members) if role == "controller" else [],
        "synthetic_call": {"caller": caller, "inbound": True},
        "archive": {"path": str(directory.resolve()), "configured": archivedir_configured(rpt_conf, root), "exists": directory.is_dir(),
                    "writable": directory.is_dir() and os.access(directory, os.W_OK),
                    "latest_event_at": latest, "events": events},
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=("inject", "collect", "cleanup"))
    ap.add_argument("--hostname", default=None)
    ap.add_argument("--node")
    ap.add_argument("--caller")
    ap.add_argument("--role", choices=("controller", "member"))
    ap.add_argument("--member", action="append", default=[])
    a = ap.parse_args(argv)
    if a.action == "cleanup":
        print(json.dumps({"removed": cleanup(ARCHIVE, STATE)}))
    elif a.action == "inject":
        print(json.dumps({"injected": inject(ARCHIVE, STATE, a.node, a.caller)}))
    else:
        print(json.dumps(collect(ARCHIVE, a.node, a.caller, a.role, a.member, rpt_conf=sys.stdin.read(), hostname=a.hostname), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
