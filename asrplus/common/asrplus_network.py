"""ASRPlus network definition: which nodes form a network and what each may do.

Replaces hub names, node numbers and per-hub rules that were written into the
controller, endpoint and token helpers. One JSON file per controller, owned by
root and never shipped in the package. A missing or invalid file fails closed:
no hub resolves, so no command is authorized.

Schema 1:

{
  "schema": 1,
  "networkId": "example-net",
  "name": "Example Network",
  "hubs": [
    {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": true},
    {"id": "hub-b", "node": "1998", "label": "Hub B", "aliases": ["b"],
     "actions": ["connect", "disconnect", "ban", "unban", "ban-list"],
     "permanentLinks": false,
     "notify": {"identity": "/root/.ssh/asrplus-notify-hub-b",
                "target": "root@hub-b.example", "hostKeyAlias": "hub-b"}}
  ]
}

`actions` defaults to every control action except remote bridge control on members; listing them marks the member as
restricted, and its endpoint then refuses any other queued action except
signed updates. `permanentLinks` defaults to true. `notify` is optional: an
immediate forced-command wake-up for a member whose agent otherwise polls on
a timer. `endpointCommands` optionally limits which forced-command requests a
member's key may make (default: all; see asrplus-remote-endpoint).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any

DEFAULT_PATH = Path(os.environ.get(
    "ASRPLUS_NETWORK_CONFIG", "/etc/allscan-reimagined/asrplus-network.json"))
SCHEMA = 1
HUB_ID = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
NODE = re.compile(r"^[0-9]{3,10}$")
NETWORK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
LABEL = re.compile(r"^[^\x00-\x1f\x7f]{1,48}$")
SSH_TARGET = re.compile(r"^[a-z_][a-z0-9_-]{0,31}@[A-Za-z0-9.:-]{1,253}$")
ADDRESS = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$|^[0-9a-fA-F:]{2,39}$")
HOST_ALIAS = re.compile(r"^[A-Za-z0-9.:-]{1,253}$")
CONTROL_ACTIONS = frozenset({"connect", "disconnect", "drop-client", "bridge-control",
                             "ban", "unban", "ban-list", "schedule-set"})
ENDPOINT_COMMAND = re.compile(r"^[a-z][a-z-]{1,31}$")


class NetworkError(ValueError):
    """The network definition is missing or invalid."""


@dataclass(frozen=True)
class Notify:
    identity: str
    target: str
    host_key_alias: str


@dataclass(frozen=True)
class Hub:
    id: str
    node: str
    label: str
    controller: bool = False
    aliases: tuple[str, ...] = ()
    actions: frozenset[str] = CONTROL_ACTIONS
    permanent_links: bool = True
    notify: Notify | None = None
    restricted: bool = False
    endpoint_commands: frozenset[str] | None = None
    address: str = ""

    def endpoint_allows(self, command: str) -> bool:
        return self.endpoint_commands is None or command in self.endpoint_commands

    def allows(self, action: str, permanent: bool = False) -> bool:
        """Whether this hub accepts a control action (ban-result is a read)."""
        if action == "ban-result":
            return not self.controller
        if action not in self.actions:
            return False
        return not (permanent and not self.permanent_links)


@dataclass(frozen=True)
class Network:
    id: str
    name: str
    hubs: tuple[Hub, ...]
    _names: dict[str, Hub] = field(default_factory=dict, repr=False, compare=False)

    @property
    def controller(self) -> Hub:
        return next(hub for hub in self.hubs if hub.controller)

    def members(self) -> list[Hub]:
        """Remote hubs in stable id order (the controller is not a member)."""
        return sorted((hub for hub in self.hubs if not hub.controller), key=lambda hub: hub.id)

    def resolve(self, name: str) -> Hub | None:
        """Hub for an id or alias (case-insensitive), or None."""
        return self._names.get(str(name).lower())

    def by_node(self, node: str) -> Hub | None:
        return next((hub for hub in self.hubs if hub.node == str(node)), None)


def _strings(value: Any, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise NetworkError(f"{what} must be a list of strings")
    return value


def _hub(entry: Any, index: int) -> Hub:
    if not isinstance(entry, dict):
        raise NetworkError(f"hub {index} must be an object")
    unknown = set(entry) - {"id", "node", "label", "controller", "aliases", "actions",
                            "permanentLinks", "notify", "endpointCommands", "address"}
    if unknown:
        raise NetworkError(f"hub {index} has unknown keys: {', '.join(sorted(unknown))}")
    hub_id, node = entry.get("id"), entry.get("node")
    if not isinstance(hub_id, str) or not HUB_ID.fullmatch(hub_id):
        raise NetworkError(f"hub {index} id is invalid")
    if not isinstance(node, str) or not NODE.fullmatch(node):
        raise NetworkError(f"hub {hub_id} node is invalid")
    label = entry.get("label", hub_id)
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        raise NetworkError(f"hub {hub_id} label is invalid")
    controller = entry.get("controller", False)
    permanent = entry.get("permanentLinks", True)
    if not isinstance(controller, bool) or not isinstance(permanent, bool):
        raise NetworkError(f"hub {hub_id} flags must be true or false")
    aliases = tuple(_strings(entry.get("aliases", []), f"hub {hub_id} aliases"))
    for alias in aliases:
        if not HUB_ID.fullmatch(alias):
            raise NetworkError(f"hub {hub_id} alias {alias!r} is invalid")
    actions = frozenset(_strings(entry.get("actions", sorted(CONTROL_ACTIONS if controller else CONTROL_ACTIONS - {"bridge-control"})),
                                 f"hub {hub_id} actions"))
    if not actions <= CONTROL_ACTIONS:
        raise NetworkError(f"hub {hub_id} has unknown actions: "
                           + ", ".join(sorted(actions - CONTROL_ACTIONS)))
    endpoint = None
    if "endpointCommands" in entry:
        endpoint = frozenset(_strings(entry["endpointCommands"], f"hub {hub_id} endpointCommands"))
        if controller or not all(ENDPOINT_COMMAND.fullmatch(name) for name in endpoint):
            raise NetworkError(f"hub {hub_id} endpointCommands is invalid")
    address = entry.get("address", "")
    if address != "" and (controller or not isinstance(address, str) or not ADDRESS.fullmatch(address)):
        raise NetworkError(f"hub {hub_id} address is invalid")
    notify = None
    if entry.get("notify") is not None:
        raw = entry["notify"]
        if (controller or not isinstance(raw, dict) or set(raw) != {"identity", "target", "hostKeyAlias"}
                or not isinstance(raw["identity"], str) or not raw["identity"].startswith("/")
                or "\x00" in raw["identity"]
                or not isinstance(raw["target"], str) or not SSH_TARGET.fullmatch(raw["target"])
                or not isinstance(raw["hostKeyAlias"], str)
                or not HOST_ALIAS.fullmatch(raw["hostKeyAlias"])):
            raise NetworkError(f"hub {hub_id} notify is invalid")
        notify = Notify(raw["identity"], raw["target"], raw["hostKeyAlias"])
    return Hub(hub_id, node, label, controller, aliases, actions, permanent, notify,
               "actions" in entry, endpoint, address)


def parse(payload: Any) -> Network:
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        raise NetworkError("unsupported network schema")
    network_id = payload.get("networkId")
    if not isinstance(network_id, str) or not NETWORK_ID.fullmatch(network_id):
        raise NetworkError("network id is invalid")
    name = payload.get("name", network_id)
    if not isinstance(name, str) or not LABEL.fullmatch(name):
        raise NetworkError("network name is invalid")
    entries = payload.get("hubs")
    if not isinstance(entries, list) or not entries or len(entries) > 64:
        raise NetworkError("hubs must be a list of 1 to 64 entries")
    hubs = tuple(_hub(entry, index) for index, entry in enumerate(entries))
    if sum(hub.controller for hub in hubs) != 1:
        raise NetworkError("exactly one hub must be the controller")
    names: dict[str, Hub] = {}
    nodes: set[str] = set()
    for hub in hubs:
        if hub.node in nodes:
            raise NetworkError(f"node {hub.node} is listed twice")
        nodes.add(hub.node)
        for name_ in (hub.id, *hub.aliases):
            if name_ in names:
                raise NetworkError(f"hub name {name_!r} is used twice")
            names[name_] = hub
    return Network(network_id, name, hubs, names)


def load(path: str | Path = DEFAULT_PATH) -> Network:
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as error:
        raise NetworkError("network definition is unavailable") from error
    return parse(payload)


__all__ = ["CONTROL_ACTIONS", "DEFAULT_PATH", "Hub", "Network", "NetworkError", "Notify",
           "load", "parse"]


_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+-]{0,31}$")


def installed_version(here) -> str:
    """This node's ASRPlus version: VERSION beside the installed tools, else the source tree's."""
    here = Path(here).resolve().parent
    for candidate in (here / "VERSION", here.parent / "VERSION"):
        try:
            value = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if _VERSION.match(value):
            return value
    return ""


def clean_version(value) -> str:
    return value if isinstance(value, str) and _VERSION.match(value) else ""
