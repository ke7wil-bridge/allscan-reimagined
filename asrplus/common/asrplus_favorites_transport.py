"""Favorites observation and CAS applied only through authenticated policy.

The existing per-member policy MAC authenticates the update and response.
An observation uses the same domain-separated acknowledgment signer with a
distinct kind and strict shape, verified against the reported policy revision.
"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any

import asrplus_favorites as fav
import asrplus_favorites_storage as storage
import asrplus_policy as policy
from asrplus_command_integrity import IntegrityError

ON = "sharedFavoritesOn"
UPDATE = "sharedFavorites"
MAX_AGE = 90


def observation(config: dict, active: dict, integrity: dict, *, root=Path("/"), manager=None) -> dict | None:
    if active["settings"].get(ON) != 1 or active.get("source") != "applied":
        return None
    record: dict[str, Any] = {"kind": "favorites-observation", "node": str(config["node"]),
                              "revision": active["revision"], "hash": active["hash"]}
    try:
        rows = storage.Storage(root, str(config["node"]), manager).read()
        record.update(rows=rows, observed=fav.fingerprint(rows))
    except (OSError, ValueError) as error:
        record.update(error=str(error)[:200])
    return policy.sign_policy_ack(record, str(config["hub"]), integrity["key"], integrity["keyId"])


def verify_observation(raw: Any, hub: str, node: str, integrity: dict, reported: dict, now: int) -> dict:
    record = policy.verify_policy_ack(raw, integrity["key"], integrity["keyId"], hub)
    if (record.get("kind") != "favorites-observation" or record.get("node") != node or
            type(record.get("completedEpoch")) is not int or
            not 0 <= now - record["completedEpoch"] <= MAX_AGE or
            record.get("revision") != reported.get("revision") or
            record.get("hash") != reported.get("hash") or reported.get("source") != "applied"):
        raise IntegrityError("Favorites observation is stale or belongs to a different policy.")
    if "error" in record:
        return {"error": str(record["error"])[:200], "epoch": record["completedEpoch"]}
    rows = fav.validate(record.get("rows"))
    if fav.fingerprint(rows) != record.get("observed"):
        raise IntegrityError("Favorites observation fingerprint mismatch.")
    return {"rows": rows, "observed": record["observed"], "epoch": record["completedEpoch"]}


def apply(config: dict, active: dict, previous: dict, *, root=Path("/"), manager=None, now=None) -> dict:
    if active.get("source") != "applied" or active["settings"].get(ON) != 1:
        return {"status": "off"}
    update = active["settings"].get(UPDATE)
    if update is None:
        return {"status": "observing"}
    now = int(time.time()) if now is None else now
    if (previous.get("source") != "applied" or previous["settings"].get(ON) != 1
            or update["revision"] != previous["revision"] or update["hash"] != previous["hash"]
            or not 0 <= update["expires"] - now <= MAX_AGE):
        return {"status": "stale", "message": "Favorites delivery needs a new observation."}
    try:
        return storage.Storage(root, str(config["node"]), manager).compare_and_apply(True, update["update"])
    except (OSError, ValueError) as error:
        return {"status": "error", "message": str(error)[:200]}
