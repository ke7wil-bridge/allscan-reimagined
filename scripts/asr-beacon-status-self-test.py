#!/usr/bin/env python3
"""Sanitized vendor-schema fixtures; never connects to a live room."""
import copy
import importlib.util
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("collector", Path(__file__).with_name("asr_bridge_status.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
stamp = "2026-12-02T13:14:44.81618433Z"
now = m.beacon_epoch(stamp)
card = {"id": "beacon", "mode": "beacon", "node": "1006", "title": "Beacon"}
cfg = {"node": "123456", "bridges": [card]}
fixture = {"schema": 1, "heartbeat": stamp,
           "runtime": {"name": "beacon-link", "running": True},
           "bridge": {"kind": "allstar", "target": "123456", "connected": True,
                      "room": {"name": "QA room"}},
           "transmission": {"active": False},
           "talkers": [{"direction": "beacon_to_link", "talker": "N0QA", "last_at": stamp},
                       {"direction": "link_to_beacon", "talker": "N0RELAY", "last_at": stamp}],
           "participants": {"authoritative": True, "checked_at": stamp, "list": [
               {"callsign": "N0QA", "type": "user", "joined_at": stamp, "can_transmit": False},
               {"callsign": "N0BR", "type": "bridge", "joined_at": stamp}]},
           "key": "synthetic-not-for-output"}

def entry(data=fixture, transport=True, at=now):
    return m.beacon_status_entry(card, "123456", at, transport, data)

e = entry()
assert e["online"] is True and e["linked"] is True and e["state"] == "Idle"
assert e["last_user"] == "N0QA" and e["participant_count"] == 1
assert e["beacon_participants"] == [{"callsign": "N0QA", "joined_epoch": now}]
assert "synthetic-not-for-output" not in str(e)
for direction, expected in [("beacon_to_link", "TX ACTIVE"), ("link_to_beacon", "RELAY")]:
    d = copy.deepcopy(fixture)
    d["transmission"] = {"active": True, "direction": direction, "talker": "N0QA", "current": {"started_at": stamp}}
    e = entry(d)
    assert e["state"] == expected and e["last_user"] == "N0QA"
    assert e["current_user"] == ("N0QA" if direction == "beacon_to_link" else "")
    assert entry(d, transport=False)["state"] == "Idle"
assert entry(at=now+10)["online"] is False
assert entry(at=now+10)["participant_count"] is None
assert entry(transport=None)["online"] is None
assert entry(transport=False)["online"] is False
for d in (None, dict(fixture, schema=2), dict(fixture, bridge={"kind":"allstar","target":"999999","connected":True})):
    assert entry(d)["online"] is False
d = copy.deepcopy(fixture)
d["participants"]["authoritative"] = False
assert entry(d)["participant_count"] is None
# Fresh heartbeat with a roster between normal 60-second vendor polls.
from datetime import datetime, timezone
for age, expected in [(45, 1), (46, 1), (60, 1), (75, 1), (76, None), (120, None)]:
    d = copy.deepcopy(fixture)
    d["heartbeat"] = datetime.fromtimestamp(now+age, timezone.utc).isoformat().replace("+00:00", "Z")
    assert entry(d, at=now+age)["participant_count"] == expected, age
    d["bridge"]["connected"] = False
    assert entry(d, at=now+age)["participant_count"] is None, age

assert m.configured_beacon_bridge(cfg) == card
assert m.configured_beacon_bridge(dict(cfg, bridges=[card, dict(card, id="other")])) is None
assert m.configured_beacon_bridge(dict(cfg, bridges=[card, {"id":"dmr","mode":"dmr","node":"1006"}])) is None
with patch.object(m, "_safe_json", return_value=fixture), patch.object(m, "astapi_bridge_evidence", return_value={"connected":{"1006":True},"keyed":{},"caller":""}):
    assert m.standard_live_payload(cfg, {}, [], now, health_snapshot={})["bridges"]["beacon"]["online"] is True
    assert "beacon" not in m.standard_live_payload({"node":"123456","bridges":[]}, {}, [], now, health_snapshot={})["bridges"]
print("Beacon status, direction, silent roster, stale/invalid evidence and configuration isolation: PASS")

meter_fixture = copy.deepcopy(fixture)
meter_fixture["audio"] = {"in": {"level_dbfs": -20, "peak_dbfs": -6}, "out": {"level_dbfs": -40, "peak_dbfs": -12}}
meter = entry(meter_fixture)["audio_meter"]
assert abs(meter["inboundrms"] - 0.01) < 1e-9
assert abs(meter["outboundrms"] - 0.1) < 1e-9
assert entry(meter_fixture, transport=False)["audio_meter"] is None
assert entry(meter_fixture, at=now+10)["audio_meter"] is None
assert entry()["audio_meter"] is None
print("Beacon PCM direction, amplitude conversion, unknown/stale meters: PASS")

# Confirm the actual vendor event schema, with restart population and
# synthetic teardown records deliberately interleaved.
from datetime import datetime, timezone
def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")
def event(kind, offset, **kwargs):
    return dict(schema=1, type=kind, t=iso(now+offset), **kwargs)
session = copy.deepcopy(fixture)
session["bridge"]["connected_at"] = iso(now-60)
join = event("participant_joined",-25,callsign="N0QA",participant_type="user",joined_at=iso(now-25))
leave = event("participant_left",-8,callsign="N0QA",participant_type="user",connected_seconds=17)
tx = event("keyup",-10,direction="beacon_to_link",talker="N0QA",started_at=iso(now-12),duration_seconds=2.0)
rows = [join,join,leave,tx,tx,
        event("participant_joined",-59,callsign="N0BASE",participant_type="user",joined_at=None),
        event("participant_left",-7,callsign="N0BASE",participant_type="user",reason="bridge_disconnected"),
        event("participant_joined",-6,callsign="N0BR",participant_type="bridge",joined_at=iso(now-6)),
        event("participant_joined",-61,callsign="N0OLD",participant_type="user",joined_at=iso(now-61)),
        event("keyup",-3,direction="link_to_beacon",talker="N0RELAY",started_at=iso(now-4),duration_seconds=1.0)]
result = m.beacon_status_entry(card,"123456",now,True,session,rows)
assert [(r["callsign"],r["event"]) for r in result["client_events"]] == [("N0QA","disconnect"),("N0QA","connect")]
assert len(result["tx_events"]) == 1 and result["tx_events"][0]["callsign"] == "N0QA"
assert result["tx_events"][0]["duration_seconds"] == 2.0
assert m.beacon_status_entry(card,"123456",now+10,True,session,rows)["client_events"] == []
session["bridge"]["connected_at"] = iso(now-5)
result = m.beacon_status_entry(card,"123456",now,True,session,rows)
assert not result["client_events"] and not result["tx_events"]
print("Beacon Recent Activity: incoming TX, genuine CONN/DISC, dedupe, room-session boundary PASS")
