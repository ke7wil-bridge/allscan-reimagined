#!/usr/bin/env python3
"""Offline gate for the five-node ASRPlus VM qualification harness.

This tool never creates, starts, stops, or connects to a VM.  A supervised
runner can collect one JSON evidence file per already-assigned VM; this gate
then proves that the evidence belongs to the expected synthetic topology.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SCHEMA = 1
MAX_EVIDENCE_AGE_SECONDS = 300
ALLOWED_HOST = re.compile(r"(?:josh-asl3-dev-[123]|thomas-asl3-test-[a-z0-9-]+|asrp-test-(?:d13|d12|u24))\Z")
PROFILES = {"five-node": 5, "three-node": 3, "windows-mock": 3}
SYNTHETIC_NODE = re.compile(r"1[89][0-9]{2,4}\Z")


class HarnessError(ValueError):
    pass


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HarnessError(f"{label} must be an object")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise HarnessError(f"{label} must be a non-empty string")
    return value


@dataclass(frozen=True)
class Node:
    name: str
    role: str
    node_number: str
    synthetic_caller: str


@dataclass(frozen=True)
class Manifest:
    enabled: bool
    nodes: tuple[Node, ...]
    profile: str = "five-node"

    @property
    def controller(self) -> Node:
        return next(node for node in self.nodes if node.role == "controller")


MANIFESTS = {  # the bundled manifests; a *.local.json next to one (untracked) takes its place
    "five-node": "vm-harness.example.json",
    "three-node": "vm-harness-3node.example.json",
    "windows-mock": "vm-harness-windows.example.json",
}


def manifest_for(profile: str) -> Path:
    bundled = Path(__file__).resolve().parent / MANIFESTS[profile]
    local = bundled.with_name(bundled.name.replace(".example.json", ".local.json"))
    return local if local.exists() else bundled


def load_manifest(path: Path) -> Manifest:
    try:
        raw = _object(json.loads(path.read_text()), "manifest")
    except (OSError, json.JSONDecodeError) as exc:
        raise HarnessError(f"cannot read manifest: {exc}") from exc
    if raw.get("schema") != SCHEMA:
        raise HarnessError(f"manifest schema must be {SCHEMA}")
    if type(raw.get("enabled")) is not bool:
        raise HarnessError("manifest enabled must be boolean")
    profile = raw.get("profile", "five-node")
    if profile not in PROFILES:
        raise HarnessError(f"unknown profile: {profile}")
    size = PROFILES[profile]
    rows = raw.get("nodes")
    if not isinstance(rows, list) or len(rows) != size:
        raise HarnessError(f"manifest must contain exactly {size} nodes for profile {profile}")
    nodes = []
    for index, value in enumerate(rows):
        row = _object(value, f"nodes[{index}]")
        node = Node(
            _text(row.get("name"), f"nodes[{index}].name"),
            _text(row.get("role"), f"nodes[{index}].role"),
            _text(row.get("node_number"), f"nodes[{index}].node_number"),
            _text(row.get("synthetic_caller"), f"nodes[{index}].synthetic_caller"),
        )
        if not ALLOWED_HOST.fullmatch(node.name):
            raise HarnessError(f"unassigned VM name refused: {node.name}")
        if node.role not in {"controller", "member"}:
            raise HarnessError(f"invalid role for {node.name}: {node.role}")
        if not SYNTHETIC_NODE.fullmatch(node.node_number):
            raise HarnessError(f"non-synthetic node number refused: {node.node_number}")
        if not SYNTHETIC_NODE.fullmatch(node.synthetic_caller):
            raise HarnessError(f"non-synthetic caller refused: {node.synthetic_caller}")
        if node.node_number == node.synthetic_caller:
            raise HarnessError(f"node and caller identities collide for {node.name}")
        nodes.append(node)
    if sum(node.role == "controller" for node in nodes) != 1:
        raise HarnessError(f"manifest needs one controller and {size - 1} members")
    for label, values in {
        "VM names": [node.name for node in nodes],
        "node numbers": [node.node_number for node in nodes],
        "caller numbers": [node.synthetic_caller for node in nodes],
    }.items():
        if len(values) != len(set(values)):
            raise HarnessError(f"duplicate {label}")
    if set(node.node_number for node in nodes) & set(node.synthetic_caller for node in nodes):
        raise HarnessError("node and caller identity sets must not overlap")
    if profile == "five-node":
        if sum(node.name.startswith("thomas-asl3-test-") for node in nodes) < 2:
            raise HarnessError("at least two assigned Thomas test VMs are required")
    elif profile == "three-node" and any(not node.name.startswith("josh-asl3-dev-") for node in nodes):
        raise HarnessError("three-node profile uses only josh-asl3-dev-1..3")
    elif profile == "windows-mock" and sorted(node.name for node in nodes) != ["asrp-test-d12", "asrp-test-d13", "asrp-test-u24"]:
        raise HarnessError("windows-mock profile uses only asrp-test-d13, asrp-test-d12, asrp-test-u24")
    return Manifest(raw["enabled"], tuple(nodes), profile)


def qualification_plan(manifest: Manifest) -> dict[str, Any]:
    """Return the inert collection plan; deliberately contains no VM actions."""
    return {
        "schema": SCHEMA,
        "enabled": manifest.enabled,
        "profile": manifest.profile,
        "controller": manifest.controller.name,
        "nodes": [node.name for node in manifest.nodes],
        "collect": [
            "guest_identity",
            "asrplus_role_and_node",
            "controller_member_visibility",
            "archivedir_configuration_and_freshness",
            "synthetic_inbound_call_and_rxkey_rxunkey",
        ],
        "vm_lifecycle_actions": [],
        "network_mutations": [],
    }


def _load_evidence(directory: Path, node: Node) -> dict[str, Any]:
    path = directory / f"{node.name}.json"
    try:
        return _object(json.loads(path.read_text()), f"evidence {node.name}")
    except (OSError, json.JSONDecodeError) as exc:
        raise HarnessError(f"cannot read evidence for {node.name}: {exc}") from exc


def validate_evidence(manifest: Manifest, directory: Path, now: int | None = None) -> dict[str, Any]:
    if not manifest.enabled:
        raise HarnessError("harness is disabled; supervised collection must explicitly enable it")
    now = int(time.time()) if now is None else now
    expected_members = sorted(node.name for node in manifest.nodes if node.role == "member")
    results = []
    for node in manifest.nodes:
        row = _load_evidence(directory, node)
        if row.get("schema") != SCHEMA:
            raise HarnessError(f"evidence schema mismatch for {node.name}")
        if row.get("hostname") != node.name or row.get("role") != node.role:
            raise HarnessError(f"guest identity or role mismatch for {node.name}")
        if str(row.get("node_number")) != node.node_number:
            raise HarnessError(f"node number mismatch for {node.name}")
        collected = row.get("collected_at")
        if type(collected) is not int or not 0 <= now - collected <= MAX_EVIDENCE_AGE_SECONDS:
            raise HarnessError(f"stale or future evidence for {node.name}")
        archive = _object(row.get("archive"), f"archive for {node.name}")
        archive_path = archive.get("path")
        if not isinstance(archive_path, str) or not archive_path.startswith("/"):
            raise HarnessError(f"archivedir must be absolute for {node.name}")
        for field in ("configured", "exists", "writable"):
            if archive.get(field) is not True:
                raise HarnessError(f"archivedir {field} check failed for {node.name}")
        latest = archive.get("latest_event_at")
        if type(latest) is not int or not 0 <= collected - latest <= MAX_EVIDENCE_AGE_SECONDS:
            raise HarnessError(f"archive event is missing, stale, or future for {node.name}")
        events = archive.get("events")
        required_events = {("RXKEY", node.synthetic_caller), ("RXUNKEY", node.synthetic_caller)}
        if not isinstance(events, list) or not required_events <= {
            (event.get("event"), str(event.get("remote")))
            for event in events if isinstance(event, dict)
        }:
            raise HarnessError(f"synthetic RXKEY/RXUNKEY evidence missing for {node.name}")
        caller = _object(row.get("synthetic_call"), f"synthetic_call for {node.name}")
        if str(caller.get("caller")) != node.synthetic_caller or caller.get("inbound") is not True:
            raise HarnessError(f"synthetic inbound caller mismatch for {node.name}")
        peers = row.get("visible_members")
        if node.role == "controller":
            if not isinstance(peers, list) or not all(isinstance(peer, str) for peer in peers):
                raise HarnessError("controller member inventory is malformed")
            if sorted(peers) != expected_members:
                raise HarnessError(f"controller does not see the exact {len(expected_members)}-member test topology")
        if node.role == "member" and peers not in ([], None):
            raise HarnessError(f"member evidence unexpectedly claims controller inventory for {node.name}")
        results.append({"node": node.name, "status": "pass"})
    return {"schema": SCHEMA, "status": "pass", "nodes": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=sorted(MANIFESTS))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--plan", action="store_true")
    group.add_argument("--evidence", type=Path)
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest(manifest_for(args.profile))
        result = qualification_plan(manifest) if args.plan else validate_evidence(manifest, args.evidence)
    except HarnessError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
