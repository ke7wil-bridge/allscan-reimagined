#!/usr/bin/env python3
"""DMR Kick must also disconnect the station from TGIF (#134).

The relay hold only refuses the station's audio on this node; TGIF keeps the
session (and lists it) until the talkgroup owner removes it. Kick now asks the
TGIF session helper for a short access-list hold and reports the outcome.
"""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("asr_standalone_admin", ROOT / "scripts/asr-standalone-admin.py")
admin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admin)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


with tempfile.TemporaryDirectory() as tmp:
    helper = Path(tmp) / "tgif-helper"
    calls = Path(tmp) / "calls"

    def fake(stdout: str, code: int = 0) -> None:
        helper.write_text(f"#!/bin/sh\necho \"$@\" >> {calls}\ncat <<'JSON'\n{stdout}\nJSON\nexit {code}\n")
        os.chmod(helper, 0o755)

    admin.TGIF_SESSION_HELPER = str(helper)
    fake(json.dumps({"ok": True, "talkgroup": "67498", "entryId": 7, "ids": ["3228850"], "disconnected": True, "released": True,
                     "seconds": 0, "expiresAt": 0, "cookies": "must-not-leak"}))
    done = admin.tgif_kick("3228850", "KF8DRJ")
    check(done == {"ok": True, "talkgroup": "67498", "disconnected": True, "released": True, "seconds": 0, "expiresAt": 0}, f"unexpected result {done}")
    check(calls.read_text().split() == ["kick", "node", "3228850", "KF8DRJ"], calls.read_text())

    fake(json.dumps({"ok": False, "error": "TGIF session was rejected; sign in to TGIF again in ASR Settings"}), 1)
    failed = admin.tgif_kick("3228850", "KF8DRJ")
    check(not failed["ok"] and "sign in to TGIF again" in failed["error"], f"failure not reported: {failed}")

    fake("not json")
    check(admin.tgif_kick("3228850", "KF8DRJ") == {"ok": False, "error": "TGIF Kick returned no result."}, "garbage accepted")

    admin.TGIF_SESSION_HELPER = str(Path(tmp) / "missing")
    check(not admin.tgif_kick("3228850", "KF8DRJ")["ok"], "missing helper not reported")

# Only DMR Kick reaches TGIF; other modes are unchanged.
source = (ROOT / "scripts/asr-standalone-admin.py").read_text(encoding="utf-8")
check('tgif_kick(client_id, identity) if bridge["_mode"] == "dmr" and on_tgif else None' in source, "DMR Kick does not call TGIF")
# #123: only a TGIF bridge's Kick reaches TGIF; other DMR networks stay local.
check('on_tgif = str(bridge.get("dmrNetwork") or "tgif").strip().lower() == "tgif"' in source,
      "DMR Kick on a non-TGIF network would call TGIF")
ui = (ROOT / "src/App.tsx").read_text(encoding="utf-8")
check("TGIF did not disconnect the station" in ui and "was disconnected from TGIF" in ui, "dashboard does not report the TGIF result")
# Hotspot and some app sessions carry a 9-digit ID (radio ID + 2-digit suffix);
# the dashboard must send it, or the API refuses the Kick.
live = (ROOT / "src/lib/allscanLive.ts").read_text(encoding="utf-8")
check("clientId: mode === 'dmr' && /^\\d{1,9}$/.test(id) ? id : undefined" in live, "9-digit DMR client IDs are not sent")
# --- Regression locks for the #134 Kick behavior (Nov 23, 2026) --------------
# Kick is a short disconnect, not a ban: one minute by default on every mode
# that holds a station off, and the TGIF block is lifted once the station drops.
import importlib.util as _util


def _load(name: str, path: str):
    loader_spec = _util.spec_from_file_location(name, ROOT / path)
    module = _util.module_from_spec(loader_spec)
    loader_spec.loader.exec_module(module)
    return module


for variable in ("DMR_KICK_HOLD_SECONDS", "ASR_KICK_HOLD_SECONDS"):
    os.environ.pop(variable, None)
relay = _load("asr_tgif_relay_lock", "scripts/bridge-relays/asr-tgif-standalone-relay.py")
check(relay.KICK_HOLD_SECONDS == 60, f"DMR relay Kick hold is {relay.KICK_HOLD_SECONDS}s, not 60s")
udp = _load("asr_native_udp_lock", "scripts/asr-native-udp-admin.py")
check(udp.KICK_HOLD_SECONDS == 60, f"YSF/P25/NXDN/M17 Kick hold is {udp.KICK_HOLD_SECONDS}s, not 60s")
adapter = _load("asr_dmr_adapter_lock", "scripts/asr-dmr-standalone-admin-adapter.py")
check(adapter.capability("dmr", "0" * 64)["kickHoldSeconds"] == 60, "DMR adapter falls back to a hold other than 60s")
helper = _load("asr_tgif_helper_lock", "scripts/asr-tgif-user-session.py")
helper.tgif_kick_self_test()  # Kick lifts its TGIF block; never blocks the node's own IDs.
check(ui.count("for one minute") >= 2 and "on this bridge for five minutes" not in ui
      and "refuse it for five minutes" not in ui, "Kick hover text does not say one minute")
print("DMR Kick TGIF self-test: ok")
