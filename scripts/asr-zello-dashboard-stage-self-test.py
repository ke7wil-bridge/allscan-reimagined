#!/usr/bin/env python3
"""Staged feed contract, freshness and conservative identity tests."""
import json
import stat
from pathlib import Path
import runpy
import tempfile

Stage = runpy.run_path(str(Path(__file__).with_name("asr-zello-dashboard-stage.py")))["Stage"]
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    t = [1000.0]
    private = root / "private"
    private.mkdir(mode=0o700)
    public = root / "dashboard"
    public.mkdir(mode=0o750)
    public.chmod(0o2750)
    root = private
    stage = Stage(root, wall=lambda: t[0], publish_directory=public)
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
    send({"sampleEpoch":t[0]-5,"phase":"auth_rejected"})
    assert get("status.json")["qualificationPhase"]=="auth_rejected"
    assert not get("status.json")["channelReady"]
    send({"sampleEpoch":t[0],"phase":"untrusted payload"})
    assert get("status.json")["qualificationPhase"]=="no_fresh_proxy_evidence"
    for phase in ("channel_status_mismatch","channel_configuration_rejected",
                  "channel_error","channel_offline","channel_status_invalid",
                  "channel_invalid_password","channel_not_authorized","channel_not_found",
                  "channel_not_ready","channel_server_error","channel_server_closed","channel_kicked"):
        send({"sampleEpoch":t[0],"phase":phase})
        assert get("status.json")["qualificationPhase"] == phase
        assert not get("status.json")["channelReady"]
    send({"sampleEpoch":t[0],"phase":"awaiting_client",
          "phaseHistory":["upstream_closed_before_ready","channel_error","private payload",None]})
    assert get("status.json")["qualificationObserved"] == ["channel_error","upstream_closed_before_ready"]
    assert not get("status.json")["channelReady"]
    send({"sampleEpoch":t[0]-61,"phase":"awaiting_client","phaseHistory":["ready"]})
    assert get("status.json")["qualificationObserved"] == []
    assert not get("status.json")["channelReady"]
    send(snapshot(phase="ready"))
    assert get("status.json")["qualificationPhase"]=="ready"
    assert get("status.json")["channelReady"]
    assert not get("zello-talkers.json")["active"]
    send(snapshot(), meter("inbound"), True)
    assert get("zello-talkers.json")["current_user"] == "ALICE"
    assert get("audio-meter.json")["inboundAudioPeak"] == 200
    published = public / "external-dashboard.json"
    data = json.loads(published.read_text())
    assert stat.S_IMODE(published.stat().st_mode) == 0o640
    assert published.stat().st_gid == public.stat().st_gid
    assert data["talkers"]["current_user"] == "ALICE"
    assert data["pcm"]["inboundAudioPeak"] == 200
    assert set(data) == {"schema", "sampleEpoch", "status", "talkers", "relay", "pcm"}
    assert list(public.iterdir()) == [published]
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
    # Restart during a transmission: completed events survive, active state
    # and unfinished activity do not. No synthetic EOT/activity on restart.
    assert stat.S_IMODE((root / "history.json").stat().st_mode) == 0o600
    stage = Stage(root, wall=lambda: t[0], publish_directory=public)
    assert not json.loads(published.read_text())["status"]["channelReady"]
    talkers = get("zello-talkers.json")
    assert not talkers["active"] and not talkers["current_user"]
    assert talkers["last_user"] == "BOB"
    assert len(talkers["tx_events"]) == 2
    assert {row["name"] for row in talkers["recent_users"]} == {"ALICE", "BOB"}
    assert not get("status.json")["channelReady"]
    assert not get("zello-relay.json")["active"]
    assert get("audio-meter.json")["inboundAudioPeak"] == 0
    # Do not load future, expired, malformed or unsafe persisted records.
    history = root / "history.json"
    history.write_text(json.dumps({"schema": 1, "events": [
        {"name": "FUTURE", "epoch": t[0]+100, "duration_seconds": 1},
        {"name": "OLD", "epoch": t[0]-86400, "duration_seconds": 1},
        {"name": "VALID", "epoch": t[0]-1, "duration_seconds": 1}]}))
    stage = Stage(root, wall=lambda: t[0])
    assert [e["name"] for e in get("zello-talkers.json")["tx_events"]] == ["VALID"]
    t[0] += 86400
    stage = Stage(root, wall=lambda: t[0])
    assert not get("zello-talkers.json")["tx_events"]
    history.write_text('{"schema": 1, "events": ["malformed"]}')
    stage = Stage(root, wall=lambda: t[0])
    assert get("history.json") == {"schema": 1, "events": []}
    target = root / "untouched.json"
    target.write_text("must not read or overwrite")
    history.unlink()
    history.symlink_to(target)
    stage = Stage(root, wall=lambda: t[0])
    assert not history.is_symlink() and target.read_text() == "must not read or overwrite"
    assert not get("zello-talkers.json")["tx_events"]
    public.chmod(0o2770)
    try:
        Stage(root, wall=lambda: t[0], publish_directory=public)
    except ValueError:
        pass
    else:
        raise AssertionError("writable reader directory accepted")
print("ASR Zello staged dashboard feed freshness, PCM correlation, durable history and group-read publication: PASS")
