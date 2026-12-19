#!/usr/bin/env python3
"""Network bans, on the master: one switch, off by default.

ASR stays the source of truth for bans. Its own ban helpers on the master
apply every ban and unban and, when this switch is on, send it to every other
node of the network as a signed command. This module only turns the sharing
on or off (the master's file plus each member's signed `banSharing` setting,
so a member refuses network bans while it is off), shows the master's current
bans, and asks ASR's helpers to ban or unban. It never edits a ban list itself.
"""

from __future__ import annotations

import json
import re
from typing import Any

import asrplus_capacity as capacity
import asrplus_capacity_network as capnet
import asrplus_policy_store
from asrplus_command_integrity import load_central_hub

SETTINGS = "etc/asrplus/bans.json"
GLOBAL_HELPER = "usr/local/sbin/allscan-reimagined-global-ban"
ASL_HELPER = "usr/local/sbin/allscan-reimagined-asl-ban"
DURATIONS = {"15m": "15 minutes", "1h": "1 hour", "1w": "1 week", "30d": "30 days", "permanent": "Permanent"}
CALLSIGN = re.compile(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}")
NODE = re.compile(r"[0-9]{3,10}")
MAX_ROWS = 200


class BansError(capacity.CapacityError):
    pass


def enabled(env: capnet.Env) -> bool:
    value = capacity._read_json(env.path(SETTINGS))
    return isinstance(value, dict) and value.get("on") is True


def save(env: capnet.Env, *, on: Any, actor: str = "") -> dict:
    """Turn network bans on or off for the whole network (master and members)."""
    if type(on) is not bool:
        raise BansError("Network bans must be on or off.")
    net = capnet.network(env)
    capacity._atomic_json(env.path(SETTINGS), {"on": on, "changedBy": str(actor)[:80],
                                               "changedAt": int(env.clock())}, 0o600)
    for hub in net.members():
        record = asrplus_policy_store.read(hub.id, env.policy)
        have = (record.get("settings") or {}).get("banSharing", 0)
        if have == (1 if on else 0):
            continue  # nothing to send (an untouched node stays untouched)
        integrity = load_central_hub(env.integrity, hub.id)
        asrplus_policy_store.change(hub.id, hub.node, integrity["key"], integrity["keyId"],
                                    {"banSharing": 1 if on else 0}, root=env.policy)
    return overview(env)


def _helper_list(env: capnet.Env, helper: str) -> tuple[list, bool]:
    try:
        result = env.run(str(env.path(helper)), "list")
        payload = json.loads(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else {}
    except (OSError, ValueError, IndexError):
        return [], False
    if result.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is not True \
            or not isinstance(payload.get("bans"), list):
        return [], False
    return [row for row in payload["bans"] if isinstance(row, dict)], True


def _int(value: Any) -> int:
    return value if type(value) is int and 0 <= value < 10**11 else 0


def current_bans(env: capnet.Env) -> dict:
    """The master's bans as ASR keeps them: callsigns (Global Ban) and nodes (AllStar)."""
    rows: list[dict] = []
    calls, calls_ok = _helper_list(env, GLOBAL_HELPER)
    for row in calls:
        rule = str(row.get("rule", "")).upper()
        if CALLSIGN.fullmatch(rule):
            rows.append({"kind": "callsign", "value": rule, "createdAt": _int(row.get("createdAt")),
                         "expiresAt": _int(row.get("expiresAt")), "reason": str(row.get("reason", ""))[:160]})
    nodes, nodes_ok = _helper_list(env, ASL_HELPER)
    for row in nodes:
        value = str(row.get("value", ""))
        if row.get("kind") == "node" and NODE.fullmatch(value):
            rows.append({"kind": "node", "value": value, "createdAt": _int(row.get("createdAt")),
                         "expiresAt": _int(row.get("expiresAt")), "reason": str(row.get("reason", ""))[:160]})
    rows.sort(key=lambda item: (-item["createdAt"], item["value"]))
    problems = [name for name, ok in (("callsign", calls_ok), ("node", nodes_ok)) if not ok]
    return {"bans": rows[:MAX_ROWS], "problem": (
        "ASR's " + " and ".join(problems) + " ban list could not be read on this node." if problems else "")}


def overview(env: capnet.Env) -> dict:
    net = capnet.network(env)
    on = enabled(env)
    nodes = []
    for hub in [net.controller] + net.members():
        view = {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
                "allowed": hub.allows("ban"), "online": True, "settings": "applied"}
        if not hub.controller:
            status = capacity._read_json(env.remote_status / f"{hub.id}.json")
            generated = int((status if isinstance(status, dict) else {}).get("generated_epoch") or 0)
            view["online"] = 0 <= int(env.clock()) - generated <= capnet.STATUS_FRESH
            record = asrplus_policy_store.read(hub.id, env.policy)
            view["settings"] = asrplus_policy_store.badge(record)["state"] if record else "default"
        nodes.append(view)
    return {"ok": True, "on": on, "durations": DURATIONS, "nodes": nodes} | (current_bans(env) if on else {"bans": [], "problem": ""})


def _target(kind: Any, value: Any) -> tuple[str, str]:
    text = re.sub(r"-(?:L|R)$", "", str(value or "").strip().upper())
    if kind == "callsign" and CALLSIGN.fullmatch(text):
        return "callsign", text
    if kind == "node" and NODE.fullmatch(text):
        return "node", text
    raise BansError("Enter a callsign such as K1ABC, or an AllStar node number.")


def _apply(env: capnet.Env, verb: str, kind: Any, value: Any, duration: Any, reason: Any, actor: str) -> dict:
    if not enabled(env):
        raise BansError("Network bans are off. Turn them on first.")
    net = capnet.network(env)
    kind, value = _target(kind, value)
    actor = re.sub(r"[^A-Za-z0-9_.@-]", "", actor)[:80] or "asrplus"
    if verb == "ban" and duration not in DURATIONS:
        raise BansError("Pick how long the ban lasts.")
    note = re.sub(r"[\x00-\x1f\x7f]", " ", str(reason or "")).strip()[:160]
    if kind == "node":
        if value in {hub.node for hub in net.hubs}:
            raise BansError("A node of this network cannot be banned.")
        command = [str(env.path(ASL_HELPER)), verb, "--kind", "node", "--value", value, "--actor", actor]
        if verb == "ban":
            command += ["--duration", duration, "--reason", note]
    else:
        command = [str(env.path(GLOBAL_HELPER)), verb, value] + ([duration] if verb == "ban" else []) + ["--actor", actor]
    result = env.run(*command)
    payload: dict = {}
    for line in reversed((result.stdout or "").splitlines()):
        try:
            candidate = json.loads(line)
        except ValueError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
            break
    if result.returncode != 0 or payload.get("ok") is not True:
        raise BansError(str(payload.get("error") or result.stderr or "ASR could not change this ban.")[:200])
    fanout = payload.get("hubFanout") if isinstance(payload.get("hubFanout"), dict) else {}
    failed = sorted(name for name, item in (fanout.get("hubs") or {}).items()
                    if isinstance(item, dict) and item.get("ok") is False)
    what = f"{value} {'banned' if verb == 'ban' else 'unbanned'}"
    message = what + (f", but these nodes did not get it: {', '.join(failed)}." if failed
                      else ". Every node that allows bans gets it shortly.")
    return overview(env) | {"message": message}


def ban(env: capnet.Env, kind: Any, value: Any, duration: Any, reason: Any, actor: str = "") -> dict:
    return _apply(env, "ban", kind, value, duration, reason, actor)


def unban(env: capnet.Env, kind: Any, value: Any, actor: str = "") -> dict:
    return _apply(env, "unban", kind, value, None, "", actor)
