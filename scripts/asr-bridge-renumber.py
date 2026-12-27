#!/usr/bin/env python3
"""Renumber ASR-managed bridge nodes in one safe step (issue 866).

A bridge's AllStar node number lives in several places that must change
together: the rpt.conf stanza ([N]) and node-list line (N = radio@...), the
lifecycle ownership record and its rpt.conf block checksum, the installation
record, and ASR's config.json.  This helper changes all of them as one
transaction for a whole set of bridges at once (a swap, or a chain where one
bridge takes the number another just freed), restarts Asterisk once, links the
bridges that were linked before back to their new numbers, and restores every
file if anything fails.

Requests are JSON on stdin:
    {"operation": "plan"|"apply", "moves": {"dmr_freedmr": "1002", ...},
     "planDigest": "<digest from plan>"}

Only Standard DMR, YSF, P25, NXDN, M17 and D-Star bridges are supported.  The
D-Star gateway, stick relay and MMDVM/Analog bridge configs hold ports only,
never the AllStar node, so they are untouched.  Zello, Beacon and Net Bridge
cards are refused with a plain message.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
SUPPORTED_MODES = ("dmr", "ysf", "p25", "nxdn", "m17", "dstar")
UNSUPPORTED_REASON = {
    "zello": "Zello is tied to its isolated runtime; remove it and install it again on the new number.",
    "beacon": "Use the Beacon setup wizard to change the Beacon node.",
}
NODE_RE = re.compile(r"[0-9]{3,10}")
ID_RE = re.compile(r"[a-z][a-z0-9_-]{1,31}")
NET_NODE = "1999"
MAX_STDIN = 64 * 1024


class RenumberError(RuntimeError):
    """A refusal that is safe to show to the person using Settings."""


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise RenumberError(f"missing {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@dataclass
class Env:
    """Where things live and how to talk to Asterisk (replaced in tests)."""
    rpt: Path = Path("/etc/asterisk/rpt.conf")
    config: Path = Path("/etc/allscan-reimagined/config.json")
    manifests: Path = Path("/var/lib/allscan-reimagined/bridge-ownership")
    installations: Path = Path("/var/lib/allscan-reimagined/bridge-setup/installations")
    backups: Path = Path("/var/lib/allscan-reimagined/bridge-setup/backups")
    lock: Path = Path("/var/lib/allscan-reimagined/bridge-setup/renumber.lock")
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run
    sleep: Callable[[float], None] = time.sleep
    extra_files: list[Path] = field(default_factory=list)
    container: str | None = None  # Docker hosts: the AllStar container
    friendly_names: Path | None = Path("/usr/local/sbin/allscan-reimagined-friendly-names")

    def asterisk(self, command: str) -> str:
        argv = ["asterisk", "-rx", command]
        if self.container:
            argv = ["docker", "exec", self.container, *argv]
        result = self.run(argv, capture_output=True, text=True)
        if result.returncode != 0:
            raise RenumberError(f"Asterisk did not accept: {command}")
        return result.stdout

    def restart_asterisk(self) -> None:
        argv = ["docker", "restart", self.container] if self.container else ["systemctl", "restart", "asterisk.service"]
        result = self.run(argv, capture_output=True, text=True)
        if result.returncode != 0:
            raise RenumberError("Asterisk did not restart")
        if self.container:
            # Bring bridge services into the new container network now rather than at the next timer tick.
            with contextlib.suppress(Exception):
                self.run(["systemctl", "start", "--no-block", "allscan-reimagined-container-recovery.service"],
                         capture_output=True, text=True, timeout=30)


def default_env() -> Env:
    """Native paths, or the Docker container's mapped paths on a Docker host."""
    env = Env()
    backend = load("renumber_backend", "asr-provisioning-backend.py")
    profile = backend.load_profile()
    if profile is not None:
        env.rpt = backend.map_path(Path("/"), "/etc/asterisk/rpt.conf")
        env.config = Path(profile.asr_config) / "config.json"
        env.container = profile.asterisk_container
    return env


# ---------------------------------------------------------------- helpers

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path) -> Any:
    if path.is_symlink() or not path.is_file():
        raise RenumberError(f"unsafe or missing file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write(path: Path, data: bytes) -> None:
    """Replace a file keeping its owner and mode."""
    details = path.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, details.st_mode & 0o7777)
        with contextlib.suppress(PermissionError):
            os.chown(temporary, details.st_uid, details.st_gid)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def json_bytes(payload: Any, like: bytes) -> bytes:
    """Serialise with the same indent style the original file used."""
    text = like.decode("utf-8")
    indent = 4 if re.search(r'(?m)^ {4}"', text) else 2 if re.search(r'(?m)^ {2}"', text) else None
    out = json.dumps(payload, indent=indent, sort_keys=False, ensure_ascii=False)
    return (out + ("\n" if text.endswith("\n") else "")).encode("utf-8")


def block_digest(lines: list[str]) -> str:
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


# ------------------------------------------------------------ rpt.conf work

def find_blocks(text: str, bridge_id: str) -> list[tuple[int, int]]:
    """Line ranges [start, end) of every marker block belonging to a bridge."""
    lines = text.splitlines(keepends=True)
    patterns = [
        (rf"^[ \t]*; BEGIN ASR BRIDGE {re.escape(bridge_id)} [a-f0-9]{{32}}[ \t]*$",
         rf"^[ \t]*; END ASR BRIDGE {re.escape(bridge_id)} [a-f0-9]{{32}}[ \t]*$"),
        (rf"^[ \t]*; ASR BRIDGE SETUP BEGIN {re.escape(bridge_id)}[ \t]*$",
         rf"^[ \t]*; ASR BRIDGE SETUP END {re.escape(bridge_id)}[ \t]*$"),
        (rf"^[ \t]*; ASR MANAGED BEGIN {re.escape(bridge_id)}[ \t]*$",
         rf"^[ \t]*; ASR MANAGED END {re.escape(bridge_id)}[ \t]*$"),
    ]
    found: list[tuple[int, int]] = []
    for begin, end in patterns:
        start = None
        for index, line in enumerate(lines):
            stripped = line.rstrip("\r\n")
            if re.match(begin, stripped):
                if start is not None:
                    raise RenumberError(f"rpt.conf has a nested block for {bridge_id}")
                start = index
            elif re.match(end, stripped):
                if start is None:
                    raise RenumberError(f"rpt.conf has an unmatched end marker for {bridge_id}")
                found.append((start, index + 1))
                start = None
        if start is not None:
            raise RenumberError(f"rpt.conf has an unclosed block for {bridge_id}")
    return found


def rewrite_rpt(text: str, moves: dict[str, tuple[str, str]]) -> str:
    """Apply {bridge_id: (old, new)} to rpt.conf in one pass (swaps are safe)."""
    lines = text.splitlines(keepends=True)
    staged: dict[str, tuple[str, str]] = {}
    for index, (bridge_id, (old, new)) in enumerate(moves.items()):
        staged[bridge_id] = (old, new)
        blocks = find_blocks(text, bridge_id)
        if len(blocks) != 1:
            raise RenumberError(f"rpt.conf must hold exactly one ASR block for {bridge_id}; found {len(blocks)}")
        start, end = blocks[0]
        header = [i for i in range(start, end) if re.match(rf"^\[{old}\][ \t;(]", lines[i]) or lines[i].rstrip() == f"[{old}]"]
        if len(header) != 1:
            raise RenumberError(f"rpt.conf block for {bridge_id} does not hold exactly one [{old}] stanza")
        lines[header[0]] = lines[header[0]].replace(f"[{old}]", f"[@@RENUMBER{index}@@]", 1)
        for i in range(start, end):
            if i != header[0] and re.search(rf"(?<![0-9]){old}(?![0-9])", lines[i]) and not lines[i].lstrip().startswith(";"):
                raise RenumberError(f"rpt.conf block for {bridge_id} mentions node {old} outside its stanza header; not changed")
        entries = [i for i, line in enumerate(lines) if re.match(rf"^[ \t]*{old}[ \t]*=[ \t]*radio@", line)
                   and not any(start <= i < end for start, end in blocks)]
        if len(entries) != 1:
            raise RenumberError(f"rpt.conf must hold exactly one node-list line for {old} ({bridge_id}); found {len(entries)}")
        lines[entries[0]] = re.sub(rf"^([ \t]*){old}([ \t]*=)", rf"\g<1>@@RENUMBER{index}@@\2", lines[entries[0]], count=1)
        lines[entries[0]] = lines[entries[0]].replace(f"/{old},", f"/@@RENUMBER{index}@@,", 1)
    result = "".join(lines)
    for index, (bridge_id, (old, new)) in enumerate(staged.items()):
        result = result.replace(f"@@RENUMBER{index}@@", new)
    if "@@RENUMBER" in result:
        raise RenumberError("internal renumbering marker was left in rpt.conf")
    return result


# -------------------------------------------------------------- the plan

def parse_request(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict) or set(raw) - {"operation", "moves", "planDigest"}:
        raise RenumberError("Unsupported renumber request.")
    moves = raw.get("moves")
    if not isinstance(moves, dict) or not moves or len(moves) > 40:
        raise RenumberError("Choose at least one bridge number to change.")
    result: dict[str, str] = {}
    for bridge_id, node in moves.items():
        if not isinstance(bridge_id, str) or not ID_RE.fullmatch(bridge_id):
            raise RenumberError("Invalid bridge id.")
        node = str(node).strip()
        if not NODE_RE.fullmatch(node) or (node != NET_NODE and not 1001 <= int(node) <= 1998):
            raise RenumberError(f"Bridge {bridge_id} needs a node number from 1001 to 1998 (3-10 digit numbers outside that range are not used for bridges).")
        result[bridge_id] = node
    return result


def build_plan(env: Env, requested: dict[str, str]) -> dict[str, Any]:
    config = read_json(env.config)
    bridges = config.get("bridges")
    if not isinstance(bridges, list):
        raise RenumberError("ASR has no bridge list to renumber.")
    by_id = {str(b.get("id")): b for b in bridges if isinstance(b, dict)}
    main = str(config.get("node", ""))
    final: dict[str, str] = {}
    for bridge_id, bridge in by_id.items():
        final[bridge_id] = str(bridge.get("node", ""))
    moves: dict[str, tuple[str, str]] = {}
    for bridge_id, new in requested.items():
        bridge = by_id.get(bridge_id)
        if bridge is None:
            raise RenumberError(f"Bridge {bridge_id} is not in ASR's settings.")
        mode = str(bridge.get("mode", ""))
        if mode in UNSUPPORTED_REASON:
            raise RenumberError(f"{bridge.get('title') or bridge_id}: {UNSUPPORTED_REASON[mode]}")
        if mode not in SUPPORTED_MODES:
            raise RenumberError(f"{bridge.get('title') or bridge_id}: this bridge type cannot be renumbered yet.")
        if str(bridge.get("cardType", "standard")) != "standard" or str(bridge.get("node")) == NET_NODE:
            raise RenumberError(f"{bridge.get('title') or bridge_id}: the Net Bridge number is fixed at {NET_NODE}.")
        old = str(bridge.get("node", ""))
        if old == new:
            continue
        if new == NET_NODE:
            raise RenumberError(f"Node {NET_NODE} is reserved for the Unified Net Bridge.")
        moves[bridge_id] = (old, new)
        final[bridge_id] = new
    if not moves:
        raise RenumberError("Nothing to change: every chosen number is already in use by that bridge.")
    taken: dict[str, str] = {}
    for bridge_id, node in final.items():
        if bridge_id in moves or str(by_id[bridge_id].get("node")) != NET_NODE:
            if node in taken:
                raise RenumberError(f"Node {node} would belong to both {taken[node]} and {bridge_id}.")
            taken[node] = bridge_id
    if main and main in taken:
        raise RenumberError(f"Node {main} is this node's own number.")
    rpt_text = env.rpt.read_text(encoding="utf-8")
    moving_old = {old for old, _ in moves.values()}
    for new in (new for _, new in moves.values()):
        other = [i for i, line in enumerate(rpt_text.splitlines()) if re.match(rf"^[ \t]*({new}[ \t]*=|\[{new}\])", line)]
        if other and new not in moving_old:
            raise RenumberError(f"Node {new} is already defined in rpt.conf by something that is not being renumbered.")
    new_rpt = rewrite_rpt(rpt_text, moves)
    changes: dict[str, bytes] = {env.rpt.as_posix(): new_rpt.encode("utf-8")}
    notes: list[str] = []
    for bridge_id, (old, new) in moves.items():
        manifest_path = env.manifests / f"{bridge_id}.json"
        if manifest_path.exists():
            raw = manifest_path.read_bytes()
            manifest = json.loads(raw)
            if str(manifest.get("bridgeNode")) != old:
                raise RenumberError(f"{bridge_id}: its ownership record says node {manifest.get('bridgeNode')}, not {old}.")
            manifest["bridgeNode"] = new
            for entry in manifest.get("asteriskBlocks", []):
                if entry.get("marker") != bridge_id:
                    continue
                begin = f"; BEGIN ASR BRIDGE {bridge_id} {entry['creationId']}"
                end = f"; END ASR BRIDGE {bridge_id} {entry['creationId']}"
                owned, inside = [], False
                for line in new_rpt.splitlines(keepends=True):
                    if line.rstrip("\r\n") == begin:
                        inside = True
                    if inside:
                        owned.append(line)
                    if line.rstrip("\r\n") == end:
                        inside = False
                if not owned:
                    raise RenumberError(f"{bridge_id}: its rpt.conf block could not be re-checked.")
                entry["sha256"] = block_digest(owned)
            changes[manifest_path.as_posix()] = json_bytes(manifest, raw)
        else:
            notes.append(f"{bridge_id} has no ownership record (installed before ownership tracking); only rpt.conf and settings change.")
        install_path = env.installations / f"{bridge_id}.json"
        if install_path.exists():
            raw = install_path.read_bytes()
            record = json.loads(raw)
            if "bridgeNode" in record:
                if str(record["bridgeNode"]) != old:
                    raise RenumberError(f"{bridge_id}: its installation record says node {record['bridgeNode']}, not {old}.")
                record["bridgeNode"] = type(record["bridgeNode"])(new) if isinstance(record["bridgeNode"], int) else new
                changes[install_path.as_posix()] = json_bytes(record, raw)
    for bridge in bridges:
        bridge_id = str(bridge.get("id"))
        if bridge_id in moves:
            bridge["node"] = moves[bridge_id][1]
    changes[env.config.as_posix()] = json_bytes(config, env.config.read_bytes())
    digest_source = json.dumps({
        "moves": moves, "rpt": sha256_bytes(rpt_text.encode("utf-8")),
        "config": sha256_bytes(env.config.read_bytes()),
    }, sort_keys=True)
    return {
        "moves": {k: {"from": o, "to": n, "title": by_id[k].get("title") or k} for k, (o, n) in moves.items()},
        "files": sorted(changes), "notes": notes, "digest": sha256_bytes(digest_source.encode()),
        "_changes": changes, "_main": main,
    }


def public(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if not k.startswith("_")}


# ------------------------------------------------------------ links / apply

def current_links(env: Env, main: str) -> dict[str, str]:
    """{node: link letter} as Asterisk reports them for the main node."""
    if not main:
        return {}
    try:
        output = env.asterisk(f"rpt show variables {main}")
    except RenumberError:
        return {}
    match = re.search(r"RPT_LINKS=\d+((?:,[A-Z][0-9]+)*)", output)
    links: dict[str, str] = {}
    if match:
        for part in match.group(1).split(",")[1:]:
            links[part[1:]] = part[0]
    return links


def wait_for_asterisk(env: Env, node: str, seconds: int = 60) -> None:
    for _ in range(seconds * 2):
        with contextlib.suppress(RenumberError):
            if f"NODE {node} STATISTICS" in env.asterisk(f"rpt stats {node}"):
                return
        env.sleep(0.5)
    raise RenumberError(f"Asterisk did not come back with node {node}")


def relink(env: Env, main: str, links: dict[str, str], mapping: dict[str, str]) -> list[str]:
    done = []
    now = current_links(env, main)
    for node in links:
        target = mapping.get(node, node)
        if target in now:
            continue
        env.asterisk(f"rpt cmd {main} ilink 3 {target}")
        done.append(target)
    return done


def check_services(env: Env, seconds: int = 60) -> list[str]:
    """Docker hosts: bridge services must be running inside the container's
    network namespace after the restart, not just 'active'. Returns the units
    that did not rejoin (empty when all did or no container is used)."""
    if not env.container:
        return []
    patterns = ["asr-reflector-relay-*", "mmdvm-bridge-*", "analog-bridge-*", "*gateway-*", "asr-dmr-*", "asr-ambe-*"]
    try:
        pid = env.run(["docker", "inspect", "-f", "{{.State.Pid}}", env.container], capture_output=True, text=True, timeout=20).stdout.strip()
        want = os.readlink(f"/proc/{int(pid)}/ns/net")
        units = [line.split()[0] for line in env.run(["systemctl", "list-units", "--no-legend", "--plain", "--state=active", *patterns],
                 capture_output=True, text=True, timeout=30).stdout.splitlines() if line.strip()]
    except Exception:
        return ["could not check that bridge services rejoined AllStar's network"]
    bad: list[str] = []
    for _ in range(max(1, seconds // 5)):
        bad = []
        for unit in units:
            try:
                main = env.run(["systemctl", "show", "-p", "MainPID", "--value", unit], capture_output=True, text=True, timeout=10).stdout.strip()
                if int(main) > 0 and os.readlink(f"/proc/{int(main)}/ns/net") != want:
                    bad.append(unit)
            except Exception:
                continue
        if not bad:
            return []
        env.sleep(5)
    return bad


def apply_plan(env: Env, request: dict[str, str], digest: str) -> dict[str, Any]:
    env.lock.parent.mkdir(parents=True, exist_ok=True)
    with open(env.lock, "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RenumberError("Another bridge change is running. Try again in a minute.") from error
        plan = build_plan(env, request)
        if plan["digest"] != digest:
            raise RenumberError("The bridge settings changed since the plan was made. Check again.")
        main = plan["_main"]
        mapping = {old: new for old, new in ((m["from"], m["to"]) for m in plan["moves"].values())}
        before = current_links(env, main)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = env.backups / f"{stamp}-renumber"
        backup.mkdir(parents=True, exist_ok=True)
        os.chmod(backup, 0o700)
        originals: dict[Path, bytes] = {}
        for name in plan["files"]:
            path = Path(name)
            originals[path] = path.read_bytes()
            (backup / (sha256_bytes(name.encode())[:12] + "-" + path.name)).write_bytes(originals[path])
        (backup / "index.json").write_text(json.dumps({"files": plan["files"], "moves": plan["moves"], "links": before}))
        written: list[Path] = []
        try:
            for name, data in plan["_changes"].items():
                atomic_write(Path(name), data)
                written.append(Path(name))
            env.restart_asterisk()
            for move in plan["moves"].values():
                wait_for_asterisk(env, move["to"])
            relinked = relink(env, main, before, mapping)
            # Node names shown in AllStar follow the new numbers (best effort).
            if env.friendly_names is not None and env.friendly_names.is_file():
                with contextlib.suppress(Exception):
                    env.run([str(env.friendly_names), "--once"], capture_output=True, text=True, timeout=60)
        except BaseException as error:
            for path in reversed(written):
                atomic_write(path, originals[path])
            restart_error = ""
            try:
                env.restart_asterisk()
                wait_for_asterisk(env, main or next(iter(mapping)))
                relink(env, main, before, {})
            except BaseException as again:  # keep the original failure as the headline
                restart_error = f" (Asterisk also needs attention: {again})"
            raise RenumberError(f"Nothing was changed: {error}{restart_error}") from error
        notrejoined = check_services(env)
        note = ""
        if notrejoined:
            note = " Some bridge services have not rejoined AllStar yet: " + ", ".join(notrejoined) + ". Check bridge health in a minute."
        return {"ok": True, "moves": plan["moves"], "relinked": relinked, "backup": str(backup), "servicesNotRejoined": notrejoined,
                "message": "Bridge numbers changed. Settings already shows the new numbers." + note}


def run(request: Any, env: Env | None = None) -> dict[str, Any]:
    env = env or default_env()
    moves = parse_request(request)
    operation = request.get("operation")
    if operation == "plan":
        return {"ok": True, **public(build_plan(env, moves))}
    if operation == "apply":
        digest = str(request.get("planDigest", ""))
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise RenumberError("Check the new numbers first.")
        return apply_plan(env, moves, digest)
    raise RenumberError("Unsupported renumber operation.")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["self-test"]:
        return load("renumber_self_test", "asr-bridge-renumber-self-test.py").main()
    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        print(json.dumps({"ok": False, "error": "Request is too large."}))
        return 2
    try:
        print(json.dumps(run(json.loads(raw))))
        return 0
    except (RenumberError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 3


if __name__ == "__main__":
    sys.exit(main())
