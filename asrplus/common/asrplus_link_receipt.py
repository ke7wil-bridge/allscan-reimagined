"""Link receipts: what a member actually reported for a connect or disconnect.

The member signs its acknowledgment; the controller's endpoint verifies it and
stores the result sealed with the hub's own key. When the dashboard asks, the
seal is checked again, so an edited or swapped file is refused, and a result
that never arrived is shown as "not confirmed" instead of being assumed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
import re
import time
from typing import Any

from asrplus_command_integrity import canonical_json

COMMAND_ID = re.compile(r"^[a-f0-9]{32}$")
LINK_ACTIONS = frozenset({"connect", "disconnect"})
# The command lives 120 s (max 300); allow the node time to answer after that.
GRACE_SECONDS = 60
UNCERTAIN_EXIT = 75
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _mac(record: dict[str, Any], key: bytes) -> str:
    body = canonical_json({name: value for name, value in record.items() if name != "receiptSeal"})
    return hmac.new(key, b"asrplus-link-receipt-v1\0" + body, hashlib.sha256).hexdigest()


def seal(record: dict[str, Any], key: bytes) -> dict[str, Any]:
    """Return the record with a seal over everything in it."""
    sealed = {name: value for name, value in record.items() if name != "receiptSeal"}
    sealed["receiptSeal"] = _mac(sealed, key)
    return sealed


def seal_valid(record: dict[str, Any], key: bytes) -> bool:
    seen = record.get("receiptSeal")
    return isinstance(seen, str) and hmac.compare_digest(seen, _mac(record, key))


def _text(value: Any) -> str:
    return _CONTROL.sub(" ", str(value))[:200].strip()


def evaluate(hub_id: str, local_node: str, command_id: str, result_root: Path,
             queue_root: Path, key: bytes, *, now: int | None = None) -> dict[str, Any]:
    """Receipt state for one command: confirmed, failed, uncertain, pending,
    not-confirmed or refused. Never reports success without a verified receipt."""
    current = int(time.time()) if now is None else int(now)
    if not COMMAND_ID.fullmatch(command_id):
        raise ValueError("invalid command id")
    path = Path(result_root) / hub_id / f"{command_id}.json"
    if path.is_file():
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "refused", "message": "The receipt could not be read or verified."}
        if not isinstance(record, dict):
            return {"state": "refused", "message": "The receipt could not be read or verified."}
        if "receiptSeal" in record:
            if not seal_valid(record, key):
                return {"state": "refused", "message": "The receipt did not verify and was ignored."}
            if (record.get("id") != command_id or record.get("hub") != hub_id
                    or str(record.get("localNode")) != str(local_node)
                    or record.get("action") not in LINK_ACTIONS
                    or not isinstance(record.get("remoteResult"), dict)):
                return {"state": "refused", "message": "The receipt does not match this command."}
            result = record["remoteResult"]
            message = _text(result.get("message", ""))
            if result.get("ok") is True:
                return {"state": "confirmed", "message": message or "The node confirmed it carried out the command."}
            if result.get("exitCode") == UNCERTAIN_EXIT:
                return {"state": "uncertain",
                        "message": message or "The node could not tell; check live status before retrying."}
            return {"state": "failed", "message": message or "The node reported the command failed."}
        return {"state": "not-confirmed",
                "message": "No verified receipt from the node; check live status before retrying."}
    # Nothing back yet: still within the command's life, or never confirmed.
    expires = None
    for name in (f"{command_id}.json", f"{command_id}.inflight"):
        queued = Path(queue_root) / hub_id / name
        try:
            command = json.loads(queued.read_text(encoding="utf-8"))
            expires = int(command.get("expiresEpoch") or 0)
            if command.get("id") != command_id or command.get("hub") != hub_id:
                expires = None
            break
        except (OSError, ValueError, TypeError):
            continue
    if expires and current <= expires + GRACE_SECONDS:
        return {"state": "pending", "message": "Waiting for the node to confirm."}
    return {"state": "not-confirmed",
            "message": "The node did not confirm in time; check live status before retrying."}
