#!/usr/bin/env python3
"""ASR #685: a node-list drop of an ASR bridge doorway must stay down.

Thomas dropped Beacon node 1006 from the ASRPlus node list three times on
2026-12-18; ASR fixed-bridge recovery relinked it 20-60 s later each time.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
import asrplus_bridge_hold as hold  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


CONFIG = {"node": "674982", "bridges": [
    {"id": "beacon", "mode": "beacon", "node": "1006", "cardType": "standard", "fixedBridgeRecovery": False},
    {"id": "dmr", "mode": "dmr", "node": "1001", "cardType": "standard", "fixedBridgeRecovery": True},
    {"id": "zello", "mode": "zello", "node": "1007", "cardType": "standard"},
    {"id": "net", "mode": "ysf", "node": "1999", "cardType": "net", "fixedBridgeRecovery": True},
]}

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "config.json"
    path.write_text(json.dumps(CONFIG))

    # Which doorways recovery owns.
    check(hold.managed_bridge_id("674982", "1006", path) == "beacon", "Beacon doorway not recognised")
    check(hold.managed_bridge_id("674982", "1001", path) == "dmr", "fixed-recovery bridge not recognised")
    for node in ("1007", "1999", "674980", "674982", "1006; ls", ""):
        check(hold.managed_bridge_id("674982", node, path) == "", f"{node!r} wrongly treated as managed")
    check(hold.managed_bridge_id("674980", "1006", path) == "", "other hub's node matched MasterHub config")
    check(hold.managed_bridge_id("674982", "1006", Path(tmp) / "missing.json") == "", "missing config not safe")

    def fake(code: int, payload: dict | str):
        calls: list[list[str]] = []
        def run(arguments: list[str]) -> tuple[int, str]:
            calls.append(arguments)
            return code, payload if isinstance(payload, str) else json.dumps(payload) + "\n"
        return run, calls

    natives: list[str] = []
    def native() -> dict:
        natives.append("ilink")
        return {"ok": True, "exitCode": 0, "message": "Native command returned; awaiting newer hub connection status."}

    # Drop of Beacon goes through the durable hold, not a raw ilink 11.
    run, calls = fake(0, {"ok": True, "bridgeId": "beacon", "manualDisconnect": True, "linked": False})
    result = hold.link_or_hold("disconnect", "674982", "1006", native, path, run)
    check(result["ok"] and result["held"] and "stays down" in result["message"], f"drop not held: {result}")
    check(calls == [[hold.RECOVERY, "--manual-link", "disconnect", "beacon"]] and not natives,
          f"wrong commands: {calls} {natives}")

    # Reconnect clears the hold.
    run, calls = fake(0, {"ok": True, "bridgeId": "beacon", "manualDisconnect": False, "linked": True})
    result = hold.link_or_hold("connect", "674982", "1006", native, path, run)
    check(result["ok"] and not result["held"], f"reconnect did not clear hold: {result}")
    check(calls == [[hold.RECOVERY, "--manual-link", "connect", "beacon"]] and not natives, f"wrong commands: {calls}")

    # A hold result that does not match the request is never reported as success.
    run, calls = fake(0, {"ok": True, "manualDisconnect": False})
    check(not hold.bridge_hold("disconnect", "beacon", run)["ok"], "mismatched hold reported as held")

    # Refused hold: the admin's drop still happens, and the message says it may return.
    run, calls = fake(1, {"ok": False, "error": "Native Asterisk permanent startup link conflicts with manual disconnect."})
    result = hold.link_or_hold("disconnect", "674982", "1006", native, path, run)
    check(result["ok"] and natives == ["ilink"] and "may bring it back" in result["message"], f"fallback wrong: {result}")

    # Uncertain hold: never fire a second, competing command.
    natives.clear()
    def timeout(arguments: list[str]) -> tuple[int, str]:
        raise hold.subprocess.TimeoutExpired(arguments, 30)
    result = hold.link_or_hold("disconnect", "674982", "1006", native, path, timeout)
    check(not result["ok"] and result["exitCode"] == 75 and not natives, f"uncertain hold retried: {result}")

    # Ordinary nodes keep the plain native command.
    run, calls = fake(0, {})
    result = hold.link_or_hold("disconnect", "674982", "2000", native, path, run)
    check(result["ok"] and natives == ["ilink"] and not calls, "ordinary node routed through hold")

print("bridge-hold-test: PASS")
