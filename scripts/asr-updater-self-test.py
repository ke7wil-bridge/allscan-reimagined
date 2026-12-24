#!/usr/bin/env python3
"""Non-destructive tests for the managed updater. All paths are temporary."""

import ast
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
from unittest import mock

spec = importlib.util.spec_from_file_location("updater", Path(__file__).with_name("asr-updater.py"))
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)


def package(version="1.0.0-beta.8", unsafe=False, notes=None):
    output = io.BytesIO()
    root = "allscan-reimagined-" + version
    with gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as compressed, \
            tarfile.open(fileobj=compressed, mode="w") as archive:
        for name, data in {
            "install.sh": b'ASR_VERSION=$(cat "$SCRIPT_DIR/package.json")',
            "package.json": json.dumps({"version": version}).encode(),
            "payload/server/asr-api.php": ("const ASR_VERSION = '" + version + "';").encode(),
            "payload/scripts/asr-reapply.sh": b"test",
            "payload/web/index.html": b"test",
        }.items():
            info = tarfile.TarInfo(root + "/" + name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if notes is not None:
            info = tarfile.TarInfo(root + "/release-notes/v" + version + ".md")
            info.size = len(notes)
            archive.addfile(info, io.BytesIO(notes))
        if unsafe:
            info = tarfile.TarInfo(root + "/bad")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return output.getvalue()


def fails(call):
    try:
        call()
    except up.UpdateError:
        return
    raise AssertionError("Unsafe input was accepted")


def refused(call, message):
    try:
        call()
    except up.UpdateError as exc:
        assert str(exc) == message, str(exc)
        return
    raise AssertionError("Unsigned or mis-signed release was accepted")


def keypair(folder, name):
    """Throwaway Ed25519 key made with the same openssl CLI the updater uses."""
    key = folder / (name + ".key")
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)],
                   check=True, capture_output=True)
    public = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"],
                            check=True, capture_output=True, text=True).stdout
    return key, public


def sign(key, data):
    with tempfile.TemporaryDirectory(prefix="asr-sign-test-") as temporary:
        source, signature = Path(temporary) / "data", Path(temporary) / "sig"
        source.write_bytes(data)
        subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin",
                        "-in", str(source), "-out", str(signature)], check=True, capture_output=True)
        return signature.read_bytes()


class Response(io.BytesIO):
    def __init__(self, body, length=True):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body))} if length else {}


def signature_self_test(root):
    """Release signatures gate the checksum on every release_for_update caller."""
    project = Path(__file__).resolve().parent.parent
    # The pinned keys are embedded in the single-file updater and bootstrap;
    # both must equal release-signing/*.pub.pem exactly, in file-name order.
    pinned = tuple(path.read_text() for path in sorted((project / "release-signing").glob("*.pub.pem")))
    assert up.RELEASE_SIGNING_KEYS, "no release signing key is pinned; releases could never update"
    assert tuple(key.strip() for key in up.RELEASE_SIGNING_KEYS) == tuple(key.strip() for key in pinned), \
        "asr-updater.py RELEASE_SIGNING_KEYS differ from release-signing/*.pub.pem"
    bootstrap = (project / "bootstrap.sh").read_text()
    literal = re.search(r"(?m)^RELEASE_SIGNING_KEYS = (\([^)]*\))$", bootstrap)
    assert literal, "bootstrap.sh has no RELEASE_SIGNING_KEYS tuple"
    assert tuple(key.strip() for key in ast.literal_eval(literal.group(1))) == tuple(key.strip() for key in pinned), \
        "bootstrap.sh RELEASE_SIGNING_KEYS differ from release-signing/*.pub.pem"
    for key in up.RELEASE_SIGNING_KEYS:
        up.pinned_release_key(key)

    folder = root / "signing"
    folder.mkdir(mode=0o700)
    old_key, old_public = keypair(folder, "old")
    new_key, new_public = keypair(folder, "new")
    rogue_key, rogue_public = keypair(folder, "rogue")
    assert up.pinned_release_key(old_public) == old_public
    rsa = folder / "rsa.key"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                    "-out", str(rsa)], check=True, capture_output=True)
    rsa_public = subprocess.run(["openssl", "pkey", "-in", str(rsa), "-pubout"], check=True,
                                capture_output=True, text=True).stdout

    version = "1.0.0-beta.8"
    name = "allscan-reimagined-" + version + ".tar.gz"
    base = "https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/v" + version + "/"
    digest = hashlib.sha256(package()).hexdigest()
    checksum = (digest + "  " + name + "\n").encode()
    other_checksum = (hashlib.sha256(package(notes=b"x")).hexdigest() + "  " + name + "\n").encode()

    def scenario(keys, signature, *, served=checksum, listed=True, sig_url=None, length=True):
        assets = [{"name": name, "browser_download_url": base + name},
                  {"name": name + ".sha256", "browser_download_url": base + name + ".sha256"}]
        if listed:
            assets.append({"name": name + ".sha256.sig",
                           "browser_download_url": sig_url or base + name + ".sha256.sig"})
        bodies = {up.API: json.dumps([{"tag_name": "v" + version, "draft": False, "assets": assets}]).encode(),
                  base + name + ".sha256": served, base + name + ".sha256.sig": signature}
        def urlopen(request, timeout):
            assert request.full_url in bodies, request.full_url
            return Response(bodies[request.full_url], length=length)
        with mock.patch.object(up, "RELEASE_SIGNING_KEYS", tuple(keys)), \
                mock.patch.object(up.urllib.request, "urlopen", side_effect=urlopen):
            return up.release_for_update("1.0.0-beta.7.5")

    good = sign(old_key, checksum)
    assert len(good) == up.SIGNATURE_SIZE
    chosen = scenario([old_public], good)
    assert chosen == {"version": version, "url": base + name, "sha256": digest}
    # Rotation: a signature by any pinned key is accepted.
    assert scenario([old_public, new_public], good)["sha256"] == digest
    assert scenario([old_public, new_public], sign(new_key, checksum))["sha256"] == digest
    unsigned = up.UNSIGNED_RELEASE
    refused(lambda: scenario([old_public], b"", listed=False), unsigned)
    refused(lambda: scenario([old_public], good, sig_url="https://example.invalid/" + name + ".sha256.sig"), unsigned)
    refused(lambda: scenario([old_public], sign(rogue_key, checksum)), unsigned)
    refused(lambda: scenario([old_public, new_public], sign(rogue_key, checksum)), unsigned)
    refused(lambda: scenario([old_public], good, served=checksum.replace(b"  ", b" *")), unsigned)
    refused(lambda: scenario([old_public], good, served=("0" * 64 + "  " + name + "\n").encode()), unsigned)
    refused(lambda: scenario([old_public], sign(old_key, other_checksum)), unsigned)
    refused(lambda: scenario([old_public], good[:-1]), unsigned)
    refused(lambda: scenario([old_public], bytes([good[0] ^ 1]) + good[1:]), unsigned)
    refused(lambda: scenario([old_public], good + b"\0"), unsigned)
    refused(lambda: scenario([old_public], good + b"\0", length=False), unsigned)
    refused(lambda: scenario([old_public], good * 4096), unsigned)
    # No pinned key, or a pinned key that is not Ed25519, refuses rather than skips.
    refused(lambda: scenario([], good), up.NO_RELEASE_KEY)
    refused(lambda: scenario([rsa_public], good), up.NO_RELEASE_KEY)
    refused(lambda: scenario([old_public.replace("A", "B", 1)], good), up.NO_RELEASE_KEY)
    # Verification runs before the checksum is parsed or trusted.
    with mock.patch.object(up, "verify_release_signature", side_effect=up.UpdateError(unsigned)) as verify:
        refused(lambda: scenario([old_public], good), unsigned)
        verify.assert_called_once_with(checksum, good)
    # An openssl without Ed25519 -rawin support (before 3.0) is refused.
    with mock.patch.object(up.subprocess, "run", return_value=SimpleNamespace(
            returncode=0, stdout="OpenSSL 1.1.1n  15 Mar 2022\n")):
        refused(lambda: up.verify_release_signature(checksum, good, [old_public]), up.OPENSSL_TOO_OLD)
    with mock.patch.object(up.shutil, "which", return_value=None):
        refused(lambda: up.verify_release_signature(checksum, good, [old_public]), up.OPENSSL_TOO_OLD)
    for message in (up.UNSIGNED_RELEASE, up.NO_RELEASE_KEY, up.OPENSSL_TOO_OLD):
        assert up.safe_failure_reason(up.UpdateError(message), "20260924-120000-aabbccdd") == message
        assert len(message) <= 240 and "\n" not in message

    # Owner tools: keygen makes an owner-only key and never overwrites it;
    # signing refuses a readable key or an unpinned key and writes a .sig the
    # updater accepts.
    home = folder / "home"
    home.mkdir()
    environment = dict(os.environ, HOME=str(home))
    environment.pop("ASR_RELEASE_SIGNING_KEY", None)
    keygen = subprocess.run(["bash", str(project / "scripts/asr-release-keygen.sh")],
                            env=environment, capture_output=True, text=True)
    assert keygen.returncode == 0, keygen.stderr
    owner_key = home / ".config/asr-release-signing/asr-release-ed25519.key"
    assert stat.S_IMODE(owner_key.stat().st_mode) == 0o600
    assert stat.S_IMODE(owner_key.parent.stat().st_mode) == 0o700
    assert up.pinned_release_key(keygen.stdout) == keygen.stdout
    original = owner_key.read_bytes()
    again = subprocess.run(["bash", str(project / "scripts/asr-release-keygen.sh")],
                           env=environment, capture_output=True, text=True)
    assert again.returncode != 0 and "Refusing to overwrite" in again.stderr
    assert owner_key.read_bytes() == original

    release = folder / "release"
    release.mkdir()
    (release / name).write_bytes(package())
    (release / (name + ".sha256")).write_bytes(checksum)
    pins = folder / "pins"
    pins.mkdir()
    def sign_tool(target=None):
        return subprocess.run(["bash", str(project / "scripts/asr-sign-release.sh"),
                               str(target or release / (name + ".sha256"))],
                              env=dict(environment, ASR_RELEASE_PINNED_KEYS_DIR=str(pins)),
                              capture_output=True, text=True)
    signature_file = release / (name + ".sha256.sig")
    result = sign_tool()
    assert result.returncode != 0 and "No pinned public key" in result.stderr, result.stderr
    (pins / "rogue.pub.pem").write_text(rogue_public)
    result = sign_tool()
    assert result.returncode != 0 and "not pinned" in result.stderr, result.stderr
    assert not signature_file.exists()
    (pins / "owner.pub.pem").write_text(keygen.stdout)
    owner_key.chmod(0o640)
    result = sign_tool()
    assert result.returncode != 0 and "owner-only" in result.stderr, result.stderr
    owner_key.chmod(0o600)
    (release / name).write_bytes(package(notes=b"tampered"))
    result = sign_tool()
    assert result.returncode != 0 and "does not match" in result.stderr, result.stderr
    (release / name).write_bytes(package())
    result = sign_tool()
    assert result.returncode == 0, result.stderr
    signature = signature_file.read_bytes()
    assert len(signature) == 64 and not list(release.glob(".*"))
    up.verify_release_signature(checksum, signature, [rogue_public, keygen.stdout])
    refused(lambda: up.verify_release_signature(checksum, signature, [rogue_public]), unsigned)
    assert scenario([keygen.stdout], signature)["sha256"] == digest


def stock_manifest(version="v1.02"):
    commit = "a" * 40
    return {
        "schema": 1,
        "version": version,
        "commit": commit,
        "url": f"https://codeload.github.com/davidgsd/AllScan/tar.gz/{commit}",
        "sha256": "b" * 64,
    }


def self_test():
    # The browser API uses sudo -n for exactly these updater operations. Keep
    # the generated sudoers policy and integrity repair checks in lockstep.
    project = Path(__file__).resolve().parent.parent
    reapply = (project / "scripts/asr-reapply.sh").read_text()
    integrity = (project / "scripts/asr-integrity-check.sh").read_text()
    installer = (project / "install.sh").read_text()
    api = (project / "server/asr-api.php").read_text()
    updater_rules = {
        "check": "--check-json",
        "preflight": "--preflight-json",
        "queue": "--queue-update",
        "recover": "--recover-json",
        "status": "--status-json [0-9]*",
        "diagnostic": "--diagnostic-json [0-9]*",
    }
    for operation, sudo_argument in updater_rules.items():
        api_argument = sudo_argument.split()[0]
        assert f"'{operation}' => '{api_argument}'" in api, \
            "missing browser API updater operation: " + operation
        rule = "/usr/local/sbin/allscan-reimagined-updater " + sudo_argument
        assert rule in reapply, "missing updater sudoers rule: " + operation
        assert rule in integrity, "missing updater integrity check: " + operation

    update_unit = "/etc/systemd/system/allscan-reimagined-update@.service"
    assert f"cat > {update_unit}" in reapply, "browser update worker unit is not installed"
    assert "ExecStart=/usr/local/sbin/allscan-reimagined-updater run-job %i" in reapply, \
        "browser update worker unit does not execute the fixed updater job"
    assert f"[ -f {update_unit} ] || needs_reapply=1" in integrity, \
        "integrity service does not repair a missing browser update worker unit"
    assert 'validate_command "browser update job unit was installed"' in installer, \
        "installer release gate does not validate the browser update worker unit"

    with tempfile.TemporaryDirectory(prefix="asr-updater-test-") as tmp:
        root = Path(tmp)
        up.JOB_ROOT = root / "jobs"
        up.PERSIST_ROOT = root / "persistent"
        up.ROLLBACK_JOBS = root / "rollback"
        up.BACKUPS = root / "backups"
        up.WORK_ROOT = root
        up.GATE = root / "gate.lock"
        up.INSTALL_LOCK = root / "install.lock"
        up.JOB_ROOT.mkdir()
        up.PERSIST_ROOT.mkdir()
        up.BACKUPS.mkdir()
        up.group_exists = lambda _g: False
        job = "20260924-120000-aabbccdd"

        # Status includes fixed keys and messages only; invalid IDs and raw details fail.
        data = up.status(job, "queued")
        assert up.read_status(job) == data
        fails(lambda: up.read_status("../../etc/passwd"))
        fails(lambda: up.status(job, "failed", message="password=secret"))
        assert "secret" not in (up.JOB_ROOT / (job + ".json")).read_text()
        assert up.active_jobs(up.JOB_ROOT)
        for journal in (up.JOB_ROOT / (job + ".json"), up.PERSIST_ROOT / (job + ".json")):
            old = json.loads(journal.read_text())
            old["updatedAt"] = "2000-01-01T00:00:00+00:00"
            journal.write_text(json.dumps(old) + "\n")
        with mock.patch.object(up, "owned_jobs"), mock.patch.object(
                up.subprocess, "run",
                return_value=SimpleNamespace(returncode=0, stdout="failed\n")):
            stalled = up.browser_status(job)
        assert stalled["state"] == "failed"
        assert stalled["message"] == "Update could not start."
        fresh = up.status(job, "queued")
        with mock.patch.object(up.subprocess, "run",
                               return_value=SimpleNamespace(returncode=0, stdout="failed\n")):
            assert up.browser_status(job)["state"] == "queued"
        up.status(job, "complete", message="Update complete.")
        assert not up.active_jobs(up.JOB_ROOT)

        # Both the shared lock and queued rollback jobs reject another request.
        with up.guard():
            fails(up.guard)
        (up.ROLLBACK_JOBS / "test.json").parent.mkdir()
        (up.ROLLBACK_JOBS / "test.json").write_text('{"state":"queued"}')
        with mock.patch.object(up.os, "geteuid", return_value=0):
            fails(up.queue)
        (up.ROLLBACK_JOBS / "test.json").unlink()
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "owned_jobs"), mock.patch.object(up, "install_busy", return_value=False), mock.patch.object(
                up.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            queued = up.queue()
            assert queued["state"] == "queued"
            fails(up.queue)
        up.status(queued["jobId"], "complete")

        # A published tag alone is insufficient: URLs must match exactly and
        # the checksum asset must name the selected archive.
        version = "1.0.0-beta.8"
        name = "allscan-reimagined-" + version + ".tar.gz"
        base = "https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/v" + version + "/"
        release = {"tag_name": "v" + version, "draft": False, "assets": [
            {"name": name, "browser_download_url": base + name},
            {"name": name + ".sha256", "browser_download_url": base + name + ".sha256"},
            {"name": name + ".sha256.sig", "browser_download_url": base + name + ".sha256.sig"}]}
        fixture_key, fixture_public = keypair(root, "fixture")
        fixture_checksum = (hashlib.sha256(package()).hexdigest() + "  " + name + "\n").encode()
        fixture_signature = sign(fixture_key, fixture_checksum)
        def fetch(url, _accept, _limit):
            if url == up.API:
                return json.dumps([release]).encode()
            if url == base + name + ".sha256.sig":
                return fixture_signature
            return fixture_checksum
        with mock.patch.object(up, "fetch", side_effect=fetch), \
                mock.patch.object(up, "RELEASE_SIGNING_KEYS", (fixture_public,)):
            chosen = up.release_for_update("1.0.0-beta.7.5")
            assert chosen["version"] == version
            assert chosen["url"] == base + name
            assert chosen["sha256"] == hashlib.sha256(package()).hexdigest()
            # A fleet rollout pins its offered version; a final-only lookup skips pre-releases.
            assert up.release_for_update("1.0.0-beta.7.5", pinned=version)["version"] == version
            fails(lambda: up.release_for_update("1.0.0-beta.7.5", pinned="1.0.0-beta.9"))
            fails(lambda: up.release_for_update("1.0.0-beta.7.5", final_only=True))
            fails(lambda: up.release_for_update(version, pinned=version))  # never reinstalls or downgrades
            release["assets"][0]["browser_download_url"] = "https://example.invalid/" + name
            fails(lambda: up.release_for_update("1.0.0-beta.7.5"))

        signature_self_test(root)

        with mock.patch.object(up, "current_version", return_value="1.0.0-beta.7.5"), mock.patch.object(
                up, "release_for_update", side_effect=up.UpdateError("ASR is up to date")):
            assert up.check_available()["updateAvailable"] is False
        with mock.patch.object(up, "current_version", return_value="1.0.0-beta.7.5"), mock.patch.object(
                up, "release_for_update", return_value={"version": version}):
            assert up.check_available()["availableVersion"] == version

        archive = root / "release.tar.gz"
        archive.write_bytes(package())
        up.archive_valid(archive, version)
        staged = up.stage_release(archive, root / "stage", version)
        assert (staged / "install.sh").is_file()
        assert (staged / "install.sh").stat().st_mode & 0o777 == 0o644
        archive.write_bytes(package(unsafe=True))
        fails(lambda: up.archive_valid(archive, version))
        archive.write_bytes(package())
        assert hashlib.sha256(archive.read_bytes()).hexdigest() != "0" * 64

        # #480: the notes are the exact UTF-8 member of the verified archive.
        markdown = "# Offered beta\n\n## Changes — General Improvements\n- Complete change\n\n## Upgrade Notes\n- Preserve backups\n"
        payload = package(notes=markdown.encode())
        archive.write_bytes(payload)
        offer = {"version": version, "sha256": hashlib.sha256(payload).hexdigest()}
        assert up.verified_release_notes(archive, offer) == dict(offer, markdown=markdown)
        fails(lambda: up.verified_release_notes(archive, dict(offer, sha256="0" * 64)))
        fails(lambda: up.verified_release_notes(archive, dict(offer, version="1.0.0-beta.99")))
        for candidate in (package(), package(notes=b"\xff"), package(notes=b"x" * 65537),
                          package(notes=b" "), package(notes=b"a\x00b"),
                          package(notes=markdown.encode(), unsafe=True)):
            archive.write_bytes(candidate)
            fails(lambda: up.verified_release_notes(archive, dict(offer, sha256=hashlib.sha256(candidate).hexdigest())))

        # Pin selection through the queue journal and reject a changed package
        # or version before downloading, backing up, or installing anything.
        pinned = {"version": version, "sha256": "a" * 64}
        assert up.read_offer_input(io.BytesIO(json.dumps(pinned).encode())) == pinned
        for bad in ({}, dict(pinned, url="https://example.invalid"), dict(pinned, sha256="invalid"), dict(pinned, version="../other")):
            fails(lambda: up.read_offer_input(io.BytesIO(json.dumps(bad).encode())))
        fails(lambda: up.read_offer_input(io.BytesIO(b"x" * 1025)))
        up.check_expected_offer(pinned, dict(pinned, url=base + name))
        fails(lambda: up.check_expected_offer(pinned, dict(pinned, sha256="b" * 64)))
        fails(lambda: up.check_expected_offer(pinned, dict(pinned, version="1.0.0-beta.99")))
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(up, "owned_jobs"), mock.patch.object(up, "install_busy", return_value=False), mock.patch.object(up.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
            queued = up.queue(pinned)
        assert up.read_status(queued["jobId"])["offer"] == pinned
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(up, "install_busy", return_value=False), mock.patch.object(up, "preflight", return_value={"installedVersion":"1.0.0-beta.7.5","release":dict(pinned, sha256="b" * 64)}), mock.patch.object(up,"fetch") as fetch_package, mock.patch.object(up,"install_release") as install:
            assert up.run(queued["jobId"]) != 0
            fetch_package.assert_not_called(); install.assert_not_called()
        assert up.read_status(queued["jobId"])["restoration"] == "not_needed"
        assert "offered version or package changed" in up.read_status(queued["jobId"])["failureReason"]

        # Preflight verifies configuration, space, backend compatibility,
        # backup storage, and service readiness without changing the host.
        up.WEB_ROOT = root / "web"
        stock = up.WEB_ROOT / "allscan/include/common.php"
        stock.parent.mkdir(parents=True)
        stock.write_text('$AllScanVersion = "v1.02";\n')
        (up.WEB_ROOT / "asr").mkdir()
        (up.WEB_ROOT / "asr/asr-api.php").write_text("test")
        up.RELEASE_ROOT = root / "current"
        (up.RELEASE_ROOT / "compat/allscan-v1.02").mkdir(parents=True)
        config_dir = root / "config"
        config_dir.mkdir()
        (config_dir / "config.json").write_text('{"node":"12345"}')
        real_read_text = Path.read_text
        def local_config_read(path, *args, **kwargs):
            if str(path) == "/etc/allscan-reimagined/config.json":
                return real_read_text(config_dir / "config.json", *args, **kwargs)
            return real_read_text(path, *args, **kwargs)
        with mock.patch.object(up, "current_version", return_value="1.0.0-beta.7.5"), mock.patch.object(
                up, "release_for_update", return_value={"version": version}), mock.patch.object(
                up, "fetch", return_value=b'$AllScanVersion = "v1.02";'), mock.patch.object(
                up.shutil, "which", return_value="/usr/bin/test"), mock.patch.object(
                up.subprocess, "run", return_value=SimpleNamespace(returncode=0)), mock.patch.object(
                up.shutil, "disk_usage", return_value=SimpleNamespace(total=10 * 1024 ** 3, used=1024 ** 3, free=9 * 1024 ** 3)), mock.patch.object(
                Path, "read_text", local_config_read):
            assert up.preflight()["rebootRequired"] is False
            stock.write_text('$AllScanVersion = "broken";\n')
            fails(up.preflight)
            stock.write_text('$AllScanVersion = "v1.02";\n')

        # Installer output stays in a private log, not the browser status.
        local_installer = root / "local-installer"
        local_installer.mkdir()
        (local_installer / "install.sh").write_text(
            '#!/bin/bash\necho "ERROR: password=hunter2 token=abc123 installer failed" >&2\nexit 2\n')
        assert up.install_release(local_installer, job) == 2
        private_log = up.PERSIST_ROOT / (job + ".log")
        assert private_log.stat().st_mode & 0o777 == 0o600
        assert "hunter2" in private_log.read_text()
        assert "hunter2" not in json.dumps(up.read_status(job))
        up.status(job, "failed", message="Update failed; recovery needs attention.",
                  failureReason=up.installer_failure_reason(job), restoration="failed",
                  manualInterventionRequired=True)
        report = up.diagnostic_report(job)
        assert report["jobId"] == job
        assert "Manual intervention required: yes" in report["report"]
        assert "hunter2" not in report["report"] and "abc123" not in report["report"]
        assert "[redacted]" in report["report"]
        (up.JOB_ROOT / (job + ".json")).unlink()
        assert up.diagnostic_report(job)["report"] == report["report"]
        fails(lambda: up.diagnostic_report("../../etc/passwd"))

        backup = up.BACKUPS / "20260924-120001"
        backup.mkdir()
        (backup / "manifest.json").write_text("{}")
        with mock.patch.object(up, "healthy", side_effect=[False, True]), mock.patch.object(
                up.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as rollback:
            assert up.recover("1.0.0-beta.7.5", set())
            assert rollback.call_args.args[0] == [
                "/usr/local/sbin/allscan-reimagined-rollback", "rollback",
                "20260924-120001"]
        with mock.patch.object(up, "healthy", side_effect=[False, False]), mock.patch.object(
                up.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            assert not up.recover("1.0.0-beta.7.5", set())
        assert up.backup_since({"20260924-120001"}) is None

        # A preflight failure cannot imply that recovery is needed.
        up.status(job, "queued")
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "install_busy", return_value=False), mock.patch.object(
                up, "preflight", side_effect=up.UpdateError("ASR is up to date")), mock.patch.object(
                up, "recover") as recovery:
            assert up.run(job) == 1
            recovery.assert_not_called()
        assert up.read_status(job)["message"] == "Update could not start."

        # Failure after the installer boundary calls recovery; never expose
        # subprocess diagnostics in browser status.
        up.status(job, "queued")
        checks = {"installedVersion": "1.0.0-beta.7.5",
                  "release": {"version": version, "url": base + name, "sha256": "0" * 64}}
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "preflight", return_value=checks), mock.patch.object(
                up, "install_busy", return_value=False), mock.patch.object(
                up, "fetch", return_value=package()), mock.patch.object(
                up, "recover", return_value=True) as recovery:
            assert up.run(job) == 1
            recovery.assert_called_once()
        assert up.read_status(job)["message"] == "Update failed; previous installation restored."
        assert "secret" not in json.dumps(up.read_status(job))

        # Post-staging installer failure reaches the same rollback boundary.
        up.status(job, "queued")
        checks["release"]["sha256"] = hashlib.sha256(package()).hexdigest()
        staged_for_failure = root / "staged-for-failure"
        (staged_for_failure / "payload/compat/allscan-v1.02").mkdir(parents=True)
        (staged_for_failure / "payload/stock-allscan.json").write_text(
            json.dumps(stock_manifest())
        )
        (staged_for_failure / "install.sh").write_text("exit 1")

        # The supported Beta 8.3.5 upgrade path reaches a terminal success.
        checks["installedVersion"] = "1.0.0-beta.8.3.5"
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "preflight", return_value=checks), mock.patch.object(
                up, "install_busy", return_value=False), mock.patch.object(
                up, "fetch", return_value=package()), mock.patch.object(
                up, "stage_release", return_value=staged_for_failure), mock.patch.object(
                up, "install_release", return_value=0), mock.patch.object(
                up, "healthy", return_value=True):
            up.status(job, "queued")
            assert up.run(job) == 0
        successful = up.read_status(job)
        assert successful["state"] == "complete"
        assert successful["currentVersion"] == "1.0.0-beta.8.3.5"

        checks["installedVersion"] = "1.0.0-beta.7.5"
        up.status(job, "queued")
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "preflight", return_value=checks), mock.patch.object(
                up, "install_busy", return_value=False), mock.patch.object(
                up, "fetch", return_value=package()), mock.patch.object(
                up, "stage_release", return_value=staged_for_failure), mock.patch.object(
                up, "install_release", return_value=1) as installer, mock.patch.object(
                up, "recover", return_value=True) as recovery:
            assert up.run(job) == 1
            installer.assert_called_once_with(staged_for_failure, job)
            recovery.assert_called_once()

        # A successful installer followed by failed health verification also
        # crosses the automatic rollback boundary.
        up.status(job, "queued")
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "preflight", return_value=checks), mock.patch.object(
                up, "install_busy", return_value=False), mock.patch.object(
                up, "fetch", return_value=package()), mock.patch.object(
                up, "stage_release", return_value=staged_for_failure), mock.patch.object(
                up, "install_release", return_value=0), mock.patch.object(
                up, "healthy", return_value=False), mock.patch.object(
                up, "recover", return_value=True) as recovery:
            assert up.run(job) == 1
            recovery.assert_called_once()
        assert up.read_status(job)["state"] == "failed"

        # Persistent journal survives loss of /run, then browser recovery
        # refuses a live unit and repairs a stopped interrupted job.
        up.status(job, "installing")
        (up.PERSIST_ROOT / (job + ".meta.json")).write_text(json.dumps({
            "previous": "1.0.0-beta.7.5", "before": []}))
        (up.JOB_ROOT / (job + ".json")).unlink()
        persistent_status = up.PERSIST_ROOT / (job + ".json")
        old_status = json.loads(persistent_status.read_text())
        old_status["updatedAt"] = "2026-01-01T00:00:00+00:00"
        persistent_status.write_text(json.dumps(old_status))
        assert up.read_status(job)["state"] == "installing"
        with mock.patch.object(up.os, "geteuid", return_value=0), mock.patch.object(
                up, "owned_jobs"), mock.patch.object(
                up, "install_busy", return_value=False), mock.patch.object(
                up.subprocess, "run", return_value=SimpleNamespace(returncode=3)), mock.patch.object(
                up, "recover", return_value=True) as recovery:
            assert up.recover_interrupted()["status"] == "recovery_checked"
            recovery.assert_called_once_with("1.0.0-beta.7.5", set())
        assert up.read_status(job)["message"] == "Update failed; previous installation restored."

    # Release and repair scripts the gate used to skip (Dec 2026 coverage audit).
    subprocess.run([sys.executable, str(Path(__file__).resolve().with_name("asr-script-coverage-self-test.py"))],
                   check=True)
    print("ASR updater self-test: ok")


if __name__ == "__main__":
    self_test()
