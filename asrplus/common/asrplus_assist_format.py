"""The ASR Assist settings one ASRPlus network can share, and their limits.

The same fields ASR's own ASR Assist settings page saves, except the cloud
API key: a key is a secret, so it is never read, sent or stored here. ASR
checks every address again itself each time it is used.
"""

from __future__ import annotations

import re
from typing import Any

PROVIDERS = ("quick", "local", "cloud")
DEFAULT_CLOUD = "https://api.openai.com/v1"
# What a model may see, with ASR's own names for it. Nothing is ticked by
# default. tests/test_assist_settings.py keeps this list equal to ASR's.
SHARE_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("node_identity.node", "This node", "Node number"),
    ("node_identity.callsign", "This node", "Callsign"),
    ("node_identity.description", "This node", "Description"),
    ("node_identity.location", "This node", "Location"),
    ("connections.node", "Connected nodes", "Node numbers"),
    ("connections.callsign", "Connected nodes", "Callsigns"),
    ("connections.direction", "Connected nodes", "Direction (in or out)"),
    ("connections.connectedSeconds", "Connected nodes", "How long connected"),
    ("current_talker.node", "Who is talking now", "Node numbers"),
    ("current_talker.callsign", "Who is talking now", "Callsigns"),
    ("current_talker.talking", "Who is talking now", "Whether they are talking"),
    ("current_talker.source", "Who is talking now", "Which bridge or link"),
    ("recent_talkers.node", "Recently heard", "Node numbers"),
    ("recent_talkers.callsign", "Recently heard", "Callsigns"),
    ("recent_talkers.secondsAgo", "Recently heard", "How long ago"),
    ("recent_talkers.source", "Recently heard", "Which bridge or link"),
    ("bridge_status.name", "Bridges", "Bridge names"),
    ("bridge_status.state", "Bridges", "Bridge state"),
    ("bridge_status.clients", "Bridges", "Number of clients"),
)
SHARE_KEYS = tuple(item[0] for item in SHARE_ITEMS)
FIELDS = frozenset({"enabled", "provider", "localUrl", "cloudUrl", "model", "share"})
_URL = re.compile(r"(https?)://(?:[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|\[[0-9A-Fa-f:.]{2,45}\])"
                  r"(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~/-]{0,120})?")
_MODEL = re.compile(r"[^\x00-\x1f\x7f<>]{0,80}")


class AssistError(ValueError):
    """A setting the page should explain to the person, in plain words."""


def check(value: Any) -> dict:
    """Exactly these settings, in one fixed shape, or a plain refusal."""
    if type(value) is not dict or set(value) != FIELDS:
        raise AssistError("The ASR Assist settings are not valid.")
    if type(value["enabled"]) is not bool:
        raise AssistError("ASR Assist must be on or off.")
    provider = value["provider"]
    if type(provider) is not str or provider not in PROVIDERS:
        raise AssistError("Choose Quick answers, a model on your computer, or a cloud model.")
    urls = {}
    for name, label in (("localUrl", "The address of your computer's model"), ("cloudUrl", "The cloud address")):
        url = value[name]
        match = _URL.fullmatch(url) if type(url) is str else None
        if url != "" and match is None:
            raise AssistError(f"{label} must be a full address such as http://192.168.1.20:11434/v1.")
        if match is not None and name == "cloudUrl" and match[1] != "https":
            raise AssistError("A cloud address must start with https://.")
        urls[name] = url
    model = value["model"]
    if type(model) is not str or model != model.strip() or not _MODEL.fullmatch(model):
        raise AssistError("The model name must be 80 characters or fewer.")
    if provider != "quick" and (not urls[f"{provider}Url"] or not model):
        raise AssistError("Enter the address and the name of the model to use.")
    share = value["share"]
    if type(share) is not list or any(type(item) is not str or item not in SHARE_KEYS for item in share):
        raise AssistError("The sharing list is not valid.")
    return {"enabled": value["enabled"], "provider": provider, **urls, "model": model,
            "share": [key for key in SHARE_KEYS if key in share]}


def defaults() -> dict:
    return {"enabled": False, "provider": "quick", "localUrl": "", "cloudUrl": DEFAULT_CLOUD,
            "model": "", "share": []}


def clean_facts(value: Any) -> dict | None:
    """What a node reports about its own ASR Assist; None when it cannot take these settings."""
    if not isinstance(value, dict) or value.get("ready") is not True:
        return None
    provider = value.get("provider")
    return {"ready": True, "on": value.get("on") is True,
            "provider": provider if isinstance(provider, str) and provider in PROVIDERS else "quick",
            "key": value.get("key") is True, "network": value.get("network") is True,
            # None: not known (ASR runs in Docker and is not opened for this).
            "asr": value.get("asr") if type(value.get("asr")) is bool else None}


__all__ = ["AssistError", "DEFAULT_CLOUD", "PROVIDERS", "SHARE_ITEMS", "SHARE_KEYS", "check", "clean_facts",
           "defaults"]
