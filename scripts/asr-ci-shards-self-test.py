#!/usr/bin/env python3
"""Fail closed if the local and CI release gates lose a required shard."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = (ROOT / "build-release.sh").read_text()
WORKFLOW = (ROOT / ".github/workflows/release-gate.yml").read_text()
RESPONSIVE = (ROOT / "scripts/asr-384-responsive-connections-browser-self-test.mjs").read_text()


def check_wiring():
    declared = re.findall(r"(?m)^run_([a-z]+)\(\) \($", BUILD)
    local = re.search(r"(?ms)^run_all_source_tests\(\) \{\n(.*?)^\}", BUILD)
    assert local and declared
    assert re.findall(r"(?m)^  run_([a-z]+)$", local[1]) == declared
    assert len(declared) == len(set(declared))
    assert declared == ["core", "dashboard", "favorites", "bridge", "misc", "commands", "responsive", "php"]

    matrix = re.search(r"(?ms)^      matrix:\n        group:\n(.*?)^    steps:", WORKFLOW)
    assert matrix
    shards = re.findall(r"(?m)^          - ([a-z0-9-]+)$", matrix[1])
    expected = [name for name in declared if name != "responsive"] + [f"responsive-{i}" for i in range(5)]
    assert sorted(shards) == sorted(expected), (shards, expected)
    assert len(shards) == len(set(shards))
    for name in declared:
        if name != "responsive":
            assert f"{name}) run_{name} ;;" in BUILD
    assert "|".join(f"responsive-{i}" for i in range(5)) + ")" in BUILD
    assert 'run_responsive "${GROUP#responsive-}"' in BUILD
    assert '--ci-theme "$1"' in BUILD
    assert "themes.filter((_,i)=>i===Number(args[1])):themes" in RESPONSIVE
    assert "[320,360,390,412,430,768,850,851,1024,1440,1920,2560]" in RESPONSIVE
    assert "args[1],/^[0-4]$/" in RESPONSIVE
    assert "unset ASR_SORT_SMOKE ASR_TOUCH_TEST" in BUILD

    # The required branch protection check is the final package job, not one
    # particular matrix cell. A skipped/failed/cancelled dependency cannot pass.
    assert "    needs: [approval, regression]" in WORKFLOW
    assert '    if: ${{ always() }}' in WORKFLOW
    assert "    needs: approval" in WORKFLOW
    assert "      fail-fast: false" in WORKFLOW
    assert "continue-on-error:" not in WORKFLOW
    assert 'run: ./build-release.sh --ci-group "$ASR_CI_GROUP"' in WORKFLOW
    gate = WORKFLOW.split("  build-and-test:", 1)[1]
    ordered = [
        'test "$ASR_CI_APPROVAL_RESULT" = success',
        'test "$ASR_CI_REGRESSION_RESULT" = success',
        'Verify owner approval for changes to locked criteria',
        'run: ./build-release.sh --ci-package',
        'sha256sum --check *.tar.gz.sha256',
        'actions/upload-artifact@b7c566a772e6b6bfb58ed0dc250532a479d7789f # v6',
        'name: release-candidate-${{ github.sha }}',
    ]
    positions = [gate.index(item) for item in ordered]
    assert positions == sorted(positions)
    assert 'ASR_CI_APPROVAL_RESULT: ${{ needs.approval.result }}' in gate
    assert 'ASR_CI_REGRESSION_RESULT: ${{ needs.regression.result }}' in gate
    assert "test \"$GITHUB_REF\" = refs/heads/main" in WORKFLOW
    assert WORKFLOW.count('git show "$BASE_SHA:scripts/asr-design-lock-approval.py"') == 2


def check_refusals():
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    keys = ("GITHUB_ACTIONS", "GITHUB_JOB", "GITHUB_SHA", "ASR_CI_APPROVAL_RESULT", "ASR_CI_REGRESSION_RESULT")
    base = {k: v for k, v in os.environ.items() if k not in keys}
    ci = dict(base, GITHUB_ACTIONS="true", GITHUB_JOB="build-and-test", GITHUB_SHA=head)
    cases = [(base, "CI release modes require the exact GitHub checkout.")]
    # Never invoke the success branch: only verify fail-closed behavior.
    for status in ("failure", "cancelled", "skipped", ""):
        for a, r in ((status, "success"), ("success", status)):
            cases.append((dict(ci, ASR_CI_APPROVAL_RESULT=a, ASR_CI_REGRESSION_RESULT=r),
                          "Required approval and all regression jobs must pass before packaging."))
    cases.append((dict(ci, GITHUB_SHA="0" * 40), "CI release modes require the exact GitHub checkout."))
    for env, expected in cases:
        result = subprocess.run(["bash", str(ROOT / "build-release.sh"), "--ci-package"],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 2 and expected in result.stderr, (result.returncode, result.stderr)
    print(f"CI packaging refusal: {len(cases)} negative cases PASS")
    # A deliberately failing test must propagate through the timing wrapper
    # and stop a set -e gate before a later command can execute.
    for shell in ("bash", "sh"):
        result = subprocess.run([shell, "-ec", '. ./scripts/asr-ci-timing.sh; python3 -c "raise AssertionError(\'CI failure probe\')"; echo UNREACHABLE'],
                                cwd=ROOT, env=base, capture_output=True, text=True, timeout=10)
        assert result.returncode != 0 and "result=1" in result.stderr and "UNREACHABLE" not in result.stdout
    print("Deliberate assertion failure propagates through Bash and POSIX timing gates: PASS")



if __name__ == "__main__":
    check_wiring()
    check_refusals()
    print("CI shard coverage and release dependency guard: PASS")
