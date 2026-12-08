#!/usr/bin/env python3
"""Non-destructive tests for the managed updater. All paths are temporary."""

import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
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
            {"name": name + ".sha256", "browser_download_url": base + name + ".sha256"}]}
        def fetch(url, _accept, _limit):
            if url == up.API:
                return json.dumps([release]).encode()
            return (hashlib.sha256(package()).hexdigest() + "  " + name + "\n").encode()
        with mock.patch.object(up, "fetch", side_effect=fetch):
            chosen = up.release_for_update("1.0.0-beta.7.5")
            assert chosen["version"] == version
            assert chosen["url"] == base + name
            assert chosen["sha256"] == hashlib.sha256(package()).hexdigest()
            release["assets"][0]["browser_download_url"] = "https://example.invalid/" + name
            fails(lambda: up.release_for_update("1.0.0-beta.7.5"))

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

    print("ASR updater self-test: ok")


if __name__ == "__main__":
    self_test()
