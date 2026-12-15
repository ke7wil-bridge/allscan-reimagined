#!/usr/bin/env python3
"""Local ASR backup, authenticated encryption, validation and scoped recovery (#127)."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import math
import subprocess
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


def distro_identity() -> str | None:
    try:
        info = platform.freedesktop_os_release()
        value = info.get("ID", "") + ":" + info.get("VERSION_ID", "")
        if re.fullmatch(r"[a-z0-9_.-]+:[a-zA-Z0-9_.-]+", value):
            return value
    except OSError:
        pass
    return None


def snapshot(source: Path, version: str, favorites: Path | None = None, selected: tuple[str, ...] = ()) -> tuple[dict, dict]:
    if not source.is_dir() or source.is_symlink():
        raise ValueError("Configuration directory is missing or a symlink")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9_.:+ -]{1,128}", version):
        raise ValueError("Invalid version")
    records = {}
    data = {}
    config_fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    favorite_fd = None
    try:
        fcntl.flock(config_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        for name in FILES:
            content = read_config_file(config_fd, name)
            if content is None:
                continue
            data[name] = content
        if selected:
            if (favorites is None or len(selected) > MAX_FAVORITES or len(set(selected)) != len(selected)
                    or any(not favorite_name(name) for name in selected)):
                raise ValueError("Invalid Favorites selection")
            favorite_fd = os.open(favorites, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            for name in (*selected, "favorites-user.json"):
                content = read_config_file(favorite_fd, name, MAX_FAVORITE_BYTES, name.endswith(".json"))
                if content is None:
                    if name == "favorites-user.json":
                        continue
                    raise ValueError("Selected Favorites file missing")
                data["favorites/" + name] = content
            for name in (*selected, "favorites-user.json"):
                if read_config_file(favorite_fd, name, MAX_FAVORITE_BYTES, name.endswith(".json")) != data.get("favorites/" + name):
                    raise ValueError("Favorites changed during snapshot")
        for name in FILES:
            if read_config_file(config_fd, name) != data.get(name):
                raise ValueError("Configuration changed during snapshot")
        records = {name: {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
                   for name, content in data.items()}
    finally:
        if favorite_fd is not None:
            os.close(favorite_fd)
        os.close(config_fd)
    if "config.json" not in data:
        raise ValueError("ASR config.json is required")
    manifest = {"schema": 2 if selected else SCHEMA, "createdUtc": datetime.now(timezone.utc).isoformat(),
                "asrVersion": version, "architecture": platform.machine(),
                "system": platform.system(), "files": records,
                "containsSensitiveData": True, "restoreSupported": False}
    distro = distro_identity()
    if distro is not None:
        manifest["distribution"] = distro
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

    def finite_float(text):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("Non-finite JSON number")
        return value

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid_constant, parse_float=finite_float)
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
    if favorites and (not encrypted or manifest["schema"] != 2 or sum(name.lower().endswith(".ini") for name in favorites) > MAX_FAVORITES):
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
    distro = manifest.get("distribution")
    if distro is not None and (not isinstance(distro, str) or not re.fullmatch(r"[a-z0-9_.-]+:[a-zA-Z0-9_.-]+", distro)):
        raise ValueError("Invalid backup distribution")
    config = strict_object(members["config.json"])
    bridges = config.get("bridges", [])
    if not isinstance(bridges, list) or any(not isinstance(row, dict) for row in bridges):
        raise ValueError("Invalid bridge list")
    result = {
        "ok": True, "schema": manifest["schema"], **metadata, "files": sorted(members),
        "bridgeCount": len(bridges), "containsSensitiveData": True, "encrypted": encrypted,
        "restoreSupported": False,
        "distribution": distro, "distributionMatches": distro == distro_identity() if distro is not None else None,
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
                       and isinstance(row.get("mode"), str) and row.get("mode") in {"dmr", "ysf", "p25", "nxdn", "m17"}
                       and isinstance(row.get("cardType"), str) and row.get("cardType") in {"net", "dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"})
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
    if report["distributionMatches"] is not True:
        blockers.add("distribution-unknown-or-mismatch")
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
        "distributionMatches": report["distributionMatches"],
        "bridgeMappings": mappings, "blockers": sorted(blockers),
    }


def load_local_helper(name, filename):
    # Only fixed, packaged sibling helpers; never use paths from a backup.

    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(filename))
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(name, None)
            raise
    return sys.modules[name]


def load_lifecycle():
    return load_local_helper("_asr_recovery_lifecycle", "asr-bridge-lifecycle.py")


def load_recovery_guard():
    return load_local_helper("_asr_recovery_guard", "asr-fixed-bridge-recovery.py")


def parse_local_nodes(text: str) -> set[int]:
    # Require the app_rpt table header and only numeric rows. Unknown command
    # output, duplicated numbers and incomplete output are not evidence.
    lines = text.strip().splitlines()
    if len(lines) < 2 or lines[0].strip() != "Node" or not re.fullmatch(r"-{4,}", lines[1].strip()):
        raise ValueError("Unrecognized local-node table")
    nodes = [node_number(line.strip()) for line in lines[2:] if line.strip()]
    if not nodes or None in nodes or len(nodes) != len(set(nodes)):
        raise ValueError("Invalid local-node table")
    return set(nodes)


def native_special_runtime_audit(identity, row, primary, root, unit_state):
    """Use each native installer's exact ownership proof; never claim generic ownership."""
    if identity != row["mode"] or row["role"] != "standard":
        return {"ownership-identity-mismatch"}
    try:
        if identity == "beacon":
            helper = load_local_helper("_asr_recovery_beacon", "asr-bridge-setup-beacon-install.py")
            journal = load_local_helper("_asr_recovery_beacon_record", "asr-native-install-journal.py")
            record_path = helper.planner.path(root, helper.STATE, required=True)
            raw, metadata = journal.read_regular(record_path, maximum=16384, private=True)
            record = strict_object(raw)
            if (metadata["mode"] != 0o600 or record.get("provisioningVerified") is not True
                    or type(record.get("vendorRuntimeOwned")) is not bool
                    or record.get("service") != helper.SERVICE):
                return {"ownership-not-proven"}
            pending_paths = (helper.FRESH_PENDING, helper.UPDATE_PENDING, helper.REMOVE_PENDING,
                             "/var/lib/allscan-reimagined-beacon-runtime-update/pending.json")
            if any(os.path.lexists(root / path.lstrip("/")) for path in pending_paths):
                return {"pending-bridge-lifecycle-operation"}
            plan = helper.lifecycle_plan(root)
            if (node_number(plan.get("mainNode")) != primary
                    or node_number(plan.get("bridgeNode")) != row["node"]
                    or not plan.get("adoptExisting") or not plan.get("runtimePresent")):
                return {"ownership-identity-mismatch"}
            readiness = plan["runtimeReadiness"]
            if not all(readiness.get(k) is True for k in
                       ("versionSupported", "statusFresh", "configPrivate", "panelAsr")):
                return {"owned-service-not-ready"}
            # A deliberately disconnected room is legitimate for label restore.
            # This does not qualify connection, audio, or vendor provisioning.
            if unit_state(helper.SERVICE, helper.planner.UNIT) != "active":
                return {"owned-service-not-ready"}
        elif identity == "zello":
            helper = load_local_helper("_asr_recovery_zello_isolated", "asr-bridge-setup-zello-isolated.py")
            legacy = load_local_helper("_asr_recovery_zello_legacy", "asr-bridge-setup-zello-install.py")
            plan, _ = helper.retirement_preview(root, legacy, legacy.planner)
            if node_number(plan.get("bridgeNode")) != row["node"]:
                return {"ownership-identity-mismatch"}
            # The account check is meaningful only on the actual native host.
            if root != Path("/"):
                return {"ownership-not-proven"}
            uid, _ = helper.validate_account()
            if plan.get("serviceUid") != uid:
                return {"ownership-not-proven"}
            if unit_state(helper.HostLifecycle.SERVICE, helper.UNIT) != "active":
                return {"owned-service-not-ready"}
        else:
            return {"ownership-not-proven"}
    except Exception:
        # Helper exceptions may include private paths or values. Never expose
        # those details to a backup preview or weaken the ownership gate.
        return {"owned-resource-verification-failed"}
    return set()


def native_runtime_audit(config: dict, *, lifecycle=None, root=Path("/"), runner=None) -> dict:
    """Read-only evidence from the destination; no archive paths are used.
    Injected root and runner exist for synthetic tests only, not CLI inputs.
    """
    lifecycle = lifecycle or load_lifecycle()
    runner = runner or lifecycle.default_runner
    root_map = lifecycle.RootMap(root)
    rows = migration_rows(config)
    primary = node_number(config["node"])
    problems = set()
    bridge_results = []
    observed = set()

    def unit_state(name, fragment=None):
        # Fixed arguments; service names are either constants or validated
        # lifecycle manifest entries. Never return raw command output.
        result = runner(["/usr/bin/systemctl", "show", name, "-p", "LoadState", "-p", "ActiveState", "-p", "FragmentPath", "--no-pager"])
        if result.returncode:
            return "unavailable"
        props = {}
        for line in result.stdout.splitlines():
            key, sep, value = line.partition("=")
            if not sep or key in props:
                return "unavailable"
            props[key] = value
        if props.get("LoadState") != "loaded" or (fragment is not None and props.get("FragmentPath") != fragment):
            return "not-loaded-or-fragment-mismatch"
        return props.get("ActiveState") if props.get("ActiveState") in {"active", "inactive", "failed", "activating", "deactivating"} else "unavailable"

    try:
        if unit_state("asterisk.service") != "active":
            problems.add("asterisk-not-active")
        result = runner(["/usr/sbin/asterisk", "-rx", "rpt localnodes"])
        if result.returncode:
            raise ValueError("Local nodes unavailable")
        observed = parse_local_nodes(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        problems.add("asterisk-local-nodes-unverified")
    if primary not in observed:
        problems.add("target-primary-not-loaded")
    for absolute in (lifecycle.PENDING_ROOT, lifecycle.CREATION_INTENT_ROOT):
        path = root_map.path(absolute)
        try:
            if path.is_symlink() or (path.exists() and (not path.is_dir() or any(path.iterdir()))):
                problems.add("pending-bridge-lifecycle-operation")
        except OSError:
            problems.add("pending-bridge-lifecycle-unverified")
    for name in ("zello-retire-pending.json", "zello-install-pending.json"):
        path = root_map.path(lifecycle.CONFIG_PATH.parent / name)
        if path.exists() or path.is_symlink():
            problems.add("pending-bridge-lifecycle-operation")
    try:
        manifest_root = root_map.path(lifecycle.MANIFEST_ROOT)
        if manifest_root.is_symlink():
            raise ValueError("Unsafe ownership root")
        manifests = lifecycle.load_manifests(manifest_root) if rows or manifest_root.exists() else {}
    except (OSError, ValueError, TypeError, KeyError, lifecycle.LifecycleError):
        manifests = {}
        problems.add("ownership-manifests-unavailable")
    if set(manifests) - set(rows):
        problems.add("unmapped-ownership-manifest")
    for identity, row in sorted(rows.items()):
        reasons = set()
        if row["node"] not in observed:
            reasons.add("target-bridge-node-not-loaded")
        manifest = manifests.get(identity)
        if row["mode"] in {"beacon", "zello"}:
            if manifest is not None:
                reasons.add("ownership-identity-mismatch")
            else:
                reasons.update(native_special_runtime_audit(identity, row, primary, root, unit_state))
        elif manifest is None:
            reasons.add("ownership-not-proven")
        else:
            _, owned = manifest
            if (node_number(owned.get("mainNode")) != primary or node_number(owned.get("bridgeNode")) != row["node"]
                    or owned.get("mode") != row["mode"] or owned.get("role") != row["role"]):
                reasons.add("ownership-identity-mismatch")
            else:
                try:
                    lifecycle.verify_created_resources(owned, root_map=root_map, runner=runner)
                    # An ownership marker for a different local doorway is
                    # not proof of the configured bridge node.
                    block = lifecycle.marked_block(root_map.path(lifecycle.RPT_PATH),
                                                    identity, owned["creationId"], require_root=root == Path("/"))
                    sections = [] if block is None else [
                        int(match.group(1)) for line in block[1]
                        if (match := re.match(r"^\s*\[([0-9]{3,10})\](?:\s|\(|;|$)", line))
                    ]
                    if sections != [row["node"]]:
                        reasons.add("owned-doorway-node-mismatch")
                except (OSError, ValueError, TypeError, KeyError, lifecycle.LifecycleError, subprocess.TimeoutExpired):
                    reasons.add("owned-resource-verification-failed")
                if not owned.get("units"):
                    reasons.add("owned-services-unverified")
                for unit in owned.get("units", []):
                    try:
                        state = unit_state(unit["name"], unit["unitFile"])
                        # Inactive Net Bridge modes are legitimate; a failed
                        # or transitional unit is never treated as ready.
                        allowed = {"active", "inactive"} if row["role"] == "net" else {"active"}
                        if state not in allowed:
                            reasons.add("owned-service-not-ready")
                    except (OSError, ValueError, subprocess.TimeoutExpired):
                        reasons.add("owned-service-not-ready")
        if reasons:
            problems.add("bridge-runtime-unverified")
        bridge_results.append({"bridgeId": identity, "node":row["node"], "mode":row["mode"],
                               "role":row["role"], "verified":not reasons, "blockers":sorted(reasons)})
    return {"ownershipAndServiceEvidenceVerified":not problems, "blockers":sorted(problems), "bridges":bridge_results,
            "primaryLoaded": primary in observed,
            "targetNodesLoaded": all(row["node"] in observed for row in rows.values())}


def require_native_host():
    if os.geteuid() != 0:
        raise ValueError("Native recovery requires root")
    if (Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()
            or os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE")):
        raise ValueError("Container-host recovery needs its separate provisioning adapter")


@contextmanager
def native_recovery_guard(target: Path, *, write=False, lock_path=Path("/run/lock"), guard=None, expected_uid=0, journal_check=None):
    """Coordinate with the existing native provisioning and recovery locks.

    Inspection may initialize the existing empty operation lock files,
    just like manual bridge control. It never writes configuration or
    restarts services. All lock acquisition is non-blocking.
    """
    if journal_check is None:
        # Injected guard instances belong to disposable test trees, not the
        # host's actual native configuration and operation locks.
        journal_check = (lambda: load_local_helper("_asr_native_recovery_journal",
                         "asr-native-install-journal.py").pending()) if guard is None else lambda: False
    guard = guard or load_recovery_guard()
    locks = []
    directory = None
    lock_root = os.open(lock_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in guard.WRITER_LOCKS:
            flags = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR | os.O_CREAT
            fd = os.open(name, flags, 0o600, dir_fd=lock_root)
            locks.append(fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid or info.st_nlink != 1 or info.st_mode & 0o022:
                raise ValueError("Unsafe ASR writer lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fd = os.open(guard.RECOVERY_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        locks.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ValueError("Unsafe ASR recovery lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(directory)
        if info.st_uid != expected_uid or info.st_mode & 0o002:
            raise ValueError("Unsafe native configuration directory")
        fcntl.flock(directory, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        if guard.MIGRATION_QUIESCE_STATE.exists() or guard.MIGRATION_QUIESCE_STATE.is_symlink():
            raise ValueError("Another bridge migration is pending")
        if journal_check():
            raise ValueError("Unfinished native bridge installation; administrator recovery required")
        yield directory
    finally:
        if directory is not None:
            os.close(directory)
        for fd in reversed(locks):
            os.close(fd)
        os.close(lock_root)


def native_migration_audit(archive: Path, password: bytes) -> dict:
    """Root-only, native-host read-only audit, not a restore authorization."""
    require_native_host()
    lifecycle = load_lifecycle()
    target = lifecycle.CONFIG_PATH.parent
    version = installed_version(Path(__file__).resolve().parent.parent)
    with native_recovery_guard(target) as directory:
        raw = read_config_file(directory, "config.json")
        if raw is None:
            raise ValueError("Target configuration is missing")
        proposal = migration_preview(archive, target, version, password)
        if read_config_file(directory, "config.json") != raw:
            raise ValueError("Configuration changed during migration audit")
        evidence = native_runtime_audit(strict_object(raw), lifecycle=lifecycle)
        if read_config_file(directory, "config.json") != raw:
            raise ValueError("Configuration changed during migration audit")
        blockers = set(proposal["blockers"]) | set(evidence["blockers"])
        if evidence["ownershipAndServiceEvidenceVerified"]:
            blockers.discard("runtime-ownership-and-dependencies-not-verified")
            blockers.add("protocol-dependencies-and-audio-not-qualified")
        return {**proposal, "runtimeAudit":evidence, "blockers":sorted(blockers),
                "audioAcceptanceVerified":False, "readOnly":True}


def missing_standard_plan(archive, password, version, identity, inputs, *, root=Path("/"), internal=False):
    """Preview a single missing Standard Bridge using the installed setup planner.

    Inputs are explicit destination-operator choices, never a replay of
    source service files, passwords, runtime paths or ownership manifests.
    """
    report, saved = _read_backup(archive, password)
    if (not report["encrypted"] or report["asrVersion"] != version
            or not report["architectureMatches"] or not report["systemMatches"]
            or report["distributionMatches"] is not True):
        raise ValueError("Missing-bridge preview requires matching encrypted backup and OS")
    source = migration_rows(saved)
    config_dir = root / "etc/allscan-reimagined"
    fd = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        raw = read_config_file(fd,"config.json")
        if raw is None:
            raise ValueError("Destination configuration missing")
        current = strict_object(raw)
        existing = migration_rows(current)
        if identity not in source or identity in existing:
            raise ValueError("Select a source bridge ID missing on the destination")
        row = source[identity]
        mode = row["mode"]
        if row["role"] != "standard" or mode not in {"dmr","ysf","p25","nxdn","m17"}:
            raise ValueError("Use the dedicated setup workflow for Net Bridge, Beacon or Zello")
        lifecycle = load_lifecycle()
        paths = lifecycle.RootMap(root)
        for state in (lifecycle.MANIFEST_ROOT,lifecycle.TOMBSTONE_ROOT,lifecycle.CREATION_INTENT_ROOT,lifecycle.PENDING_ROOT):
            candidate = paths.path(state) / (identity+".json")
            if candidate.exists() or candidate.is_symlink():
                raise ValueError("Existing lifecycle record requires explicit administrator reconciliation")
        # Never adopt an orphaned installation or old runtime credentials.
        record = paths.path(Path("/var/lib/allscan-reimagined/bridge-setup/installations") / (identity+".json"))
        dedicated = paths.path(Path("/opt/allscan-reimagined-bridges") / identity)
        if any(path.exists() or path.is_symlink() for path in (record,dedicated)):
            raise ValueError("An existing installation record or runtime requires administrator reconciliation")
        if mode == "dmr":
            raw_credentials = read_config_file(fd,"bridge-mqtt-secrets.json")
            if raw_credentials is not None:
                credential_store = strict_object(raw_credentials)
                if not isinstance(credential_store.get("bridges"),dict) or identity in credential_store["bridges"]:
                    raise ValueError("Existing credential record requires administrator reconciliation")
        fields = {"node","host","port"}
        if mode == "m17":
            fields |= {"reflector","module"}
        else:
            fields |= {"digitalId","destination"}
        optional = {"title","digitalToAslGainDb","aslToDigitalGainDb"}
        if mode == "ysf":
            optional |= {"name"}
        if mode == "nxdn":
            optional |= {"identity"}
        if mode == "dmr":
            optional |= {"hotspotEssid","timeslot","colorCode"}
        if not isinstance(inputs,dict) or not fields <= inputs.keys() or inputs.keys() - fields - optional:
            raise ValueError("Missing or unsupported destination setup fields")
        for key in fields | optional:
            if key not in inputs:
                continue
            value = inputs[key]
            if key in {"node","port","digitalId","destination","identity","hotspotEssid","timeslot","colorCode"}:
                if type(value) is not int:
                    raise ValueError("Destination numeric input must be an integer")
            elif key in {"digitalToAslGainDb","aslToDigitalGainDb"}:
                if type(value) not in (int,float) or not math.isfinite(value):
                    raise ValueError("Destination gain must be finite")
            elif not isinstance(value,str) or len(value)>253 or any(ord(c)<32 or ord(c)==127 for c in value):
                raise ValueError("Invalid destination setup text")
        if not 1001 <= inputs["node"] <= 1998:
            raise ValueError("Choose an explicit Standard Bridge node from 1001 to 1998")
        callsign = current.get("callsign")
        if not isinstance(callsign,str) or not re.fullmatch(r"[A-Z0-9]{3,10}",callsign):
            raise ValueError("Destination callsign is not configured")
        title = inputs.get("title",mode.upper()+" Bridge")
        gain_in = inputs.get("digitalToAslGainDb",0)
        gain_out = inputs.get("aslToDigitalGainDb",0)
        try:
            if mode == "m17":
                planner = load_local_helper("_asr_recovery_m17_plan","asr-bridge-setup-m17.py")
                settings = planner.M17Settings(identity,callsign,inputs["reflector"],inputs["host"],inputs["port"],
                    inputs["module"],title=title,main_node=node_number(current["node"]),bridge_node=inputs["node"],
                    digital_to_asl_gain_db=gain_in,asl_to_digital_gain_db=gain_out)
            elif mode == "dmr":
                planner = load_local_helper("_asr_recovery_dmr_plan","asr-bridge-setup-dmr.py")
                settings = planner.DmrSettings(identity,callsign,inputs["digitalId"],inputs["destination"],
                    master_host=inputs["host"],master_port=inputs["port"],title=title,bridge_node=inputs["node"],
                    tgif_essid=inputs.get("hotspotEssid"),timeslot=inputs.get("timeslot",2),color_code=inputs.get("colorCode",1),
                    dmr_to_asl_gain_db=gain_in,asl_to_dmr_gain_db=gain_out)
            else:
                planner = load_local_helper("_asr_recovery_digital_plan","asr-bridge-setup-digital.py")
                settings = planner.DigitalSettings(mode,identity,callsign,inputs["digitalId"],inputs["destination"],
                    inputs["host"],inputs["port"],title=title,bridge_node=inputs["node"],
                    reflector_name=inputs.get("name",""),nxdn_id=inputs.get("identity"),
                    digital_to_asl_gain_db=gain_in,asl_to_digital_gain_db=gain_out)
            proposal = planner.plan(root,settings)
        except (OSError,ValueError,RuntimeError,KeyError,TypeError,subprocess.TimeoutExpired):
            # Some setup planner exceptions include paths or raw host data.
            raise ValueError("Destination setup planner rejected the proposal; review inputs and supported setup diagnostics") from None
        if (read_config_file(fd,"config.json") != raw or proposal.get("bridgeNode") != inputs["node"]
                or proposal.get("mainNode") != node_number(current["node"])
                or not re.fullmatch(r"[a-f0-9]{64}",str(proposal.get("digest","")))):
            raise ValueError("Destination changed or setup plan did not match the request")
        directory_info = os.fstat(fd)
        confirmation = hashlib.sha256(json_bytes({
            "scope":"missing-standard-v1","version":version,"source":hashlib.sha256(json_bytes(saved)).hexdigest(),
            "destination":[directory_info.st_dev,directory_info.st_ino],
            "createdUtc":report["createdUtc"],"setupPlanDigest":proposal["digest"]})).hexdigest()
        result = {"ok":True,"previewOnly":True,"installed":False,"bridgeId":identity,
                  "mode":mode,"sourceBridgeNode":row["node"],"targetBridgeNode":inputs["node"],
                  "targetMainNode":node_number(current["node"]),"setupPlanDigest":proposal["digest"],
                  "confirmation":confirmation,"credentialsRequiredSeparately":mode in {"dmr","p25","nxdn"},
                  "automaticInstallQualified":False,
                  "nextStep":"Use the supported bridge setup wizard with the reviewed destination inputs",
                  "audioAcceptanceVerified":False}
        return (result, settings) if internal else result
    finally:
        os.close(fd)


def execute_missing_standard_fixture(archive,password,version,identity,inputs,confirmation,root,installer):
    """Exercise the existing installation transaction with an isolated root.

    Deliberately not exposed as a live CLI operation. Production installation
    must qualify protocol-specific ownership, dependency and rollback evidence.
    """
    root = root.resolve(strict=True)
    if root == Path("/") or not root.is_dir():
        raise ValueError("Missing bridge fixture execution requires an isolated root")
    preview,settings = missing_standard_plan(archive,password,version,identity,inputs,root=root,internal=True)
    if not isinstance(confirmation,str) or not re.fullmatch(r"[a-f0-9]{64}",confirmation) or not hmac.compare_digest(confirmation,preview["confirmation"]):
        raise ValueError("Missing bridge confirmation expired or does not match")
    result = installer(root,settings,preview["setupPlanDigest"])
    if not isinstance(result,dict) or result.get("ok") is not True:
        raise ValueError("Fixture installation did not succeed")
    fd = os.open(root/"etc/allscan-reimagined",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        raw = read_config_file(fd,"config.json")
    finally:
        os.close(fd)
    if raw is None:
        raise ValueError("Fixture installation did not retain configuration")
    current = strict_object(raw)
    rows = migration_rows(current)
    if node_number(current.get("node")) != preview["targetMainNode"] or rows.get(identity) != {
            "mode":preview["mode"],"role":"standard","node":preview["targetBridgeNode"]}:
        raise ValueError("Fixture installation did not produce the expected node assignment")
    return {**preview,"previewOnly":False,"fixtureInstalled":True,"installed":False,
            "audioAcceptanceVerified":False}


def native_missing_standard_plan(archive,password,identity,input_path):
    require_native_host()
    version = installed_version(Path(__file__).resolve().parent.parent)
    target = load_lifecycle().CONFIG_PATH.parent
    fd = os.open(input_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0 or info.st_mode & 0o077 or info.st_size>65536:
            raise ValueError("Setup input must be a private root-owned regular JSON file")
        raw = stream.read(65537)
        if len(raw) != info.st_size:
            raise ValueError("Setup input changed during read")
        inputs = strict_object(raw)
    with native_recovery_guard(target):
        return missing_standard_plan(archive,password,version,identity,inputs)


RUNTIME_RECOVERY_COMMANDS = {
    "dmr": "dmr", "ysf": "ysf", "p25": "p25", "nxdn": "nxdn", "m17": "m17",
    "beacon": "beacon", "zello": "zello",
}
NET_RUNTIME_IDS = {
    "dmr":"dmr_tgif_net", "ysf":"ysf_net", "p25":"p25_net",
    "nxdn":"nxdn_net", "m17":"m17_net",
}
SETUP_HELPER = Path("/usr/local/libexec/allscan-reimagined/asr-bridge-setup-helper.py")


def read_private_setup(path: Path, expected_uid=0) -> tuple[dict, bytes]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != expected_uid
                or info.st_mode & 0o077 or info.st_size > 256 * 1024):
            raise ValueError("Runtime setup input must be a private operator-owned regular JSON file")
        raw = stream.read(256 * 1024 + 1)
        if len(raw) != info.st_size:
            raise ValueError("Runtime setup input changed during read")
    return strict_object(raw), raw


def invoke_setup_helper(command: str, payload: dict, helper=SETUP_HELPER) -> dict:
    if not re.fullmatch(r"(?:dmr|ysf|p25|nxdn|m17|beacon|zello|net-bridge)-(?:plan|install)", command):
        raise ValueError("Unsupported runtime recovery operation")
    try:
        result = subprocess.run(
            [str(helper), command, *(["--native-recovery"] if command.endswith("-install") and command != "zello-install" else [])], input=json_bytes(payload), capture_output=True,
            timeout=900 if command.endswith("-install") else 60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Supported bridge setup helper was unavailable") from exc
    try:
        response = json.loads((result.stdout if result.returncode == 0 else result.stderr).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("Supported bridge setup helper returned an invalid response") from None
    if result.returncode or not isinstance(response,dict) or response.get("ok") is False:
        # Helper failures may contain destination account data. Keep this
        # credential boundary deliberately generic.
        raise ValueError("Supported bridge setup operation failed; review its private audit log")
    return response


def runtime_recovery_operation(source: dict, current: dict, request: dict) -> tuple[str,str,dict,list[dict]]:
    if set(request) != {"schema","operation"} or request.get("schema") != 1 or not isinstance(request["operation"],dict):
        raise ValueError("Unsupported runtime recovery request schema")
    operation = request["operation"]
    if set(operation) != {"kind","bridgeId","payload"} or not isinstance(operation["payload"],dict):
        raise ValueError("Runtime recovery operation is invalid")
    kind, identity, payload = operation["kind"], operation["bridgeId"], dict(operation["payload"])
    if kind not in {"standard","net","beacon","zello"} or not isinstance(identity,str):
        raise ValueError("Runtime recovery kind is unsupported")
    incoming, existing = migration_rows(source), migration_rows(current)
    expected = []
    if kind == "standard":
        row = incoming.get(identity)
        if row is None or row["role"] != "standard" or row["mode"] not in {"dmr","ysf","p25","nxdn","m17"}:
            raise ValueError("Requested Standard Bridge is not present in the backup")
        if identity in existing:
            raise ValueError("Requested bridge is already provisioned")
        if payload.get("bridgeId") != identity or payload.get("bridgeRole","standard") != "standard":
            raise ValueError("Runtime payload identity does not match the backup")
        command = RUNTIME_RECOVERY_COMMANDS[row["mode"]]
        expected = [{"bridgeId":identity,"mode":row["mode"],"role":"standard"}]
    elif kind == "net":
        if (identity != "net_bridge" or not isinstance(payload.get("modes"),dict)
                or len(payload["modes"]) != 1):
            raise ValueError("Unified Net Bridge recovery request is incomplete")
        modes = set(payload["modes"])
        if modes - set(NET_RUNTIME_IDS):
            raise ValueError("Unified Net Bridge mode is unsupported")
        for mode in sorted(modes):
            bridge_id = NET_RUNTIME_IDS[mode]
            row = incoming.get(bridge_id)
            if row != {"mode":mode,"role":"net","node":1999} or bridge_id in existing:
                raise ValueError("Unified Net Bridge request does not match a missing backup runtime")
            expected.append({"bridgeId":bridge_id,"mode":mode,"role":"net"})
        command = "net-bridge"
    else:
        row = incoming.get(identity)
        if row is None or row["mode"] != kind or row["role"] != "standard" or identity in existing:
            raise ValueError("Requested runtime does not match a missing backup bridge")
        if payload.get("bridgeId",identity) != identity:
            raise ValueError("Runtime payload identity does not match the backup")
        command = kind
        if kind == "beacon":
            if identity != "beacon" or set(payload) - {"bridgeId", "bridgeNode", "title", "allowRestart", "linkKey", "vendorDownloadApproved"}:
                raise ValueError("Unsupported Beacon runtime recovery fields")
            payload.pop("bridgeId", None)
        expected = [{"bridgeId":identity,"mode":kind,"role":"standard"}]
    callsign = current.get("callsign")
    if "callsign" in payload and payload["callsign"] != callsign:
        raise ValueError("Runtime recovery must use the destination callsign")
    primary = node_number(current.get("node"))
    if ("mainNode" in payload or command == "net-bridge") and node_number(payload.get("mainNode")) != primary:
        raise ValueError("Runtime recovery must use the destination primary node")
    if command == "net-bridge" and primary == 1999:
        raise ValueError("Unified Net recovery requires a distinct primary node")
    return command, identity, payload, expected


def runtime_credentials(command: str, payload: dict, plan: dict) -> tuple[list[str],list[str]]:
    required, supplied = [], []
    if command == "dmr":
        required = ["authorized TGIF hotspot key"]
        if payload.get("tgifPassword"):
            supplied = list(required)
    elif command == "net-bridge" and "dmr" in payload.get("modes",{}):
        required = ["authorized TGIF hotspot key", "authorized TGIF Static TG API token"]
        dmr = payload["modes"]["dmr"]
        if dmr.get("tgifPassword"):
            supplied.append(required[0])
        if dmr.get("tgifStaticToken"):
            supplied.append(required[1])
    elif command == "beacon":
        required = ["authorized Beacon link key or enrolled destination runtime"]
        if plan.get("runtimePresent") is True:
            if payload.get("linkKey"):
                raise ValueError("Existing Beacon adoption does not accept a replacement link key")
            supplied = list(required)
        elif payload.get("linkKey"):
            supplied = list(required)
    elif command == "zello":
        required = ["authorized Zello password", "authorized Zello private key"]
        if payload.get("password"):
            supplied.append(required[0])
        if payload.get("privateKey"):
            supplied.append(required[1])
    # P25/NXDN broker credentials are generated locally by the supported
    # installer and never transplanted from the source server.
    return required, supplied


def runtime_install_evidence(command: str, result: dict) -> tuple[bool, bool]:
    """Return verified readiness and any explicit post-install qualification gate."""
    if command == "net-bridge":
        nested = result.get("results")
        active = result.get("activeMode")
        if (result.get("installed") is not True or not isinstance(nested, dict)
                or len(nested) != 1 or not all(isinstance(item, dict) for item in nested.values())):
            return False, False
        mode, item = next(iter(nested.items()))
        if mode not in NET_RUNTIME_IDS or active not in NET_RUNTIME_IDS or item.get("ok") is not True or not item.get("backup"):
            return False, False
        if active != mode:
            if result.get("preservedActiveMode") is not True or result.get("inactiveProvisioningVerified") is not True:
                return False, False
        qualification = item.get("qualificationRequired") is True
        if active == mode:
            if qualification:
                if result.get("inactiveProvisioningVerified") is not True:
                    return False, False
            elif result.get("activationVerified") is not True or item.get("provisioningVerified") is not True:
                return False, False
        # The helper verifies activation or verifies an inactive installation
        # without switching the existing mode. M17 retains its qualification gate.
        return not qualification, qualification
    qualification = result.get("qualificationRequired") is True
    return result.get("provisioningVerified") is True and not qualification, qualification


def runtime_destination_mapping(command: str, plan: dict, current: dict, payload: dict, expected: list[dict]) -> list[dict]:
    """Bind installer-selected doorway and existing mappings to the confirmation."""
    primary=node_number(current.get("node"))
    node=node_number(plan.get("bridgeNode"))
    if primary is None or node is None or node==primary:
        raise ValueError("Installer preview did not select a distinct destination bridge node")
    if "mainNode" in plan and node_number(plan["mainNode"])!=primary:
        raise ValueError("Installer preview selected a different destination primary node")
    if command=="net-bridge":
        if node!=1999 or plan.get("modes")!=list(payload["modes"]):
            raise ValueError("Unified Net preview did not match the requested backend")
        existing={row["mode"] for row in migration_rows(current).values() if row["role"]=="net"}
        mode=next(iter(payload["modes"]))
        active=current.get("netBridgeMode") if existing else mode
        if (existing and active not in existing or plan.get("activeMode")!=active
                or plan.get("preservedActiveMode") is not bool(existing)):
            raise ValueError("Unified Net preview did not preserve the destination selection")
    else:
        if "bridgeNode" in payload and node_number(payload["bridgeNode"])!=node:
            raise ValueError("Installer preview did not honor the requested destination bridge node")
        if any(row["node"]==node for row in migration_rows(current).values()):
            raise ValueError("Installer preview overlaps an existing destination bridge")
    return [{**row,"node":node} for row in expected]


def verify_runtime_destination(command: str, plan: dict, result: dict, current: dict,
                               updated: dict, expected: list[dict]) -> None:
    """Accept only the exact confirmed addition, preserving prior node assignments."""
    if (node_number(updated.get("node"))!=node_number(current.get("node"))
            or updated.get("callsign")!=current.get("callsign")):
        raise ValueError("Supported installer changed destination identity")
    rows=migration_rows(current)
    for row in expected:
        rows[row["bridgeId"]]={k:row[k] for k in ("mode","role","node")}
    if migration_rows(updated)!=rows:
        raise ValueError("Supported installer completed without the exact destination bridge mapping")
    evidence=result
    if command=="net-bridge":
        mode=expected[0]["mode"]
        nested=result.get("results")
        if (not isinstance(nested,dict) or set(nested)!={mode} or not isinstance(nested[mode],dict)
                or result.get("activeMode")!=plan.get("activeMode")
                or result.get("preservedActiveMode") is not plan.get("preservedActiveMode")
                or updated.get("netBridgeMode")!=plan.get("activeMode")):
            raise ValueError("Supported installer changed the confirmed Net selection")
        evidence=nested[mode]
    elif updated.get("netBridgeMode")!=current.get("netBridgeMode"):
        raise ValueError("Supported installer changed an unrelated Net selection")
    backup = evidence.get("backup")
    installation_record = evidence.get("installationRecord")
    if command == "zello":
        evidence_reference = installation_record == "/var/lib/allscan-reimagined/bridge-setup/installations/zello.json"
    else:
        evidence_reference = isinstance(backup,str) and bool(backup)
    if (evidence.get("ok") is not True or not evidence_reference
            or node_number(evidence.get("bridgeNode"))!=expected[0]["node"]):
        raise ValueError("Supported installer did not return matching node and recovery evidence")


def native_runtime_recovery(archive: Path, password: bytes, setup_input: Path,
                            confirmation: str | None=None, *, helper=SETUP_HELPER,
                            expected_uid=0, target: Path | None=None,
                            version: str | None=None, host_check=True) -> dict:
    if host_check:
        require_native_host()
        if load_local_helper("_asr_native_recovery_journal","asr-native-install-journal.py").pending():
            raise ValueError("Unfinished native bridge installation; administrator recovery required")
    version = version or installed_version(Path(__file__).resolve().parent.parent)
    report, source = _read_backup(archive,password)
    if (not report["encrypted"] or report["asrVersion"] != version
            or not report["architectureMatches"] or not report["systemMatches"]
            or report["distributionMatches"] is not True):
        raise ValueError("Live runtime recovery requires a matching encrypted backup and operating system")
    request, raw_request = read_private_setup(setup_input,expected_uid)
    target = target or load_lifecycle().CONFIG_PATH.parent
    fd = os.open(target,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        original = read_config_file(fd,"config.json")
        if original is None:
            raise ValueError("Destination configuration is missing")
        current = strict_object(original)
        command, identity, payload, expected = runtime_recovery_operation(source,current,request)
    finally:
        os.close(fd)
    # Beacon's preview accepts presentation/node inputs only. Install-only
    # consent and secret fields stay private and are bound to the outer token.
    plan_payload = ({k: payload[k] for k in ("bridgeNode", "title") if k in payload}
                    if command == "beacon" else payload)
    plan = invoke_setup_helper(command+"-plan",plan_payload,helper)
    digest = plan.get("digest")
    if not isinstance(digest,str) or not re.fullmatch(r"[a-f0-9]{64}",digest):
        raise ValueError("Supported setup preview did not return a confirmation digest")
    expected = runtime_destination_mapping(command,plan,current,payload,expected)
    beacon_stage = None
    if command == "beacon":
        if plan.get("recoveryReviewRequired") is True:
            raise ValueError("Interrupted Beacon operation requires administrator review before recovery")
        if (plan.get("vendorStageOnly") is True and plan.get("runtimePresent") is False
                and plan.get("asteriskRestartRequired") is False and plan.get("vendorStageBlocked") is not True
                and plan.get("adoptExisting") is False and plan.get("vendorActivationPending") is not True):
            beacon_stage = "vendor"
            if payload.get("allowRestart") is True:
                raise ValueError("Vendor stage cannot authorize a radio restart; preview activation separately")
        elif (plan.get("vendorActivationPending") is True and plan.get("runtimePresent") is True
                and plan.get("adoptExisting") is False and plan.get("asteriskRestartRequired") is True):
            beacon_stage = "activation"
        elif (plan.get("runtimePresent") is True and plan.get("adoptExisting") is True
                and plan.get("vendorActivationPending") is not True and plan.get("vendorStageOnly") is not True):
            beacon_stage = "adoption"
            if plan.get("asteriskRestartRequired") is not False:
                raise ValueError("Backup-driven Beacon adoption requires an already configured radio transport.")
        else:
            raise ValueError("Backup-driven fresh Beacon installation requires separate upstream lifecycle qualification; only an authorized staged installation or existing verified vendor transport is eligible.")
    required, supplied = runtime_credentials(command,payload,plan)
    material = json_bytes({"scope":"native-runtime-recovery-v1",
                           "archive":hashlib.sha256(json_bytes(report)+json_bytes(source)).hexdigest(),
                           "destination":hashlib.sha256(original).hexdigest(),"request":hashlib.sha256(raw_request).hexdigest(),
                           "setupPlan":digest,"expected":expected})
    token = hmac.new(password,material,hashlib.sha256).hexdigest()
    preview = {"ok":True,"scope":"native-runtime-recovery","previewOnly":True,"bridgeId":identity,
               "runtimeKind":command,"expectedBridges":expected,"setupPlanDigest":digest,
               "credentialRequirements":required,"credentialsSupplied":len(supplied)==len(required),
               "confirmation":token,"serviceChangesRequired":True,"audioAcceptanceVerified":False}
    if beacon_stage:
        preview["beaconStage"] = beacon_stage
        preview["activationRequired"] = beacon_stage == "vendor"
    if confirmation is None:
        return preview
    if not hmac.compare_digest(token,confirmation):
        raise ValueError("Live runtime recovery preview expired or confirmation did not match")
    if len(supplied) != len(required):
        raise ValueError("Fresh authorized runtime credentials are required")
    if command == "beacon":
        if plan.get("runtimePresent") is not True and payload.get("vendorDownloadApproved") is not True:
            raise ValueError("Beacon vendor download authorization is required")
        if plan.get("asteriskRestartRequired") is True and payload.get("allowRestart") is not True:
            raise ValueError("Beacon installation requires explicit Asterisk restart approval")
    payload["planDigest"] = digest
    result = invoke_setup_helper(command+"-install",payload,helper)
    fd = os.open(target,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        updated_raw = read_config_file(fd,"config.json")
        updated = strict_object(updated_raw)
    finally:
        os.close(fd)
    if beacon_stage == "vendor":
        if (updated_raw != original or result.get("ok") is not True
                or result.get("vendorStageOnly") is not True or result.get("provisioningVerified") is not False
                or node_number(result.get("bridgeNode")) != expected[0]["node"]):
            raise ValueError("Beacon vendor stage did not preserve destination configuration; administrator review required")
        return {**preview,"previewOnly":False,"installed":False,"provisioningVerified":False,
                "qualificationRequired":True,"activationRequired":True}
    verify_runtime_destination(command,plan,result,current,updated,expected)
    provisioning_verified, qualification_required = runtime_install_evidence(command,result)
    if not provisioning_verified and not qualification_required:
        raise ValueError("Supported installer did not verify runtime readiness")
    install_backup = result.get("backup") or result.get("installationRecord")
    mode_evidence = {}
    if command == "net-bridge":
        mode, item = next(iter(result["results"].items()))
        install_backup = item.get("backup")
        mode_evidence = {"installedMode":mode,"activeMode":result.get("activeMode"),
                         "activeModePreserved":result.get("preservedActiveMode") is True,
                         "activationVerified":result.get("activationVerified") is True,
                         "inactiveProvisioningVerified":result.get("inactiveProvisioningVerified") is True}
    return {**preview,"previewOnly":False,"installed":True,"credentialsSupplied":True,
            **mode_evidence,"installerBackup":install_backup,
            "provisioningVerified":provisioning_verified,
            "qualificationRequired":qualification_required}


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


# A prepared recovery tree is deliberately separate from a running ASR node.
# Only portable application data is changed; no service or host configuration
# is installed. This also permits a durable, reversible multi-file operation.
PORTABLE_PREFS = {
    "headerTitle": str, "maintainFriendlyNames": bool, "lowPowerMode": bool,
    "announceStartupBridgeSummary": bool, "announceNoConnectedBridges": bool,
    "filterServiceStations": bool, "filteredStations": list,
}
PORTABLE_BRIDGE_LABELS = ("title", "detailTitle", "friendlyName")
PORTABLE_BRIDGE_PREFS = {
    # manualDisconnect is the persisted inverse of Standard Bridge Auto
    # Connect. fixedBridgeRecovery is the user-controlled bridge watchdog.
    # Both are configuration preferences, not installer/runtime identity.
    "manualDisconnect": bool, "fixedBridgeRecovery": bool,
}
PREPARED_JOURNAL = ".asr-recovery-pending"


def json_bytes(value: dict) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode()


def portable_text(value, limit, allow_empty=True):
    if (not isinstance(value, str) or len(value.encode("utf-8")) > limit
            or (not allow_empty and not value) or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("Invalid portable text preference")
    return value


def merge_portable(source: dict, target: dict, migrate: bool) -> dict:
    source_rows, target_rows = migration_rows(source), migration_rows(target)
    if not migrate and (node_number(source.get("node")) != node_number(target.get("node"))
                        or source.get("callsign") != target.get("callsign") or source_rows != target_rows):
        raise ValueError("Restore target must have the same provisioned node and bridge layout")
    for identity, row in source_rows.items():
        other = target_rows.get(identity)
        if other is None or (row["mode"], row["role"]) != (other["mode"], other["role"]):
            raise ValueError("Target bridge provisioning does not match source identities")
    if migrate:
        routes, reverse = {}, {}
        for identity, row in source_rows.items():
            src, dst = row["node"], target_rows[identity]["node"]
            routes.setdefault(src, set()).add(dst)
            reverse.setdefault(dst, set()).add(src)
        if any(len(nodes) != 1 for nodes in (*routes.values(), *reverse.values())):
            raise ValueError("Ambiguous shared bridge transport mapping")
    result = dict(target)
    for key, expected in PORTABLE_PREFS.items():
        if key not in source:
            continue
        value = source[key]
        if type(value) is not expected:
            raise ValueError("Invalid portable preference type")
        if key == "headerTitle":
            # A migrated heading may contain the old node or callsign.
            if migrate:
                continue
            portable_text(value, 100, False)
        if key == "filteredStations":
            if len(value) > 64 or any(not isinstance(item, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9_./-]{0,14}", item) for item in value):
                raise ValueError("Invalid station filter list")
        result[key] = value
    source_by_id = {row["id"]: row for row in source.get("bridges", [])}
    updated = []
    for row in target.get("bridges", []):
        entry = dict(row)
        saved = source_by_id.get(row["id"])
        if saved:
            for field in PORTABLE_BRIDGE_LABELS:
                if field in saved:
                    entry[field] = portable_text(saved[field], 80)
            for field, expected in PORTABLE_BRIDGE_PREFS.items():
                if field in saved:
                    if type(saved[field]) is not expected:
                        raise ValueError("Invalid portable bridge preference type")
                    if field == "fixedBridgeRecovery" and saved[field] and (
                            target_rows[row["id"]]["role"] != "standard"
                            or row.get("mode") == "beacon"):
                        # The installer and Settings persist explicit False
                        # for unsupported watchdogs. Accept that disabled
                        # value, but never enable a fixed watchdog for Net
                        # Bridge or Beacon.
                        raise ValueError("Bridge watchdog preference is not valid for this target")
                    entry[field] = saved[field]
                elif field == "manualDisconnect":
                    # Absence is the canonical Auto Connect state. Do not let
                    # a destination-only manual hold survive restoration.
                    entry.pop(field, None)
            if not migrate:
                # Never overwrite installer-managed paths, permissions, gains,
                # endpoints, qualification, or live holds by copying raw JSON.
                portable = set(PORTABLE_BRIDGE_LABELS) | set(PORTABLE_BRIDGE_PREFS)
                a = {k: v for k, v in saved.items() if k not in portable}
                b = {k: v for k, v in row.items() if k not in portable}
                if a != b:
                    raise ValueError("Bridge runtime settings differ; reconcile through the supported setup wizard")
        updated.append(entry)
    if not migrate:
        order = {row["id"]: index for index, row in enumerate(source.get("bridges", []))}
        updated.sort(key=lambda row: order[row["id"]])
        # Preserve target access policy and runtime metadata, never resurrect
        # private login sessions or other security state from a backup.
        ignore = set(PORTABLE_PREFS) | {"bridges", "bridgeOrderVersion", "requireLogin"}
        if {k:v for k,v in source.items() if k not in ignore} != {k:v for k,v in target.items() if k not in ignore}:
            raise ValueError("Nonportable configuration differs; reconcile the target before restoring")
    result["bridges"] = updated
    if not migrate and "bridgeOrderVersion" in source:
        if type(source["bridgeOrderVersion"]) is not int or source["bridgeOrderVersion"] not in (1, 2):
            raise ValueError("Invalid bridge ordering version")
        result["bridgeOrderVersion"] = source["bridgeOrderVersion"]
    return result


def native_portable_plan(archive, directory, version, password, migrate, audit):
    if password is None:
        raise ValueError("Native portable recovery requires encrypted backup")
    report, source, members = _read_backup(archive, password, include_members=True)
    if (not report["encrypted"] or report["asrVersion"] != version
            or not report["architectureMatches"] or not report["systemMatches"]
            or report["distributionMatches"] is not True):
        raise ValueError("Native portable recovery requires matching version and operating system")
    original = read_config_file(directory, "config.json")
    if original is None:
        raise ValueError("Destination configuration missing")
    current = strict_object(original)
    updated = merge_portable(source, current, migrate)
    evidence = audit(current)
    encoded = original if updated == current else json_bytes(updated)
    fields = sorted(key for key in PORTABLE_PREFS if current.get(key) != updated.get(key))
    bridge_changes = current.get("bridges") != updated.get("bridges")
    if bridge_changes:
        fields.append("bridge-labels-or-order")
    if current.get("bridgeOrderVersion") != updated.get("bridgeOrderVersion"):
        fields.append("bridgeOrderVersion")
    metadata = os.fstat(directory)
    scope = "native-portable-migration" if migrate else "native-portable-restore"
    fingerprint = {"scope":scope, "target":[metadata.st_dev,metadata.st_ino],
                   "version":version, "before":hashlib.sha256(original).hexdigest(),
                   "after":hashlib.sha256(encoded).hexdigest(),
                   "archive":{name:hashlib.sha256(data).hexdigest() for name,data in sorted(members.items())},
                   "audit":evidence}
    plan = {"ok":True, "scope":scope, "previewOnly":True, "fullRestoreSupported":False,
            "sourceNode":node_number(source["node"]), "targetNode":node_number(current["node"]),
            "changedFields":fields, "omittedMembers":sorted(set(members)-{"config.json"}),
            "runtimeAudit":evidence, "eligible":evidence["ownershipAndServiceEvidenceVerified"],
            "confirmation":hashlib.sha256(json_bytes(fingerprint)).hexdigest(),
            "serviceRestartRequired":False, "audioAcceptanceVerified":False}
    return original, encoded, plan


def native_portable_transaction(archive, directory, version, password, migrate, audit,
                                confirmation=None, safety_dir=None):
    """Single-file transaction under the caller's exclusive configuration lock."""
    original, encoded, plan = native_portable_plan(archive, directory, version, password, migrate, audit)
    if confirmation is None:
        return plan
    if not plan["eligible"]:
        raise ValueError("Native runtime evidence is incomplete; use supported bridge setup")
    if (not re.fullmatch(r"[a-f0-9]{64}", confirmation)
            or not hmac.compare_digest(confirmation, plan["confirmation"])):
        raise ValueError("Native portable recovery preview expired or confirmation did not match")
    if original == encoded:
        return {**plan, "previewOnly":False, "applied":False}
    if safety_dir is None:
        raise ValueError("An existing private safety directory is required")
    info = os.stat("config.json", dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o7002:
        raise ValueError("Unsafe destination configuration metadata")
    safety = os.open(safety_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = None
    try:
        meta = os.fstat(safety)
        if meta.st_uid != os.geteuid() or stat.S_IMODE(meta.st_mode) != 0o700:
            raise ValueError("Safety directory must be operator-owned mode 0700")
        nonce = secrets.token_hex(12)
        saved = "config-before-native-recovery-" + nonce + ".asrb"
        # The rollback pre-image is authenticated and encrypted using the
        # supplied archive passphrase; the public web user cannot access it.
        manifest = {"schema":SCHEMA,"createdUtc":datetime.now(timezone.utc).isoformat(),
                    "asrVersion":version,"architecture":platform.machine(),"system":platform.system(),
                    "containsSensitiveData":True,"restoreSupported":False,
                    "files":{"config.json":{"sha256":hashlib.sha256(original).hexdigest(),"bytes":len(original)}}}
        distro = distro_identity()
        if distro is not None:
            manifest["distribution"] = distro
        private_write(safety, saved, encrypt_archive(archive_bytes(manifest, {"config.json":original}),password))
        os.fsync(safety)
        staging = ".asr-native-portable-" + nonce
        private_write(directory, staging, encoded, stat.S_IMODE(info.st_mode),(info.st_uid,info.st_gid))
        temporary = staging
        if audit(strict_object(original)) != plan["runtimeAudit"]:
            raise ValueError("Runtime evidence changed; preview again")
        now = os.stat("config.json",dir_fd=directory,follow_symlinks=False)
        if (read_config_file(directory,"config.json") != original
                or (info.st_dev,info.st_ino,info.st_uid,info.st_gid,info.st_mode,info.st_nlink)
                   != (now.st_dev,now.st_ino,now.st_uid,now.st_gid,now.st_mode,now.st_nlink)):
            raise ValueError("Destination or runtime evidence changed; preview again")
        os.replace(temporary,"config.json",src_dir_fd=directory,dst_dir_fd=directory)
        temporary = None
        result = {**plan,"previewOnly":False,"applied":True,"safetyBackup":str(safety_dir/saved)}
        try:
            os.fsync(directory)
        except OSError:
            result["durabilityWarning"] = True
        return result
    finally:
        if temporary is not None:
            os.unlink(temporary,dir_fd=directory)
        os.close(safety)


def native_portable_recovery(archive, password, migrate, confirmation=None, safety_dir=None):
    require_native_host()
    target = load_lifecycle().CONFIG_PATH.parent
    version = installed_version(Path(__file__).resolve().parent.parent)
    with native_recovery_guard(target, write=confirmation is not None) as directory:
        return native_portable_transaction(archive,directory,version,password,migrate,
                                           native_runtime_audit,confirmation,safety_dir)


def merge_portable_secrets(source: dict, target: dict, source_config: dict, target_config: dict, migrate: bool) -> dict:
    result = dict(target)
    if "qrz" in source:
        qrz = {} if source["qrz"] == [] else source["qrz"]
        if not isinstance(qrz, dict) or set(qrz) - {"username", "password"}:
            raise ValueError("Unsupported QRZ credential format")
        for value in qrz.values():
            portable_text(value, 1024)
        result["qrz"] = qrz
    if "bridgeClientPasswords" in source:
        values = {} if source["bridgeClientPasswords"] == [] else source["bridgeClientPasswords"]
        existing = target.get("bridgeClientPasswords", {})
        if existing == []:
            existing = {}
        if not isinstance(values, dict) or not isinstance(existing, dict):
            raise ValueError("Unsupported bridge credential format")
        before = {row["id"]: row for row in source_config.get("bridges", [])}
        after = {row["id"]: row for row in target_config.get("bridges", [])}
        merged = dict(existing)
        for identity, value in values.items():
            if identity not in before or identity not in after:
                raise ValueError("Credential does not match a provisioned bridge")
            portable_text(value, 4096)
            if before[identity].get("cardType", "standard") != "standard" or after[identity].get("cardType", "standard") != "standard":
                raise ValueError("Unsupported credential scope")
            if any(before[identity].get(key) != after[identity].get(key) for key in ("mode", "clientSource", "clientUrl", "clientUsername")):
                raise ValueError("Credential endpoint or account differs; use the target setup wizard")
            merged[identity] = value
        result["bridgeClientPasswords"] = merged
    if not migrate and set(source) - {"qrz", "bridgeClientPasswords"}:
        raise ValueError("Unsupported credential fields require separate recovery")
    return result


PREPARED_RECEIPT = "recovery-complete.json"


def prepared_member(name: str) -> bool:
    return name in (*FILES, PREPARED_RECEIPT) or favorite_member(name)


def member_location(name: str, config_fd: int, favorite_fd: int | None):
    if name in FILES:
        return config_fd, name, MAX_FILE, True
    if name == PREPARED_RECEIPT:
        return config_fd, name, MAX_MANIFEST, True
    if favorite_member(name) and favorite_fd is not None:
        return favorite_fd, name.split("/", 1)[1], MAX_FAVORITE_BYTES, name.endswith(".json")
    raise ValueError("Invalid prepared recovery member")


def prepared_open(target: Path) -> int:
    # Offline trees must be explicitly private. Reject the actual installed
    # configuration directory and symlink aliases before any write.
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Prepared target must be an operator-owned 0700 offline directory")
        live = Path("/etc/allscan-reimagined")
        if live.exists() and os.path.samestat(info, live.stat()):
            raise ValueError("Prepared recovery cannot modify the running ASR installation")
        return fd
    except BaseException:
        os.close(fd)
        raise


def prepared_favorites(config_fd: int) -> int | None:
    try:
        fd = os.open("favorites", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=config_fd)
    except FileNotFoundError:
        return None
    info = os.fstat(fd)
    live = Path("/etc/allscan")
    if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
            or (live.exists() and os.path.samestat(info, live.stat()))):
        os.close(fd)
        raise ValueError("Prepared Favorites directory must be private and offline")
    return fd


def read_prepared(name: str, config_fd: int, favorite_fd: int | None):
    directory, leaf, limit, json_required = member_location(name, config_fd, favorite_fd)
    content = read_config_file(directory, leaf, limit, json_required)
    if content is not None:
        info = os.stat(leaf, dir_fd=directory, follow_symlinks=False)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("Prepared member must be operator-owned and mode 0600")
    return content


def read_prepared_receipt(config_fd: int, favorite_fd: int | None):
    raw = read_prepared(PREPARED_RECEIPT, config_fd, favorite_fd)
    if raw is None:
        raise ValueError("Target must be created by staged recovery")
    receipt = strict_object(raw)
    checksums = receipt.get("checksums")
    names = receipt.get("files")
    if (receipt.get("stagedOnly") is not True or receipt.get("installed") is not False
            or receipt.get("encrypted") is not True or not isinstance(checksums, dict)
            or "config.json" not in checksums or not isinstance(names, list)
            or any(not isinstance(name, str) for name in names) or len(set(names)) != len(names)
            or set(names) != set(checksums)
            or len(checksums) > len(FILES) + MAX_FAVORITES + 1):
        raise ValueError("Invalid prepared recovery receipt")
    actual = {name for name in FILES if read_prepared(name, config_fd, favorite_fd) is not None}
    if favorite_fd is not None:
        actual.update("favorites/" + name for name in os.listdir(favorite_fd)
                      if favorite_member("favorites/" + name))
    if actual != set(checksums):
        raise ValueError("Prepared target file list changed")
    for name, digest in checksums.items():
        if name == PREPARED_RECEIPT or not prepared_member(name) or not isinstance(digest, str):
            raise ValueError("Invalid prepared recovery receipt member")
        content = read_prepared(name, config_fd, favorite_fd)
        if content is None or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("Prepared target no longer matches its recovery receipt")
    return receipt, raw


def prepared_plan(archive: Path, config_fd: int, favorite_fd: int | None, version: str,
                  password: bytes, migrate: bool, include_credentials: bool):
    if password is None:
        raise ValueError("Prepared recovery requires authenticated encryption")
    report, source, members = _read_backup(archive, password, include_members=True)
    if not report["encrypted"] or report["asrVersion"] != version or not report["architectureMatches"] or not report["systemMatches"]:
        raise ValueError("Prepared recovery requires compatible encrypted backup")
    receipt, receipt_raw = read_prepared_receipt(config_fd, favorite_fd)
    if receipt.get("asrVersion") != version:
        raise ValueError("Prepared target version does not match")
    current_raw = read_prepared("config.json", config_fd, favorite_fd)
    if current_raw is None:
        raise ValueError("Prepare the destination configuration first")
    current = strict_object(current_raw)
    updated = merge_portable(source, current, migrate)
    changes = {"config.json": current_raw if updated == current else json_bytes(updated)}
    if include_credentials and "secrets.json" in members:
        target_raw = read_prepared("secrets.json", config_fd, favorite_fd)
        old = strict_object(target_raw) if target_raw is not None else {}
        changes["secrets.json"] = json_bytes(merge_portable_secrets(
            strict_object(members["secrets.json"]), old, source, current, migrate))
    if not migrate and "station-map-cache.json" in members:
        changes["station-map-cache.json"] = members["station-map-cache.json"]
    favorites = {name: content for name, content in members.items()
                 if favorite_member(name) and name != "favorites/favorites-user.json"}
    if favorites and favorite_fd is None:
        raise ValueError("Prepare a private Favorites directory before recovery")
    changes.update(favorites)
    if favorites and "favorites/favorites-user.json" in members:
        state = strict_object(members["favorites/favorites-user.json"])
        old_raw = read_prepared("favorites/favorites-user.json", config_fd, favorite_fd)
        old = strict_object(old_raw) if old_raw is not None else {"version":1, "files":{}}
        if (state.get("version", 1) != 1 or old.get("version", 1) != 1
                or not isinstance(state.get("files", {}), dict) or not isinstance(old.get("files", {}), dict)):
            raise ValueError("Unsupported Favorites metadata version")
        state_files = dict(old.get("files", {}))
        for name in favorites:
            leaf = name.split("/", 1)[1]
            if leaf in state.get("files", {}):
                if not isinstance(state["files"][leaf], dict):
                    raise ValueError("Invalid Favorites metadata")
                state_files[leaf] = state["files"][leaf]
            else:
                state_files.pop(leaf, None)
        changes["favorites/favorites-user.json"] = json_bytes({**old, "version":1, "files":state_files})
    originals = {name:read_prepared(name, config_fd, favorite_fd) for name in changes}
    changes = {name:data for name,data in changes.items() if originals[name] != data}
    originals = {name:originals[name] for name in changes}
    def digest(data):
        return None if data is None else hashlib.sha256(data).hexdigest()
    scope = "prepared-migration" if migrate else "prepared-restore"
    changed_files = sorted(changes)
    if changes:
        next_checksums = dict(receipt["checksums"])
        next_checksums.update({name:digest(data) for name,data in changes.items()})
        if len(next_checksums) > len(FILES) + MAX_FAVORITES + 1:
            raise ValueError("Prepared destination exceeds supported file count")
        updated_receipt = {**receipt, "checksums":next_checksums, "files":sorted(next_checksums),
                           "preparedOperation":scope, "sourceBackupCreatedUtc":report["createdUtc"]}
        changes[PREPARED_RECEIPT] = json_bytes(updated_receipt)
        originals[PREPARED_RECEIPT] = receipt_raw
    records = {name:{"before":digest(originals[name]), "after":digest(changes[name])} for name in sorted(changes)}
    identity = os.fstat(config_fd)
    confirmation = hashlib.sha256(json_bytes({"scope":scope, "target":[identity.st_dev, identity.st_ino],
                                             "version":version, "credentials":include_credentials,
                                             "source":{name:digest(data) for name,data in sorted(members.items())},
                                             "targetReceipt":digest(receipt_raw), "records":records})).hexdigest()
    plan = {"ok":True, "scope":scope, "installed":False, "sourceVersion":report["asrVersion"],
            "targetVersion":version, "sourceNode":node_number(source["node"]), "targetNode":node_number(current["node"]),
            "changedFiles":changed_files, "confirmation":confirmation, "credentialsIncluded":include_credentials,
            "runtimeProvisioningRequired":True}
    return plan, originals, changes, records


def prepared_replace(name: str, data: bytes | None, config_fd: int, favorite_fd: int | None):
    directory, leaf, _, _ = member_location(name, config_fd, favorite_fd)
    if data is None:
        os.unlink(leaf, dir_fd=directory)
    else:
        temporary = ".asr-prepared-" + secrets.token_hex(12)
        private_write(directory, temporary, data)
        try:
            os.replace(temporary, leaf, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
    os.fsync(directory)


def write_prepared_journal(config_fd: int, originals: dict, records: dict) -> int:
    building = ".asr-recovery-building-" + secrets.token_hex(12)
    os.mkdir(building, 0o700, dir_fd=config_fd)
    journal = os.open(building, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=config_fd)
    published = False
    try:
        manifest = {}
        for index, name in enumerate(sorted(records)):
            entry = dict(records[name], slot=str(index))
            manifest[name] = entry
            if originals[name] is not None:
                private_write(journal, str(index), originals[name])
        private_write(journal, "journal.json", json_bytes({"schema":1, "records":manifest}))
        os.fsync(journal)
        os.rename(building, PREPARED_JOURNAL, src_dir_fd=config_fd, dst_dir_fd=config_fd)
        published = True
        os.fsync(config_fd)
        return journal
    except BaseException:
        if not published:
            for name in os.listdir(journal):
                os.unlink(name, dir_fd=journal)
            os.rmdir(building, dir_fd=config_fd)
        os.close(journal)
        raise


def remove_prepared_journal(config_fd: int, journal: int):
    for name in os.listdir(journal):
        if not re.fullmatch(r"[0-9]+|journal.json|committed", name):
            raise ValueError("Unexpected recovery journal contents")
    # Retire the complete journal atomically before deleting private copies.
    # If cleanup is interrupted, the remaining retired directory is not an
    # active transaction and can be inspected by the operator.
    retired = ".asr-recovery-finished-" + secrets.token_hex(12)
    os.rename(PREPARED_JOURNAL, retired, src_dir_fd=config_fd, dst_dir_fd=config_fd)
    os.fsync(config_fd)
    try:
        for name in os.listdir(journal):
            os.unlink(name, dir_fd=journal)
        os.fsync(journal)
        os.rmdir(retired, dir_fd=config_fd)
        os.fsync(config_fd)
    except OSError:
        return retired
    return None


def rollback_prepared(config_fd: int, favorite_fd: int | None, journal: int):
    info = os.fstat(journal)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Unsafe prepared recovery journal")
    committed = read_config_file(journal, "committed", 16, False)
    raw = read_config_file(journal, "journal.json", MAX_MANIFEST)
    if raw is None:
        raise ValueError("Incomplete recovery journal; manual offline review required")
    manifest = strict_object(raw)
    records = manifest.get("records")
    if manifest.get("schema") != 1 or not isinstance(records, dict) or len(records) > len(FILES) + MAX_FAVORITES + 2:
        raise ValueError("Invalid prepared recovery journal")
    restore = {}
    slots = set()
    for name, entry in records.items():
        if not prepared_member(name) or not isinstance(entry, dict) or set(entry) != {"slot","before","after"}:
            raise ValueError("Invalid prepared recovery record")
        slot = entry["slot"]
        if not isinstance(slot, str) or not re.fullmatch(r"[0-9]{1,3}", slot) or slot in slots:
            raise ValueError("Invalid prepared recovery slot")
        slots.add(slot)
        if (not isinstance(entry["after"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["after"])
                or (entry["before"] is not None and (not isinstance(entry["before"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["before"])))):
            raise ValueError("Invalid recovery checksum")
        original = read_config_file(journal, slot, MAX_FILE, False)
        current = read_prepared(name, config_fd, favorite_fd)
        before = None if original is None else hashlib.sha256(original).hexdigest()
        actual = None if current is None else hashlib.sha256(current).hexdigest()
        allowed = (entry["after"],) if committed == b"committed\n" else (entry["before"], entry["after"])
        if before != entry["before"] or actual not in allowed:
            raise ValueError("Prepared recovery journal or target changed; refusing overwrite")
        restore[name] = (original, current)
    if committed == b"committed\n":
        residue = remove_prepared_journal(config_fd, journal)
        return "already-committed" if residue is None else "already-committed-cleanup-pending"
    for name, (original, current) in restore.items():
        if original != current:
            prepared_replace(name, original, config_fd, favorite_fd)
    residue = remove_prepared_journal(config_fd, journal)
    return "rolled-back" if residue is None else "rolled-back-cleanup-pending"


def prepared_recovery(archive: Path | None, target: Path, version: str | None, password: bytes | None,
                      migrate=False, include_credentials=False, confirmation: str | None=None, recover=False):
    config_fd = prepared_open(target)
    favorite_fd = None
    journal = None
    try:
        fcntl.flock(config_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        favorite_fd = prepared_favorites(config_fd)
        if favorite_fd is not None:
            fcntl.flock(favorite_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            journal = os.open(PREPARED_JOURNAL, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=config_fd)
        except FileNotFoundError:
            journal = None
        if recover:
            return {"ok":True, "installed":False, "recovery":
                    rollback_prepared(config_fd, favorite_fd, journal) if journal is not None else "no-pending-transaction"}
        if journal is not None:
            raise ValueError("Prepared recovery pending; recover it before another operation")
        plan, originals, changes, records = prepared_plan(archive, config_fd, favorite_fd, version, password, migrate, include_credentials)
        if confirmation is None:
            return {**plan, "previewOnly":True}
        if not re.fullmatch(r"[0-9a-f]{64}", confirmation) or not hmac.compare_digest(confirmation, plan["confirmation"]):
            raise ValueError("Prepared recovery confirmation expired or does not match")
        if not changes:
            return {**plan, "applied":False}
        journal = write_prepared_journal(config_fd, originals, records)
        try:
            for name, data in changes.items():
                if read_prepared(name, config_fd, favorite_fd) != originals[name]:
                    raise ValueError("Prepared target changed during recovery")
                prepared_replace(name, data, config_fd, favorite_fd)
            for name, data in changes.items():
                if read_prepared(name, config_fd, favorite_fd) != data:
                    raise ValueError("Prepared recovery verification failed")
        except BaseException:
            rollback_prepared(config_fd, favorite_fd, journal)
            raise
        try:
            private_write(journal, "committed", b"committed\n")
            os.fsync(journal)
        except OSError:
            return {**plan, "applied":True, "recoveryPending":True,
                    "warning":"Commit durability uncertain; run prepared recovery before use"}
        residue = remove_prepared_journal(config_fd, journal)
        return {**plan, "applied":True, "cleanupPending":residue is not None}
    finally:
        if journal is not None:
            os.close(journal)
        if favorite_fd is not None:
            os.close(favorite_fd)
        os.close(config_fd)


BROWSER_MAX_ARCHIVE = 8 * 1024 * 1024


def installed_version(release: Path) -> str:
    """Resolve the installed master version, never a browser-supplied value."""
    release = release.resolve(strict=True)
    if release == Path("/opt/asr-source"):
        info = strict_object((release / "package.json").read_bytes())
        version = info.get("version")
    elif release.parent == Path("/opt/allscan-reimagined/releases"):
        version = release.name
    else:
        raise ValueError("Installed release location not recognized")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+(?:[-+][A-Za-z0-9.-]+)?", version):
        raise ValueError("Installed version not recognized")
    return version


def browser_backup(source: Path, favorites: Path, version: str, selected: tuple[str, ...], password: bytes) -> bytes:
    """Return only the authenticated encrypted envelope; no server-side archive."""
    if len(password) < 16 or len(password) > 1024:
        raise ValueError("Invalid backup passphrase")
    manifest, data = snapshot(source, version, favorites, selected)
    envelope = encrypt_archive(archive_bytes(manifest, data), password)
    if len(envelope) > BROWSER_MAX_ARCHIVE:
        raise ValueError("Backup exceeds browser limit; use the local utility")
    return envelope


def export_browser_download(selected: tuple[str, ...]) -> bytes:
    password = sys.stdin.buffer.read(1025)
    version = installed_version(Path(__file__).resolve().parent.parent)
    return browser_backup(Path("/etc/allscan-reimagined"), Path("/etc/allscan"), version, selected, password)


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


def browser_display_plan(path: Path, target: Path, version: str, password: bytes) -> dict:
    if not isinstance(password, bytes) or not 1 <= len(password) <= 1024:
        raise ValueError("Invalid backup passphrase")
    directory = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
        original, encoded, plan = display_plan(path, directory, version, password)
    finally:
        os.close(directory)
    updated = strict_object(encoded)
    return {**plan, "encrypted":True, "restoreSupported":False,
            "expectedConfigSha256":hashlib.sha256(original).hexdigest(),
            "preferences":{key:updated[key] for key in plan["changedFields"]}}


def main() -> int:
    parser = argparse.ArgumentParser(description="Export ASR config to a local mode-0600 archive. Treat as sensitive.")
    parser.add_argument("--source", type=Path, default=Path("/etc/allscan-reimagined"))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--output", type=Path)
    group.add_argument("--export-download", action="store_true", help=argparse.SUPPRESS)
    group.add_argument("--preview-display-upload", type=Path, help=argparse.SUPPRESS)
    group.add_argument("--inspect-upload", type=Path, help=argparse.SUPPRESS)
    group.add_argument("--inspect", type=Path, help="Validate an existing archive without extracting it")
    group.add_argument("--preview", type=Path, help="Compare backup to local config without applying it")
    group.add_argument("--preview-native-portable-restore", type=Path, help="Preview portable settings on an already provisioned native node")
    group.add_argument("--apply-native-portable-restore", type=Path, help="Apply confirmed portable settings only")
    group.add_argument("--preview-native-portable-migration", type=Path, help="Preview portable settings migration to a provisioned native node")
    group.add_argument("--apply-native-portable-migration", type=Path, help="Apply confirmed portable settings migration only")
    group.add_argument("--plan-missing-standard",type=Path,help="Preview a missing Standard Bridge using explicit destination inputs")
    group.add_argument("--preview-native-runtime-recovery",type=Path,help="Preview one missing runtime through the supported installer")
    group.add_argument("--apply-native-runtime-recovery",type=Path,help="Apply one confirmed missing runtime through the supported installer")
    group.add_argument("--audit-native-migration", type=Path, help="Read-only native destination runtime and ownership audit")
    group.add_argument("--preview-migration", type=Path, help="Review encrypted backup node mappings without applying changes")
    group.add_argument("--preview-display", type=Path, help="Preview same-node display preferences only")
    group.add_argument("--restore-display", type=Path, help="Apply confirmed display preferences only")
    group.add_argument("--preview-prepared-restore", type=Path, help="Review restoration into a private staged recovery tree")
    group.add_argument("--apply-prepared-restore", type=Path, help="Confirm restoration into a private staged recovery tree")
    group.add_argument("--preview-prepared-migration", type=Path, help="Review portable migration into a private staged destination")
    group.add_argument("--apply-prepared-migration", type=Path, help="Confirm migration into a private staged destination")
    group.add_argument("--recover-prepared", action="store_true", help="Recover an interrupted prepared-tree transaction")
    group.add_argument("--stage-recovery", type=Path, help="Recover encrypted backup to a new private offline directory")
    parser.add_argument("--bridge-id",help="Source identity for missing Standard Bridge preview")
    parser.add_argument("--setup-input",type=Path,help="Private root-owned noncredential JSON for missing Standard Bridge preview")
    parser.add_argument("--runtime-setup-input",type=Path,help="Private root-owned runtime setup JSON, including fresh credentials when required")
    parser.add_argument("--safety-dir",type=Path,help="Existing private directory for native portable recovery safety backup")
    parser.add_argument("--prepared-target", type=Path, help="Operator-owned 0700 offline recovery tree")
    parser.add_argument("--include-credentials", action="store_true", help="Explicitly include portable credential fields in prepared recovery")
    parser.add_argument("--destination", type=Path, help="New offline recovery directory")
    parser.add_argument("--confirm", help="Confirmation from the display preview")
    parser.add_argument("--version")
    parser.add_argument("--favorites-dir", type=Path, default=Path("/etc/allscan"))
    parser.add_argument("--favorite", action="append", default=[], help="Explicit Favorites filename to include in encrypted export")
    parser.add_argument("--encrypted", action="store_true", help="Use authenticated encryption; prompt on terminal for passphrase")
    args = parser.parse_args()
    if args.plan_missing_standard is not None:
        if not args.encrypted or not args.bridge_id or args.setup_input is None or args.version is not None or args.source != Path("/etc/allscan-reimagined"):
            parser.error("Missing Standard Bridge preview requires --encrypted, --bridge-id, --setup-input and actual native destination")
    elif args.bridge_id is not None or args.setup_input is not None:
        parser.error("--bridge-id and --setup-input require --plan-missing-standard")
    runtime_archive = args.preview_native_runtime_recovery or args.apply_native_runtime_recovery
    runtime_apply = args.apply_native_runtime_recovery is not None
    if runtime_archive is not None:
        if (not args.encrypted or args.runtime_setup_input is None or args.source != Path("/etc/allscan-reimagined")
                or args.version is not None or (runtime_apply and args.confirm is None)):
            parser.error("Native runtime recovery requires --encrypted, --runtime-setup-input and fresh confirmation for apply")
    elif args.runtime_setup_input is not None:
        parser.error("--runtime-setup-input requires native runtime recovery")
    native_archive = args.preview_native_portable_restore or args.apply_native_portable_restore or args.preview_native_portable_migration or args.apply_native_portable_migration
    native_apply = args.apply_native_portable_restore is not None or args.apply_native_portable_migration is not None
    native_migrate = args.preview_native_portable_migration is not None or args.apply_native_portable_migration is not None
    if native_archive is not None:
        if not args.encrypted or args.source != Path("/etc/allscan-reimagined") or args.version is not None:
            parser.error("Native portable recovery requires --encrypted and the actual installed configuration/version")
        if native_apply and (args.confirm is None or args.safety_dir is None):
            parser.error("Native portable apply requires --confirm and --safety-dir")
    if args.safety_dir is not None and not native_apply:
        parser.error("--safety-dir is only for native portable apply")
    prepared_archive = args.preview_prepared_restore or args.apply_prepared_restore or args.preview_prepared_migration or args.apply_prepared_migration
    prepared_apply = args.apply_prepared_restore is not None or args.apply_prepared_migration is not None
    prepared_migrate = args.preview_prepared_migration is not None or args.apply_prepared_migration is not None
    if (prepared_archive is not None or args.recover_prepared) != (args.prepared_target is not None):
        parser.error("Prepared recovery requires an explicit --prepared-target")
    if prepared_archive is not None and (not args.encrypted or args.version is None):
        parser.error("Prepared recovery requires --encrypted and --version")
    if prepared_apply and args.confirm is None:
        parser.error("Prepared apply requires the confirmation from a fresh preview")
    if args.include_credentials and prepared_archive is None:
        parser.error("--include-credentials is only for prepared recovery")
    if (args.stage_recovery is None) != (args.destination is None):
        parser.error("--stage-recovery and --destination must be used together")
    if (args.stage_recovery is not None or args.preview_migration is not None or args.audit_native_migration is not None) and not args.encrypted:
        parser.error("Staged recovery and migration preview require --encrypted")
    if args.favorite and not (args.export_download or (args.output is not None and args.encrypted)):
        parser.error("--favorite requires encrypted export")
    if args.confirm is not None and args.restore_display is None and not prepared_apply and not native_apply and not runtime_apply:
        parser.error("--confirm is only valid for a restore or migration apply operation")
    try:
        password = None
        if args.export_download:
            sys.stdout.buffer.write(export_browser_download(tuple(args.favorite)))
            return 0
        if args.preview_display_upload is not None:
            supplied = sys.stdin.buffer.read(1025)
            result = browser_display_plan(args.preview_display_upload, Path("/etc/allscan-reimagined"),
                                          installed_version(Path(__file__).resolve().parent.parent), supplied)
            print(json.dumps(result, sort_keys=True))
            return 0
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
        if args.recover_prepared:
            result = prepared_recovery(None, args.prepared_target, None, None, recover=True)
        elif prepared_archive is not None:
            result = prepared_recovery(prepared_archive, args.prepared_target, args.version, password,
                                       prepared_migrate, args.include_credentials, args.confirm if prepared_apply else None)
        elif args.stage_recovery is not None:
            result = stage_recovery(args.stage_recovery, args.destination, password)
        elif native_archive is not None:
            result = native_portable_recovery(native_archive,password,native_migrate,
                                              args.confirm if native_apply else None,args.safety_dir)
        elif runtime_archive is not None:
            result = native_runtime_recovery(runtime_archive,password,args.runtime_setup_input,
                                             args.confirm if runtime_apply else None)
        elif args.plan_missing_standard is not None:
            result = native_missing_standard_plan(args.plan_missing_standard,password,args.bridge_id,args.setup_input)
        elif args.audit_native_migration is not None:
            result = native_migration_audit(args.audit_native_migration, password)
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
        if args.export_download:
            return 1
        print(json.dumps({"ok": False, "error": ("Backup validation failed" if args.inspect_upload is not None or args.preview_display_upload is not None else str(exc)) if isinstance(exc, ValueError) else "Configuration or archive I/O failed"}))
        return 1
    if args.output is not None and not args.encrypted:
        print("WARNING: this legacy backup is unencrypted and contains sensitive data.", file=sys.stderr)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
