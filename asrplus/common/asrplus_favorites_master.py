"""Master-side shared Favorites orchestration, run by the pinned SSH puller.

The master ASR file is authoritative. A local edit may propagate to a member
only while the latter matches its last verified common baseline, or after an
explicit, current reconciliation choice. An offline member is never empty.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path
from typing import Any

import asrplus_capacity as capacity
import asrplus_capacity_network as capnet
import asrplus_favorites as fav
import asrplus_favorites_storage as storage
import asrplus_favorites_transport as wire
import asrplus_policy_store as policies
from asrplus_command_integrity import IntegrityError

STATE = "var/lib/asrplus/favorites-sync.json"
LOCK = "var/lib/asrplus/favorites-sync.lock"


def _lock(env):
    path = env.path(LOCK)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = path.open("a+")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def _state(env):
    try:
        value = json.loads(env.path(STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"on": False, "members": {}}
    if (type(value) is not dict or type(value.get("on")) is not bool or
            type(value.get("members")) is not dict):
        raise fav.FavoritesError("Shared Favorites settings need review.")
    return value


def _save(env, state):
    capacity._atomic_json(env.path(STATE), state, 0o600)


def _master(env, manager=None):
    net = capnet.network(env)
    return storage.Storage(env.root, net.controller.node, manager)


def _fresh(record, now):
    seen = record.get("observation", {})
    if not isinstance(seen, dict) or type(seen.get("epoch")) is not int or not 0 <= now - seen["epoch"] <= wire.MAX_AGE:
        return None
    if "error" in seen:
        return None
    return fav.validate(seen.get("rows"))


def _change(env, hub, integrity, wanted):
    # Update only these settings while holding the existing policy lock.
    policies.change_if_needed(hub.id, hub.node, integrity["key"], integrity["keyId"], wanted,
                              root=env.policy)


def tick(env, hub, integrity, status, *, manager=None):
    """One member's authenticated pull, before any signed policy delivery."""
    if not env.path(STATE).exists():
        settings = policies.read(hub.id, env.policy).get("settings") or {}
        if not settings.get(wire.ON) and settings.get(wire.UPDATE) is None:
            return
    with _lock(env):
        state = _state(env)
        previous = policies.read(hub.id, env.policy).get("settings") or {}
        if not state["on"]:
            if previous.get(wire.ON) or previous.get(wire.UPDATE) is not None:
                _change(env, hub, integrity, {wire.ON: 0, wire.UPDATE: None})
            return
        member = state["members"].setdefault(hub.id, {})
        now = int(env.clock())
        reported = status.get("policy")
        reported = reported if isinstance(reported, dict) else {}
        try:
            observed = wire.verify_observation(status.get("favorites"), hub.id, hub.node, integrity, reported, now)
        except (IntegrityError, ValueError, TypeError):
            # No valid observation means no permission to propagate a queued
            # update; only request observation with the signed toggle.
            member.pop("observation", None)
            _save(env, state)
            _change(env, hub, integrity, {wire.ON: 1, wire.UPDATE: None})
            return
        member["observation"] = observed
        try:
            master = _master(env, manager).read()
            current = _fresh(member, now)
            decision = fav.plan(True, master, current, member.get("confirmed"))
            wanted = None
            if decision["status"] == "in sync":
                member["confirmed"] = decision["confirmed"]
                member.pop("approval", None)
            elif current is not None:
                approval = member.get("approval")
                if (isinstance(approval, dict) and approval.get("expected") == fav.fingerprint(current)
                        and approval.get("target") == fav.fingerprint(master)):
                    wanted = {"expected": approval["expected"], "desired": master}
                else:
                    member.pop("approval", None)
                    if decision["status"] == "pending":
                        wanted = {"expected": decision["expected"], "desired": decision["desired"]}
            if wanted is not None:
                prior = previous.get(wire.UPDATE)
                latest = policies.read(hub.id, env.policy)
                if (isinstance(prior, dict) and prior.get("update") == wanted
                        and reported["revision"] == latest.get("revision")):
                    # The member applied the attempted revision but did not
                    # reach its target. Require a fresh explicit reconciliation.
                    member.pop("confirmed", None)
                    member.pop("approval", None)
                    wanted = None
            if wanted is not None:
                wanted = {"revision": reported["revision"], "hash": reported["hash"],
                          "expires": observed["epoch"] + wire.MAX_AGE, "update": wanted}
                old = previous.get(wire.UPDATE)
                if isinstance(old, dict) and all(old.get(k) == wanted[k] for k in ("revision", "hash", "update")) and old.get("expires", 0) >= now:
                    wanted = old
            _save(env, state)
            _change(env, hub, integrity, {wire.ON: 1, wire.UPDATE: wanted})
        except (OSError, ValueError):
            # A master storage problem must revoke any remaining update.
            _save(env, state)
            _change(env, hub, integrity, {wire.ON: 1, wire.UPDATE: None})
            return


def overview(env, *, manager=None):
    with _lock(env):
        state = _state(env)
        net = capnet.network(env)
        result = {"ok": True, "on": state["on"], "nodes": []}
        if not state["on"]:
            return result
        try:
            master = _master(env, manager).read()
        except (OSError, ValueError) as error:
            return result | {"error": str(error)[:200]}
        now = int(env.clock())
        for hub in net.members():
            rec = state["members"].get(hub.id, {})
            current = _fresh(rec, now)
            view = fav.plan(True, master, current, rec.get("confirmed"))
            seen = rec.get("observation", {})
            if current is None and "error" in seen and 0 <= now - seen.get("epoch", -1000000) <= wire.MAX_AGE:
                view = {"status": "unavailable", "error": seen["error"]}
            approval = rec.get("approval")
            if (current is not None and view["status"] == "differs" and isinstance(approval, dict)
                    and approval.get("expected") == fav.fingerprint(current)
                    and approval.get("target") == fav.fingerprint(master)):
                view = {"status": "pending"}
            if "preview" in view:
                view["preview"]["token"] = _hub_token(hub.id, view["preview"]["token"])
            # Only the preview and status need to leave the privileged helper.
            result["nodes"].append({"id": hub.id, "label": hub.label,
                                    **{k: v for k, v in view.items() if k not in ("desired", "expected")}})
        return result


def toggle(env, enabled: Any, *, manager=None):
    if type(enabled) is not bool:
        raise fav.FavoritesError("Sharing must be on or off.")
    with _lock(env):
        state = _state(env)
        if state["on"] != enabled:
            if enabled:
                _master(env, manager).read()  # reject unsupported local files before enabling
            _save(env, {"on": enabled, "members": {}})
    return overview(env, manager=manager)


def _hub_token(hub_id, token):
    return hashlib.sha256((hub_id + ":" + token).encode()).hexdigest()


def resolve(env, hub_id: str, token: str, choice: str, selections=None, order="master", *, manager=None):
    with _lock(env):
        state = _state(env)
        if not state["on"]:
            raise fav.FavoritesError("Shared Favorites is off.")
        hub = capnet.network(env).resolve(hub_id)
        if hub is None or hub.controller or hub.id != hub_id:
            raise fav.FavoritesError("Unknown member.")
        rec = state["members"].get(hub.id, {})
        current = _fresh(rec, int(env.clock()))
        if current is None:
            raise fav.FavoritesError("This member is not reporting fresh Favorites.")
        local = _master(env, manager)
        master = local.read()
        current_token = fav.preview(master, current)["token"]
        if token != _hub_token(hub.id, current_token):
            raise fav.FavoritesError("Favorites changed; review the differences again.")
        wanted = fav.reconcile(master, current, current_token, choice, selections, order=order)
        actual_master = fav.fingerprint(master)
        target = fav.fingerprint(wanted)
        if actual_master != target:
            result = local.compare_and_apply(True, {"expected": actual_master, "desired": wanted})
            if result.get("confirmed") != target:
                raise fav.FavoritesError("Master Favorites changed; review again.")
        # The selected member alone was explicitly approved. Other members
        # still need their own baseline or their own reconciliation.
        rec["approval"] = {"expected": fav.fingerprint(current), "target": target}
        _save(env, state)
    return overview(env, manager=manager)
