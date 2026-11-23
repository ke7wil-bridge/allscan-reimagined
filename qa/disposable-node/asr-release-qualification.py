#!/usr/bin/env python3
"""#129: fail-closed disposable guest release qualification plan and results.

No guest mutation occurs without --execute. This tool never publishes/releases.
"""
from __future__ import annotations
import argparse
import datetime as dt
import hashlib
import json
import os
import tempfile
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "qa/disposable-node/asr-qa-gate.py"
CHECKS = (
    "clean-install-debian12-asl3", "required-dependencies",
    "filesystem-permissions", "systemd-services", "installation-completes",
    "upgrade-from-8.5.1", "upgrade-from-8.6", "upgrade-167-regression",
    "config-preserved", "credentials-preserved", "bridges-preserved",
    "outdated-frontend-assets-absent", "services-after-upgrade",
    "injected-failure-rollback", "reboot-service-health",
    "protocol-dmr", "protocol-ysf", "protocol-p25", "protocol-nxdn",
    "protocol-m17", "protocol-zello", "m17-talker-attribution-134",
    "idle-session-recovery-192", "dashboard-desktop", "dashboard-mobile",
    "dashboard-themes", "dashboard-shared-menu", "dashboard-bridge-controls",
    "dashboard-settings-persistence", "dashboard-status-reporting",
    "dashboard-auth-gate", "low-memory", "apache-resource-limits",
    "excessive-cpu", "resource-warnings", "asterisk-responsive",
    "target-version-8.6.1", "package-frontend-version-match", "asset-manifests",
    "required-runtime-files", "installer-release-consistency",
    "mixed-version-prevention", "retired-urf-absence",
    "critical-failure-publication-block", "publish-does-not-deploy-production",
)
def command(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, timeout=30, check=False)

def readiness() -> dict:
    result = command(sys.executable, str(GATE))
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"ready": False, "error": "host-readiness-unavailable"}
    return {"ready": result.returncode == 0 and payload.get("ready") is True,
            "checks": payload.get("checks", [])}

def candidate_digest(candidate: Path) -> str | None:
    if candidate.is_symlink() or not candidate.is_file() or not candidate.name.endswith(".tar.gz"):
        return None
    hasher = hashlib.sha256()
    with candidate.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def recorded_evidence(path: Path | None) -> dict[str, dict]:
    if path is None:
        return {}
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise SystemExit("invalid recorded evidence file")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"invalid recorded evidence JSON: {error}") from error
    if not isinstance(payload, dict) or set(payload) != {"checks"} or not isinstance(payload["checks"], list):
        raise SystemExit("recorded evidence must contain only a checks list")
    evidence: dict[str, dict] = {}
    for item in payload["checks"]:
        if not isinstance(item, dict) or set(item) != {"name", "status", "evidence"}:
            raise SystemExit("invalid recorded evidence entry")
        name, status, detail = item["name"], item["status"], item["evidence"]
        if name not in CHECKS or name in evidence:
            raise SystemExit(f"unknown or duplicate recorded check: {name}")
        if status not in {"PASS", "FAIL", "NOT_TESTED"}:
            raise SystemExit(f"invalid status for {name}: {status}")
        if status != "NOT_TESTED" and (not isinstance(detail, str) or not detail.strip()):
            raise SystemExit(f"PASS/FAIL evidence is required for {name}")
        if detail is not None and not isinstance(detail, str):
            raise SystemExit(f"invalid evidence for {name}")
        evidence[name] = {"status": status, "evidence": detail}
    return evidence


def make_report(candidate: Path, host: dict, evidence: dict[str, dict] | None = None) -> dict:
    digest = candidate_digest(candidate)
    evidence = evidence or {}
    return {
        "schema": 1, "issue": 129,
        "generatedUtc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "candidate": candidate.name, "sha256": digest,
        "host": host, "releaseQualified": False, "publicationApproved": False,
        "checks": [{"name": name, **evidence.get(name, {"status": "NOT_TESTED", "evidence": None})}
                   for name in CHECKS],
        "blocking": ["guest qualification has not executed", "owner publication approval required"],
    }

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", type=Path, required=True, help="Local release tar.gz")
    parser.add_argument("--output", type=Path, required=True, help="JSON report outside guest")
    parser.add_argument("--evidence", type=Path,
                        help="Recorded PASS/FAIL/NOT_TESTED results; never grants approval")
    parser.add_argument("--execute", action="store_true", help="Reserved for guest test runner")
    args = parser.parse_args()
    # A report path must never overwrite the supplied candidate or an alias.
    if args.output.resolve() == args.candidate.resolve():
        raise SystemExit("refusing report destination identical to release candidate")
    host = readiness()
    report = make_report(args.candidate, host, recorded_evidence(args.evidence))
    failed = [check["name"] for check in report["checks"] if check["status"] == "FAIL"]
    if failed:
        report["blocking"].append("recorded check failures: " + ", ".join(failed))
    if report["sha256"] is None:
        report["blocking"].append("missing or invalid local release candidate")
    if not host["ready"]:
        report["blocking"].append("isolated disposable ASL3 guest not ready")
    if args.execute:
        report["blocking"].append("guest execution not implemented: refuse to claim PASS")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.is_symlink():
        raise SystemExit("refusing symlink report")
    # Atomically replace the report; avoid partial JSON after interruption.
    payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
    fd, staged = tempfile.mkstemp(prefix=".asr-129-", suffix=".json", dir=args.output.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, args.output)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)
    print(json.dumps({"releaseQualified": False, "report": str(args.output),
                      "blocking": report["blocking"]}))
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
