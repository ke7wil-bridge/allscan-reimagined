"""Activity log: who pressed which ASRPlus control, when, and what happened.

The root helpers that carry out the dashboard's buttons (connect, disconnect,
bans, updates, rules, alerts) call record() after each request. They already
receive the signed-in ASR account name from the web page, so every line says
which account pressed the button. The Reports page (www-data) only reads it.

One JSON object per line. The file is kept small: past MAX_BYTES it moves to
<name>.1 (replacing the older one), so about two files' worth is kept.
Writing never raises: a full disk must not turn a finished control into an
error. Site-independent: no network, hub or node names live in this file.
"""

from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re

DEFAULT_PATH = Path("/var/lib/asrplus/activity/activity.jsonl")
MAX_BYTES = 1024 * 1024
WEB_GROUP = "www-data"
OUTCOMES = {"done", "queued", "failed", "refused", "uncertain"}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def path_from_env() -> Path:
    return Path(os.environ.get("ASRPLUS_ACTIVITY_LOG", "") or DEFAULT_PATH)


def clean(value: object, limit: int) -> str:
    return _CONTROL.sub(" ", str(value if value is not None else "")).strip()[:limit]


def account(value: object) -> str:
    return re.sub(r"[^A-Za-z0-9_.@-]", "", str(value or ""))[:80]


def outcome_of(result: dict) -> str:
    """done / queued / failed / refused / uncertain from a helper's answer."""
    if not isinstance(result, dict):
        return "failed"
    stated = result.get("outcome")
    if stated == "uncertain":
        return "uncertain"
    if stated == "rejected":
        return "refused"
    if result.get("ok") is True:
        return "queued" if result.get("queued") is True else "done"
    return "failed"


def _group_id() -> int | None:
    if os.geteuid() != 0:
        return None
    try:
        import grp
        return grp.getgrnam(WEB_GROUP).gr_gid
    except (ImportError, KeyError):
        return None


def _prepare(target: Path, gid: int | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if gid is not None:
        os.chown(target.parent, 0, gid)
        os.chmod(target.parent, 0o750)
        # The Reports page only needs to pass through /var/lib/asrplus, the
        # same 0711 `asrplus create` sets (an adopted node may lack it).
        if target == DEFAULT_PATH:
            parent = target.parent.parent
            mode = parent.stat().st_mode
            if not mode & 0o001:
                os.chmod(parent, (mode & 0o7777) | 0o001)


def _share(target: Path, gid: int | None) -> None:
    if gid is not None:
        os.chown(target, 0, gid)
    os.chmod(target, 0o640)


def record(*, actor: object, page: str, action: str, summary: str, outcome: str,
           hub: object = "", node: object = "", target: object = "", detail: object = "",
           path: Path | None = None, now: datetime | None = None) -> bool:
    """Append one entry. Returns False (and never raises) when it could not."""
    entry = {
        "utc": (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "account": account(actor),
        "page": clean(page, 24),
        "action": clean(action, 32),
        "summary": clean(summary, 200),
        "outcome": outcome if outcome in OUTCOMES else "failed",
        "hub": clean(hub, 64),
        "node": clean(node, 16),
        "target": clean(target, 64),
        "detail": clean(detail, 240),
    }
    target_path = path or path_from_env()
    try:
        gid = _group_id()
        _prepare(target_path, gid)
        lock_path = target_path.with_name(target_path.name + ".lock")
        with open(lock_path, "a", encoding="utf-8") as lock:
            os.chmod(lock_path, 0o600)
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if target_path.exists() and target_path.stat().st_size >= MAX_BYTES:
                    os.replace(target_path, target_path.with_name(target_path.name + ".1"))
            except OSError:
                pass
            with open(target_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")
            _share(target_path, gid)
        return True
    except OSError:
        return False


def read(path: Path | None = None) -> list[dict]:
    """All kept entries, oldest first (for tests and the command line)."""
    target = path or path_from_env()
    entries: list[dict] = []
    for item in (target.with_name(target.name + ".1"), target):
        try:
            lines = item.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                entries.append(value)
    return entries


def env_path(env: object) -> Path:
    """The log under a helper's Env root (tests use a temporary root)."""
    root = Path(getattr(env, "root", "/") or "/")
    return root / str(DEFAULT_PATH).lstrip("/") if root != Path("/") else path_from_env()


def log_web(page: str, raw: str, result: object, summaries: dict, path: Path) -> None:
    """Record one page request whose action is in summaries (read-only
    requests such as the overview are not in it, so they are not logged)."""
    try:
        request = json.loads(raw or "{}")
    except ValueError:
        return
    if not isinstance(request, dict):
        return
    action = request.get("action")
    describe = summaries.get(action) if isinstance(action, str) else None
    if describe is None:
        return
    try:
        summary = describe(request)
    except Exception:  # a summary must never stop the answer
        summary = action
    answer = result if isinstance(result, dict) else {}
    detail = answer.get("error") if answer.get("ok") is not True else answer.get("message")
    record(actor=request.get("actor"), page=page, action=action, summary=summary,
           outcome=outcome_of(answer), detail=detail or "", path=path)
