#!/usr/bin/env python3
"""DMR card Recent Activity records the card's own AllStar link up/down."""
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location("status", pathlib.Path(__file__).with_name("asr_bridge_status.py"))
status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(status)

state = {}
now = 1_800_000_000
status.note_bridge_link_event(state, True, now)            # first sighting: baseline only
assert not state["link_events"], "first sighting must not invent an event"
status.note_bridge_link_event(state, None, now + 5)        # unknown evidence: nothing
assert not state["link_events"] and state["link_seen"] is True
status.note_bridge_link_event(state, False, now + 10)
status.note_bridge_link_event(state, False, now + 11)      # no repeat while unchanged
status.note_bridge_link_event(state, True, now + 20)
kinds = [(row["event"], row["epoch"]) for row in state["client_events"]]
assert kinds == [("connect", now + 20), ("disconnect", now + 10)], kinds
assert all(row["callsign"] == "ALLSTAR LINK" for row in state["client_events"])
state["client_events"].append({"callsign": "USER1", "event": "connect", "epoch": now + 15})
status.note_bridge_link_event(state, True, now + 30)
assert len(state["client_events"]) == 3 and sum(r["source"] == "bridge_link" for r in state["client_events"] if "source" in r) == 2, "link events duplicated or user rows lost"
src = pathlib.Path(__file__).with_name("asr_bridge_status.py").read_text()
own = status.own_tgif_session_id({"dmrId": "3224939", "tgifEssid": "97"})
assert own == "322493997" and status.own_tgif_session_id({"dmrId": "3224939"}) == "", own
feed = {"events": [{"dmrid": "322493997", "event": "connect", "callsign": "KE7WIL"},
                   {"dmrid": "322493902", "event": "connect", "callsign": "KE7WIL"}],
        "clients": ["KE7WIL", "W1AW"],
        "client_ids": [{"callsign": "KE7WIL", "dmrid": "322493997"}, {"callsign": "W1AW", "dmrid": "1234567"}]}
trimmed = status.without_own_session(feed, own)
assert trimmed["clients"] == ["W1AW"] and [r["dmrid"] for r in trimmed["events"]] == ["322493902"], trimmed
assert status.without_own_session(feed, "") is feed, "no own id means nothing to remove"
assert 'feed = without_own_session(feed, own_tgif_session_id(bridge))' in src, "unlinked bridge could list itself"
bridge = {"fixedDestination": "9990"}
assert not status.feed_matches_bridge_talkgroup({"talkgroup": "86753"}, bridge), "another talkgroup's users leaked onto the card"
assert status.feed_matches_bridge_talkgroup({"talkgroup": "9990"}, bridge)
assert status.feed_matches_bridge_talkgroup({"talkgroup": "86753"}, {"fixedDestination": ""}), "net bridge has no single talkgroup"
assert 'if feed is not None and not feed_matches_bridge_talkgroup(feed, bridge):' in src, "card ignores the talkgroup check"
print("DMR bridge link events self-test: ok")


# The API's account-wide TGIF roster must be scoped per bridge (talkgroup, own session, link state).
_api = (pathlib.Path(__file__).resolve().parent.parent / "asr-api.php").read_text()
assert "asr_tgif_rows_for_bridge($tgifRows, $id, (string) ($tgif['talkgroup'] ?? ''))" in _api
assert "if ($linked === false) return [];" in _api
print("TGIF API roster scoping self-test: ok")

assert 'if mode in ("dmr", "zello") or (mode == "dstar" and state.get("client_snapshot_source") != "xlx"):\n            # No per-user feed' in src, "Zello and non-XLX D-Star must record their own link events (#777)"
