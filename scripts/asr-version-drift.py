#!/usr/bin/env python3
"""Read-only ASR version and managed web asset drift audit (#132)."""
from __future__ import annotations

import argparse
import fcntl
import secrets
import sys
import time
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
import pwd
import grp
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


def trusted_config_owner(info, directory_info, expected_uid=0):
    """Settings saves atomically replace config.json as the installed web user.
    Only that named service account, in the root-owned ASR configuration
    directory's approved web group, may substitute for root ownership.
    Approval records and tickets never use this exception.
    """
    if directory_info.st_uid != expected_uid or directory_info.st_mode & 0o002:
        return False
    if info.st_uid == expected_uid:
        return True
    if expected_uid != 0:
        return False
    try:
        group = grp.getgrgid(directory_info.st_gid).gr_name
        if group not in {"www-data", "apache", "http"}:
            return False
        account = pwd.getpwnam(group)
        return (account.pw_uid != 0 and account.pw_uid == info.st_uid
                and account.pw_gid == directory_info.st_gid == info.st_gid)
    except KeyError:
        return False


def config_baseline_checks(config: Path, baseline: Path, expected_uid=0) -> list:
    """Compare a reviewed root-owned baseline; never enroll or rewrite automatically."""
    def row(ok, detail, action=""):
        return {"name": "managed-config", "ok": ok, "detail": detail, "action": action}
    try:
        directory = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)
            raw = review_read(directory, config.name, 4 * 1024 * 1024, expected_uid, allow_web=True)
        finally:
            os.close(directory)
        if not isinstance(json.loads(raw), dict):
            raise ValueError("invalid configuration")
    except BlockingIOError:
        return [{**row(False, "settings are being saved", "Wait for the next automatic report."), "state": "settings-save-in-progress"}]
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


# Explicit owner approval is deliberately separate from the automatic audit.
# The browser never receives the digest, configuration credentials or raw JSON.
# No approval changes the node settings or restarts a service.
def review_read(directory, name, limit, uid, private=False, allow_web=False):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), "rb") as handle:
        meta = os.fstat(handle.fileno())
        owner_ok = (trusted_config_owner(meta, os.fstat(directory), uid)
                    if allow_web and not private else meta.st_uid == uid)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not owner_ok
                or (stat.S_IMODE(meta.st_mode) != 0o600 if private else bool(meta.st_mode & 0o002))):
            raise ValueError("untrusted file")
        raw = handle.read(limit + 1)
        after = os.fstat(handle.fileno())
        if (len(raw) > limit or len(raw) != meta.st_size
                or (meta.st_mtime_ns, meta.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns)):
            raise ValueError("oversized or changed file")
        return raw


def review_write(directory, name, raw):
    temp = ".review-" + secrets.token_hex(16)
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def review_settings(config_dir, review_dir, helper, operation, request, now=None, uid=0):
    """Bound review to exact current bytes, previous approval, and one session."""
    if operation not in {"preview", "approve"}:
        raise ValueError("invalid operation")
    if not isinstance(request, dict):
        raise ValueError("invalid request")
    if set(request) != ({"session"} if operation == "preview" else {"session", "ticket", "confirm"}):
        raise ValueError("invalid request fields")
    session = request["session"]
    if not isinstance(session, str) or not re.fullmatch(r"[a-f0-9]{64}", session):
        raise ValueError("invalid session")
    now = time.time() if now is None else now
    # The ticket directory is independent from the group-writable configuration
    # directory and cannot be changed by the web server.
    review_dir.mkdir(mode=0o700, exist_ok=True)
    state_dir = os.open(review_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        meta = os.fstat(state_dir)
        if meta.st_uid != uid or stat.S_IMODE(meta.st_mode) != 0o700:
            raise ValueError("untrusted review directory")
        fcntl.flock(state_dir, fcntl.LOCK_EX)
        directory = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            meta = os.fstat(directory)
            if meta.st_uid != uid or meta.st_mode & 0o002:
                raise ValueError("untrusted configuration directory")
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raw = review_read(directory, "config.json", 4 * 1024 * 1024, uid, allow_web=True)
            config = json.loads(raw)
            if not isinstance(config, dict):
                raise ValueError("invalid settings")
            spec = importlib.util.spec_from_file_location("asr_config_review_layout", helper)
            if spec is None or spec.loader is None:
                raise ValueError("layout validation unavailable")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            config = module.strict_object(raw)
            primary, _, issues = module.node_layout(config)
            if issues:
                raise ValueError("invalid node assignments")
            digest = hashlib.sha256(raw).hexdigest()
            try:
                previous = review_read(directory, "health-config.sha256", 128, uid, private=True).decode("ascii").strip()
                if not re.fullmatch(r"[a-f0-9]{64}", previous):
                    raise ValueError("invalid previous approval")
            except FileNotFoundError:
                previous = None
            if operation == "preview":
                # A digest-only approval from an older release cannot produce a
                # historical diff. Show safe current settings, never guess.
                if previous == digest:
                    return {"ok": True, "alreadyApproved": True}
                modes = {"dmr", "ysf", "m17", "p25", "nxdn", "beacon", "zello", "echolink", "allstar", "asl", "net", "broadcastify"}
                bridges = [{"mode": b.get("mode", "").upper() if isinstance(b.get("mode"), str) and b["mode"].lower() in modes else "Other",
                            "node": str(module.node_number(b.get("node"))),
                            "managed": b.get("backendMode") == "managed",
                            "disconnected": b.get("manualDisconnect") is True}
                           for b in config.get("bridges", [])]
                if len(bridges) > 500:
                    raise ValueError("too many bridge entries")
                ticket = secrets.token_hex(32)
                review_write(state_dir, "pending.json", json.dumps({"ticket": ticket, "session": session,
                    "digest": digest, "previous": previous, "expires": now + 600}).encode())
                options = {label: config[key] for key, label in (
                    ("requireLogin", "Require sign-in"),
                    ("maintainFriendlyNames", "Maintain friendly node names"),
                    ("announceStartupBridgeSummary", "Announce bridges at startup"),
                    ("announceNoConnectedBridges", "Announce when no bridges are connected"),
                    ("lowPowerMode", "Low power mode")) if type(config.get(key)) is bool}
                return {"ok": True, "ticket": ticket, "firstApproval": previous is None,
                        "node": str(primary), "bridges": bridges, "options": options}
            if request.get("confirm") is not True or not isinstance(request.get("ticket"), str):
                raise ValueError("confirmation required")
            pending = json.loads(review_read(state_dir, "pending.json", 4096, uid, private=True))
            if (not secrets.compare_digest(pending["session"], session)
                    or not secrets.compare_digest(pending["ticket"], request["ticket"])
                    or pending["expires"] < now or pending["digest"] != digest or pending["previous"] != previous):
                raise ValueError("review expired or settings changed")
            # Only the protected approval record changes. A settings write that
            # occurs afterward will still be detected by the normal audit.
            review_write(directory, "health-config.sha256", (digest + "\n").encode())
            os.unlink("pending.json", dir_fd=state_dir)
            os.fsync(state_dir)
            return {"ok": True, "approved": True}
        finally:
            os.close(directory)
    finally:
        os.close(state_dir)


DRIFT_SERVICE = "allscan-reimagined-version-drift.service"


def refresh_report(runner=subprocess.run) -> bool:
    """Re-run the drift audit now so a new approval shows without waiting for
    the 30-minute timer. Uses the installed oneshot unit, so the report is
    written exactly as the timer writes it. Best effort: approval stands."""
    try:
        result = runner(["systemctl", "start", DRIFT_SERVICE], capture_output=True, text=True,
                        timeout=10, check=False)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def review_command(operation, runner=subprocess.run):
    try:
        if os.geteuid() != 0:
            raise ValueError("root required")
        raw = sys.stdin.buffer.read(4097)
        if len(raw) > 4096:
            raise ValueError("request too large")
        result = review_settings(Path("/etc/allscan-reimagined"), Path("/run/allscan-reimagined-config-review"),
                                 Path("/opt/allscan-reimagined/current/scripts/asr-config-export.py"),
                                 operation, json.loads(raw))
        if result.get("approved") is True or result.get("alreadyApproved") is True:
            result["refreshed"] = refresh_report(runner)
        print(json.dumps(result))
        return 0
    except (OSError, ValueError, KeyError, TypeError, ImportError, AttributeError):
        print(json.dumps({"ok": False, "error": "Settings could not be approved or reviewed. Open a fresh review; if the problem continues, contact your administrator."}))
        return 1


def main() -> int:
    if sys.argv[1:] == ["--review-preview"]:
        return review_command("preview")
    if sys.argv[1:] == ["--review-approve"]:
        return review_command("approve")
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
