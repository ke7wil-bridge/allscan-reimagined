#!/usr/bin/env python3
"""Send sanitized standalone Beacon update outcomes through a local SMTP relay."""
import json
import os
import re
import smtplib
import stat
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

RESULT = Path("/run/allscan-reimagined-beacon-runtime-update/status.json")
RECIPIENT = Path("/etc/allscan-reimagined/beacon-update-alert-recipient")
MAX_BYTES = 4096
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}")
UNIT = "allscan-reimagined-beacon-runtime-update.service"
EVENTS = {
    "invocation_failed": ("failed", "The Beacon update service failed without a verified outcome for this run. Check the local recovery state before retrying."),
    "updated": ("completed", "The reviewed Beacon binary update completed and runtime recovery was verified."),
    "rolled_back": ("rolled back", "The Beacon candidate failed verification. The previous binary was restored and runtime recovery was verified."),
    "recovered_old": ("recovered", "An interrupted Beacon update was recovered to the previous verified binary."),
    "recovery_required": ("needs recovery", "Beacon update recovery could not be verified. Automatic work is stopped; preserve the pending marker for review."),
    "checksum_failed": ("checksum failure", "The downloaded Beacon candidate failed checksum verification and was not installed."),
    "backup_failed": ("backup failure", "The Beacon backup gate failed and the candidate was not installed."),
    "preflight_failed": ("preflight failure", "The guarded Beacon updater failed preflight. Review local evidence before retrying."),
    "health_or_version_blocked": ("runtime verification failure", "Runtime health or version verification refused the Beacon candidate."),
    "unsafe_path": ("unsafe path refusal", "Unsafe Beacon runtime or state ownership was detected; no update completed."),
}


def secure_text(path, *, owner=0, max_bytes=MAX_BYTES, allowed_modes=(0o600,)):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in allowed_modes):
            raise ValueError("unsafe notification input")
        raw = handle.read(max_bytes + 1)
    if not raw or len(raw) > max_bytes:
        raise ValueError("invalid notification input")
    return raw.decode("utf-8").strip()


def event(record, now=None):
    if not isinstance(record, dict) or record.get("schema") != 1:
        return None
    status = record.get("status")
    if not isinstance(status, str) or status not in EVENTS:
        return None
    try:
        checked=datetime.fromisoformat(str(record["checked_at"]).replace("Z","+00:00"))
        age=((datetime.now(timezone.utc) if now is None else now)-checked).total_seconds()
    except (KeyError,TypeError,ValueError,OverflowError):
        return None
    if not -60<=age<=300:
        return None
    digest = record.get("sha256")
    if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
        return None
    return status, EVENTS[status]


def notify(record, recipient, smtp_factory=smtplib.SMTP, now=None):
    selected = event(record,now)
    if selected is None:
        return "no-notification"
    status, (label, body) = selected
    if not ADDRESS.fullmatch(recipient) or "\n" in recipient or "\r" in recipient:
        raise ValueError("invalid alert recipient")
    message = EmailMessage()
    message["From"] = "ASR Beacon updater <asr-beacon@localhost>"
    message["To"] = recipient
    message["Subject"] = "ASR Beacon update " + label
    message.set_content(body + "\n\nStatus: " + status + "\n")
    with smtp_factory("127.0.0.1", 25, timeout=3) as relay:
        if relay.send_message(message):
            raise RuntimeError("notification recipient rejected")
    return "accepted"


def invocation_record(record, env, now=None):
    """Never report an earlier successful result as the latest unit outcome."""
    invocation = env.get("MONITOR_INVOCATION_ID", "")
    result = env.get("MONITOR_SERVICE_RESULT", "")
    if (env.get("MONITOR_UNIT") != UNIT
            or not re.fullmatch(r"[a-f0-9]{32}", invocation)
            or not result):
        raise ValueError("missing service invocation evidence")
    now = datetime.now(timezone.utc) if now is None else now
    matches = isinstance(record, dict) and record.get("invocation_id") == invocation
    selected = event(record, now) if matches else None
    successful_outcomes = ("updated", "rolled_back", "recovered_old")
    if result != "success":
        if selected is not None and selected[0] not in successful_outcomes:
            return record
        return {"schema": 1, "status": "invocation_failed", "checked_at": now.isoformat()}
    if not matches:
        raise ValueError("no matching successful invocation record")
    if selected is not None and selected[0] not in successful_outcomes:
        raise ValueError("inconsistent successful invocation result")
    # A routine no-change or maintenance-blocked result stays quiet.
    return record


def main():
    try:
        try:
            record = json.loads(secure_text(RESULT, owner=0, allowed_modes=(0o600, 0o644)))
        except (OSError, ValueError):
            record = None
        record = invocation_record(record, os.environ)
        recipient = secure_text(RECIPIENT, owner=0, max_bytes=320)
        outcome = notify(record, recipient)
        print("Beacon update notification:", outcome)
        return 0
    except Exception as error:
        print("Beacon update notification unavailable:", type(error).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
