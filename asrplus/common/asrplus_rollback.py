"""Put a node's previous ASR version back, through ASR's own rollback.

`offered()` is a cheap local look (small files only) at the version ASR would go
back to, so every status report can carry it. It is a hint: ASR's rollback
helper makes the real checks when a rollback is queued. `queue()` and
`observe()` run that helper and nothing else; no path or argument comes from a
command. ASRPlus itself is never moved to an older version.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from asrplus_update_status import version_key

HELPER = "usr/local/sbin/allscan-reimagined-rollback"
NATIVE_BACKUPS = "root/allscan-reimagined-backups"
DOCKER_JOBS = "var/lib/allscan-reimagined/container-updates"
DOCKER_BACKUPS = "var/backups/allscan-reimagined-container"
TIMEOUT = 60                 # a slow Pi reads its backup list first
SCAN_LIMIT = 20
READ_LIMIT = 262144
BACKUP_ID = re.compile(r"^[0-9]{8}-[0-9]{6}$")
JOB = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
VERSION = re.compile(r"^[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}(?:-(?:alpha|beta|rc)\.[0-9]{1,8}(?:\.[0-9]{1,8}){0,7})?$")
BUSY = ("Another maintenance operation is running", "An ASR update is queued or running")
# ASR's native rollback states, in the words the Update Manager already uses.
NATIVE_STATES = {"queued": "queued", "running": "restoring", "succeeded": "complete", "failed": "failed"}
CHANGED = "The earlier version on this node changed. Reload the page and try again."


def _older(version: object, installed: str) -> bool:
    """A backup kept by an earlier rollback can hold a newer version; that is not going back."""
    return isinstance(version, str) and bool(VERSION.fullmatch(version)) and version_key(version) < version_key(installed)


def _json(path: Path) -> dict:
    try:
        if path.stat().st_size > READ_LIMIT:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _newest(folder: Path, name: re.Pattern, suffix: str = "") -> list[Path]:
    try:
        found = [item for item in folder.iterdir()
                 if item.name.endswith(suffix) and name.fullmatch(item.name.removesuffix(suffix))]
    except OSError:
        return []
    return sorted(found, key=lambda item: item.name, reverse=True)[:SCAN_LIMIT]


def offered(installed: str, *, docker: bool = False, root: Path = Path("/")) -> dict:
    """{"version", "id"} of the version ASR would go back to, or {}."""
    if not VERSION.fullmatch(installed or ""):
        return {}
    if docker:
        for path in _newest(root / DOCKER_JOBS, JOB, ".json"):
            job = _json(path)
            if job.get("state") != "complete" or job.get("rollback") is not None:
                continue
            if job.get("currentVersion") != installed or not (root / DOCKER_BACKUPS / path.stem / "manifest.json").is_file():
                return {}
            version = _docker_previous(root, path.stem)
            return {"version": version, "id": path.stem} if _older(version, installed) else {}
        return {}
    for folder in _newest(root / NATIVE_BACKUPS, BACKUP_ID):
        manifest = _json(folder / "manifest.json")
        version = manifest.get("pre_update_version")
        # Schema 1 backups need an administrator on the node itself.
        if (manifest.get("schema") in (2, 3) and manifest.get("rollback_eligible") is True
                and manifest.get("id") == folder.name and _older(version, installed)):
            return {"version": version, "id": folder.name}
    return {}


def _run(argv: list[str]) -> dict:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT, check=False)
        payload = json.loads(result.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"ok": False, "error": "ASR's rollback did not answer"}
    if not payload:   # the native helper explains a refusal on stderr only
        lines = [line[7:] for line in (result.stderr or "").splitlines() if line.startswith("ERROR: ")]
        return {"ok": False, "error": lines[-1] if lines else "ASR's rollback did not answer"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "ASR's rollback answer is invalid"}


def _docker_previous(root: Path, job: str) -> str:
    record = _json(root / DOCKER_JOBS / f".{job}.transaction.json")
    version = record.get("previousVersion")
    return version if record.get("jobId") == job and isinstance(version, str) and VERSION.fullmatch(version) else ""


def short(text: str, limit: int) -> str:
    """Cut a long message between words, and show that it was cut."""
    if len(text) <= limit:
        return text
    kept = text[:limit - 3]
    return (kept.rsplit(" ", 1)[0] if " " in kept else kept).rstrip(" ,;:") + "..."


def _reply(state: str, job: str = "", message: str = "", restoration: str = "") -> dict:
    row = {"updateState": state, "jobId": job, "message": short(message, 200)}
    return row | ({"restoration": restoration} if restoration else {})


def queue(installed: str, expected: str, target: str, *, runtime=None, root: Path = Path("/")) -> dict:
    """Ask ASR to go back from exactly `expected` to exactly `target`."""
    docker = runtime is not None and runtime.docker
    if installed == target:
        return _reply("current", message=f"Already on {target}")
    offer = offered(installed, docker=docker, root=root)
    if installed != expected or offer.get("version") != target:
        return _reply("failed", message=CHANGED)
    reply = (runtime.update("rollback") if docker
             else _run([str(root / HELPER), "--queue-rollback", offer["id"]]))
    if reply.get("ok") is False:
        error = str(reply.get("error") or "ASR's rollback refused")
        return _reply("busy" if error in BUSY else "failed", message=error)
    job = str(reply.get("jobId", ""))
    if not JOB.fullmatch(job):
        return _reply("failed", message="ASR's rollback answer is invalid")
    return _reply("queued", job)


def observe(job: str, *, runtime=None, root: Path = Path("/")) -> dict:
    docker = runtime is not None and runtime.docker
    reply = runtime.update("status", job=job) if docker else _run([str(root / HELPER), "--status-json", job])
    state = reply.get("state") if docker else NATIVE_STATES.get(reply.get("state"))
    if not isinstance(state, str) or reply.get("jobId") != job:
        # Only this check failed; the rollback itself may still be running.
        return _reply("failed", job, str(reply.get("error") or "rollback job not found"))
    if state != "failed":
        return _reply(state, job)
    message = str(reply.get("failureReason") or reply.get("error") or reply.get("message") or "no reason given")
    known = reply.get("restoration")
    return _reply("failed", job, message, known if known in {"not_needed", "succeeded", "failed"} else "not_needed")
