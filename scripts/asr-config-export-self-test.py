#!/usr/bin/env python3
"""Sensitive export safety checks (#127)."""
import importlib.util
import io
import hashlib
import fcntl
import subprocess
import sys
import json
import os
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory

spec = importlib.util.spec_from_file_location("asr_config_export", Path(__file__).with_name("asr-config-export.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    source = root / "source"
    source.mkdir()
    (source / "config.json").write_text('{"bridges":[{"name":"test"}]}')
    (source / "secrets.json").write_text('{"password":"TEST-SECRET"}')
    archive = root / "backup.tar.gz"
    result = module.export(source, archive, "1.0.0-beta.8.4")
    assert result["containsSensitiveData"] and not result["restoreSupported"]
    assert archive.stat().st_mode & 0o777 == 0o600
    # Exercise only synthetic credentials, never the host's configuration.
    password = b"synthetic fixture long passphrase"
    encrypted = root / "protected.asrb"
    result = module.export(source, encrypted, "1.0.0-beta.8.4", password)
    assert result["encrypted"] and encrypted.stat().st_mode & 0o777 == 0o600
    raw = encrypted.read_bytes()
    assert raw.startswith(module.ENCRYPTED_MAGIC)
    assert b"TEST-SECRET" not in raw and b"secrets.json" not in raw and password not in raw
    assert module.inspect_backup(encrypted, password)["encrypted"]
    other = root / "other.asrb"
    module.export(source, other, "1.0.0-beta.8.4", password)
    assert other.read_bytes() != raw
    for path, supplied in ((encrypted, None), (encrypted, b"incorrect passphrase"), (archive, password)):
        try:
            module.inspect_backup(path, supplied)
        except ValueError as error:
            assert "TEST-SECRET" not in str(error)
        else:
            raise AssertionError("Wrong or missing encryption mode accepted")
    modified = root / "modified.asrb"
    for offset in (len(module.ENCRYPTED_MAGIC), module.HEADER_BYTES, len(raw)-1):
        broken = bytearray(raw)
        broken[offset] ^= 1
        modified.write_bytes(broken)
        try:
            module.inspect_backup(modified, password)
        except ValueError:
            pass
        else:
            raise AssertionError("Modified encrypted backup accepted")
    modified.write_bytes(raw[:-1])
    try:
        module.inspect_backup(modified, password)
    except ValueError:
        pass
    else:
        raise AssertionError("Truncated encrypted backup accepted")
    try:
        module.export(source, root / "weak.asrb", "1.0.0-beta.8.4", b"short")
    except ValueError:
        pass
    else:
        raise AssertionError("Weak passphrase accepted")
    assert not (root / "weak.asrb").exists()
    # A noninteractive invocation must fail rather than echo or accept a password.
    proc = subprocess.run([sys.executable, str(Path(module.__file__)), "--inspect", str(encrypted), "--encrypted"],
                          input=password+b"\n", capture_output=True, start_new_session=True)
    assert proc.returncode != 0 and password not in proc.stdout+proc.stderr
    with tarfile.open(archive) as stream:
        assert sorted(stream.getnames()) == ["config.json", "manifest.json", "secrets.json"]
        manifest = json.load(stream.extractfile("manifest.json"))
        assert manifest["files"]["secrets.json"]["bytes"] > 0
        assert stream.extractfile("secrets.json").read() == b'{"password":"TEST-SECRET"}'
    preview = module.inspect_backup(archive)
    assert preview["bridgeCount"] == 1
    assert preview["files"] == ["config.json", "secrets.json"]
    assert preview["restoreSupported"] is False
    assert "TEST-SECRET" not in json.dumps(preview)
    cli = subprocess.check_output([sys.executable, str(Path(module.__file__)), "--inspect", str(archive)])
    assert json.loads(cli) == preview
    with tarfile.open(archive) as stream:
        original = {member.name: stream.extractfile(member).read() for member in stream}
    bad = root / "bad-inspect.tar.gz"

    def reject(entries):
        with tarfile.open(bad, "w:gz") as stream:
            for name, content in entries:
                member = tarfile.TarInfo(name)
                if content is None:
                    member.type = tarfile.SYMTYPE
                    member.linkname = "config.json"
                    stream.addfile(member)
                else:
                    member.size = len(content)
                    stream.addfile(member, io.BytesIO(content))
        try:
            module.inspect_backup(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("Malformed backup was accepted")
        finally:
            bad.unlink()

    reject([*original.items(), ("../escape", b"x")])
    reject([*original.items(), ("config.json", b"{}")])
    reject([*original.items(), ("unexpected", None)])
    reject([(k, None if k == "config.json" else v) for k, v in original.items()])
    reject([(k, b'{}' if k == "config.json" else v) for k, v in original.items()])
    reject([(k, v) for k, v in original.items() if k != "secrets.json"])
    for changes in ({"schema": 2}, {"restoreSupported": True}, {"schema": True}, {"asrVersion": "bad\nvalue"}):
        altered = dict(json.loads(original["manifest.json"]), **changes)
        reject([(k, json.dumps(altered).encode() if k == "manifest.json" else v) for k, v in original.items()])
    for malformed in (b'{"a":1,"a":2}', b'[]', b'{"a":NaN}'):
        altered = json.loads(original["manifest.json"])
        altered["files"]["config.json"] = {"bytes": len(malformed), "sha256": hashlib.sha256(malformed).hexdigest()}
        reject([(k, json.dumps(altered).encode() if k == "manifest.json" else malformed if k == "config.json" else v) for k, v in original.items()])
    bad.write_bytes(archive.read_bytes()[:-8])
    try:
        module.inspect_backup(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("Truncated gzip accepted")
    bad.unlink()
    bad.symlink_to(archive)
    try:
        module.inspect_backup(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("Archive symlink accepted")
    bad.unlink()
    try:
        module.export(source, archive, "1.0.0-beta.8.4")
        raise AssertionError("overwriting backup was allowed")
    except ValueError:
        pass
    (source / "config.json").write_text('{"node":"641890","bridges":[{"id":"dmr","node":"1001"},{"id":"ysf","node":"1999"},{"id":"p25","node":"1999"}]}')
    comparison = root / "comparison.tar.gz"
    module.export(source, comparison, "1.0.0-beta.8.8")
    snapshot = (source / "config.json").read_bytes()
    preview = module.preview_backup(comparison, source, "1.0.0-beta.8.8")
    assert preview["primaryNodeMatches"] and preview["bridgeNodeLayoutMatches"]
    assert preview["versionMatches"]
    assert preview["blockers"] == ["restore-not-implemented", "runtime-ownership-and-dependencies-not-verified"]
    assert (source / "config.json").read_bytes() == snapshot
    assert "TEST-SECRET" not in json.dumps(preview)
    target = root / "target"
    target.mkdir()
    (target / "config.json").write_text('{"node":"1001","bridges":[{"id":"dmr","node":"641890"},{"id":"dmr","node":"1001"}]}')
    preview = module.preview_backup(comparison, target, "different")
    assert {"primary-node-mismatch", "bridge-node-layout-differs", "target-primary-bridge-conflict",
            "target-primary-bridge-node-conflict", "target-missing-or-duplicate-bridge-id", "version-mismatch"} <= set(preview["blockers"])
    assert not preview["primaryNodeMatches"] and not preview["versionMatches"]
    lock = os.open(source, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            module.export(source, root / "locked.tar.gz", "1.0.0-beta.8.8")
        except BlockingIOError:
            pass
        else:
            raise AssertionError("Export ignored active configuration lock")
    finally:
        os.close(lock)
    (source / "config.json").write_bytes(snapshot)
    hardlink = root / "extra-config"
    os.link(source / "config.json", hardlink)
    try:
        module.export(source, root / "hardlink.tar.gz", "1.0.0-beta.8.8")
    except ValueError:
        pass
    else:
        raise AssertionError("Hardlink exported")
    hardlink.unlink()
    saved = {"node": "641890", "bridges": [{"id": "dmr", "node": "1001", "clientUrl": "https://example.invalid/backup"}],
             "headerTitle": "Saved dashboard", "lowPowerMode": True, "maintainFriendlyNames": True,
             "requireLogin": False}
    (source / "config.json").write_text(json.dumps(saved))
    display_archive = root / "display.tar.gz"
    module.export(source, display_archive, "1.0.0-beta.8.8")
    local = {"node": "641890", "bridges": [{"id": "dmr", "node": "1001", "clientUrl": "https://example.invalid/local"}],
             "headerTitle": "Current dashboard", "lowPowerMode": False, "requireLogin": True}
    target_file = target / "config.json"
    target_file.write_text(json.dumps(local))
    target_file.chmod(0o640)
    target_secret = target / "secrets.json"
    target_secret.write_text('{"password":"LOCAL-SECRET"}')
    before = target_file.read_bytes()
    encrypted_display = root / "display.asrb"
    module.export(source, encrypted_display, "1.0.0-beta.8.8", password)
    assert module.preview_backup(encrypted_display, target, "1.0.0-beta.8.8", password)["encrypted"]
    encrypted_plan = module.display_restore(encrypted_display, target, "1.0.0-beta.8.8", password=password)
    plan = module.display_restore(display_archive, target, "1.0.0-beta.8.8")
    assert plan == encrypted_plan
    assert plan["previewOnly"] and plan["changedFields"] == ["headerTitle", "lowPowerMode", "maintainFriendlyNames"]
    assert target_file.read_bytes() == before
    assert not list(target.glob("config-before-*"))
    target_file.write_bytes(before + b" ")
    try:
        module.display_restore(display_archive, target, "1.0.0-beta.8.8", plan["confirmation"])
    except ValueError:
        pass
    else:
        raise AssertionError("Stale confirmation accepted")
    assert not list(target.glob("config-before-*"))
    target_file.write_bytes(before)
    plan = module.display_restore(display_archive, target, "1.0.0-beta.8.8")
    old_replace = module.os.replace
    def failed_replace(*args, **kwargs):
        raise OSError("simulated failure")
    module.os.replace = failed_replace
    try:
        try:
            module.display_restore(display_archive, target, "1.0.0-beta.8.8", plan["confirmation"])
        except OSError:
            pass
        else:
            raise AssertionError("Injected failure ignored")
    finally:
        module.os.replace = old_replace
    assert target_file.read_bytes() == before
    assert not list(target.glob(".asr-display-restore-*"))
    result = module.display_restore(encrypted_display, target, "1.0.0-beta.8.8", plan["confirmation"], password)
    assert result["applied"]
    safety_copy = target / result["safetyCopy"]
    assert safety_copy.read_bytes() == before and safety_copy.stat().st_mode & 0o777 == 0o600
    expected = dict(local, headerTitle="Saved dashboard", lowPowerMode=True, maintainFriendlyNames=True)
    assert json.loads(target_file.read_bytes()) == expected
    assert target_file.stat().st_mode & 0o777 == 0o640
    assert json.loads(target_secret.read_bytes()) == {"password": "LOCAL-SECRET"}
    plan = module.display_restore(display_archive, target, "1.0.0-beta.8.8")
    assert not plan["changedFields"]
    assert not module.display_restore(display_archive, target, "1.0.0-beta.8.8", plan["confirmation"])["applied"]
    (source / "secrets.json").unlink()
    (source / "secrets.json").symlink_to(source / "config.json")
    try:
        module.export(source, root / "bad.tar.gz", "1.0.0-beta.8.4")
        raise AssertionError("symlink export was allowed")
    except ValueError:
        pass
    assert not (root / "bad.tar.gz").exists()
    (source / "secrets.json").unlink()
    (source / "config.json").write_text("invalid json")
    try:
        module.export(source, root / "bad.tar.gz", "1.0.0-beta.8.4")
        raise AssertionError("invalid JSON export was allowed")
    except ValueError:
        pass
print("ASR sensitive configuration export self-test: PASS")
