#!/usr/bin/env python3
"""Adopt, part two: bring the network's own capacity and idle values into ASRPlus.

A network that already runs its own capacity limit and idle disconnect keeps
running them after adopt. This part reads their current values (the limit,
the exempt stations, the refusal recording and the idle tiers), shows them in
the adopt scan, and on apply writes the very same values into this package's
network settings and each member's signed settings. Nothing changes what a
node does: every member is "held" (capacity off, enforcement off, idle
disconnect watch-only at most), so the network's own system keeps doing the
work until the operator moves a node over. Rollback removes all of it.

The operator says where each value lives in the adopt profile, so nothing
site-specific ships in the package:

"import": {
  "nodes": ["1998"],
  "limit": {"value": 60},
  "capacityMode": {"file": "/etc/example-capacity/config.json", "key": "mode"},
  "exemptWhitelist": {"file": "/etc/example/station-policy.json", "key": "whitelist", "keys": true},
  "exemptBridges": {"value": ["1990"]},
  "recording": {"file": "/var/lib/asterisk/sounds/custom/example.ulaw", "sha256": "<64 hex>"},
  "idleMode": {"file": "/etc/example-idle/config.json", "key": "mode"},
  "idleTier1": {"stations": {"value": 54}, "seconds": {"value": 7200}},
  "idleTier2": {"stations": {"value": 58}, "minutes": {"value": 60}},
  "idleMinInterval": {"file": "/etc/example-idle/config.json", "key": "minimum_interval"},
  "idleMaxPerHour": {"file": "/etc/example-idle/config.json", "key": "maximum_hourly"},
  "idleProtected": {"file": "/etc/example/station-policy.json", "key": "protected_nodes", "keys": true},
  "memberValues": {"1998": "/etc/asrplus/adopt-values/1998.json"}
}

A source is {"value": ...} (stated by the operator) or {"file": <absolute JSON
file>, "key": "a.b"} (read from the network's own file); "keys": true takes the
names of an object. "nodes" lists the members whose own system runs these
features (default: every member with a command key). Exemptions use the
current capacity settings format (bridges, and the whitelist which is on
whenever it was imported).

Every held member gets the master's values. "memberValues" names, per member, a
copy of what "asrplus adopt values" printed on that member (read-only, same
profile). A member whose own values differ stops the import; a member with no
copy is reported as not checked.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any

import asrplus_policy

NODE = re.compile(r"^[0-9]{3,10}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
SECRET_KEY = re.compile(r"key$|key[._-]|secret|token|passw", re.I)
KEY_PATH = re.compile(r"^[A-Za-z0-9_-]{1,60}(\.[A-Za-z0-9_-]{1,60}){0,5}$")
NAMES = ("nodes", "limit", "capacityMode", "exemptWhitelist", "exemptBridges", "recording", "idleMode",
         "idleTier1", "idleTier2", "idleMinInterval", "idleMaxPerHour", "idleProtected", "memberValues")
CAPACITY_FILES = ("/etc/asrplus/capacity.json", "/etc/asrplus/capacity-recording.json",
                  "/etc/asrplus/capacity-recording.ulaw", "/etc/asrplus/capacity-exemptions.signed.json")
POLICY_DIR = "/var/lib/asrplus/policy"
RECORDING_MIN, RECORDING_MAX = 800, 123_000  # what the capacity module and signed settings accept
MAX_FILE = 4 * 1024 * 1024
IDLE_MODES = {"off": 0, "monitor": 1, "watch": 1, "enforce": 2, False: 0, True: 2}
CAP_MODES = {"monitor": 0, "count": 0, "off": 0, "enforce": 1, False: 0, True: 1}
WORDS = {0: "off", 1: "watch only", 2: "on (enforcing)"}


class ImportProblem(ValueError):
    """A value the network's own system holds cannot be brought over as it is."""


def _clean_path(value: Any) -> str:
    text = str(value)
    if not text.startswith("/") or ".." in text.split("/") or "\0" in text or len(text) > 240:
        raise ImportProblem(f"import path is not a plain absolute path: {text[:60]}")
    return text


def _source(name: str, value: Any) -> dict:
    if not isinstance(value, dict):
        raise ImportProblem(f"import {name}: give {{\"value\": ...}} or {{\"file\": ..., \"key\": ...}}")
    if "value" in value:
        if set(value) - {"value", "keys"}:
            raise ImportProblem(f"import {name}: a stated value takes nothing else")
        return {"value": value["value"], "keys": value.get("keys") is True}
    if set(value) - {"file", "key", "keys"} or not isinstance(value.get("key"), str) \
            or not KEY_PATH.fullmatch(value["key"]):
        raise ImportProblem(f"import {name}: name the file and the key to read, like \"limits.capacity\"")
    if SECRET_KEY.search(value["key"]):
        raise ImportProblem(f"import {name}: adopt never reads keys, secrets, tokens or passwords")
    return {"file": _clean_path(value.get("file", "")), "key": value["key"], "keys": value.get("keys") is True}


def load(raw: Any) -> dict | None:
    """Check the shape of a profile's "import" block (values are checked at scan)."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - set(NAMES):
        unknown = sorted(set(raw) - set(NAMES)) if isinstance(raw, dict) else []
        raise ImportProblem("the profile's import block has unknown entries: " + ", ".join(map(str, unknown))[:120]
                           if unknown else "the profile's import block must be an object")
    out: dict[str, Any] = {}
    for name, value in raw.items():
        if name == "nodes":
            if not isinstance(value, list) or len(value) > 64 or not all(
                    isinstance(item, str) and NODE.fullmatch(item) for item in value):
                raise ImportProblem("import nodes must be a list of node numbers")
            out[name] = sorted(set(value))
        elif name == "memberValues":
            if not isinstance(value, dict) or len(value) > 64 or not all(NODE.fullmatch(item) for item in value):
                raise ImportProblem("import memberValues must name one file per member node number")
            out[name] = {number: _clean_path(item) for number, item in value.items()}
        elif name == "recording":
            if not isinstance(value, dict) or set(value) - {"file", "sha256"} or "file" not in value:
                raise ImportProblem("import recording: give the recording file and, if pinned, its sha256")
            pinned = value.get("sha256")
            if pinned is not None and (not isinstance(pinned, str) or not SHA.fullmatch(pinned.lower())):
                raise ImportProblem("import recording: sha256 must be 64 hex characters")
            out[name] = {"file": _clean_path(value["file"]), "sha256": pinned.lower() if pinned else None}
        elif name in ("idleTier1", "idleTier2"):
            if not isinstance(value, dict) or len(set(value) & {"stations", "percent"}) != 1 \
                    or len(set(value) & {"minutes", "seconds"}) != 1 \
                    or set(value) - {"stations", "percent", "minutes", "seconds"}:
                raise ImportProblem(f"import {name}: give stations or percent, and minutes or seconds")
            out[name] = {key: _source(f"{name}.{key}", item) for key, item in value.items()}
        else:
            out[name] = _source(name, value)
    return out


# ---------------------------------------------------------------- reading


def _read(host, source: dict, cache: dict) -> Any:
    if "value" in source:
        value = source["value"]
    else:
        name = source["file"]
        if name not in cache:
            target = host.path(name)
            try:
                if target.is_symlink() or not target.is_file():
                    raise ImportProblem(f"{name} is not on this node (or is not a plain file)")
                if target.stat().st_size > MAX_FILE:
                    raise ImportProblem(f"{name} is too large to be a settings file")
                cache[name] = json.loads(target.read_text(encoding="utf-8"))
            except ImportProblem:  # a ValueError too: keep its own message
                raise
            except (OSError, UnicodeDecodeError) as error:
                raise ImportProblem(f"{name} cannot be read ({type(error).__name__})") from None
            except ValueError:
                raise ImportProblem(f"{name} is not valid JSON, so nothing can be imported from it") from None
        value = cache[name]
        for part in source["key"].split("."):
            if not isinstance(value, dict) or part not in value:
                raise ImportProblem(f"{name} has no {source['key']}")
            value = value[part]
    if source["keys"]:
        if not isinstance(value, dict):
            raise ImportProblem(f"{_where(source)} is not a list of names")
        value = list(value)
    return value


def _where(source: dict) -> str:
    return "stated in the profile" if "value" in source else f"{source['file']} {source['key']}"


def _whole(name: str, value: Any, low: int, high: int, source: dict) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ImportProblem(f"{name} from {_where(source)} is {str(value)[:30]!r}; "
                           f"ASRPlus takes a whole number from {low} to {high}")
    return value


def _nodes(name: str, value: Any, most: int, source: dict) -> list[str]:
    if not isinstance(value, list):
        raise ImportProblem(f"{name} from {_where(source)} is not a list of node numbers")
    items = [str(item) if type(item) is int else item for item in value]
    bad = [str(item)[:12] for item in items if not isinstance(item, str) or not NODE.fullmatch(item)]
    if bad:
        raise ImportProblem(f"{name} from {_where(source)} has entries that are not node numbers: "
                           + ", ".join(bad[:3]))
    items = sorted(set(items))
    if len(items) > most:
        raise ImportProblem(f"{name} from {_where(source)} lists {len(items)} nodes; ASRPlus holds {most} at most")
    return items


def _mode(name: str, value: Any, table: dict, source: dict) -> int:
    key = value.lower() if isinstance(value, str) else value
    if isinstance(key, (str, bool)) and key in table:
        return table[key]
    if type(value) is int and value in table.values():
        return value
    raise ImportProblem(f"{name} from {_where(source)} is {str(value)[:30]!r}; expected one of "
                       + ", ".join(sorted(str(item) for item in table if isinstance(item, str))))


def _percent(tier: str, stations: int, limit: int) -> int:
    """The percent whose rounded-up share of the limit is exactly this many stations."""
    import asrplus_idle
    for percent in range(50, 101):
        if asrplus_idle.tier_start(limit, percent) == stations:
            return percent
    raise ImportProblem(f"{tier} starts at {stations} stations, which ASRPlus cannot express exactly "
                       f"as a percent (50-100) of the limit {limit}")


# What a difference is called in the report: (path in the values, plain name).
COMPARED = (
    (("values", "limit"), "capacity limit"), (("legacy", "capacityEnforce"), "capacity mode"),
    (("values", "exempt", "bridges"), "exempt bridges"), (("values", "exempt", "whitelist"), "exempt stations"),
    (("values", "recording", "sha256"), "refusal recording"), (("legacy", "idleMode"), "idle disconnect mode"),
    (("values", "idle", "tier1"), "idle tier 1"), (("values", "idle", "tier2"), "idle tier 2"),
    (("values", "idle", "minInterval"), "seconds between idle disconnects"),
    (("values", "idle", "maxPerHour"), "idle disconnects per hour"),
    (("values", "idle", "protected"), "idle-protected stations"))


def _pick(payload: Any, names: tuple) -> Any:
    for name in names:
        payload = payload.get(name) if isinstance(payload, dict) else None
    return payload


def stated(spec: dict) -> list[str]:
    """The entries the operator typed into the profile, which are therefore not read on any node."""
    names = [name for name, item in spec.items() if isinstance(item, dict) and "value" in item]
    for name in ("idleTier1", "idleTier2"):
        names += [f"{name}.{key}" for key, item in spec.get(name, {}).items() if "value" in item]
    return sorted(names)


def member_report(host, spec: dict | None, node: str) -> dict:
    """What this member's own system holds, for the master to compare. Changes nothing."""
    if spec is None:
        raise ImportProblem("the profile has no import block, so there are no values to read")
    own = {name: item for name, item in spec.items() if name not in ("nodes", "memberValues")}
    result = resolve(host, own, [], [], node)
    if result["problems"]:
        raise ImportProblem("; ".join(result["problems"])[:600])
    return {"schema": 1, "node": node, "values": result["values"], "legacy": result["legacy"], "stated": stated(own)}


def _member_differences(host, name: str, number: str, mine: dict, cache: dict) -> list[str]:
    theirs = {}
    for key in ("schema", "node", "values", "legacy"):
        theirs[key] = _read(host, {"file": name, "key": key, "keys": False}, cache)
    if theirs["schema"] != 1 or theirs["node"] != number:
        raise ImportProblem(f"{name} is not what \"asrplus adopt values\" printed on node {number}")
    return [label for names, label in COMPARED if _pick(theirs, names) != _pick(mine, names)]


def resolve(host, spec: dict | None, hubs: list[dict], keyed: list[str], node: str | None) -> dict | None:
    """Read every named value. Returns the values, who gets them, a preview, and problems."""
    if spec is None:
        return None
    import asrplus_capacity_network as capnet
    cache: dict = {}
    problems: list[str] = []
    rows: list[str] = []
    values: dict[str, Any] = {}
    legacy: dict[str, Any] = {}

    def attempt(fn):
        try:
            fn()
        except ImportProblem as error:
            problems.append(str(error))

    spec_limit = asrplus_policy.SETTINGS["capacityLimit"]

    def limit():
        source = spec["limit"]
        values["limit"] = _whole("The capacity limit", _read(host, source, cache), spec_limit[1], spec_limit[2], source)
        rows.append(f"Capacity limit: {values['limit']} ({_where(source)})")
    if "limit" in spec:
        attempt(limit)

    def cap_mode():
        source = spec["capacityMode"]
        legacy["capacityEnforce"] = _mode("The capacity mode", _read(host, source, cache), CAP_MODES, source)
        rows.append("Capacity mode on the existing system: "
                    + ("refuses callers at the limit" if legacy["capacityEnforce"] else "counts only")
                    + " -> ASRPlus holds it as count only; the existing system keeps doing the work")
    if "capacityMode" in spec:
        attempt(cap_mode)

    exempt = {"bridges": [], "whitelist": {"on": False, "nodes": []}}

    def bridges():
        source = spec["exemptBridges"]
        exempt["bridges"] = _nodes("Exempt bridges", _read(host, source, cache), capnet.MAX_BRIDGES, source)
        rows.append(f"Exempt bridges: {len(exempt['bridges'])} ({', '.join(exempt['bridges'][:12]) or 'none'}"
                    f"{', ...' if len(exempt['bridges']) > 12 else ''}) ({_where(source)})")

    def whitelist():
        source = spec["exemptWhitelist"]
        nodes = _nodes("Exempt stations", _read(host, source, cache), capnet.MAX_WHITELIST, source)
        exempt["whitelist"] = {"on": True, "nodes": nodes}
        rows.append(f"Exempt stations (whitelist, on): {len(nodes)} ({', '.join(nodes[:12]) or 'none'}"
                    f"{', ...' if len(nodes) > 12 else ''}) ({_where(source)})")
    if "exemptBridges" in spec:
        attempt(bridges)
    if "exemptWhitelist" in spec:
        attempt(whitelist)
    values["exempt"] = exempt

    def sound():
        item = spec["recording"]
        target = host.path(item["file"])
        try:
            if target.is_symlink() or not target.is_file():
                raise ImportProblem(f"the refusal recording {item['file']} is not on this node")
            if not RECORDING_MIN <= target.stat().st_size <= RECORDING_MAX:
                raise ImportProblem(f"the refusal recording {item['file']} is {target.stat().st_size} bytes; "
                                   f"ASRPlus takes {RECORDING_MIN} to {RECORDING_MAX} bytes of 8 kHz u-law")
            data = target.read_bytes()
        except OSError as error:
            raise ImportProblem(f"the refusal recording {item['file']} cannot be read ({type(error).__name__})") from None
        digest = hashlib.sha256(data).hexdigest()
        if item["sha256"] and digest != item["sha256"]:
            raise ImportProblem(f"the refusal recording {item['file']} does not match its pinned hash "
                               f"(found {digest[:12]}..., expected {item['sha256'][:12]}...)")
        values["recording"] = {"sha256": digest, "bytes": len(data), "file": item["file"]}
        rows.append(f"Refusal recording: {item['file']}, {len(data)} bytes, sha256 {digest}"
                    + (" (matches the pinned hash)" if item["sha256"] else ""))
    if "recording" in spec:
        attempt(sound)

    change: dict[str, Any] = {}

    def idle_mode():
        source = spec["idleMode"]
        legacy["idleMode"] = _mode("Idle disconnect mode", _read(host, source, cache), IDLE_MODES, source)
        change["mode"] = ("off", "monitor", "monitor")[legacy["idleMode"]]
        rows.append(f"Idle disconnect on the existing system: {WORDS[legacy['idleMode']]}"
                    + (" -> ASRPlus holds it as watch only; the existing system keeps doing the work"
                       if legacy["idleMode"] == 2 else ""))
    if "idleMode" in spec:
        attempt(idle_mode)

    def tier(name: str, number: str):
        item = spec[name]
        tier_values: dict[str, Any] = {"on": True}
        if "stations" in item:
            if "limit" not in values:
                raise ImportProblem(f"Idle tier {number} is given in stations, so the import also needs the limit")
            stations = _whole(f"Idle tier {number} stations", _read(host, item["stations"], cache),
                              1, values["limit"], item["stations"])
            tier_values["percent"] = _percent(f"Idle tier {number}", stations, values["limit"])
            start = f"from {stations} stations ({tier_values['percent']}% of {values['limit']})"
        else:
            spec_p = asrplus_policy.SETTINGS[f"idleTier{number}Percent"]
            tier_values["percent"] = _whole(f"Idle tier {number} percent", _read(host, item["percent"], cache),
                                            spec_p[1], spec_p[2], item["percent"])
            start = f"from {tier_values['percent']}% of the limit"
        spec_m = asrplus_policy.SETTINGS[f"idleTier{number}Minutes"]
        if "seconds" in item:
            seconds = _whole(f"Idle tier {number} seconds", _read(host, item["seconds"], cache),
                             60, spec_m[2] * 60, item["seconds"])
            if seconds % 60:
                raise ImportProblem(f"Idle tier {number} waits {seconds} seconds; ASRPlus counts whole minutes")
            tier_values["minutes"] = seconds // 60
        else:
            tier_values["minutes"] = _whole(f"Idle tier {number} minutes", _read(host, item["minutes"], cache),
                                            spec_m[1], spec_m[2], item["minutes"])
        change[f"tier{number}"] = tier_values
        rows.append(f"Idle tier {number}: {start}, idle {tier_values['minutes']} min")

    for name, number in (("idleTier1", "1"), ("idleTier2", "2")):
        if name in spec:
            attempt(lambda name=name, number=number: tier(name, number))

    def whole_setting(name: str, key: str, label: str):
        source = spec[name]
        low, high = asrplus_policy.SETTINGS[name][1:3]
        change[key] = _whole(label, _read(host, source, cache), low, high, source)
        rows.append(f"{label}: {change[key]} ({_where(source)})")
    if "idleMinInterval" in spec:
        attempt(lambda: whole_setting("idleMinInterval", "minInterval", "Seconds between idle disconnects"))
    if "idleMaxPerHour" in spec:
        attempt(lambda: whole_setting("idleMaxPerHour", "maxPerHour", "Idle disconnects per hour"))

    def protected():
        source = spec["idleProtected"]
        change["protected"] = _nodes("Idle-protected stations", _read(host, source, cache), 200, source)
        rows.append(f"Idle-protected stations: {len(change['protected'])} ({_where(source)})")
    if "idleProtected" in spec:
        attempt(protected)

    if not problems:
        try:
            values["idle"] = capnet.merge_idle(capnet.idle_settings({}), capnet.check_idle(change))
        except capnet.capacity.CapacityError as error:
            problems.append(f"The idle settings cannot be held as they are: {error}")
    values.setdefault("limit", asrplus_policy.SETTINGS["capacityLimit"][3])
    if "limit" not in spec:
        rows.append(f"Capacity limit: not imported (ASRPlus default {values['limit']})")

    # Who gets signed settings: members whose own system runs these features.
    members = {hub["node"]: hub for hub in hubs if hub["node"] != node}
    wanted = spec.get("nodes") or sorted(members)
    held, skipped = [], []
    for number in wanted:
        hub = members.get(number)
        if hub is None:
            skipped.append(f"node {number}: " + ("this is the master; its values are kept in the network settings"
                                                 if number == node else "not in the existing node list"))
        elif hub["id"] not in keyed:
            skipped.append(f"{hub['label']} (node {number}): no command key yet, so no signed settings")
        else:
            held.append(hub["id"])
    rows.append("Signed settings (same values, nothing enforced) for: "
                + (", ".join(f"{hub['label']} (node {hub['node']})" for hub in hubs if hub["id"] in held) or "none"))
    rows.extend("Not signed: " + item for item in skipped)
    if spec.get("nodes") and any(number not in members and number != node for number in spec["nodes"]):
        problems.append("import nodes names a node that is not in the existing node list")

    # Every held member gets the master's values, so its own must be the same.
    copies = spec.get("memberValues", {})
    names = {hub["node"]: f"{hub['label']} (node {hub['node']})" for hub in hubs}
    for number in sorted(set(copies) - set(members)):
        problems.append(f"import memberValues names node {number}, which is not a member in the existing node list")
    unchecked, readable = [], not problems
    for hub in hubs:
        number = hub["node"]
        if number not in copies:
            if hub["id"] in held:
                unchecked.append(names[number])
        elif number in members and readable:
            try:
                different = _member_differences(host, copies[number], number,
                                                {"values": values, "legacy": legacy}, cache)
            except ImportProblem as error:
                problems.append(str(error))
                continue
            if different:
                problems.append(f"{names[number]} does not have the same values as this node: " + ", ".join(different))
            else:
                rows.append(f"Compared with {names[number]}: the same")
    if unchecked:
        rows.append("NOT COMPARED, these members may hold different values: " + ", ".join(unchecked)
                    + " (run \"asrplus adopt values\" on each and name the result in memberValues)")
    typed = stated(spec)
    if copies and typed:
        rows.append("Stated in the profile, so not read on any node: " + ", ".join(typed))
    return {"values": values, "legacy": legacy, "held": sorted(held), "rows": rows, "problems": problems}


# ---------------------------------------------------------------- writing


def blockers(host, result: dict) -> list[str]:
    """Files the import would write that already exist. Never overwritten."""
    names = [*CAPACITY_FILES, *(f"{POLICY_DIR}/{hub}.json" for hub in result["held"])]
    return [name for name in names if host.path(name).exists() or host.path(name).is_symlink()]


def files_to_back_up(result: dict) -> list[str]:
    return [*CAPACITY_FILES, *(f"{POLICY_DIR}/{hub}.json" for hub in result["held"]),
            *(f"{POLICY_DIR}/.{hub}.lock" for hub in result["held"])]


def network_settings(result: dict, stamp: int) -> dict:
    values = result["values"]
    return {"enforce": False, "limit": values["limit"], "nodes": [], "held": result["held"],
            "idle": values.get("idle") or {}, "exempt": values["exempt"],
            "changedBy": "adopt (same values as the existing system)", "changedAt": stamp}


def write(host, result: dict, keys: dict[str, tuple[bytes, str]], now: int) -> dict:
    """Write the network settings, the recording and each held member's signed settings."""
    import asrplus_capacity as capacity
    import asrplus_capacity_network as capnet
    import asrplus_capacity_recording as recording
    import asrplus_policy_store
    env = capnet.Env(host.root, clock=lambda: now)
    values = result["values"]
    if values.get("recording"):
        audio = host.path(values["recording"]["file"]).read_bytes()
        if hashlib.sha256(audio).hexdigest() != values["recording"]["sha256"]:
            raise ImportProblem("the refusal recording changed while adopting; nothing more was imported")
        capacity._atomic_bytes(env.path(recording.AUDIO), audio, 0o600)
        capacity._atomic_json(env.path(recording.SETTINGS), {
            "mode": "upload", "name": "imported", "sha256": values["recording"]["sha256"],
            "changedBy": "adopt", "changedAt": now}, 0o600)
    capacity._atomic_json(env.path(capnet.SETTINGS), network_settings(result, now), 0o600)
    net = capnet.network(env)
    current = capnet.load_settings(env, net)
    sound = recording.blob(env)
    if values.get("recording") and (sound is None or sound["sha256"] != values["recording"]["sha256"]):
        raise ImportProblem("the imported refusal recording could not be stored")
    try:
        signed = capnet.signed_list(env, net, current["exempt"])
    except ValueError as error:
        raise ImportProblem(str(error)) from None
    issued = {}
    for hub in net.hubs:
        if hub.id not in result["held"]:
            continue
        key, key_id = keys[hub.id]
        settings = capnet.member_settings(net, current, hub, sound, signed)
        document = asrplus_policy_store.issue(hub.id, hub.node, key, key_id, settings,
                                              note="adopted: same values, nothing enforced",
                                              root=host.path(POLICY_DIR), now=now)
        issued[hub.id] = {"revision": document["revision"], "digest": document["digest"]}
    return issued


def compare(host, state: dict, keys: dict[str, tuple[bytes, str]], fresh: dict | None) -> list[str]:
    """Differences between the imported values, the stored settings and the network's own files."""
    import asrplus_policy_store
    imported = state.get("imported")
    if not imported:
        return []
    problems = []
    if fresh is not None:
        if fresh["problems"]:
            problems.extend("import source: " + item for item in fresh["problems"])
        elif fresh["values"] != imported["values"] or fresh["legacy"] != imported["legacy"]:
            problems.append("the existing system's capacity or idle values changed since adopting")
    for hub, issued in imported["policies"].items():
        record = asrplus_policy_store.read(hub, host.path(POLICY_DIR))
        document = record.get("document") or {}
        if document.get("digest") != issued["digest"]:
            problems.append(f"{hub}: its signed settings changed since adopting")
            continue
        try:
            key, key_id = keys[hub]
            asrplus_policy.verify_policy(document, key, key_id, hub, document.get("localNode"))
        except (KeyError, asrplus_policy.IntegrityError) as error:
            problems.append(f"{hub}: its signed settings do not verify ({error})")
            continue
        settings = asrplus_policy.effective(document["settings"])
        if settings["capacity"] or settings["capacityEnforce"] or settings["idleMode"] > 1:
            problems.append(f"{hub}: its signed settings enforce something")
        if not same_values(settings, imported["values"]):
            problems.append(f"{hub}: its signed settings differ from the imported values")
    return problems


def same_values(settings: dict, values: dict) -> bool:
    """True when one member's signed settings carry exactly the imported values."""
    exempt = values["exempt"]
    extra = set(exempt["bridges"]) | (set(exempt["whitelist"]["nodes"]) if exempt["whitelist"]["on"] else set())
    recording = settings.get("capacityRecording")
    if values.get("recording"):
        if not recording or recording["sha256"] != values["recording"]["sha256"] \
                or hashlib.sha256(base64.b64decode(recording["data"])).hexdigest() != values["recording"]["sha256"]:
            return False
    elif recording:
        return False
    idle = values.get("idle")
    if idle and (settings["idleMode"] != idle["mode"] or settings["idleMinInterval"] != idle["minInterval"]
                 or settings["idleMaxPerHour"] != idle["maxPerHour"] or settings["idleProtected"] != idle["protected"]
                 or any(settings[f"idleTier{n}"] != idle[f"tier{n}"]["on"]
                        or settings[f"idleTier{n}Percent"] != idle[f"tier{n}"]["percent"]
                        or settings[f"idleTier{n}Minutes"] != idle[f"tier{n}"]["minutes"] for n in (1, 2))):
        return False
    return settings["capacityLimit"] == values["limit"] and extra <= set(settings["capacityExempt"])


def load_keys(host, held: list[str]) -> dict[str, tuple[bytes, str]]:
    """Each held member's command key, where the network already keeps it."""
    from asrplus_command_integrity import IntegrityError, load_key
    try:
        integrity = json.loads(host.path("/etc/asrplus/command-integrity.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        integrity = {}
    hubs = integrity.get("hubs") if isinstance(integrity, dict) else None
    keys = {}
    for hub in held:
        entry = (hubs or {}).get(hub)
        if not isinstance(entry, dict) or not entry.get("keyId"):
            raise ImportProblem(f"no command key is set up for {hub}")
        try:
            location = _clean_path(entry.get("keyFile") or f"/etc/asrplus/keys/{hub}.key")
            keys[hub] = (load_key(host.path(location)), str(entry["keyId"]))
        except IntegrityError as error:
            raise ImportProblem(f"{hub}: {error}") from None
    return keys


__all__ = ["ImportProblem", "blockers", "compare", "files_to_back_up", "load", "load_keys", "member_report", "resolve",
           "same_values", "write"]
