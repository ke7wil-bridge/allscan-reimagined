#!/usr/bin/env python3
"""Self-test for the bridge-path Kick/Ban filter (#708). No root, no network."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


admin = load("asr_kick_admin", "asr_kick_admin.py")
relay = load("asr_bridge_kick_filter", "asr-bridge-kick-filter.py")
setup = load("asr_bridge_kick_filter_setup", "asr-bridge-kick-filter-setup.py")
standalone = load("asr_standalone_admin_contract", "asr-standalone-admin.py")
NONCE = "0123456789abcdef0123456789abcdef"
DIGEST = "ab" * 32


def make_admin(root: Path, bridge: str = "ysf_1002", mode: str = "ysf"):
    return admin.KickAdmin(bridge, mode, runtime_root=root / "run", state_root=root / "state",
                           host_roster_dir=root / "roster", managed_roster=root / "managed.json")


def request(kick, action: str, **payload) -> dict:
    nonce = NONCE[:-len(action)] + "f" * len(action)
    path = kick.runtime / f"request-{nonce}.json"
    path.write_text(json.dumps({"schema": 1, "nonce": nonce, "bridgeId": kick.bridge_id,
                                "mode": kick.mode, "action": action, **payload}))
    kick.handle_requests()
    assert not path.exists()
    result = kick.runtime / f"result-{nonce}.json"
    data = json.loads(result.read_text())
    result.unlink()
    return data


def test_identities() -> None:
    assert admin.normalize(b"KE7WIL    ") == "KE7WIL"
    assert admin.normalize("ke7wil-02") == "KE7WIL-02"
    assert admin.normalize("bad callsign!") == ""
    assert admin.base_identity("KE7WIL-02") == admin.base_identity("KE7WIL/P") == "KE7WIL"
    assert admin.rule_matches("KE7WIL-02", ["KE7WIL"])
    assert admin.rule_matches("W1ABC", ["W1*"]) and not admin.rule_matches("K1ABC", ["W1*"])
    rules = admin.active_rules({"rules": ["N0BAD"], "timedBans": {
        "W1OLD": {"expiresAt": 100}, "W1NEW": {"expiresAt": 300}, "W1RAW": 250}}, now=200)
    assert rules == ["N0BAD", "W1NEW", "W1RAW"], rules


def test_admin_contract(root: Path) -> None:
    kick = make_admin(root)
    # Not connected and never heard: the Kick is refused, like a real session check.
    result = request(kick, "kick", identity="W1ABC")
    assert result["ok"] is False and "no longer connected" in result["error"]
    # On the card's roster: accepted with the attested disconnect-hold contract.
    (root / "roster").mkdir()
    (root / "roster" / "ysf_1002.json").write_text(json.dumps(
        {"clients": [{"callsign": "W1ABC", "connected": True}]}))
    result = request(kick, "kick", identity="w1abc")
    assert result["ok"] and result["verified"] and result["removed"] == 1
    assert result["identity"] == "W1ABC" and result["enforcement"] == "disconnect-hold-v1"
    assert kick.blocked(["W1ABC-7"]) == "kick" and kick.blocked(["N0CALL"]) == ""
    kick.poll(healthy=True)
    manifest = json.loads((kick.runtime / "capabilities.json").read_text())
    assert oct((kick.runtime / "capabilities.json").stat().st_mode & 0o777) == "0o644"
    # The helper's and the API's acceptance rules for a Kick backend.
    assert standalone.kick_terms_valid(manifest)
    assert manifest["kickClient"] is True and manifest["kickRequiresCurrentSession"] is True
    assert manifest["enforcementEvidence"] == "relay-observed-v1"
    assert manifest["adapter"] == "asr-bridge-path-filter" and standalone.ADAPTER_RE.fullmatch(manifest["adapter"])
    assert 30 <= manifest["kickHoldSeconds"] <= 3600
    assert "W1ABC" in manifest["appliedKicks"]
    # No ban policy yet: Ban is not claimed as enforced.
    assert manifest["banClient"] is False and standalone.supports_policy_reconcile(manifest)
    # The hold ends.
    assert kick.blocked(["W1ABC"], now=time.time() + kick.hold + 1) == ""
    # Global Ban reconcile: applied, persisted, enforced, and survives a restart.
    result = request(kick, "reconcile", policy={"rules": ["N0BAD", "K9*"], "timedBans": {}, "digest": DIGEST})
    assert result["ok"] and result["appliedPolicyDigest"] == DIGEST
    assert kick.blocked(["N0BAD"]) == "ban" and kick.blocked(["K9XYZ"]) == "ban"
    kick.poll(healthy=True, now=time.time() + 2)
    manifest = json.loads((kick.runtime / "capabilities.json").read_text())
    assert manifest["banClient"] is True and manifest["appliedPolicyDigest"] == DIGEST
    restarted = make_admin(root)
    assert restarted.digest == DIGEST and restarted.blocked(["N0BAD"]) == "ban"
    bad = request(restarted, "reconcile", policy={"rules": [], "digest": "nope"})
    assert bad["ok"] is False
    # Unhealthy relay: nothing is offered.
    unhealthy = restarted.manifest(False)
    assert unhealthy["kickClient"] is False and unhealthy["banClient"] is False
    # A request for another bridge is discarded unanswered, never acted on.
    stray = restarted.runtime / f"request-{NONCE}.json"
    stray.write_text(json.dumps({"schema": 1, "nonce": NONCE, "bridgeId": "p25_1003", "mode": "ysf",
                                 "action": "kick", "identity": "W1ABC"}))
    restarted.handle_requests()
    assert not stray.exists() and not (restarted.runtime / f"result-{NONCE}.json").exists()


def ysf(gateway: str, radio: str) -> bytes:
    return b"YSFD" + gateway.ljust(10).encode() + radio.ljust(10).encode() + b"ALL".ljust(10) + bytes(121)


def test_ysf(root: Path) -> None:
    kick = make_admin(root / "ysf")
    streams = relay.StreamFilter("ysf", kick)
    now = time.time()
    assert streams.frames(ysf("KE7WIL", "KE7WIL"), now)  # heard now, so kickable
    assert kick.kick("KE7WIL")["removed"] == 1
    assert streams.frames(ysf("KE7WIL-1", "KE7WIL"), now) == []
    assert streams.frames(ysf("HOTSPOT", "KE7WIL"), now) == []  # the radio field decides
    assert streams.frames(ysf("KE7WIL", "N0CALL"), now)  # a gateway field never refuses a talker
    assert streams.frames(ysf("N0CALL", "N0CALL"), now)
    assert streams.frames(b"YSFP" + b"KE7WIL".ljust(10), now)  # polls always pass
    assert streams.frames(ysf("KE7WIL", "KE7WIL"), now + kick.hold + 1)


class Lookup:
    def __init__(self, table: dict[int, str]) -> None:
        self.table = table

    def identities(self, radio_id: int) -> list[str]:
        return [str(radio_id)] + ([self.table[radio_id]] if radio_id in self.table else [])


def p25(kind: int, source: int = 0) -> bytes:
    return bytes([kind]) + source.to_bytes(3, "big") + bytes(10)


def test_p25(root: Path) -> None:
    kick = make_admin(root / "p25", "p25_1003", "p25")
    streams = relay.StreamFilter("p25", kick, Lookup({3106245: "KE7WIL", 1234567: "N0CALL"}))
    now = time.time()
    # A refused talker: frames before the source record are held, then dropped.
    kick.heard["KE7WIL"] = now
    kick.kick("KE7WIL")
    out = [frame for kind in (0x62, 0x63, 0x64, 0x65) for frame in streams.frames(p25(kind), now)]
    assert out == []
    assert streams.frames(p25(0x66, 3106245), now) == []
    assert streams.frames(p25(0x6B), now) == [] and streams.frames(p25(0x80), now) == []
    # An allowed talker: held frames are delivered in order with the source record.
    held = [streams.frames(p25(kind), now + 1) for kind in (0x62, 0x63, 0x64, 0x65)]
    assert held == [[], [], [], []]
    released = streams.frames(p25(0x66, 1234567), now + 1)
    assert [frame[0] for frame in released] == [0x62, 0x63, 0x64, 0x65, 0x66]
    assert streams.frames(p25(0x6B), now + 1) == [p25(0x6B)]
    # Banned mid-transmission: the rest of the stream stops.
    kick.apply_policy({"rules": ["N0CALL"], "timedBans": {}, "digest": DIGEST})
    assert streams.frames(p25(0x6C), now + 1.1) == []
    assert streams.frames(p25(0x80), now + 1.2) == []
    # An unknown radio ID passes, and an idle gap ends a stream with no terminator.
    assert streams.frames(p25(0x66, 7654321), now + 3)
    assert streams.frames(p25(0x62), now + 5) == []  # new stream, held until its source
    assert len(streams.frames(p25(0x66, 7654321), now + 5)) == 2


def icom(data: bytes) -> bytes:
    return b"ICOM" + bytes(36) + data.ljust(33, b"\0") + bytes(29)


def test_nxdn(root: Path) -> None:
    kick = make_admin(root / "nxdn", "nxdn_1004", "nxdn")
    streams = relay.StreamFilter("nxdn", kick, Lookup({1201: "KE7WIL"}))
    now = time.time()
    header = icom(bytes([0x81, 0, 0, 0, 0, 0x01, 0, 0, 0x04, 0xB1, 0, 1]))
    body = icom(bytes([0x90, 0, 0x01]))
    trailer = icom(bytes([0x81, 0, 0, 0, 0, 0x08]))
    assert len(icom(b"")) == 102
    assert streams.frames(header, now) == [header]
    assert streams.frames(body, now) == [body] and streams.frames(trailer, now) == [trailer]
    kick.kick("KE7WIL")
    assert streams.frames(header, now) == []
    assert streams.frames(body, now) == [] and streams.frames(trailer, now) == []
    other = icom(bytes([0x81, 0, 0, 0, 0, 0x01, 0, 0, 0x00, 0x05, 0, 1]))
    assert streams.frames(other, now) == [other]
    assert streams.frames(b"not icom", now) == [b"not icom"]


def dsrp_header(stream: int, my: str) -> bytes:
    return (b"DSRP" + bytes([0x20]) + stream.to_bytes(2, "big") + b"\0" + bytes(3)
            + b"XLX641 G" + b"KE7WIL B" + b"CQCQCQ  " + my.ljust(8).encode() + b"ID51" + bytes(2))


def dsrp_voice(stream: int, sequence: int) -> bytes:
    return b"DSRP" + bytes([0x21]) + stream.to_bytes(2, "big") + bytes([sequence, 0]) + bytes(12)


def test_dstar(root: Path) -> None:
    kick = make_admin(root / "dstar", "dstar", "dstar")
    streams = relay.StreamFilter("dstar", kick)
    now = time.time()
    assert len(dsrp_header(1, "W1ABC")) == 49 and admin.normalize(dsrp_header(1, "W1ABC  B")[35:43]) == "W1ABC"
    assert streams.frames(dsrp_header(1, "W1ABC  B"), now)  # heard: on the card's recent list
    assert streams.frames(dsrp_voice(1, 0x40), now)
    # A station heard 20 minutes ago is still on D-Star's 30-minute list, so kickable.
    assert kick.kick("W1ABC", now=now + 1200)["removed"] == 1
    later = now + 1201
    assert streams.frames(dsrp_header(2, "W1ABC"), later) == []
    assert streams.frames(dsrp_voice(2, 0), later) == [] and streams.frames(dsrp_voice(2, 0x41), later) == []
    assert streams.frames(dsrp_header(3, "N0CALL"), later) and streams.frames(dsrp_voice(3, 0), later)
    # Kicked mid-transmission: the rest of that stream stops.
    kick.heard["N0CALL"] = later
    kick.kick("N0CALL", now=later)
    assert streams.frames(dsrp_voice(3, 1), later) == []
    assert streams.frames(b"DSRP\x0apoll", later)  # polls and text always pass
    try:
        kick.kick("K9NEVER", now=later)
    except ValueError:
        pass
    else:
        raise AssertionError("a station never heard was kickable")


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket(socket.AF_INET, socket.SOCK_DGRAM) for _ in range(count)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    ports = [sock.getsockname()[1] for sock in sockets]
    for sock in sockets:
        sock.close()
    return ports


def test_relay_process(root: Path) -> None:
    """The real relay between a fake gateway and a fake MMDVM_Bridge."""
    gateway_port, mmdvm_port, gateway_local, mmdvm_local = free_ports(4)
    gateway = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    gateway.bind(("127.0.0.1", gateway_local))
    mmdvm = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    mmdvm.bind(("127.0.0.1", mmdvm_local))
    for sock in (gateway, mmdvm):
        sock.settimeout(3)
    env = {**os.environ, "ASR_KICK_RUNTIME_ROOT": str(root / "relay-run"),
           "ASR_KICK_STATE_ROOT": str(root / "relay-state"),
           "ASR_KICK_HOST_ROSTER_DIR": str(root / "none"), "ASR_KICK_MANAGED_ROSTER": str(root / "none.json")}
    process = subprocess.Popen([sys.executable, str(HERE / "asr-bridge-kick-filter.py"), "--bridge", "ysf_1002",
                                "--mode", "ysf", "--gateway-port", str(gateway_port), "--mmdvm-port", str(mmdvm_port),
                                "--gateway-local", str(gateway_local), "--mmdvm-local", str(mmdvm_local)],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        manifest = root / "relay-run" / "ysf_1002" / "capabilities.json"
        deadline = time.time() + 10
        while not manifest.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert manifest.exists(), "relay published no capability manifest"
        # Both directions arrive from the address each program is configured to expect.
        gateway.sendto(ysf("KE7WIL", "KE7WIL"), ("127.0.0.1", gateway_port))
        packet, source = mmdvm.recvfrom(4096)
        assert packet == ysf("KE7WIL", "KE7WIL") and source == ("127.0.0.1", mmdvm_port)
        mmdvm.sendto(b"YSFPpoll", ("127.0.0.1", mmdvm_port))
        packet, source = gateway.recvfrom(4096)
        assert packet == b"YSFPpoll" and source == ("127.0.0.1", gateway_port)
        # Kick through the same request files the standalone helper writes.
        runtime = root / "relay-run" / "ysf_1002"
        (runtime / f"request-{NONCE}.json").write_text(json.dumps({
            "schema": 1, "nonce": NONCE, "bridgeId": "ysf_1002", "mode": "ysf",
            "action": "kick", "identity": "KE7WIL"}))
        result_path = runtime / f"result-{NONCE}.json"
        deadline = time.time() + 5
        while not result_path.exists() and time.time() < deadline:
            time.sleep(0.05)
        result = json.loads(result_path.read_text())
        assert result["ok"] and result["removed"] == 1, result
        gateway.sendto(ysf("KE7WIL", "KE7WIL"), ("127.0.0.1", gateway_port))
        gateway.sendto(ysf("N0CALL", "N0CALL"), ("127.0.0.1", gateway_port))
        packet, _ = mmdvm.recvfrom(4096)
        assert packet == ysf("N0CALL", "N0CALL"), "kicked station's frame reached MMDVM_Bridge"
    finally:
        process.kill()
        process.wait()
        gateway.close()
        mmdvm.close()


GATEWAY_INI = """[General]
Callsign=N0CALL
RptAddress=127.0.0.1
RptPort=39103
LocalAddress=127.0.0.1
LocalPort=39102
# RptPort=1
[Network]
Port=42001
"""
MMDVM_INI = """[General]
Callsign=N0CALL
[System Fusion Network]
Enable=1
LocalAddress=0
LocalPort=39103
GatewayAddress=127.0.0.1
GatewayPort=39102
"""


class FakeBackend:
    @staticmethod
    def systemd_exec(command):
        return " ".join(command)

    @staticmethod
    def load_profile():
        return None


def test_m17_restarted_once(root: Path) -> None:
    """A Docker install restarts an M17 connector once so its Kick filter starts (#708)."""
    install = load("asr_container_host_install_m17", "asr-container-host-install.py")
    install.STANDALONE_ADMIN_RUN = root / "admin-run"
    (install.STANDALONE_ADMIN_RUN / "m17_done").mkdir(parents=True)
    (install.STANDALONE_ADMIN_RUN / "m17_done" / "capabilities.json").write_text("{}")
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        out = ("allscan-reimagined-m17-bridge@m17_1005.service loaded active running M17\n"
               "allscan-reimagined-m17-bridge@m17_done.service loaded active running M17\n"
               "allscan-reimagined-m17-bridge@Bad!.service loaded active running M17\n")
        return subprocess.CompletedProcess(args, 0, out if "list-units" in args else "", "")

    real = install.subprocess.run
    install.subprocess.run = run
    try:
        assert install.restart_m17_without_kick_admin() == ["m17_1005"]
    finally:
        install.subprocess.run = real
    assert ["systemctl", "try-restart", "allscan-reimagined-m17-bridge@m17_1005.service"] in calls
    assert not any("m17_done" in " ".join(call) for call in calls if "try-restart" in call)


def test_reflector_relay(root: Path) -> None:
    """Kick truly disconnects at a local reflector; ASR's own bridge is never touched."""
    reflector = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    reflector.bind(("127.0.0.1", 0))
    reflector.settimeout(0.5)
    public = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    public.bind(("127.0.0.1", 0))
    relay_core = relay.ReflectorRelay("ysf", public, reflector.getsockname())
    kick = relay.RelayAdmin("ysf_1002", "ysf", relay_core, runtime_root=root / "relay-run",
                            state_root=root / "relay-state", host_roster_dir=root / "none",
                            managed_roster=root / "none.json")

    def heard() -> bytes:
        return reflector.recvfrom(2048)[0]

    radio, bridge, other = ("203.0.113.5", 40000), ("127.0.0.1", 39104), ("198.51.100.7", 41000)
    poll = b"YSFP" + b"KE7WIL    "
    now = time.monotonic()
    saved, relay.RELAY_MAX_SESSIONS = relay.RELAY_MAX_SESSIONS, 0
    relay_core.from_client(poll, ("203.0.113.99", 40001), now)
    relay.RELAY_MAX_SESSIONS = saved
    assert not relay_core.sessions, "session cap not enforced"
    relay_core.from_client(poll, radio, now)
    assert heard() == poll
    relay_core.from_client(poll, bridge, now)  # the bridge uses the same callsign
    assert heard() == poll
    relay_core.from_client(b"YSFP" + b"N0CALL    ", other, now)
    assert heard().startswith(b"YSFPN0CALL")
    kick.publish_clients(time.time(), now)
    listed = json.loads((kick.runtime / "sessions.json").read_text())
    assert [row["callsign"] for row in listed["clients"]] == ["KE7WIL", "N0CALL"], listed
    result = request(kick, "kick", identity="KE7WIL")
    assert result["ok"] and result["removed"] == 1 and result["enforcement"] == "disconnect-hold-v1"
    assert heard() == b"YSFU" + b"KE7WIL    ", "the reflector was not told the station left"
    assert radio not in relay_core.sessions and bridge in relay_core.sessions, "Kick touched ASR's own bridge"
    relay_core.from_client(poll, radio, now + 2)  # the radio re-polls during the hold
    try:
        reflector.recvfrom(2048)
    except socket.timeout:
        pass
    else:
        raise AssertionError("a kicked station reconnected during the hold")
    # Kicking a station that is only ASR's own bridge is refused.
    assert request(kick, "kick", identity="KE7WIL")["ok"] is False
    # Ban drops a connected station and refuses it at connect; never the bridge.
    result = request(kick, "reconcile", policy={"rules": ["N0CALL", "KE7*"], "timedBans": {}, "digest": DIGEST})
    assert result["ok"] and other not in relay_core.sessions and bridge in relay_core.sessions
    relay_core.from_client(b"YSFP" + b"N0CALL    ", other, now + 3)
    assert other not in relay_core.sessions
    kick.poll(healthy=True)
    manifest = json.loads((kick.runtime / "capabilities.json").read_text())
    assert manifest["adapter"] == "asr-reflector-relay" and manifest["listClients"] is True
    assert standalone.kick_terms_valid(manifest) and standalone.ADAPTER_RE.fullmatch(manifest["adapter"])
    assert manifest["banClient"] is True and manifest["appliedPolicyDigest"] == DIGEST
    # An unlink from the radio ends its session at once (instant leave).
    relay_core.from_client(b"YSFP" + b"W1NEW     ", ("192.0.2.9", 5000), now)
    relay_core.from_client(b"YSFU" + b"W1NEW     ", ("192.0.2.9", 5000), now)
    assert ("192.0.2.9", 5000) not in relay_core.sessions
    # M17, P25 and NXDN logins are recognized with the reflector's unlink.
    assert relay.relay_packet("p25", bytes([0xF0]) + b"N6JET     ")[:2] == ("connect", "N6JET")
    assert relay.relay_packet("nxdn", b"NXDNP" + b"N6JET     " + b"\x00\x01")[2].startswith(b"NXDNU")
    call = 0
    for char in reversed("KE7WIL-02"):
        call = call * 40 + relay.M17_ALPHABET.index(char)
    assert relay.relay_packet("m17", b"CONN" + call.to_bytes(6, "big") + b"A")[:2] == ("connect", "KE7WIL-02")
    public.close()
    reflector.close()


def test_real_backend_loads() -> None:
    """The real provisioning backend imports through setup's loader (641890 failed here)."""
    os.environ.pop("ASR_CONTAINER_PROVISIONING_PROFILE", None)
    backend = setup.load("asr_kick_backend_check", "asr-provisioning-backend.py")
    assert backend.load_profile() is None
    assert backend.systemd_exec(["/bin/true"]).endswith("/bin/true")


def test_setup(root: Path) -> None:
    host_root = root / "host"
    calls = []

    def systemctl(*args):
        calls.append(args)
        return 0

    host = setup.Host(host_root, systemctl=systemctl, used_ports=set(), backend=FakeBackend())
    units = host_root / "etc/systemd/system"
    units.mkdir(parents=True)
    for unit, ini, text in (("ysfgateway-ysf_1002.service", "/opt/YSFGateway_ysf_1002/YSFGateway.ini", GATEWAY_INI),
                            ("mmdvm-bridge-ysf_1002.service", "/opt/MMDVM_Bridge_ysf_1002/MMDVM_Bridge.ini", MMDVM_INI)):
        (units / unit).write_text(f"[Service]\nExecStart=/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py "
                                  f"--container allstarlink3 -- /opt/x/bin {ini}\n")
        host.path(ini).parent.mkdir(parents=True)
        host.path(ini).write_text(text)
    # A Net card's gateway is never put behind the filter.
    (units / "ysfgateway-ysf_net.service").write_text("[Service]\nExecStart=/opt/x/bin /opt/YSFGateway_ysf_1002/YSFGateway.ini\n")
    config = host_root / "etc/allscan-reimagined/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"bridges": [{"id": "ysf_1002", "mode": "ysf"}, {"id": "dstar", "mode": "dstar"},
                                              {"id": "p25_1003", "mode": "p25"},
                                              {"id": "ysf_net", "mode": "ysf", "cardType": "ysf_net"}]}))
    summary = setup.enable_all(host)
    assert [item["bridgeId"] for item in summary["bridges"]] == ["ysf_1002"], summary
    result = summary["bridges"][0]
    assert result["changed"] and result["restarted"]
    ports = result["ports"]
    gateway_text = host.path("/opt/YSFGateway_ysf_1002/YSFGateway.ini").read_text()
    mmdvm_text = host.path("/opt/MMDVM_Bridge_ysf_1002/MMDVM_Bridge.ini").read_text()
    assert setup.ini_get(gateway_text, "General", "RptPort") == str(ports["gatewayPort"])
    assert "# RptPort=1" in gateway_text and "LocalPort=39102" in gateway_text
    assert setup.ini_get(mmdvm_text, "System Fusion Network", "GatewayPort") == str(ports["mmdvmPort"])
    assert (ports["gatewayLocal"], ports["mmdvmLocal"]) == (39102, 39103)
    unit = (units / "asr-kick-filter-ysf_1002.service").read_text()
    assert f"--gateway-port {ports['gatewayPort']}" in unit and "--mmdvm-local 39103" in unit
    assert "RuntimeDirectory=asr-standalone-admin/ysf_1002" in unit and "PartOf=ysfgateway-ysf_1002.service" in unit
    assert "Wants=asr-kick-filter-ysf_1002.service" in (units / "ysfgateway-ysf_1002.service.d/asr-kick-filter.conf").read_text()
    assert ("restart", "ysfgateway-ysf_1002.service") in calls and ("restart", "mmdvm-bridge-ysf_1002.service") in calls
    assert list(host.path("/opt/YSFGateway_ysf_1002").glob("YSFGateway.ini.before-kick-filter-*"))
    # Idempotent: a second run changes and restarts nothing.
    calls.clear()
    again = setup.enable(host, "ysf_1002", "ysf")
    assert again["changed"] is False and not any(call[0] == "restart" for call in calls)
    # A port another bridge names, even an idle one, is never chosen.
    assert {39102, 39103, 42001}.issubset(setup.configured_ports(host))
    assert ports["gatewayPort"] in setup.configured_ports(host)  # its own record counts too
    # A port already in use is never chosen.
    busy = setup.Host(host_root, systemctl=systemctl, used_ports=set(range(23000, 52000)), backend=FakeBackend())
    try:
        setup.choose_ports(busy, "x_1", set())
    except setup.SetupError:
        pass
    else:
        raise AssertionError("busy ports were chosen")
    # Disable restores the direct link exactly.
    setup.disable(host, "ysf_1002")
    assert host.path("/opt/YSFGateway_ysf_1002/YSFGateway.ini").read_text() == GATEWAY_INI
    assert host.path("/opt/MMDVM_Bridge_ysf_1002/MMDVM_Bridge.ini").read_text() == MMDVM_INI
    assert not (units / "asr-kick-filter-ysf_1002.service").exists()
    # D-Star: DStarGateway keeps its link in [Repeater_1] port and [Gateway] hbPort.
    (units / "dstargateway-dstar.service").write_text(
        "[Service]\nExecStart=/opt/DStarGateway_dstar/dstargateway /opt/DStarGateway_dstar/dstargateway.cfg\n")
    (units / "mmdvm-bridge-dstar.service").write_text(
        "[Service]\nExecStart=/opt/MMDVM_Bridge_dstar/MMDVM_Bridge /opt/MMDVM_Bridge_dstar/MMDVM_Bridge.ini\n")
    dstar_cfg = "[Gateway]\naddress=0.0.0.0\nhbAddress=127.0.0.1\nhbPort=51422\n[Repeater_1]\naddress=127.0.0.1\nport=51423\n[Remote]\nport=51425\n"
    host.path("/opt/DStarGateway_dstar").mkdir(parents=True)
    host.path("/opt/DStarGateway_dstar/dstargateway.cfg").write_text(dstar_cfg)
    host.path("/opt/MMDVM_Bridge_dstar").mkdir(parents=True)
    host.path("/opt/MMDVM_Bridge_dstar/MMDVM_Bridge.ini").write_text(
        "[D-Star Network]\nEnable=1\nGatewayAddress=127.0.0.1\nGatewayPort=51422\nLocalPort=51423\n")
    dstar = setup.enable(host, "dstar", "dstar")
    cfg = host.path("/opt/DStarGateway_dstar/dstargateway.cfg").read_text()
    assert setup.ini_get(cfg, "Repeater_1", "port") == str(dstar["ports"]["gatewayPort"])
    assert setup.ini_get(cfg, "Remote", "port") == "51425" and "hbPort=51422" in cfg
    assert (dstar["ports"]["gatewayLocal"], dstar["ports"]["mmdvmLocal"]) == (51422, 51423)
    assert "--mode dstar" in (units / "asr-kick-filter-dstar.service").read_text()
    setup.disable(host, "dstar")
    assert host.path("/opt/DStarGateway_dstar/dstargateway.cfg").read_text() == dstar_cfg
    # A configured reflector relay is installed by both enable-all (reapply)
    # and the single-bridge path used by the setup wizard. It is reversible.
    relay_config = {"id": "ysf_relay", "mode": "ysf",
                    "reflectorRelay": {"publicPort": 42000, "reflectorPort": 42001}}
    config.write_text(json.dumps({"bridges": [relay_config]}))
    host._used_ports = {42001}
    relay_summary = setup.enable_all(host)
    assert relay_summary["ok"] and relay_summary["bridges"][0]["changed"], relay_summary
    relay_path = units / "asr-reflector-relay-ysf_relay.service"
    relay_text = relay_path.read_text()
    assert "--relay --public-port 42000 --reflector-port 42001" in relay_text
    assert "RuntimeDirectory=asr-standalone-admin/ysf_relay" in relay_text
    assert "CapabilityBoundingSet=CAP_NET_BIND_SERVICE" in relay_text
    setup.disable_relay(host, "ysf_relay")
    assert not relay_path.exists()
    selected = setup.bridges(host)[0]
    setup.enable_configured(host, selected)
    assert relay_path.is_file(), "setup wizard path did not install the configured relay"
    setup.disable_relay(host, "ysf_relay")
    # A link that is not the plain direct one is left alone.
    host.path("/opt/YSFGateway_ysf_1002/YSFGateway.ini").write_text(GATEWAY_INI.replace("RptPort=39103", "RptPort=40000"))
    try:
        setup.enable(host, "ysf_1002", "ysf")
    except setup.SetupError as exc:
        assert "not linked directly" in str(exc)
    else:
        raise AssertionError("an unknown link layout was rewritten")


def function_source(text: str, name: str) -> str:
    start = text.index(f"function {name}(")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


def test_api_hides_kicked(root: Path) -> None:
    """The card drops a kicked station during the hold, like DMR (PHP, behavioral)."""
    api = (HERE.parent / "server" / "asr-api.php").read_text()
    assert api == (HERE.parent / "asr-api.php").read_text(), "asr-api.php copies differ"
    assert "$kicked = asr_bridge_path_kicked($configuredBridge);" in api
    script = root / "kicked.php"
    script.write_text("<?php\n"
        "function asr_bridge_mode(array $b): string { return $b['mode']; }\n"
        "function asr_runtime_admin_manifest(string $id, string $mode): array {\n"
        "  return ['adapter' => 'asr-bridge-path-filter', 'appliedKicks' => ['KE7WIL' => time() + 60, 'W1OLD' => time() - 1]]; }\n"
        + function_source(api, "asr_bridge_path_kicked") + function_source(api, "asr_client_base_identity")
        + "$k = asr_bridge_path_kicked(['id' => 'ysf_1002', 'mode' => 'ysf']);\n"
        "$rows = [['callsign' => 'KE7WIL-7'], ['callsign' => 'N0CALL'], ['callsign' => 'W1OLD'], ['callsign' => 'KE7WIL D']];\n"
        "$kept = array_values(array_filter($rows, fn($r) => !isset($k[asr_client_base_identity($r['callsign'])])));\n"
        "echo json_encode([array_keys($k), array_column($kept, 'callsign'),\n"
        "  asr_bridge_path_kicked(['id' => 'zello', 'mode' => 'zello'])]);\n")
    try:
        output = subprocess.run(["php", str(script)], capture_output=True, text=True, check=True, timeout=30).stdout
    except FileNotFoundError:
        print("API kicked-row hiding: NOT RUN (php is not installed)")
        return
    assert json.loads(output) == [["KE7WIL"], ["N0CALL", "W1OLD"], []], output


def test_relay_selfcheck() -> None:
    """A relay whose port was taken by a newer socket must notice and exit."""
    def bound(port: int = 0) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
        return sock
    owner = bound()
    port = owner.getsockname()[1]
    check = relay.SelfCheck(port, interval=0.0, grace=0.0)
    # Healthy: the relay's own socket receives the probe.
    assert check.due(0.0) is False
    owner.settimeout(1)
    assert check.seen(owner.recvfrom(4096)[0]), "probe did not reach the relay socket"
    assert not check.seen(b"YSFD-ordinary-packet") and check.misses == 0
    # Shadowed: a newer socket on the same port (Docker's proxy) gets the probe.
    thief = bound(port)
    shadowed = relay.SelfCheck(port, interval=0.0, grace=0.0)
    owner.setblocking(False)
    results = []
    for i in range(1, 8):
        results.append(shadowed.due(float(i)))
        try:
            shadowed.seen(owner.recvfrom(4096)[0])
        except BlockingIOError:
            pass
    assert shadowed.misses >= 2 and True in results, "a shadowed relay port went unnoticed"
    thief.close()
    owner.close()
    print("relay notices a port taken by another socket: PASS")


def test_netns_lost() -> None:
    """A relay left in a dead container namespace (only loopback) must notice."""
    real = relay.socket.if_nameindex
    try:
        relay.socket.if_nameindex = lambda: [(1, "lo")]
        assert relay.netns_lost() is True
        relay.socket.if_nameindex = lambda: [(1, "lo"), (7, "eth0")]
        assert relay.netns_lost() is False
    finally:
        relay.socket.if_nameindex = real
    print("relay notices a vanished container network: PASS")


def main() -> int:
    test_identities()
    with tempfile.TemporaryDirectory(prefix="asr-kick-filter-") as directory:
        root = Path(directory)
        test_admin_contract(root / "admin")
        test_ysf(root)
        test_p25(root)
        test_nxdn(root)
        test_dstar(root)
        test_relay_process(root)
        test_reflector_relay(root)
        test_relay_selfcheck()
        test_netns_lost()
        test_real_backend_loads()
        test_m17_restarted_once(root)
        test_setup(root)
        test_api_hides_kicked(root)
    print("ASR bridge-path Kick/Ban filter self-test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
