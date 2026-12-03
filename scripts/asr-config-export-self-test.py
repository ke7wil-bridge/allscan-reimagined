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
    browser_cmd = [sys.executable, str(Path(module.__file__)), "--inspect-upload"]
    browser = subprocess.run(browser_cmd + [str(encrypted)], input=password, capture_output=True)
    assert browser.returncode == 0
    browser_report = json.loads(browser.stdout)
    assert browser_report["encrypted"] and browser_report["bridgeCount"] == 1
    assert "files" not in browser_report and "TEST-SECRET" not in browser.stdout.decode()
    for path, supplied in ((encrypted, b"wrong"), (archive, password), (encrypted, b"x"*1025)):
        browser = subprocess.run(browser_cmd + [str(path)], input=supplied, capture_output=True)
        assert browser.returncode != 0 and not json.loads(browser.stdout)["ok"]
        assert password not in browser.stdout+browser.stderr and b"TEST-SECRET" not in browser.stdout+browser.stderr
    # Check all supported Settings adapters retain the same trust boundary.
    root_dir = Path(module.__file__).resolve().parents[1]
    for settings in sorted(root_dir.glob("compat/allscan-*/asr-settings/settings-controller.php")):
        text = settings.read_text()
        assert "if(!adminUser())" in text and "asrSettingsRequestScheme($_SERVER) === 'https'" in text
        assert text.index("if(!adminUser())") < text.index("$backupInspection = null;")
        assert "is_uploaded_file($upload['tmp_name'])" in text
        assert "hash_equals($saveCsrfToken, $token)" in text
        assert "unset($_POST['backupInspectPassphrase']);" in text
        assert "form=\"asrBackupInspectForm\"" in text
        assert "if($asrAction === 'inspect-encrypted-backup') {\n    // Read-only result is rendered below." in text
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
    favorites = root / "favorites"
    favorites.mkdir()
    (favorites / "favorites.ini").write_bytes(b"; custom order\nlabel[]=Custom\n")
    (favorites / "favorites[2].ini").write_bytes(b"; another list\n")
    (favorites / "favorites-user.json").write_text('{"version":1,"files":{}}')
    (favorites / "favorites-other.ini").write_text("not selected")
    complete = root / "selected.asrb"
    selection = ("favorites.ini", "favorites[2].ini")
    module.export(source, complete, "1.0.0-beta.8.4", password, favorites, selection)
    report, _, data = module._read_backup(complete, password, include_members=True)
    assert report["schema"] == 2 and report["encrypted"]
    assert data["favorites/favorites.ini"] == (favorites / "favorites.ini").read_bytes()
    assert data["favorites/favorites[2].ini"] == (favorites / "favorites[2].ini").read_bytes()
    assert data["favorites/favorites-user.json"] == (favorites / "favorites-user.json").read_bytes()
    assert "favorites/favorites-other.ini" not in data
    recovery = root / "recovered"
    receipt = module.stage_recovery(complete, recovery, password)
    assert receipt["stagedOnly"] and not receipt["installed"]
    assert recovery.stat().st_mode & 0o777 == 0o700
    assert (recovery / "favorites").stat().st_mode & 0o777 == 0o700
    for name, content in data.items():
        assert (recovery / name).read_bytes() == content
        assert (recovery / name).stat().st_mode & 0o777 == 0o600
    assert json.loads((recovery / "recovery-complete.json").read_text()) == receipt
    for dest, supplied in ((recovery, password), (root / "wrong-password", b"incorrect passphrase"), (root / "no-password", None)):
        try:
            module.stage_recovery(complete, dest, supplied)
        except (ValueError, OSError):
            pass
        else:
            raise AssertionError("Unsafe staged recovery accepted")
    assert not (root / "wrong-password").exists()
    assert not (root / "no-password").exists()
    public_parent = root / "public"
    public_parent.mkdir(mode=0o755)
    try:
        module.stage_recovery(complete, public_parent / "recovered", password)
    except ValueError:
        pass
    else:
        raise AssertionError("Nonprivate parent accepted")
    original_write = module.private_write
    def fail_receipt(directory, name, content, *args):
        if name == "recovery-complete.json":
            raise OSError("simulated stage failure")
        return original_write(directory, name, content, *args)
    module.private_write = fail_receipt
    try:
        try:
            module.stage_recovery(complete, root / "incomplete", password)
        except OSError:
            pass
        else:
            raise AssertionError("Injected staging failure ignored")
    finally:
        module.private_write = original_write
    assert not (root / "incomplete").exists()
    assert (source / "config.json").read_bytes() == data["config.json"]
    assert (source / "secrets.json").read_bytes() == data["secrets.json"]
    for names, supplied in ((selection, None), (("../favorites.ini",), password), (("favorites-missing.ini",), password), (("favorites.ini", "favorites.ini"), password)):
        try:
            module.export(source, root / "bad-favorites.asrb", "1.0.0-beta.8.4", supplied, favorites, names)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid Favorites selection accepted")
        assert not (root / "bad-favorites.asrb").exists()
    (favorites / "favorites-link.ini").symlink_to(favorites / "favorites.ini")
    try:
        module.export(source, root / "bad-favorites.asrb", "1.0.0-beta.8.4", password, favorites, ("favorites-link.ini",))
    except ValueError:
        pass
    else:
        raise AssertionError("Favorites symlink accepted")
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
    (source / "config.json").write_text('{"node":"641890","bridges":[{"id":"dmr","node":"1001"},{"id":"ysf","node":"1999","mode":"ysf","cardType":"ysf_net"},{"id":"p25","node":"1999","mode":"p25","cardType":"p25_net"}]}')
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
    # Migration is only a proposal; never rewrite target nodes or runtime paths.
    migration_source = {"node": "641890", "bridges": [
        {"id": "dmr", "mode": "dmr", "node": "1001", "clientPassword": "TEST-SECRET"},
        {"id": "ysf-net", "mode": "ysf", "node": "1999", "cardType": "ysf_net"},
        {"id": "p25-net", "mode": "p25", "node": "1999", "cardType": "p25_net"}]}
    migration_target = {"node": "641893", "bridges": [
        {"id": "dmr", "mode": "dmr", "node": "1002"},
        {"id": "ysf-net", "mode": "ysf", "node": "1999", "cardType": "ysf_net"},
        {"id": "p25-net", "mode": "p25", "node": "1999", "cardType": "p25_net"},
        {"id": "m17", "mode": "m17", "node": "1003"}]}
    (source / "config.json").write_text(json.dumps(migration_source))
    migration_archive = root / "migration.asrb"
    module.export(source, migration_archive, "1.0.0-beta.8.8", password)
    target_file = target / "config.json"
    target_file.write_text(json.dumps(migration_target))
    before = target_file.read_bytes()
    proposal = module.migration_preview(migration_archive, target, "1.0.0-beta.8.8", password)
    assert proposal["sourcePrimaryNode"] == 641890 and proposal["targetPrimaryNode"] == 641893
    assert proposal["migrationSupported"] is False and proposal["previewOnly"]
    assert proposal["bridgeMappings"][0] == {"bridgeId":"dmr","source":{"mode":"dmr","role":"standard","node":1001},
                                               "target":{"mode":"dmr","role":"standard","node":1002},"status":"proposed-mapping"}
    assert any(row["status"] == "target-only-preserve" for row in proposal["bridgeMappings"])
    assert target_file.read_bytes() == before and "TEST-SECRET" not in json.dumps(proposal)
    migration_target["bridges"][0]["mode"] = "nxdn"
    migration_target["bridges"].pop(2)
    target_file.write_text(json.dumps(migration_target))
    proposal = module.migration_preview(migration_archive, target, "different", password)
    assert {"identity-conflict", "missing-target-bridge", "version-mismatch"} <= set(proposal["blockers"])
    migration_target["bridges"][0]["node"] = migration_target["node"]
    target_file.write_text(json.dumps(migration_target))
    try:
        module.migration_preview(migration_archive, target, "1.0.0-beta.8.8", password)
    except ValueError:
        pass
    else:
        raise AssertionError("Conflicting target layout accepted")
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
