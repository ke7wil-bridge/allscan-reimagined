#!/usr/bin/env python3
"""Persistent Favorites metadata and safe Supermon import management."""

from __future__ import annotations

import argparse
import base64
import configparser
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
from typing import Any

ALLOWED_DIRECTORY = Path("/etc/allscan")
STATE_FILE = ALLOWED_DIRECTORY / "favorites-user.json"
LOCK_FILE = Path("/run/allscan-reimagined/favorites.lock")
SUPERM0N_CANDIDATES = (
    Path("/var/www/html/supermon/favorites.ini"),
    Path("/var/www/html/supermon2/favorites.ini"),
)
FAVORITES_NAME = re.compile(r"favorites[\w.\-\[\]]*\.ini\Z", re.I)
NODE_VALUE = re.compile(r"[A-Za-z0-9*#]{3,8}\Z")
ASSIGNMENT = re.compile(r"^\s*(label|cmd)\s*\[\]\s*=\s*(.*?)\s*$", re.I)
MAX_BYTES = 2 * 1024 * 1024


def open_lock(path: Path) -> int:
    """Open the shared lock without following a link in the runtime directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o644)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise ValueError("Favorites lock is not a regular file.")
    return descriptor


def decode_ini_value(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        quote = raw[0]
        body = raw[1:-1]
        body = body.replace("\\" + quote, quote).replace("\\\\", "\\")
        return body.strip()
    return raw.strip()


def encode_ini_value(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def command_node(command: str) -> str:
    match = re.search(r"\bilink\s+\d+\s+([A-Za-z0-9*#]{3,8})\b", command, re.I)
    if match:
        return match.group(1)
    match = re.search(r"\b([0-9]{3,8})\b(?!.*\b[0-9]{3,8}\b)", command)
    return match.group(1) if match else ""


def label_node(label: str) -> str:
    match = re.search(r"\b([0-9]{3,8})\b\s*$", label)
    return match.group(1) if match else ""


def parse_allscan(text: str) -> list[dict[str, str]]:
    labels: list[str] = []
    commands: list[str] = []
    for line in text.splitlines():
        match = ASSIGNMENT.match(line)
        if not match:
            continue
        value = decode_ini_value(match.group(2))
        (labels if match.group(1).lower() == "label" else commands).append(value)
    rows: list[dict[str, str]] = []
    for index, label in enumerate(labels):
        command = commands[index] if index < len(commands) else ""
        node = command_node(command) or label_node(label)
        if NODE_VALUE.fullmatch(node):
            rows.append({"node": node, "label": label, "command": command})
    return rows


def parse_supermon(text: str) -> list[dict[str, str]]:
    rows = parse_allscan(text)
    if rows:
        return rows
    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    try:
        parser.read_string(text)
    except configparser.Error:
        parser = configparser.RawConfigParser(strict=False, interpolation=None)
    candidates: list[tuple[str, str]] = []
    for section in parser.sections():
        for key, value in parser.items(section):
            candidates.append((key.strip(), decode_ini_value(value)))
    if not candidates:
        for line in text.splitlines():
            match = re.match(r"^\s*([0-9]{3,8})\s*(?:=|,|\|)\s*(.*?)\s*$", line)
            if match:
                candidates.append((match.group(1), decode_ini_value(match.group(2))))
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for key, value in candidates:
        node = key if NODE_VALUE.fullmatch(key) else command_node(value) or label_node(value)
        if not NODE_VALUE.fullmatch(node) or node in seen:
            continue
        description = re.sub(r"\s+" + re.escape(node) + r"\s*$", "", value).strip(" \t,|")
        label = (description + " " + node).strip()
        result.append({"node": node, "label": label, "command": f"rpt cmd %node% ilink 3 {node}"})
        seen.add(node)
    return result
# Recovery inputs are untrusted even when the caller is an administrator.
# Walk each path component with O_NOFOLLOW; never open a FIFO/device or
# read more than MAX_BYTES, including when a file grows during the read.
def read_recovery_file(path: Path) -> tuple[bytes, os.stat_result]:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Recovery path must be absolute and must not traverse directories.")
    directory = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or metadata.st_size > MAX_BYTES:
                raise ValueError("Recovery requires a bounded regular file without hard links.")
            data = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(data) > MAX_BYTES or (metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("Recovery file changed during read or exceeds size limit.")
            return data, metadata
    finally:
        os.close(directory)


def recovery_entries(data: bytes, *, allow_empty: bool = False) -> list[dict[str, str]]:
    """Strictly validate stock INI pairs and supported link commands, without execution."""
    text = data.decode("utf-8-sig")
    if any(unicodedata.category(char) in ("Cc", "Cf") and char not in "\n\r\t" for char in text):
        raise ValueError("Recovery file contains control characters.")
    section = "general"
    labels: list[str] = []
    commands: list[str] = []
    rows: list[dict[str, str]] = []

    def flush() -> None:
        if len(labels) != len(commands):
            raise ValueError("Recovery file has unmatched Favorites labels and commands.")
        for label, command in zip(labels, commands):
            if not command and label.strip() == "=== SELECT ===":
                continue
            if not label or len(label) > 512 or "$" + "{" in label or not re.fullmatch(r"rpt cmd (?:%node%|[0-9]{3,8}) ilink [123] [0-9]{3,8}", command):
                raise ValueError("Recovery file contains an unsupported Favorites command or label.")
            rows.append({"section": section, "label": label, "command": command})
        labels.clear()
        commands.clear()

    seen_sections: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith((";", "#")):
            continue
        match = re.fullmatch(r"\[(general|[0-9]{3,8})\]", line, re.I)
        if match:
            flush()
            section = match.group(1).lower()
            if section in seen_sections:
                raise ValueError("Duplicate Favorites section.")
            seen_sections.add(section)
            continue
        match = ASSIGNMENT.fullmatch(line)
        if not match:
            raise ValueError("Unrecognized Favorites file structure.")
        raw = match.group(2)
        if len(raw) < 2 or raw[0] not in ("'", '"') or raw[-1] != raw[0]:
            raise ValueError("Recovery entries must use quoted INI values.")
        # Reject unescaped internal quotes and trailing expressions.
        if not re.fullmatch(r"(?:[^" + re.escape(raw[0]) + r"\\]|\\.)*", raw[1:-1]):
            raise ValueError("Invalid quoted Favorites entry.")
        value = decode_ini_value(raw)
        (labels if match.group(1).lower() == "label" else commands).append(value)
    flush()
    if not rows and not allow_empty:
        raise ValueError("Recovery file has no supported Favorites entries.")
    return rows


# Canonicalized entry fingerprints of every upstream sample revision through
# stock 1.06, derived from davidgsd/AllScan's favorites-Sample.ini history.
PRISTINE_SAMPLE_FINGERPRINTS = {
    "fd2839d20f4477597ec7b1ff80f1eacf2e5767b8ca66b6481a14ac66434a1e12",  # 040021ad154f93a333223bd7f988ca18a9c4d94e
    "c93e2a4ced23fe1ad23dcee6b5a44091a9d980a493332a04e3fe616a2fe0c1ee",  # cfed9f33e61a41973dad90c472106c596d3dcf1d
    "80871e52a3207f5289f1ad045685b488b7acdbc2379770df93c87eccce846981",  # 72a02a4764e8322abbe659297fa00a7bc5489000
    "de3ac9dbcf97a58d968aee19d5dbcddf8f490e6e0c8b6140debe32b05eb2b9c8",  # 059687632b31a443b40c7541476e73564e8c78c3
    "f3c87ab13750776f0ee83fc731c8b6da0d11485e788ea95844640fe8d15d50fe",  # 07aeb19bff1c6fa72ead8f5ad7c5b5fed2cc6890
    "a7ed01d9d3c0c4a4c124dfe81472e63cb97942ed4af700721c81b09c7343b3da",  # 4421ad3619a3a660ad42b63ba94672a161607eab
    "f328a293c97acf2392ed50b522974229e7940674370567b682a055bb86255b41",  # 6eb7d32b09ad7d1902b5cc9c3a633c04e42f3280
    "ea2cd89a9d6d337101a6260e0066859fed183ceff2af96d867af767923317257",  # 7b8ca6b851833d754c08381943d93590d27a5291
    "3257a5d352038a639787437e2baba618984235915f151a071534eb727f627083",  # fcaa96ffb5ac6254ee25899bfa171af111ac0276
    "d0ced0dcbe9920455ba56886c05d3b01b0ac5d9925f994928a5213293b4ebc52",  # 18ac283ea63cf4bc6e4b24dd7af1544b81cdccb3
}


def sample_fingerprint(rows: list[dict[str, str]]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate_recovery_source(source: Path, allowed_root: Path = Path("/var/www/html"),
                             canonical_root: Path = ALLOWED_DIRECTORY,
                             migrations: Path = Path("/var/lib/allscan-reimagined/migrations")) -> bool:
    """Return whether this is a stock backup sample; reject all other paths."""
    versioned = source.parent.parent == allowed_root and bool(
        re.fullmatch(r"allscan\.bak\.v?[0-9]+(?:\.[0-9]+){1,3}", source.parent.name)
    )
    if versioned and source.name in ("favorites.ini", "favorites-Sample.ini"):
        return source.name == "favorites-Sample.ini"
    if source.parent not in (canonical_root, migrations, allowed_root / "allscan", allowed_root / "asr"):
        raise ValueError("Recovery source is outside approved Favorites backup locations.")
    if not re.fullmatch(r"favorites[\w.\-\[\]]*\.ini(?:\.bak|\.asr-backup-[\w-]+)|favorites[\w.-]*before[\w.-]*\.ini", source.name, re.I):
        raise ValueError("Recovery source must be a recognized Favorites backup.")
    return source.name.startswith("favorites-legacy-sample-before-")


def recovery_payload(source: Path, **kwargs: Any) -> tuple[bytes, os.stat_result, list[dict[str, str]]]:
    validate_recovery_source(source, **kwargs)
    recovered, metadata = read_recovery_file(source)
    # Only an explicit, private ASR-generated rollback may restore an empty
    # primary; arbitrary empty legacy candidates are never offered.
    canonical_root = kwargs.get("canonical_root", ALLOWED_DIRECTORY)
    allow_empty = (source.parent == canonical_root and
                   bool(re.fullmatch(r"favorites[\w.\-\[\]]*\.ini\.asr-backup-[0-9]{8}T[0-9]{12}Z", source.name, re.I))
                   and metadata.st_uid == os.geteuid() and stat.S_IMODE(metadata.st_mode) == 0o600)
    rows = recovery_entries(recovered, allow_empty=allow_empty)
    if sample_fingerprint(rows) in PRISTINE_SAMPLE_FINGERPRINTS:
        raise ValueError("This matches a verified pristine stock demo sample; it is not a personal Favorites backup.")
    return recovered, metadata, rows


def recovery_inventory(canonical_root: Path = ALLOWED_DIRECTORY,
                       migrations: Path = Path("/var/lib/allscan-reimagined/migrations"),
                       web_roots: tuple[Path, ...] = (Path("/var/www/html"), Path("/srv/http"))) -> list[dict[str, Any]]:
    import datetime
    found: dict[str, dict[str, Any]] = {}
    for web_root in web_roots:
        paths = []
        for directory in (canonical_root, migrations, web_root / "allscan", web_root / "asr"):
            if not directory.is_symlink():
                paths.extend(sorted(directory.glob("favorites*"))[:200])
        for directory in sorted(web_root.glob("allscan.bak.*"))[:100]:
            if not directory.is_symlink():
                paths.extend(directory / name for name in ("favorites.ini", "favorites-Sample.ini"))
        for source in paths:
            try:
                raw, metadata, rows = recovery_payload(source, allowed_root=web_root,
                    canonical_root=canonical_root, migrations=migrations)
            except (OSError, ValueError, UnicodeError):
                continue
            found[str(source)] = {"path": str(source), "exists": True, "symlink": False,
                "readable": os.access(source, os.R_OK), "bytes": len(raw), "recoverable": True,
                "entryCount": len(rows), "modified": datetime.datetime.fromtimestamp(
                    metadata.st_mtime, datetime.timezone.utc).isoformat()}
    return list(found.values())


def validate_favorites(requested: str, allowed: Path = ALLOWED_DIRECTORY) -> Path:
    path = Path(requested).resolve(strict=True)
    root = allowed.resolve(strict=True)
    if path.parent != root or not path.is_file() or not FAVORITES_NAME.fullmatch(path.name):
        raise ValueError("Favorites path is not allowed.")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("Favorites file is unexpectedly large.")
    return path


def read_state(path: Path = STATE_FILE) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "files": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("files", {}), dict):
        raise ValueError("Favorites user state is invalid.")
    data.setdefault("version", 1)
    data.setdefault("files", {})
    return data


def atomic_write(path: Path, content: str, metadata: os.stat_result | None = None,
                 default_owner: tuple[int, int] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix=".asr-favorites-")
    temporary = Path(temporary_name)
    try:
        if metadata:
            os.fchmod(descriptor, stat.S_IMODE(metadata.st_mode))
            os.fchown(descriptor, metadata.st_uid, metadata.st_gid)
        else:
            os.fchmod(descriptor, 0o664)
            if default_owner is not None:
                os.fchown(descriptor, *default_owner)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def write_state(data: dict[str, Any], path: Path = STATE_FILE) -> None:
    metadata = path.stat() if path.exists() else None
    atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n", metadata)


def file_state(state: dict[str, Any], favorites: Path) -> dict[str, Any]:
    files = state.setdefault("files", {})
    entry = files.setdefault(favorites.name, {})
    entry.setdefault("nodes", {})
    return entry


def render(rows: list[dict[str, str]]) -> str:
    blocks = []
    for row in rows:
        command = row["command"] or f"rpt cmd %node% ilink 3 {row['node']}"
        blocks.append(
            f"label[] = {encode_ini_value(row['label'])}\n"
            f"cmd[] = {encode_ini_value(command)}"
        )
    return "\n\n".join(blocks).rstrip() + "\n"


def discover_supermon(explicit: str = "", candidates: tuple[Path, ...] = SUPERM0N_CANDIDATES) -> Path | None:
    # This helper runs as root for the web user. Import only from the known
    # Supermon locations, never from an arbitrary caller-supplied path.
    if explicit and Path(explicit) not in candidates:
        raise ValueError("Supermon import source must be a known Supermon Favorites file.")
    paths = (Path(explicit),) if explicit else candidates
    for path in paths:
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_BYTES:
            return path
    return None


def read_import_source(path: Path) -> str:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Supermon import source is not a regular file.")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Supermon import source is unexpectedly large.")
    return data.decode("utf-8", errors="replace")
def preview_import(favorites: Path, source: Path) -> dict[str, Any]:
    incoming = parse_supermon(read_import_source(source))
    existing = parse_allscan(favorites.read_text(encoding="utf-8", errors="replace"))
    existing_nodes = {row["node"] for row in existing}
    additions = [row for row in incoming if row["node"] not in existing_nodes]
    conflicts = [row for row in incoming if row["node"] in existing_nodes]
    return {
        "ok": True,
        "source": str(source),
        "detected": len(incoming),
        "additions": additions,
        "existing": conflicts,
        "malformed": len(incoming) == 0,
    }


def upstream_order_preview(favorites: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Preview a conflict-safe import of physical favorites.ini ordering."""
    raw = favorites.read_bytes()
    content = raw.decode("utf-8")
    # Stock AllScan includes a blank-command "=== SELECT ===" menu selector,
    # which is not a Favorites node. Validate every pair before ignoring it.
    labels = []
    commands = []
    for line in content.splitlines():
        match = ASSIGNMENT.match(line)
        if match:
            (labels if match.group(1).lower() == "label" else commands).append(decode_ini_value(match.group(2)))
    if len(labels) != len(commands):
        raise ValueError("Favorites file contains unmatched label/cmd records; review manually.")
    upstream = []
    for label, command in zip(labels, commands):
        node = command_node(command) or label_node(label)
        if NODE_VALUE.fullmatch(node):
            upstream.append(node)
        elif command == "" and re.fullmatch(r"[-=*\s]*SELECT[-=*\s]*", label, re.I):
            continue
        else:
            raise ValueError("Favorites file contains unrecognized records; review manually.")
    if not upstream or len(upstream) != len(set(upstream)):
        raise ValueError("Upstream Favorites order is empty or contains duplicate nodes.")
    entry = state.get("files", {}).get(favorites.name, {})
    custom = entry.get("order")
    if custom is not None and (not isinstance(custom, list) or not all(isinstance(node, str) for node in custom)
                               or len(custom) != len(set(custom)) or sorted(custom) != sorted(upstream)):
        raise ValueError("Custom and upstream Favorites memberships differ; reconcile before importing order.")
    token = hashlib.sha256(raw + b"\0" + json.dumps(entry, sort_keys=True).encode()).hexdigest()
    return {"ok": True, "upstreamOrder": upstream, "customOrder": custom,
            "different": custom is not None and custom != upstream, "token": token}


def upstream_export_preview(favorites: Path, state: dict[str, Any]) -> dict[str, Any]:
    """Only support plain, adjacent label/cmd records; refuse ambiguous INI layouts."""
    raw = favorites.read_bytes()
    content = raw.decode("utf-8")
    endings = set(re.findall(r"\r\n|\r|\n", content))
    if len(endings) > 1 or "\r" in endings:
        raise ValueError("Mixed or nonstandard line endings: export requires manual review.")
    newline = "\r\n" if "\r\n" in endings else "\n"
    lines = content.splitlines(keepends=True)
    records: list[tuple[str, str]] = []
    starts: list[int] = []
    ends: list[int] = []
    index = 0
    while index < len(lines):
        label = ASSIGNMENT.match(lines[index].rstrip("\r\n"))
        if label and label.group(1).lower() == "label":
            if index + 1 >= len(lines):
                raise ValueError("Unpaired Favorites label; export aborted.")
            cmd = ASSIGNMENT.match(lines[index + 1].rstrip("\r\n"))
            if not cmd or cmd.group(1).lower() != "cmd":
                raise ValueError("Nonadjacent label/cmd entries; export aborted to preserve file layout.")
            label_value = decode_ini_value(label.group(2))
            command_value = decode_ini_value(cmd.group(2))
            node = command_node(command_value) or label_node(label_value)
            if not NODE_VALUE.fullmatch(node):
                if not records and command_value == "" and re.fullmatch(r"[-=*\s]*SELECT[-=*\s]*", label_value, re.I):
                    index += 2  # Preserve the stock selector outside the reorderable span.
                    continue
                raise ValueError("Unrecognized Favorites node; export aborted.")
            records.append((node, "".join(lines[index:index + 2])))
            starts.append(index)
            ends.append(index + 2)
            index += 2
        else:
            if label and label.group(1).lower() == "cmd":
                raise ValueError("Unpaired Favorites command; export aborted.")
            index += 1
    upstream = [node for node, _ in records]
    if not records:
        raise ValueError("Favorites file has no recognized label/cmd records to reorder.")
    desired = state.get("files", {}).get(favorites.name, {}).get("order")
    if not isinstance(desired, list) or not desired:
        raise ValueError("No custom ASR order to export.")
    if (not all(isinstance(node, str) for node in desired) or len(set(upstream)) != len(upstream)
            or len(desired) != len(upstream) or sorted(desired) != sorted(upstream)):
        raise ValueError("Favorites membership differs or contains duplicates; reconcile before exporting.")
    # Only whitespace may separate records: otherwise comments/sections could be displaced.
    for left, right in zip(ends, starts[1:]):
        if any(line.strip() for line in lines[left:right]):
            raise ValueError("Comments or sections between Favorites entries; export requires manual review.")
    by_node = dict(records)
    spans = ["".join(lines[left:right]) for left, right in zip(ends, starts[1:])]
    # Newline termination belongs to the destination slot, not the moved record.
    # Otherwise moving an unterminated final command into the middle joins it
    # directly to the next label and corrupts the Favorites file.
    replacement = "".join(
        by_node[node].removesuffix(newline)
        + (newline if records[i][1].endswith(newline) else "")
        + (spans[i] if i < len(spans) else "")
        for i, node in enumerate(desired)
    )
    rewritten = "".join(lines[:starts[0]]) + replacement + "".join(lines[ends[-1]:])
    token = hashlib.sha256(raw + b"\0" + json.dumps(state.get("files", {}).get(favorites.name, {}), sort_keys=True).encode()).hexdigest()
    return {"ok": True, "token": token, "upstreamOrder": upstream, "customOrder": desired,
            "different": upstream != desired, "content": rewritten}


def manage_recovery(args: argparse.Namespace, canonical_root: Path = ALLOWED_DIRECTORY,
                    web_root: Path = Path("/var/www/html"),
                    migrations: Path = Path("/var/lib/allscan-reimagined/migrations")) -> dict[str, Any]:
    import datetime
    favorites = Path(args.file)
    if favorites.parent != canonical_root or not FAVORITES_NAME.fullmatch(favorites.name) or favorites.is_symlink():
        raise ValueError("Recovery target must be a canonical Favorites filename.")
    source = Path(args.source)
    if web_root == Path("/var/www/html") and source.is_relative_to(Path("/srv/http")):
        web_root = Path("/srv/http")
    recovered, source_metadata, entries = recovery_payload(
        source, allowed_root=web_root, canonical_root=canonical_root, migrations=migrations)
    if canonical_root.resolve(strict=True) != canonical_root:
        raise ValueError("Canonical Favorites directory must not be a symbolic link.")
    current, metadata = read_recovery_file(favorites) if favorites.exists() else (b"", None)
    target_identity = None if metadata is None else (metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns, metadata.st_ctime_ns)
    token = hashlib.sha256(json.dumps([str(favorites), str(source), target_identity,
        hashlib.sha256(current).hexdigest(), hashlib.sha256(recovered).hexdigest(),
        source_metadata.st_dev, source_metadata.st_ino, source_metadata.st_mtime_ns, source_metadata.st_ctime_ns]).encode()).hexdigest()
    if args.action == "preview-recovery":
        return {"ok": True, "source": str(source), "target": str(favorites),
                "bytes": len(recovered), "existingBytes": len(current), "token": token,
                "modified": datetime.datetime.fromtimestamp(source_metadata.st_mtime, datetime.timezone.utc).isoformat(),
                "entryCount": len(entries), "entries": [
                    {"section": row["section"], "label": row["label"][:200], "command": row["command"]}
                    for row in entries[:100]]}
    if args.value != token:
        raise ValueError("Recovery source or target changed; preview again.")
    if current == recovered:
        return {"ok": True, "changed": False}
    # A missing canonical file is not equivalent to an intentionally empty file.
    # Keep the missing-target case explicit and never traverse a linked parent.
    if canonical_root.resolve(strict=True) != canonical_root:
        raise ValueError("Canonical Favorites directory must not be a symbolic link.")
    backup = favorites.with_name(favorites.name + ".asr-backup-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(current)
        handle.flush()
        os.fsync(handle.fileno())
    directory_fd = os.open(canonical_root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
    check = manage_recovery(argparse.Namespace(action="preview-recovery", file=args.file, source=args.source),
                            canonical_root, web_root, migrations)
    if check["token"] != token:
        raise ValueError("Recovery files changed; original backup retained, restore cancelled.")
    # Missing target inherits the canonical directory's owner/group, not root:root.
    directory_metadata = canonical_root.stat()
    atomic_write(favorites, recovered.decode("utf-8"), metadata,
                 default_owner=(directory_metadata.st_uid, directory_metadata.st_gid))
    if read_recovery_file(favorites)[0] != recovered:
        raise ValueError("Recovery verification failed; original backup retained.")
    return {"ok": True, "changed": True, "backup": str(backup)}


def manage(args: argparse.Namespace) -> dict[str, Any]:
    if args.action in ("preview-recovery", "restore-backup"):
        return manage_recovery(args)
    favorites = validate_favorites(args.file)
    state = read_state()
    entry = file_state(state, favorites)
    nodes = entry["nodes"]
    rows = parse_allscan(favorites.read_text(encoding="utf-8", errors="replace"))
    row_nodes = [row["node"] for row in rows]

    if args.action == "edit-file":
        # The web API sends a base64 JSON envelope; the helper holds the shared
        # Favorites lock and never writes before preserving the exact original.
        request = json.loads(base64.b64decode(args.value, validate=True))
        expected = request.get("expectedHash", "")
        original = favorites.read_bytes()
        if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected) or hashlib.sha256(original).hexdigest() != expected:
            raise ValueError("Favorites file changed; reload before editing.")
        new = base64.b64decode(request.get("contentBase64", ""), validate=True)
        if len(new) > MAX_BYTES or b"\0" in new:
            raise ValueError("Invalid or oversized Favorites content.")
        new.decode("utf-8")
        if not new.strip() and original.strip():
            raise ValueError("Refusing to replace a populated Favorites file with empty content.")
        if new == original:
            return {"ok": True, "changed": False}
        import datetime
        backup = favorites.with_name(favorites.name + ".asr-backup-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(original)
            handle.flush()
            os.fsync(handle.fileno())
        if favorites.read_bytes() != original:
            raise ValueError("Favorites changed during edit; backup preserved and write cancelled.")
        atomic_write(favorites, new.decode("utf-8"), favorites.stat())
        return {"ok": True, "changed": True, "backup": str(backup)}

    if args.action == "export-upstream-order":
        preview = upstream_export_preview(favorites, state)
        if args.value != preview["token"]:
            raise ValueError("Favorites changed since preview; review again before applying.")
        if not preview["different"]:
            return {"ok": True, "changed": False}
        metadata = favorites.stat()
        import datetime
        backup = favorites.with_name(favorites.name + ".asr-backup-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(favorites.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
        if upstream_export_preview(favorites, read_state())["token"] != preview["token"]:
            raise ValueError("Favorites changed before write; backup retained, export aborted.")
        atomic_write(favorites, preview["content"], metadata)
        return {"ok": True, "changed": True, "backup": str(backup)}
    if args.action == "import-upstream-order":
        preview = upstream_order_preview(favorites, state)
        if args.value != preview["token"]:
            raise ValueError("Favorites changed since preview; review again before applying.")
        entry["order"] = preview["upstreamOrder"]
        write_state(state)
        return {"ok": True, "changed": bool(preview["different"]), "count": len(preview["upstreamOrder"])}
    if args.action == "update-description":
        if args.node not in row_nodes:
            raise ValueError("Favorite was not found.")
        value = args.value.strip()
        if not value or len(value) > 200 or any(ord(char) < 32 for char in value):
            raise ValueError("Description is invalid.")
        nodes.setdefault(args.node, {})["description"] = value
    elif args.action == "reset-description":
        nodes.setdefault(args.node, {}).pop("description", None)
    elif args.action == "set-color":
        value = args.value.strip()
        if value and not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
            raise ValueError("Color must use #RRGGBB.")
        if value:
            nodes.setdefault(args.node, {})["color"] = value
        else:
            nodes.setdefault(args.node, {}).pop("color", None)
    elif args.action == "reset-appearance":
        for data in nodes.values():
            if isinstance(data, dict):
                data.pop("color", None)
    elif args.action == "reorder":
        order = json.loads(args.value)
        if not isinstance(order, list) or sorted(map(str, order)) != sorted(row_nodes):
            raise ValueError("Reorder list must contain every current Favorite exactly once.")
        # One shared ordering source: update AllScan's file and ASR metadata
        # together under the existing exclusive Favorites lock.
        entry["order"] = list(map(str, order))
        preview = upstream_export_preview(favorites, state)
        if preview["different"]:
            original = favorites.read_bytes()
            import datetime
            backup = favorites.with_name(favorites.name + ".asr-backup-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
            with open(backup, "xb") as handle:
                handle.write(original)
                handle.flush()
                os.fsync(handle.fileno())
            if favorites.read_bytes() != original:
                raise ValueError("Favorites changed during reorder; backup retained, write cancelled.")
            atomic_write(favorites, preview["content"], favorites.stat())
    elif args.action == "reset-order":
        # The shared AllScan file is authoritative after a reset.
        entry.pop("order", None)
    elif args.action == "reset-favorite":
        nodes.pop(args.node, None)
    elif args.action == "import":
        source = discover_supermon(args.source)
        if not source:
            raise ValueError("No compatible Supermon Favorites file was found.")
        preview = preview_import(favorites, source)
        if preview["malformed"]:
            raise ValueError("Supermon Favorites file contains no compatible entries.")
        additions = preview["additions"]
        if additions:
            metadata = favorites.stat()
            atomic_write(Path(str(favorites) + ".bak"), favorites.read_text(encoding="utf-8"), metadata)
            atomic_write(favorites, render(rows + additions), metadata)
        entry["lastImport"] = {"source": str(source), "added": len(additions)}
        write_state(state)
        return {**preview, "changed": bool(additions), "added": len(additions)}

    write_state(state)
    return {"ok": True, "changed": True}


def self_test() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-favorites-manager-") as directory:
        root = Path(directory)
        sample = (
            'label[] = "W7XYZ Phoenix, Arizona 12345"\n'
            'cmd[] = "rpt cmd %node% ilink 3 12345"\n'
        )
        rows = parse_allscan(sample)
        assert rows[0]["node"] == "12345"
        assert decode_ini_value('"Phoenix, \\"Valley\\""') == 'Phoenix, "Valley"'
        legacy = '[favorites]\n54321 = "Phoenix Club, Main Site"\n'
        imported = parse_supermon(legacy)
        assert imported == [{
            "node": "54321",
            "label": "Phoenix Club, Main Site 54321",
            "command": "rpt cmd %node% ilink 3 54321",
        }]
        favorites_dir = root / "etc"
        favorites_dir.mkdir()
        favorites = favorites_dir / "favorites.ini"
        favorites.write_text(sample, encoding="utf-8")
        source = root / "supermon.ini"
        source.write_text(legacy + '67890 = "Quoted, \\"Description\\""\n', encoding="utf-8")
        preview = preview_import(favorites, source)
        assert preview["detected"] == 2
        assert preview["additions"][1]["label"] == 'Quoted, "Description" 67890'
        malformed = root / "bad.ini"
        malformed.write_text("not favorites", encoding="utf-8")
        assert preview_import(favorites, malformed)["malformed"] is True

        state_path = root / "favorites-user.json"
        expected_state = {
            "version": 1,
            "files": {
                "favorites.ini": {
                    "order": ["12345"],
                    "nodes": {
                        "12345": {
                            "description": "Phoenix Club Repeater",
                            "color": "#123456",
                        },
                    },
                },
            },
        }
        write_state(expected_state, state_path)
        assert read_state(state_path) == expected_state
        merged = rows + preview["additions"]
        rendered = render(merged)
        assert "W7XYZ Phoenix, Arizona 12345" in rendered
        assert 'Quoted, \\"Description\\" 67890' in rendered
        # #138: order synchronization must be preview-only until explicitly applied.
        second = ('label[] = "N0ABC 54321"\n'
                  'cmd[] = "rpt cmd %node% ilink 3 54321"\n')
        favorites.write_text(sample + second, encoding="utf-8")
        order_state = {"files": {"favorites.ini": {"order": ["54321", "12345"]}}}
        before = favorites.read_bytes()
        imported_order = upstream_order_preview(favorites, order_state)
        assert imported_order["upstreamOrder"] == ["12345", "54321"]
        assert imported_order["different"] is True
        exported_order = upstream_export_preview(favorites, order_state)
        assert exported_order["different"] is True
        assert exported_order["content"].index("54321") < exported_order["content"].index("12345")
        assert favorites.read_bytes() == before
        assert upstream_export_preview(favorites, order_state)["token"] == exported_order["token"]
        for invalid in (["54321", "99999"], ["12345", "12345"]):
            try:
                upstream_export_preview(favorites, {"files": {"favorites.ini": {"order": invalid}}})
            except ValueError:
                pass
            else:
                raise AssertionError("Ambiguous Favorites membership was accepted")
        favorites.write_text(sample + "# preserve comment\n" + second, encoding="utf-8")
        try:
            upstream_export_preview(favorites, order_state)
        except ValueError:
            pass
        else:
            raise AssertionError("Inter-record comment was silently reordered")

        # Import reads only the known Supermon files, never a caller path.
        private = root / "private.conf"
        private.write_text("[secret]\n12345 = private\n", encoding="utf-8")
        for requested in (str(private), "/etc/asterisk/iax.conf", str(source)):
            try:
                discover_supermon(requested)
            except ValueError:
                pass
            else:
                raise AssertionError(f"Unlisted Supermon import source was accepted: {requested}")
        linked_candidate = root / "linked-supermon.ini"
        linked_candidate.symlink_to(private)
        assert discover_supermon("", (linked_candidate,)) is None
        assert discover_supermon(str(linked_candidate), (linked_candidate,)) is None
        assert discover_supermon(str(source), (linked_candidate, source)) == source
        try:
            read_import_source(linked_candidate)
        except OSError:
            pass
        else:
            raise AssertionError("Supermon import source followed a symlink.")
        linked_lock = root / "linked.lock"
        linked_lock.symlink_to(root / "lock-created-through-link")
        try:
            open_lock(linked_lock)
        except OSError:
            pass
        else:
            raise AssertionError("Favorites lock followed a symlink.")
        assert not (root / "lock-created-through-link").exists()
        os.close(open_lock(root / "regular.lock"))
    print("Favorites metadata and Supermon import self-test: ok")
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("action", nargs="?", choices=(
        "preview-import", "import", "update-description", "reset-description",
        "set-color", "reset-appearance", "reorder", "reset-order", "reset-favorite",
        "preview-upstream-order", "import-upstream-order",
        "preview-export-upstream-order", "export-upstream-order", "edit-file", "preview-recovery", "restore-backup", "list-recovery",
    ))
    parser.add_argument("--file", default="")
    parser.add_argument("--node", default="")
    parser.add_argument("--value", default="")
    parser.add_argument("--source", default="")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if os.geteuid() != 0:
        raise PermissionError("Favorites manager must run as root.")
    if args.action == "list-recovery":
        print(json.dumps({"ok": True, "files": recovery_inventory()}))
        return 0
    if args.action in ("preview-recovery", "restore-backup") and not Path(args.file).exists():
        favorites = Path(args.file)
        if favorites.parent != ALLOWED_DIRECTORY or not FAVORITES_NAME.fullmatch(favorites.name) or favorites.is_symlink():
            raise ValueError("Missing recovery target must be a canonical Favorites filename.")
    else:
        favorites = validate_favorites(args.file)
    source = discover_supermon(args.source) if args.action in ("preview-import", "import") else None
    if args.action == "preview-export-upstream-order":
        preview = upstream_export_preview(favorites, read_state())
        preview.pop("content")
        print(json.dumps(preview))
        return 0
    if args.action == "preview-upstream-order":
        print(json.dumps(upstream_order_preview(favorites, read_state())))
        return 0
    if args.action == "preview-import":
        if not source:
            print(json.dumps({"ok": True, "available": False}))
        else:
            print(json.dumps({"available": True, **preview_import(favorites, source)}))
        return 0
    with os.fdopen(open_lock(LOCK_FILE), "rb") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        print(json.dumps(manage(args)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        raise SystemExit(1)
