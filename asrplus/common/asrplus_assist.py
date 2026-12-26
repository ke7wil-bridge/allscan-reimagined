#!/usr/bin/env python3
"""ASR Assist across the network: what the dashboard's panel may do, and one
set of ASR Assist settings for the nodes. Both live on the master.

1. The panel. ASR Assist on the ASRPlus dashboard runs the same signed
   controls as the buttons. These switches choose which kinds of command it
   accepts; commands for every node at once are off until turned on. They
   never widen what a node allows. The dashboard page reads them from
   /var/lib/asrplus/assist/panel.json (root:www-data 0640, no secrets).
2. The nodes. Off by default. While on, the master sends the chosen nodes the
   signed `assistSettings` setting, and each one (the master too) uses it for
   its own ASR Assist, in ASR's own settings file. A node keeps its own
   settings aside the first time and gets them back when this is turned off or
   the node is unticked. A cloud API key is never read, sent or changed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

import asrplus_assist_format as wire
import asrplus_branding
import asrplus_capacity as capacity
import asrplus_capacity_network as capnet
import asrplus_policy_store
from asrplus_assist_format import AssistError
from asrplus_command_integrity import IntegrityError, load_central_hub

SETTINGS = "etc/asrplus/assist.json"
PANEL_FOLDER = "var/lib/asrplus/assist"
PANEL = PANEL_FOLDER + "/panel.json"
ASR_CONFIG = "etc/allscan-reimagined"
ASR_API = "var/www/html/asr/asr-api.php"
ASR_FILE = "assistant.json"
ASR_KEY = "assistant-key.json"
# This node's own settings, kept while the network's are in force (root only).
KEEP = "var/lib/asrplus/assist-own.json"
MAX_FILE = 65536
# name -> on by default. "allNodes" covers one command that acts on more than one node.
PANEL_SWITCHES = {"on": True, "links": True, "bridges": True, "bans": True, "schedules": True, "allNodes": False}


# -- ASR's own settings file on this node --------------------------------------

def _read_own(path: Path) -> dict | None:
    """ASR's file as a dict, or None. ASR's web user can write this folder, so never
    follow a link there and never take anything but a small ordinary file."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
            return None
        value = json.loads(os.read(handle, MAX_FILE + 1).decode("utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        os.close(handle)
    return value if isinstance(value, dict) else None


def _tolerant(value: Any) -> dict:
    """The known fields of a file ASR or a person wrote, each one valid or its default."""
    value = value if isinstance(value, dict) else {}
    clean = wire.defaults()
    share = value.get("share")
    changes = {name: value.get(name) for name in ("localUrl", "cloudUrl", "model")} | {
        "enabled": value.get("enabled") is True,
        "share": [key for key in share if key in wire.SHARE_KEYS] if isinstance(share, list) else []}
    for name, item in changes.items():
        try:
            clean = wire.check(clean | {name: item})
        except AssistError:
            continue
    try:
        return wire.check(clean | {"provider": value.get("provider")})
    except AssistError:
        return clean


def read_asr(folder: Path) -> dict:
    """This node's ASR Assist settings as ASR would use them (off when there are none)."""
    return _tolerant(_read_own(folder / ASR_FILE))


def _write_own(folder: Path, value: dict) -> None:
    """Replace ASR's file in one step, readable and writable by ASR's web user as before."""
    path = folder / ASR_FILE
    parent = folder.stat()
    descriptor, temporary = tempfile.mkstemp(prefix=f".{ASR_FILE}.", dir=folder)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
            handle.write("\n")
            handle.flush()
            if os.geteuid() == 0:
                os.fchown(handle.fileno(), parent.st_uid, parent.st_gid)
            os.fchmod(handle.fileno(), 0o660)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def apply_node(folder: Path, keep: Path, wanted: dict | None) -> dict:
    """Use the network's settings on this node, or put its own back (wanted is None)."""
    if not folder.is_dir():
        return {"ok": False, "message": "ASR's settings folder is not on this node"}
    try:
        if wanted is None:
            if not keep.is_file():
                return {"ok": True, "message": "this node keeps its own ASR Assist settings"}
            kept = json.loads(keep.read_text(encoding="utf-8"))
            own = kept.get("own") if isinstance(kept, dict) else None
            if not isinstance(own, dict):
                (folder / ASR_FILE).unlink(missing_ok=True)  # there were none before
            else:
                _write_own(folder, own)  # exactly what was there
            keep.unlink()
            return {"ok": True, "message": "this node's own ASR Assist settings are back"}
        settings = wire.check(wanted)
        if not keep.is_file():
            own = _read_own(folder / ASR_FILE)
            keep.parent.mkdir(parents=True, exist_ok=True)
            capacity._atomic_json(keep, {"own": own}, 0o600)
        _write_own(folder, settings)
        return {"ok": True, "message": "using the network's ASR Assist settings"}
    except (OSError, ValueError) as error:
        return {"ok": False, "message": f"ASR Assist settings could not be changed: {str(error)[:120]}"}


def facts(folder: Path, keep: Path, asr_api: Path | None) -> dict:
    """What this node reports to the master (never the key itself, only whether one is saved)."""
    settings = read_asr(folder)
    has: bool | None = None
    if asr_api is not None:
        try:
            has = b"ASR_ASSISTANT_STATE" in asr_api.read_bytes()
        except OSError:
            has = False
    try:
        info = (folder / ASR_KEY).lstat()
        key = stat.S_ISREG(info.st_mode) and info.st_size > 0
    except OSError:
        key = False
    return {"ready": folder.is_dir(), "on": settings["enabled"], "provider": settings["provider"], "key": key,
            "network": keep.is_file(), "asr": has}


# -- the master's page ---------------------------------------------------------

def panel(value: Any) -> dict:
    value = value if isinstance(value, dict) else {}
    return {name: value[name] if type(value.get(name)) is bool else default
            for name, default in PANEL_SWITCHES.items()}


def load(env: capnet.Env) -> dict:
    value = capacity._read_json(env.path(SETTINGS))
    value = value if isinstance(value, dict) else {}
    nodes = value.get("nodes") if isinstance(value.get("nodes"), dict) else {}
    chosen = nodes.get("chosen")
    try:
        settings = wire.check(nodes.get("settings"))
    except AssistError:
        settings = wire.defaults()
    return {"panel": panel(value.get("panel")),
            "nodes": {"on": nodes.get("on") is True, "settings": settings,
                      "chosen": sorted({item for item in chosen if isinstance(item, str)})
                      if isinstance(chosen, list) else None}}


def _store(env: capnet.Env, state: dict, actor: str) -> None:
    capacity._atomic_json(env.path(SETTINGS), state | {"changedBy": str(actor)[:80],
                                                       "changedAt": int(env.clock())}, 0o600)


def save_panel(env: capnet.Env, change: Any, actor: str = "") -> dict:
    if not isinstance(change, dict) or set(change) != set(PANEL_SWITCHES) \
            or any(type(item) is not bool for item in change.values()):
        raise AssistError("Invalid ASR Assist choices.")
    state = load(env)
    state["panel"] = panel(change)
    folder = env.path(PANEL_FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    asrplus_branding._share(folder, folder=True)
    capacity._atomic_json(env.path(PANEL), {"schema": 1} | state["panel"], 0o640)
    asrplus_branding._share(env.path(PANEL))
    _store(env, state, actor)
    return overview(env) | {"message": "Saved. Reload the dashboard to use the new choices."}


def _report(env: capnet.Env, hub: Any) -> tuple[bool, dict | None]:
    """(reporting now, what the node said about ASR Assist or None when its ASRPlus is older)."""
    report = capacity._read_json(env.remote_status / f"{hub.id}.json")
    report = report if isinstance(report, dict) else {}
    online = 0 <= int(env.clock()) - int(report.get("generated_epoch") or 0) <= capnet.STATUS_FRESH
    return online, wire.clean_facts(report.get("assist"))


def overview(env: capnet.Env) -> dict:
    net = capnet.network(env)
    state = load(env)
    share = state["nodes"]
    rows = []
    for hub in [net.controller] + net.members():
        chosen = share["chosen"] is None or hub.id in share["chosen"]
        row = {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
               "chosen": chosen, "online": True, "settings": "applied", "note": ""}
        if hub.controller:
            row["assist"] = wire.clean_facts(facts(env.path(ASR_CONFIG), env.path(KEEP), env.path(ASR_API)))
            row["sent"] = share["on"] and chosen and env.path(KEEP).is_file()
        else:
            row["online"], row["assist"] = _report(env, hub)
            record = asrplus_policy_store.read(hub.id, env.policy)
            badge = asrplus_policy_store.badge(record) if record else {"state": "default", "message": ""}
            row["settings"], row["note"] = badge["state"], badge["message"]
            row["sent"] = (record.get("settings") or {}).get("assistSettings") is not None
        rows.append(row)
    kept = capacity._read_json(env.path(KEEP))
    own = _tolerant(kept.get("own")) if isinstance(kept, dict) else read_asr(env.path(ASR_CONFIG))
    return {"ok": True, "panel": state["panel"], "nodesOn": share["on"], "settings": share["settings"],
            "thisNode": own, "nodes": rows, "items": [{"key": key, "group": group, "label": label}
                                     for key, group, label in wire.SHARE_ITEMS]}


def save_nodes(env: capnet.Env, *, on: Any, settings: Any, chosen: Any, actor: str = "") -> dict:
    """Save the network's ASR Assist settings and send them to the chosen nodes (or take them back)."""
    if type(on) is not bool:
        raise AssistError("This must be on or off.")
    clean = wire.check(settings)
    net = capnet.network(env)
    hubs = [net.controller] + net.members()
    if not isinstance(chosen, list) or any(not isinstance(item, str) for item in chosen) \
            or set(chosen) - {hub.id for hub in hubs}:
        raise AssistError("Choose nodes of this network.")
    if on and not chosen:
        raise AssistError("Choose at least one node.")
    state = load(env)
    # Every node ticked is kept as "all", so a node that joins later is ticked too.
    state["nodes"] = {"on": on, "settings": clean,
                      "chosen": None if set(chosen) == {hub.id for hub in hubs} else sorted(set(chosen))}
    _store(env, state, actor)
    failed, older = [], []
    for hub in net.members():
        wanted = clean if on and hub.id in chosen else None
        have = (asrplus_policy_store.read(hub.id, env.policy).get("settings") or {}).get("assistSettings")
        if have == wanted:
            continue  # nothing to send (an untouched node stays untouched)
        # An older ASRPlus refuses a whole settings message with a name it does not know.
        if have is None and _report(env, hub)[1] is None:
            older.append(hub.label)
            continue
        try:
            integrity = load_central_hub(env.integrity, hub.id)
            asrplus_policy_store.change(hub.id, hub.node, integrity["key"], integrity["keyId"],
                                        {"assistSettings": wanted}, root=env.policy)
        except (IntegrityError, OSError) as error:
            failed.append(f"{hub.label} ({str(error)[:80]})")
    here = apply_node(env.path(ASR_CONFIG), env.path(KEEP),
                      clean if on and net.controller.id in chosen else None)
    message = ("Saved. The chosen nodes use these settings shortly." if on
               else "Off. Each node gets its own ASR Assist settings back shortly.")
    if not here["ok"]:
        message += f" This node: {here['message']}."
    if older:
        message += (" Not sent to: " + ", ".join(older)
                    + ". A node must report in with this version of ASRPlus first; then press Save again.")
    if failed:
        message += " Could not send to: " + ", ".join(failed) + "."
    return overview(env) | {"message": message}


__all__ = ["AssistError", "apply_node", "facts", "load", "overview", "read_asr", "save_nodes", "save_panel"]
