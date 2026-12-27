#!/usr/bin/env python3
"""Offline tests for ASR connect/disconnect announcement control (#610)."""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("asr_connect_announcements", HERE / "asr-connect-announcements.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

RPT = """[node-main](!)
telemdefault = 2                    ; 0 = telemetry output off
telemdynamic = yes

[641890](node-main)
rxchannel = SimpleUSRP/641890
telemdefault=1

[1005] ; P25 bridge set up by hand
rxchannel = USRP/127.0.0.1:34001:32001
duplex = 0

; BEGIN ASR BRIDGE dmr abc123
[1001] ; Direct DMR Bridge (dmr)
rxchannel = USRP/127.0.0.1:34101:32101
telemdefault = 0
telemdynamic = 0
; END ASR BRIDGE dmr abc123

[nodes]
641890 = radio@127.0.0.1:4569/641890,NONE
"""
config = {"node": "641890", "bridges": [{"id": "dmr", "node": "1001"}, {"id": "p25", "node": "1005"}]}

# Defaults: hub untouched, unmanaged bridge silenced, ASR-owned block untouched.
modes = mod.wanted_modes(config)
assert modes == {"1001": "off", "1005": "off"}, modes
text, changed = mod.apply_text(RPT, modes)
assert changed == ["1005"], changed
assert "[1005] ; P25 bridge set up by hand\ntelemdefault = 0" in text
assert "telemdynamic = no" in text.split("[1005]")[1].split("; BEGIN")[0]
assert text.split("; BEGIN ASR BRIDGE")[1] == RPT.split("; BEGIN ASR BRIDGE")[1], "owned block changed"
assert "[641890](node-main)\nrxchannel = SimpleUSRP/641890\ntelemdefault=1\n" in text, "hub changed by default"
assert "[node-main](!)\ntelemdefault = 2 " in text, "template changed"
# Idempotent.
assert mod.apply_text(text, modes)[1] == []

# Main node off: replaces the existing value in place and keeps its comment-free form.
config["connectAnnouncements"] = {"main": "off", "bridges": ""}
modes = mod.wanted_modes(config)
assert modes == {"641890": "off"}, modes
text, changed = mod.apply_text(RPT, modes)
assert changed == ["641890"]
hub = text.split("[641890](node-main)")[1].split("[1005]")[0]
assert "telemdefault = 0\n" in hub and "telemdynamic = no" in hub and "telemdefault=1" not in hub, hub
assert "[1005] ; P25 bridge set up by hand\nrxchannel" in text, "bridges '' must leave bridges alone"

# Main node on restores ASL3 stock values; comment on an existing line is kept.
config["connectAnnouncements"] = {"main": "on"}
text2, changed = mod.apply_text(text, mod.wanted_modes(config))
assert "641890" in changed
hub = text2.split("[641890](node-main)")[1].split("[1005]")[0]
assert "telemdefault = 2" in hub and "telemdynamic = yes" in hub, hub

# Bad values are treated as "leave alone".
assert mod.wanted_modes({"node": "1", "connectAnnouncements": {"main": "loud", "bridges": "x"},
                         "bridges": [{"node": "1001"}]}) == {}

# CLI: --check reports pending without writing; apply writes and is then current.
with tempfile.TemporaryDirectory() as tmp:
    rpt = Path(tmp) / "rpt.conf"
    cfg = Path(tmp) / "config.json"
    rpt.write_text(RPT)
    cfg.write_text(json.dumps({"node": "641890", "bridges": [{"node": "1005"}]}))
    assert mod.main(["--check"], config_path=cfg, rpt_path=rpt) == 0
    assert rpt.read_text() == RPT
    mod.BACKUP_ROOT = Path(tmp) / "backups"
    assert mod.main(["--no-reload"], config_path=cfg, rpt_path=rpt) == 0
    assert "telemdynamic = no" in rpt.read_text()
    assert len(list(mod.BACKUP_ROOT.glob("rpt.conf.*"))) == 1
    assert mod.main(["--no-reload"], config_path=cfg, rpt_path=rpt) == 3

# #867: the Beacon planner owns its block exactly; never rewrite it.
BEACON = """[1977](node-main)
telemdefault = 0
telemdynamic = 0
"""
beacon_text = ("; >>> QSO One Beacon link (added by beacon-link; remove with: beacon-link remove)\n"
               + BEACON + "; <<< QSO One Beacon link\n[1005]\ntelemdefault = 0\ntelemdynamic = 0\n")
out, changed = mod.apply_text(beacon_text, {"1977": "off", "1005": "off"})
assert changed == ["1005"] and "telemdynamic = 0\n; <<< QSO One Beacon link" in out, (changed, out)

print("ASR connect announcements self-test: ok")
