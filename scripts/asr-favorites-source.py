#!/usr/bin/env python3
"""Safely make stock AllScan and ASR use the canonical Favorites source."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import runpy
import re
from pathlib import Path
import sqlite3
import stat
import tempfile
import time


CFG_ID_FAVORITES = 2
CANONICAL_ENTRY = "/etc/allscan/favorites.ini"
DEFAULT_ENTRIES = [
    "favorites.ini",
    "../supermon/favorites.ini",
    CANONICAL_ENTRY,
]
EMPTY_CANONICAL_CONTENT = (
    "; Primary Favorites list shared by stock AllScan and AllScan Reimagined.\n"
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_preserved(content: str, destination: Path, mode: int = 0o664) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=destination.parent,
        prefix=".asr-favorites-source.",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.chmod(mode)
        os.replace(temporary, destination)
        directory_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def has_favorite_entries(path: Path) -> bool:
    """A comment-only placeholder is not an operator's Favorites list."""
    manager = runpy.run_path(str(Path(__file__).with_name("asr-favorites-manager.py")))
    try:
        data, _ = manager["read_recovery_file"](path)
        return bool(manager["recovery_entries"](data))
    except (OSError, ValueError, UnicodeError):
        return False


def initialize_canonical(canonical: Path, stock_favorites: Path) -> str:
    if canonical.parent.resolve() != canonical.parent or canonical.is_symlink():
        raise ValueError("Canonical Favorites path must not be a symbolic link.")
    if canonical.exists():
        if not canonical.is_file():
            raise ValueError("Canonical Favorites path is not a regular file.")
        return "existing" if has_favorite_entries(canonical) else "existing-unrecognized"

    manager = runpy.run_path(str(Path(__file__).with_name("asr-favorites-manager.py")))
    candidates = (
        (stock_favorites, "stock"),
        (stock_favorites.parent.parent / "supermon" / "favorites.ini", "legacy-supermon"),
        (stock_favorites.parent.parent / "supermon2" / "favorites.ini", "legacy-supermon"),
    )
    for candidate, source in candidates:
        if candidate == canonical:
            continue
        try:
            raw, _ = manager["read_recovery_file"](candidate)
            rows = manager["recovery_entries"](raw)
        except (OSError, ValueError, UnicodeError):
            continue
        if manager["sample_fingerprint"](rows) in manager["PRISTINE_SAMPLE_FINGERPRINTS"]:
            continue
        write_preserved(raw.decode("utf-8"), canonical)
        return source

    # Legacy sample and versioned backups are deliberately not auto-selected.
    # A newly created primary is reported honestly, and recovery is explicit.
    write_preserved(EMPTY_CANONICAL_CONTENT, canonical)
    return "new-empty"


def legacy_recovery_candidates(stock: Path, migrations: Path, capture: bool = False) -> dict[str, object]:
    manager = runpy.run_path(str(Path(__file__).with_name("asr-favorites-manager.py")))
    read_file = manager["read_recovery_file"]
    entries = manager["recovery_entries"]
    fingerprint = manager["sample_fingerprint"]
    pristine = manager["PRISTINE_SAMPLE_FINGERPRINTS"]
    candidates = []
    warnings = []
    if capture:
        for name, kind in (("favorites-Sample.ini", "sample"), ("favorites.ini", "stock")):
            path = stock.parent / name
            try:
                raw, metadata = read_file(path)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                warnings.append(f"{path}: {error}")
                continue
            try:
                rows = entries(raw)
            except (ValueError, UnicodeError) as error:
                # Leave unsupported lists untouched; do not claim preservation.
                warnings.append(f"{path}: {error}")
                continue
            if fingerprint(rows) in pristine:
                continue
            migrations.mkdir(mode=0o700, parents=True, exist_ok=True)
            if migrations.resolve(strict=True) != migrations or migrations.stat().st_mode & 0o022:
                raise ValueError("Migration directory must be a protected real directory.")
            name = f"favorites-legacy-{kind}-before-{hashlib.sha256(raw).hexdigest()}.ini"
            destination = migrations / name
            if destination.exists():
                if read_file(destination)[0] != raw:
                    raise ValueError("Existing Favorites snapshot does not match its fingerprint.")
            else:
                fd, temp = tempfile.mkstemp(dir=migrations, prefix=".legacy-favorites-")
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.utime(temp, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
                    os.replace(temp, destination)
                    directory_fd = os.open(migrations, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
                finally:
                    Path(temp).unlink(missing_ok=True)
    paths = []
    for directory in sorted(stock.parent.parent.glob("allscan.bak.*"))[:100]:
        if not re.fullmatch(r"allscan\.bak\.v?[0-9]+(?:\.[0-9]+){1,3}", directory.name) or directory.is_symlink():
            continue
        paths.extend(directory / name for name in ("favorites.ini", "favorites-Sample.ini"))
    paths.extend(sorted(migrations.glob("favorites-legacy-*-before-*.ini"))[:200])
    for path in paths:
        try:
            raw, metadata, rows = manager["recovery_payload"](
                path, allowed_root=stock.parent.parent, migrations=migrations)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, UnicodeError) as error:
            warnings.append(f"{path}: {error}")
            continue
        candidates.append({"path": str(path), "entryCount": len(rows), "modified": datetime.fromtimestamp(metadata.st_mtime, timezone.utc).isoformat()})
    return {"recoveryCandidates": candidates, "recoveryWarnings": warnings}


def ordered_sources(raw: str | None) -> list[str]:
    entries = [
        item.strip()
        for item in (raw.split(",") if raw is not None else DEFAULT_ENTRIES)
        if item.strip()
    ]
    result = [CANONICAL_ENTRY]
    for entry in entries:
        if entry != CANONICAL_ENTRY and entry not in result:
            result.append(entry)
    return result


def source_policy_ready(database: Path, canonical: Path) -> bool:
    if not database.is_file() or canonical.parent.resolve() != canonical.parent or canonical.is_symlink() or not canonical.is_file():
        return False
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5)
    try:
        row = connection.execute(
            "SELECT val FROM cfg WHERE cfg_id=?",
            (CFG_ID_FAVORITES,),
        ).fetchone()
        if row is None:
            return False
        entries = [item.strip() for item in str(row[0]).split(",") if item.strip()]
        return bool(entries) and entries[0] == CANONICAL_ENTRY
    finally:
        connection.close()


def apply_source_policy(
    database: Path,
    canonical: Path,
    stock_favorites: Path,
    migration_dir: Path,
) -> dict[str, object]:
    if not database.is_file():
        raise ValueError("Shared AllScan database was not found.")
    migration_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if migration_dir.resolve(strict=True) != migration_dir or migration_dir.stat().st_mode & 0o022:
        raise ValueError("Migration directory must be a protected real directory.")
    canonical_source = initialize_canonical(canonical, stock_favorites)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    stock_backup = ""
    stock_backup_warning = ""
    manager = runpy.run_path(str(Path(__file__).with_name("asr-favorites-manager.py")))
    try:
        raw, _ = manager["read_recovery_file"](stock_favorites)
        current, _ = manager["read_recovery_file"](canonical)
    except FileNotFoundError:
        raw = current = b""
    except (OSError, ValueError) as error:
        # No unsafe source reads; report skipped backup rather than claiming success.
        raw = current = b""
        stock_backup_warning = str(error)
    else:
        stock_backup_warning = ""
    if raw != current:
        destination = migration_dir / (
            f"favorites-stock-before-canonical-{timestamp}-{os.getpid()}.ini"
        )
        descriptor, temporary = tempfile.mkstemp(dir=migration_dir, prefix=".asr-favorites-stock.")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)
        stock_backup = str(destination)

    connection = sqlite3.connect(database, timeout=10)
    try:
        connection.execute("PRAGMA busy_timeout=10000")
        row = connection.execute(
            "SELECT val FROM cfg WHERE cfg_id=?",
            (CFG_ID_FAVORITES,),
        ).fetchone()
        old_value = str(row[0]) if row is not None else None
        new_value = ",".join(ordered_sources(old_value))
        changed = old_value != new_value
        database_backup = ""
        if changed:
            backup_path = migration_dir / (
                f"allscan-db-before-favorites-source-{timestamp}-{os.getpid()}.db"
            )
            backup_connection = sqlite3.connect(backup_path)
            try:
                connection.backup(backup_connection)
            finally:
                backup_connection.close()
            backup_path.chmod(0o600)
            database_backup = str(backup_path)

            connection.execute("BEGIN IMMEDIATE")
            if row is None:
                connection.execute(
                    "INSERT INTO cfg (cfg_id, val, updated) VALUES (?, ?, ?)",
                    (CFG_ID_FAVORITES, new_value, int(time.time())),
                )
            else:
                connection.execute(
                    "UPDATE cfg SET val=?, updated=? WHERE cfg_id=?",
                    (new_value, int(time.time()), CFG_ID_FAVORITES),
                )
            connection.commit()
        return {
            "ok": True,
            "changed": changed,
            "sourceOrder": ordered_sources(new_value),
            "stockBackup": stock_backup,
            "stockBackupWarning": stock_backup_warning,
            "databaseBackup": database_backup,
            "canonicalSource": canonical_source,
            **legacy_recovery_candidates(stock_favorites, migration_dir),
        }
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def self_test() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-favorites-source-") as directory:
        root = Path(directory)
        database = root / "allscan.db"
        canonical = root / "etc" / "favorites.ini"
        stock = root / "www" / "allscan" / "favorites.ini"
        migrations = root / "migrations"
        canonical.parent.mkdir(parents=True)
        stock.parent.mkdir(parents=True)
        canonical.write_text('label[] = "Canonical 12345"\ncmd[] = "rpt cmd %node% ilink 3 12345"\n', encoding="utf-8")
        stock.write_text('label[] = "Stock 2300"\n', encoding="utf-8")
        canonical_before = digest(canonical)
        stock_before = digest(stock)

        connection = sqlite3.connect(database)
        connection.execute(
            "CREATE TABLE cfg (cfg_id INTEGER PRIMARY KEY, val TEXT NOT NULL, updated INTEGER NOT NULL)"
        )
        connection.execute(
            "INSERT INTO cfg VALUES (?, ?, ?)",
            (
                CFG_ID_FAVORITES,
                "favorites.ini,../supermon/favorites.ini,/etc/allscan/favorites.ini",
                int(time.time()),
            ),
        )
        connection.commit()
        connection.close()

        result = apply_source_policy(database, canonical, stock, migrations)
        assert result["changed"] is True
        assert result["sourceOrder"][0] == CANONICAL_ENTRY
        assert result["stockBackup"]
        assert result["databaseBackup"]
        assert digest(canonical) == canonical_before
        assert digest(stock) == stock_before
        assert Path(str(result["stockBackup"])).read_bytes() == stock.read_bytes()
        assert stat.S_IMODE(Path(str(result["stockBackup"])).stat().st_mode) == 0o600

        connection = sqlite3.connect(database)
        value = connection.execute(
            "SELECT val FROM cfg WHERE cfg_id=?",
            (CFG_ID_FAVORITES,),
        ).fetchone()[0]
        connection.close()
        assert value.startswith(CANONICAL_ENTRY + ",")
        assert source_policy_ready(database, canonical)

        second = apply_source_policy(database, canonical, stock, migrations)
        assert second["changed"] is False
        assert second["databaseBackup"] == ""

        missing_canonical = root / "missing-stock-copy" / "favorites.ini"
        stock_copy = root / "stock-copy" / "favorites.ini"
        stock_copy.parent.mkdir(parents=True)
        stock_copy.write_text('label[] = "Stock-only 524771"\ncmd[] = "rpt cmd %node% ilink 3 524771"\n', encoding="utf-8")
        copied = apply_source_policy(
            database,
            missing_canonical,
            stock_copy,
            root / "stock-copy-migrations",
        )
        assert copied["canonicalSource"] == "stock"
        assert missing_canonical.read_bytes() == stock_copy.read_bytes()
        assert stat.S_IMODE(missing_canonical.stat().st_mode) == 0o664

        empty_canonical = root / "fresh-node" / "favorites.ini"
        initialized = apply_source_policy(
            database,
            empty_canonical,
            root / "fresh-stock" / "favorites.ini",
            root / "fresh-node-migrations",
        )
        assert initialized["canonicalSource"] == "new-empty"
        assert empty_canonical.read_text(encoding="utf-8") == EMPTY_CANONICAL_CONTENT
        assert stat.S_IMODE(empty_canonical.stat().st_mode) == 0o664
    print("canonical Favorites source self-test: ok")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--capture-legacy", action="store_true")
    parser.add_argument("--database", default="/etc/allscan/allscan.db")
    parser.add_argument("--canonical", default=CANONICAL_ENTRY)
    parser.add_argument(
        "--stock-favorites",
        default="/var/www/html/allscan/favorites.ini",
    )
    parser.add_argument(
        "--migration-dir",
        default="/var/lib/allscan-reimagined/migrations",
    )
    args = parser.parse_args()

    if args.self_test:
        self_test()
        return 0
    if args.check:
        ready = source_policy_ready(Path(args.database), Path(args.canonical))
        print(json.dumps({"ok": True, "ready": ready}, separators=(",", ":")))
        return 0 if ready else 3
    if args.capture_legacy:
        if os.geteuid() != 0:
            raise PermissionError("Legacy Favorites capture must run as root.")
        print(json.dumps(legacy_recovery_candidates(Path(args.stock_favorites), Path(args.migration_dir), capture=True)))
        return 0
    if not args.apply or os.geteuid() != 0:
        raise PermissionError("Run this helper as root with --apply.")
    result = apply_source_policy(
        Path(args.database),
        Path(args.canonical),
        Path(args.stock_favorites),
        Path(args.migration_dir),
    )
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, separators=(",", ":")))
        raise SystemExit(1)
