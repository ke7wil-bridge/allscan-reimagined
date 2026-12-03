#!/usr/bin/env python3
"""Local ASR backup, authenticated encryption, validation and scoped recovery (#127)."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import hmac
import secrets
import gzip
import getpass
import warnings
import sys
import fcntl
import io
import json
import os
from pathlib import Path
import platform
import stat
import re
import tarfile

FILES = ("config.json", "secrets.json", "station-map-cache.json")
SCHEMA = 1
MAX_FILE = 16 * 1024 * 1024
MAX_MANIFEST = 64 * 1024
MAX_FAVORITES = 16
MAX_FAVORITE_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE = 3 * MAX_FILE + (MAX_FAVORITES + 1) * MAX_FAVORITE_BYTES + MAX_MANIFEST + 1024 * 1024
ENCRYPTED_MAGIC = b'ASRBACKUP\x02'
SALT_BYTES = 16
NONCE_BYTES = 12
HEADER_BYTES = len(ENCRYPTED_MAGIC) + SALT_BYTES + NONCE_BYTES
MAX_ENCRYPTED = MAX_ARCHIVE + HEADER_BYTES + 16


def snapshot(source: Path, version: str, favorites: Path | None = None, selected: tuple[str, ...] = ()) -> tuple[dict, dict]:
    if not source.is_dir() or source.is_symlink():
        raise ValueError("Configuration directory is missing or a symlink")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9_.:+ -]{1,128}", version):
        raise ValueError("Invalid version")
    records = {}
    data = {}
    directory = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
        for name in FILES:
            content = read_config_file(directory, name)
            if content is None:
                continue
            data[name] = content
            records[name] = {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
    finally:
        os.close(directory)
    if selected:
        if (favorites is None or len(selected) > MAX_FAVORITES or len(set(selected)) != len(selected)
                or any(not favorite_name(name) for name in selected)):
            raise ValueError("Invalid Favorites selection")
        directory = os.open(favorites, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in (*selected, "favorites-user.json"):
                if name != "favorites-user.json" and not favorite_name(name):
                    raise ValueError("Invalid Favorites filename")
                content = read_config_file(directory, name, MAX_FAVORITE_BYTES, name.endswith(".json"))
                if content is None:
                    if name == "favorites-user.json":
                        continue
                    raise ValueError("Selected Favorites file missing")
                member = "favorites/" + name
                data[member] = content
                records[member] = {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
            for name in (*selected, "favorites-user.json"):
                if read_config_file(directory, name, MAX_FAVORITE_BYTES, name.endswith(".json")) != data.get("favorites/" + name):
                    raise ValueError("Favorites changed during snapshot")
        finally:
            os.close(directory)
    if "config.json" not in data:
        raise ValueError("ASR config.json is required")
    manifest = {"schema": 2 if selected else SCHEMA, "createdUtc": datetime.now(timezone.utc).isoformat(),
                "asrVersion": version, "architecture": platform.machine(),
                "system": platform.system(), "files": records,
                "containsSensitiveData": True, "restoreSupported": False}
    return manifest, data


def archive_bytes(manifest: dict, data: dict) -> bytes:
    payload = json.dumps(manifest, indent=2, sort_keys=True).encode() + b"\n"
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, content in [("manifest.json", payload), *data.items()]:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = stat.S_IRUSR | stat.S_IWUSR
            info.mtime = 0
            archive.addfile(info, io.BytesIO(content))
    result = stream.getvalue()
    if len(result) > MAX_ARCHIVE:
        raise ValueError("Backup exceeds size limit")
    return result


def write_archive(destination: Path, data: bytes):
    directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        private_write(directory, destination.name, data)
        os.fsync(directory)
    finally:
        os.close(directory)


def export(source: Path, destination: Path, version: str, password: bytes | None = None, favorites: Path | None = None, selected: tuple[str, ...] = ()) -> dict:
    if selected and password is None:
        raise ValueError("Favorites backups require authenticated encryption")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Destination already exists; refusing overwrite")
    manifest, data = snapshot(source, version, favorites, selected)
    payload = archive_bytes(manifest, data)
    if password is not None:
        payload = encrypt_archive(payload, password)
    write_archive(destination, payload)
    return {"ok": True, "archive": str(destination), "files": sorted(data),
            "containsSensitiveData": True, "restoreSupported": False,
            "encrypted": password is not None}


def encryption_backend():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
        from cryptography.exceptions import InvalidTag
    except ImportError:
        raise ValueError("Encrypted backups require the python3-cryptography package") from None
    return AESGCM, Scrypt, InvalidTag


def derive_key(password: bytes, salt: bytes, creating: bool = False) -> bytes:
    if not isinstance(password, bytes) or not (1 <= len(password) <= 1024):
        raise ValueError("Invalid backup passphrase")
    if creating and len(password.decode("utf-8", errors="ignore")) < 16:
        raise ValueError("Choose a backup passphrase of at least 16 characters")
    _, Scrypt, _ = encryption_backend()
    return Scrypt(salt=salt, length=32, n=2**17, r=8, p=1).derive(password)


def encrypt_archive(payload: bytes, password: bytes) -> bytes:
    AESGCM, _, _ = encryption_backend()
    salt = secrets.token_bytes(SALT_BYTES)
    nonce = secrets.token_bytes(NONCE_BYTES)
    header = ENCRYPTED_MAGIC + salt + nonce
    key = derive_key(password, salt, creating=True)
    return header + AESGCM(key).encrypt(nonce, payload, header)


def decrypt_archive(payload: bytes, password: bytes | None) -> tuple[bytes, bool]:
    if not payload.startswith(ENCRYPTED_MAGIC):
        if password is not None:
            raise ValueError("Expected an encrypted ASR backup")
        return payload, False
    if password is None:
        raise ValueError("Encrypted backup requires --encrypted")
    if not HEADER_BYTES + 16 <= len(payload) <= MAX_ENCRYPTED:
        raise ValueError("Invalid encrypted backup size")
    AESGCM, _, InvalidTag = encryption_backend()
    header = payload[:HEADER_BYTES]
    salt = header[len(ENCRYPTED_MAGIC):len(ENCRYPTED_MAGIC)+SALT_BYTES]
    nonce = header[-NONCE_BYTES:]
    try:
        plain = AESGCM(derive_key(password, salt)).decrypt(nonce, payload[HEADER_BYTES:], header)
    except InvalidTag:
        raise ValueError("Backup authentication failed: incorrect passphrase or damaged backup") from None
    return plain, True


def favorite_name(name: str) -> bool:
    return bool(re.fullmatch(r"favorites[A-Za-z0-9_.\-\[\]]{0,100}\.ini", name, re.I))


def favorite_member(name: str) -> bool:
    return name.startswith("favorites/") and (name == "favorites/favorites-user.json" or favorite_name(name[len("favorites/"):]))


def read_config_file(directory: int, name: str, limit: int = MAX_FILE, json_required: bool = True) -> bytes | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("Cannot safely read configuration member") from None
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > limit:
            raise ValueError("Invalid configuration member")
        content = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        if len(content) != before.st_size or (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("Configuration changed during read")
    if json_required:
        strict_object(content)
    return content


def strict_object(raw: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ValueError("Non-finite JSON number")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Invalid JSON object") from None
    if not isinstance(value, dict):
        raise ValueError("Expected JSON object")
    return value


def _read_backup(path: Path, password: bytes | None = None, include_members: bool = False):
    """Read and verify a legacy export, never extract or apply it."""
    members = {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_ENCRYPTED:
                raise ValueError("Invalid backup file")
            payload = stream.read(MAX_ENCRYPTED + 1)
            if len(payload) != info.st_size:
                raise ValueError("Backup changed during read")
            payload, encrypted = decrypt_archive(payload, password)
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as compressed:
                raw = compressed.read(MAX_ARCHIVE + 1)
            if len(raw) > MAX_ARCHIVE:
                raise ValueError("Backup exceeds decompressed size limit")
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
                for member in archive:
                    name = member.name
                    if (name not in ("manifest.json", *FILES) and not favorite_member(name)) or name in members:
                        raise ValueError("Unexpected or duplicate archive member")
                    limit = MAX_MANIFEST if name == "manifest.json" else MAX_FAVORITE_BYTES if favorite_member(name) else MAX_FILE
                    if not member.isfile() or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or not 0 <= member.size <= limit:
                        raise ValueError("Invalid archive member type or size")
                    source = archive.extractfile(member)
                    if source is None:
                        raise ValueError("Unreadable archive member")
                    with source:
                        content = source.read(limit + 1)
                    if len(content) != member.size:
                        raise ValueError("Archive member size mismatch")
                    members[name] = content
    except (OSError, tarfile.TarError, EOFError, OverflowError):
        raise ValueError("Could not read backup archive") from None

    if not {"manifest.json", "config.json"} <= members.keys():
        raise ValueError("Missing required backup member")
    manifest = strict_object(members.pop("manifest.json"))
    if type(manifest.get("schema")) is not int or manifest["schema"] not in (SCHEMA, 2):
        raise ValueError("Unsupported backup schema")
    if manifest.get("containsSensitiveData") is not True or manifest.get("restoreSupported") is not False:
        raise ValueError("Unsupported backup flags")
    favorites = [name for name in members if favorite_member(name)]
    if favorites and (not encrypted or manifest["schema"] != 2 or len(favorites) > MAX_FAVORITES + 1):
        raise ValueError("Invalid Favorites archive scope")
    if manifest["schema"] == 2 and not any(name.lower().endswith(".ini") for name in favorites):
        raise ValueError("Missing selected Favorites files")
    records = manifest.get("files")
    if not isinstance(records, dict) or records.keys() != members.keys():
        raise ValueError("Archive and manifest file lists differ")
    for name, content in members.items():
        record = records[name]
        if not isinstance(record, dict) or type(record.get("bytes")) is not int or record["bytes"] != len(content):
            raise ValueError("Manifest size mismatch")
        if record.get("sha256") != hashlib.sha256(content).hexdigest():
            raise ValueError("Manifest checksum mismatch")
        if name.endswith(".json"):
            strict_object(content)
    metadata = {}
    for field in ("asrVersion", "createdUtc", "architecture", "system"):
        value = manifest.get(field)
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:+ -]{1,128}", value):
            raise ValueError("Invalid backup metadata")
        metadata[field] = value
    config = strict_object(members["config.json"])
    bridges = config.get("bridges", [])
    if not isinstance(bridges, list) or any(not isinstance(row, dict) for row in bridges):
        raise ValueError("Invalid bridge list")
    result = {
        "ok": True, "schema": manifest["schema"], **metadata, "files": sorted(members),
        "bridgeCount": len(bridges), "containsSensitiveData": True, "encrypted": encrypted,
        "restoreSupported": False,
        "architectureMatches": metadata["architecture"] == platform.machine(),
        "systemMatches": metadata["system"] == platform.system(),
    }
    return (result, config, members) if include_members else (result, config)


def inspect_backup(path: Path, password: bytes | None = None) -> dict:
    return _read_backup(path, password)[0]


def node_number(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool) and re.fullmatch(r"[0-9]{1,10}", str(value)):
        number = int(value)
        return number if number > 0 else None
    return None


def node_layout(config: dict) -> tuple[int | None, set[int], list[str]]:
    issues = []
    primary = node_number(config.get("node"))
    if primary is None:
        issues.append("missing-or-invalid-primary-node")
    bridges = config.get("bridges", [])
    if not isinstance(bridges, list):
        return primary, set(), [*issues, "invalid-bridge-list"]
    nodes = set()
    assignments = {}
    ids = set()
    for row in bridges:
        if not isinstance(row, dict):
            issues.append("invalid-bridge")
            continue
        bridge_id = row.get("id")
        if not isinstance(bridge_id, str) or not bridge_id or bridge_id in ids:
            issues.append("missing-or-duplicate-bridge-id")
        else:
            ids.add(bridge_id)
        node = node_number(row.get("node"))
        if node is None:
            issues.append("missing-or-invalid-bridge-node")
        else:
            if node == primary:
                issues.append("primary-bridge-node-conflict")
            # Match the Settings controller's explicit unified transport rule.
            unified = (node == 1999 and str(row.get("node")) == "1999"
                       and row.get("mode") in {"dmr", "ysf", "p25", "nxdn", "m17"}
                       and row.get("cardType") in {"net", "dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"})
            if node in assignments and not (unified and assignments[node]):
                issues.append("duplicate-bridge-node")
            assignments[node] = unified
            nodes.add(node)
    return primary, nodes, sorted(set(issues))


def preview_backup(path: Path, target: Path, version: str, password: bytes | None = None) -> dict:
    """Read-only comparison; not authorization to install or migrate."""
    result, source_config = _read_backup(path, password)
    directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
        content = read_config_file(directory, "config.json")
    finally:
        os.close(directory)
    if content is None:
        raise ValueError("Target configuration is missing")
    current = strict_object(content)
    source_node, source_bridges, source_issues = node_layout(source_config)
    current_node, current_bridges, current_issues = node_layout(current)
    blockers = ["restore-not-implemented", "runtime-ownership-and-dependencies-not-verified"]
    if version != result["asrVersion"]:
        blockers.append("version-mismatch")
    if not result["architectureMatches"] or not result["systemMatches"]:
        blockers.append("platform-mismatch")
    if source_node != current_node:
        blockers.append("primary-node-mismatch")
    if source_node in current_bridges or current_node in source_bridges:
        blockers.append("target-primary-bridge-conflict")
    if source_bridges != current_bridges:
        blockers.append("bridge-node-layout-differs")
    blockers.extend("source-" + item for item in source_issues)
    blockers.extend("target-" + item for item in current_issues)
    return {**result, "previewOnly": True, "primaryNodeMatches": source_node is not None and source_node == current_node,
            "bridgeNodeLayoutMatches": source_bridges == current_bridges,
            "versionMatches": version == result["asrVersion"],
            "blockers": sorted(set(blockers))}


SUPPORTED_MODES = {"dmr", "ysf", "p25", "nxdn", "m17", "zello", "beacon"}


def migration_rows(config: dict) -> dict:
    primary, _, issues = node_layout(config)
    if primary is None or issues:
        raise ValueError("Invalid or ambiguous migration node layout")
    rows = {}
    for row in config.get("bridges", []):
        identity = row.get("id")
        mode = row.get("mode")
        card = row.get("cardType", "standard")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", identity):
            raise ValueError("Invalid migration bridge identity")
        if not isinstance(mode, str) or mode not in SUPPORTED_MODES:
            raise ValueError("Invalid migration bridge mode")
        if card == "standard":
            role = "standard"
        elif mode in {"dmr", "ysf", "p25", "nxdn", "m17"} and card in ("net", mode + "_net"):
            role = "net"
        else:
            raise ValueError("Invalid migration bridge role")
        rows[identity] = {"mode": mode, "role": role, "node": node_number(row["node"])}
    return rows


def migration_preview(archive: Path, target: Path, version: str, password: bytes) -> dict:
    """Plan explicit node mappings without modifying either installation."""
    if password is None:
        raise ValueError("Migration preview requires authenticated encryption")
    report, saved = _read_backup(archive, password)
    if not report["encrypted"]:
        raise ValueError("Migration preview requires authenticated encryption")
    directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
        raw = read_config_file(directory, "config.json")
    finally:
        os.close(directory)
    if raw is None:
        raise ValueError("Target configuration is missing")
    current = strict_object(raw)
    incoming = migration_rows(saved)
    existing = migration_rows(current)
    mappings = []
    blockers = {"runtime-ownership-and-dependencies-not-verified", "live-migration-not-implemented"}
    if version != report["asrVersion"]:
        blockers.add("version-mismatch")
    if not report["architectureMatches"] or not report["systemMatches"]:
        blockers.add("platform-mismatch")
    for bridge_id in sorted(incoming.keys() | existing.keys()):
        before = incoming.get(bridge_id)
        after = existing.get(bridge_id)
        if before is None:
            status = "target-only-preserve"
        elif after is None:
            status = "missing-target-bridge"
            blockers.add(status)
        elif (before["mode"], before["role"]) != (after["mode"], after["role"]):
            status = "identity-conflict"
            blockers.add(status)
        else:
            status = "proposed-mapping"
        mappings.append({"bridgeId": bridge_id, "source": before, "target": after, "status": status})
    # Every mapping is informational. A shared source transport may be mapped
    # only to a single target transport; neither endpoint is provisioned here.
    routes = {}
    reverse = {}
    for row in mappings:
        if row["status"] != "proposed-mapping":
            continue
        src, dst = row["source"]["node"], row["target"]["node"]
        routes.setdefault(src, set()).add(dst)
        reverse.setdefault(dst, set()).add(src)
    if any(len(nodes) != 1 for nodes in (*routes.values(), *reverse.values())):
        blockers.add("ambiguous-shared-transport-mapping")
    return {
        "ok": True, "previewOnly": True, "encrypted": True, "migrationSupported": False,
        "sourceVersion": report["asrVersion"], "targetVersion": version,
        "sourcePrimaryNode": node_number(saved["node"]), "targetPrimaryNode": node_number(current["node"]),
        "architectureMatches": report["architectureMatches"], "systemMatches": report["systemMatches"],
        "bridgeMappings": mappings, "blockers": sorted(blockers),
    }


# Only these presentation settings are portable without runtime reconciliation.
# Do not accept service paths, authentication, credentials, node assignments,
# or bridge definitions in this operation.
DISPLAY_FIELDS = {"headerTitle": str, "maintainFriendlyNames": bool, "lowPowerMode": bool}


def display_plan(archive: Path, directory: int, version: str, password: bytes | None = None):
    info, source = _read_backup(archive, password)
    original = read_config_file(directory, "config.json")
    if original is None:
        raise ValueError("Target configuration is missing")
    current = strict_object(original)
    source_node, _, source_issues = node_layout(source)
    current_node, _, current_issues = node_layout(current)
    if (info["asrVersion"] != version or not info["systemMatches"] or not info["architectureMatches"]
            or source_node != current_node or source_issues or current_issues):
        raise ValueError("Display restore requires compatible version, platform and primary node")
    updated = dict(current)
    changed = []
    for key, expected in DISPLAY_FIELDS.items():
        if key not in source:
            continue
        value = source[key]
        if type(value) is not expected:
            raise ValueError("Invalid display preference type")
        if expected is str and (not 1 <= len(value) <= 100 or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError("Invalid display preference text")
        if key not in current or type(current[key]) is not expected or current[key] != value:
            updated[key] = value
            changed.append(key)
    encoded = (json.dumps(updated, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode()
    digest = hashlib.sha256(b"asr-display-restore-v1\0" + hashlib.sha256(original).digest() + hashlib.sha256(encoded).digest() + version.encode()).hexdigest()
    return original, encoded, {"ok": True, "scope": "display-preferences-only",
                               "changedFields": sorted(changed), "confirmation": digest,
                               "fullRestoreSupported": False}


def private_write(directory: int, name: str, data: bytes, mode: int = 0o600, owner=None):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            if owner is not None:
                os.fchown(stream.fileno(), *owner)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(name, dir_fd=directory)
        raise


def display_restore(archive: Path, target: Path, version: str, confirmation: str | None = None, password: bytes | None = None):
    """Preview or atomically replace one file with explicitly scoped preferences."""
    directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    staged = None
    try:
        fcntl.flock(directory, (fcntl.LOCK_EX if confirmation is not None else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        original, encoded, plan = display_plan(archive, directory, version, password)
        if confirmation is None:
            return {**plan, "previewOnly": True}
        if not re.fullmatch(r"[0-9a-f]{64}", confirmation) or not hmac.compare_digest(confirmation, plan["confirmation"]):
            raise ValueError("Restore preview expired or confirmation did not match")
        if not plan["changedFields"]:
            return {**plan, "applied": False, "reason": "no-changes"}
        # Preserve ownership and mode, never broaden access. Save an exclusive,
        # private pre-restore copy before the single atomic replacement.
        info = os.stat("config.json", dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o7002:
            raise ValueError("Unsafe target configuration metadata")
        nonce = secrets.token_hex(12)
        backup = "config-before-display-restore-" + nonce + ".json"
        private_write(directory, backup, original)
        os.fsync(directory)
        staging_name = ".asr-display-restore-" + nonce
        private_write(directory, staging_name, encoded, stat.S_IMODE(info.st_mode), (info.st_uid, info.st_gid))
        staged = staging_name
        latest = read_config_file(directory, "config.json")
        now = os.stat("config.json", dir_fd=directory, follow_symlinks=False)
        if latest != original or (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode) != (now.st_dev, now.st_ino, now.st_uid, now.st_gid, now.st_mode):
            raise ValueError("Target configuration changed during restore")
        os.replace(staged, "config.json", src_dir_fd=directory, dst_dir_fd=directory)
        staged = None
        try:
            os.fsync(directory)
        except OSError:
            # Replacement has already happened; distinguish durability warning
            # from an unapplied restore. Keep the pre-restore copy.
            return {**plan, "applied": True, "safetyCopy": backup, "durabilityWarning": True}
        return {**plan, "applied": True, "safetyCopy": backup}
    finally:
        if staged is not None:
            try:
                os.unlink(staged, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.close(directory)


def stage_recovery(archive: Path, destination: Path, password: bytes) -> dict:
    """Recover exact validated bytes to a new private directory, not a live install."""
    if password is None:
        raise ValueError("Staged recovery requires an authenticated encrypted backup")
    report, _, members = _read_backup(archive, password, include_members=True)
    if not report["encrypted"]:
        raise ValueError("Staged recovery requires an authenticated encrypted backup")
    if not destination.name or destination.name in {".", ".."}:
        raise ValueError("Recovery destination must be a new directory")
    parent = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    directory = None
    favorites = None
    created = False
    written = []
    favorites_written = []
    try:
        info = os.fstat(parent)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError("Recovery parent must be owned by the operator and private (0700)")
        os.mkdir(destination.name, 0o700, dir_fd=parent)
        created = True
        directory = os.open(destination.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        if any(favorite_member(name) for name in members):
            os.mkdir("favorites", 0o700, dir_fd=directory)
            favorites = os.open("favorites", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
        for name, content in sorted(members.items()):
            if favorite_member(name):
                local_name = name.split("/", 1)[1]
                private_write(favorites, local_name, content)
                favorites_written.append(local_name)
            else:
                private_write(directory, name, content)
                written.append(name)
        if favorites is not None:
            os.fsync(favorites)
        receipt = {**report, "stagedOnly": True, "installed": False,
                   "warning": "Recovered files contain plaintext sensitive data. Do not copy into a live installation.",
                   "checksums": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(members.items())}}
        # Marker written last. An interrupted directory without this receipt is not complete.
        private_write(directory, "recovery-complete.json", (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode())
        written.append("recovery-complete.json")
        os.fsync(directory)
        os.fsync(parent)
        return receipt
    except BaseException:
        if favorites is not None:
            for name in favorites_written:
                os.unlink(name, dir_fd=favorites)
        if directory is not None:
            for name in written:
                os.unlink(name, dir_fd=directory)
            if favorites is not None:
                os.rmdir("favorites", dir_fd=directory)
        if created:
            os.rmdir(destination.name, dir_fd=parent)
        raise
    finally:
        if favorites is not None:
            os.close(favorites)
        if directory is not None:
            os.close(directory)
        os.close(parent)


def inspect_browser_upload(path: Path) -> dict:
    """Internal web adapter: authenticated encrypted archive, read-only.
    The caller authenticates the administrator and enforces HTTPS and CSRF.
    The password travels through a private pipe, never argv or an environment variable.
    """
    password = sys.stdin.buffer.read(1025)
    if not 1 <= len(password) <= 1024:
        raise ValueError("Invalid backup passphrase")
    result = inspect_backup(path, password)
    return {key: result[key] for key in ("ok", "schema", "asrVersion", "createdUtc",
            "architecture", "system", "bridgeCount", "encrypted", "restoreSupported",
            "architectureMatches", "systemMatches")}


def main() -> int:
    parser = argparse.ArgumentParser(description="Export ASR config to a local mode-0600 archive. Treat as sensitive.")
    parser.add_argument("--source", type=Path, default=Path("/etc/allscan-reimagined"))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--inspect-upload", type=Path, help=argparse.SUPPRESS)
    group.add_argument("--inspect", type=Path, help="Validate an existing archive without extracting it")
    group.add_argument("--preview", type=Path, help="Compare backup to local config without applying it")
    group.add_argument("--preview-migration", type=Path, help="Review encrypted backup node mappings without applying changes")
    group.add_argument("--preview-display", type=Path, help="Preview same-node display preferences only")
    group.add_argument("--restore-display", type=Path, help="Apply confirmed display preferences only")
    group.add_argument("--stage-recovery", type=Path, help="Recover encrypted backup to a new private offline directory")
    parser.add_argument("--destination", type=Path, help="New offline recovery directory")
    parser.add_argument("--confirm", help="Confirmation from the display preview")
    parser.add_argument("--version")
    parser.add_argument("--favorites-dir", type=Path, default=Path("/etc/allscan"))
    parser.add_argument("--favorite", action="append", default=[], help="Explicit Favorites filename to include in encrypted export")
    parser.add_argument("--encrypted", action="store_true", help="Use authenticated encryption; prompt on terminal for passphrase")
    args = parser.parse_args()
    if (args.stage_recovery is None) != (args.destination is None):
        parser.error("--stage-recovery and --destination must be used together")
    if (args.stage_recovery is not None or args.preview_migration is not None) and not args.encrypted:
        parser.error("Staged recovery and migration preview require --encrypted")
    if args.favorite and (args.output is None or not args.encrypted):
        parser.error("--favorite requires encrypted export")
    if args.confirm is not None and args.restore_display is None:
        parser.error("--confirm is only valid for --restore-display")
    try:
        password = None
        if args.inspect_upload is not None:
            result = inspect_browser_upload(args.inspect_upload)
            print(json.dumps(result, sort_keys=True))
            return 0
        if args.encrypted:
            # Never fall back to echoed input or accept secrets on argv.
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                try:
                    password = getpass.getpass("Backup passphrase: ").encode("utf-8")
                    if args.output is not None and not hmac.compare_digest(password, getpass.getpass("Repeat passphrase: ").encode("utf-8")):
                        raise ValueError("Passphrases do not match")
                except (getpass.GetPassWarning, EOFError):
                    raise ValueError("Encrypted backup requires a secure interactive terminal") from None
        if args.stage_recovery is not None:
            result = stage_recovery(args.stage_recovery, args.destination, password)
        elif args.preview_migration is not None:
            if args.version is None:
                parser.error("--preview-migration requires --version")
            result = migration_preview(args.preview_migration, args.source, args.version, password)
        elif args.preview_display is not None or args.restore_display is not None:
            if args.version is None:
                parser.error("Display restore requires --version")
            if args.restore_display is not None and args.confirm is None:
                parser.error("--restore-display requires --confirm from a fresh preview")
            result = display_restore(args.preview_display or args.restore_display, args.source, args.version, args.confirm, password)
        elif args.inspect is not None:
            result = inspect_backup(args.inspect, password)
        elif args.preview is not None:
            if args.version is None:
                parser.error("--preview requires --version")
            result = preview_backup(args.preview, args.source, args.version, password)
        else:
            if args.version is None:
                parser.error("--output requires --version")
            result = export(args.source, args.output, args.version, password, args.favorites_dir, tuple(args.favorite))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": ("Backup validation failed" if args.inspect_upload is not None else str(exc)) if isinstance(exc, ValueError) else "Configuration or archive I/O failed"}))
        return 1
    if args.output is not None and not args.encrypted:
        print("WARNING: this legacy backup is unencrypted and contains sensitive data.", file=sys.stderr)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
