#!/usr/bin/env python3
"""Reconcile ASR exact global callsign bans into one verified Beacon room.

Called under the existing Global Ban lock. No vendor-only ban UI or second
expiration clock. Acknowledged ASR-created entries alone are eligible for
automatic removal; existing external room bans are left alone. Ambiguous
creation is recorded before the call and never silently claimed.
"""
import json
import os
import re
import stat
import tempfile
from pathlib import Path

CALL = re.compile(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}")
ROOM_CALL = re.compile(r"[A-Z0-9][A-Z0-9/.-]{1,31}")
SUFFIXED_CALL = re.compile(r"([A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7})[-/][A-Z0-9]{1,4}")


def base_call(value):
    match = SUFFIXED_CALL.fullmatch(value)
    return match.group(1) if match else value


def vendor_bans(reply):
    rows = reply.get("banned", reply.get("bans"))
    if reply.get("ok") is not True or not isinstance(rows, list):
        raise ValueError("Beacon room ban list unavailable")
    result = set()
    for row in rows:
        call = row.get("callsign") if isinstance(row, dict) else row
        if not isinstance(call, str) or not ROOM_CALL.fullmatch(call):
            raise ValueError("Unrecognized Beacon room ban entry")
        result.add(call)
    return result


def read_state(path, room):
    if not path.exists() and not path.is_symlink():
        return {"schema": 1, "room": room, "owned": [], "pending": []}
    if path.is_symlink():
        raise ValueError("Unsafe Beacon ban ownership state")
    st = path.stat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid() or st.st_mode & 0o077 or st.st_size > 262144:
        raise ValueError("Unsafe Beacon ban ownership state")
    state = json.loads(path.read_text())
    if state.get("schema") != 1 or not isinstance(state.get("room"), str):
        raise ValueError("Invalid Beacon ban ownership state")
    for key in ("owned", "pending"):
        if not isinstance(state.get(key), list) or any(not isinstance(c, str) or not ROOM_CALL.fullmatch(c) for c in state[key]):
            raise ValueError("Invalid Beacon ban ownership entries")
    if set(state["owned"]) & set(state["pending"]):
        raise ValueError("Conflicting Beacon ban ownership state")
    if state["room"] != room:
        if state["owned"] or state["pending"]:
            raise ValueError("Beacon room changed with unreconciled ASR bans")
        state["room"] = room
    return state


def write_state(path, room, owned, pending):
    fd, name = tempfile.mkstemp(prefix=".beacon-global-bans.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"schema": 1, "room": room, "owned": sorted(owned), "pending": sorted(pending)}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        d = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def reconcile(path, room, rules, protected, command, assert_room, participants=()):
    if not isinstance(room, str) or not room or len(room) > 200:
        raise ValueError("Missing Beacon room identity")
    state = read_state(path, room)
    owned, pending = set(state["owned"]), set(state["pending"])
    base_rules = {r for r in rules if CALL.fullmatch(r) and r not in protected}
    unsupported = sorted(set(rules) - base_rules)
    # Match the same base-call normalization as the ASR duration controls.
    # Keep previously managed aliases until their base rule actually expires.
    desired = base_rules | {c for c in set(participants or ()) | owned | pending
                            if ROOM_CALL.fullmatch(c) and base_call(c) in base_rules
                            and c not in protected and base_call(c) not in protected}
    roster_known = participants is not None

    def invoke(*args):
        assert_room()
        result = command(list(args))
        assert_room()
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("Beacon moderation command not acknowledged")
        return result

    def persist():
        write_state(path, room, owned, pending)

    actual = vendor_bans(invoke("bans"))
    # A remotely removed owned ban is no longer ours; if still desired it
    # can be created again with a new acknowledged transaction.
    owned &= actual
    pending &= actual
    if state["owned"] or state["pending"] or desired - actual:
        persist()
    for call in sorted(desired - actual):
        pending.add(call)
        persist()
        invoke("ban", call, "ASR Global Ban")
        actual = vendor_bans(invoke("bans"))
        if call not in actual:
            raise ValueError("Beacon ban not confirmed in room list")
        pending.remove(call)
        owned.add(call)
        persist()
    # Never lift a ban we did not create. A crash or failed acknowledgement
    # leaves an explicit pending record requiring ownership reconciliation.
    for call in sorted(owned - desired):
        if call in protected or base_call(call) in protected:
            raise ValueError("Protected Beacon identity in ownership record")
        invoke("unban", call)
        actual = vendor_bans(invoke("bans"))
        if call in actual:
            raise ValueError("Beacon unban not confirmed in room list")
        owned.remove(call)
        persist()
    verified = not unsupported and not pending and (roster_known or not base_rules) and desired <= actual and not (owned - desired)
    return {"status": "applied" if verified else "partial",
            "verified": verified, "unsupportedRules": unsupported,
            "pendingOwnership": sorted(pending), "rosterAuthoritative": roster_known}
