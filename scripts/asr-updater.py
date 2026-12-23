#!/usr/bin/env python3
"""Fixed-operation, root-owned ASR update worker. No caller-supplied paths or URLs."""

from __future__ import annotations

import base64
import datetime as dt
import fcntl
import grp
import hashlib
import http.client
import importlib.util
import json
import os
import stat
from pathlib import Path, PurePosixPath
import re
import secrets
import signal
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

RELEASE_ROOT = Path("/opt/allscan-reimagined/current")
WEB_ROOT = Path("/var/www/html" if Path("/var/www/html/allscan").is_dir() else "/srv/http")
JOB_ROOT = Path("/run/allscan-reimagined/update-jobs")
PERSIST_ROOT = Path("/var/lib/allscan-reimagined/update-jobs")
GATE = Path("/run/lock/allscan-reimagined-updater.lock")
INSTALL_LOCK = Path("/run/lock/allscan-reimagined-rollback.lock")
ROLLBACK_JOBS = Path("/run/allscan-reimagined/rollback-jobs")
BACKUPS = Path("/root/allscan-reimagined-backups")
WORK_ROOT = Path("/var/lib/allscan-reimagined")
API = "https://api.github.com/repos/ke7wil-bridge/allscan-reimagined/releases?per_page=20"
JOB_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)\.[0-9]+(?:\.[0-9]+)*)?$")
SHA_RE = re.compile(r"^[a-f0-9]{64}$")
STOCK_VERSION_RE = re.compile(r"^v([0-9]+)\.([0-9]+)$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
STATES = {"queued", "preflight", "downloading", "verifying", "staging",
          "backup", "installing", "health", "restoring", "complete", "failed"}
MAX_ARCHIVE = 256 * 1024 * 1024
MAX_EXPANDED = 768 * 1024 * 1024
# Public keys that may sign the .tar.gz.sha256 release asset. The canonical
# copies are release-signing/*.pub.pem in the repository, sorted by file name;
# the updater self-test keeps this tuple and bootstrap.sh identical to them.
# A signature valid under any listed key is accepted, which allows rotation.
RELEASE_SIGNING_KEYS: tuple[str, ...] = (
    """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA34/naocDD/52B8Z/0FwDVIKxrKtFonmGFmnw1mwFRgc=
-----END PUBLIC KEY-----
""",
)
SIGNATURE_SIZE = 64
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
UNSIGNED_RELEASE = "This update isn't signed by the ASR release key."
NO_RELEASE_KEY = "No valid ASR release key is installed, so this update can't be checked."
OPENSSL_TOO_OLD = "This system's OpenSSL can't check ASR release signatures; OpenSSL 3.0 or newer is required."


class UpdateError(Exception):
    pass


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def owned_jobs() -> None:
    group = next((grp.getgrnam(g).gr_gid for g in ("www-data", "apache", "http")
                  if group_exists(g)), -1)
    JOB_ROOT.mkdir(mode=0o750, parents=True, exist_ok=True)
    meta = JOB_ROOT.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != 0:
        raise UpdateError("Update status directory is not root-owned")
    os.chmod(JOB_ROOT, 0o750)
    if group >= 0:
        os.chown(JOB_ROOT, 0, group)
    PERSIST_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    persistent = PERSIST_ROOT.lstat()
    if not stat.S_ISDIR(persistent.st_mode) or persistent.st_uid != 0:
        raise UpdateError("Persistent update journal is not root-owned")
    os.chmod(PERSIST_ROOT, 0o700)


def group_exists(name: str) -> bool:
    try:
        grp.getgrnam(name)
        return True
    except KeyError:
        return False


def status(job: str, state: str, **extra: object) -> dict:
    if not JOB_RE.fullmatch(job) or state not in STATES:
        raise UpdateError("Invalid job state")
    # Explicit allowlist: never serialize subprocess output, paths, or config.
    data = {"ok": state != "failed", "jobId": job, "state": state, "updatedAt": now()}
    for key in ("currentVersion", "availableVersion", "message", "failureReason",
                "restoration", "manualInterventionRequired", "offer"):
        if key in extra:
            value = extra[key]
            if key.endswith("Version") and (not isinstance(value, str) or not VERSION_RE.fullmatch(value)):
                raise UpdateError("Invalid version in status")
            if key == "message" and value not in MESSAGES:
                raise UpdateError("Invalid status message")
            if key == "failureReason" and (not isinstance(value, str) or not value
                                            or len(value) > 240 or "\n" in value):
                raise UpdateError("Invalid failure reason")
            if key == "restoration" and value not in {"not_needed", "succeeded", "failed"}:
                raise UpdateError("Invalid restoration status")
            if key == "manualInterventionRequired" and not isinstance(value, bool):
                raise UpdateError("Invalid intervention status")
            if key == "offer":
                value = validate_offer(value)
            data[key] = value
    path = JOB_ROOT / (job + ".json")
    fd, temp = tempfile.mkstemp(prefix=".update-", dir=JOB_ROOT)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, 0o640)
        if group_exists("www-data"):
            os.chown(temp, 0, grp.getgrnam("www-data").gr_gid)
        elif group_exists("apache"):
            os.chown(temp, 0, grp.getgrnam("apache").gr_gid)
        elif group_exists("http"):
            os.chown(temp, 0, grp.getgrnam("http").gr_gid)
        os.replace(temp, path)
        journal = PERSIST_ROOT / (job + ".json")
        saved_fd, saved_temp = tempfile.mkstemp(prefix=".update-", dir=PERSIST_ROOT)
        try:
            with os.fdopen(saved_fd, "w") as handle:
                json.dump(data, handle)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(saved_temp, 0o600)
            os.replace(saved_temp, journal)
        finally:
            Path(saved_temp).unlink(missing_ok=True)
    finally:
        Path(temp).unlink(missing_ok=True)
    return data


MESSAGES = {
    "Update complete.", "Update failed; previous installation restored.",
    "Update failed; recovery needs attention.", "Update could not start.",
}

SENSITIVE_RE = re.compile(
    r"(?i)(password|passwd|token|secret|api[-_]?key|authorization|cookie)"
    r"(\s*[:=]\s*|\s+)([^\s,;]+)"
)


def redact_line(value: str) -> str:
    """Return one printable diagnostic line with common secret forms removed."""
    value = "".join(char if char.isprintable() else " " for char in value)
    if re.search(r"(?i)\b(password|passwd|token|secret|api[-_ ]?key|authorization|cookie|bearer)\b", value) \
            or "PRIVATE KEY" in value.upper():
        return "[redacted]"
    value = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer [redacted]", value)
    value = re.sub(r"(https?://)[^/@\s:]+:[^/@\s]+@", r"\1[redacted]@", value)
    value = SENSITIVE_RE.sub(lambda match: match.group(1) + match.group(2) + "[redacted]", value)
    return value.strip()[:300]


def installer_failure_reason(job: str) -> str:
    path = PERSIST_ROOT / (job + ".log")
    try:
        lines = path.read_text(errors="replace").splitlines()[-500:]
    except OSError:
        return "The installer exited before completing the update."
    for line in reversed(lines):
        if line.startswith("ERROR: "):
            reason = redact_line(line[7:])
            if reason:
                return reason[:240]
    return "The installer exited before completing the update."


def safe_failure_reason(error: Exception, job: str) -> str:
    if isinstance(error, UpdateError):
        if str(error) == "Installer failed":
            return installer_failure_reason(job)
        known = {
            "Release checksum mismatch": "The downloaded release failed checksum verification.",
            UNSIGNED_RELEASE: UNSIGNED_RELEASE,
            NO_RELEASE_KEY: NO_RELEASE_KEY,
            OPENSSL_TOO_OLD: OPENSSL_TOO_OLD,
            "Update offer changed; check again before installing": "The offered version or package changed. Check for updates again before installing.",
            "Installed application health check failed": "The installed application failed its health check.",
            "Installed stock AllScan version is unavailable": "The installed AllScan version could not be verified.",
            "Release would downgrade stock AllScan": "The release would downgrade the installed AllScan version.",
            "Release does not support its stock AllScan target": "The release is incompatible with its AllScan target.",
        }
        if str(error) in known:
            return known[str(error)]
    return "The update worker stopped before completion."


def diagnostic_report(job: str) -> dict:
    data = read_status(job)
    if data["state"] != "failed":
        raise UpdateError("Diagnostic report is available only for failed updates")
    lines = [
        "AllScan Reimagined update failure report",
        f"Job: {job}",
        f"Updated: {data.get('updatedAt', 'unknown')}",
        f"Failure: {data.get('failureReason', 'No specific failure reason was retained.')}",
        f"Restoration: {data.get('restoration', 'unknown')}",
        "Manual intervention required: " +
        ("yes" if data.get("manualInterventionRequired") else "no"),
        "",
        "Relevant installer messages:",
    ]
    path = PERSIST_ROOT / (job + ".log")
    try:
        raw_lines = path.read_text(errors="replace").splitlines()[-1000:]
    except OSError:
        raw_lines = []
    relevant = []
    for raw in raw_lines:
        if re.search(r"(?i)(^ERROR:|validation failed|updateerror:|\bfailed\b|\bwarning:)", raw):
            cleaned = redact_line(raw)
            if cleaned:
                relevant.append(cleaned)
    lines.extend(relevant[-100:] or ["No retained installer error lines were available."])
    return {"ok": True, "jobId": job, "report": "\n".join(lines) + "\n"}


def read_status(job: str) -> dict:
    if not JOB_RE.fullmatch(job):
        raise UpdateError("Invalid job ID")
    try:
        runtime = JOB_ROOT / (job + ".json")
        data = json.loads((runtime if runtime.is_file() else PERSIST_ROOT / (job + ".json")).read_text())
    except (OSError, ValueError) as exc:
        raise UpdateError("Update job not found") from exc
    if not isinstance(data, dict) or data.get("jobId") != job or data.get("state") not in STATES:
        raise UpdateError("Invalid update status")
    return {k: data[k] for k in ("ok", "jobId", "state", "updatedAt",
            "currentVersion", "availableVersion", "message", "failureReason",
            "restoration", "manualInterventionRequired", "offer") if k in data}


def browser_status(job: str) -> dict:
    """Turn a systemd worker that never started into a terminal job state."""
    data = read_status(job)
    if data["state"] != "queued":
        return data
    try:
        updated = dt.datetime.fromisoformat(data["updatedAt"])
        age = (dt.datetime.now(dt.timezone.utc) - updated).total_seconds()
    except (KeyError, TypeError, ValueError):
        raise UpdateError("Update status time is invalid")
    if age < 30:
        return data
    try:
        worker = subprocess.run(
            ["systemctl", "show", "--property=ActiveState", "--value",
             f"allscan-reimagined-update@{job}.service"],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return data
    if worker.returncode == 0 and worker.stdout.strip() in {"active", "activating", "reloading"}:
        return data
    owned_jobs()
    return status(job, "failed", message="Update could not start.",
                  failureReason="The update worker did not start.",
                  restoration="not_needed", manualInterventionRequired=False)


def active_jobs(root: Path) -> bool:
    if not root.is_dir():
        return False
    for path in root.glob("*.json"):
        try:
            payload = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get("state") in {
                "queued", "running", "preflight", "downloading", "verifying",
                "staging", "backup", "installing", "health", "restoring"}:
            return True
    return False


def current_version() -> str:
    api = RELEASE_ROOT / "server/asr-api.php"
    try:
        match = re.search(r"const\s+ASR_VERSION\s*=\s*['\"]([^'\"]+)['\"]", api.read_text())
    except OSError:
        match = None
    if not match or not VERSION_RE.fullmatch(match.group(1)):
        raise UpdateError("Current ASR installation is invalid")
    return match.group(1)


def stock_manifest(release_root: Path) -> dict:
    try:
        data = json.loads((release_root / "stock-allscan.json").read_text())
    except (OSError, ValueError) as exc:
        raise UpdateError("Release stock AllScan manifest is unavailable") from exc
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise UpdateError("Release stock AllScan manifest is invalid")
    version = data.get("version")
    commit = data.get("commit")
    url = data.get("url")
    digest = data.get("sha256")
    if not isinstance(version, str) or not STOCK_VERSION_RE.fullmatch(version):
        raise UpdateError("Release stock AllScan version is invalid")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise UpdateError("Release stock AllScan commit is invalid")
    if url != f"https://codeload.github.com/davidgsd/AllScan/tar.gz/{commit}":
        raise UpdateError("Release stock AllScan source is not pinned")
    if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
        raise UpdateError("Release stock AllScan checksum is invalid")
    return data


def stock_version_tuple(version: str) -> tuple[int, int]:
    match = STOCK_VERSION_RE.fullmatch(version)
    if not match:
        raise UpdateError("Installed stock AllScan version is invalid")
    return int(match.group(1)), int(match.group(2))


def fetch(url: str, accept: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={
        "Accept": accept, "User-Agent": "AllScan-Reimagined/updater"})
    with urllib.request.urlopen(request, timeout=20) as response:
        length = response.headers.get("Content-Length")
        if length and int(length) > limit:
            raise UpdateError("Release exceeds size limit")
        body = response.read(limit + 1)
    if len(body) > limit:
        raise UpdateError("Release exceeds size limit")
    return body


def release_for_update(installed: str, pinned: str | None = None, final_only: bool = False) -> dict:
    """The newest signed release, or exactly `pinned` when given (a fleet rollout
    installs the release its master offered even if a newer one appeared since).
    `final_only` skips alpha, beta and rc releases. Either way the release must be
    newer than `installed` and its checksum must verify under a pinned key."""
    try:
        releases = json.loads(fetch(API, "application/vnd.github+json", 4 * 1024 * 1024))
    except (OSError, ValueError) as exc:
        raise UpdateError("Release check unavailable") from exc
    if not isinstance(releases, list):
        raise UpdateError("Invalid release list")
    candidates = []
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = str(release.get("tag_name", ""))
        version = tag.removeprefix("v")
        if VERSION_RE.fullmatch(version):
            if final_only and "-" in version:
                continue
            if pinned is not None and version != pinned:
                continue
            candidates.append((version_key(version), version, release))
    if not candidates:
        raise UpdateError("Update offer changed; check again before installing" if pinned is not None
                          else "No published release")
    _, version, release = max(candidates)
    if version_key(version) <= version_key(installed):
        raise UpdateError("ASR is up to date")
    name = f"allscan-reimagined-{version}.tar.gz"
    prefix = f"https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/{release['tag_name']}/"
    assets = release.get("assets", [])
    if not isinstance(assets, list):
        raise UpdateError("Invalid release assets")
    urls = {}
    signature_name = name + ".sha256.sig"
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") in (name, name + ".sha256", signature_name):
            expected = prefix + asset["name"]
            if asset.get("browser_download_url") == expected:
                urls[asset["name"]] = expected
    if name not in urls or name + ".sha256" not in urls:
        raise UpdateError("Verified release assets unavailable")
    if signature_name not in urls:
        raise UpdateError(UNSIGNED_RELEASE)
    checksum_bytes = fetch(urls[name + ".sha256"], "text/plain", 65536)
    try:
        signature = fetch(urls[signature_name], "application/octet-stream", SIGNATURE_SIZE)
    except UpdateError as exc:
        raise UpdateError(UNSIGNED_RELEASE) from exc
    # The checksum is trusted only after its exact bytes verify.
    verify_release_signature(checksum_bytes, signature)
    checksum = checksum_bytes.decode("ascii")
    match = re.fullmatch(r"\s*([a-fA-F0-9]{64})\s+\*?" + re.escape(name) + r"\s*", checksum)
    if not match:
        raise UpdateError("Invalid release checksum")
    return {"version": version, "url": urls[name], "sha256": match.group(1).lower()}


def pinned_release_key(pem: str) -> str:
    """Return a canonical Ed25519 public-key PEM, refusing any other key type."""
    lines = pem.strip().splitlines() if isinstance(pem, str) else []
    if (len(lines) != 3 or lines[0] != "-----BEGIN PUBLIC KEY-----"
            or lines[2] != "-----END PUBLIC KEY-----"):
        raise UpdateError(NO_RELEASE_KEY)
    try:
        der = base64.b64decode(lines[1], validate=True)
    except ValueError as exc:
        raise UpdateError(NO_RELEASE_KEY) from exc
    if len(der) != len(ED25519_SPKI_PREFIX) + 32 or not der.startswith(ED25519_SPKI_PREFIX):
        raise UpdateError(NO_RELEASE_KEY)
    return "\n".join(lines) + "\n"


def openssl_command() -> str:
    command = shutil.which("openssl")
    if command is None:
        raise UpdateError(OPENSSL_TOO_OLD)
    try:
        result = subprocess.run([command, "version"], capture_output=True, text=True,
                                timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(OPENSSL_TOO_OLD) from exc
    # Ed25519 through pkeyutl -rawin first shipped in OpenSSL 3.0.
    match = re.match(r"OpenSSL ([0-9]+)\.", result.stdout)
    if result.returncode or not match or int(match.group(1)) < 3:
        raise UpdateError(OPENSSL_TOO_OLD)
    return command


def verify_release_signature(message: bytes, signature: bytes, keys=None) -> None:
    """Accept only a raw Ed25519 signature over message by a pinned key."""
    keys = RELEASE_SIGNING_KEYS if keys is None else keys
    if not keys:
        raise UpdateError(NO_RELEASE_KEY)
    pems = [pinned_release_key(key) for key in keys]
    if not isinstance(signature, bytes) or len(signature) != SIGNATURE_SIZE:
        raise UpdateError(UNSIGNED_RELEASE)
    if not isinstance(message, bytes) or not 0 < len(message) <= 65536:
        raise UpdateError(UNSIGNED_RELEASE)
    command = openssl_command()
    with tempfile.TemporaryDirectory(prefix="asr-release-signature-") as temporary:
        folder = Path(temporary)
        (folder / "checksum").write_bytes(message)
        (folder / "signature").write_bytes(signature)
        for index, pem in enumerate(pems):
            key = folder / f"key-{index}.pem"
            key.write_text(pem)
            try:
                result = subprocess.run(
                    [command, "pkeyutl", "-verify", "-pubin", "-inkey", str(key), "-rawin",
                     "-in", str(folder / "checksum"), "-sigfile", str(folder / "signature")],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False)
            except (OSError, subprocess.SubprocessError):
                continue
            if result.returncode == 0 and b"Signature Verified Successfully" in result.stdout:
                return
    raise UpdateError(UNSIGNED_RELEASE)


def version_key(version: str) -> tuple:
    core, *suffix = version.split("-", 1)
    numbers = tuple(int(x) for x in core.split("."))
    if not suffix:
        return (*numbers, 1, 0, ())
    channel, sequence = suffix[0].split(".", 1)
    return (*numbers, 0, {"alpha": 1, "beta": 2, "rc": 3}[channel],
            tuple(int(x) for x in sequence.split(".")))


def archive_valid(path: Path, version: str) -> None:
    prefix = f"allscan-reimagined-{version}"
    seen = set()
    total = 0
    try:
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            if len(members) > 20000:
                raise UpdateError("Too many release files")
            for member in members:
                parts = PurePosixPath(member.name).parts
                canonical = "/".join(parts)
                if (not parts or parts[0] != prefix or
                        member.name.rstrip("/") != canonical or
                        any(p in ("..", ".") for p in parts)):
                    raise UpdateError("Unsafe release member")
                if canonical in seen or not (member.isfile() or member.isdir()):
                    raise UpdateError("Unsafe release file type")
                seen.add(canonical)
                total += member.size
                if member.size > 128 * 1024 * 1024 or total > MAX_EXPANDED:
                    raise UpdateError("Release expands beyond limit")
            for required in ("install.sh", "package.json", "payload/server/asr-api.php",
                             "payload/scripts/asr-reapply.sh", "payload/web/index.html"):
                if prefix + "/" + required not in seen:
                    raise UpdateError("Incomplete release package")
            api = archive.extractfile(prefix + "/payload/server/asr-api.php")
            manifest = archive.extractfile(prefix + "/package.json")
            installer = archive.extractfile(prefix + "/install.sh")
            if api is None or manifest is None or installer is None:
                raise UpdateError("Incomplete release package")
            if f"const ASR_VERSION = '{version}';".encode() not in api.read(1024 * 1024):
                raise UpdateError("Release version mismatch")
            if json.loads(manifest.read(1024 * 1024)).get("version") != version:
                raise UpdateError("Release manifest version mismatch")
            if b"$SCRIPT_DIR/package.json" not in installer.read(1024 * 1024):
                raise UpdateError("Installer does not use release manifest")
    except (tarfile.TarError, OSError) as exc:
        raise UpdateError("Invalid release archive") from exc



def verified_release_notes(package: Path, release: dict) -> dict:
    """Return the exact archive's notes, never a mutable tag/body or installed notes.

    The caller must obtain the offer from release_for_update and supply a
    private temporary archive. No member is extracted to the filesystem.
    """
    version, digest = release.get("version"), release.get("sha256")
    if (not isinstance(version, str) or not VERSION_RE.fullmatch(version)
            or not isinstance(digest, str) or not SHA_RE.fullmatch(digest)):
        raise UpdateError("Invalid release notes offer")
    try:
        if package.stat().st_size > MAX_ARCHIVE:
            raise UpdateError("Release exceeds size limit")
        hasher = hashlib.sha256()
        with package.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                hasher.update(block)
        if hasher.hexdigest() != digest:
            raise UpdateError("Release notes package checksum mismatch")
        archive_valid(package, version)
        name = f"allscan-reimagined-{version}/release-notes/v{version}.md"
        with tarfile.open(package, "r:gz") as archive:
            member = archive.getmember(name)
            if not member.isfile() or not 0 < member.size <= 65536:
                raise UpdateError("Release notes exceed size limit or are missing")
            source = archive.extractfile(member)
            if source is None:
                raise UpdateError("Release notes unavailable")
            notes = source.read(65537).decode("utf-8")
        if not notes.strip() or "\x00" in notes:
            raise UpdateError("Invalid release notes")
        return {"version": version, "sha256": digest, "markdown": notes}
    except (OSError, KeyError, UnicodeError, tarfile.TarError, ValueError, EOFError) as exc:
        raise UpdateError("Release notes unavailable for the verified package") from exc


def release_offer(release: dict) -> dict:
    offer = {"version": release.get("version"), "sha256": release.get("sha256")}
    return validate_offer(offer)


def validate_offer(offer: dict) -> dict:
    if (not isinstance(offer, dict) or set(offer) != {"version", "sha256"}
            or not isinstance(offer["version"], str) or len(offer["version"]) > 80
            or not VERSION_RE.fullmatch(offer["version"])
            or not isinstance(offer["sha256"], str) or not SHA_RE.fullmatch(offer["sha256"])):
        raise UpdateError("Invalid update offer")
    return dict(offer)


def read_offer_input(stream) -> dict | None:
    if getattr(stream, "isatty", lambda: False)():
        return None
    raw = stream.read(1025)
    if not raw.strip():
        return None  # legacy local clients and previously authorized CLI operations
    try:
        if len(raw) > 1024:
            raise ValueError("oversized offer")
        return validate_offer(json.loads(raw))
    except (ValueError, UnicodeError) as exc:
        raise UpdateError("Invalid update offer") from exc


def check_expected_offer(expected: dict | None, release: dict) -> None:
    if expected is not None and validate_offer(expected) != release_offer(release):
        raise UpdateError("Update offer changed; check again before installing")


def fetch_verified_release_notes(release: dict) -> dict:
    # Download only on an explicit browser update check, not the dashboard poll.
    # Stream into a private disposable directory; never execute or unpack files.
    offer = release_offer(release)
    version = offer["version"]
    name = f"allscan-reimagined-{version}.tar.gz"
    allowed = {f"https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/{tag}/{name}"
               for tag in (version, "v" + version)}
    if release.get("url") not in allowed:
        raise UpdateError("Untrusted release notes package URL")
    request = urllib.request.Request(release["url"], headers={"Accept": "application/octet-stream",
        "User-Agent": "AllScan-Reimagined/updater"})
    try:
        with tempfile.TemporaryDirectory(prefix="asr-release-notes-") as temporary:
            package = Path(temporary) / "release.tar.gz"
            deadline = time.monotonic() + 20
            with urllib.request.urlopen(request, timeout=10) as response, package.open("xb") as output:
                length = response.headers.get("Content-Length")
                if length and int(length) > MAX_ARCHIVE:
                    raise UpdateError("Release exceeds size limit")
                size = 0
                while True:
                    if time.monotonic() > deadline:
                        raise UpdateError("Release notes download timed out")
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    size += len(block)
                    if size > MAX_ARCHIVE:
                        raise UpdateError("Release exceeds size limit")
                    output.write(block)
            return verified_release_notes(package, release)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise UpdateError("Release notes unavailable for the verified package") from exc


def browser_offer_details(release: dict) -> dict:
    offer = release_offer(release)
    try:
        notes = fetch_verified_release_notes(release)
    except UpdateError:
        notes = None
    return {"offer": offer, "releaseNotes": notes}


def stage_release(package: Path, destination: Path, version: str) -> Path:
    """Extract only regular files and directories with fixed safe permissions."""
    archive_valid(package, version)
    root = "allscan-reimagined-" + version
    with tarfile.open(package, "r:gz") as archive:
        for member in archive:
            relative = PurePosixPath(member.name)
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True, mode=0o755)
                os.chmod(target, 0o755)
            else:
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                source = archive.extractfile(member)
                if source is None:
                    raise UpdateError("Release member cannot be read")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                os.chmod(target, 0o644)
    return destination / root


def check_available(*, include_notes=False) -> dict:
    installed = current_version()
    try:
        release = release_for_update(installed)
    except UpdateError as exc:
        if str(exc) != "ASR is up to date":
            raise
        return {"ok": True, "installedVersion": installed,
                "availableVersion": installed, "updateAvailable": False}
    return {"ok": True, "installedVersion": installed,
            "availableVersion": release["version"], "updateAvailable": True,
            **(browser_offer_details(release) if include_notes else {})}

def preflight(pinned: str | None = None) -> dict:
    installed = current_version()
    release = release_for_update(installed, pinned)
    version = release["version"]
    stock = WEB_ROOT / "allscan/include/common.php"
    try:
        match = re.search(r'^\$AllScanVersion\s*=\s*"([^"]+)"', stock.read_text(), re.M)
        config = json.loads(Path("/etc/allscan-reimagined/config.json").read_text())
    except (OSError, ValueError) as exc:
        raise UpdateError("Stock backend or ASR configuration is unavailable") from exc
    if not match or not isinstance(config, dict) or not (WEB_ROOT / "asr/asr-api.php").is_file():
        raise UpdateError("Installed configuration is incomplete")
    stock_version_tuple(match.group(1))
    if not (WEB_ROOT / "allscan").is_dir():
        raise UpdateError("Stock AllScan is missing")
    if shutil.which("systemctl") is None or shutil.which("php") is None:
        raise UpdateError("Required services are unavailable")
    if subprocess.run(["systemctl", "is-active", "--quiet", "apache2.service"], check=False).returncode:
        raise UpdateError("Web service is not active")
    if not BACKUPS.is_dir() or not os.access(BACKUPS, os.W_OK):
        raise UpdateError("Rollback backup storage is unavailable")
    if shutil.disk_usage(BACKUPS).free < 2 * 1024 ** 3:
        raise UpdateError("Insufficient free backup space")
    if shutil.disk_usage(RELEASE_ROOT).free < 2 * 1024 ** 3:
        raise UpdateError("Insufficient free release space")
    if (WEB_ROOT / "allscan/asr-api.php").exists():
        raise UpdateError("Legacy stock overlay requires interactive migration")
    return {"ok": True, "installedVersion": installed, "availableVersion": version,
            "compatible": True, "diskSpace": "sufficient",
            "services": "ready", "configuration": "valid", "backup": "ready",
            "restartRequired": True, "rebootRequired": False, "release": release}


def guard() -> object:
    GATE.parent.mkdir(parents=True, exist_ok=True)
    handle = GATE.open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise UpdateError("Another maintenance operation is running") from exc
    return handle


def install_busy() -> bool:
    with INSTALL_LOCK.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def queue(offer=None) -> dict:
    if os.geteuid() != 0:
        raise UpdateError("Root required")
    with guard():
        if active_jobs(JOB_ROOT) or active_jobs(PERSIST_ROOT) or active_jobs(ROLLBACK_JOBS) or install_busy():
            raise UpdateError("Another maintenance operation is running")
        owned_jobs()
        job = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(4)
        status(job, "queued", **({"offer": validate_offer(offer)} if offer is not None else {}))
        result = subprocess.run(["systemctl", "start", "--no-block",
                                 f"allscan-reimagined-update@{job}.service"],
                                capture_output=True, check=False)
        if result.returncode:
            status(job, "failed", message="Update could not start.",
                   failureReason="The system service could not start the update worker.",
                   restoration="not_needed", manualInterventionRequired=False)
            raise UpdateError("Update job could not start")
        return read_status(job)


def backup_since(before: set[str]) -> str | None:
    candidates = sorted((p for p in BACKUPS.iterdir() if p.is_dir()
                         and re.fullmatch(r"[0-9]{8}-[0-9]{6}", p.name)
                         and p.name not in before and (p / "manifest.json").is_file()), reverse=True)
    return candidates[0].name if candidates else None



def healthy(version: str) -> bool:
    try:
        if current_version() != version or not (WEB_ROOT / "asr/index.html").is_file():
            return False
        if subprocess.run(["php", "-l", str(WEB_ROOT / "asr/asr-api.php")],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=15, check=False).returncode:
            return False
        isolation = RELEASE_ROOT / "scripts/asr-install-preflight.py"
        if isolation.is_file() and "--isolated-api-live-check" in isolation.read_text():
            if subprocess.run(["python3", str(isolation), "--isolated-api-live-check"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20, check=False).returncode:
                return False
        probe = RELEASE_ROOT / "scripts/asr-loopback-validate.py"
        if subprocess.run(
            ["python3", str(probe), "--expect", "html", "--contains",
             "assets/index-", "http://127.0.0.1/asr/"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=20, check=False).returncode:
            return False
        return True
    except (OSError, UpdateError, subprocess.TimeoutExpired):
        return False

def recover(previous: str, before: set[str]) -> bool:
    try:
        # If interruption left the previous native version installed but its
        # isolated projection was already replaced, restore the reviewed pair
        # under the same lock as installation/rollback before checking health.
        isolation = RELEASE_ROOT / "scripts/asr-install-preflight.py"
        if (isolation.is_file() and "--isolated-api-reconcile" in isolation.read_text()
                and current_version() == previous):
            subprocess.run(["flock", "-n", str(INSTALL_LOCK), "python3", str(isolation),
                            "--isolated-api-reconcile"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False)
    except (UpdateError, OSError, subprocess.TimeoutExpired):
        pass
    if healthy(previous):
        return True
    backup = backup_since(before)
    if not backup:
        return False
    result = subprocess.run(["/usr/local/sbin/allscan-reimagined-rollback", "rollback", backup],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    try:
        return result.returncode == 0 and healthy(previous)
    except UpdateError:
        return False



def install_release(staged: Path, job: str) -> int:
    environment = os.environ.copy()
    environment["ASR_UPDATE_JOB_ID"] = job
    # Keep the root-only installer log with the persistent job journal so the
    # administrator can retrieve a redacted report after installer rollback.
    log_fd = os.open(PERSIST_ROOT / (job + ".log"),
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(log_fd, 0o600)
        process = subprocess.Popen(
            ["bash", str(staged / "install.sh"), "--browser-update"],
            cwd=staged, stdin=subprocess.DEVNULL, stdout=log_fd, stderr=log_fd,
            env=environment, start_new_session=True)
        try:
            return process.wait(timeout=1800)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            raise
    finally:
        os.close(log_fd)

def run(job: str) -> int:
    if os.geteuid() != 0 or read_status(job)["state"] != "queued":
        raise UpdateError("Job is not queued")
    # Queueing briefly holds this gate while systemd starts the worker.
    gate_handle = None
    for _ in range(100):
        try:
            gate_handle = guard()
            break
        except UpdateError:
            time.sleep(0.05)
    if gate_handle is None:
        raise UpdateError("Another maintenance operation is running")
    previous_sigterm = signal.signal(
        signal.SIGTERM,
        lambda _signum, _frame: (_ for _ in ()).throw(UpdateError("Update interrupted")))
    with gate_handle:
        work = None
        previous = None
        before = set()
        try:
            if active_jobs(ROLLBACK_JOBS) or install_busy():
                raise UpdateError("Another maintenance operation is running")
            expected = read_status(job).get("offer")
            status(job, "preflight")
            checks = preflight(expected["version"] if isinstance(expected, dict) else None)
            release = checks["release"]
            check_expected_offer(expected, release)
            previous = checks["installedVersion"]
            before = {p.name for p in BACKUPS.iterdir() if p.is_dir()}
            metadata = PERSIST_ROOT / (job + ".meta.json")
            metadata.write_text(json.dumps({
                "previous": previous, "before": sorted(before),
            }) + "\n")
            os.chmod(metadata, 0o600)
            work = Path(tempfile.mkdtemp(prefix="asr-update-", dir=WORK_ROOT))
            package = work / "release.tar.gz"
            status(job, "downloading", currentVersion=previous, availableVersion=release["version"])
            payload = fetch(release["url"], "application/octet-stream", MAX_ARCHIVE)
            package.write_bytes(payload)
            status(job, "verifying")
            if hashlib.sha256(payload).hexdigest() != release["sha256"]:
                raise UpdateError("Release checksum mismatch")
            status(job, "staging")
            staged = stage_release(package, work, release["version"])
            stock_version = re.search(
                r'^\$AllScanVersion\s*=\s*"([^"]+)"',
                (WEB_ROOT / "allscan/include/common.php").read_text(), re.M)
            if not stock_version:
                raise UpdateError("Installed stock AllScan version is unavailable")
            installed_stock = stock_version.group(1)
            target_stock = str(stock_manifest(staged / "payload")["version"])
            if stock_version_tuple(installed_stock) > stock_version_tuple(target_stock):
                raise UpdateError("Release would downgrade stock AllScan")
            if not (staged / "payload/compat" / ("allscan-" + target_stock)).is_dir():
                raise UpdateError("Release does not support its stock AllScan target")
            status(job, "backup")
            result_code = install_release(staged, job)
            if result_code:
                raise UpdateError("Installer failed")
            status(job, "health")
            if not healthy(release["version"]):
                raise UpdateError("Installed application health check failed")
            return_code = 0
            status(job, "complete", currentVersion=previous,
                   availableVersion=release["version"], message="Update complete.")
        except Exception as exc:
            # Only the root-only journal contains detailed diagnostics.
            try:
                with (PERSIST_ROOT / (job + ".log")).open("a") as log:
                    log.write(f"{now()} {type(exc).__name__}: {str(exc)[:500]}\n")
                os.chmod(PERSIST_ROOT / (job + ".log"), 0o600)
            except OSError:
                pass
            failure_reason = safe_failure_reason(exc, job)
            if previous is None:
                status(job, "failed", message="Update could not start.",
                       failureReason=failure_reason, restoration="not_needed",
                       manualInterventionRequired=False)
            else:
                status(job, "restoring")
                restored = recover(previous, before)
                status(job, "failed", message=("Update failed; previous installation restored."
                       if restored else "Update failed; recovery needs attention."),
                       failureReason=failure_reason,
                       restoration="succeeded" if restored else "failed",
                       manualInterventionRequired=not restored)
            return_code = 1
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)
            if work is not None:
                shutil.rmtree(work, ignore_errors=True)
        return return_code



def recover_interrupted() -> dict:
    if os.geteuid() != 0:
        raise UpdateError("Root required")
    owned_jobs()
    with guard():
        stale = []
        for path in PERSIST_ROOT.glob("*.json"):
            if path.name.endswith(".meta.json") or not JOB_RE.fullmatch(path.stem):
                continue
            try:
                data = read_status(path.stem)
            except UpdateError:
                continue
            if data["state"] not in {"complete", "failed"}:
                stale.append(path.stem)
        if not stale:
            return {"ok": True, "status": "nothing_to_recover"}
        for job in sorted(stale):
            try:
                last_change = dt.datetime.fromisoformat(read_status(job)["updatedAt"])
                if (dt.datetime.now(dt.timezone.utc) - last_change).total_seconds() < 90:
                    raise UpdateError("Update may still be starting; check again shortly")
            except (KeyError, ValueError):
                raise UpdateError("Update status time is invalid")
            active = subprocess.run(
                ["systemctl", "is-active", "--quiet",
                 f"allscan-reimagined-update@{job}.service"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if active.returncode == 0 or install_busy():
                raise UpdateError("Update is still running")
            meta_path = PERSIST_ROOT / (job + ".meta.json")
            try:
                meta = json.loads(meta_path.read_text())
                previous = meta["previous"]
                before = set(meta["before"])
                if not VERSION_RE.fullmatch(previous) or not all(
                        re.fullmatch(r"[0-9]{8}-[0-9]{6}", item) for item in before):
                    raise ValueError("Invalid update metadata")
            except (OSError, ValueError, KeyError, TypeError):
                previous, before = None, set()
            if previous is None:
                status(job, "failed", message="Update could not start.",
                       failureReason="The interrupted update had no usable recovery metadata.",
                       restoration="not_needed", manualInterventionRequired=False)
                continue
            status(job, "restoring")
            restored = recover(previous, before)
            status(job, "failed", message=(
                "Update failed; previous installation restored." if restored
                else "Update failed; recovery needs attention."),
                failureReason="The update was interrupted before completion.",
                restoration="succeeded" if restored else "failed",
                manualInterventionRequired=not restored)
        return {"ok": True, "status": "recovery_checked"}

def main(argv: list[str]) -> int:
    try:
        if argv == ["--queue-update"]:
            print(json.dumps(queue(read_offer_input(sys.stdin.buffer))))
        elif argv == ["--recover-json"]:
            print(json.dumps(recover_interrupted()))
        elif argv == ["--check-json"]:
            if os.geteuid() != 0:
                raise UpdateError("Root required")
            print(json.dumps(check_available(include_notes=True)))
        elif argv == ["--preflight-json"]:
            if os.geteuid() != 0:
                raise UpdateError("Root required")
            with guard():
                if active_jobs(JOB_ROOT) or active_jobs(PERSIST_ROOT) or active_jobs(ROLLBACK_JOBS) or install_busy():
                    raise UpdateError("Another maintenance operation is running")
                result = preflight()
                result.pop("release")
                print(json.dumps(result))
        elif len(argv) == 2 and argv[0] == "--status-json":
            print(json.dumps(browser_status(argv[1])))
        elif len(argv) == 2 and argv[0] == "--diagnostic-json":
            print(json.dumps(diagnostic_report(argv[1])))
        elif len(argv) == 2 and argv[0] == "run-job":
            return run(argv[1])
        elif len(argv) == 3 and argv[0] == "internal-progress":
            if os.geteuid() != 0 or argv[2] not in {"installing", "restoring", "health"}:
                raise UpdateError("Invalid progress operation")
            if read_status(argv[1])["state"] not in {"backup", "installing", "restoring", "health"}:
                raise UpdateError("Update is not installing")
            print(json.dumps(status(argv[1], argv[2])))
        else:
            raise UpdateError("Invalid updater operation")
        return 0
    except UpdateError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
