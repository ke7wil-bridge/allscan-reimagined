#!/usr/bin/env python3
"""Read-only ASR version and managed web asset drift audit (#132)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[a-z]+\.[\d.]+)?$")
API_RE = re.compile(r"const\s+ASR_VERSION\s*=\s*['\"]([^'\"]+)['\"]")
# Installed builds reference assets under a base path (e.g. /asr/assets/...).
ASSET_RE = re.compile(r"""(?:src|href)=["'](?:\./|/(?:[^"'/]+/)*)?(assets/[^"']+)["']""")
# Timers ASR reapply installs and enables. A missing or disabled one is an
# incomplete upgrade or a runtime component that was removed (#132).
ASR_TIMERS = (
    "allscan-reimagined-node-diagnostics.timer",
    "allscan-reimagined-global-ban-expire.timer",
    "allscan-reimagined-post-reboot-health.timer",
    "allscan-reimagined-version-drift.timer",
)


def timer_checks(runner) -> list:
    """Report ASR timers that are missing or not enabled. Read-only."""
    out = []
    for unit in ASR_TIMERS:
        try:
            result = runner(["systemctl", "is-enabled", unit], capture_output=True, text=True,
                            timeout=5, check=False)
            state = (result.stdout or "").strip() or "unknown"
        except (OSError, subprocess.TimeoutExpired):
            state = "unavailable"
        ok = state == "enabled"
        out.append({"name": "runtime-timer", "ok": ok, "detail": f"{unit}: {state}",
                    "action": "" if ok else "Re-run ASR reapply to restore the timer; do not edit unit files by hand."})
    return out


def write_report(result: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".version-drift.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(result, handle, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def release_version(master: Path):
    """Release version from package.json when present (source tree), otherwise
    from the release's own server API (installed release layout)."""
    try:
        version = json.loads((master / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError, TypeError):
        try:
            match = API_RE.search((master / "server/asr-api.php").read_text(encoding="utf-8"))
            version = match.group(1) if match else None
        except OSError:
            version = None
    return version if isinstance(version, str) and VERSION_RE.fullmatch(version) else None


def config_baseline_checks(config: Path, baseline: Path, expected_uid=0) -> list:
    """Compare a reviewed root-owned baseline; never enroll or rewrite automatically."""
    def row(ok, detail, action=""):
        return {"name": "managed-config", "ok": ok, "detail": detail, "action": action}
    try:
        with os.fdopen(os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            meta = os.fstat(handle.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1
                    or meta.st_uid != expected_uid or meta.st_mode & 0o002):
                raise ValueError("unsafe configuration")
            raw = handle.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024 or not isinstance(json.loads(raw), dict):
            raise ValueError("invalid configuration")
    except (OSError, ValueError):
        return [row(False, "configuration missing, unsafe or invalid", "Review configuration and use supported backup recovery.")]
    try:
        with os.fdopen(os.open(baseline, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            meta = os.fstat(handle.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or
                    meta.st_uid != expected_uid or stat.S_IMODE(meta.st_mode) != 0o600):
                raise ValueError("unsafe baseline")
            expected = handle.read(128).decode("ascii").strip()
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ValueError("invalid baseline")
    except FileNotFoundError:
        return [{**row(False, "reviewed configuration baseline not enrolled",
                    "Administrator: review configuration and enroll its SHA-256; no automatic enrollment."), "state": "not-enrolled"}]
    except (OSError, ValueError):
        return [row(False, "configuration baseline unavailable or invalid", "Review private baseline metadata.")]
    ok = hashlib.sha256(raw).hexdigest() == expected
    return [row(ok, "reviewed configuration matches" if ok else "configuration differs from reviewed baseline",
                "" if ok else "Review intentional changes; use confirmed backup recovery if required. No automatic overwrite.")]


def saved_runtime_checks(config: Path, helper: Path, runner=subprocess.run, container="") -> list:
    """Compare reviewed saved node layout with actual app_rpt local nodes.
    Reuse the backup engine's strict node-layout and local-node parsers.
    Never load or restart any component.
    """
    def row(ok, detail, action=""):
        return {"name": "saved-runtime-nodes", "ok": ok, "detail": detail, "action": action}
    try:
        spec = importlib.util.spec_from_file_location("asr_drift_config_layout", helper)
        if spec is None or spec.loader is None:
            raise ValueError("layout helper unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with os.fdopen(os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o002:
                raise ValueError("unsafe config")
            data = handle.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise ValueError("oversized config")
        saved = json.loads(data)
        if not isinstance(saved, dict):
            raise ValueError("invalid config")
        primary, _, issues = module.node_layout(saved)
        if issues:
            return [row(False, "invalid or conflicting saved node assignments",
                        "Review node assignments in Settings; shared Net Bridge 1999 is allowed.")]
        expected = {primary}
        for bridge in saved.get("bridges", []):
            if bridge.get("backendMode") == "managed":
                expected.add(module.node_number(bridge["node"]))
        if container and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", container):
            raise ValueError("invalid container name")
        command = (["/usr/bin/docker", "exec", container] if container else []) + ["asterisk", "-rx", "rpt localnodes"]
        result = runner(command, capture_output=True, text=True, timeout=8, check=False)
        if result.returncode:
            raise ValueError("local nodes unavailable")
        actual = module.parse_local_nodes(result.stdout)
        missing = expected - actual
        return [row(not missing, "saved managed nodes match active local nodes" if not missing else
                    f"{len(missing)} saved managed node(s) not loaded",
                    "" if not missing else "Review bridge ownership and active runtime; do not restart automatically.")]
    except (OSError, ValueError, TypeError, KeyError, ImportError, AttributeError, subprocess.TimeoutExpired):
        return [row(False, "saved/active node evidence unavailable", "Review Asterisk and release helper availability.")]


def projection_checks(native: Path, preflight, installations=None, review_root=None) -> list:
    """Report optional ASRPlus integrity using the existing fail-closed preflight.
    Never enroll a digest, reconcile a projection, or expose private paths/hashes.
    Legacy compatible but unenrolled projections are not called reviewed.
    """
    installations = preflight.ISOLATED_APIS if installations is None else installations
    review_root = preflight.REVIEW_ROOT if review_root is None else review_root
    rows = []
    def present(path):
        try:
            path.lstat()
            return True
        except FileNotFoundError:
            return False
    for path, deny in installations:
        variant = preflight.VARIANTS[deny]
        action = "Review the approved downstream projection before using supported reapply; do not bypass the native hash guard."
        try:
            installed = present(path)
            enrolled = present(review_root / variant)
            if not installed and not enrolled:
                continue
            if not installed:
                ok, detail = False, "reviewed projection missing"
            elif preflight.isolated_native_api_problems(native, [(path, deny)], review_root, require_live=True):
                ok, detail = False, "projection stale, incompatible or not trusted"
            elif not enrolled:
                ok, detail = False, "legacy guard matches; reviewed projection not enrolled"
            else:
                ok, detail = True, "reviewed projection matches active native API"
        except (OSError, ValueError, KeyError, TypeError):
            ok, detail = False, "projection evidence unavailable"
        rows.append({"name": "asrplus-projection", "ok": ok,
                     "detail": f"{variant}: {detail}", "action": "" if ok else action,
                     **({"state": "not-enrolled"} if detail == "legacy guard matches; reviewed projection not enrolled" else {})})
    return rows


def installed_projection_checks(native: Path, helper: Path) -> list:
    try:
        spec = importlib.util.spec_from_file_location("asr_drift_projection_preflight", helper)
        if spec is None or spec.loader is None:
            raise ValueError("preflight unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return projection_checks(native, module)
    except (OSError, ValueError, ImportError, AttributeError):
        return [{"name": "asrplus-projection", "ok": False,
                 "detail": "projection preflight unavailable",
                 "action": "Review installed release integrity; do not bypass projection safeguards."}]


def audit(master: Path, web: Path, runner=None, config=None, baseline=None, runtime=False, container="") -> dict:
    checks = []
    def add(name: str, ok: bool, detail: str, action: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "action": action if not ok else ""})

    version = release_version(master)
    if version:
        add("installed-manifest", True, version, "")
    else:
        add("installed-manifest", False, "missing or invalid release version", "Review the installed release; do not overwrite custom files.")

    for label, path in (("master-api", master / "server/asr-api.php"), ("web-api", web / "asr-api.php")):
        try:
            match = API_RE.search(path.read_text(encoding="utf-8"))
            actual = match.group(1) if match else None
        except OSError:
            actual = None
        add(label, version is not None and actual == version,
            "version matches" if version is not None and actual == version else "missing or mismatched version",
            "Review deployment version and installation logs before any repair.")

    # Native API is installed byte-for-byte by reapply. Isolated ASRPlus
    # projections are separate paths with their own reviewed SHA guards.
    try:
        native_match = hashlib.sha256((master / "server/asr-api.php").read_bytes()).digest() == hashlib.sha256((web / "asr-api.php").read_bytes()).digest()
    except OSError:
        native_match = False
    add("native-api-content", native_match, "native API matches release" if native_match else "native API differs from release",
        "Review native API and isolated projection preflight before using supported reapply.")
    if config is not None and baseline is not None:
        checks.extend(config_baseline_checks(config, baseline))

    try:
        html = (web / "index.html").read_text(encoding="utf-8")
        assets = sorted(set(ASSET_RE.findall(html)))
        add("web-index", True, "index present", "")
        add("asset-references", bool(assets), f"{len(assets)} referenced assets",
            "Inspect index.html asset references.")
    except OSError:
        assets = []
        add("web-index", False, "index missing", "Check whether ASR is installed.")
    for asset in assets:
        rel = asset
        if ".." in Path(rel).parts or not rel.startswith("assets/"):
            add("asset-path", False, "unsafe asset reference", "Review index.html manually.")
            continue
        expected = master / "web" / rel
        installed = web / rel
        try:
            ok = expected.is_file() and installed.is_file() and hashlib.sha256(expected.read_bytes()).digest() == hashlib.sha256(installed.read_bytes()).digest()
        except OSError:
            ok = False
        add("asset-content", ok, rel if ok else f"missing or mismatched: {rel}",
            "Compare release assets and installed files; back up before any repair.")
    if runtime and config is not None:
        checks.extend(saved_runtime_checks(config, master / "scripts/asr-config-export.py",
                                          runner or subprocess.run, container))
    if runtime:
        checks.extend(installed_projection_checks(web / "asr-api.php", master / "scripts/asr-install-preflight.py"))
    if runner is not None:
        checks.extend(timer_checks(runner))
    return {"schema": 1, "checkedUtc": datetime.now(timezone.utc).isoformat(),
            "ok": bool(checks) and all(c["ok"] for c in checks),
            "checkedEpoch": int(datetime.now(timezone.utc).timestamp()),
            "scope": "read-only-version-web-assets-and-timers" if runner is not None else "read-only-version-and-web-assets",
            "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--master", type=Path, default=Path("/opt/allscan-reimagined/current"))
    parser.add_argument("--web", type=Path, default=Path("/var/www/html/asr"))
    parser.add_argument("--write", type=Path, help="also publish the JSON result to this path")
    parser.add_argument("--config", type=Path, default=Path("/etc/allscan-reimagined/config.json"))
    parser.add_argument("--baseline", type=Path, default=Path("/etc/allscan-reimagined/health-config.sha256"))
    parser.add_argument("--no-timers", action="store_true", help="skip systemd timer checks")
    parser.add_argument("--runtime", action="store_true", help="also compare configured and loaded node assignments")
    args = parser.parse_args()
    result = audit(args.master, args.web, None if args.no_timers else subprocess.run, args.config, args.baseline, args.runtime,
                   os.getenv("ASR_ASTERISK_LOG_CONTAINER", "").strip())
    if args.write:
        try:
            write_report(result, args.write)
        except OSError:
            print(json.dumps({"ok": False, "error": "could not write drift report"}))
            return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
