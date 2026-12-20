"""Shared Favorites reconciliation, independent of transport and installed paths.

Only verified, fresh observations should be passed to this module. A plan is
not authorisation; the member must compare its current hash with expected
under ASR's Favorites lock before applying a verified signed policy.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

MAX_ROWS = 500
MAX_BYTES = 130_000
DEFAULT_ENABLED = False
NODE = re.compile(r"[0-9]{3,8}\Z")
HASH = re.compile(r"[a-f0-9]{64}\Z")
COLOR = re.compile(r"#[a-fA-F0-9]{6}\Z")


class FavoritesError(ValueError):
    """Invalid or stale Favorites state; do not write anything."""


def _text(value: Any, limit: int, *, empty: bool = False) -> str:
    if (type(value) is not str or len(value) > limit or
            (not empty and not value.strip()) or
            any(unicodedata.category(c).startswith("C") for c in value) or
            "\x24{" in value):
        raise FavoritesError("Invalid favorite text.")
    return value


def _json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def validate(rows: Any) -> list[dict]:
    """Validate a canonical, ordered list; never allow arbitrary commands."""
    if type(rows) is not list or len(rows) > MAX_ROWS:
        raise FavoritesError(f"Expected at most {MAX_ROWS} favorites.")
    result = []
    seen = set()
    for row in rows:
        if type(row) is not dict or set(row) != {"node", "label", "mode", "description", "color"}:
            raise FavoritesError("Invalid favorite fields.")
        node = row["node"]
        if type(node) is not str or not NODE.fullmatch(node) or node in seen:
            raise FavoritesError("Invalid or duplicate favorite node.")
        seen.add(node)
        mode = row["mode"]
        if type(mode) is not int or mode not in (1, 2, 3):
            raise FavoritesError("Unsupported link mode.")
        color = row["color"]
        if type(color) is not str or (color and not COLOR.fullmatch(color)):
            raise FavoritesError("Invalid favorite color.")
        result.append({"node": node, "mode": mode,
                       "label": _text(row["label"], 500),
                       "description": _text(row["description"], 200, empty=True),
                       "color": color.lower()})
    if len(_json(result)) > MAX_BYTES:
        raise FavoritesError("Favorites list is too large.")
    return result


def fingerprint(rows: Any) -> str:
    return hashlib.sha256(_json(validate(rows))).hexdigest()


def _hash(value: Any) -> str:
    if type(value) is not str or not HASH.fullmatch(value):
        raise FavoritesError("Invalid Favorites fingerprint.")
    return value


def plan(enabled: bool, master: Any, member: Any, baseline: str | None) -> dict:
    """Decide whether to push, prompt, wait or record a matching observation.

    None member means offline/unavailable, never an empty list. Baseline is
    the last observed matching fingerprint, *not* the most recently sent one.
    """
    if type(enabled) is not bool:
        raise FavoritesError("Favorites sync must be on or off.")
    if not enabled:
        return {"status": "off"}
    desired = validate(master)
    target = fingerprint(desired)
    if baseline is not None:
        _hash(baseline)
    if member is None:
        return {"status": "offline"}
    current = validate(member)
    observed = fingerprint(current)
    if observed == target:
        return {"status": "in sync", "confirmed": target}
    if baseline == observed:
        return {"status": "pending", "expected": observed, "desired": desired}
    return {"status": "differs", "preview": preview(desired, current)}


def preview(master: Any, member: Any) -> dict:
    left, right = validate(master), validate(member)
    a, b = ({row["node"]: row for row in rows} for rows in (left, right))
    nodes = list(dict.fromkeys([*a, *b]))
    differences = [{"node": node, "master": a.get(node), "member": b.get(node)}
                   for node in nodes if a.get(node) != b.get(node)]
    hashes = {"master": fingerprint(left), "member": fingerprint(right)}
    master_order, member_order = list(a), list(b)
    return {"token": hashlib.sha256(_json(hashes)).hexdigest(), **hashes,
            "differences": differences, "masterOrder": master_order,
            "memberOrder": member_order, "orderDiffers": master_order != member_order}


def reconcile(master: Any, member: Any, token: str, choice: str,
              selections: dict | None = None, *, order: str = "master") -> list[dict]:
    """Explicit whole-list or per-entry choice against a current preview.

    For merge each differing node needs a choice, including absent entries
    (choosing an absent side deletes that entry). Ordering uses the selected
    side followed by entries unique to the other side.
    """
    left, right = validate(master), validate(member)
    view = preview(left, right)
    if _hash(token) != view["token"]:
        raise FavoritesError("Favorites changed; review the differences again.")
    if choice in ("master", "member"):
        if selections is not None:
            raise FavoritesError("Whole-list selection cannot include individual choices.")
        return left if choice == "master" else right
    if choice != "merge" or order not in ("master", "member"):
        raise FavoritesError("Choose the master's list, the member's list, or merge.")
    differences = {row["node"] for row in view["differences"]}
    if (type(selections) is not dict or set(selections) != differences or
            any(side not in ("master", "member") for side in selections.values())):
        raise FavoritesError("Choose a side for every differing favorite.")
    a, b = ({row["node"]: row for row in rows} for rows in (left, right))
    first, second = (a, b) if order == "master" else (b, a)
    result = []
    for node in dict.fromkeys([*first, *second]):
        selected = (a if selections.get(node, "master") == "master" else b).get(node)
        if selected is not None:
            result.append(selected)
    return validate(result)


def validate_update(update: Any) -> dict:
    """Strict typed settings payload to be covered by the existing policy MAC."""
    if type(update) is not dict or set(update) != {"expected", "desired"}:
        raise FavoritesError("Invalid Favorites update.")
    return {"expected": _hash(update["expected"]), "desired": validate(update["desired"])}


def compare_update(enabled: bool, current: Any, update: Any) -> dict:
    """Member-side CAS decision, called under the shared ASR write lock.

    This function does not write. A caller must verify the policy before
    invoking it and re-read the actual written state before acknowledging.
    """
    if type(enabled) is not bool:
        raise FavoritesError("Favorites sync must be on or off.")
    if not enabled:
        return {"status": "off"}
    change = validate_update(update)
    actual = fingerprint(current)
    if actual == fingerprint(change["desired"]):
        return {"status": "in sync", "confirmed": actual}
    if actual != change["expected"]:
        return {"status": "differs", "observed": actual}
    return {"status": "apply", "desired": change["desired"]}


def confirm_update(desired: Any, confirmation: Any) -> dict:
    """Verify a member's post-write, post-read fingerprint acknowledgment.

    The caller must first authenticate the signed confirmation and bind it to
    the intended member and policy revision. This pure check only prevents a
    send or an acknowledgment of a different snapshot from being called sync.
    """
    if type(confirmation) is not dict or set(confirmation) != {"observed"}:
        raise FavoritesError("Invalid Favorites confirmation.")
    expected = fingerprint(desired)
    observed = _hash(confirmation["observed"])
    if observed != expected:
        return {"status": "differs", "expected": expected, "observed": observed}
    return {"status": "in sync", "confirmed": observed}

def validate_delivery(value: Any) -> dict:
    """A one-shot CAS bound to the member policy observed before delivery."""
    if type(value) is not dict or set(value) != {"revision", "hash", "expires", "update"}:
        raise FavoritesError("Invalid Favorites delivery.")
    if (type(value["revision"]) is not int or not 1 <= value["revision"] < 2**31
            or type(value["expires"]) is not int or not 0 < value["expires"] < 2**63):
        raise FavoritesError("Invalid Favorites delivery revision or expiry.")
    return {"revision": value["revision"], "hash": _hash(value["hash"]),
            "expires": value["expires"], "update": validate_update(value["update"])}
