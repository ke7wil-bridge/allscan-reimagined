#!/usr/bin/env python3
"""#129 qualification must never infer PASS from readiness or a test archive."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

runner = Path(__file__).with_name("asr-release-qualification.py")
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    candidate = root / "candidate.tar.gz"
    candidate.write_bytes(b"synthetic fixture, never an installable release")
    for extra in ([], ["--execute"]):
        output = root / ("execute.json" if extra else "plan.json")
        result = subprocess.run([sys.executable, str(runner), "--candidate",
            str(candidate), "--output", str(output), *extra],
            capture_output=True, text=True, timeout=45)
        assert result.returncode != 0, result.stdout
        report = json.loads(output.read_text())
        assert report["releaseQualified"] is False
        assert report["publicationApproved"] is False
        assert len(report["checks"]) >= 9
        assert all(c["status"] == "NOT_TESTED" for c in report["checks"])
        assert report["sha256"]
        assert report["blocking"]
    # Repeated runs must replace, not append to, a complete JSON report.
    repeated = root / "plan.json"
    repeated.write_text("stale report contents")
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(candidate),
        "--output", str(repeated)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    assert json.loads(repeated.read_text())["publicationApproved"] is False
    assert not list(root.glob(".asr-129-*.json")), "temporary report leaked"
    # Missing candidates must never receive a digest or test PASS.
    missing = root / "missing.tar.gz"
    missing_output = root / "missing.json"
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(missing),
        "--output", str(missing_output)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    missing_report = json.loads(missing_output.read_text())
    assert missing_report["sha256"] is None
    assert missing_report["releaseQualified"] is False
    assert all(c["status"] == "NOT_TESTED" for c in missing_report["checks"])
    # A report path aliasing the candidate must not modify the archive.
    original = candidate.read_bytes()
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(candidate),
        "--output", str(candidate)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    assert candidate.read_bytes() == original
    # Reject a symlink report destination without altering its target.
    protected_report = root / "protected.json"
    protected_report.write_text("protected")
    linked_report = root / "linked-report.json"
    linked_report.symlink_to(protected_report)
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(candidate),
        "--output", str(linked_report)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    assert protected_report.read_text() == "protected"
    assert linked_report.is_symlink()
    # Recorded evidence may describe observed results, but can never grant
    # release qualification or publication approval by itself.
    evidence = root / "evidence.json"
    evidence.write_text(json.dumps({"checks": [
        {"name": "dashboard-desktop", "status": "PASS",
         "evidence": "node dashboard self-test exited 0"},
        {"name": "target-version-8.6.1", "status": "FAIL",
         "evidence": "fixture packages a different version"},
        {"name": "protocol-zello", "status": "NOT_TESTED", "evidence": None},
    ]}))
    evidence_output = root / "evidence-report.json"
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(candidate),
        "--output", str(evidence_output), "--evidence", str(evidence)],
        capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    evidence_report = json.loads(evidence_output.read_text())
    recorded = {check["name"]: check for check in evidence_report["checks"]}
    assert recorded["dashboard-desktop"]["status"] == "PASS"
    assert recorded["target-version-8.6.1"]["status"] == "FAIL"
    assert recorded["protocol-zello"]["status"] == "NOT_TESTED"
    assert any("target-version-8.6.1" in item for item in evidence_report["blocking"])
    assert evidence_report["releaseQualified"] is False
    assert evidence_report["publicationApproved"] is False
    invalid_evidence = root / "invalid-evidence.json"
    invalid_evidence.write_text(json.dumps({"checks": [
        {"name": "not-a-real-gate", "status": "PASS", "evidence": "no"},
    ]}))
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(candidate),
        "--output", str(root / "invalid-evidence-report.json"),
        "--evidence", str(invalid_evidence)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    assert not (root / "invalid-evidence-report.json").exists()
    # An output alias reached through a symlink parent must not clobber the archive.
    linked_dir = root / "linked-directory"
    linked_dir.symlink_to(root, target_is_directory=True)
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(candidate),
        "--output", str(linked_dir / candidate.name)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    assert candidate.read_bytes() == original
    linked = root / "symlink.tar.gz"
    linked.symlink_to(candidate)
    output = root / "symlink.json"
    result = subprocess.run([sys.executable, str(runner), "--candidate", str(linked),
        "--output", str(output)], capture_output=True, text=True, timeout=45)
    assert result.returncode != 0
    report = json.loads(output.read_text())
    assert report["sha256"] is None
    assert any("invalid local release" in x for x in report["blocking"])
print("Disposable guest qualification fail-closed contract: PASS")
