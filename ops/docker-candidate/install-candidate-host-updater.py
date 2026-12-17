#!/usr/bin/python3 -I
"""Administrator step: install a candidate's host updater on the 641890 Docker node.

The public update job on 641890 runs only when the installed host worker is
byte-identical to the release worker, so the first release with a new worker
needs this one explicit install. The existing bootstrap commands refuse here:
bootstrap-host requires the host EchoLink service to be removed, and
bootstrap-private-host requires its boot activation to be disabled.

This uses the candidate updater's own reviewed helpers (same steps as
bootstrap-private-host) but gates on public admission instead:
  1. candidate preflight with the candidate as the installed worker must admit
     the public authority path (read-only);
  2. the live EchoLink producer must be byte-identical to the candidate;
  3. back up the host helpers, install the candidate helper set;
  4. preflight again with the newly installed worker must admit the path.
Any failure after step 3 restores the backed-up helpers. The EchoLink
producer, markers, hold, container and Compose project are never changed.

Run as root from a root-owned checkout of the exact candidate commit:
    sudo /usr/bin/python3 -I <checkout>/ops/docker-candidate/install-candidate-host-updater.py \\
        --checkout <checkout> --version 1.0.0-beta.8.9.5
"""
import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import secrets
import sys
from pathlib import Path



def load(name: str, path: Path):
    for item in (path, path.parent):
        info = item.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or item.is_symlink():
            raise SystemExit(f"refusing non-root-owned or writable path: {item}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def admitted(up, version: str) -> dict:
    def candidate_check(web_container):
        installed = up.installed_version(web_container)
        return {"installedVersion": installed, "availableVersion": version,
                "updateAvailable": installed != version,
                "release": {"version": version, "sha256": "0" * 64, "url": "candidate"}}
    up.release_check = candidate_check
    result = up.preflight(include_release=True)
    if result.get("publicAuthorityQualified") is not True:
        raise up.UpdateError("Candidate preflight did not admit the public authority path")
    return {k: result.get(k) for k in ("installedVersion", "availableVersion", "publicAuthorityQualified")}


def producer_matches(up, checkout: Path) -> None:
    pairs = {up.ECHOLINK_DOCKER_DEST / n: checkout / "scripts" / n for n in up.ECHOLINK_DOCKER_FILES}
    pairs[up.ECHOLINK_DOCKER_UNIT_PATH] = checkout / "ops/talker-authority" / up.ECHOLINK_DOCKER_UNIT
    for installed, source in pairs.items():
        if (source.is_symlink() or not source.is_file() or not up.host_existing(installed)
                or installed.read_bytes() != source.read_bytes()):
            raise up.UpdateError("Live EchoLink producer differs from the candidate: " + installed.name)


def ensure_job_write_access(up) -> list:
    """Install the reviewed sandbox drop-ins (exact bytes); refuse any other content."""
    created = []
    for unit in up.PUBLIC_AUTHORITY_WRITE_UNITS:
        directory = Path("/etc/systemd/system") / (unit + ".d")
        dropin = directory / up.PUBLIC_AUTHORITY_WRITE_DROPIN
        if up.host_existing(dropin):
            if dropin.read_bytes() != up.PUBLIC_AUTHORITY_WRITE_CONFIG:
                raise up.UpdateError("Existing updater sandbox drop-in differs; administrator review required")
            continue
        directory.mkdir(mode=0o755, exist_ok=True)
        up.atomic_host_file(dropin, up.PUBLIC_AUTHORITY_WRITE_CONFIG, 0o644)
        created.append(str(dropin))
    if created:
        up.run(["/usr/bin/systemctl", "daemon-reload"], check=True)
    return created


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise SystemExit("run as root")
    checkout = args.checkout.resolve()
    worker = checkout / "scripts/asr-container-updater.py"
    up = load("asr_candidate_updater", worker)
    if up.VERSION_RE.fullmatch(args.version) is None:
        raise SystemExit("invalid candidate version")
    if json.loads((checkout / "package.json").read_text())["version"] != args.version:
        raise SystemExit("checkout version differs from --version")
    live_dest = up.HOST_DEST
    report = {"version": args.version,
              "workerSha256": hashlib.sha256(worker.read_bytes()).hexdigest()}
    try:
        with up.guard():
            if up.active_jobs():
                raise up.UpdateError("An update job is active")
            # 0. The job units must be able to pause the consumer marker.
            report["sandboxDropins"] = ensure_job_write_access(up)
            # 1. Read-only admission, treating the candidate as installed.
            up.HOST_DEST = worker.parent
            report["before"] = admitted(up, args.version)
            up.HOST_DEST = live_dest
            # 2. The job later requires the producer to equal the package.
            producer_matches(up, checkout)
            inventory = up.release_inventory(checkout, local_checkout=True)
            payload = up.host_payload(checkout, inventory, local_checkout=True)
            if payload.get(worker.name) != worker.read_bytes():
                raise up.UpdateError("Candidate host payload lacks its own worker")
            backup = up.BACKUPS / ("public-worker-bootstrap-"
                                   + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                                   + "-" + secrets.token_hex(4))
            backup.mkdir(mode=0o700, parents=True)
            up.backup_host_helpers(backup, inventory)
            report["backup"] = str(backup)
            try:
                # 3. Install the exact candidate helper set.
                up.install_host_helpers(payload, inventory)
                installed = live_dest / worker.name
                if installed.read_bytes() != worker.read_bytes():
                    raise up.UpdateError("Installed worker verification failed")
                # 4. Admission from the installed worker itself.
                installed_up = load("asr_installed_updater", installed)
                report["after"] = admitted(installed_up, args.version)
                producer_matches(installed_up, checkout)
            except Exception:
                up.restore_host_helpers(backup)
                report["restoredFromBackup"] = True
                raise
    except up.UpdateError as exc:
        print(json.dumps({**report, "ok": False, "refused": str(exc)}, indent=2))
        return 1
    print(json.dumps({**report, "ok": True, "echoLinkAuthority": "unchanged-active"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
