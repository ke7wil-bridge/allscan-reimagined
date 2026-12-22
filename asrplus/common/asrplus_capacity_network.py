#!/usr/bin/env python3
"""Capacity limit, on the master: one setting for the whole network.

The operator picks which nodes get the capacity limit, one limit for the
network, and whether it refuses callers (enforce) or only counts. Members get
it as their own signed settings (with this network's node numbers, which are
always exempt); the master's own node gets a root-only local file. Restarts
are only ever started by the operator, one node at a time.
"""

from __future__ import annotations

from pathlib import Path
import secrets
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Callable

import asrplus_capacity as capacity
import asrplus_capacity_recording as recording
import asrplus_idle
import asrplus_network
import asrplus_policy
import asrplus_policy_store
from asrplus_command_integrity import load_central_hub, sign_command

SETTINGS = "etc/asrplus/capacity.json"
COMMAND_TTL = 300
STATUS_FRESH = 60
LIMIT_LOW, LIMIT_HIGH = asrplus_policy.SETTINGS["capacityLimit"][1:3]


class Env(capacity.Env):
    def __init__(self, root: Path | None = None, *, clock: Callable[[], float] = time.time,
                 runner: Callable[..., subprocess.CompletedProcess] | None = None):
        super().__init__(root, clock=clock, runner=runner)
        self.policy = self.path("var/lib/asrplus/policy")
        self.queue = self.path("var/lib/asrplus/queue")
        self.remote_status = self.path("var/lib/asrplus/remote-status")
        self.integrity = self.path("etc/asrplus/command-integrity.json")


def network(env: Env) -> asrplus_network.Network:
    return asrplus_network.load(env.path(capacity.NETWORK))


def load_settings(env: Env, net: asrplus_network.Network | None = None) -> dict:
    net = net or network(env)
    value = capacity._read_json(env.path(SETTINGS))
    value = value if isinstance(value, dict) else {}
    ids = {hub.id for hub in net.hubs}
    limit = value.get("limit")
    return {"enforce": value.get("enforce") is True,
            "limit": limit if type(limit) is int and LIMIT_LOW <= limit <= LIMIT_HIGH else 60,
            "nodes": sorted({item for item in value.get("nodes") or [] if item in ids}),
            # Members whose capacity limit still runs on the network's own
            # (adopted) system: they hold the same values in their signed
            # settings but run nothing from this package (see member_settings).
            "held": sorted({item for item in value.get("held") or [] if item in ids}),
            "idle": idle_settings(value.get("idle")),
            "exempt": exempt_settings(value.get("exempt"))}


MAX_BRIDGES = 50
MAX_WHITELIST = 200


def exempt_settings(value: Any) -> dict:
    """The operator's exemptions, always complete: bridges (always exempt) and the optional whitelist."""
    value = value if isinstance(value, dict) else {}
    whitelist = value.get("whitelist") if isinstance(value.get("whitelist"), dict) else {}

    def nodes(items: Any, most: int) -> list[str]:
        items = items if isinstance(items, list) else []
        return sorted({item for item in items if isinstance(item, str) and capacity.NODE.fullmatch(item)})[:most]

    return {"bridges": nodes(value.get("bridges"), MAX_BRIDGES),
            "whitelist": {"on": whitelist.get("on") is True, "nodes": nodes(whitelist.get("nodes"), MAX_WHITELIST)}}


def check_exempt(value: Any) -> dict:
    """Refuse anything malformed in a requested exemption change (plain-language reasons)."""
    if not isinstance(value, dict) or set(value) - {"bridges", "whitelist"}:
        raise capacity.CapacityError("Invalid exemption settings.")

    def check_nodes(items: Any, most: int, label: str) -> None:
        if not isinstance(items, list) or len(items) > most \
                or any(not isinstance(item, str) or not capacity.NODE.fullmatch(item) for item in items):
            raise capacity.CapacityError(f"{label} must be node numbers ({most} at most).")

    if "bridges" in value:
        check_nodes(value["bridges"], MAX_BRIDGES, "Bridges")
    whitelist = value.get("whitelist")
    if whitelist is not None:
        if not isinstance(whitelist, dict) or set(whitelist) - {"on", "nodes"}:
            raise capacity.CapacityError("Invalid whitelist settings.")
        if "on" in whitelist and type(whitelist["on"]) is not bool:
            raise capacity.CapacityError("The whitelist must be on or off.")
        if "nodes" in whitelist:
            check_nodes(whitelist["nodes"], MAX_WHITELIST, "Whitelisted stations")
    return value


def merge_exempt(current: dict, change: dict) -> dict:
    merged = {"bridges": list(current["bridges"]), "whitelist": dict(current["whitelist"])}
    if "bridges" in change:
        merged["bridges"] = sorted(set(change["bridges"]))
    for key, item in (change.get("whitelist") or {}).items():
        merged["whitelist"][key] = sorted(set(item)) if key == "nodes" else item
    return merged


def extra_exempt(exempt: dict) -> list[str]:
    """Nodes exempt beyond the network's own: bridges always, the whitelist only while it is on."""
    return sorted(set(exempt["bridges"]) | (set(exempt["whitelist"]["nodes"]) if exempt["whitelist"]["on"] else set()))


IDLE_KEYS = {"mode", "tier1", "tier2", "minInterval", "maxPerHour", "protected"}


def idle_settings(value: Any) -> dict:
    """The network's idle disconnect settings, always complete and within limits."""
    value = value if isinstance(value, dict) else {}
    tier1 = value.get("tier1") if isinstance(value.get("tier1"), dict) else {}
    tier2 = value.get("tier2") if isinstance(value.get("tier2"), dict) else {}
    return asrplus_idle.clean({
        "idleMode": value.get("mode"), "idleTier1": tier1.get("on"), "idleTier1Percent": tier1.get("percent"),
        "idleTier1Minutes": tier1.get("minutes"), "idleTier2": tier2.get("on"),
        "idleTier2Percent": tier2.get("percent"), "idleTier2Minutes": tier2.get("minutes"),
        "idleMinInterval": value.get("minInterval"), "idleMaxPerHour": value.get("maxPerHour"),
        "idleProtected": value.get("protected")})


def check_idle(value: Any) -> dict:
    """Refuse anything out of range in a requested idle change (plain-language reasons)."""
    if not isinstance(value, dict) or set(value) - IDLE_KEYS:
        raise capacity.CapacityError("Invalid idle disconnect settings.")
    spec = asrplus_policy.SETTINGS

    def whole(item: Any, name: str, label: str) -> int:
        _, low, high, _ = spec[name]
        if type(item) is not int or not low <= item <= high:
            raise capacity.CapacityError(f"{label} must be a whole number from {low} to {high}.")
        return item

    if "mode" in value and value["mode"] not in ("off", "monitor", "enforce"):
        raise capacity.CapacityError("Idle disconnect must be off, watch only, or on.")
    for number, name in (("1", "tier1"), ("2", "tier2")):
        tier = value.get(name)
        if tier is None:
            continue
        if not isinstance(tier, dict) or set(tier) - {"on", "percent", "minutes"}:
            raise capacity.CapacityError(f"Invalid tier {number} settings.")
        if "on" in tier and type(tier["on"]) is not bool:
            raise capacity.CapacityError(f"Tier {number} must be on or off.")
        if "percent" in tier:
            whole(tier["percent"], f"idleTier{number}Percent", f"Tier {number} percent")
        if "minutes" in tier:
            whole(tier["minutes"], f"idleTier{number}Minutes", f"Tier {number} idle minutes")
    if "minInterval" in value:
        whole(value["minInterval"], "idleMinInterval", "Seconds between disconnects")
    if "maxPerHour" in value:
        whole(value["maxPerHour"], "idleMaxPerHour", "Disconnects per hour")
    if "protected" in value:
        items = value["protected"]
        if not isinstance(items, list) or len(items) > 200 \
                or any(not isinstance(item, str) or not capacity.NODE.fullmatch(item) for item in items):
            raise capacity.CapacityError("Protected stations must be node numbers (200 at most).")
    return value


def merge_idle(current: dict, change: dict) -> dict:
    merged = {"mode": current["mode"], "tier1": dict(current["tier1"]), "tier2": dict(current["tier2"]),
              "minInterval": current["minInterval"], "maxPerHour": current["maxPerHour"],
              "protected": list(current["protected"])}
    if "mode" in change:
        merged["mode"] = {"off": 0, "monitor": 1, "enforce": 2}[change["mode"]]
    for name in ("tier1", "tier2"):
        for key, item in (change.get(name) or {}).items():
            merged[name][key] = int(item) if key == "on" else item
    for key in ("minInterval", "maxPerHour"):
        if key in change:
            merged[key] = change[key]
    if "protected" in change:
        merged["protected"] = sorted(set(change["protected"]))
    if merged["tier1"]["on"] and merged["tier2"]["on"] and merged["tier2"]["percent"] <= merged["tier1"]["percent"]:
        raise capacity.CapacityError("Tier 2 must start at a higher percent than tier 1.")
    if merged["tier1"]["on"] and merged["tier2"]["on"] and merged["tier2"]["minutes"] > merged["tier1"]["minutes"]:
        raise capacity.CapacityError("Tier 2 is for a fuller node, so its idle time cannot be longer than tier 1's.")
    if merged["mode"] and not (merged["tier1"]["on"] or merged["tier2"]["on"]):
        raise capacity.CapacityError("Turn on at least one tier, or set idle disconnect to off.")
    return merged


def idle_policy(idle: dict, on: int) -> dict:
    """The idle settings one node gets (all defaults when the node is not included)."""
    if not on:
        return {name: asrplus_policy.SETTINGS[name][3] for name in asrplus_idle.SETTING_NAMES} | {"idleProtected": []}
    return {"idleMode": idle["mode"], "idleTier1": idle["tier1"]["on"], "idleTier1Percent": idle["tier1"]["percent"],
            "idleTier1Minutes": idle["tier1"]["minutes"], "idleTier2": idle["tier2"]["on"],
            "idleTier2Percent": idle["tier2"]["percent"], "idleTier2Minutes": idle["tier2"]["minutes"],
            "idleMinInterval": idle["minInterval"], "idleMaxPerHour": idle["maxPerHour"],
            "idleProtected": idle["protected"]}


def _queue_command(env: Env, hub: asrplus_network.Hub, fields: dict) -> str:
    integrity = load_central_hub(env.integrity, hub.id)
    command = {"id": secrets.token_hex(16), "hub": hub.id, "localNode": hub.node,
               "requestedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")} | fields
    command = sign_command(command, integrity["key"], integrity["keyId"], ttl=COMMAND_TTL,
                           now=int(env.clock()))
    folder = env.queue / hub.id
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    capacity._atomic_json(folder / f"{command['id']}.json", command, 0o600)
    return command["id"]


def _start_local_apply(env: Env) -> None:
    if env.root == Path("/"):
        env.run("systemctl", "start", "--no-block", "asrplus-capacity-apply.service")


def save(env: Env, *, enforce: Any = None, limit: Any = None, nodes: Any = None,
         idle: Any = None, exempt: Any = None, actor: str = "") -> dict:
    """Change the network's capacity settings and send each node its share."""
    net = network(env)
    current = load_settings(env, net)
    if enforce is not None:
        if type(enforce) is not bool:
            raise capacity.CapacityError("Enforce must be on or off.")
        current["enforce"] = enforce
    if limit is not None:
        if type(limit) is not int or not LIMIT_LOW <= limit <= LIMIT_HIGH:
            raise capacity.CapacityError(f"The limit must be a whole number from {LIMIT_LOW} to {LIMIT_HIGH}.")
        current["limit"] = limit
    if nodes is not None:
        if not isinstance(nodes, list) or len(nodes) > 64:
            raise capacity.CapacityError("List the nodes to include.")
        chosen = set()
        for item in nodes:
            hub = net.resolve(str(item)) or net.by_node(str(item))
            if hub is None:
                raise capacity.CapacityError(f"{str(item)[:40]} is not in this network.")
            chosen.add(hub.id)
        current["nodes"] = sorted(chosen)
    if idle is not None:
        current["idle"] = merge_idle(current["idle"], check_idle(idle))
    if exempt is not None:
        current["exempt"] = merge_exempt(current["exempt"], check_exempt(exempt))
    current["changedBy"] = str(actor)[:80]
    current["changedAt"] = int(env.clock())
    capacity._atomic_json(env.path(SETTINGS), current, 0o600)
    push(env, net, current)
    return overview(env)


def member_settings(net: asrplus_network.Network, current: dict, hub: asrplus_network.Hub,
                    sound: dict | None) -> dict:
    """The capacity and idle settings one node gets.

    A held member (its limit still runs on the network's own adopted system)
    carries the same limit, exemptions, recording and idle tiers, but with
    capacity, enforcement and idle enforcement off, so nothing on it changes.
    """
    on = 1 if hub.id in current["nodes"] else 0
    held = not on and not hub.controller and hub.id in current.get("held", [])
    exempt = sorted({item.node for item in net.hubs} | set(extra_exempt(current["exempt"])))
    wanted = {"capacity": on, "capacityEnforce": 1 if current["enforce"] and on else 0,
              "capacityLimit": current["limit"], "capacityExempt": exempt,
              "capacityRecording": sound if on or held else None}
    wanted |= idle_policy(current["idle"], 1 if on or held else 0)
    if held:
        wanted["idleMode"] = min(wanted["idleMode"], 1)  # watch only, never enforce
    return wanted


def push(env: Env, net: asrplus_network.Network | None = None, current: dict | None = None) -> None:
    """Send every node its settings (members: signed policy; master: local file)."""
    net = net or network(env)
    current = current or load_settings(env, net)
    extra = extra_exempt(current["exempt"])
    for hub in net.hubs:
        on = 1 if hub.id in current["nodes"] else 0
        held = not on and not hub.controller and hub.id in current["held"]
        sound = recording.blob(env) if on or held else None
        wanted = member_settings(net, current, hub, sound)
        if hub.controller:
            local = {key: value for key, value in wanted.items()
                     if key not in {"capacityExempt", "capacityRecording"}} | {"capacityExtraExempt": extra}
            if sound:
                local["capacityRecording"] = sound["sha256"]
                capacity._atomic_bytes(env.path("etc/asrplus/capacity-recording.ulaw"),
                                       recording.base64.b64decode(sound["data"]), 0o600)
            if capacity._read_json(env.path(capacity.LOCAL_SETTINGS)) != local:
                capacity._atomic_json(env.path(capacity.LOCAL_SETTINGS), local, 0o600)
            _start_local_apply(env)
            continue
        record = asrplus_policy_store.read(hub.id, env.policy)
        have = asrplus_policy.effective(record.get("settings"))
        if not on and not held and have.get("capacity") == 0 and not record.get("settings", {}).get("capacityExempt") \
                and not have.get("capacityRecording"):
            continue  # never touched: leave its settings alone
        if all(have.get(key) == value for key, value in wanted.items()):
            continue
        integrity = load_central_hub(env.integrity, hub.id)
        asrplus_policy_store.change(hub.id, hub.node, integrity["key"], integrity["keyId"],
                                    wanted, root=env.policy)


def node_view(env: Env, hub: asrplus_network.Hub, current: dict) -> dict:
    now = int(env.clock())
    view = {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
            "included": hub.id in current["nodes"], "online": True, "settings": "applied"}
    if hub.controller:
        node = capacity.status(env)
    else:
        status = capacity._read_json(env.remote_status / f"{hub.id}.json")
        status = status if isinstance(status, dict) else {}
        generated = int(status.get("generated_epoch") or 0)
        view["online"] = 0 <= now - generated <= STATUS_FRESH
        node = status.get("capacity") if isinstance(status.get("capacity"), dict) else None
        record = asrplus_policy_store.read(hub.id, env.policy)
        view["settings"] = asrplus_policy_store.badge(record)["state"] if record else "default"
    view["node_status"] = _clean_node(node)
    return view


def _clean_node(node: Any) -> dict | None:
    if not isinstance(node, dict):
        return None
    live = node.get("live") if isinstance(node.get("live"), dict) else None

    def number(value: Any) -> int | None:
        return value if type(value) is int and 0 <= value <= 1_000_000 else None

    idle = asrplus_idle.clean_view(node.get("idle"))
    return ({"idle": idle} if idle is not None else {}) | {
        "phase": node.get("phase") if node.get("phase") in {"off", "installed", "removing"} else "off",
        "restartNeeded": node.get("restartNeeded") is True,
        "recording": node.get("recording") is True,
        "recordingProblem": str(node.get("recordingProblem") or "")[:200],
        "message": str(node.get("message") or "")[:300],
        "live": None if live is None else {
            "connected": number(live.get("connected")), "exempt": number(live.get("exempt")),
            "limit": number(live.get("limit")), "enforce": live.get("enforce") is True,
            "refused24h": number(live.get("refused24h")), "overLimit24h": number(live.get("overLimit24h")),
            "available": live.get("available") is True, "problem": str(live.get("problem") or "")[:120]},
    }


def overview(env: Env) -> dict:
    net = network(env)
    current = load_settings(env, net)
    hubs = [net.controller] + net.members()
    return {"ok": True, "enforce": current["enforce"], "limit": current["limit"],
            "limitRange": [LIMIT_LOW, LIMIT_HIGH],
            "recording": recording_view(env),
            "idle": idle_view(current["idle"]),
            "exempt": exempt_view(current["exempt"], net),
            "nodes": [node_view(env, hub, current) for hub in hubs]}


def exempt_view(exempt: dict, net: asrplus_network.Network) -> dict:
    return {"bridges": exempt["bridges"], "whitelist": exempt["whitelist"],
            "network": sorted({hub.node for hub in net.hubs}),
            "most": {"bridges": MAX_BRIDGES, "whitelist": MAX_WHITELIST}}


def idle_view(idle: dict) -> dict:
    spec = asrplus_policy.SETTINGS
    return {"mode": {0: "off", 1: "monitor", 2: "enforce"}[idle["mode"]],
            "tier1": {"on": idle["tier1"]["on"] == 1, "percent": idle["tier1"]["percent"],
                      "minutes": idle["tier1"]["minutes"]},
            "tier2": {"on": idle["tier2"]["on"] == 1, "percent": idle["tier2"]["percent"],
                      "minutes": idle["tier2"]["minutes"]},
            "minInterval": idle["minInterval"], "maxPerHour": idle["maxPerHour"], "protected": idle["protected"],
            "ranges": {name: list(spec[name][1:3]) for name in asrplus_idle.SETTING_NAMES if name != "idleMode"}}


def recording_view(env: Env) -> dict:
    current = recording.load(env)
    return {"mode": current["mode"], "text": current["text"], "voice": current["voice"], "name": current["name"],
            "seconds": current["seconds"], "hasAudio": bool(current["sha256"]), "voices": recording.voices(env),
            "maxSeconds": recording.MAX_SECONDS, "maxText": recording.MAX_TEXT}


def save_recording(env: Env, action: str, *, text: Any = None, voice: Any = None, name: Any = None,
                   data: Any = None, actor: str = "") -> dict:
    """Make, turn off or turn on the refusal recording, then send every node its copy."""
    if action == "recording-text":
        recording.set_text(env, text, voice, actor)
    elif action == "recording-upload":
        recording.set_upload(env, name, data, actor)
    elif action == "recording-off":
        recording.turn_off(env, actor)
    elif action == "recording-on":
        recording.turn_on(env, actor)
    else:
        raise capacity.CapacityError("Unknown recording action.")
    push(env)
    return overview(env) | {"message": "Recording saved." if action != "recording-off" else "Recording turned off."}


def recording_preview(env: Env) -> dict:
    wav = recording.preview_wav(env)
    if wav is None:
        raise capacity.CapacityError("There is no recording to play.")
    return {"ok": True, "wav": recording.base64.b64encode(wav).decode("ascii")}


def restart(env: Env, node: str, actor: str = "") -> dict:
    """Restart Asterisk on one node, only when its capacity change waits for it."""
    net = network(env)
    hub = net.resolve(str(node)) or net.by_node(str(node))
    if hub is None:
        raise capacity.CapacityError("That node is not in this network.")
    if hub.controller:
        result = capacity.restart(env)
        if not result.get("ok"):
            raise capacity.CapacityError(result.get("message", "Asterisk was not restarted."))
        return overview(env) | {"message": result["message"]}
    view = node_view(env, hub, load_settings(env, net))
    if not (view["node_status"] or {}).get("restartNeeded"):
        raise capacity.CapacityError(f"{hub.label} does not need a restart.")
    _queue_command(env, hub, {"action": "capacity-restart"})
    return overview(env) | {"message": f"Restart sent to {hub.label}. It restarts when the master next reaches it."}


__all__ = ["Env", "load_settings", "overview", "push", "recording_preview", "restart", "save", "save_recording"]
