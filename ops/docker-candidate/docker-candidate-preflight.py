#!/usr/bin/python3 -I
"""Read-only Docker updater preflight against an unpublished release candidate.

Release checklist step 4: run on the Docker test node (641890) before
publishing. It runs the candidate's own container-updater preflight with the
GitHub release lookup replaced by the candidate version, so a refusal (for
example the host EchoLink service) shows up before anyone can click Update.

Changes nothing: no hold, no stop, no marker, no Compose or helper change.
Run as root from a root-owned copy of the candidate's scripts directory:

    sudo /usr/bin/python3 -I <root-owned>/ops/docker-candidate/docker-candidate-preflight.py \\
        --updater <root-owned>/scripts/asr-container-updater.py --version 1.0.0-beta.8.9.5

--as-installed treats the candidate updater as the installed worker. Use it only
before the candidate host updater has been installed; after installation, run
without it against /usr/local/libexec/allscan-reimagined/asr-container-updater.py.
"""
import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path


def load(path: Path):
    for item in (path, path.parent):
        info = item.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or item.is_symlink():
            raise SystemExit(f"refusing non-root-owned or writable updater path: {item}")
    spec = importlib.util.spec_from_file_location("asr_candidate_updater", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--updater", type=Path,
                        default=Path("/usr/local/libexec/allscan-reimagined/asr-container-updater.py"))
    parser.add_argument("--version", required=True)
    parser.add_argument("--as-installed", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run as root")
    up = load(args.updater.resolve())
    if up.VERSION_RE.fullmatch(args.version) is None:
        raise SystemExit("invalid candidate version")
    if args.as_installed:
        up.HOST_DEST = args.updater.resolve().parent

    def candidate_check(web_container):
        installed = up.installed_version(web_container)
        return {"installedVersion": installed, "availableVersion": args.version,
                "updateAvailable": installed != args.version,
                "release": {"version": args.version, "sha256": "0" * 64, "url": "candidate"}}
    up.release_check = candidate_check
    try:
        with up.guard():
            if up.active_jobs():
                raise up.UpdateError("Another maintenance operation is running")
            result = up.preflight(include_release=True)
    except up.UpdateError as exc:
        print(json.dumps({"ok": False, "refused": str(exc)}, indent=2))
        return 1
    summary = {key: result.get(key) for key in ("ok", "installedVersion", "availableVersion",
                                                "updateMode", "publicAuthorityQualified")}
    summary["publicAuthorityQualified"] = summary["publicAuthorityQualified"] is True
    summary["asInstalled"] = args.as_installed
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
