#!/usr/bin/env python3
"""Adopt an ASRPlus that a network already runs, in place.

A network may already run its own ASRPlus pieces: an agent, a status page,
command keys, and features this package does not have yet. Adopting takes
over what the package can run just as well and leaves everything else exactly
as it is, so no feature is lost on the day of the switch.

  scan      read-only: what is there, and what adopting would do with each piece
  values    read-only, on a member: its own capacity and idle values, for the
            master to compare before importing
  apply     import the node list and command keys, snapshot every piece left
            alone, back up whatever is changed, and take over only what the
            package fully covers. If any step fails, or verify finds a
            difference right after, everything is put back automatically
  verify    prove that nothing left alone has changed since apply
  rollback  put every backed-up file and service back exactly as it was

Pieces this package does not know by name are described by the operator in a
profile file (`--profile`), so nothing site-specific ships in the package:

{
  "schema": 1,
  "legacyConfig": "/etc/example/legacy-network.json",
  "features": [
    {"id": "capacity", "label": "Capacity limit",
     "units": ["example-capacity.service"],
     "files": ["/etc/example-capacity/config.json"],
     "values": {"/etc/example-capacity/config.json": ["capacity", "mode"]}}
  ]
}

The profile may also say where the network's own capacity limit, exemptions,
refusal recording and idle tiers live ("import", see asrplus_adopt_import.py).
The scan shows those values; apply copies exactly those values into this
package's settings, with nothing enforced, and rollback takes them out again.

A feature in the profile is always left alone unless the package lists its id
in PACKAGE_COVERS. Files are only hashed, never copied into the snapshot, so a
key named there stays where it is. Backups hold only the files adopt itself
changes, in a root-only folder.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable

import asrplus_adopt_import as importer

SCHEMA = 1
ADOPT_DIR = "/var/lib/asrplus-adopt"
STATE = "/etc/asrplus/adopted.json"
LIB = "/usr/local/lib/asrplus"
SBIN = "/usr/local/sbin"
WEB = "/var/www/html/asrplus"
ROUTE = "/var/www/html/asr/asrplus"
SIDE_ROUTE = "/var/www/html/asr/asrplus-next"
UNIT_DIRS = ("/etc/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system")
UNITS = ["asrplus-agent.service", "asrplus-agent.timer", "asrplus-agent.path",
         "asrplus-talker-watcher.service", "asrplus-status.service",
         "asrplus-report-recorder.service", "asrplus-puller.service"]
CONTROLLER_UNITS = ["asrplus-status.service", "asrplus-report-recorder.service", "asrplus-puller.service"]
TOOLS = ["asrplus-agent", "asrplus-control", "asrplus-remote-endpoint", "asrplus-status",
         "asrplus-report-recorder"]
SUDOERS = ["/etc/sudoers.d/asrplus-web", "/etc/sudoers.d/asrplus-member"]
WEB_CONF_DIRS = ("/etc/apache2/conf-enabled", "/etc/apache2/sites-enabled")
NETWORK = "/etc/allscan-reimagined/asrplus-network.json"
INTEGRITY = "/etc/asrplus/command-integrity.json"
ROLE = "/etc/asrplus/role"
# Feature ids from a profile that this package runs itself. None yet: each one
# is added only when the package has proven parity for it.
PACKAGE_COVERS: frozenset[str] = frozenset()
FEATURE_ID = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
UNIT_NAME = re.compile(r"^[A-Za-z0-9@_.:-]{1,96}\.(service|timer|path|socket)$")
HUB_ID = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
NODE = re.compile(r"^[0-9]{3,10}$")
MAX_FEATURES, MAX_PATHS, MAX_HASH_BYTES = 64, 64, 64 * 1024 * 1024
STAMP = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")


class AdoptError(RuntimeError):
    pass


class Host:
    """Everything adopt touches on the machine, under one root (tests use a temporary one)."""

    def __init__(self, root: Path, system: bool,
                 runner: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None):
        self.root, self.system = root, system
        self.runner = runner or (lambda command: subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=30))

    def path(self, value: str) -> Path:
        return self.root / value.lstrip("/")

    def unit_file(self, unit: str) -> Path | None:
        for directory in UNIT_DIRS:
            candidate = self.path(f"{directory}/{unit}")
            if candidate.exists():
                return candidate
        return None

    def unit_state(self, unit: str) -> dict[str, str]:
        if not self.system:
            found = self.unit_file(unit) is not None
            marker = self.path(f"/etc/systemd/system/multi-user.target.wants/{unit}")
            return {"enabled": "enabled" if marker.exists() else ("disabled" if found else "not-found"),
                    "active": "unknown"}
        enabled = self.runner(["systemctl", "is-enabled", unit]).stdout.strip() or "not-found"
        active = self.runner(["systemctl", "is-active", unit]).stdout.strip() or "unknown"
        return {"enabled": enabled[:24], "active": active[:24]}

    def systemctl(self, *args: str) -> None:
        if self.system:
            result = self.runner(["systemctl", *args])
            if result.returncode != 0:
                raise AdoptError(f"systemctl {' '.join(args)} failed: {result.stderr.strip()[:200]}")


# ---------------------------------------------------------------- reading

def _hash(target: Path) -> str | None:
    try:
        if target.is_symlink():
            return "link:" + os.readlink(target)
        if target.is_dir():
            names = sorted(str(item.relative_to(target)) for item in target.rglob("*"))
            return "dir:" + hashlib.sha256("\n".join(names).encode()).hexdigest()
        if target.stat().st_size > MAX_HASH_BYTES:
            return f"size:{target.stat().st_size}"
        digest = hashlib.sha256()
        with target.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except FileNotFoundError:
        return None
    except PermissionError:
        return "unreadable"


def _clean_path(value: Any) -> str:
    text = str(value)
    if not text.startswith("/") or ".." in text.split("/") or "\0" in text or len(text) > 240:
        raise AdoptError(f"profile path is not a plain absolute path: {text[:60]}")
    return text


def load_profile(host: Host, location: str | None) -> dict:
    if not location:
        return {"schema": SCHEMA, "features": []}
    target = Path(location)
    try:
        info = target.stat()
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise AdoptError(f"cannot read the profile: {error}") from error
    if host.system and (info.st_uid != 0 or info.st_mode & 0o022):
        raise AdoptError("the profile must be owned by root and not writable by others")
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise AdoptError("the profile needs \"schema\": 1")
    features = payload.get("features", [])
    if not isinstance(features, list) or len(features) > MAX_FEATURES:
        raise AdoptError(f"the profile lists at most {MAX_FEATURES} features")
    cleaned = []
    seen = set()
    for item in features:
        if not isinstance(item, dict) or not FEATURE_ID.fullmatch(str(item.get("id", ""))):
            raise AdoptError("each profile feature needs an id like \"capacity\"")
        if item["id"] in seen:
            raise AdoptError(f"profile feature {item['id']} is listed twice")
        seen.add(item["id"])
        units = [str(unit) for unit in item.get("units", [])]
        files = [_clean_path(entry) for entry in item.get("files", [])]
        if len(units) + len(files) > MAX_PATHS or not all(UNIT_NAME.fullmatch(unit) for unit in units):
            raise AdoptError(f"profile feature {item['id']} has a bad unit name or too many entries")
        values = item.get("values", {})
        if not isinstance(values, dict) or not all(
                _clean_path(name) in files and isinstance(keys, list) for name, keys in values.items()):
            raise AdoptError(f"profile feature {item['id']}: values must name its own files")
        cleaned.append({"id": item["id"], "label": str(item.get("label") or item["id"])[:60],
                        "units": units, "files": files,
                        "values": {name: [str(key)[:60] for key in keys][:16] for name, keys in values.items()}})
    legacy = payload.get("legacyConfig")
    try:
        imported = importer.load(payload.get("import"))
    except importer.ImportProblem as error:
        raise AdoptError(str(error)) from None
    return {"schema": SCHEMA, "legacyConfig": _clean_path(legacy) if legacy else None,
            "features": cleaned} | ({"import": imported} if imported is not None else {})


def _values(target: Path, keys: list[str]) -> dict:
    """Named top-level values of a JSON file, for the report. Never key material."""
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    picked = {}
    for key in keys:
        if re.search(r"key|secret|token|password", key, re.I):
            continue
        value = payload.get(key)
        if isinstance(value, (str, int, float, bool)) or value is None:
            picked[key] = value if not isinstance(value, str) else value[:120]
        elif isinstance(value, (dict, list)):
            picked[key] = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]
    return picked


def _package_unit(host: Host, unit: str) -> bool:
    current, shipped = host.unit_file(unit), host.path(f"{LIB}/systemd/{unit}")
    return current is not None and shipped.is_file() and _hash(current) == _hash(shipped)


def _web_alias(host: Host) -> str | None:
    for directory in WEB_CONF_DIRS:
        folder = host.path(directory)
        if not folder.is_dir():
            continue
        for conf in sorted(folder.glob("*.conf")):
            try:
                text = conf.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if re.search(r"^\s*Alias\s+/asr/asrplus/?\s", text, re.M):
                return str(Path(directory) / conf.name)
    return None


def _forced_keys(host: Host) -> int:
    try:
        text = host.path("/root/.ssh/authorized_keys").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    return sum(1 for line in text.splitlines() if "command=" in line and "asrplus" in line)


def scan(host: Host, profile: dict, node: str | None = None) -> dict:
    """What is there and what adopting would do with each piece. Changes nothing."""
    features = []
    for feature in profile["features"]:
        units = {unit: host.unit_state(unit) for unit in feature["units"] if host.unit_file(unit)}
        files = {name: _hash(host.path(name)) for name in feature["files"]}
        present = bool(units) or any(value is not None for value in files.values())
        covered = feature["id"] in PACKAGE_COVERS
        features.append({
            "id": feature["id"], "label": feature["label"], "present": present,
            "action": "adopt" if present and covered else "leave" if present else "absent",
            "reason": ("the package runs this itself" if covered else
                       "the package cannot run this yet; left exactly as it is") if present else "not on this node",
            "units": units, "files": files,
            "values": {name: _values(host.path(name), keys) for name, keys in feature["values"].items()}})
    extras = [item["id"] for item in features if item["action"] == "leave"]

    pieces = []

    def piece(kind: str, name: str, found: bool, ours: bool, customized: bool = False, **extra) -> None:
        if not found:
            action, reason = "absent", "not on this node"
        elif ours:
            action, reason = "adopt", "already installed by this package"
        elif extras or customized:
            action = "leave"
            reason = ("kept: this node runs features the package cannot run yet ("
                      + ", ".join(extras) + ")") if extras else "kept: it has local changes (drop-ins)"
        else:
            action, reason = "replace", "the package does the same job; backed up first"
        pieces.append({"kind": kind, "name": name, "action": action, "reason": reason} | extra)

    for unit in UNITS:
        found = host.unit_file(unit)
        dropins = any(host.path(f"{directory}/{unit}.d").is_dir() for directory in UNIT_DIRS)
        piece("unit", unit, found is not None, _package_unit(host, unit), dropins,
              state=host.unit_state(unit) if found else None)
    for tool in TOOLS:
        target = host.path(f"{SBIN}/{tool}")
        found = target.exists() or target.is_symlink()
        ours = target.is_symlink() and os.readlink(target) == f"{LIB}/{tool}"
        piece("tool", f"{SBIN}/{tool}", found, ours)
    route = host.path(ROUTE)
    alias = _web_alias(host)
    route_found = route.exists() or route.is_symlink() or alias is not None
    route_ours = route.is_symlink() and os.readlink(route) == WEB and alias is None
    piece("route", "/asr/asrplus/", route_found, route_ours, alias=alias)
    for rule in SUDOERS:
        target = host.path(rule)
        # Sudo rules are never replaced: a wrong one could lock out or widen access.
        pieces.append({"kind": "sudoers", "name": rule, "action": "leave" if target.exists() else "absent",
                       "reason": "kept as it is; sudo rules are never replaced" if target.exists()
                       else "not on this node"})
    data = host.path("/var/lib/asrplus")
    pieces.append({"kind": "data", "name": "/var/lib/asrplus",
                   "action": "keep" if data.exists() else "absent",
                   "reason": "kept; adopt only adds missing folders" if data.exists() else "not on this node"})

    hubs, hub_error = legacy_hubs(host, profile.get("legacyConfig"))
    integrity = _read_json(host, INTEGRITY) or {}
    keyed = sorted(set((integrity.get("hubs") or {})) & {hub["id"] for hub in hubs})
    imported = importer.resolve(host, profile.get("import"), hubs, keyed, node)
    if imported is not None and hub_error:
        imported["problems"].append(hub_error)
    return {
        "schema": SCHEMA, "role": _role(host), "adopted": host.path(STATE).is_file(),
        "pieces": pieces, "features": features, "legacyExtras": extras,
        "network": {"source": profile.get("legacyConfig"), "hubs": hubs, "error": hub_error,
                    "keyedHubs": keyed, "action": "adopt" if hubs and not hub_error else "absent"},
        "forcedCommandKeys": _forced_keys(host),
        "sideBySideRoute": host.path(SIDE_ROUTE).is_symlink(),
        "import": imported,
    }


def member_values(host: Host, profile: dict, node: str) -> dict:
    """This member's own capacity and idle values, to copy to the master. Changes nothing."""
    try:
        return importer.member_report(host, profile.get("import"), node)
    except importer.ImportProblem as error:
        raise AdoptError(str(error)) from None


def _read_json(host: Host, name: str) -> Any:
    try:
        return json.loads(host.path(name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise AdoptError(f"{name} cannot be read ({error})") from error


def _role(host: Host) -> str:
    try:
        return host.path(ROLE).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def legacy_hubs(host: Host, source: str | None) -> tuple[list[dict], str | None]:
    """The node list of the existing network, as {id, node, label}."""
    if not source:
        return [], None
    try:
        payload = _read_json(host, source)
    except AdoptError as error:
        return [], str(error)
    if payload is None:
        return [], f"{source} is not on this node"
    rows = payload.get("hubs") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        return [], f"{source} lists no hubs"
    hubs, seen = [], set()
    for row in rows[:64]:
        if not isinstance(row, dict):
            continue
        hub, node = str(row.get("id", "")), str(row.get("node", ""))
        if not HUB_ID.fullmatch(hub) or not NODE.fullmatch(node) or hub in seen:
            return [], f"{source}: hub {hub[:32]!r} / node {node[:12]!r} cannot be imported as is"
        seen.add(hub)
        label = re.sub(r"[\x00-\x1f\x7f]", "", str(row.get("label") or row.get("name") or f"Node {node}"))[:48]
        hubs.append({"id": hub, "node": node, "label": label or f"Node {node}"})
    return hubs, None


# ---------------------------------------------------------------- backup

def _now_stamp() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class Backup:
    """Records each path before adopt changes it, so rollback can put it back exactly."""

    def __init__(self, host: Host, stamp: str):
        self.host, self.stamp = host, stamp
        self.folder = host.path(f"{ADOPT_DIR}/{stamp}")
        self.folder.mkdir(parents=True, mode=0o700)
        os.chmod(host.path(ADOPT_DIR), 0o700)
        self.entries: list[dict] = []
        self.units: dict[str, dict] = {}
        self.created_dirs: list[str] = []

    def keep(self, name: str) -> None:
        if any(entry["path"] == name for entry in self.entries):
            return
        target = self.host.path(name)
        entry: dict[str, Any] = {"path": name}
        if target.is_symlink():
            entry |= {"type": "link", "target": os.readlink(target)}
        elif target.is_file():
            info = target.stat()
            copy = self.folder / "files" / name.lstrip("/")
            copy.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(target, copy)
            entry |= {"type": "file", "mode": info.st_mode & 0o7777, "uid": info.st_uid,
                      "gid": info.st_gid, "sha256": _hash(target)}
        elif target.exists():
            raise AdoptError(f"{name} is a folder; adopt does not replace folders")
        else:
            entry |= {"type": "absent"}
            missing = [parent for parent in Path(name).parents
                       if str(parent) != "/" and not self.host.path(str(parent)).exists()]
            self.created_dirs.extend(str(parent) for parent in reversed(missing))
        self.entries.append(entry)
        self.save()

    def unit(self, unit: str) -> None:
        if unit not in self.units:
            self.units[unit] = self.host.unit_state(unit)
            self.save()

    def make_dirs(self, name: str) -> None:
        """Create a folder and any missing parents, remembering each for rollback."""
        for folder in [*reversed(Path(name).parents), Path(name)]:
            if str(folder) != "/" and not self.host.path(str(folder)).exists():
                self.host.path(str(folder)).mkdir(mode=0o700)
                self.created_dirs.append(str(folder))
        self.save()

    def save(self) -> None:
        manifest = {"schema": SCHEMA, "stamp": self.stamp, "files": self.entries,
                    "units": self.units, "createdDirs": self.created_dirs}
        _write(self.folder / "manifest.json", json.dumps(manifest, indent=2, sort_keys=True) + "\n", 0o600)


def _write(target: Path, data: str, mode: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(data)
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- apply

def apply(host: Host, profile: dict, node: str, name: str,
          save_network: Callable[[dict], None]) -> dict:
    """Adopt in place. If any step fails, or the node does not check out afterwards,
    everything adopt changed is put back automatically; nobody has to run rollback."""
    progress: dict[str, Any] = {"replaced": []}
    try:
        state = _apply(host, profile, node, name, save_network, progress)
        problems = verify(host)  # the node must look exactly as it was, apart from what adopt took over
    except Exception as error:  # noqa: BLE001 - any failure after the first change must undo it
        if progress.get("backup") is None or progress.get("undone"):
            raise
        _undo(host, progress)
        if isinstance(error, AdoptError):
            raise AdoptError(f"{error}; everything adopt had changed was put back") from None
        raise AdoptError(f"adopt failed ({type(error).__name__}: {error}); "
                         "everything adopt had changed was put back") from None
    if problems:
        _undo(host, progress)
        raise AdoptError("adopt did not check out, so everything it changed was put back: "
                         + "; ".join(problems)[:600])
    return state


def _undo(host: Host, progress: dict) -> None:
    """Roll back a half-finished or failed adopt, whatever state it was left in."""
    backup = progress["backup"]
    if not host.path(STATE).is_file():
        _write(host.path(STATE), json.dumps({"schema": SCHEMA, "stamp": backup.stamp,
                                              "replaced": progress["replaced"]}) + "\n", 0o600)
    progress["undone"] = True
    try:
        rollback(host)
    except AdoptError as error:
        raise AdoptError(f"adopt failed and the automatic undo could not finish ({error}); "
                         f"run: sudo asrplus adopt rollback --yes  (backup {ADOPT_DIR}/{backup.stamp})") from None


def _apply(host: Host, profile: dict, node: str, name: str,
           save_network: Callable[[dict], None], progress: dict) -> dict:
    if not NODE.fullmatch(node):
        raise AdoptError("a node number is 3 to 10 digits")
    if host.path(STATE).is_file():
        raise AdoptError("this node is already adopted; run: asrplus adopt verify (or rollback)")
    if _role(host):
        raise AdoptError(f"this node is already set up as a {_role(host)} by this package")
    report = scan(host, profile, node)
    network = report["network"]
    if network["error"]:
        raise AdoptError(network["error"])
    if not network["hubs"]:
        raise AdoptError("no existing node list found; give the profile a legacyConfig")
    if node not in {hub["node"] for hub in network["hubs"]}:
        raise AdoptError(f"node {node} is not in the existing node list")
    if not host.path(f"{LIB}/VERSION").is_file():
        raise AdoptError("install the package first: sudo ./install.sh --side-by-side")
    imported = report["import"]
    keys: dict = {}
    if imported is not None:  # every check before anything changes
        if imported["problems"]:
            raise AdoptError("the existing capacity and idle values cannot be imported as they are, "
                             "so nothing was changed: " + "; ".join(imported["problems"])[:600])
        existing = importer.blockers(host, imported)
        if existing:
            raise AdoptError("this node already has ASRPlus capacity settings (" + ", ".join(existing)[:300]
                             + "); adopt never overwrites them, so nothing was changed")
        try:
            keys = importer.load_keys(host, imported["held"])
        except importer.ImportProblem as error:
            raise AdoptError(f"{error}; nothing was changed") from None

    backup = Backup(host, _now_stamp())
    progress["backup"] = backup
    # 1. Snapshot what is left alone, before anything changes.
    snapshot = {item["id"]: {"units": item["units"], "files": item["files"], "values": item["values"]}
                for item in report["features"] if item["action"] == "leave"}
    kept = {piece["name"]: _hash(host.path(piece["name"])) if piece["kind"] != "unit" else
            {"file": _hash(host.unit_file(piece["name"])), "state": piece.get("state")}
            for piece in report["pieces"] if piece["action"] == "leave"}
    integrity_hash = _hash(host.path(INTEGRITY))

    # 2. Import the node list. Command keys stay where they are.
    hubs = [hub | ({"controller": True} if hub["node"] == node else {"actions": ["connect", "disconnect"]})
            for hub in network["hubs"]]
    network_id = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:40]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,47}", network_id):
        network_id = f"net-{node}"
    for item in (NETWORK, ROLE, STATE):
        backup.keep(item)
    route = host.path(ROUTE)
    if not route.exists() and not route.is_symlink():
        # Starting the package's status unit later creates this link; remember it as absent so rollback removes it.
        backup.keep(ROUTE)
    for folder in ("/var/lib/asrplus", "/var/lib/asrplus/remote-status", "/var/lib/asrplus/policy",
                   "/var/lib/asrplus/queue", "/var/lib/asrplus/results", "/etc/asrplus/keys"):
        backup.make_dirs(folder)
    save_network({"schema": 1, "networkId": network_id, "name": name[:48], "hubs": hubs})

    # 2b. The same capacity and idle values, held (nothing enforced).
    issued = None
    if imported is not None:
        for item in importer.files_to_back_up(imported):
            backup.keep(item)
        try:
            issued = importer.write(host, imported, keys, int(_dt.datetime.now(_dt.timezone.utc).timestamp()))
        except (importer.ImportProblem, OSError) as error:
            raise AdoptError(str(error)) from None  # apply() puts back what adopt wrote so far

    # 3. Take over only what the package fully covers.
    replaced = progress["replaced"]
    for piece in report["pieces"]:
        if piece["action"] != "replace":
            continue
        if piece["kind"] == "unit":
            unit = piece["name"]
            backup.unit(unit)
            backup.keep(f"/etc/systemd/system/{unit}")
            host.systemctl("disable", "--now", unit)
            shipped = host.path(f"{LIB}/systemd/{unit}")
            host.path(f"/etc/systemd/system/{unit}").unlink(missing_ok=True)  # never write through a link
            shutil.copyfile(shipped, host.path(f"/etc/systemd/system/{unit}"))
            os.chmod(host.path(f"/etc/systemd/system/{unit}"), 0o600)  # root reads units; no one else needs to
        elif piece["kind"] == "tool":
            backup.keep(piece["name"])
            target = host.path(piece["name"])
            target.unlink()
            target.symlink_to(f"{LIB}/{Path(piece['name']).name}")
        elif piece["kind"] == "route" and not piece.get("alias"):
            backup.keep(ROUTE)
            target = host.path(ROUTE)
            if target.is_dir() and not target.is_symlink():
                raise AdoptError(f"{ROUTE} is a folder; move it aside by hand first")
            target.unlink(missing_ok=True)
            target.symlink_to(WEB)
        else:
            continue
        replaced.append(piece["name"])
    if any(name.endswith((".service", ".timer", ".path")) for name in replaced):
        host.systemctl("daemon-reload")
    _write(host.path(ROLE), "controller\n", 0o600)
    for unit in CONTROLLER_UNITS:  # a unit left alone keeps running as it was
        if unit in replaced:
            host.systemctl("enable", "--now", unit)

    state = {"schema": SCHEMA, "stamp": backup.stamp, "node": node, "network": network_id,
             "snapshot": snapshot, "kept": kept, "integritySha256": integrity_hash,
             "replaced": replaced, "legacyExtras": report["legacyExtras"],
             "profileFeatures": [feature["id"] for feature in profile["features"]],
             "profile": profile}
    if imported is not None:
        state["imported"] = {"values": imported["values"], "legacy": imported["legacy"],
                             "held": imported["held"], "policies": issued}
    _write(host.path(STATE), json.dumps(state, indent=2, sort_keys=True) + "\n", 0o600)
    return state


# ---------------------------------------------------------------- verify / rollback

def verify(host: Host) -> list[str]:
    """Differences between now and the snapshot taken at apply. Empty means equal."""
    state = _read_json(host, STATE)
    if not state:
        raise AdoptError("this node is not adopted")
    report = scan(host, state["profile"], state.get("node"))
    now = {item["id"]: item for item in report["features"]}
    problems = []
    for feature, before in state["snapshot"].items():
        after = now.get(feature)
        if not after:
            problems.append(f"{feature}: no longer in the profile")
            continue
        for name, digest in before["files"].items():
            if after["files"].get(name) != digest:
                problems.append(f"{feature}: {name} changed")
        for unit, unit_state in before["units"].items():
            if after["units"].get(unit) != unit_state:
                problems.append(f"{feature}: {unit} was {unit_state}, now {after['units'].get(unit)}")
        if before["values"] != after["values"]:
            problems.append(f"{feature}: settings values changed")
    for name, before in state["kept"].items():
        if isinstance(before, dict):
            after = {"file": _hash(host.unit_file(name)) if host.unit_file(name) else None,
                     "state": host.unit_state(name) if host.unit_file(name) else None}
        else:
            after = _hash(host.path(name))
        if after != before:
            problems.append(f"{name} changed")
    if _hash(host.path(INTEGRITY)) != state["integritySha256"]:
        problems.append(f"{INTEGRITY} changed")
    if state.get("imported"):
        try:
            keys = importer.load_keys(host, list(state["imported"]["policies"]))
        except importer.ImportProblem as error:
            keys = {}
            problems.append(str(error))
        problems.extend(importer.compare(host, state, keys, report["import"]))
    return problems


def rollback(host: Host) -> list[str]:
    state = _read_json(host, STATE)
    if not state or not STAMP.fullmatch(str(state.get("stamp", ""))):
        raise AdoptError("this node is not adopted, or its adopt record is damaged")
    folder = host.path(f"{ADOPT_DIR}/{state['stamp']}")
    manifest = _read_json(host, f"{ADOPT_DIR}/{state['stamp']}/manifest.json")
    if not manifest:
        raise AdoptError(f"the backup in {folder} is missing")
    done = []
    for unit in state.get("replaced", []):
        if unit.endswith((".service", ".timer", ".path")):
            host.systemctl("disable", "--now", unit)
    for entry in reversed(manifest["files"]):
        name = _clean_path(entry["path"])
        target = host.path(name)
        if target.is_symlink() or target.is_file():
            target.unlink()
        if entry["type"] == "file":
            copy = folder / "files" / name.lstrip("/")
            if _hash(copy) != entry["sha256"]:
                raise AdoptError(f"the backup copy of {name} is damaged; nothing more was restored")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(copy, target)
            os.chmod(target, entry["mode"])
            if host.system:
                os.chown(target, entry["uid"], entry["gid"])
        elif entry["type"] == "link":
            target.symlink_to(entry["target"])
        done.append(name)
    for name in reversed(manifest.get("createdDirs", [])):
        try:
            host.path(_clean_path(name)).rmdir()  # only if still empty
        except OSError:
            pass
    if manifest.get("units"):
        host.systemctl("daemon-reload")
    for unit, unit_state in manifest.get("units", {}).items():
        if unit_state.get("enabled") == "enabled":
            host.systemctl("enable", unit)
        if unit_state.get("active") == "active":
            host.systemctl("start", unit)
    host.path(STATE).unlink(missing_ok=True)
    return done


def describe(report: dict) -> list[str]:
    """A plain-language report of a scan."""
    words = {"adopt": "ADOPT  ", "replace": "REPLACE", "leave": "LEAVE  ", "keep": "KEEP   "}
    lines = []
    network = report["network"]
    if network["hubs"]:
        lines.append(f"ADOPT   node list: {len(network['hubs'])} nodes from {network['source']}, "
                     f"{len(network['keyedHubs'])} with command keys (kept in place, no re-enrollment)")
    elif network["error"]:
        lines.append(f"PROBLEM node list: {network['error']}")
    for feature in report["features"]:
        if feature["action"] != "absent":
            values = "; ".join(f"{key}={value}" for found in feature["values"].values()
                               for key, value in found.items())
            lines.append(f"{words[feature['action']]} {feature['label']}: {feature['reason']}"
                         + (f" ({values})" if values else ""))
    for piece in report["pieces"]:
        if piece["action"] != "absent":
            lines.append(f"{words[piece['action']]} {piece['name']}: {piece['reason']}")
    if report["forcedCommandKeys"]:
        lines.append(f"LEAVE   {report['forcedCommandKeys']} existing forced-command login key(s): "
                     "members keep their current connection until each is moved over")
    imported = report.get("import")
    if imported is not None:
        lines.append("IMPORT  the existing capacity and idle values, unchanged, into ASRPlus settings "
                     "(nothing is enforced; the existing system keeps doing the work):")
        lines.extend("          " + row for row in imported["rows"])
        lines.extend("PROBLEM " + problem for problem in imported["problems"])
    if not lines:
        lines.append("Nothing from an existing ASRPlus was found here.")
    return lines
