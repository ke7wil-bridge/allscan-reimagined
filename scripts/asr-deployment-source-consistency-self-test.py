#!/usr/bin/env python3
"""Verify API/ASTAPI source authority across native and layered deployments."""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRITICAL_COMPAT = (
	"astapi/asrAmiGuard.php",
	"astapi/cmd.php",
    "astapi/server.php",
    "astapi/asrTalkerIdentity.php",
    "include/asrRuntime.php",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require_equal(left: Path, right: Path) -> None:
    if left.read_bytes() != right.read_bytes():
        raise RuntimeError(f"authoritative source copies differ: {left.relative_to(ROOT)} != {right.relative_to(ROOT)}")


def docker_bytes(container: str, path: str) -> bytes:
    result = subprocess.run(
        ["docker", "exec", container, "cat", path],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise RuntimeError(f"cannot read {path} in {container}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def static_checks() -> None:
    require_equal(ROOT / "asr-api.php", ROOT / "server/asr-api.php")
    v103 = ROOT / "compat/allscan-v1.03"
    v103_files = {path.relative_to(v103) for path in v103.rglob("*") if path.is_file()}
    for version in ("v1.04", "v1.05"):
        compat = ROOT / f"compat/allscan-{version}"
        compat_files = {path.relative_to(compat) for path in compat.rglob("*") if path.is_file()}
        # v1.05 carries the authenticated network lookup endpoints and its
        # matching Lookup page. The shared baseline remains byte-identical.
        lookup_additions = {Path("lookup/network-graph.php"), Path("lookup/node-info.php")} if version == "v1.05" else set()
        if v103_files != compat_files - lookup_additions:
            raise RuntimeError(f"AllScan {version} compatibility layer file set diverges from v1.03")
        allowed_variants = {Path("include/common.php")}
        if version == "v1.05":
            allowed_variants.add(Path("lookup/index.php"))
        for relative in v103_files - allowed_variants:
            require_equal(v103 / relative, compat / relative)
        common = (compat / "include/common.php").read_text()
        if common.replace(f'$AllScanVersion = "{version}";', '$AllScanVersion = "v1.03";', 1) \
                != (v103 / "include/common.php").read_text():
            raise RuntimeError(f"AllScan {version} common.php differs beyond the qualified backend version")
    v106 = ROOT / "compat/allscan-v1.06"
    v106_files = {path.relative_to(v106) for path in v106.rglob("*") if path.is_file()}
    lookup_additions = {Path("lookup/network-graph.php"), Path("lookup/node-info.php")}
    v106_scheduler_files = {Path("include/scheduleUtils.php"), Path("_tools/runSchedule.php")}
    if v103_files != v106_files - lookup_additions - v106_scheduler_files or not v106_scheduler_files <= v106_files:
        raise RuntimeError("AllScan v1.06 compatibility layer file set diverges from v1.03")
    for relative in v103_files - {
        Path("include/common.php"), Path("include/CfgModel.php"), Path("astapi/server.php"),
        Path("lookup/index.php"), Path("asr-settings/settings-controller.php"),
    }:
        require_equal(ROOT / "compat/allscan-v1.05" / relative, v106 / relative)
    for relative in lookup_additions | {Path("lookup/index.php")} :
        require_equal(ROOT / "compat/allscan-v1.05" / relative, v106 / relative)
    v106_cfg = (v106 / "include/CfgModel.php").read_text()
    v106_server = (v106 / "astapi/server.php").read_text()
    if "define('schedulerEnabled', 14);" not in v106_cfg or "define('showcmdbuttons', 15);" not in v106_cfg:
        raise RuntimeError("AllScan v1.06 config IDs are not isolated")
    if "checkScheduleActivity();" not in v106_server or "scheduleUtils.php" not in v106_server:
        raise RuntimeError("AllScan v1.06 native scheduler SSE is not integrated")
    v107 = ROOT / "compat/allscan-v1.07"
    v107_files = {path.relative_to(v107) for path in v107.rglob("*") if path.is_file()}
    if v107_files != v106_files:
        raise RuntimeError("AllScan v1.07 overlay file set differs from v1.06")
    for relative in v106_files - {Path("include/common.php")}:
        require_equal(v106 / relative, v107 / relative)
    if (v107 / "include/common.php").read_text().replace(
        '$AllScanVersion = "v1.07";', '$AllScanVersion = "v1.06";', 1
    ) != (v106 / "include/common.php").read_text():
        raise RuntimeError("AllScan v1.07 common.php differs beyond version")
    for version in ("v1.08", "v1.09"):
        compat = ROOT / f"compat/allscan-{version}"
        if {p.relative_to(compat) for p in compat.rglob("*") if p.is_file()} != v107_files:
            raise RuntimeError(f"AllScan {version} overlay file set differs from v1.07")
        for relative in v107_files - {Path("include/common.php")}:
            require_equal(v107 / relative, compat / relative)
        common = (compat / "include/common.php").read_text()
        prefix, helper = common.split("\nfunction secsToTimeUnits(", 1)
        if prefix.replace(f'$AllScanVersion = "{version}";', '$AllScanVersion = "v1.07";', 1) != (v107 / "include/common.php").read_text() or "return $secs . 's';" not in helper:
            raise RuntimeError(f"AllScan {version} overlay lost ASR common or upstream Keyed helper")
    v109 = ROOT / "compat/allscan-v1.09"
    v110 = ROOT / "compat/allscan-v1.10"
    if {p.relative_to(v110) for p in v110.rglob("*") if p.is_file()} != v107_files:
        raise RuntimeError("AllScan v1.10 overlay file set differs from v1.09")
    for relative in v107_files - {Path("include/common.php")}:
        require_equal(v109 / relative, v110 / relative)
    common109 = (v109 / "include/common.php").read_text()
    common110 = (v110 / "include/common.php").read_text()
    expected110 = common109.replace('$AllScanVersion = "v1.09";', '$AllScanVersion = "v1.10";', 1).replace(
        'function htmlInit($title) {\n\tglobal $html, $urlbase;',
        'function htmlInit($title) {\n\tglobal $html, $urlbase, $AllScanVersion;', 1
    ).replace(
        r'<script src=\"$urlbase/js/main.js\"></script>',
        r'<script src=\"$urlbase/js/common.js?v=$AllScanVersion\"></script>" . NL' + '\n\t\t.\t"' +
        r'<script src=\"$urlbase/js/main.js?v=$AllScanVersion\"></script>', 1
    )
    if common110 != expected110:
        raise RuntimeError("AllScan v1.10 overlay lost ASR common or upstream shared script initialization")
    v111 = ROOT / "compat/allscan-v1.11"
    if {p.relative_to(v111) for p in v111.rglob("*") if p.is_file()} != v107_files:
        raise RuntimeError("AllScan v1.11 overlay file set differs from v1.10")
    for relative in v107_files - {Path("include/common.php")}:
        require_equal(v110 / relative, v111 / relative)
    if (v111 / "include/common.php").read_text() != common110.replace(
        '$AllScanVersion = "v1.10";', '$AllScanVersion = "v1.11";', 1
    ):
        raise RuntimeError("AllScan v1.11 common.php differs beyond version")
    v112 = ROOT / "compat/allscan-v1.12"
    if {p.relative_to(v112) for p in v112.rglob("*") if p.is_file()} != v107_files:
        raise RuntimeError("AllScan v1.12 overlay file set differs from v1.11")
    for relative in v107_files - {Path("include/common.php")}:
        require_equal(v111 / relative, v112 / relative)
    if (v112 / "include/common.php").read_text() != (v111 / "include/common.php").read_text().replace(
        '$AllScanVersion = "v1.11";', '$AllScanVersion = "v1.12";', 1
    ):
        raise RuntimeError("AllScan v1.12 common.php differs beyond version")
    # Preserve the official Favorites presentation helper and sorting JS.
    if (v112 / "include/favsUtils.php").exists() or (v112 / "js/main.js").exists():
        raise RuntimeError("AllScan v1.12 overlay overrides upstream Favorites changes")
    for relative in CRITICAL_COMPAT:
        for version in ("v1.03", "v1.04", "v1.05"):
            require_equal(ROOT / "compat/allscan-v1.02" / relative,
                          ROOT / f"compat/allscan-{version}" / relative)
    entrypoint = (ROOT / "docker/layered-entrypoint.sh").read_text()
    reapply = (ROOT / "scripts/asr-reapply.sh").read_text()
    if 'COMPAT_DIR="/opt/asr-source/compat/allscan-${BACKEND_VERSION:-unknown}"' not in entrypoint:
        raise RuntimeError("layered entrypoint does not select an exact detected compatibility version")
    if "compat/allscan-v1.02/\" \"$ASR_DIR" in entrypoint:
        raise RuntimeError("layered entrypoint can still hard-code the v1.02 compatibility tree")
    if 'git -C "$UPSTREAM_CACHE" fetch --depth 1 origin "$ALLSCAN_REPO_REF"' not in entrypoint:
        raise RuntimeError("layered entrypoint cannot fetch an immutable upstream AllScan commit")
    if 'git clone --depth 1 --branch "$ALLSCAN_REPO_REF"' in entrypoint:
        raise RuntimeError("layered entrypoint still treats every upstream ref as a branch name")
    for runtime_name in ("bridge-live.json", "zello-talkers.json", "zello-relay.json"):
        if f"--exclude={runtime_name}" not in entrypoint:
            raise RuntimeError(f"layered recreation can delete persistent runtime state: {runtime_name}")
    if 'compat_dir="$MASTER_DIR/compat/allscan-${backend_version:-unknown}"' not in reapply:
        raise RuntimeError("native reapply does not select an exact detected compatibility version")
    for version in ("v1.02", "v1.03", "v1.04", "v1.05", "v1.06", "v1.07", "v1.08", "v1.09", "v1.10", "v1.11", "v1.12"):
        source = ROOT / f"compat/allscan-{version}/astapi/server.php"
        text = source.read_text()
        if "asrSanitizeTalkerFeed($payload['current']" not in text:
            raise RuntimeError(f"{source.relative_to(ROOT)} does not sanitize shared ASTAPI cache output")


def live_checks(container: str) -> None:
    common = docker_bytes(container, "/var/www/html/allscan/include/common.php").decode(errors="replace")
    match = re.search(r'^\$AllScanVersion = "([^"]+)";', common, re.MULTILINE)
    if not match:
        raise RuntimeError("live stock AllScan version is unavailable")
    version = match.group(1)
    compat = ROOT / f"compat/allscan-{version}"
    if not compat.is_dir():
        raise RuntimeError(f"repository has no exact compatibility layer for live AllScan {version}")

    expected_api = (ROOT / "asr-api.php").read_bytes()
    for path in ("/opt/asr-source/asr-api.php", "/var/www/html/asr/asr-api.php"):
        actual = docker_bytes(container, path)
        if digest(actual) != digest(expected_api):
            raise RuntimeError(f"live API source diverges at {path}")
    for relative in CRITICAL_COMPAT:
        expected = (compat / relative).read_bytes()
        for prefix in (f"/opt/asr-source/compat/allscan-{version}", "/var/www/html/asr"):
            path = f"{prefix}/{relative}"
            actual = docker_bytes(container, path)
            if digest(actual) != digest(expected):
                raise RuntimeError(f"live compatibility source diverges at {path}")
    print(f"PASS: live API/ASTAPI matches repository compatibility layer {version}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--container", default="allscan-reimagined-layered-allscan-1")
    args = parser.parse_args()
    static_checks()
    print("PASS: repository deployment source authority")
    if args.live:
        live_checks(args.container)


if __name__ == "__main__":
    main()
