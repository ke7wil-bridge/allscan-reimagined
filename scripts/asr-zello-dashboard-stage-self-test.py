#!/usr/bin/env python3
"""Staged feed contract, freshness and conservative identity tests."""
import json
from pathlib import Path
import runpy
import tempfile

Stage = runpy.run_path(str(Path(__file__).with_name("asr-zello-dashboard-stage.py")))["Stage"]
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    t = [1000.0]
    stage = Stage(root, wall=lambda: t[0])
    def snapshot(name="ALICE", stream=1, generation=1, **extra):
        return {"session": "one", "sampleEpoch": t[0], "channelReady": True,
                "policyValid": True, "ambiguous": False,
                "forwardedStreamSender": name, "streamId": stream,
                "streamGeneration": generation, **extra}
    def get(name):
        return json.loads((root / name).read_text())
    def meter(direction):
        return {direction+"AudioEpoch": t[0], direction+"AudioRms": 100,
                direction+"AudioPeak": 200}
    def send(s, p=None, incoming=False, outgoing=False):
        stage.update(s, p or {}, incoming, outgoing)
    send(snapshot())
    assert get("status.json")["channelReady"]
    assert not get("zello-talkers.json")["active"]
    send(snapshot(), meter("inbound"), True)
    assert get("zello-talkers.json")["current_user"] == "ALICE"
    assert get("audio-meter.json")["inboundAudioPeak"] == 200
    t[0] += .1
    send(snapshot("BOB", 2, 2), meter("inbound"), True)
    assert not get("zello-talkers.json")["active"]
    assert get("zello-talkers.json")["last_user"] == "ALICE"
    send(snapshot("BOB", 2, 2), meter("inbound"), True)
    assert not get("zello-talkers.json")["active"]
    send(snapshot("BOB", 2, 2))
    send(snapshot("BOB", 2, 2), meter("inbound"), True)
    assert get("zello-talkers.json")["current_user"] == "BOB"
    t[0] += .1
    send(snapshot("BOB", 2, 2, ambiguous=True), meter("inbound"), True)
    assert not get("zello-talkers.json")["active"]
    send(snapshot("CAROL", 3, 3), meter("inbound"), True)
    assert not get("zello-talkers.json")["active"]
    send(snapshot(""), meter("outbound"), outgoing=True)
    assert get("zello-relay.json")["active"]
    assert get("zello-talkers.json")["last_user"] == "BOB"
    prior = snapshot()
    t[0] += 2
    send(prior, meter("inbound"), True, True)
    assert not get("status.json")["channelReady"]
    assert not get("zello-talkers.json")["active"]
    assert not get("zello-relay.json")["active"]
    assert get("audio-meter.json")["inboundAudioPeak"] == 0
    assert len(get("zello-talkers.json")["tx_events"]) == 2
    assert {row["name"] for row in get("zello-talkers.json")["recent_users"]} == {"ALICE", "BOB"}
    send(snapshot("OTHER", 4, 1, session="new"), meter("inbound"), True)
    assert not get("zello-talkers.json")["active"]
    send(snapshot("OTHER", 4, 1, session="new"))
    send(snapshot("OTHER", 4, 1, session="new"), meter("inbound"), True)
    assert get("zello-talkers.json")["current_user"] == "OTHER"
print("ASR Zello staged dashboard feed freshness, PCM correlation and history: PASS")
