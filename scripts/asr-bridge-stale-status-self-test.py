#!/usr/bin/env python3
"""Focused regressions for evidence-based Standard Bridge status."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
from pathlib import Path
import tempfile
import time
from concurrent.futures import Future
from unittest.mock import patch

import asr_bridge_status as status


SCRIPTS = Path(__file__).resolve().parent
PAYLOAD_ROOT = SCRIPTS.parent


def installer_path():
    for candidate in (PAYLOAD_ROOT / "install.sh", PAYLOAD_ROOT.parent / "install.sh"):
        if candidate.is_file():
            return candidate
    return None


def load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dmr_source(at: str, caller: str = "N0CALL", slot: int = 2) -> str:
    return f"M: 2026-08-21 {at}.000 DMR Slot {slot}, received network voice header from {caller} to TG 12345"


def dmr_end(at: str, slot: int = 2) -> str:
    return f"M: 2026-08-21 {at}.000 DMR Slot {slot}, received network end of voice transmission, 5.0 seconds"


def dmr_watchdog(at: str, slot: int = 2) -> str:
    return f"W: 2026-08-21 {at}.000 DMR Slot {slot}, network watchdog has expired, 1.5 seconds"


def dmr_tx_on(at: str) -> str:
    return f"M: 2026-08-21 {at}.000 DMR, TX state = ON"


def dmr_tx_off(at: str, details: str = "DMR frame count was 118 frames") -> str:
    suffix = f", {details}" if details else ""
    return f"M: 2026-08-21 {at}.000 DMR, TX state = OFF{suffix}"


def ysf_source(at: str, caller: str = "W1YSF") -> str:
    return f"M: 2026-08-21 {at}.000 YSF, received network data from {caller}    to ALL        at {caller}"


def ysf_watchdog(at: str) -> str:
    return f"W: 2026-08-21 {at}.000 YSF, network watchdog has expired, 1.5 seconds"


def ysf_tx_on(at: str) -> str:
    return f"M: 2026-08-21 {at}.000 YSF, TX state = ON"


def ysf_tx_off(at: str, details: str = "YSF frame count was 42 frames") -> str:
    suffix = f", {details}" if details else ""
    return f"M: 2026-08-21 {at}.000 YSF, TX state = OFF{suffix}"


def test_shared_state_machine() -> None:
    state = status.initial_activity_state()
    status.apply_activity_line(state, dmr_source("12:00:00"), "dmr", 100)
    assert state["role"] == "source" and state["source_slot"] == 2

    # Missing EOT never becomes an invented timeout, including long 60-120s TX.
    status.reconcile_keyed_source(state, None, 160)
    assert state["role"] == "source"
    status.reconcile_keyed_source(state, True, 220)
    assert state["role"] == "source"

    # The payload-level safety cap retains normal long transmissions but
    # prevents a lost EOT from pinning a bridge active indefinitely.
    stale_config = {"node": "123456", "bridges": [
        {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"},
    ]}
    stale_state = dict(state)
    stale_state["active_start_epoch"] = 300
    stale_payload = status.standard_live_payload(
        stale_config, {"dmr": stale_state}, [],
        300 + status.ACTIVE_STATE_MAX_AGE_SECONDS + 1, Path("/nonexistent"),
    )
    assert stale_payload["bridges"]["dmr"]["role"] == "idle"

    # Explicit keyed NO is honored only after the sampling grace.
    state["source_observed_at"] = 300
    status.reconcile_keyed_source(state, False, 302)
    assert state["role"] == "source"
    status.reconcile_keyed_source(state, False, 303)
    assert state["role"] == "idle" and state["current_user"] == ""

    # An anchored watchdog is real EOT; incidental embedded text is not.
    assert status.watchdog_event(dmr_watchdog("12:00:05"), "dmr", 0) is not None
    assert status.watchdog_event("prefix " + dmr_watchdog("12:00:05"), "dmr", 0) is None
    state = status.initial_activity_state()
    status.apply_activity_line(state, dmr_source("12:01:00", slot=1), "dmr", 400)
    status.apply_activity_line(state, dmr_watchdog("12:01:05", slot=2), "dmr", 405)
    assert state["role"] == "source", "another DMR slot cleared the active slot"
    status.apply_activity_line(state, dmr_watchdog("12:01:06", slot=1), "dmr", 406)
    assert state["role"] == "idle"

    # A delayed old EOT/watchdog cannot end a newer source.
    state = status.initial_activity_state()
    status.apply_activity_line(state, dmr_source("12:10:00", "NEW", 2), "dmr", 500)
    status.apply_activity_line(state, dmr_end("12:09:59", 2), "dmr", 501)
    status.apply_activity_line(state, dmr_watchdog("12:09:58", 2), "dmr", 502)
    assert state["role"] == "source" and state["current_user"] == "NEW"

    ysf = status.initial_activity_state()
    status.apply_activity_line(ysf, ysf_source("13:00:00"), "ysf", 600)
    assert ysf["role"] == "source" and ysf["current_user"] == "W1YSF"
    status.apply_activity_line(ysf, dmr_watchdog("13:00:01"), "ysf", 601)
    assert ysf["role"] == "source", "DMR evidence changed YSF state"
    status.apply_activity_line(ysf, ysf_watchdog("13:00:02"), "ysf", 602)
    assert ysf["role"] == "idle" and ysf["current_user"] == ""

    # The local YSF service identity seen while this bridge is transmitting
    # is relay loopback, not a new network talker; its EOT must not reuse a
    # previous caller and create phantom history. (Outside the bridge's own
    # TX it is the owner's own radio; see asr-ysf-own-callsign-self-test.py.)
    ysf = status.initial_activity_state()
    status.apply_activity_line(ysf, ysf_source("13:01:00", "REMOTE"), "ysf", 603)
    status.apply_activity_line(ysf, ysf_watchdog("13:01:02"), "ysf", 605)
    status.apply_activity_line(ysf, ysf_tx_on("13:01:03"), "ysf", 606)
    status.apply_activity_line(
        ysf, ysf_source("13:01:03", "N0LOCAL"), "ysf", 606,
        frozenset({"N0LOCAL"}),
    )
    assert ysf["role"] == "relay" and ysf["current_user"] == ""
    status.apply_activity_line(
        ysf, ysf_watchdog("13:01:04"), "ysf", 607,
        frozenset({"N0LOCAL"}),
    )
    assert [row["callsign"] for row in ysf["tx_events"]] == ["REMOTE"]


def test_relay_tx_off_evidence() -> None:
    # Real MMDVM TX OFF lines append frame-count details. They must still end
    # Relay, including when the collector replays a completed pair at startup.
    config = {
        "node": "123456",
        "bridges": [
            {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"},
            {"id": "ysf", "mode": "ysf", "cardType": "standard", "node": "2222"},
        ],
    }
    lines = [
        dmr_tx_on("19:31:00"),
        dmr_tx_off("19:31:07"),
        ysf_tx_on("19:32:00"),
        ysf_tx_off("19:32:08"),
    ]
    with tempfile.TemporaryDirectory(prefix="asr-relay-replay-") as raw:
        root = Path(raw)
        root.chmod(0o755)
        log = root / "MMDVM_Bridge-2026-08-21.log"
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log.chmod(0o644)
        replayed = status.MmdvmFollower(root).read_lines()
        payload = status.standard_live_payload(config, {}, replayed, 1200, root)
    assert payload["bridges"]["dmr"]["role"] == "idle"
    assert payload["bridges"]["dmr"]["active"] is False
    assert payload["bridges"]["dmr"]["active_start_epoch"] == 0
    assert payload["bridges"]["ysf"]["role"] == "idle"
    assert payload["bridges"]["ysf"]["active"] is False
    assert payload["bridges"]["ysf"]["active_start_epoch"] == 0

    # Bare/singular/trailing-space forms remain valid, while incidental or
    # arbitrary suffixes and OFFLINE stay rejected.
    state = status.initial_activity_state()
    status.apply_activity_line(state, dmr_tx_on("19:33:00"), "dmr", 1201)
    status.apply_activity_line(state, dmr_tx_off("19:33:01", ""), "dmr", 1202)
    assert state["role"] == "idle"
    status.apply_activity_line(state, "prefix " + dmr_tx_on("19:33:02"), "dmr", 1203)
    assert state["role"] == "idle"
    status.apply_activity_line(state, dmr_tx_on("19:33:03"), "dmr", 1204)
    status.apply_activity_line(
        state, dmr_tx_off("19:33:04", "DMR frame count was 1 frame") + "  ", "dmr", 1205
    )
    assert state["role"] == "idle"
    for bad in (
        "prefix " + dmr_tx_off("19:33:05"),
        dmr_tx_off("19:33:05", "unexpected detail"),
        "M: 2026-08-21 19:33:05.000 DMR, TX state = OFFLINE",
    ):
        status.apply_activity_line(state, dmr_tx_on("19:33:04"), "dmr", 1206)
        status.apply_activity_line(state, bad, "dmr", 1207)
        assert state["role"] == "relay"

    # Mode isolation and TX OFF must not clear a received network source.
    status.apply_activity_line(state, ysf_tx_off("19:33:06"), "dmr", 1208)
    assert state["role"] == "relay"
    source = status.initial_activity_state()
    status.apply_activity_line(source, dmr_source("19:33:07"), "dmr", 1209)
    status.apply_activity_line(source, dmr_tx_off("19:33:08"), "dmr", 1210)
    assert source["role"] == "source"

    # An older delayed OFF cannot clear a newer Relay event.
    status.apply_activity_line(state, dmr_tx_on("19:34:00"), "dmr", 1211)
    status.apply_activity_line(state, dmr_tx_off("19:33:59"), "dmr", 1212)
    assert state["role"] == "relay"


def test_long_relay_requires_end_evidence() -> None:
    state = status.initial_activity_state()
    status.apply_activity_line(state, dmr_tx_on("19:33:00"), "dmr", 1200)
    assert state["role"] == "relay"
    # No arbitrary elapsed-time cutoff or failed keyed monitor may hide a
    # legitimate long TX. Standard DMR/YSF have no independent audio feed.
    for now in (1230, 1320, 1800):
        status.reconcile_keyed_source(state, None, now)
        status.reconcile_keyed_source(state, False, now)
        assert state["role"] == "relay"
    status.apply_activity_line(state, dmr_tx_off("19:43:01"), "dmr", 1801)
    assert state["role"] == "idle"


def test_missing_delayed_and_rapid_relay_end_events() -> None:
    state = status.initial_activity_state()
    status.apply_activity_line(state, ysf_tx_on("20:00:00"), "ysf", 2000)

    # A missing OFF must remain RELAY indefinitely. An older delayed OFF is
    # not evidence that this newer transmission ended.
    status.apply_activity_line(state, ysf_tx_off("19:59:59"), "ysf", 2600)
    assert state["role"] == "relay"

    # A newer ON supersedes the incomplete event. Its own OFF safely recovers
    # state, without an interval where an active transmission is shown Idle.
    status.apply_activity_line(state, ysf_tx_on("20:10:00"), "ysf", 2601)
    status.apply_activity_line(state, ysf_tx_off("20:00:05"), "ysf", 2602)
    assert state["role"] == "relay"
    status.apply_activity_line(state, ysf_tx_off("20:10:03"), "ysf", 2603)
    assert state["role"] == "idle"

    # Rapid consecutive lifecycle pairs remain independent and chronological.
    for start, end in (("20:10:04", "20:10:05"), ("20:10:06", "20:10:07")):
        status.apply_activity_line(state, ysf_tx_on(start), "ysf", 2604)
        assert state["role"] == "relay"
        status.apply_activity_line(state, ysf_tx_off(end), "ysf", 2605)
        assert state["role"] == "idle"


def test_astapi_tri_state() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-astapi-") as raw:
        cache_dir = Path(raw)
        path = cache_dir / "astapi-123456.json"
        path.write_text(json.dumps({
            "updated": 1000,
            "current": {"123456": {"remote_nodes": [
                {"node": "1111", "keyed": "yes"},
                {"node": "2222", "keyed": "no", "link": "Established"},
                {"node": "3333", "keyed": "N/A"},
            ], "current_talker": {
                "node": "511681", "info": "KR9RK", "started_epoch": 995,
            }}},
        }), encoding="utf-8")
        path.chmod(0o644)
        values = status.astapi_key_states("123456", {"1111", "2222", "3333", "4444"}, 1000, cache_dir)
        assert values == {"1111": True, "2222": False, "3333": None, "4444": None}
        evidence = status.astapi_bridge_evidence("123456", {"1111", "2222"}, 1000, cache_dir)
        assert evidence["connected"] == {"1111": False, "2222": True}
        assert evidence["caller"] == "KR9RK" and evidence["caller_node"] == "511681"
        path.chmod(0o664)
        assert all(value is None for value in status.astapi_key_states("123456", {"1111", "2222"}, 1000, cache_dir).values())
        path.chmod(0o644)
        assert all(value is None for value in status.astapi_key_states("123456", {"1111"}, 1010, cache_dir).values())


def test_november_8_standard_activity_pipeline() -> None:
    """Use the actual Netoholics P25 log shapes from the November 8 live test."""
    config = {
        "node": "674982",
        "bridges": [
            {"id": "p25", "mode": "p25", "cardType": "standard", "node": "1003"},
            {"id": "m17", "mode": "m17", "cardType": "standard", "node": "1004"},
        ],
    }
    incoming = [
        "p25\tM: 2026-11-08 22:38:46.875 P25, received network transmission from KE7WIL to TG 6749\n",
        "p25\tM: 2026-11-08 22:39:01.646 P25, network end of transmission, 15.1 seconds, 0% packet loss\n",
    ]
    outgoing_start = [
        "p25\tM: 2026-11-08 22:39:19.029 P25, TX state = ON\n",
    ]
    outgoing_end = [
        "p25\tM: 2026-11-08 22:39:31.674 P25, TX state = OFF\n",
    ]
    incoming_now = 1794177541
    outgoing_now = 1794177559
    with tempfile.TemporaryDirectory(prefix="asr-november-8-") as raw:
        root = Path(raw)
        astapi = root / "astapi-674982.json"
        astapi.write_text(json.dumps({
            "updated": incoming_now,
            "current": {"674982": {"remote_nodes": [
                {"node": "1003", "keyed": "no", "link": "Established"},
                {"node": "1004", "keyed": "no", "link": "Established"},
            ]}},
        }), encoding="utf-8")
        astapi.chmod(0o644)
        states: dict[str, dict] = {}
        first = status.standard_live_payload(
            config, states, [], incoming_now, root, external_lines=incoming,
        )
        assert first["bridges"]["p25"]["role"] == "idle"
        assert first["bridges"]["p25"]["last_source_user"] == "KE7WIL"
        assert first["bridges"]["p25"]["tx_events"][0]["duration_seconds"] == 15.1
        assert first["bridges"]["p25"]["tx_events"][0]["direction"] == "incoming"
        assert first["bridges"]["p25"]["tx_events"][0]["source_protocol"] == "P25"
        assert first["bridges"]["p25"]["online"] is True

        astapi.write_text(json.dumps({
            "updated": outgoing_now,
            "current": {"674982": {
                "remote_nodes": [
                    {"node": "1003", "keyed": "no", "link": "Established"},
                    {"node": "1004", "keyed": "no", "link": "Established"},
                ],
                "current_talker": {
                    "node": "674980", "info": "KN4EWT", "started_epoch": outgoing_now,
                },
            }},
        }), encoding="utf-8")
        second = status.standard_live_payload(
            config, states, [], outgoing_now, root, external_lines=outgoing_start,
        )
        assert second["bridges"]["p25"]["role"] == "relay"
        third = status.standard_live_payload(
            config, states, [], outgoing_now + 12, root, external_lines=outgoing_end,
        )
        p25 = third["bridges"]["p25"]
        assert p25["role"] == "idle" and p25["last_source_user"] == "KE7WIL"
        assert [row["callsign"] for row in p25["tx_events"]] == ["", "KE7WIL"]
        assert [row["identity_available"] for row in p25["tx_events"]] == [False, True]
        assert [row["direction"] for row in p25["tx_events"]] == ["outgoing", "incoming"]

        output = root / "bridge-live.json"
        status.atomic_json(output, third)
        restored = status.restore_standard_states(output, outgoing_now + 13)
        replayed = status.standard_live_payload(
            config, restored, [], outgoing_now + 13, root,
            external_lines=incoming + outgoing_start + outgoing_end,
        )
        assert len(replayed["bridges"]["p25"]["tx_events"]) == 2

        m17 = status.initial_activity_state()
        status.apply_m17_activity(
            m17, "M: 2026-11-08 23:05:03.487 USRP voice received as first frame", outgoing_now,
        )
        status.apply_m17_activity(
            m17, "M: 2026-11-08 23:05:05.090 USRP received end of voice transmission, 1.6 seconds", outgoing_now,
        )
        assert m17["tx_events"][0]["callsign"] == ""
        assert m17["tx_events"][0]["identity_available"] is False
        assert m17["tx_events"][0]["direction"] == "outgoing"


def test_simultaneous_relay_identity_and_connection_recovery() -> None:
    now = 1794179200
    config = {"node": "674982", "bridges": [
        {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1001"},
        {"id": "ysf", "mode": "ysf", "cardType": "standard", "node": "1002"},
    ]}
    lines = [
        "M: 2026-11-08 23:06:40.000 DMR, TX state = ON",
        "M: 2026-11-08 23:06:40.000 YSF, TX state = ON",
        "M: 2026-11-08 23:06:41.000 DMR, TX state = OFF, DMR frame count was 1 frame",
        "M: 2026-11-08 23:06:41.000 YSF, TX state = OFF",
    ]
    with tempfile.TemporaryDirectory(prefix="asr-simultaneous-") as raw:
        root = Path(raw)
        cache = root / "astapi-674982.json"

        def write_cache(updated: int, nodes: list[str], caller: str = "KR9RK") -> None:
            cache.write_text(json.dumps({
                "updated": updated,
                "current": {"674982": {
                    "remote_nodes": [
                        {"node": node, "keyed": "no", "link": "Established"}
                        for node in nodes
                    ],
                    "current_talker": {
                        "node": "511681", "info": caller, "started_epoch": updated,
                    },
                }},
            }), encoding="utf-8")
            cache.chmod(0o644)

        write_cache(now, ["1001", "1002"])
        states: dict[str, dict] = {}
        payload = status.standard_live_payload(config, states, lines, now + 1, root)
        for bridge_id in ("dmr", "ysf"):
            entry = payload["bridges"][bridge_id]
            assert entry["role"] == "idle" and entry["online"] is True
            assert entry["last_source_user"] == ""
            assert entry["tx_events"][0]["callsign"] == ""
            assert entry["tx_events"][0]["identity_available"] is False
            assert entry["tx_events"][0]["direction"] == "outgoing"
            assert entry["tx_events"][0]["duration_seconds"] == 1.0

        write_cache(now + 2, ["1002"])
        lost = status.standard_live_payload(config, states, [], now + 2, root)
        assert lost["bridges"]["dmr"]["online"] is False
        assert lost["bridges"]["ysf"]["online"] is True
        write_cache(now + 3, ["1001", "1002"])
        recovered = status.standard_live_payload(config, states, [], now + 3, root)
        assert recovered["bridges"]["dmr"]["online"] is True

        stale = status.standard_live_payload(config, states, [], now + 20, root)
        assert stale["bridges"]["dmr"]["online"] is None
        assert stale["bridges"]["ysf"]["online"] is None

        # A bridge node is transport metadata and must never become a caller.
        write_cache(now + 4, ["1001", "1002"], "1001")
        evidence = status.astapi_bridge_evidence("674982", {"1001", "1002"}, now + 4, root)
        assert evidence["caller"] == ""


def test_direct_service_discovery() -> None:
    from unittest.mock import patch
    from types import SimpleNamespace
    config = {"bridges": [{
        "id": "dmr_direct", "mode": "dmr", "backendMode": "managed",
        "mmdvmService": "asr-dmr-mmdvm.service",
        "analogBridgeService": "asr-dmr-analog.service",
        "adminService": "asr-dmr-admin.service",
    }]}
    with tempfile.TemporaryDirectory(prefix="asr-service-status-") as raw:
        client = Path(raw) / "service-status"
        with patch.object(status, "CONTAINER_SERVICE_STATUS", client):
            command, drop_privileges = status.service_status_invocation("asr-dmr-mmdvm.service")
            assert command[0] == "systemctl" and drop_privileges is None
            client.write_text("#!/bin/sh\n", encoding="utf-8")
            with patch.object(status.os, "geteuid", return_value=33):
                command, drop_privileges = status.service_status_invocation("asr-dmr-mmdvm.service")
            assert command[0] == str(client) and drop_privileges is None
    def show(args, **_kwargs):
        assert args[0:2] == ["systemctl", "show"]
        return SimpleNamespace(stdout="ActiveState=active\nNRestarts=0\nActiveEnterTimestampMonotonic=1000000\n", returncode=0)
    with patch.object(status.subprocess, "run", side_effect=show) as runner:
        units, issues = status.bridge_service_health(config, "dmr_direct")
    assert units == ["asr-dmr-mmdvm.service", "asr-dmr-analog.service", "asr-dmr-admin.service"]
    assert issues == [] and runner.call_count == 3

    # Historical service start-time skew is normal after maintenance; only a
    # fresh partial restart should take an otherwise active chain offline.
    def skewed_show(args, **_kwargs):
        epoch = 940_000_000 if args[2] == "asr-dmr-admin.service" else 900_000_000
        return SimpleNamespace(stdout=f"ActiveState=active\nNRestarts=0\nActiveEnterTimestampMonotonic={epoch}\n", returncode=0)
    with patch.object(status.time, "monotonic", return_value=1000), patch.object(status.subprocess, "run", side_effect=skewed_show):
        _, issues = status.bridge_service_health(config, "dmr_direct")
    assert len(issues) == 1 and "restarted without its companion" in issues[0]
    with patch.object(status.time, "monotonic", return_value=2000), patch.object(status.subprocess, "run", side_effect=skewed_show):
        _, issues = status.bridge_service_health(config, "dmr_direct")
    assert issues == []
    with patch.object(status.subprocess, "run", side_effect=__import__("subprocess").TimeoutExpired("systemctl", 3)):
        _, issues = status.bridge_service_health(config, "dmr_direct")
        assert len(issues) == 3 and all("could not be checked" in issue for issue in issues)
    with patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout="ActiveState=active\nNRestarts=bad\n", returncode=0)):
        _, issues = status.bridge_service_health(config, "dmr_direct")
        assert len(issues) == 3 and all("invalid service status" in issue for issue in issues)
    # An unmanaged bridge cannot inject arbitrary service names.
    with patch.object(status.subprocess, "run") as runner:
        assert status.bridge_service_health({"bridges": [{"id": "dmr_direct", "mmdvmService": "x.service"}]}, "dmr_direct") == ([], [])
        runner.assert_not_called()
    # Corrupt configuration must not crash status polling or run arbitrary units.
    with patch.object(status.subprocess, "run") as runner:
        assert status.bridge_service_health({"bridges": None}, "dmr_direct") == ([], [])
        assert status.bridge_service_health({"bridges": {"bad": "shape"}}, "dmr_direct") == ([], [])
        runner.assert_not_called()
    with patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout="", returncode=1)):
        _, issues = status.bridge_service_health(config, "dmr_direct")
        assert len(issues) == 3 and all("not active" in issue for issue in issues)

    ysf_units = [
        "netoholics-native-ysf-gateway.service",
        "netoholics-native-ysf-reflector.service",
        "netoholics-native-ysf-mmdvm.service",
        "netoholics-native-ysf-analog.service",
        "netoholics-native-ysf-vocoder.service",
    ]
    ysf_config = {"bridgeHealthServices": {"ysf_net": ysf_units}, "bridges": [{
        "id": "ysf_net", "mode": "ysf", "cardType": "standard",
        "backendMode": "managed",
        "ysfGatewayService": ysf_units[0],
        "mmdvmService": ysf_units[2],
        "analogBridgeService": ysf_units[3],
        "emulatorService": ysf_units[4],
    }]}
    with patch.object(status.subprocess, "run", side_effect=show):
        units, issues = status.bridge_service_health(ysf_config, "ysf_net")
    assert units == ysf_units and issues == []
    healthy = status.public_entry(ysf_config["bridges"][0], status.initial_activity_state(), units, issues)
    assert healthy["state"] == "Idle" and healthy["health_severity"] is None

    def one_ysf_offline(args, **_kwargs):
        active = args[2] != ysf_units[0]
        return SimpleNamespace(
            stdout=("ActiveState=active\nNRestarts=0\nActiveEnterTimestampMonotonic=1000000\n" if active else "ActiveState=inactive\n"),
            returncode=0,
        )
    with patch.object(status.subprocess, "run", side_effect=one_ysf_offline):
        units, issues = status.bridge_service_health(ysf_config, "ysf_net")
    offline = status.public_entry(ysf_config["bridges"][0], status.initial_activity_state(), units, issues)
    assert offline["health_severity"] == "offline"
    assert "gateway" in offline["warning"]


def test_standard_payload_and_ambiguity() -> None:
    for invalid in (None, {}, "not-a-list", 7):
        assert status.configured_net_log_stems({"bridges": invalid}) == frozenset()
        assert status.all_configured_standard_bridges({"bridges": invalid}) == []
        assert status.configured_standard_bridges({"bridges": invalid}) == {}
        assert status.standard_live_payload({"node": "123456", "bridges": invalid}, {}, [], 100)["bridges"] == {}
    config = {
        "node": "123456",
        "callsign": "N0LOCAL",
        "bridges": [
            {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111", "title": "DMR Bridge"},
            {"id": "ysf", "mode": "ysf", "cardType": "standard", "node": "2222", "title": "YSF Bridge"},
        ],
    }
    with tempfile.TemporaryDirectory(prefix="asr-standard-") as raw:
        cache_dir = Path(raw)
        states: dict[str, dict] = {}
        payload = status.standard_live_payload(
            config,
            states,
            [dmr_source("14:00:00", "DMRUSER", 1), ysf_source("14:00:01", "YSFUSER")],
            700,
            cache_dir,
        )
        assert payload["bridges"]["dmr"]["role"] == "source"
        assert payload["bridges"]["dmr"]["current_user"] == "DMRUSER"
        assert payload["bridges"]["ysf"]["role"] == "source"
        assert payload["bridges"]["ysf"]["current_user"] == "YSFUSER"

        payload = status.standard_live_payload(
            config,
            states,
            [dmr_watchdog("14:00:05", 1), ysf_watchdog("14:00:06")],
            706,
            cache_dir,
        )
        for mode in ("dmr", "ysf"):
            assert payload["bridges"][mode]["role"] == "idle"
            assert payload["bridges"][mode]["current_user"] == ""
            assert payload["bridges"][mode]["caller"] == ""
            assert payload["bridges"][mode]["last_user"] != "-"
            assert len(payload["bridges"][mode]["tx_events"]) == 1
            assert payload["bridges"][mode]["tx_events"][0]["direction"] == "incoming"
            assert payload["bridges"][mode]["tx_events"][0]["source_protocol"] == mode.upper()
            assert len(payload["bridges"][mode]["recent_users"]) == 1

        expires_at = max(states[mode]["last_source_epoch"] for mode in ("dmr", "ysf")) + status.BRIDGE_RECENT_MAX_AGE_SECONDS + 1
        payload = status.standard_live_payload(config, states, [], expires_at, cache_dir)
        for mode in ("dmr", "ysf"):
            assert payload["bridges"][mode]["last_user"] == "-"
            assert payload["bridges"][mode]["last_source_epoch"] == 0
            assert payload["bridges"][mode]["tx_events"] == []
            assert payload["bridges"][mode]["recent_users"] == []

        ambiguous = dict(config)
        ambiguous["bridges"] = config["bridges"] + [
            {"id": "dmr_two", "mode": "dmr", "cardType": "standard", "node": "3333"},
        ]
        assert "dmr" not in status.configured_standard_bridges(ambiguous)
        assert "ysf" in status.configured_standard_bridges(ambiguous)
        # Two DMR cards remain visible, but generic DMR logs must not be
        # attributed to either one (including stale pre-ambiguity activity).
        ambiguous_payload = status.standard_live_payload(
            ambiguous, states, [dmr_source("14:00:08", "WRONGCARD", 1)],
            expires_at + 1, cache_dir,
        )
        assert set(ambiguous_payload["bridges"]) == {"dmr", "dmr_two", "ysf"}
        for bridge_id in ("dmr", "dmr_two"):
            entry = ambiguous_payload["bridges"][bridge_id]
            assert entry["role"] == "idle" and entry["current_user"] == ""
            assert entry["last_user"] == "-" and entry["tx_events"] == []



def test_stuck_tx_safety_window() -> None:
    # A missing EOT must not pin any card in TX/RELAY forever. Genuine
    # two-minute QSOs remain active; expiry must never invent activity.
    config = {"node": "123456", "bridges": [
        {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"},
        {"id": "ysf", "mode": "ysf", "cardType": "standard", "node": "2222"},
    ]}
    with tempfile.TemporaryDirectory(prefix="asr-stuck-tx-") as raw:
        root = Path(raw)
        start = 1_800_000_000
        for bridge_id, role in (("dmr", "source"), ("ysf", "relay")):
            states: dict[str, dict] = {}
            state = status.initial_activity_state()
            state.update({"role": role,
                          "current_user": "N0CALL" if role == "source" else "",
                          "active_start_epoch": start, "source_observed_at": start,
                          "observed": True})
            states[bridge_id] = state
            for elapsed in (120, status.ACTIVE_STATE_MAX_AGE_SECONDS):
                result = status.standard_live_payload(config, states, [], start + elapsed, root)
                assert result["bridges"][bridge_id]["role"] == role
                assert result["bridges"][bridge_id]["current_user"] == ("N0CALL" if role == "source" else "")
            result = status.standard_live_payload(
                config, states, [], start + status.ACTIVE_STATE_MAX_AGE_SECONDS + 1, root
            )
            assert result["bridges"][bridge_id]["role"] == "idle"
            assert result["bridges"][bridge_id]["current_user"] == ""
            assert result["bridges"][bridge_id]["active_start_epoch"] == 0
            assert result["bridges"][bridge_id]["tx_events"] == []


def test_log_follower_safety() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-mmdvm-logs-") as raw:
        log_dir = Path(raw)
        log_dir.chmod(0o755)
        safe = log_dir / "MMDVM_Bridge-2026-08-21.log"
        safe.write_text(dmr_source("14:30:00") + "\n", encoding="utf-8")
        safe.chmod(0o644)
        unsafe = log_dir / "MMDVM_Bridge_Unsafe-2026-08-21.log"
        unsafe.write_text(ysf_source("14:30:01") + "\n", encoding="utf-8")
        unsafe.chmod(0o666)
        linked = log_dir / "MMDVM_Bridge_Link-2026-08-21.log"
        linked.symlink_to(safe)
        net = log_dir / "MMDVM_Bridge_TestNet-2026-08-21.log"
        net.write_text(dmr_source("14:30:02", "NET") + "\n", encoding="utf-8")
        net.chmod(0o644)
        manual = log_dir / "MMDVM_Bridge_Manual-2026-08-21.log"
        manual.write_text(dmr_source("14:30:03", "MANUAL") + "\n", encoding="utf-8")
        manual.chmod(0o644)
        lines = status.MmdvmFollower(log_dir).read_lines(frozenset({"MMDVM_Bridge_TestNet"}))
        assert lines == [dmr_source("14:30:00") + "\n"]


def test_standard_net_log_isolation() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-ysf-net-ini-") as raw_ini:
        ini = Path(raw_ini) / "MMDVM_Bridge.ini"
        ini.write_text(
            "[Log]\nFilePath=/var/log/mmdvm\nFileRoot=MMDVM_Bridge_CustomYsfNet\n",
            encoding="utf-8",
        )
        ini.chmod(0o644)
        assert status.mmdvm_ini_log_root(ini) == "MMDVM_Bridge_CustomYsfNet"
        ini.chmod(0o666)
        assert status.mmdvm_ini_log_root(ini) == ""

    config = {
        "node": "123456",
        "bridges": [
            {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"},
            {"id": "ysf", "mode": "ysf", "cardType": "standard", "node": "2222"},
            {
                "id": "dmr_net", "mode": "dmr", "cardType": "dmr_net", "node": "3333",
                "dvswitchScript": "/opt/MMDVM_Bridge_DmrNet/dvswitch.sh",
            },
            {
                "id": "ysf_net", "mode": "ysf", "cardType": "ysf_net", "node": "4444",
                "mmdvmConfig": "/opt/MMDVM_Bridge_YsfNet/MMDVM_Bridge.ini",
            },
        ],
    }
    assert status.configured_net_log_stems(config) == frozenset({
        "MMDVM_Bridge_DmrNet", "MMDVM_Bridge_YsfNet",
    })
    malformed = {"bridges": [{
        "cardType": "dmr_net",
        "dvswitchScript": "/tmp/MMDVM_Bridge_DmrNet/dvswitch.sh",
    }]}
    assert not status.configured_net_log_stems(malformed)

    with tempfile.TemporaryDirectory(prefix="asr-standard-net-logs-") as raw:
        root = Path(raw)
        root.chmod(0o755)
        standard_log = root / "MMDVM_Bridge-2026-08-21.log"
        standard_log.write_text(
            dmr_source("14:40:00", "STANDARD_DMR", 2) + "\n"
            + ysf_source("14:40:01", "STANDARDYSF") + "\n",
            encoding="utf-8",
        )
        dmr_net_log = root / "MMDVM_Bridge_DmrNet-2026-08-21.log"
        dmr_net_log.write_text(dmr_source("14:40:02", "NET_DMR", 2) + "\n", encoding="utf-8")
        ysf_net_log = root / "MMDVM_Bridge_YsfNet-2026-08-21.log"
        ysf_net_log.write_text(ysf_source("14:40:03", "NETYSF") + "\n", encoding="utf-8")
        for path in (standard_log, dmr_net_log, ysf_net_log):
            path.chmod(0o644)
        lines = status.MmdvmFollower(root).read_lines(status.configured_net_log_stems(config))
        states: dict[str, dict] = {}
        payload = status.standard_live_payload(config, states, lines, 950, root)
        assert payload["bridges"]["dmr"]["current_user"] == "STANDARD_DMR"
        assert payload["bridges"]["ysf"]["current_user"] == "STANDARDYSF"

    conventional_conflict = {
        "node": "123456",
        "bridges": [
            {"id": "ysf", "mode": "ysf", "cardType": "standard", "node": "2222"},
            {
                "id": "ysf_net", "mode": "ysf", "cardType": "ysf_net", "node": "4444",
                "mmdvmConfig": "/opt/MMDVM_Bridge_YSF/MMDVM_Bridge.ini",
            },
        ],
    }
    with tempfile.TemporaryDirectory(prefix="asr-standard-net-conflict-") as raw:
        root = Path(raw)
        root.chmod(0o755)
        conflict_log = root / "MMDVM_Bridge_YSF-2026-08-21.log"
        conflict_log.write_text(ysf_source("14:50:00", "NETONLY") + "\n", encoding="utf-8")
        conflict_log.chmod(0o644)
        lines = status.MmdvmFollower(root).read_lines(
            status.configured_net_log_stems(conventional_conflict)
        )
        assert lines == []
        payload = status.standard_live_payload(conventional_conflict, {}, lines, 960, root)
        assert payload["bridges"]["ysf"]["role"] == "idle"
        assert payload["bridges"]["ysf"]["active"] is False


def test_client_snapshot_evidence() -> None:
    state = status.initial_activity_state()
    status.reconcile_client_snapshot(state, ["N0CALL"], 100)
    assert state["client_events"] == []  # Initial state is not historical connection evidence.
    status.reconcile_client_snapshot(state, None, 101)
    assert state["client_events"] == []  # Missing roster never fabricates evidence.
    status.reconcile_client_snapshot(state, ["N0CALL", "W1ABC"], 102)
    status.reconcile_client_snapshot(state, ["W1ABC"], 103)
    assert ("N0CALL", "disconnect") in [(e["callsign"], e["event"]) for e in state["client_events"]]
    assert ("W1ABC", "connect") in [(e["callsign"], e["event"]) for e in state["client_events"]]


def test_authoritative_client_rosters() -> None:
    now = int(time.time())
    config = {
        "filteredStations": ["CUSTOMBOT"],
        "bridges": [
            {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"},
            {"id": "ysf_net", "mode": "ysf", "cardType": "standard", "node": "2222"},
        ],
    }
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "asr-connected-clients.json"
        path.write_text(json.dumps({
            "dmr": [
                {"callsign": "N0CALL"},
                {"callsign": "ALLSTAR-LEG", "role": "relay"},
                {"callsign": "ALLSTAR-TAGGED", "role": "allstar-relay"},
                {"callsign": "GONE", "connected": False},
                {"callsign": "RFCKRD0"},
                {"callsign": "CUSTOMBOT"},
            ],
            "ysf_net": [],
            "_asr_meta": {
                "dmr": {"kind": "current", "mode": "dmr"},
                "ysf_net": {"kind": "current", "mode": "ysf"},
            },
        }), encoding="utf-8")
        path.chmod(0o664)
        snapshots = status.authoritative_client_snapshots(config, now, path)
        assert snapshots == {"dmr": ["N0CALL"], "ysf_net": []}

        os.utime(path, (now - status.CLIENT_ROSTER_MAX_AGE_SECONDS - 1,) * 2)
        assert status.authoritative_client_snapshots(config, now, path) == {}

        os.utime(path, (now, now))
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["_asr_meta"]["dmr"]["kind"] = "empty"
        path.write_text(json.dumps(payload), encoding="utf-8")
        path.chmod(0o664)
        assert "dmr" not in status.authoritative_client_snapshots(config, now, path)


def test_docker_host_roster_transitions() -> None:
    from unittest.mock import patch
    from types import SimpleNamespace
    now = int(time.time())
    modes = ("dmr", "ysf", "p25", "nxdn", "m17")
    config = {"node":"123456", "bridges":[{"id":mode+"_card", "mode":mode, "node":str(1001+i), "cardType":"standard"} for i,mode in enumerate(modes)]}
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        real_lstat = Path.lstat
        def fixture_lstat(path):
            st = real_lstat(path)
            if path == root:
                return SimpleNamespace(st_mode=st.st_mode, st_uid=0)
            return st
        original = status._safe_json
        def fixture_read(path, **kwargs):
            kwargs.pop("required_uid", None)
            return original(path, **kwargs)
        def write(mode, names, epoch):
            path = root / (mode+"_card.json")
            path.write_text(json.dumps({"schema":1,"bridgeId":mode+"_card","mode":mode,"updatedEpoch":epoch,"clients":[{"callsign":n,"connected":True} for n in names]}))
            path.chmod(0o644)
        states = {}
        with patch.object(Path,"lstat",fixture_lstat), patch.object(status,"_safe_json",side_effect=fixture_read):
            for mode in modes: write(mode,["N0CALL"],now)
            snapshots=status.host_client_snapshots(config,now,root)
            assert len(snapshots)==5
            first=status.standard_live_payload(config,states,[],now,client_snapshots=snapshots,client_snapshot_source="host",health_snapshot={})
            assert all(not row["client_events"] for row in first["bridges"].values())
            for mode in modes: write(mode,["W1ABC","KF0WSS"],now+1)
            second=status.standard_live_payload(config,states,[],now+1,client_snapshots=status.host_client_snapshots(config,now+1,root),client_snapshot_source="host",health_snapshot={})
            for bid, row in second["bridges"].items():
                if bid == "dmr_card":
                    # Docker host has no TGIF roster; its list must not make DMR events.
                    assert not row["client_events"]
                    continue
                assert {(e["callsign"],e["event"]) for e in row["client_events"]}=={("N0CALL","disconnect"),("W1ABC","connect")}
            assert status.host_client_snapshots(config,now+90,root)=={}
            (root/"dmr_card.json").chmod(0o666)
            assert "dmr_card" not in status.host_client_snapshots(config,now+1,root)
            third=status.standard_live_payload(config,states,[],now+2,client_snapshots={},client_snapshot_source="host",health_snapshot={})
            assert all(len(row["client_events"])==(0 if bid=="dmr_card" else 2) for bid,row in third["bridges"].items())
        state=status.initial_activity_state(); status.reconcile_client_snapshot(state,["N0CALL"],now,"native"); status.reconcile_client_snapshot(state,["W1ABC"],now+1,"host"); assert not state["client_events"]


def test_current_tgif_session_activity_gate() -> None:
    from unittest.mock import patch
    now = 1_800_000_000
    base = {"ok": True, "updatedEpoch": now - 5, "clients": []}
    cases = [(base, True), ({**base, "reauthRequired": True}, False), ({**base, "stale": True}, False),
             ({**base, "updatedEpoch": now - 200}, False), ({**base, "ok": False}, False)]
    for payload, expect in cases:
        with patch.object(status, "_safe_json", return_value=payload), \
             patch.object(status, "tgif_session_activity", return_value={"sessions": []}):
            got = status.current_tgif_session_activity(now, Path("/nonexistent"))
            assert (got is not None) == expect, payload


def test_client_snapshot_restart_baseline() -> None:
    now = 1_800_000_000
    config = {"node": "123456", "bridges": [
        {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"},
    ]}
    states: dict[str, dict] = {}
    first = status.standard_live_payload(
        config, states, [], now, client_snapshots={"dmr": ["N0CALL"]})
    assert first["bridges"]["dmr"]["client_events"] == []
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "bridge-live.json"
        path.write_text(json.dumps(first), encoding="utf-8")
        path.chmod(0o644)
        restored = status.restore_standard_states(path, now + 1)
    second = status.standard_live_payload(
        config, restored, [], now + 2, client_snapshots={"dmr": ["W1ABC"]})
    transitions = [(row["callsign"], row["event"]) for row in second["bridges"]["dmr"]["client_events"]]
    assert ("N0CALL", "disconnect") in transitions
    assert ("W1ABC", "connect") in transitions


def test_asrplus_recent_activity_parity() -> None:
    # ASRPlus is distributed separately, not in the ASR release payload.
    # Validate parity in source checkouts without requiring it in staged archives.
    if not (PAYLOAD_ROOT / "scripts/asrplus-status.py").is_file() and not (PAYLOAD_ROOT / "ops/asrplus/asrplus.js").is_file():
        return
    asrplus = load_script("asrplus_status_recent", "asrplus-status.py")
    now = 2_000_000
    rows = asrplus.bridge_recent_activity({
        "tx_events": [
            {"callsign": "N0TX", "epoch": now, "start_epoch": now - 5, "duration_seconds": 5,
             "direction": "incoming", "source_protocol": "DMR"},
            {"callsign": "OUT", "epoch": now, "duration_seconds": 5,
             "direction": "outgoing", "source_protocol": "DMR"},
            {"callsign": "CROSS", "epoch": now, "duration_seconds": 5,
             "direction": "incoming", "source_protocol": "YSF"},
            {"callsign": "OLD", "epoch": now - asrplus.BRIDGE_RECENT_MAX_AGE_SECONDS - 1},
        ],
        "client_events": [
            {"callsign": "W1NEW", "event": "connect", "epoch": now - 1},
            {"callsign": "BAD", "event": "kick", "epoch": now - 2},
        ],
    }, now, "dmr")
    assert [(row["callsign"], row["event"]) for row in rows] == [
        ("N0TX", "transmit"), ("W1NEW", "connect")]
    javascript = (PAYLOAD_ROOT / "ops/asrplus/asrplus.js").read_text(encoding="utf-8")
    assert "recentActivityLabel" in javascript
    assert "DISCONNECTED" in javascript and "TRANSMITTED" in javascript


def test_client_event_retention() -> None:
    now = 1_800_000_000
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "state.json"
        path.write_text(json.dumps({"bridges": {"dmr": {
            "client_events": [
                {"callsign": "FRESH", "event": "connect", "epoch": now - 20},
                {"callsign": "OLD", "event": "disconnect", "epoch": now - status.BRIDGE_RECENT_MAX_AGE_SECONDS - 1},
                {"callsign": "FUTURE", "event": "connect", "epoch": now + 400},
            ]
        }}}))
        path.chmod(0o644)
        restored = status.restore_standard_states(path, now=now)
        assert [item["callsign"] for item in restored["dmr"]["client_events"]] == ["FRESH"]


def test_host_dmr_activity_boundary() -> None:
    from unittest.mock import patch
    now = int(time.time())
    def stamp(epoch):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
    config = {"node": "123456", "bridges": [
        {"id": "dmr_1001", "mode": "dmr", "cardType": "standard", "node": "1001",
         "backendMode": "managed", "architecture": "direct-dvswitch"},
        {"id": "dmr_net", "mode": "dmr", "cardType": "dmr_net", "node": "1999",
         "backendMode": "managed", "architecture": "direct-dvswitch"}]}
    stem = "MMDVM_Bridge_dmr_1001"
    source = f"M: {stamp(now-4)}.100 DMR Slot 2, received network voice header from N0CALL to TG 86753"
    end = f"M: {stamp(now)}.200 DMR Slot 2, received network end of voice transmission, 4.1 seconds, 0% packet loss, BER: 0.0%"
    relay = f"M: {stamp(now)}.300 DMR, TX state = ON"
    assert not status.sanitize_host_dmr_line(f"M: {stamp(now)}.000 password secret", now)
    assert not status.sanitize_host_dmr_line(f"M: {stamp(now+60)}.000 DMR, TX state = ON", now)
    assert status.managed_dmr_stems(config) == frozenset({stem})
    with tempfile.TemporaryDirectory(prefix="asr-dmr-host-") as raw:
        root = Path(raw)
        config_path = root / "config.json"
        config_path.write_text(json.dumps(config))
        output = root / "activity.json"
        log_dir = root / "logs"; log_dir.mkdir(mode=0o755)
        (log_dir / (stem + ".log")).write_text(source + "\n")
        (log_dir / "MMDVM_Bridge_dmr_net.log").write_text(source + "\n")
        for log in log_dir.iterdir():
            log.chmod(0o600)
        # Developer-owned fixture emulates a root-owned boundary; production
        # publisher and reader both demand actual root ownership.
        original = status._safe_json
        def fixture_read(path, **kwargs):
            kwargs.pop("required_uid", None)
            return original(path, **kwargs)
        with patch.object(status, "_safe_json", side_effect=fixture_read):
            status.publish_host_dmr_activity(config_path, output, log_dir, once=True)
            feed = json.loads(output.read_text())
            assert list(feed["events"]) == [stem]
            seen = {}; states = {}
            tagged = status.host_dmr_activity(config, now, seen, output)
            assert tagged == [stem + "\t" + source]
            active = status.standard_live_payload(config, states, [], now, root, tagged_lines=tagged)["bridges"]["dmr_1001"]
            assert active["role"] == "source" and active["current_user"] == "N0CALL", active
            assert status.host_dmr_activity(config, now, seen, output) == []
            feed["events"][stem].append(status.sanitize_host_dmr_line(end, now))
            status.atomic_json(output, feed)
            tagged = status.host_dmr_activity(config, now, seen, output)
            idle = status.standard_live_payload(config, states, [], now, root, tagged_lines=tagged)["bridges"]["dmr_1001"]
            assert idle["role"] == "idle" and idle["last_source_user"] == "N0CALL", idle
            assert len(idle["tx_events"]) == 1 and idle["tx_events"][0]["direction"] == "incoming", idle
            feed["events"][stem].append(relay); status.atomic_json(output, feed)
            tagged = status.host_dmr_activity(config, now, seen, output)
            outgoing = status.standard_live_payload(config, states, [], now, root, tagged_lines=tagged)["bridges"]["dmr_1001"]
            assert outgoing["role"] == "relay" and not outgoing["current_user"], outgoing
            assert status.host_dmr_activity(config, now+10, {}, output) == []
            feed["node"] = "654321"; status.atomic_json(output, feed)
            assert status.host_dmr_activity(config, now, {}, output) == []
            output.chmod(0o666)
            assert status.host_dmr_activity(config, now, {}, output) == []


def test_host_standard_activity_boundary() -> None:
    now = int(time.time())
    stamp = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))
    config = {"node":"123456","callsign":"N0OWNER","bridges":[
        {"id":f"{mode}_100{i}","mode":mode,"node":f"100{i}","cardType":"standard",
         "architecture":"direct-dvswitch","backendMode":"managed"}
        for i,mode in enumerate(("dmr","ysf","p25","nxdn"),1)]}
    config["bridges"].extend([
        {"id":"ysf_net","mode":"ysf","node":"1999","cardType":"ysf_net",
         "architecture":"direct-dvswitch","backendMode":"managed"},
        {"id":"m17_1005","mode":"m17","node":"1005","backendMode":"managed"}])
    modes = status.managed_host_activity_modes(config)
    assert len(modes)==4 and set(modes.values())=={"dmr","ysf","p25","nxdn"}
    with tempfile.TemporaryDirectory(prefix="asr-standard-host-") as raw:
        root=Path(raw); cfg=root/"config.json"; cfg.write_text(json.dumps(config))
        logs=root/"logs"; logs.mkdir(mode=0o755); out=root/"activity.json"
        fixtures = {
            "ysf": (f"M: {stamp(now-10)}.455 YSF, received network data from N0OWNER    to ALL        at N0OWNER",
                    f"M: {stamp(now)}.708 YSF, received network end of transmission, 10.4 seconds, 0% packet loss, BER: 0.0%"),
            "p25": (f"M: {stamp(now-10)}.100 P25, received network transmission from N0P25 to TG 101",
                    f"M: {stamp(now)}.200 P25, network end of transmission, 10.1 seconds"),
            "nxdn": (f"M: {stamp(now-10)}.100 NXDN, received network transmission from N0NXDN to TG 101",
                     f"M: {stamp(now)}.200 NXDN, received network end of transmission, 10.1 seconds")}
        for stem,mode in modes.items():
            if mode not in fixtures: continue
            source,end=fixtures[mode]
            path=logs/(stem+".log")
            path.write_text(source+"\n"+end+"\n"+f"M: {stamp(now)}.999 {mode.upper()}, password should-not-leak\n")
            path.chmod(0o600)
        (logs/"MMDVM_Bridge_ysf_net.log").write_text(fixtures["ysf"][0]+"\n")
        original=status._safe_json
        def fixture_read(path, **kw):
            kw.pop("required_uid",None)
            return original(path,**kw)
        with patch.object(status,"_safe_json",side_effect=fixture_read):
            status.publish_host_dmr_activity(cfg,out,logs,once=True)
            feed=json.loads(out.read_text())
            assert set(feed["events"])==set(modes)
            assert "should-not-leak" not in out.read_text()
            assert "ysf_net" not in out.read_text()
            seen={}; available=set()
            tagged=status.host_dmr_activity(config,now,seen,out,available)
            assert len(tagged)==6 and available==set(modes),tagged
            assert status.host_dmr_activity(config,now,seen,out)==[]
            states={}
            # Exercise actual parser through host-to-container contract.
            # Start first, then finish; no native log mount is involved.
            sources=[x for x in tagged if "received network" in x and " from " in x]
            endings=[x for x in tagged if "end of transmission" in x]
            active=status.standard_live_payload(config,states,[],now-1,root,tagged_lines=sources)["bridges"]
            for key in ("ysf_1002","p25_1003","nxdn_1004"):
                assert active[key]["role"]=="source",active[key]
            idle=status.standard_live_payload(config,states,[],now,root,tagged_lines=endings)["bridges"]
            for key,call,duration in (("ysf_1002","N0OWNER",10.4),("p25_1003","N0P25",10.1),("nxdn_1004","N0NXDN",10.1)):
                assert idle[key]["role"]=="idle" and idle[key]["last_source_user"]==call,idle[key]
                assert len(idle[key]["tx_events"])==1 and idle[key]["tx_events"][0]["duration_seconds"]==duration,idle[key]
            # A cross-mode line, invalid timestamp, arbitrary suffix, and
            # unconfigured/ambiguous card cannot enter through this boundary.
            ysf_stem="MMDVM_Bridge_ysf_1002"
            feed["events"][ysf_stem].append(status.sanitize_host_activity_line(fixtures["p25"][0],"p25",now))
            feed["events"][ysf_stem].append(f"M: {stamp(now+60)}.000 YSF, TX state = ON")
            feed["events"][ysf_stem].append(f"M: {stamp(now)}.000 YSF, received network data from N0OWNER to SECRET")
            status.atomic_json(out,feed)
            assert status.host_dmr_activity(config,now,seen,out)==[]
            assert status.host_dmr_activity(config,now+10,{},out)==[]
            feed["node"]="654321";status.atomic_json(out,feed)
            assert status.host_dmr_activity(config,now,{},out)==[]
            feed["node"]="123456";status.atomic_json(out,feed);out.chmod(0o666)
            assert status.host_dmr_activity(config,now,{},out)==[]
        # Repeated headers may update activity but not the stream start.
        for mode in ("ysf","p25","nxdn"):
            state=status.initial_activity_state()
            source=fixtures[mode][0]
            ending=fixtures[mode][1]
            repeat=source.replace(stamp(now-10),stamp(now-5))
            for line in (source,repeat):
                status.apply_activity_line(state,status.sanitize_host_activity_line(line,mode,now),mode,now)
            assert state["active_start_epoch"]==now-10
            status.apply_activity_line(state,status.sanitize_host_activity_line(ending,mode,now),mode,now)
            assert len(state["tx_events"])==1 and state["tx_events"][0]["start_epoch"]==now-10
        # Test YSF D2/D3 after sanitization, not just native log parsing.
        def line(t,body): return f"M: {stamp(t)}.100 YSF, "+body
        def apply(state,t,body):
            clean=status.sanitize_host_activity_line(line(t,body),"ysf",now)
            assert clean and status.sanitize_host_activity_line(clean,"ysf",now)==clean
            status.apply_activity_line(state,clean,"ysf",now,frozenset({"N0OWNER"}))
        state=status.initial_activity_state()
        apply(state,now-100,"TX state = ON")
        apply(state,now-10,"received network data from N0OWNER to ALL")
        apply(state,now,"received network end of transmission, 10.0 seconds")
        assert state["role"]=="idle" and state["last_source_user"]=="N0OWNER"
        assert len(state["tx_events"])==1 and state["tx_events"][0]["direction"]=="incoming"
        state=status.initial_activity_state()
        apply(state,now-10,"received network data from N0OWNER to ALL")
        apply(state,now-9,"TX state = ON")
        apply(state,now-1,"received network end of transmission, 9.0 seconds")
        apply(state,now,"TX state = OFF")
        assert not any(e["direction"]=="incoming" for e in state["tx_events"])
        assert not state["last_source_user"]
        ambiguous={"bridges":config["bridges"]+[dict(config["bridges"][1],id="ysf_other",node="1006")]}
        assert "ysf" not in status.managed_host_activity_modes(ambiguous).values()


def test_native_managed_dmr_path() -> None:
    """Native direct-DMR must work from local logs without Docker evidence."""
    from unittest.mock import patch
    with tempfile.TemporaryDirectory(prefix="asr-native-dmr-") as raw:
        root = Path(raw)
        config = {"node":"123456", "bridges":[{"id":"dmr_1001", "node":"1001",
            "mode":"dmr", "cardType":"standard", "architecture":"direct-dvswitch", "backendMode":"managed"}]}
        cfg = root / "config.json"; cfg.write_text(json.dumps(config)); cfg.chmod(0o644)
        log_dir = root / "logs"; log_dir.mkdir(mode=0o755)
        log = log_dir / "MMDVM_Bridge_dmr_1001.log"
        now = int(time.time())
        stamp = lambda epoch: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
        source = f"M: {stamp(now-4)}.100 DMR Slot 2, received network voice header from N0CALL to TG 86753"
        end = f"M: {stamp(now)}.200 DMR Slot 2, received network end of voice transmission, 4.1 seconds, 0% packet loss, BER: 0.0%"
        log.write_text(source + "\n"); log.chmod(0o600)
        out = root / "run/bridge-live.json"
        with patch.object(status, "host_dmr_activity", side_effect=AssertionError("native read Docker feed")):
            status.watch_standard_status(cfg, out, log_dir, once=True, docker_host_activity=False)
            row = json.loads(out.read_text())["bridges"]["dmr_1001"]
            assert row["role"] == "source" and row["current_user"] == "N0CALL", row
            with log.open("a") as f: f.write(end + "\n")
            status.watch_standard_status(cfg, out, log_dir, once=True, docker_host_activity=False)
            row = json.loads(out.read_text())["bridges"]["dmr_1001"]
            assert row["role"] == "idle" and row["last_source_user"] == "N0CALL", row
            assert any(e["direction"] == "incoming" and e["callsign"] == "N0CALL" for e in row["tx_events"]), row
        # Cached health must be sufficient to produce live activity: never
        # synchronously invoke a potentially blocked health probe.
        with patch.object(status, "bridge_service_health", side_effect=AssertionError("blocking health check")):
            row = status.standard_live_payload(config, {}, [], now, root,
                tagged_lines=["MMDVM_Bridge_dmr_1001\t" + source], health_snapshot={})["bridges"]["dmr_1001"]
            assert row["current_user"] == "N0CALL"


def test_native_managed_multi_dmr_path() -> None:
    """Several managed DMR networks on one node each keep their own talkers (#123)."""
    with tempfile.TemporaryDirectory(prefix="asr-native-multi-dmr-") as raw:
        root = Path(raw)
        ids = ("dmr_tgif", "dmr_freedmr", "dmr_vkdmr")
        config = {"node":"123456", "bridges":[{"id":bid, "node":str(1001 + i), "mode":"dmr",
            "cardType":"standard", "architecture":"direct-dvswitch", "backendMode":"managed"}
            for i, bid in enumerate(ids)]}
        assert "dmr" not in status.configured_standard_bridges(config)
        assert set(status.managed_log_bridges(config)) == {f"MMDVM_Bridge_{bid}" for bid in ids}
        cfg = root / "config.json"; cfg.write_text(json.dumps(config)); cfg.chmod(0o644)
        log_dir = root / "logs"; log_dir.mkdir(mode=0o755)
        now = int(time.time())
        stamp = lambda epoch: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
        callers = {"dmr_tgif": "N0CALL", "dmr_freedmr": "N1CALL"}
        for bid, caller in callers.items():
            log = log_dir / f"MMDVM_Bridge_{bid}.log"
            log.write_text(f"M: {stamp(now-3)}.100 DMR Slot 2, received network voice header from {caller} to TG 9990\n")
            log.chmod(0o600)
        out = root / "run/bridge-live.json"
        status.watch_standard_status(cfg, out, log_dir, once=True, docker_host_activity=False)
        rows = json.loads(out.read_text())["bridges"]
        for bid, caller in callers.items():
            assert rows[bid]["role"] == "source" and rows[bid]["current_user"] == caller, rows[bid]
        assert rows["dmr_vkdmr"]["role"] == "idle" and rows["dmr_vkdmr"]["last_user"] == "-", rows["dmr_vkdmr"]
        # The DMR installer's shared log directory is root:asr-bridge 0775.
        # That group is trusted; any other group write or world write is not.
        from unittest.mock import patch
        import types
        def follow(mode: int, gid: int) -> int:
            fake = types.SimpleNamespace(st_mode=stat.S_IFDIR | mode, st_uid=0, st_gid=gid)
            account = types.SimpleNamespace(pw_uid=4321, pw_gid=4321)
            follower = status.MmdvmFollower(log_dir)
            with patch.object(status.pwd, "getpwnam", return_value=account), \
                 patch.object(type(log_dir), "lstat", lambda self: fake if self == log_dir else os.lstat(self)):
                return len(follower.read_lines(allowed_stems=frozenset(status.managed_log_bridges(config)), tag_stem=True))
        assert follow(0o775, 4321) > 0
        assert follow(0o775, 9999) == 0
        assert follow(0o777, 4321) == 0
        # A stem that names no configured card is never routed to any card.
        stray = status.standard_live_payload(config, {}, [], now, root, health_snapshot={},
            tagged_lines=[f"MMDVM_Bridge_dmr_other\tM: {stamp(now-1)}.000 DMR Slot 2, received network voice header from N9BAD to TG 9990"])
        assert all(row["current_user"] != "N9BAD" for row in stray["bridges"].values()), stray


def test_standard_once_writer() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-standard-once-") as raw:
        root = Path(raw)
        config_path = root / "config.json"
        config_path.write_text(json.dumps({
            "node": "123456",
            "bridges": [{
                "id": "dmr", "mode": "dmr", "cardType": "standard",
                "node": "1111", "title": "DMR Bridge",
            }],
        }), encoding="utf-8")
        config_path.chmod(0o664)
        assert status._safe_json(config_path, forbidden_write_mask=0o002) is not None
        log_dir = root / "logs"
        log_dir.mkdir(mode=0o755)
        current = time.gmtime()
        date = time.strftime("%Y-%m-%d", current)
        clock = time.strftime("%H:%M:%S", current)
        log = log_dir / f"MMDVM_Bridge-{date}.log"
        log.write_text(
            f"M: {date} {clock}.000 DMR Slot 2, received network voice header from ONCE to TG 12345\n",

            encoding="utf-8",
        )
        log.chmod(0o644)
        output = root / "run/bridge-live.json"
        status.watch_standard_status(config_path, output, log_dir, once=True)
        payload = json.loads(output.read_text(encoding="utf-8"))
        assert payload["bridges"]["dmr"]["current_user"] == "ONCE"
        assert (output.stat().st_mode & 0o777) == 0o644
        config_path.chmod(0o666)
        assert status._safe_json(config_path, forbidden_write_mask=0o002) is None


def test_health_sweep_recovers_without_stopping_activity() -> None:
    # Run the real watcher with deterministic completed health futures. A
    # recurring auxiliary failure must not stop publication, and a recovered
    # sweep must reach the next real payload. No installed node is touched.
    class EndTest(BaseException):
        pass

    with tempfile.TemporaryDirectory(prefix="asr-watcher-health-") as raw:
        root = Path(raw)
        cfg = root / "config.json"
        cfg.write_text(json.dumps({"node": "123456", "bridges": [
            {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"}]}))
        cfg.chmod(0o644)
        log_dir = root / "logs"
        log_dir.mkdir()
        output = root / "run/bridge-live.json"
        futures = []
        payloads = []
        healthy = {"dmr": {"units": ["dmr.service"], "issues": [], "epoch": 1}}

        def submit(*args):
            result = Future()
            futures.append(result)
            if len(futures) <= 2:
                result.set_exception(RuntimeError("injected health failure"))
            else:
                result.set_result(healthy)
            return result

        def tick(_):
            payloads.append(json.loads(output.read_text()))
            if len(payloads) >= 5:
                raise EndTest()

        clock = iter(range(0, 1000, 10))
        with patch.object(status, "ThreadPoolExecutor") as pool, \
             patch.object(status.time, "monotonic", side_effect=lambda: next(clock)), \
             patch.object(status.time, "sleep", side_effect=tick), \
             patch.object(status, "authoritative_client_snapshots", return_value={}), \
             patch.object(status, "tgif_session_activity", return_value=None):
            pool.return_value.submit.side_effect = submit
            try:
                status.watch_standard_status(cfg, output, log_dir, docker_host_activity=False)
            except EndTest:
                pass
        assert len(futures) >= 3 and len(payloads) == 5
        assert all("dmr" in row["bridges"] for row in payloads)
        assert not payloads[1]["bridges"]["dmr"]["repair_available"]
        assert payloads[-1]["bridges"]["dmr"]["repair_available"]


def test_rejected_config_keeps_last_good_bridges() -> None:
    # A Settings write leaves config.json owned by the web user until reapply
    # restores root ownership. The watcher rejects it (here: world-writable,
    # the same rejection path) and must keep publishing the last good cards
    # instead of an empty feed, then pick up the corrected file.
    class EndTest(BaseException):
        pass

    with tempfile.TemporaryDirectory(prefix="asr-watcher-config-") as raw:
        root = Path(raw)
        cfg = root / "config.json"
        good = {"node": "123456", "bridges": [
            {"id": "dmr", "mode": "dmr", "cardType": "standard", "node": "1111"}]}
        cfg.write_text(json.dumps(good))
        cfg.chmod(0o644)
        log_dir = root / "logs"
        log_dir.mkdir()
        output = root / "run/bridge-live.json"
        payloads = []

        def tick(_):
            payloads.append(json.loads(output.read_text()))
            if len(payloads) == 1:
                good["bridges"].append(
                    {"id": "dmr_tgif", "mode": "dmr", "cardType": "standard", "node": "1001"})
                cfg.write_text(json.dumps(good))
                cfg.chmod(0o666)
            elif len(payloads) == 2:
                cfg.chmod(0o644)
            else:
                raise EndTest()

        with patch.object(status, "ThreadPoolExecutor") as pool, \
             patch.object(status.time, "sleep", side_effect=tick), \
             patch.object(status, "authoritative_client_snapshots", return_value={}), \
             patch.object(status, "tgif_session_activity", return_value=None):
            pool.return_value.submit.return_value.done.return_value = False
            try:
                status.watch_standard_status(cfg, output, log_dir, docker_host_activity=False)
            except EndTest:
                pass
        assert sorted(payloads[0]["bridges"]) == ["dmr"]
        assert sorted(payloads[1]["bridges"]) == ["dmr"]
        assert sorted(payloads[2]["bridges"]) == ["dmr", "dmr_tgif"]


def test_net_helpers() -> None:
    dmr = load_script("asr_dmr_net", "asr-bridge-control.py")
    state = dmr.initial_live_state()
    dmr.apply_mmdvm_activity_line(state, dmr_source("15:00:00", "NETDMR", 2), 800)
    dmr.apply_mmdvm_activity_line(state, dmr_watchdog("15:00:04", 2), 804)
    assert state["role"] == "idle" and state["last_user"] == "NETDMR"
    state = dmr.initial_live_state()
    dmr.apply_mmdvm_activity_line(state, dmr_source("15:10:00", "LONGDMR", 1), 900)
    dmr.reconcile_keyed_source(state, True, 1020)
    assert state["role"] == "source"

    ysf = load_script("asr_ysf_net", "asr-ysf-bridge-control.py")
    state = ysf.initial_activity_state()
    ysf.apply_activity_line(state, ysf_source("16:00:00", "NETYSF"), 1100)
    ysf.apply_activity_line(state, ysf_watchdog("16:00:04"), 1104)
    assert state["role"] == "idle" and state["last_user"] == "NETYSF"


def test_wiring_contracts() -> None:
    astapi = (PAYLOAD_ROOT / "compat/allscan-v1.02/astapi/server.php").read_text(encoding="utf-8")
    assert "@chmod($tmp, 0644);" in astapi
    reapply = (SCRIPTS / "asr-reapply.sh").read_text(encoding="utf-8")
    assert "allscan-reimagined-standard-bridge-status.service" in reapply
    assert "systemctl restart allscan-reimagined-standard-bridge-status.service" in reapply
    assert "CapabilityBoundingSet=" in reapply
    # Recurring crashes must remain recoverable by systemd, with a bounded
    # restart rate rather than a permanently exhausted start limit.
    unit = reapply.split('cat > /etc/systemd/system/allscan-reimagined-standard-bridge-status.service', 1)[1].split('\nEOF', 1)[0]
    assert "StartLimitIntervalSec=0" in unit
    assert "Restart=on-failure" in unit and "RestartSec=5s" in unit
    installer_file = installer_path()
    if installer_file is not None:
        installer = installer_file.read_text(encoding="utf-8")
        assert (
            'python3 "$RELEASE_DIR/scripts/asr-bridge-stale-status-self-test.py" '
            '>/dev/null 2>&1'
        ) in installer
        assert installer.count("allscan-reimagined-standard-bridge-status.service") >= 4
        assert "/usr/local/sbin/asr_bridge_status.py" in installer
        standard_check = installer.index(
            'validate_command "configured Standard Bridge status service is active"'
        )
        net_check = installer.index(
            'validate_command "configured DMR Net live service is active"'
        )
        assert standard_check < net_check
        standard_condition = installer.rfind(
            "if python3 - /etc/allscan-reimagined/config.json <<'PY'",
            0,
            standard_check,
        )
        assert standard_condition >= 0
        condition = installer[standard_condition:standard_check]
        assert 'item.get("cardType", "standard") == "standard"' in condition
        assert '.startswith(("dmr", "ysf", "p25", "nxdn", "m17"))' in condition


def test_container_service_batch() -> None:
    from unittest.mock import patch
    from types import SimpleNamespace
    units = ["asr-mqtt-qa_p25.service", "p25gateway-qa_p25.service",
             "mmdvm-bridge-qa_p25.service"]
    config = {"bridgeHealthServices": {"qa_p25": units}}
    def row(unit, state="active", restarts="0", epoch="900000000"):
        return (f"Id={unit}\nActiveState={state}\nNRestarts={restarts}\n"
                f"ActiveEnterTimestampMonotonic={epoch}")
    healthy = "\n\n".join(row(u) for u in reversed(units))
    with tempfile.TemporaryDirectory() as raw:
        client = Path(raw) / "service-status"
        client.touch()
        with patch.object(status, "CONTAINER_SERVICE_STATUS", client), \
             patch.object(status.os, "geteuid", return_value=33):
            with patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout=healthy, returncode=0)) as runner:
                assert status.bridge_service_health(config, "qa_p25") == (units, [])
                runner.assert_called_once()
                assert runner.call_args.args[0] == [str(client), "show-batch", *units]
            unhealthy = "\n\n".join([row(units[0]), row(units[1], "inactive"), row(units[2], restarts="2")])
            with patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout=unhealthy, returncode=0)):
                _, issues = status.bridge_service_health(config, "qa_p25")
                assert len(issues) == 2 and units[1] in issues[0] and "restarted unexpectedly" in issues[1]
            skewed = "\n\n".join([row(units[0]), row(units[1], epoch="940000000"), row(units[2])])
            with patch.object(status.time, "monotonic", return_value=1000), \
                 patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout=skewed, returncode=0)):
                _, issues = status.bridge_service_health(config, "qa_p25")
                assert len(issues) == 1 and "restarted without its companion" in issues[0]
            for bad in ("", row(units[0]), healthy+"\n\n"+row(units[0]),
                        healthy.replace(units[0], "docker.service"),
                        healthy.replace("NRestarts=0", "NRestarts=bad"),
                        healthy.replace("NRestarts=0", "NRestarts=0\nNRestarts=0"),
                        healthy.replace("ActiveEnterTimestampMonotonic=900000000", "")):
                with patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout=bad, returncode=0)):
                    _, issues = status.bridge_service_health(config, "qa_p25")
                    assert len(issues) == 3 and all("could not be checked" in x for x in issues)
            with patch.object(status.subprocess, "run", return_value=SimpleNamespace(stdout=healthy, stderr="failure", returncode=1)):
                assert len(status.bridge_service_health(config, "qa_p25")[1]) == 3
            with patch.object(status.subprocess, "run", side_effect=__import__("subprocess").TimeoutExpired("batch", 3)):
                assert len(status.bridge_service_health(config, "qa_p25")[1]) == 3
            # Old broker rejects the new form; legacy reads remain freshly
            # authorized per unit. Other errors do not cause a polling burst.
            def legacy(args, **kwargs):
                if args[1] == "show-batch":
                    return SimpleNamespace(stdout="", returncode=1,
                        stderr='{"ok":false,"error":"broker control arguments are not allowed"}')
                assert args[1] == "show" and args[2] in units
                return SimpleNamespace(stdout=row(args[2]), returncode=0)
            with patch.object(status.subprocess, "run", side_effect=legacy) as runner:
                assert status.bridge_service_health(config, "qa_p25") == (units, [])
                assert runner.call_count == 4


def test_failed_service_read_is_not_a_fault() -> None:
    from unittest.mock import patch
    unit = "p25gateway-qa_p25.service"
    refused, down = [unit + status.SERVICE_UNCHECKED], [unit + " is not active."]
    bridge = {"id": "qa_p25", "mode": "p25", "node": "1009", "title": "P25"}
    reads: list[list[str]] = []
    clock = [1000.0]
    with patch.object(status, "all_configured_standard_bridges", return_value=[bridge]), \
         patch.object(status, "bridge_service_health", side_effect=lambda *_: ([unit], reads.pop(0))), \
         patch.object(status.time, "monotonic", side_effect=lambda: clock[0]):
        def sweep(issues, previous):
            reads.append(issues)
            return status.collect_service_health({}, previous)
        good = sweep([], {})
        missed = sweep(refused, good)
        assert missed["qa_p25"]["issues"] == []
        clock[0] += 59
        assert sweep(refused, missed)["qa_p25"]["issues"] == []
        # Not hidden for ever: a status that stays unreadable is reported.
        clock[0] += 1
        late = sweep(refused, missed)
        assert late["qa_p25"]["issues"] == refused
        clock[0] += 5
        assert sweep(refused, late)["qa_p25"]["issues"] == refused
        recovered = sweep([], late)
        assert recovered["qa_p25"]["issues"] == [] and "unchecked_since" not in recovered["qa_p25"]
        # A proven fault shows at once and is not cleared by a missed read.
        broken = sweep(down, good)
        assert broken["qa_p25"]["issues"] == down
        assert sweep(refused, broken)["qa_p25"]["issues"] == down
    state = status.initial_activity_state()
    unread = status.public_entry(bridge, state, [unit], refused)
    assert unread["health_severity"] == "warning" and unread["repair_available"] is False
    for proven in (down, refused + down):
        entry = status.public_entry(bridge, state, [unit], proven)
        assert entry["health_severity"] == "offline" and entry["repair_available"] is True


def test_host_zello_dashboard_publisher() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        source_dir, output_dir = root / "dashboard", root / "shared"
        source_dir.mkdir(mode=0o750); output_dir.mkdir(mode=0o755)
        source, output = source_dir / "external-dashboard.json", output_dir / "zello-dashboard.json"
        assert not status.publish_host_zello_dashboard(source, output) and not output.exists()
        payload = {"schema": 1, "sampleEpoch": 1.5, "talkers": {"recent_users": []}}
        source.write_text(json.dumps(payload)); source.chmod(0o640)
        assert status.publish_host_zello_dashboard(source, output)
        assert json.loads(output.read_text()) == payload and output.stat().st_mode & 0o777 == 0o644
        # Removed or untrusted input takes the published copy away again.
        source.chmod(0o666)
        assert not status.publish_host_zello_dashboard(source, output) and not output.exists()
        source.chmod(0o640)
        assert status.publish_host_zello_dashboard(source, output)
        source.unlink()
        assert not status.publish_host_zello_dashboard(source, output) and not output.exists()


def main() -> None:
    test_failed_service_read_is_not_a_fault()
    test_host_zello_dashboard_publisher()
    test_shared_state_machine()
    test_relay_tx_off_evidence()
    test_long_relay_requires_end_evidence()
    test_missing_delayed_and_rapid_relay_end_events()
    test_astapi_tri_state()
    test_november_8_standard_activity_pipeline()
    test_simultaneous_relay_identity_and_connection_recovery()
    test_standard_payload_and_ambiguity()
    test_stuck_tx_safety_window()
    test_direct_service_discovery()
    test_container_service_batch()
    test_log_follower_safety()
    test_standard_net_log_isolation()
    test_client_snapshot_evidence()
    test_authoritative_client_rosters()
    test_docker_host_roster_transitions()
    test_current_tgif_session_activity_gate()
    test_client_snapshot_restart_baseline()
    test_asrplus_recent_activity_parity()
    test_client_event_retention()
    test_host_dmr_activity_boundary()
    test_host_standard_activity_boundary()
    test_native_managed_dmr_path()
    test_native_managed_multi_dmr_path()
    test_standard_once_writer()
    test_health_sweep_recovers_without_stopping_activity()
    test_rejected_config_keeps_last_good_bridges()
    test_net_helpers()
    test_wiring_contracts()
    # A managed YSF card whose log is the plain MMDVM_Bridge file (Kentucky)
    # takes its talkers from the card's own activityLog fields (#134).
    managed = {
        "dmr": {"id": "dmr", "mode": "dmr", "node": "1001", "activityLogDirectory": "/var/log/mmdvm",
                "activityLogStem": "MMDVM_Bridge_Netoholics_DMR"},
        "ysf_net": {"id": "ysf_net", "mode": "ysf", "node": "1002", "backendMode": "managed",
                    "activityLogDirectory": "/var/log/mmdvm", "activityLogStem": "MMDVM_Bridge"},
        "m17": {"id": "m17", "mode": "m17", "node": "1004", "activityLogDirectory": "/var/log/m17",
                "activityLogStem": "USRP2M17"},
    }
    explicit = {"dmr": {"directory": "/var/log/mmdvm", "stem": "MMDVM_Bridge_Netoholics_DMR"}}
    sources = status.card_activity_sources(explicit, managed)
    assert sources["ysf_net"] == {"directory": "/var/log/mmdvm", "stem": "MMDVM_Bridge"}, sources
    assert sources["dmr"] is explicit["dmr"] and "m17" not in sources
    shared = status.card_activity_sources({}, {**managed, "ysf_two": {**managed["ysf_net"], "id": "ysf_two"}})
    assert ("ysf_net" in shared) != ("ysf_two" in shared), "one log was routed to two cards"
    config = {"node": "674982", "callsign": "KN4EWT", "bridges": [
        {"id": "ysf_net", "mode": "ysf", "cardType": "standard", "node": "1002", "backendMode": "managed"}]}
    with tempfile.TemporaryDirectory(prefix="asr-ysf-card-log-") as raw:
        payload = status.standard_live_payload(
            config, {}, [], 1200, Path(raw),
            external_lines=[
                "ysf_net\tM: 2026-08-21 19:40:00.000 YSF, received network data from KE7WIL     to ALL        at KE7WIL    ",
                "ysf_net\tM: 2026-08-21 19:40:04.100 YSF, received network end of transmission, 4.1 seconds, 0% packet loss, BER: 0.0%"])
    assert payload["bridges"]["ysf_net"]["last_user"] == "KE7WIL", payload["bridges"]["ysf_net"]
    # Probe servers append letters to SRVPROB; the whole family stays out of rosters.
    for probe in ("SRVPROB", "SRVPROBA", "srvprobb"):
        assert status._roster_identity({"callsign": probe}, {}) == "", probe
    assert status._roster_identity({"callsign": "KE7WIL"}, {}) == "KE7WIL"
    print("Standard Bridge stale/activity status self-test: ok")


if __name__ == "__main__":
    main()
