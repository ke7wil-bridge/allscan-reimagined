#!/usr/bin/env python3
"""Offline fixture; no vendor network or production ban operations."""
import importlib.util
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("adapter", Path(__file__).with_name("asr-beacon-global-ban.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

with tempfile.TemporaryDirectory() as directory:
    path = Path(directory) / "ownership.json"
    actual = {"N0EXT"}
    commands = []
    room = "room-a"
    def guard():
        if room != "room-a":
            raise ValueError("room switched")
    def vendor(args):
        commands.append(args)
        if args[0] == "ban":
            actual.add(args[1])
        if args[0] == "unban":
            actual.discard(args[1])
        return {"ok": True, "banned": sorted(actual)}
    def sync(rules, cmd=vendor, participants=()):
        return m.reconcile(path, "room-a", rules, {"N0LOCAL"}, cmd, guard, participants)
    assert sync(["N0QA", "N0EXT"])["verified"]
    assert actual == {"N0QA", "N0EXT"}
    assert m.read_state(path, "room-a")["owned"] == ["N0QA"]
    commands.clear()
    assert sync(["N0QA", "N0EXT"])["verified"]
    assert commands == [["bans"]]
    assert sync(["N0QA", "N0EXT"], participants=["N0QA/7", "N0OTHER/7"])["verified"]
    assert actual == {"N0QA", "N0QA/7", "N0EXT"}
    assert sync(["N0QA", "N0EXT"])["verified"] and "N0QA/7" in actual
    assert not sync(["N0QA"], participants=None)["verified"]
    assert sync([])["verified"] and actual == {"N0EXT"}
    assert not sync(["N0*", "N0LOCAL"])["verified"]
    assert actual == {"N0EXT"}
    def lost_ack(args):
        if args[0] == "ban":
            actual.add(args[1])
            raise ValueError("ack lost")
        return vendor(args)
    try:
        sync(["N0QA"], lost_ack)
        raise AssertionError("lost acknowledgement accepted")
    except ValueError:
        pass
    assert m.read_state(path, "room-a")["pending"] == ["N0QA"]
    assert not sync([])["verified"] and "N0QA" in actual
    try:
        m.read_state(path, "room-b")
        raise AssertionError("ownership crossed rooms")
    except ValueError:
        pass
    actual.remove("N0QA")
    assert sync([])["verified"]
    assert m.read_state(path, "room-a")["pending"] == []
    room = "room-b"
    try:
        sync(["N0QA"])
        raise AssertionError("room switch accepted")
    except ValueError:
        pass
print("Beacon Global Ban reconciliation: exact policy, external ownership, expiry/unban, retries, ambiguous ACK and room isolation PASS")
