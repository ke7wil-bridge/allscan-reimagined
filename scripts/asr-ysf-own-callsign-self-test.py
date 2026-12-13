#!/usr/bin/env python3
"""YSF: the node owner's own radio is a talker, not bridge loopback.

On 674982 the node callsign is KN4EWT and the owner's Yaesu radio also
transmits as KN4EWT. The status parser treated every incoming YSF stream
from the node callsign as the bridge's own relay, so the owner's real overs
never set the TX bar, the talker card or Recent Activity (Dec 5 live test).
The node callsign is loopback only while this bridge is itself transmitting.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("asr_bridge_status", ROOT / "scripts/asr_bridge_status.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

LOCAL = frozenset({"KN4EWT", "KN4EWT-RPT"})
NOW = 1796531600  # 2026-12-06 02:33:20 UTC


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def feed(state: dict, *lines: str) -> None:
    for line in lines:
        module.apply_activity_line(state, line, "ysf", NOW, LOCAL, "")


# Real log lines from the Dec 5 test: an over from the owner's own radio
# while the bridge was idle.
own = module.initial_activity_state()
feed(own, "M: 2026-12-06 02:31:03.675 YSF, received network data from KN4EWT     to ALL        at KN4EWT")
check(own["role"] == "source" and own["current_user"] == "KN4EWT",
      f"owner's own YSF radio was treated as loopback: {own['role']} {own['current_user']!r}")
feed(own, "M: 2026-12-06 02:31:26.207 YSF, received network end of transmission, 22.7 seconds, 0% packet loss, BER: 0.0%")
check(own["role"] == "idle", "card did not return to idle")
check(any(e.get("callsign") == "KN4EWT" and e.get("direction") == "incoming" for e in own["tx_events"]),
      f"owner's over was not recorded as incoming: {own['tx_events']}")
check(own["last_source_user"] == "KN4EWT", "Last Talker was not set")

# While the bridge itself is transmitting, its own callsign echoed back is
# still relay, never a talker.
loop = module.initial_activity_state()
feed(loop,
     "M: 2026-12-06 02:20:11.420 YSF, TX state = ON",
     "M: 2026-12-06 02:20:11.500 YSF, received network data from KN4EWT     to ALL        at KN4EWT")
check(loop["role"] == "relay" and loop["current_user"] == "",
      f"bridge loopback became a talker: {loop['role']} {loop['current_user']!r}")
check(not loop.get("last_source_user"), "bridge loopback set Last Talker")

# Other stations are unaffected.
other = module.initial_activity_state()
feed(other, "M: 2026-12-06 02:31:03.675 YSF, received network data from W1AW       to ALL        at W1AW")
check(other["role"] == "source" and other["current_user"] == "W1AW", "remote YSF station was hidden")
print("YSF own-callsign talker self-test: ok")
