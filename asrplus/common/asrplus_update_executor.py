"""Member-side checks for a fleet update command, before anything runs.

The master's Update Manager sends two signed commands: `asr-update-start`
(install one exact release) and `asr-update-observe` (report that install's
progress). The agent verifies the signature itself; this module adds what
only the node can know: that its own signed settings allow fleet updates,
that the command names one exact release, and that no other update system
manages this node. Anything unexpected refuses the command.
"""
from __future__ import annotations

import re
from pathlib import Path

import asrplus_policy
from asrplus_command_integrity import IntegrityError, load_agent_config

ACTIONS = frozenset({"asr-update-start", "asr-update-observe"})
BATCH = re.compile(r"^[a-f0-9]{32}$")
JOB = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
SHA = re.compile(r"^[a-f0-9]{64}$")
VERSION = re.compile(r"^[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}(?:-(?:alpha|beta|rc)\.[0-9]{1,8}(?:\.[0-9]{1,8}){0,7})?$")
# Another update system already runs this node (for example a network's own
# Update Manager kept by `asrplus adopt`). The package's never competes with it.
# Glob patterns, so no site's name is needed here.
FOREIGN_UPDATERS = (
    "/etc/asrplus/update-runner.json",
    "/etc/systemd/system/*-asr-update-runner.timer",
    "/opt/*-asrplus/update-management",
)
FIELDS = {"start": {"batchId", "targetVersion", "targetSha256"},
          "observe": {"batchId", "targetVersion", "targetSha256", "jobId"}}


def foreign_updater(patterns=FOREIGN_UPDATERS) -> str:
    """The first other update system found on this node, or ''."""
    for pattern in patterns:
        text = str(pattern)
        anchor = Path(text[:text.index("*")]).parent if "*" in text else Path(text).parent
        if "*" in text:
            found = sorted(anchor.glob(str(Path(text).relative_to(anchor)))) if anchor.is_dir() else []
        else:
            found = [Path(text)] if Path(text).exists() or Path(text).is_symlink() else []
        if found:
            return str(found[0])
    return ""


def fleet_updates_allowed(config: dict) -> bool:
    """This node's own verified settings (never the command) decide."""
    try:
        integrity = load_agent_config(config)
    except IntegrityError:
        return False
    active = asrplus_policy.load_active(
        integrity["key"], integrity["keyId"], str(config["hub"]), str(config["node"]),
        policy_path=Path(config.get("policyFile", asrplus_policy.POLICY_FILE)),
        last_good_path=Path(config.get("policyLastGoodFile", asrplus_policy.LAST_GOOD_FILE)))
    return active["settings"].get("fleetUpdates") == 1


def validate(command: dict, config: dict, now: int, *, foreign=FOREIGN_UPDATERS) -> None:
    action = command.get("action")
    if action not in ACTIONS:
        raise IntegrityError("not a fleet update command")
    kind = "start" if action == "asr-update-start" else "observe"
    missing = [name for name in sorted(FIELDS[kind]) if name not in command]
    if missing:
        raise IntegrityError(f"fleet update command is missing {missing[0]}")
    if not BATCH.fullmatch(str(command["batchId"])):
        raise IntegrityError("fleet update batch is invalid")
    if not isinstance(command["targetVersion"], str) or not VERSION.fullmatch(command["targetVersion"]):
        raise IntegrityError("fleet update version is invalid")
    if not isinstance(command["targetSha256"], str) or not SHA.fullmatch(command["targetSha256"]):
        raise IntegrityError("fleet update checksum is invalid")
    if kind == "observe" and not JOB.fullmatch(str(command["jobId"])):
        raise IntegrityError("fleet update job is invalid")
    other = foreign_updater(foreign)
    if other:
        raise IntegrityError("another update system manages this node; fleet update refused")
    if not fleet_updates_allowed(config):
        raise IntegrityError("this node's settings do not accept fleet updates")
