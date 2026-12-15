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
from unittest.mock import patch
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
        assert "if(!adminUser())" in text and "$backupRequestIsHttps = asrSettingsRequestScheme($_SERVER) === 'https';" in text
        assert text.index("if(!adminUser())") < text.index("$backupInspection = null;")
        assert "is_uploaded_file($upload['tmp_name'])" in text
        assert "hash_equals($saveCsrfToken, $token)" in text
        assert "unset($_POST['backupInspectPassphrase'], $_POST['backupSecretEnvelope'], $_POST['adminPassword']);" in text
        assert "form=\"asrBackupInspectForm\"" in text
        assert "if(in_array($asrAction, ['inspect-encrypted-backup', 'create-encrypted-backup', 'preview-display-backup', 'restore-display-backup'], true)) {\n    // Dedicated backup operation result is rendered below." in text
        assert 'data-backup-secret="backupCreatePassphrase" type="password"' in text
        assert "hash_equals($password, $confirmation)" in text
        assert "'--export-download'" in text
        assert "asrSettingsBackupDecryptEnvelope" in text
        assert "OPENSSL_PKCS1_OAEP_PADDING" in text
        assert "password_verify($secrets['adminPassword'], (string)$user->hash)" in text
        assert "HTTP backup requests require browser passphrase protection" in text
    downloaded = root / "browser-download.asrb"
    downloaded.write_bytes(module.browser_backup(source, root, "1.0.0-beta.8.4", (), password))
    assert module.inspect_backup(downloaded, password)["encrypted"]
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
    # Real setup planners on a disposable destination, all five digital
    # Standard Bridge modes. The archive contributes identity, not credentials.
    if module.distro_identity() is not None:
        missing_source = root / "missing-source"
        missing_source.mkdir()
        modes = ("dmr","ysf","p25","nxdn","m17")
        (missing_source/"config.json").write_text(json.dumps({"node":"55551","callsign":"N0TEST","bridges":[
            {"id":mode+"_test","node":str(1001+index),"mode":mode,"cardType":"standard",
             "clientPassword":"SYNTHETIC-NOT-TRANSFERRED"} for index,mode in enumerate(modes)]}))
        missing_archive = root / "missing-source.asrb"
        module.export(missing_source,missing_archive,"1.0.0-beta.8.8",password)
        missing_host = root / "missing-host"
        def put_fixture(name,text,mode=0o644):
            file=missing_host/name
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_text(text)
            file.chmod(mode)
            return file
        put_fixture("etc/os-release","ID=debian\n")
        missing_config=put_fixture("etc/allscan-reimagined/config.json",
            json.dumps({"node":"55552","callsign":"N1TEST","bridges":[]}))
        rpt_fixture=put_fixture("etc/asterisk/rpt.conf",
            "[general]\nnode_lookup_method=both\n[nodes]\n55552 = radio@127.0.0.1/55552,NONE\n[node-main](!)\nrxchannel = Local/pseudo\n[55552](node-main)\nrxchannel = Local/pseudo\n")
        put_fixture("etc/asterisk/modules.conf","load = app_rpt.so\n")
        put_fixture("usr/local/sbin/allscan-reimagined-m17-bridge-control","#!/bin/sh\nexit 0\n",0o755)
        put_fixture("usr/local/sbin/allscan-reimagined-m17-usrp-connector","#!/bin/sh\nexit 0\n",0o755)
        put_fixture("etc/systemd/system/allscan-reimagined-m17-bridge@.service",
            "[Service]\nExecStart=/usr/local/sbin/allscan-reimagined-m17-usrp-connector\n")
        put_fixture("usr/lib/asterisk/modules/chan_usrp.so","fixture\n")
        initial={str(p.relative_to(missing_host)):p.read_bytes() for p in missing_host.rglob("*") if p.is_file()}
        for index,mode in enumerate(modes):
            inputs={"node":1101+index,"host":"127.0.0.1","port":41400}
            if mode=="m17":
                inputs.update(reflector="M17-TST",module="A",port=17000)
            else:
                inputs.update(digitalId=1234567,destination=15846)
            preview=module.missing_standard_plan(missing_archive,password,"1.0.0-beta.8.8",mode+"_test",inputs,root=missing_host)
            assert preview["previewOnly"] and not preview["installed"]
            assert preview["targetBridgeNode"]==1101+index and preview["targetMainNode"]==55552
            assert "SYNTHETIC" not in json.dumps(preview) and "settings" not in preview
            assert initial=={str(p.relative_to(missing_host)):p.read_bytes() for p in missing_host.rglob("*") if p.is_file()}
        inputs={"node":1101,"host":"127.0.0.1","port":62031,"digitalId":1234567,"destination":12345}
        def rejected(values):
            try:
                module.missing_standard_plan(missing_archive,password,"1.0.0-beta.8.8","dmr_test",values,root=missing_host)
            except ValueError:
                return
            raise AssertionError("Unsafe missing bridge proposal accepted")
        rejected(dict(inputs,tgifPassword="SYNTHETIC-SECRET"))
        rejected(dict(inputs,node=1999))
        rejected(dict(inputs,node=True))
        rpt_fixture.write_text(rpt_fixture.read_text()+"\n[1101]\n")
        rejected(inputs)
        rpt_fixture.write_bytes(initial["etc/asterisk/rpt.conf"])
        missing_config.write_text(json.dumps({"node":"55552","callsign":"N1TEST","bridges":[
            {"id":"dmr_test","mode":"dmr","node":"1101"}]}))
        rejected(inputs)
        missing_config.write_bytes(initial["etc/allscan-reimagined/config.json"])
        tomb=put_fixture("var/lib/allscan-reimagined/bridge-tombstones/dmr_test.json","{}")
        rejected(inputs)
        tomb.unlink()
        orphan=put_fixture("var/lib/allscan-reimagined/bridge-setup/installations/dmr_test.json","{}")
        rejected(inputs)
        orphan.unlink()
        secret=put_fixture("etc/allscan-reimagined/bridge-mqtt-secrets.json",
                           '{"bridges":{"dmr_test":{"password":"SYNTHETIC-ORPHAN"}}}',0o600)
        rejected(inputs)
        secret.unlink()

        # Integration: execute each real installer into a fresh fixture host.
        # All binaries/templates and credentials below are synthetic, never
        # executed. Source verification is intentionally stubbed in these
        # fixtures, as in the existing DMR offline installer self-test.
        import shutil
        dmr_installer=module.load_local_helper("_asr_recovery_fixture_dmr","asr-bridge-setup-dmr-install.py")
        digital_installer=module.load_local_helper("_asr_recovery_fixture_digital","asr-bridge-setup-digital-install.py")
        m17_installer=module.load_local_helper("_asr_recovery_fixture_m17","asr-bridge-setup-m17.py")
        dmr_installer.sources.verify=lambda *_args,**_kwargs:{"ok":True}
        digital_installer.sources.verify=lambda *_args,**_kwargs:{"ok":True}
        stage=root/"synthetic-runtime-stage"
        stage.mkdir()
        for name in ("Analog_Bridge","MMDVM_Bridge","RemoteCommand","md380-emu","qemu-arm-static",
                     "YSFGateway","P25Gateway","NXDNGateway","dvsm.macro","dvswitch.sh"):
            (stage/name).write_bytes(b"fixture only; never executable runtime")
        def sections(names):
            return "".join("["+name+"]\n" for name in names)
        for name in ("YSFGateway","P25Gateway","NXDNGateway"):
            (stage/(name+".ini")).write_text(sections(("General","Log","Remote Commands","Voice","MQTT","Network","YSF Network","FCS Network")))
        (stage/"MMDVM_Bridge.ini.template").write_text(sections(
            ("General","DMR Id Lookup","Log","D-Star","DMR","System Fusion","P25","NXDN",
             "D-Star Network","DMR Network","System Fusion Network","P25 Network","NXDN Network")))
        (stage/"DVSwitch.ini.template").write_text(sections(("P25","NXDN","YSF")))
        for index,mode in enumerate(modes):
            destination=root/("install-fixture-"+mode)
            shutil.copytree(missing_host,destination)
            values={"node":1101+index,"host":"127.0.0.1","port":41400}
            if mode=="m17":
                values.update(reflector="M17-TST",module="A",port=17000)
            else:
                values.update(digitalId=1234567,destination=15846)
            def state():
                return {str(p.relative_to(destination)):p.read_bytes() for p in destination.rglob("*")
                        if p.is_file() and "/backups/" not in str(p)}
            original=state()
            plan=module.missing_standard_plan(missing_archive,password,"1.0.0-beta.8.8",mode+"_test",values,root=destination)
            def install_fn(host,settings,digest,fail=None):
                if mode=="dmr":
                    return dmr_installer.install(host,settings,stage,"synthetic-fresh-key",expected_digest=digest,fail_after=fail)
                if mode=="m17":
                    return m17_installer.install(host,settings,expected_digest=digest,fail_after=fail)
                return digital_installer.install(host,settings,stage,
                    {"username":"fixture","password":"synthetic-fresh-mqtt","passwordHash":"$7$101$fixture"},
                    expected_digest=digest,fail_after=fail)
            def invoke(digest,installer):
                return module.execute_missing_standard_fixture(missing_archive,password,"1.0.0-beta.8.8",
                    mode+"_test",values,digest,destination,installer)
            try:
                invoke("0"*64,lambda *_: (_ for _ in ()).throw(AssertionError("Stale confirmation invoked installer")))
            except ValueError:
                pass
            else:
                raise AssertionError("Stale fixture install accepted")
            assert state()==original
            try:
                invoke(plan["confirmation"],lambda host,settings,digest:install_fn(host,settings,digest,2))
            except (dmr_installer.InstallError,digital_installer.InstallError,m17_installer.InstallError):
                pass
            else:
                raise AssertionError("Injected installer failure accepted")
            assert state()==original,(mode,"fixture rollback changed existing files")
            result=invoke(plan["confirmation"],install_fn)
            assert result["fixtureInstalled"] and not result["installed"] and not result["audioAcceptanceVerified"]
            assert "synthetic-fresh" not in json.dumps(result)
            final_config=json.loads((destination/"etc/allscan-reimagined/config.json").read_bytes())
            assert final_config["node"]=="55552" and final_config["callsign"]=="N1TEST"
            assert final_config["bridges"][0]["id"]==mode+"_test"
            assert final_config["bridges"][0]["node"]==str(1101+index)
            assert "SYNTHETIC-NOT-TRANSFERRED" not in json.dumps(final_config)
    # Read-only runtime audit: use the real ownership validator with a
    # disposable manifest and a synthetic Asterisk/systemd command runner.
    import copy
    lifecycle = module.load_lifecycle()
    host = root / "native-fixture"
    host.mkdir()
    bridge_id = "p25_net"
    creation_id = "a" * 32
    cfg = {"node":"55551", "bridges":[{"id":bridge_id, "mode":"p25",
                                      "cardType":"p25_net","node":"1999"}]}
    paths = lifecycle.RootMap(host)
    rpt = paths.path(lifecycle.RPT_PATH)
    rpt.parent.mkdir(parents=True)
    block = f"; BEGIN ASR BRIDGE {bridge_id} {creation_id}\n[1999]\ntest=yes\n; END ASR BRIDGE {bridge_id} {creation_id}\n"
    rpt.write_text("[55551]\nkeep=yes\n"+block+"[88888]\nkeep=yes\n")
    directory = paths.path(Path("/opt/allscan-reimagined-bridges") / bridge_id)
    directory.mkdir(parents=True)
    marker = directory / ".asr-bridge-owner.json"
    marker.write_text(json.dumps(lifecycle.ownership_payload(bridge_id,creation_id)))
    owned = directory / "fixture.ini"
    owned.write_text("SYNTHETIC-RUNTIME-SECRET")
    name = "p25gateway-p25_net.service"
    unit = paths.path(Path("/etc/systemd/system") / name)
    unit.parent.mkdir(parents=True)
    unit_marker = f"# ASR-BRIDGE-OWNER: {bridge_id} {creation_id}"
    unit.write_text(unit_marker+"\n")
    manifest = {"schema":1,"ownership":"asr","createdBy":lifecycle.CREATED_BY,
                "creationId":creation_id,"createdAt":1,"bridgeId":bridge_id,
                "mode":"p25","role":"net","mainNode":"55551","bridgeNode":"1999",
                "asteriskBlocks":[{"path":str(lifecycle.RPT_PATH),"marker":bridge_id,"creationId":creation_id,
                    "sha256":hashlib.sha256(block.encode()).hexdigest()}],
                "units":[{"name":name,"unitFile":"/etc/systemd/system/"+name,
                    "sha256":hashlib.sha256(unit.read_bytes()).hexdigest(),"ownerMarker":unit_marker}],
                "ownedPaths":[{"path":"/opt/allscan-reimagined-bridges/"+bridge_id,"kind":"directory",
                    "marker":"/opt/allscan-reimagined-bridges/"+bridge_id+"/.asr-bridge-owner.json"},
                    {"path":"/opt/allscan-reimagined-bridges/"+bridge_id+"/fixture.ini",
                     "kind":"file","sha256":hashlib.sha256(owned.read_bytes()).hexdigest()}],
                "runtimePaths":[],"credentialEntries":[],"firewallFiles":[],"listeners":[],"topics":[]}
    manifest_root = paths.path(lifecycle.MANIFEST_ROOT)
    manifest_root.mkdir(parents=True)
    manifest_file = manifest_root / (bridge_id+".json")
    manifest_file.write_text(json.dumps(manifest))
    table = "Node\n--------\n55551\n1999\n88888\n"
    active = "inactive"
    calls = []
    def runtime_runner(command):
        calls.append(command)
        if command == ["/usr/sbin/asterisk","-rx","rpt localnodes"]:
            output = table
        elif command[:2] == ["/usr/bin/systemctl","show"] and command[2] in ("asterisk.service",name):
            state = "active" if command[2]=="asterisk.service" else active
            output = "LoadState=loaded\nActiveState="+state+"\nFragmentPath=/etc/systemd/system/"+command[2]+"\n"
        else:
            raise AssertionError("Unexpected runtime audit command")
        return subprocess.CompletedProcess(command,0,output,"")
    before_audit = {str(p.relative_to(host)):p.read_bytes() for p in host.rglob("*") if p.is_file()}
    audit = module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)
    assert audit["ownershipAndServiceEvidenceVerified"] and audit["targetNodesLoaded"]
    assert audit["bridges"][0]["verified"] and "SYNTHETIC" not in json.dumps(audit)
    assert before_audit == {str(p.relative_to(host)):p.read_bytes() for p in host.rglob("*") if p.is_file()}
    active = "failed"
    audit = module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)
    assert "owned-service-not-ready" in audit["bridges"][0]["blockers"]
    active = "inactive"
    table = "Node\n--------\n55551\n88888\n"
    assert not module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)["targetNodesLoaded"]
    table = "Node\n--------\n55551\n1999\n1999\n"
    assert "asterisk-local-nodes-unverified" in module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)["blockers"]
    table = "Node\n--------\n55551\n1999\n88888\n"
    owned.write_text("tampered")
    assert "owned-resource-verification-failed" in module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)["bridges"][0]["blockers"]
    owned.write_bytes(before_audit[str(owned.relative_to(host))])
    changed = copy.deepcopy(manifest)
    changed["bridgeNode"] = "1998"
    manifest_file.write_text(json.dumps(changed))
    assert "ownership-identity-mismatch" in module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)["bridges"][0]["blockers"]
    manifest_file.write_text(json.dumps(manifest))
    queue = paths.path(lifecycle.PENDING_ROOT)
    queue.mkdir(parents=True)
    (queue/"pending.json").write_text("{}")
    assert "pending-bridge-lifecycle-operation" in module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)["blockers"]
    (queue/"pending.json").unlink()
    manifest_file.unlink()
    assert "ownership-not-proven" in module.native_runtime_audit(cfg,lifecycle=lifecycle,root=host,runner=runtime_runner)["bridges"][0]["blockers"]
    # Special protocol ownership must use its native verifier, not synthesize
    # a generic manifest or waive a missing local node.
    special = {"node":"55551","bridges":[
        {"id":"beacon","mode":"beacon","node":"1006","cardType":"standard"},
        {"id":"zello","mode":"zello","node":"1010","cardType":"standard"}]}
    table = "Node\n--------\n55551\n1006\n1010\n"
    with patch.object(module, "native_special_runtime_audit", return_value=set()) as verifier:
        assert module.native_runtime_audit(special,lifecycle=lifecycle,root=host,runner=runtime_runner)["ownershipAndServiceEvidenceVerified"]
        assert verifier.call_count == 2
    with patch.object(module, "native_special_runtime_audit", return_value={"ownership-not-proven"}):
        assert not module.native_runtime_audit(special,lifecycle=lifecycle,root=host,runner=runtime_runner)["ownershipAndServiceEvidenceVerified"]
    table = "Node\n--------\n55551\n1006\n"
    with patch.object(module, "native_special_runtime_audit", return_value=set()):
        assert not module.native_runtime_audit(special,lifecycle=lifecycle,root=host,runner=runtime_runner)["ownershipAndServiceEvidenceVerified"]
    assert module.inspect_backup(migration_archive,password)["distributionMatches"] in (True,None)
    try:
        module.strict_object(b'{"bad":1e999}')
    except ValueError:
        pass
    else:
        raise AssertionError("Nonfinite exponent accepted")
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
    browser_plan = module.browser_display_plan(encrypted_display, target, "1.0.0-beta.8.8", password)
    assert browser_plan["confirmation"] == plan["confirmation"]
    assert browser_plan["expectedConfigSha256"] == hashlib.sha256(before).hexdigest()
    assert browser_plan["preferences"] == {"headerTitle":"Saved dashboard","lowPowerMode":True,"maintainFriendlyNames":True}
    # Test the actual PHP scoped writer for each compatibility adapter, with
    # a disposable file and the real Python-produced plan. No host data.
    php_fixture = r'''
define("ASR_SETTINGS_FUNCTIONS_ONLY", true);
require $argv[1];
$plan = json_decode(file_get_contents($argv[2]), true);
$path = $argv[3];
$before = file_get_contents($path);
$error = "";
function verify($value) { if(!$value) throw new RuntimeException("Scoped restore fixture failed"); }
verify(!asrSettingsApplyBackupDisplay($plan, str_repeat("0",64), $error, $path));
verify(file_get_contents($path) === $before);
$invalid = $plan;
$invalid["preferences"]["requireLogin"] = false;
verify(!asrSettingsApplyBackupDisplay($invalid, $plan["confirmation"], $error, $path));
verify(file_get_contents($path) === $before);
file_put_contents($path, $before . " ");
verify(!asrSettingsApplyBackupDisplay($plan, $plan["confirmation"], $error, $path));
file_put_contents($path, $before);
verify(asrSettingsApplyBackupDisplay($plan, $plan["confirmation"], $error, $path));
$next = json_decode(file_get_contents($path), true);
$old = json_decode($before, true);
verify($next["headerTitle"] === "Saved dashboard");
verify($next["lowPowerMode"] === true && $next["maintainFriendlyNames"] === true);
verify($next["bridges"] === $old["bridges"] && $next["requireLogin"] === $old["requireLogin"]);
$copies = glob(dirname($path)."/config-before-display-restore-*.json");
verify(count($copies) === 1 && file_get_contents($copies[0]) === $before);
verify((fileperms($copies[0]) & 0777) === 0600);
echo "PASS";
'''
    for settings in sorted(root_dir.glob("compat/allscan-*/asr-settings/settings-controller.php")):
        fixture = root / ("php-" + settings.parents[1].name)
        fixture.mkdir(mode=0o700)
        fixture_config = fixture / "config.json"
        fixture_config.write_bytes(before)
        fixture_config.chmod(0o640)
        fixture_plan = fixture / "plan.json"
        fixture_plan.write_text(json.dumps(browser_plan))
        result = subprocess.check_output(["php", "-r", php_fixture, str(settings), str(fixture_plan), str(fixture_config)])
        assert result == b"PASS", result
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
    # The real Net DMR installer and Settings write an explicit disabled
    # fixed watchdog for Net/Beacon. Backups of those cards must be portable.
    import copy
    watchdog_source = {"node":"55551","callsign":"N0TEST","requireLogin":False,
        "bridges":[
            {"id":"dmr_tgif_net","mode":"dmr","cardType":"dmr_net","node":"1999",
             "title":"Saved Net","fixedBridgeRecovery":False},
            {"id":"beacon","mode":"beacon","cardType":"standard","node":"1006",
             "title":"Saved Beacon","fixedBridgeRecovery":False},
            {"id":"dmr","mode":"dmr","cardType":"standard","node":"1001",
             "fixedBridgeRecovery":True}]}
    for migrate in (False, True):
        dest = copy.deepcopy(watchdog_source)
        dest["requireLogin"] = True
        dest["bridges"][0]["title"] = "Local Net"
        dest["bridges"][1]["title"] = "Local Beacon"
        dest["bridges"][2]["fixedBridgeRecovery"] = False
        if migrate:
            dest.update(node="55552",callsign="N1TEST")
            dest["bridges"][2]["node"] = "1002"
            extra = {"id":"local-only","mode":"ysf","node":"1008",
                     "cardType":"standard","title":"Keep","manualDisconnect":True}
            dest["bridges"].append(extra)
        original = copy.deepcopy(dest)
        merged = module.merge_portable(watchdog_source,dest,migrate)
        assert merged["requireLogin"] is True
        assert merged["bridges"][0]["title"] == "Saved Net"
        assert merged["bridges"][1]["title"] == "Saved Beacon"
        assert all(b["fixedBridgeRecovery"] is False for b in merged["bridges"][:2])
        assert merged["bridges"][2]["fixedBridgeRecovery"] is True
        assert merged["node"] == dest["node"] and merged["callsign"] == dest["callsign"]
        assert merged["bridges"][2]["node"] == dest["bridges"][2]["node"]
        assert dest == original
        if migrate:
            assert merged["bridges"][-1] == extra
        for index in (0,1):
            for invalid in (True, 0, "false"):
                bad = copy.deepcopy(watchdog_source)
                bad["bridges"][index]["fixedBridgeRecovery"] = invalid
                try:
                    module.merge_portable(bad,dest,migrate)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Unsupported watchdog value accepted")
    print("Net/Beacon disabled watchdog restore/migration and target-only preservation: PASS")
    # Full prepared-tree transaction, including interruption and recovery.
    source_config = {"node":"55551","callsign":"N0TEST","headerTitle":"Saved",
                     "requireLogin":False,"lowPowerMode":True,"maintainFriendlyNames":True,
                     "announceStartupBridgeSummary":True,"announceNoConnectedBridges":True,
                     "bridges":[{"id":"dmr","mode":"dmr","node":"1001","title":"Saved bridge",
                                 "fixedBridgeRecovery":False,
                                 "clientSource":"http_api","clientUrl":"https://example.invalid/api",
                                 "clientUsername":"fixture"}]}
    target_config = json.loads(json.dumps(source_config))
    target_config.update(headerTitle="Current", requireLogin=True, lowPowerMode=False)
    target_config["bridges"][0]["title"] = "Current bridge"
    target_config["bridges"][0].update(fixedBridgeRecovery=True, manualDisconnect=True)
    for where, config, secret in ((source, source_config, "SYNTHETIC-SAVED"),
                                  (target, target_config, "SYNTHETIC-LOCAL")):
        (where / "config.json").write_bytes(module.json_bytes(config))
        (where / "secrets.json").write_bytes(module.json_bytes({"bridgeClientPasswords":{"dmr":secret},
                                                                "qrz":{"username":"fixture","password":secret}}))
    source_favs = root / "source-favs"
    target_favs = root / "target-favs"
    source_favs.mkdir()
    target_favs.mkdir()
    (source_favs / "favorites.ini").write_text("saved fixture favorites")
    (target_favs / "favorites.ini").write_text("local fixture favorites")
    (target_favs / "favorites-other.ini").write_text("preserve unrelated")
    (source_favs / "favorites-user.json").write_text('{"version":1,"files":{"favorites.ini":{"order":["55551"]}}}')
    (target_favs / "favorites-user.json").write_text('{"version":1,"files":{"favorites.ini":{"order":["55552"]},"favorites-other.ini":{"order":["55553"]}}}')
    from_archive = root / "prepared-source.asrb"
    to_archive = root / "prepared-target.asrb"
    version = "1.0.0-beta.8.8"
    module.export(source, from_archive, version, password, source_favs, ("favorites.ini",))
    module.export(target, to_archive, version, password, target_favs, ("favorites.ini","favorites-other.ini"))
    prepared = root / "prepared"
    module.stage_recovery(to_archive, prepared, password)
    def tree_state():
        return {str(p.relative_to(prepared)):p.read_bytes() for p in prepared.rglob("*") if p.is_file()}
    before = tree_state()
    plan = module.prepared_recovery(from_archive, prepared, version, password, include_credentials=True)
    assert plan["previewOnly"] and not plan["installed"]
    assert set(plan["changedFiles"]) == {"config.json","secrets.json","favorites/favorites.ini","favorites/favorites-user.json"}
    assert "SYNTHETIC" not in json.dumps(plan) and tree_state() == before
    try:
        module.prepared_recovery(from_archive, prepared, version, password, include_credentials=True, confirmation="0"*64)
    except ValueError:
        pass
    else:
        raise AssertionError("Stale prepared confirmation accepted")
    assert tree_state() == before
    real_replace = module.prepared_replace
    attempts = [0]
    def fail_second(*args, **kwargs):
        attempts[0] += 1
        if attempts[0] == 2:
            raise OSError("injected transaction failure")
        return real_replace(*args, **kwargs)
    module.prepared_replace = fail_second
    try:
        try:
            module.prepared_recovery(from_archive, prepared, version, password, include_credentials=True, confirmation=plan["confirmation"])
        except OSError:
            pass
        else:
            raise AssertionError("Injected transaction failure ignored")
    finally:
        module.prepared_replace = real_replace
    assert tree_state() == before and not (prepared / module.PREPARED_JOURNAL).exists()
    # Emulate a process interruption after the first committed file replacement.
    fd = module.prepared_open(prepared)
    favfd = module.prepared_favorites(fd)
    try:
        _, originals, changes, records = module.prepared_plan(from_archive, fd, favfd, version, password, False, True)
        journal = module.write_prepared_journal(fd, originals, records)
        try:
            name = next(iter(changes))
            module.prepared_replace(name, changes[name], fd, favfd)
        finally:
            os.close(journal)
    finally:
        os.close(favfd)
        os.close(fd)
    try:
        module.prepared_recovery(from_archive, prepared, version, password, include_credentials=True)
    except ValueError:
        pass
    else:
        raise AssertionError("Pending transaction allowed a new restore")
    assert module.prepared_recovery(None, prepared, None, None, recover=True)["recovery"] == "rolled-back"
    assert tree_state() == before
    applied = module.prepared_recovery(from_archive, prepared, version, password, include_credentials=True, confirmation=plan["confirmation"])
    assert applied["applied"] and not applied["installed"] and not applied["cleanupPending"]
    restored = json.loads((prepared / "config.json").read_bytes())
    assert restored["headerTitle"] == "Saved" and restored["requireLogin"] is True
    assert restored["bridges"][0]["title"] == "Saved bridge"
    assert restored["announceStartupBridgeSummary"] is True
    assert restored["announceNoConnectedBridges"] is True
    assert restored["bridges"][0]["fixedBridgeRecovery"] is False
    assert "manualDisconnect" not in restored["bridges"][0]
    assert json.loads((prepared / "secrets.json").read_bytes())["qrz"]["password"] == "SYNTHETIC-SAVED"
    assert (prepared / "favorites/favorites.ini").read_text() == "saved fixture favorites"
    assert (prepared / "favorites/favorites-other.ini").read_text() == "preserve unrelated"
    assert "favorites-other.ini" in json.loads((prepared / "favorites/favorites-user.json").read_bytes())["files"]
    assert not module.prepared_recovery(from_archive, prepared, version, password, include_credentials=True)["changedFiles"]
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in prepared.rglob("*") if p.is_file())
    # Reuse real operation-lock names; synthetic lock paths only.
    from types import SimpleNamespace
    locks = root / "native-locks"
    locks.mkdir(mode=0o700)
    guard_module = module.load_recovery_guard()
    guard = SimpleNamespace(WRITER_LOCKS=guard_module.WRITER_LOCKS,
                            RECOVERY_LOCK=locks / "recovery.lock",
                            MIGRATION_QUIESCE_STATE=locks / "quiesced.json")
    guard.RECOVERY_LOCK.touch(mode=0o600)
    with module.native_recovery_guard(target,lock_path=locks,guard=guard,expected_uid=os.getuid()):
        assert all((locks/name).is_file() for name in guard.WRITER_LOCKS)
        try:
            with module.native_recovery_guard(target,write=True,lock_path=locks,guard=guard,expected_uid=os.getuid()):
                raise AssertionError("Native recovery ignored concurrent writer lock")
        except BlockingIOError:
            pass
    guard.MIGRATION_QUIESCE_STATE.touch()
    try:
        with module.native_recovery_guard(target,lock_path=locks,guard=guard,expected_uid=os.getuid()):
            raise AssertionError("Pending migration ignored")
    except ValueError:
        pass
    guard.MIGRATION_QUIESCE_STATE.unlink()
    for write in (False,True):
        try:
            with module.native_recovery_guard(target,write=write,lock_path=locks,guard=guard,
                    expected_uid=os.getuid(),journal_check=lambda:True):
                raise AssertionError("Pending native installation ignored")
        except ValueError as error:
            assert "administrator recovery required" in str(error)
        with module.native_recovery_guard(target,write=write,lock_path=locks,guard=guard,
                expected_uid=os.getuid(),journal_check=lambda:False):
            pass
    lock_file=locks/guard.WRITER_LOCKS[-1]
    lock_file.unlink()
    lock_file.symlink_to(guard.RECOVERY_LOCK)
    try:
        with module.native_recovery_guard(target,lock_path=locks,guard=guard,expected_uid=os.getuid()):
            raise AssertionError("Symlink lock accepted")
    except OSError:
        pass
    # Native portable writer uses a disposable live-style directory and a
    # synthetic readiness probe. The actual native host is never modified.
    native = root / "native-config"
    native.mkdir(mode=0o700)
    native_cfg = native / "config.json"
    native_cfg.write_bytes(module.json_bytes(target_config))
    native_cfg.chmod(0o664)
    native_secret = native / "secrets.json"
    native_secret.write_text('{"qrz":{"password":"FIXTURE-LOCAL"}}')
    safety = root / "native-safety"
    safety.mkdir(mode=0o700)
    original = native_cfg.read_bytes()
    secret_original = native_secret.read_bytes()
    fd = os.open(native,os.O_RDONLY|os.O_DIRECTORY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        ready = {"ownershipAndServiceEvidenceVerified":True,"blockers":[],"bridges":[]}
        probe = lambda _:dict(ready)
        if module.distro_identity() is not None:
            preview = module.native_portable_transaction(from_archive,fd,version,password,False,probe)
            assert preview["eligible"] and preview["previewOnly"] and "secrets.json" in preview["omittedMembers"]
            assert native_cfg.read_bytes()==original and not list(safety.iterdir())
            for digest in ("0"*64,):
                try:
                    module.native_portable_transaction(from_archive,fd,version,password,False,probe,digest,safety)
                except ValueError:
                    pass
                else:
                    raise AssertionError("Stale native restore accepted")
            ready["ownershipAndServiceEvidenceVerified"]=False
            blocked = module.native_portable_transaction(from_archive,fd,version,password,False,probe)
            assert not blocked["eligible"]
            try:
                module.native_portable_transaction(from_archive,fd,version,password,False,probe,blocked["confirmation"],safety)
            except ValueError:
                pass
            else:
                raise AssertionError("Unqualified native restore accepted")
            ready["ownershipAndServiceEvidenceVerified"]=True
            assert not list(safety.iterdir())
            old_replace=module.os.replace
            def failed_replace(*args,**kwargs):
                raise OSError("fixture replacement failure")
            module.os.replace=failed_replace
            try:
                try:
                    module.native_portable_transaction(from_archive,fd,version,password,False,probe,preview["confirmation"],safety)
                except OSError:
                    pass
                else:
                    raise AssertionError("Native replacement failure ignored")
            finally:
                module.os.replace=old_replace
            assert native_cfg.read_bytes()==original and native_secret.read_bytes()==secret_original
            assert not list(native.glob(".asr-native-portable-*"))
            assert len(list(safety.iterdir()))==1
            result=module.native_portable_transaction(from_archive,fd,version,password,False,probe,preview["confirmation"],safety)
            assert result["applied"] and not result["serviceRestartRequired"]
            assert json.loads(native_cfg.read_bytes())["headerTitle"]=="Saved"
            assert json.loads(native_cfg.read_bytes())["requireLogin"] is True
            assert native_cfg.stat().st_mode&0o777==0o664 and native_secret.read_bytes()==secret_original
            safety_file=Path(result["safetyBackup"])
            report,_,backup_members=module._read_backup(safety_file,password,True)
            assert report["encrypted"] and backup_members=={"config.json":original}
            assert safety_file.stat().st_mode&0o777==0o600
            assert "FIXTURE-LOCAL" not in json.dumps(result)
            # Migrate preferences without replacing the target's identity,
            # assigned node, endpoints, access policy, or local credentials.
            migrated_target=json.loads(original)
            migrated_target.update(node="55552",callsign="N1TEST",headerTitle="Target heading")
            migrated_target["bridges"][0].update(node="1002",clientUrl="https://example.invalid/target")
            native_cfg.write_bytes(module.json_bytes(migrated_target))
            preview=module.native_portable_transaction(from_archive,fd,version,password,True,probe)
            result=module.native_portable_transaction(from_archive,fd,version,password,True,probe,preview["confirmation"],safety)
            assert result["applied"] and not result["audioAcceptanceVerified"]
            current=json.loads(native_cfg.read_bytes())
            assert current["node"]=="55552" and current["callsign"]=="N1TEST" and current["headerTitle"]=="Target heading"
            assert current["bridges"][0]["node"]=="1002" and current["bridges"][0]["clientUrl"]=="https://example.invalid/target"
            assert current["bridges"][0]["title"]=="Saved bridge" and native_secret.read_bytes()==secret_original
            assert current["bridges"][0]["fixedBridgeRecovery"] is False
            assert "manualDisconnect" not in current["bridges"][0]
    finally:
        os.close(fd)
    # Migrate onto a separately staged target with different node assignments.
    target_config.update(node="55552", callsign="N1TEST", headerTitle="Target identity")
    target_config["bridges"][0]["node"] = "1002"
    target_config["bridges"][0]["clientUrl"] = "https://example.invalid/other"
    (target / "config.json").write_bytes(module.json_bytes(target_config))
    migration_target_archive = root / "migration-target.asrb"
    module.export(target, migration_target_archive, version, password, target_favs, ("favorites.ini","favorites-other.ini"))
    migration_tree = root / "prepared-migration"
    module.stage_recovery(migration_target_archive, migration_tree, password)
    try:
        module.prepared_recovery(from_archive, migration_tree, version, password, migrate=True, include_credentials=True)
    except ValueError:
        pass
    else:
        raise AssertionError("Credential endpoint mismatch accepted")
    plan = module.prepared_recovery(from_archive, migration_tree, version, password, migrate=True)
    assert plan["sourceNode"] == 55551 and plan["targetNode"] == 55552
    result = module.prepared_recovery(from_archive, migration_tree, version, password, migrate=True, confirmation=plan["confirmation"])
    assert result["applied"] and not result["installed"]
    moved = json.loads((migration_tree / "config.json").read_bytes())
    assert moved["node"] == "55552" and moved["callsign"] == "N1TEST" and moved["headerTitle"] == "Target identity"
    assert moved["bridges"][0]["node"] == "1002" and moved["bridges"][0]["clientUrl"] == "https://example.invalid/other"
    assert moved["bridges"][0]["title"] == "Saved bridge"
    assert moved["bridges"][0]["fixedBridgeRecovery"] is False
    assert "manualDisconnect" not in moved["bridges"][0]
    assert json.loads((migration_tree / "secrets.json").read_bytes())["qrz"]["password"] == "SYNTHETIC-LOCAL"
    # An edited prepared tree is no longer eligible without a fresh receipt.
    (migration_tree / "config.json").write_bytes(module.json_bytes(dict(moved,headerTitle="edited")))
    try:
        module.prepared_recovery(from_archive, migration_tree, version, password, migrate=True)
    except ValueError:
        pass
    else:
        raise AssertionError("Receipt mismatch accepted")
    # Live runtime orchestration is exercised against a disposable native-style
    # tree and a supported-helper fixture. No host service is touched.
    runtime_target = root / "runtime-target"
    runtime_target.mkdir(mode=0o700)
    runtime_config = {"node":"55551","callsign":"N0TEST","bridges":[]}
    (runtime_target / "config.json").write_bytes(module.json_bytes(runtime_config))
    setup = root / "runtime-setup.json"
    setup_payload = {"schema":1,"operation":{"kind":"standard","bridgeId":"dmr","payload":{
        "bridgeId":"dmr","callsign":"N0TEST","digitalId":1234567,"destination":9999,
        "host":"fixture.invalid","port":62031,"bridgeNode":1001,
        "tgifPassword":"SYNTHETIC-AUTHORIZED-KEY"}}}
    setup.write_bytes(module.json_bytes(setup_payload)); setup.chmod(0o600)
    helper = root / "setup-helper-fixture.py"
    helper.write_text("""#!/usr/bin/python3
import hashlib,json,sys
from pathlib import Path
target=Path(%r)
payload=json.load(sys.stdin.buffer)
digest=hashlib.sha256(b\"fixture-plan\").hexdigest()
if sys.argv[1].endswith(\"-plan\"):
 print(json.dumps({\"digest\":digest,\"bridgeNode\":1001}))
else:
 assert payload[\"planDigest\"]==digest
 config=json.loads(target.read_text())
 config[\"bridges\"].append({\"id\":\"dmr\",\"mode\":\"dmr\",\"node\":\"1001\",\"cardType\":\"standard\"})
 target.write_text(json.dumps(config)+\"\\n\")
 print(json.dumps({\"ok\":True,\"backup\":\"/fixture/private-backup\",\"bridgeNode\":1001,\"provisioningVerified\":True}))
""" % str(runtime_target / "config.json")); helper.chmod(0o700)
    preview = module.native_runtime_recovery(from_archive,password,setup,helper=helper,
        expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
    assert preview["credentialsSupplied"] and preview["runtimeKind"] == "dmr"
    assert "SYNTHETIC" not in json.dumps(preview)
    try:
        module.native_runtime_recovery(from_archive,password,setup,"0"*64,helper=helper,
            expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
    except ValueError:
        pass
    else:
        raise AssertionError("Stale live runtime recovery confirmation accepted")
    installed = module.native_runtime_recovery(from_archive,password,setup,preview["confirmation"],helper=helper,
        expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
    assert installed["installed"] and installed["provisioningVerified"] and not installed["qualificationRequired"]
    assert json.loads((runtime_target / "config.json").read_text())["bridges"][0]["id"] == "dmr"
    assert module.runtime_install_evidence("m17", {"qualificationRequired":True}) == (False,True)
    assert module.runtime_install_evidence("dmr", {"provisioningVerified":True}) == (True,False)
    assert module.runtime_install_evidence("dmr", {}) == (False,False)
    assert module.runtime_install_evidence("net-bridge", {"installed":True,"activeMode":"ysf",
        "activationVerified":True,"results":{"ysf":{"ok":True,"backup":"/fixture/backup","provisioningVerified":True}}}) == (True,False)
    assert module.runtime_install_evidence("net-bridge", {"installed":True,"activeMode":"ysf",
        "results":{"ysf":{"ok":True,"backup":"/fixture/backup","provisioningVerified":True}}}) == (False,False)
    assert module.runtime_install_evidence("net-bridge", {"installed":True,"activeMode":"m17",
        "inactiveProvisioningVerified":True,"results":{"m17":{"ok":True,"backup":"/fixture/backup","qualificationRequired":True}}}) == (False,True)
    for credentials, count in (({},0), ({"tgifPassword":"fixture"},1),
                               ({"tgifStaticToken":"fixture"},1),
                               ({"tgifPassword":"fixture","tgifStaticToken":"fixture"},2)):
        required, supplied = module.runtime_credentials("net-bridge", {"modes":{"dmr":credentials}}, {})
        assert len(required) == 2 and len(supplied) == count
    assert module.runtime_credentials("dmr", {"tgifStaticToken":"fixture"}, {})[1] == []
    inactive = {"installed":True,"activeMode":"p25","preservedActiveMode":True,
                "inactiveProvisioningVerified":True,"results":{"dmr":{"ok":True,"backup":"/fixture/backup"}}}
    assert module.runtime_install_evidence("net-bridge", inactive) == (True,False)
    assert module.runtime_install_evidence("net-bridge", dict(inactive,inactiveProvisioningVerified=False)) == (False,False)
    assert module.runtime_install_evidence("net-bridge", dict(inactive,preservedActiveMode=False)) == (False,False)
    # Exercise the actual wrapper against the installed Beacon helper's strict
    # preview/install field split without contacting the vendor or host services.
    beacon_source = {"node":"55551","callsign":"N0TEST","bridges":[{"id":"beacon","mode":"beacon","node":"1006","cardType":"standard"}]}
    beacon_current = {"node":"55552","callsign":"N0TEST","bridges":[]}
    (runtime_target / "config.json").write_bytes(module.json_bytes(beacon_current))
    beacon_request = {"schema":1,"operation":{"kind":"beacon","bridgeId":"beacon","payload":{
        "bridgeId":"beacon","bridgeNode":1006,"title":"Beacon","allowRestart":True,
        "vendorDownloadApproved":True,"linkKey":"SYNTHETIC-FIXTURE"}}}
    setup.write_bytes(module.json_bytes(beacon_request))
    calls = []
    plan = {"digest":"a"*64,"runtimePresent":False,"adoptExisting":False,"asteriskRestartRequired":True,"bridgeNode":1006,"mainNode":"55552"}
    def beacon_helper(command,payload,helper):
        calls.append(command)
        if command == "beacon-plan":
            assert set(payload) == {"bridgeNode","title"}
            return dict(plan)
        assert command == "beacon-install"
        if plan.get("vendorStageOnly"):
            assert set(payload) == {"bridgeNode","title","vendorDownloadApproved","linkKey","planDigest"}
            return {"ok":True,"vendorStageOnly":True,"bridgeNode":plan["bridgeNode"],"provisioningVerified":False}
        fields = {"bridgeNode","title","planDigest"}
        if plan.get("vendorActivationPending"):
            fields.add("allowRestart")
        assert set(payload) == fields
        current = dict(beacon_current,bridges=[dict(beacon_source["bridges"][0],node=str(plan["bridgeNode"]))])
        (runtime_target / "config.json").write_bytes(module.json_bytes(current))
        return {"ok":True,"backup":"/fixture/backup","bridgeNode":plan["bridgeNode"],"provisioningVerified":True}
    report = {"encrypted":True,"asrVersion":version,"architectureMatches":True,"systemMatches":True,"distributionMatches":True}
    with patch.object(module,"_read_backup",return_value=(report,beacon_source)), patch.object(module,"invoke_setup_helper",side_effect=beacon_helper):
        def preview_beacon():
            return module.native_runtime_recovery(from_archive,password,setup,expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
        for changes in ({},{"runtimePresent":True},{"runtimePresent":True,"adoptExisting":True,"vendorActivationPending":True}):
            plan.update(changes)
            try:
                preview_beacon()
            except ValueError as exc:
                assert "separate upstream lifecycle qualification" in str(exc) and "SYNTHETIC" not in str(exc)
            else:
                raise AssertionError("Unqualified Beacon lifecycle accepted")
        assert calls == ["beacon-plan"]*3
        plan.update(runtimePresent=True,adoptExisting=True,vendorActivationPending=False,asteriskRestartRequired=False)
        try:
            preview_beacon()
        except ValueError as exc:
            assert "replacement link key" in str(exc)
        else:
            raise AssertionError("Adoption accepted a replacement credential")
        beacon_request["operation"]["payload"] = {"bridgeId":"beacon","bridgeNode":1006,"title":"Beacon"}
        setup.write_bytes(module.json_bytes(beacon_request))
        preview = preview_beacon()
        assert preview["credentialsSupplied"] and "SYNTHETIC" not in json.dumps(preview)
        result = module.native_runtime_recovery(from_archive,password,setup,preview["confirmation"],expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
        assert result["installed"] and result["provisioningVerified"]
        assert calls[-3:] == ["beacon-plan","beacon-plan","beacon-install"]
        # The staged path is allowed only when the official QA planner enables it.
        (runtime_target / "config.json").write_bytes(module.json_bytes(beacon_current))
        plan.update(runtimePresent=False,adoptExisting=False,vendorActivationPending=False,
                    vendorStageOnly=True,asteriskRestartRequired=False,bridgeNode=1977)
        beacon_request["operation"]["payload"] = {"bridgeId":"beacon","bridgeNode":1977,"title":"Beacon",
            "vendorDownloadApproved":True,"linkKey":"SYNTHETIC-FIXTURE"}
        setup.write_bytes(module.json_bytes(beacon_request))
        preview=preview_beacon()
        assert preview["beaconStage"]=="vendor" and preview["activationRequired"]
        result=module.native_runtime_recovery(from_archive,password,setup,preview["confirmation"],expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
        assert result["installed"] is False and result["provisioningVerified"] is False and result["activationRequired"]
        assert (runtime_target / "config.json").read_bytes()==module.json_bytes(beacon_current)
        assert "SYNTHETIC" not in json.dumps(result)
        plan.update(runtimePresent=True,vendorStageOnly=False,vendorActivationPending=True,asteriskRestartRequired=True,digest="b"*64)
        beacon_request["operation"]["payload"] = {"bridgeId":"beacon","bridgeNode":1977,"title":"Beacon","allowRestart":True}
        setup.write_bytes(module.json_bytes(beacon_request))
        next_preview=preview_beacon()
        assert next_preview["beaconStage"]=="activation" and not next_preview["activationRequired"]
        assert next_preview["confirmation"]!=preview["confirmation"]
        try:
            module.native_runtime_recovery(from_archive,password,setup,preview["confirmation"],expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
        except ValueError:
            pass
        else:
            raise AssertionError("Stale vendor-stage confirmation accepted for activation")
        result=module.native_runtime_recovery(from_archive,password,setup,next_preview["confirmation"],expected_uid=os.getuid(),target=runtime_target,version=version,host_check=False)
        assert result["installed"] and result["provisioningVerified"] and not result["activationRequired"]
    # The exact destination node, existing mappings and active Net mode must
    # agree with preview and actual installer evidence, not just the mode name.
    old={"node":"55552","callsign":"N0TEST","netBridgeMode":"p25","bridges":[
        {"id":"p25_net","mode":"p25","node":"1999","cardType":"p25_net"},
        {"id":"ysf","mode":"ysf","node":"1001","cardType":"standard"}]}
    incoming={"node":"55551","callsign":"N1TEST","bridges":[
        {"id":"dmr_tgif_net","mode":"dmr","node":"1999","cardType":"dmr_net"}]}
    req={"schema":1,"operation":{"kind":"net","bridgeId":"net_bridge","payload":{
        "callsign":"N0TEST","mainNode":"55552","modes":{"dmr":{}}}}}
    command,identity,payload,expected=module.runtime_recovery_operation(incoming,old,req)
    plan={"bridgeNode":1999,"modes":["dmr"],"activeMode":"p25","preservedActiveMode":True}
    expected=module.runtime_destination_mapping(command,plan,old,payload,expected)
    new=dict(old,bridges=[*old["bridges"],incoming["bridges"][0]])
    evidence={"activeMode":"p25","preservedActiveMode":True,
        "results":{"dmr":{"ok":True,"backup":"/fixture/backup","bridgeNode":1999}}}
    module.verify_runtime_destination(command,plan,evidence,old,new,expected)
    zello_old={"node":"55552","callsign":"N0TEST","bridges":[]}
    zello_new=dict(zello_old,bridges=[{"id":"zello","mode":"zello","node":"1010","cardType":"standard"}])
    zello_plan={"bridgeNode":1010}
    zello_expected=[{"bridgeId":"zello","mode":"zello","role":"standard","node":1010}]
    zello_evidence={"ok":True,"bridgeNode":1010,"provisioningVerified":True,
        "installationRecord":"/var/lib/allscan-reimagined/bridge-setup/installations/zello.json"}
    module.verify_runtime_destination("zello",zello_plan,zello_evidence,zello_old,zello_new,zello_expected)
    def reject_runtime(action):
        try:
            action()
        except ValueError:
            return
        raise AssertionError("Unconfirmed runtime mapping was accepted")
    reject_runtime(lambda:module.runtime_recovery_operation(incoming,old,
        dict(req,operation=dict(req["operation"],payload=dict(payload,mainNode="55551")))))
    for bad in (dict(plan,bridgeNode=1002),dict(plan,activeMode="dmr"),dict(plan,preservedActiveMode=False),dict(plan,modes=["ysf"])):
        reject_runtime(lambda:module.runtime_destination_mapping(command,bad,old,payload,expected))
    for bad in (dict(new,node="55551"),dict(new,callsign="N1TEST"),dict(new,netBridgeMode="dmr"),
        dict(new,bridges=[new["bridges"][0],dict(new["bridges"][1],node="1002"),new["bridges"][2]]),
        dict(new,bridges=[*new["bridges"],{"id":"m17","mode":"m17","node":"1003","cardType":"standard"}])):
        reject_runtime(lambda:module.verify_runtime_destination(command,plan,evidence,old,bad,expected))
    for bad in (dict(evidence,activeMode="dmr"),dict(evidence,results={"ysf":evidence["results"]["dmr"]}),
        dict(evidence,results={"dmr":dict(evidence["results"]["dmr"],bridgeNode=1002)}),
        dict(evidence,results={"dmr":dict(evidence["results"]["dmr"],backup="")})):
        reject_runtime(lambda:module.verify_runtime_destination(command,plan,bad,old,new,expected))
    for bad in (dict(zello_evidence,installationRecord=""),
                dict(zello_evidence,installationRecord="/tmp/untrusted"),
                dict(zello_evidence,bridgeNode=1002)):
        reject_runtime(lambda:module.verify_runtime_destination(
            "zello",zello_plan,bad,zello_old,zello_new,zello_expected))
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
