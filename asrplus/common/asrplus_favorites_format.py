"""ASR Favorites format adapter (pure conversion; no file or network writes).

Pass the existing ASR manager's strict recovery parser to read_snapshot.
The installed caller must obtain both files under ASR's shared lock and
must preserve unrelated metadata. Unsupported configurations fail closed.
"""
from __future__ import annotations

import json
import re
from typing import Callable

import asrplus_favorites as fav

MAX_SOURCE = 2 * 1024 * 1024
COMMAND = re.compile(r"rpt cmd (%node%|[0-9]{3,8}) ilink ([123]) ([0-9]{3,8})\Z")


def read_snapshot(ini: bytes, metadata: bytes | None, local_node: str,
                  parse: Callable) -> list[dict]:
    if not fav.NODE.fullmatch(local_node):
        raise fav.FavoritesError("Invalid local node.")
    if len(ini) > MAX_SOURCE or (metadata is not None and len(metadata) > MAX_SOURCE):
        raise fav.FavoritesError("Favorites files are too large.")
    try:
        records = parse(ini, allow_empty=True)
        state = {"version": 1, "files": {}} if metadata is None else json.loads(metadata)
        if (type(state) is not dict or state.get("version") != 1 or
                type(state.get("files")) is not dict):
            raise ValueError("Unknown Favorites metadata format.")
        entry = state["files"].get("favorites.ini", {})
        if type(entry) is not dict or type(entry.get("nodes", {})) is not dict:
            raise ValueError("Invalid Favorites metadata.")
        items = entry.get("nodes", {})
        result = []
        for record in records:
            if record["section"] != "general":
                raise ValueError("Node-specific Favorites need manual review before sharing.")
            command = COMMAND.fullmatch(record["command"])
            if not command or command[1] not in ("%node%", local_node):
                raise ValueError("Favorite does not target this local node.")
            node = command[3]
            props = items.get(node, {})
            if type(props) is not dict or set(props) - {"color", "description"}:
                raise ValueError("Unsupported favorite metadata.")
            result.append({"node": node, "label": record["label"], "mode": int(command[2]),
                           "color": props.get("color", ""), "description": props.get("description", "")})
        result = fav.validate(result)
        order = entry.get("order")
        if order is not None:
            by_node = {row["node"]: row for row in result}
            if (type(order) is not list or any(type(node) is not str for node in order) or
                    len(order) != len(by_node) or set(order) != set(by_node)):
                raise ValueError("The saved order of your Favorites does not match the list (this can happen after the list was edited outside ASR). Open Favorites in ASR and save the list once, then try again.")
            result = [by_node[node] for node in order]
        return result
    except (UnicodeError, ValueError, KeyError, TypeError) as error:
        raise fav.FavoritesError(str(error)) from None


def render_ini(rows: list[dict], encode: Callable[[str], str]) -> str:
    """Render only safe link commands; do not carry a source hub's node number."""
    blocks = []
    for row in fav.validate(rows):
        command = f"rpt cmd %node% ilink {row['mode']} {row['node']}"
        blocks.append(f"label[] = {encode(row['label'])}\ncmd[] = {encode(command)}")
    return "; Shared Favorites managed by ASR\n" + "\n\n".join(blocks) + "\n"
