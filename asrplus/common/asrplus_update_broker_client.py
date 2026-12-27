"""Run one checked fleet update command through ASR's own updater.

`asr-update-start` hands the exact release (version and checksum) to
`allscan-reimagined-updater --queue-update`. ASR's updater checks the release
signature itself, refuses any other release, backs up, installs and puts the
previous version back on failure; its installer then updates ASRPlus.
`asr-update-observe` reads that job's state. Nothing else runs here: no paths,
URLs or arguments come from the command.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

UPDATER = Path("/usr/local/sbin/allscan-reimagined-updater")
TIMEOUT = 12
STATES = {"queued", "preflight", "downloading", "verifying", "staging", "backup",
          "installing", "health", "restoring", "complete", "failed"}
BUSY = "Another maintenance operation is running"
UP_TO_DATE = "ASR is up to date"


def _run(arguments: list[str], stdin: str = "", updater: Path = UPDATER) -> dict:
    try:
        result = subprocess.run([str(updater), *arguments], input=stdin, capture_output=True,
                                text=True, timeout=TIMEOUT, check=False)
        payload = json.loads(result.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"ok": False, "error": "ASR's updater did not answer"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "ASR's updater answer is invalid"}


def _outcome(command: dict, state: str, job: str, message: str, extra: dict | None = None) -> dict:
    row = {"ok": state not in {"failed", "busy"}, "batchId": command["batchId"],
           "targetVersion": command["targetVersion"], "targetSha256": command["targetSha256"],
           "updateState": state, "jobId": job, "message": message[:200]}
    return row | (extra or {})


def broker_update(config: dict, command: dict, *, updater: Path = UPDATER, runtime=None) -> dict:
    """``runtime``: a Docker node's adapter; the update goes to ASR's host
    container updater queue (same exact-offer check), never into a container."""
    offer = {"version": command["targetVersion"], "sha256": command["targetSha256"]}
    docker = runtime is not None and runtime.docker
    if command["action"] == "asr-update-start":
        reply = runtime.update("queue", offer) if docker else _run(["--queue-update"], json.dumps(offer), updater)
        if reply.get("ok") is False:
            error = str(reply.get("error", "ASR's updater refused the update"))
            if error == UP_TO_DATE:
                return _outcome(command, "current", "", error)
            return _outcome(command, "busy" if error == BUSY else "failed", "", error)
    else:
        reply = (runtime.update("status", job=str(command["jobId"])) if docker
                 else _run(["--status-json", str(command["jobId"])], "", updater))
        if reply.get("ok") is False and "state" not in reply:
            return _outcome(command, "failed", str(command["jobId"]),
                            str(reply.get("error", "update job not found")))
    state, job = reply.get("state"), str(reply.get("jobId", ""))
    if state not in STATES or (command["action"] == "asr-update-observe" and job != command["jobId"]):
        return _outcome(command, "failed", job, "ASR's updater reported an unknown state")
    offered = reply.get("offer")
    if offered is not None and offered != offer:
        return _outcome(command, "failed", job, "ASR's updater is installing a different release")
    extra = {}
    if isinstance(reply.get("currentVersion"), str):
        extra["installedVersion"] = reply["currentVersion"][:80]
    if reply.get("restoration") in {"not_needed", "succeeded", "failed"}:
        extra["restoration"] = reply["restoration"]
    if isinstance(reply.get("manualInterventionRequired"), bool):
        extra["manualInterventionRequired"] = reply["manualInterventionRequired"]
    message = str(reply.get("failureReason") or reply.get("message") or state)
    return _outcome(command, state, job, message, extra)
