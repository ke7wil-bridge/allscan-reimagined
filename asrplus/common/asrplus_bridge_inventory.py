"""Read and sanitize the bridge inventory ASRPlus may publish."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Callable

import asrplus_bridge_control

CONFIG = Path("/etc/allscan-reimagined/config.json")
CLIENTS = Path("/var/www/html/asr/asr-connected-clients.json")
YSF_RUNTIME = Path("/run/allscan-reimagined-ysf-bridge-control")
BRIDGE_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
MODES = frozenset({"dmr", "ysf", "p25", "nxdn", "m17", "dstar", "zello"})
CARD_TYPES = frozenset({"standard", "dmr_net", "ysf_net", "p25_net", "nxdn_net", "m17_net"})


def _json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _text(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


# Mirrors dmrCardTitle() in src/App.tsx so ASRPlus shows the same bridge titles as ASR.
DMR_SHORT_NAMES = {"tgif": "DMR TGIF", "freedmr": "DMR FreeDMR", "dmrplus": "DMR+",
                   "systemx": "DMR SystemX", "amcomm": "DMR AmComm", "vkdmr": "VKDMR",
                   "custom": "DMR Custom"}


def _first_word(text: str) -> str:
    words = text.split("(")[0].split()
    return words[0] if words else ""


def asr_title(row: dict, mode: str, card_type: str) -> str:
    """The card title ASR's dashboard shows: 'Net Bridge' for Net cards, else the configured
    title, with DMR bridges shown by network (DMR TGIF, DMR FreeDMR, ...)."""
    title = _text("Net Bridge" if card_type != "standard" else row.get("title") or f"{mode.upper()} Bridge", 80)
    if card_type != "standard":
        return title
    network = str(row.get("dmrNetwork") or "").strip().lower() if mode == "dmr" else ""
    label = _text(row.get("dmrNetworkLabel"), 40)
    if not network:
        plain = re.sub(r"\s+Bridge$", "", title, flags=re.I).strip()
        return plain if plain and plain != title.strip() and not re.fullmatch(r"Net", plain, re.I) else title
    if network == "custom":
        word = _first_word(title)
        if word and not re.fullmatch(r"(dmr|custom|bridge|tgif)", word, re.I):
            return f"DMR {word}"[:16]
    return DMR_SHORT_NAMES.get(network) or f"DMR {_first_word(label or network)}"[:16]


def _mode(row: dict) -> str:
    mode = str(row.get("mode", "")).lower()
    if mode in MODES:
        return mode
    mode = str(row.get("cardType", "")).lower().removesuffix("_net")
    return mode if mode in MODES else ""


def _destinations(row: dict, mode: str, ysf_root: Path) -> list[dict]:
    values: list[tuple[str, str]] = []
    approved = row.get("approvedDestinations")
    for item in approved if isinstance(approved, list) else []:
        value = (_text(f"{item.get('reflector', '')} {item.get('module', '')}", 80)
                 if isinstance(item, dict) else _text(item, 80))
        if value:
            values.append((value, value))
    if mode == "ysf":
        payload = _json(ysf_root / f"destinations-{row.get('id', '')}.json")
        source = payload.get("destinations")
        for item in source if isinstance(source, list) else []:
            if not isinstance(item, dict):
                continue
            ident, name = str(item.get("id", "")), _text(item.get("name"), 80)
            if re.fullmatch(r"[0-9]{5}", ident) and name:
                values.append((ident, f"{name} ({ident})"))
    seen, result = set(), []
    for value, label in values:
        if value.casefold() in seen:
            continue
        seen.add(value.casefold())
        result.append({"value": value, "label": label})
        if len(result) == 250:
            break
    return result


def _clients(document: dict, row: dict, mode: str) -> list[dict]:
    keys = [str(row.get("id", "")), "ysf_net" if mode == "ysf" else mode]
    source = next((document.get(key) for key in keys if isinstance(document.get(key), list)), [])
    result, seen = [], set()
    for item in source:
        if not isinstance(item, dict) or item.get("connected") is False:
            continue
        raw_identity = str(item.get("callsign") or item.get("name") or "")
        if re.search(r"[\x00-\x1f\x7f]", raw_identity):
            continue
        identity = _text(raw_identity, 48)
        if not identity or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 @._#/+:-]{0,47}", identity):
            continue
        if identity.casefold() in seen:
            continue
        seen.add(identity.casefold())
        connected = item.get("connected_since_epoch")
        client = {"identity": identity,
                  "connectedSinceEpoch": int(connected) if type(connected) in (int, float) and connected > 0 else 0}
        # ASR's DMR Kick needs the current radio/hotspot ID (allscanLive.ts).
        client_id = str(item.get("dmrid") or item.get("dmr_id") or item.get("id") or "").strip()
        if mode == "dmr" and re.fullmatch(r"[0-9]{1,9}", client_id) and int(client_id) > 0:
            client["clientId"] = client_id
        result.append(client)
        if len(result) == 50:
            break
    return result


def collect(*, config_path: Path = CONFIG, clients_path: Path = CLIENTS,
            ysf_root: Path = YSF_RUNTIME,
            kick_supported: Callable[[dict], bool] = asrplus_bridge_control.kick_supported,
            clients: dict | None = None) -> dict:
    """``clients`` is the already-read connected-clients document (Docker nodes)."""
    config = _json(config_path)
    clients = clients if isinstance(clients, dict) else _json(clients_path)
    active = str(config.get("netBridgeMode", "")).lower()
    if active not in MODES - {"zello", "dstar"}:
        active = ""
    active_net = asrplus_bridge_control.active_key(config) if active else ""
    cards = []
    source = config.get("bridges")
    dmr_nets = sum(isinstance(row, dict) and row.get("cardType") == "dmr_net"
                   for row in (source if isinstance(source, list) else []))
    for row in source if isinstance(source, list) else []:
        if not isinstance(row, dict):
            continue
        bridge_id, mode = str(row.get("id", "")), _mode(row)
        card_type = str(row.get("cardType", "standard"))
        if not BRIDGE_ID.fullmatch(bridge_id) or not mode or card_type not in CARD_TYPES:
            continue
        node = str(row.get("node", ""))
        if node and not re.fullmatch(r"[0-9]{3,10}", node):
            node = ""
        net = card_type != "standard"
        key = asrplus_bridge_control.net_key(row) if net else ""
        label = _text(row.get("dmrNetworkLabel"), 40) if card_type == "dmr_net" else ""
        permitted = str(row.get("bridgePermission", "")) in {"self_owned", "approved"}
        cards.append({"id": bridge_id, "mode": mode, "node": node,
                      "title": asr_title(row, mode, card_type),
                      "cardType": card_type, "netKey": key, "netLabel": (f"DMR \u2013 {label or _first_word(key[4:]) or key[4:]}"
                                   if card_type == "dmr_net" else mode.upper()) if net else "",
                      "selected": net and active == mode and (
                          card_type != "dmr_net" or dmr_nets == 1 or key == active_net),
                      "linkControl": net and row.get("allowTune") is True and permitted,
                      "kickControl": kick_supported(row),
                      "destinations": _destinations(row, mode, ysf_root) if net else [],
                      "clients": _clients(clients, row, mode)})
        if len(cards) == 32:
            break
    return {"activeMode": active, "activeKey": active_net, "cards": cards}


def sanitize(value: object) -> dict:
    """Fail closed while copying a member inventory into controller state."""
    if not isinstance(value, dict):
        return {"activeMode": "", "cards": []}
    active = value.get("activeMode") if value.get("activeMode") in MODES - {"zello", "dstar"} else ""
    active_key = value.get("activeKey") if isinstance(value.get("activeKey"), str) and (
        asrplus_bridge_control.valid_net_key(value["activeKey"])) else ""
    cards = []
    source = value.get("cards")
    for row in source[:32] if isinstance(source, list) else []:
        if not isinstance(row, dict):
            continue
        bridge_id, mode, card_type = row.get("id"), row.get("mode"), row.get("cardType")
        if not isinstance(bridge_id, str) or not BRIDGE_ID.fullmatch(bridge_id) or mode not in MODES or card_type not in CARD_TYPES:
            continue
        node = row.get("node") if isinstance(row.get("node"), str) and re.fullmatch(r"[0-9]{3,10}", row["node"]) else ""
        destinations = []
        destination_source = row.get("destinations")
        for item in destination_source[:250] if isinstance(destination_source, list) else []:
            if not isinstance(item, dict):
                continue
            raw_destination = str(item.get("value") or "")
            if re.search(r"[\x00-\x1f\x7f]", raw_destination):
                continue
            destination, label = _text(raw_destination, 80), _text(item.get("label"), 100)
            if destination and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._#:/+-]{0,79}", destination):
                destinations.append({"value": destination, "label": label or destination})
        client_rows = []
        client_source = row.get("clients")
        for item in client_source[:50] if isinstance(client_source, list) else []:
            if not isinstance(item, dict):
                continue
            raw_identity = str(item.get("identity") or "")
            if re.search(r"[\x00-\x1f\x7f]", raw_identity):
                continue
            identity = _text(raw_identity, 48)
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 @._#/+:-]{0,47}", identity):
                continue
            since = item.get("connectedSinceEpoch")
            client = {"identity": identity,
                      "connectedSinceEpoch": int(since) if type(since) is int and since > 0 else 0}
            client_id = item.get("clientId")
            if (mode == "dmr" and isinstance(client_id, str) and re.fullmatch(r"[0-9]{1,9}", client_id)
                    and int(client_id) > 0):
                client["clientId"] = client_id
            client_rows.append(client)
        net_key = row.get("netKey") if isinstance(row.get("netKey"), str) and (
            asrplus_bridge_control.valid_net_key(row["netKey"])) else ""
        cards.append({"id": bridge_id, "mode": mode, "node": node,
                      "title": _text(row.get("title"), 80), "cardType": card_type,
                      "netKey": net_key, "netLabel": _text(row.get("netLabel"), 40) if net_key else "",
                      "selected": row.get("selected") is True, "linkControl": row.get("linkControl") is True,
                      "kickControl": row.get("kickControl") is True,
                      "destinations": destinations, "clients": client_rows})
    return {"activeMode": active, "activeKey": active_key, "cards": cards}


__all__ = ["collect", "sanitize"]
