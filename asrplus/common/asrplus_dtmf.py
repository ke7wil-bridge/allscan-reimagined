#!/usr/bin/env python3
"""Shared custom DTMF buttons: one list for every node. Off by default.

ASR already lets each node keep up to 24 custom DTMF buttons (its Custom Cmd
menu). With sharing on, the master sends one list to every node of the
network as the signed `sharedDtmf` setting, and each node (the master too)
shows exactly that list in ASR. A node keeps its own list aside the first
time and puts it back when sharing is turned off, so turning it off undoes
everything. While off, nothing is sent and no node's buttons are touched.

ASR keeps the buttons in its settings database (`cfg` rows 12, the list as
"Label *command" entries joined by commas, and 15, show the buttons). This
module changes only those two rows.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

import asrplus_capacity as capacity
import asrplus_capacity_network as capnet
import asrplus_policy
import asrplus_policy_store
from asrplus_command_integrity import IntegrityError, load_central_hub

SETTINGS = "etc/asrplus/dtmf.json"
ASR_DB = "etc/allscan/allscan.db"
# The node's own list, kept while the shared one is in force (root only).
KEEP = "var/lib/asrplus/dtmf-own.json"
MOST = asrplus_policy.DTMF_SETTINGS["sharedDtmf"]
CFG_BUTTONS = 12
CFG_SHOW = 15
_ENTRY = re.compile(r"^(.*?)(\*[0-9A-Da-d#;]{1,40})$")


class DtmfError(capacity.CapacityError):
    pass


def clean(commands: Any) -> list[dict]:
    """The list as ASR's own editor would accept it, or a plain refusal."""
    if type(commands) is not list:
        raise DtmfError("The button list is invalid.")
    if len(commands) > MOST:
        raise DtmfError(f"A maximum of {MOST} buttons is supported.")
    rows = []
    for item in commands:
        if type(item) is not dict or set(item) - {"label", "command"}:
            raise DtmfError("The button list is invalid.")
        label = str(item.get("label") or "").strip()
        command = str(item.get("command") or "").strip()
        if not asrplus_policy.DTMF_LABEL.fullmatch(label):
            raise DtmfError("Each button needs a name of 40 characters or fewer, without commas or < >.")
        if not asrplus_policy.DTMF_COMMAND.fullmatch(command):
            raise DtmfError("Each DTMF command must begin with * and use only 0-9, A-D, *, # and ;.")
        rows.append({"label": label, "command": command})
    return rows


# -- ASR's settings database on this node --------------------------------------

def _encode(commands: list[dict]) -> str:
    return ",".join(item["command"] if item["label"] == item["command"]
                    else f"{item['label']} {item['command']}" for item in commands)


def _decode(value: str | None) -> list[dict]:
    rows = []
    for entry in (value or "").split(","):
        match = _ENTRY.match(entry.strip())
        if match:
            label = match.group(1).strip()
            rows.append({"label": label or match.group(2), "command": match.group(2)})
    return rows[:MOST]


def _rows(db: sqlite3.Connection) -> dict[int, str | None]:
    found = dict(db.execute("SELECT cfg_id, val FROM cfg WHERE cfg_id IN (?, ?)", (CFG_BUTTONS, CFG_SHOW)))
    return {key: (None if found.get(key) is None else str(found[key])) for key in (CFG_BUTTONS, CFG_SHOW)}


def read_asr(path: Path) -> list[dict] | None:
    """This node's ASR buttons, read-only. None when ASR's database is missing."""
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return _decode(_rows(db)[CFG_BUTTONS])
        finally:
            db.close()
    except sqlite3.Error:
        return None


def _set(db: sqlite3.Connection, key: int, value: str | None) -> None:
    db.execute("DELETE FROM cfg WHERE cfg_id = ?", (key,))
    if value is not None:
        db.execute("INSERT INTO cfg (cfg_id, val, updated) VALUES (?, ?, ?)", (key, value, int(time.time())))


def _match_owner(path: Path) -> None:
    """Root must not leave journal files the web server cannot write."""
    try:
        owner = path.stat()
        for extra in (path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
            if extra.exists():
                os.chown(extra, owner.st_uid, owner.st_gid)
    except OSError:
        pass


def apply_node(db_path: Path, keep_path: Path, commands: list[dict] | None) -> dict:
    """Bring this node's ASR buttons to the shared list, or back to its own.

    A list: keep the node's own rows once, then write exactly these buttons
    and show them. None: put the kept rows back (if any) and forget them.
    """
    if not db_path.is_file():
        return {"ok": False, "message": "ASR's settings database is not on this node"}
    try:
        db = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            current = _rows(db)
            if commands is None:
                if not keep_path.is_file():
                    db.execute("ROLLBACK")
                    return {"ok": True, "message": "this node keeps its own buttons"}
                kept = json.loads(keep_path.read_text(encoding="utf-8"))
                for key in (CFG_BUTTONS, CFG_SHOW):
                    value = kept.get(str(key))
                    _set(db, key, value if isinstance(value, str) else None)
                db.execute("COMMIT")
                keep_path.unlink()
                return {"ok": True, "message": "this node's own buttons are back"}
            if not keep_path.is_file():
                keep_path.parent.mkdir(parents=True, exist_ok=True)
                capacity._atomic_json(keep_path, {str(key): value for key, value in current.items()}, 0o600)
            _set(db, CFG_BUTTONS, _encode(commands) or None)
            _set(db, CFG_SHOW, None)  # ASR's default: show the buttons
            db.execute("COMMIT")
            return {"ok": True, "message": f"{len(commands)} shared buttons in ASR"}
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()
            _match_owner(db_path)
    except (sqlite3.Error, OSError, ValueError, AttributeError) as error:
        return {"ok": False, "message": f"ASR's buttons could not be changed: {str(error)[:120]}"}


# -- the master's page ---------------------------------------------------------

def settings(env: capnet.Env) -> dict:
    value = capacity._read_json(env.path(SETTINGS))
    value = value if isinstance(value, dict) else {}
    try:
        commands = clean(value.get("commands", []))
    except DtmfError:
        commands = []
    return {"on": value.get("on") is True, "commands": commands}


def overview(env: capnet.Env) -> dict:
    net = capnet.network(env)
    state = settings(env)
    nodes = []
    for hub in [net.controller] + net.members():
        view = {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
                "online": True, "settings": "applied", "note": ""}
        if not hub.controller:
            status = capacity._read_json(env.remote_status / f"{hub.id}.json")
            generated = int((status if isinstance(status, dict) else {}).get("generated_epoch") or 0)
            view["online"] = 0 <= int(env.clock()) - generated <= capnet.STATUS_FRESH
            record = asrplus_policy_store.read(hub.id, env.policy)
            badge = asrplus_policy_store.badge(record) if record else {"state": "default", "message": ""}
            view["settings"], view["note"] = badge["state"], badge["message"]
        nodes.append(view)
    own = read_asr(env.path(ASR_DB)) if not state["on"] else None
    kept = capacity._read_json(env.path(KEEP))
    if state["on"] and isinstance(kept, dict):
        own = _decode(kept.get(str(CFG_BUTTONS)))
    return {"ok": True, "on": state["on"], "commands": state["commands"], "most": MOST,
            "nodes": nodes, "thisNode": own or []}


def save(env: capnet.Env, *, on: Any, commands: Any, actor: str = "") -> dict:
    """Save the shared list and send it to every node (or take it back)."""
    if type(on) is not bool:
        raise DtmfError("Sharing must be on or off.")
    rows = clean(commands)
    if on and not rows:
        raise DtmfError("Add at least one button before sharing.")
    net = capnet.network(env)
    wanted = rows if on else None
    capacity._atomic_json(env.path(SETTINGS), {"on": on, "commands": rows, "changedBy": str(actor)[:80],
                                               "changedAt": int(env.clock())}, 0o600)
    failed = []
    for hub in net.members():
        record = asrplus_policy_store.read(hub.id, env.policy)
        have = (record.get("settings") or {}).get("sharedDtmf")
        if have == wanted:
            continue  # nothing to send (an untouched node stays untouched)
        try:
            integrity = load_central_hub(env.integrity, hub.id)
            asrplus_policy_store.change(hub.id, hub.node, integrity["key"], integrity["keyId"],
                                        {"sharedDtmf": wanted}, root=env.policy)
        except (IntegrityError, OSError) as error:
            failed.append(f"{hub.label} ({str(error)[:80]})")
    here = apply_node(env.path(ASR_DB), env.path(KEEP), wanted)
    if on:
        message = f"Sharing {len(rows)} buttons. Every node shows them in ASR shortly."
    else:
        message = "Sharing is off. Each node gets its own buttons back shortly."
    if not here["ok"]:
        message += f" This node: {here['message']}."
    if failed:
        message += " Not sent to: " + ", ".join(failed) + "."
    return overview(env) | {"message": message}
