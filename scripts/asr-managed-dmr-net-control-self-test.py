#!/usr/bin/env python3
"""Focused regression tests for managed DMR target and AllStar link control."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import urllib.error
import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "asr_managed_dmr_net_control_test", HERE / "asr-managed-dmr-net-control.py"
)
if not spec or not spec.loader:
    raise SystemExit("managed DMR control module unavailable")
control = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = control
spec.loader.exec_module(control)


class FakeRunner:
    def __init__(self, *, linked: bool = False, fail_link: bool = False,
                 channel: str = "usrp/127.0.0.1:52000:52001",
                 runtime_active: bool = True) -> None:
        self.linked = linked
        self.runtime_active = runtime_active
        self.fail_link = fail_link
        self.channel = channel
        self.commands: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(argv)
        command = argv[-1]
        if command == "rpt lstats 641890":
            row = ("1999      127.0.0.1           0           OUT        "
                   "00:00:01:000        ESTABLISHED\n") if self.linked else ""
            return subprocess.CompletedProcess(
                argv, 0,
                "NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n"
                "----      ----                ----------  ---------  ------------        -------------\n"
                + row, "",
            )
        if command == "rpt show channels 1999":
            return subprocess.CompletedProcess(
                argv, 0, f"RPT channels for node 1999\nrxchannel : {self.channel}\n", ""
            )
        if command == "rpt cmd 1999 ilink 3 641890":
            if self.fail_link:
                return subprocess.CompletedProcess(argv, 1, "", "link failed")
            self.linked = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if " ilink 11 1999" in command:
            self.linked = False
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == control.SYSTEMCTL and argv[1:3] == ["is-active", "--quiet"]:
            return subprocess.CompletedProcess(argv, 0 if self.runtime_active else 3, "", "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected command")


def rejected(function, *args) -> None:
    try:
        function(*args)
    except control.ControlError:
        return
    raise AssertionError("invalid managed DMR operation was accepted")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="asr-managed-dmr-") as temporary:
        root = Path(temporary) / "bridges"
        target = root / "dmr_tgif_net" / "tgif-run" / "net-target"
        target.parent.mkdir(parents=True)
        config_path = Path(temporary) / "config.json"
        config = {
            "node": "641890", "netBridgeMode": "dmr",
            "bridges": [{
                "id": "dmr_tgif_net", "mode": "dmr", "node": "1999",
                "cardType": "dmr_net", "backendMode": "managed",
                "managedNetControl": True,
                "managedTargetFile": "/opt/allscan-reimagined-bridges/dmr_tgif_net/tgif-run/net-target",
                "dmrId": "3224939", "dmrNetworkId": "322493904",
                "setupPorts": {"analog_rx": 32000, "usrp_rx": 52000, "usrp_tx": 52001},
            }],
        }
        config_path.write_text(json.dumps(config))
        assert not control.CONTAINERIZED
        assert control.ASTERISK == Path("/usr/sbin/asterisk")
        connecting = (
            "NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n"
            "----      ----                ----------  ---------  ------------        -------------\n"
            "1999      127.0.0.1           0           OUT        00:00:01:000        CONNECTING\n"
        )
        assert ("1999", "OUT") not in control.parse_lstats(connecting)
        assert control.runtime_units("dmr_tgif_net") == (
            "asr-dmr-vocoder-dmr_tgif_net.service", "asr-dmr-mmdvm-dmr_tgif_net.service",
            "asr-dmr-analog-dmr_tgif_net.service", "asr-dmr-admin-dmr_tgif_net.service")
        loaded, bridge = control.bridge_config("dmr_tgif_net", config_path)
        assert control.target_path(bridge, root) == target
        original_root = control.ROOT
        original_runtime_dir = control.RUNTIME_DIR
        original_set = control.set_static_membership
        original_remove = control.remove_static_membership
        original_open = control.STATIC_OPENER.open
        original_dynamic = control.signal_dynamic_disconnect
        original_backend = control.provisioning_backend
        original_run = control.subprocess.run
        control.ROOT = root
        control.RUNTIME_DIR = Path(temporary) / "run"
        memberships: set[int] = set()
        control.set_static_membership = lambda bridge, token, tg: memberships.add(tg)
        control.remove_static_membership = lambda bridge, token, tg: memberships.discard(tg)
        try:
            dynamic_calls = []
            assert len(control.usrp_packet(1, True)) == 352
            assert len(control.usrp_packet(2, False)) == 32
            assert control.usrp_packet(1, True)[:4] == b"USRP"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tune_receiver:
                tune_receiver.bind(("127.0.0.1", 0))
                tune_receiver.settimeout(1)
                control.send_tune(tune_receiver.getsockname()[1], 4000)
                tune_packet, tune_sender = tune_receiver.recvfrom(128)
                assert tune_sender[0] == "127.0.0.1"
                assert tune_packet == bytes((0x05, len(b"txTg=4000"))) + b"txTg=4000"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as media_receiver:
                media_receiver.bind(("127.0.0.1", 0))
                media_receiver.settimeout(1)
                original_sleep = control.time.sleep
                try:
                    control.time.sleep = lambda _seconds: None
                    control.send_disconnect_burst(media_receiver.getsockname()[1])
                finally:
                    control.time.sleep = original_sleep
                packets = [media_receiver.recvfrom(512)[0] for _ in range(131)]
                assert all(len(packet) == 352 for packet in packets[:130])
                assert len(packets[-1]) == 32
                assert all(packet[:4] == b"USRP" for packet in packets)
            commands = []
            class Backend:
                @staticmethod
                def network_prefix():
                    return ["/namespace-wrapper", "--"]
            control.provisioning_backend = lambda _name: Backend
            control.subprocess.run = lambda command, **_kwargs: (
                commands.append(command)
                or subprocess.CompletedProcess(command, 0, "", "")
            )
            old_containerized = control.CONTAINERIZED
            try:
                control.CONTAINERIZED = True
                control.emit_dynamic_disconnect(32000, 52000, 67498)
            finally:
                control.CONTAINERIZED = old_containerized
                control.provisioning_backend = original_backend
                control.subprocess.run = original_run
            assert commands == [[
                "/namespace-wrapper", "--", sys.executable,
                str(Path(control.__file__).resolve()), "--emit-dynamic-disconnect",
                "32000", "52000", "67498",
            ]]
            analog = root / "dmr_tgif_net" / "analog" / "Analog_Bridge.ini"
            analog.parent.mkdir(parents=True)
            analog.write_text("[AMBE_AUDIO]\nrxPort=32000\ntxTg=67498\n", encoding="utf-8")
            receipt = control.dynamic_disconnect_path(bridge)
            receipt.parent.mkdir(parents=True)
            tunes = []
            original_tune = control.send_tune
            original_emit = control.emit_dynamic_disconnect
            def fake_emit(control_port, usrp_port, restore_tg):
                tunes.append((control_port, 4000))
                receipt.write_text(json.dumps({
                    "schema": 1, "device": 322493904, "subscriber": 3224939,
                    "slot": 2, "talkgroup": 4000,
                    "transmittedEpoch": int(control.time.time()),
                }) + "\n", encoding="utf-8")
                receipt.chmod(0o640)
                tunes.append((control_port, restore_tg))
            control.emit_dynamic_disconnect = fake_emit
            try:
                control.signal_dynamic_disconnect(bridge, target)
            finally:
                control.send_tune = original_tune
                control.emit_dynamic_disconnect = original_emit
            assert target.read_text().strip() == "4000"
            assert tunes == [(32000, 4000), (32000, 67498)]
            # Say so when there is no TGIF session to disconnect, and keep the
            # original message when the session is alive but did not confirm.
            health = receipt.with_name("tgif-health")
            original_monotonic = control.time.monotonic
            control.emit_dynamic_disconnect = lambda *_args: None
            try:
                for connected, message in ((False, "not connected to TGIF"),
                                           (True, "transmission was not confirmed")):
                    if connected:
                        health.touch()
                    ticks = iter(range(0, 1000, 3))
                    control.time.monotonic = lambda: next(ticks)
                    try:
                        control.signal_dynamic_disconnect(bridge, target)
                    except control.ControlError as error:
                        assert message in str(error), error
                    else:
                        raise AssertionError("unconfirmed disconnect was accepted")
            finally:
                control.time.monotonic = original_monotonic
                control.emit_dynamic_disconnect = original_emit
            target.unlink()
            control.signal_dynamic_disconnect = lambda bridge, path: dynamic_calls.append(
                (bridge["id"], path)
            )
            runner = FakeRunner()
            control.write_target(target, 67498)
            status = control.status_payload(loaded, bridge, target, runner)
            assert status["digitalLinked"] is False
            assert status["staticControlConfigured"] is False
            assert status["allstarLinked"] is False
            assert status["linked"] is False

            token = control.static_token_path(bridge)
            control.write_static_token(token, "test-static-token-123456789")
            assert token.stat().st_mode & 0o777 == 0o600

            class Response:
                def __init__(self, payload: dict) -> None:
                    self.payload = payload
                def __enter__(self): return self
                def __exit__(self, *unused): return False
                def read(self, unused: int) -> bytes: return json.dumps(self.payload).encode()

            requests = []
            replies = iter([
                {"ok": True, "device": 322493904, "enabled": True,
                 "supports_ts2": True, "memberships": []},
                {"ok": True, "device": 322493904, "changed": True,
                 "runtime_seen": True, "memberships": [{"slot": 2, "talkgroup": 67498}]},
                {"ok": True, "device": 322493904, "enabled": True,
                 "supports_ts2": True, "memberships": [{"slot": 2, "talkgroup": 67498}]},
            ])
            def fake_urlopen(request, timeout=0):
                requests.append(request)
                assert timeout == 12
                return Response(next(replies))
            control.STATIC_OPENER.open = fake_urlopen
            control.verify_static_access(bridge, token)
            assert [request.get_method() for request in requests] == ["GET"]
            assert requests[0].data is None
            requests.clear()
            replies = iter([
                {"ok": True, "device": 322493904, "enabled": True,
                 "supports_ts2": True, "memberships": []},
                {"ok": True, "device": 322493904, "changed": True,
                 "memberships": [{"slot": 2, "talkgroup": 67498}]},
                {"ok": True, "device": 322493904, "enabled": True,
                 "supports_ts2": True, "memberships": [{"slot": 2, "talkgroup": 67498}]},
            ])
            original_set(bridge, token, 67498)
            assert [request.get_method() for request in requests] == ["GET", "POST", "GET"]
            assert all(request.get_header("Authorization") == "Bearer test-static-token-123456789"
                       for request in requests)
            assert json.loads(requests[1].data) == {"slot": 2, "talkgroup": 67498}
            # TGIF can report the newly started device offline before login.
            # Retry only explicit 409s and read current membership before writing.
            requests.clear()
            replies = iter([
                {"ok": True, "device": 322493904, "enabled": True,
                 "supports_ts2": True, "memberships": []},
                {"ok": True, "device": 322493904, "memberships": [{"slot": 2, "talkgroup": 67498}]},
                {"ok": True, "device": 322493904, "enabled": True,
                 "supports_ts2": True, "memberships": [{"slot": 2, "talkgroup": 67498}]},
            ])
            def delayed_open(request, timeout=0):
                if not requests:
                    requests.append(request)
                    raise urllib.error.HTTPError(request.full_url, 409, "offline", {}, io.BytesIO(b"{}"))
                return fake_urlopen(request, timeout)
            control.STATIC_OPENER.open = delayed_open
            original_sleep = control.time.sleep
            try:
                control.time.sleep = lambda _: None
                original_set(bridge, token, 67498)
                assert [request.get_method() for request in requests] == ["GET", "GET", "POST", "GET"]
            finally:
                control.time.sleep = original_sleep
            control.STATIC_OPENER.open = original_open

            status = control.status_payload(loaded, bridge, target, runner)
            assert status["digitalLinked"] is False
            assert status["staticControlConfigured"] is True
            assert status["staticMembershipConfirmed"] is False

            # Initial status fixture contains an unconfirmed target. Do not
            # silently adopt it, even when the requested talkgroup is the same.
            rejected(control.connect, loaded, bridge, target, 67498, runner)
            assert not memberships and control.read_target(target) == 67498
            target.unlink()
            connected = control.connect(loaded, bridge, target, 67498, runner)
            assert connected["linked"] is True and runner.linked is True
            assert connected["staticMembershipConfirmed"] is True
            assert memberships == {67498}
            assert any(command[-1] == "rpt cmd 1999 ilink 3 641890"
                       for command in runner.commands)

            disconnected = control.disconnect(loaded, bridge, target, runner)
            assert disconnected["linked"] is False and runner.linked is False
            assert memberships == set()
            assert not target.exists()
            assert any("ilink 11 1999" in command[-1] for command in runner.commands)
            assert dynamic_calls[-1] == ("dmr_tgif_net", target)

            # Retirement uses a read-only device-scoped membership check.
            requests.clear()
            replies = iter([{"ok":True,"device":322493904,"memberships":[]}])
            control.STATIC_OPENER.open = fake_urlopen
            control.verify_retirement_ready(loaded, bridge, target, runner)
            assert [request.get_method() for request in requests] == ["GET"]
            # A non-TGIF DMR network has no TGIF memberships: retirement makes no TGIF request.
            requests.clear()
            control.verify_retirement_ready(loaded, dict(bridge, dmrNetwork="freedmr"), target, runner)
            assert requests == []
            # A stopped DMR runtime holds no TGIF login: removal is allowed
            # once the same link and membership checks pass (#612), while
            # live control still requires the runtime.
            stopped = FakeRunner(runtime_active=False)
            rejected(control.verify_owner, loaded, bridge, stopped)
            replies = iter([{"ok":True,"device":322493904,"memberships":[]}])
            control.verify_retirement_ready(loaded, bridge, target, stopped)
            replies = iter([{"ok":True,"device":322493904,"memberships":[{"slot":2,"talkgroup":67498}]}])
            rejected(control.verify_retirement_ready, loaded, bridge, target, stopped)
            rejected(control.verify_retirement_ready, loaded, bridge, target,
                     FakeRunner(linked=True, runtime_active=False))
            requests.clear()
            replies = iter([{"ok":True,"device":322493904,"memberships":[]}])
            control.verify_retirement_ready(loaded, bridge, target, runner)
            # An unresolved dynamic disconnect must prevent retirement even
            # when the static membership list is empty.
            pending = control.dynamic_pending_path(target)
            control.write_dynamic_pending(pending)
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            pending.unlink()
            pending.symlink_to(pending.with_name("missing-pending-marker"))
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            pending.unlink()
            assert len(requests) == 1  # veto before any remote query
            replies = iter([{"ok":True,"device":322493904,"memberships":[{"slot":2,"talkgroup":67498}]}])
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            replies = iter([{"ok":True,"device":322493904}])
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            rejected(control.verify_retirement_ready, loaded, bridge, target, FakeRunner(linked=True))
            control.write_target(target, 12345)
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            target.unlink()
            control.write_confirmation(control.confirmation_path(target), bridge, 12345)
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            control.confirmation_path(target).unlink()
            control.STATIC_OPENER.open = original_open
            queue = Path(temporary) / "queue"
            queue.mkdir()
            intent = queue / "dmr_tgif_net.json"
            control.require_no_pending_retirement("dmr_tgif_net", queue)
            intent.write_text(json.dumps({"bridgeId":"dmr_tgif_net","state":"authorized","expiresAt":int(control.time.time())+600}))
            rejected(control.require_no_pending_retirement,"dmr_tgif_net",queue)
            intent.write_text(json.dumps({"bridgeId":"dmr_tgif_net","state":"incomplete","expiresAt":0}))
            rejected(control.require_no_pending_retirement,"dmr_tgif_net",queue)
            intent.write_text(json.dumps({"bridgeId":"dmr_tgif_net","state":"authorized","expiresAt":0}))
            rejected(control.require_no_pending_retirement,"dmr_tgif_net",queue)
            intent.write_text("malformed")
            rejected(control.require_no_pending_retirement,"dmr_tgif_net",queue)
            # Missing live target must not erase a known remote membership.
            control.connect(loaded, bridge, target, 67498, runner)
            target.unlink()
            assert control.status_payload(loaded, bridge, target, runner)["remoteDisconnectPending"]
            rejected(control.connect, loaded, bridge, target, 12345, runner)
            def failed_remove(*args):
                raise control.ControlError("simulated TGIF failure")
            working_remove = control.remove_static_membership
            control.remove_static_membership = failed_remove
            rejected(control.disconnect, loaded, bridge, target, runner)
            assert not runner.linked and not target.exists()
            assert control.confirmation_path(target).exists() and memberships == {67498}
            control.remove_static_membership = working_remove
            assert not control.disconnect(loaded, bridge, target, runner)["remoteDisconnectPending"]
            assert not memberships and not control.confirmation_path(target).exists()

            # Mismatched identities cannot select or delete a remote membership.
            mismatch = dict(bridge, tgifEssid="98")
            rejected(control.verified_dmr_network_id, mismatch)
            assert control.verified_dmr_network_id(dict(bridge, tgifEssid="04")) == 322493904
            rejected(control.connect, loaded, mismatch, target, 67498, runner)
            assert not memberships and not target.exists()
            assert not control.status_payload(loaded, mismatch, target, runner)["ready"]

            # Unconfirmed local state cannot be used to delete unrelated remote TGs.
            control.write_target(target, 22222)
            memberships.add(22222)
            rejected(control.disconnect, loaded, bridge, target, runner)
            assert not target.exists() and memberships == {22222}
            assert control.status_payload(loaded, bridge, target, runner)["remoteDisconnectPending"]
            rejected(control.disconnect, loaded, bridge, target, runner)
            rejected(control.verify_retirement_ready, loaded, bridge, target, runner)
            control.review_path(target).unlink()  # simulated operator review in fixture only
            memberships.clear()

            # Retuning cannot remove or adopt an unconfirmed remote membership.
            control.write_target(target, 22222)
            memberships.add(22222)
            calls = []
            control.set_static_membership = lambda *args: calls.append(("set", args[-1]))
            control.remove_static_membership = lambda *args: calls.append(("remove", args[-1]))
            for requested in (22222, 67498):
                rejected(control.connect, loaded, bridge, target, requested, runner)
                assert not calls and memberships == {22222}
                assert control.read_target(target) == 22222
            # A receipt for the wrong target does not confer ownership.
            control.write_confirmation(control.confirmation_path(target), bridge, 12345)
            rejected(control.connect, loaded, bridge, target, 67498, runner)
            assert not calls and memberships == {22222}
            control.confirmation_path(target).unlink()
            target.unlink()
            memberships.clear()
            control.set_static_membership = lambda bridge, token, tg: memberships.add(tg)
            control.remove_static_membership = lambda bridge, token, tg: memberships.discard(tg)

            # Confirmed retune and actual link failure rollback remain supported.
            control.connect(loaded, bridge, target, 67498, runner)
            control.connect(loaded, bridge, target, 12345, runner)
            assert memberships == {12345}
            assert control.read_confirmation(control.confirmation_path(target), bridge, 12345)
            rejected(control.connect, loaded, bridge, target, 67498, FakeRunner(fail_link=True))
            assert control.read_target(target) == 12345
            assert memberships == {12345}
            assert control.read_confirmation(control.confirmation_path(target), bridge, 12345)
            # Reconnecting to the confirmed current TG must not remove that
            # membership when the local AllStar link attempt fails.
            rejected(control.connect, loaded, bridge, target, 12345, FakeRunner(fail_link=True))
            assert memberships == {12345}, "Same-target rollback removed the confirmed membership"
            assert control.read_target(target) == 12345
            assert control.read_confirmation(control.confirmation_path(target), bridge, 12345)


            wrong_mode = dict(loaded, netBridgeMode="m17")
            rejected(control.connect, wrong_mode, bridge, target, 67498, FakeRunner())
            assert control.read_target(target) == 12345
            rejected(
                control.verify_owner, loaded, bridge,
                FakeRunner(channel="usrp/127.0.0.1:35001:35002"),
            )
        finally:
            control.ROOT = original_root
            control.RUNTIME_DIR = original_runtime_dir
            control.set_static_membership = original_set
            control.remove_static_membership = original_remove
            control.STATIC_OPENER.open = original_open
            control.signal_dynamic_disconnect = original_dynamic
            control.provisioning_backend = original_backend
            control.subprocess.run = original_run
    # Installed layout: /usr/local/sbin/allscan-reimagined-managed-dmr-net-control
    # has no maintenance writer beside it. Unenrolled nodes must still connect.
    with tempfile.TemporaryDirectory() as installed:
        installed_path = Path(installed) / "allscan-reimagined-managed-dmr-net-control"
        installed_path.write_bytes((HERE / "asr-managed-dmr-net-control.py").read_bytes())
        loader = importlib.machinery.SourceFileLoader("asr_installed_dmr_control", str(installed_path))
        installed_spec = importlib.util.spec_from_loader(loader.name, loader)
        installed_control = importlib.util.module_from_spec(installed_spec)
        sys.modules[loader.name] = installed_control
        loader.exec_module(installed_control)
        installed_control.MAINTENANCE_WRITER = Path(installed) / "missing-libexec" / "asr-maintenance-writer.py"
        installed_control.MAINTENANCE_WRITER_MARKER = Path(installed) / "not-enrolled"
        assert installed_control._admit_managed_dmr_mutation(
            "connect", "dmr_tgif_net", lambda: {"ok": True}) == {"ok": True}
        installed_control.MAINTENANCE_WRITER_MARKER.write_text("asr-maintenance-writers-v1\n")
        try:
            installed_control._admit_managed_dmr_mutation("connect", "dmr_tgif_net", lambda: {"ok": True})
        except installed_control.ControlError:
            pass
        else:
            raise AssertionError("enrolled node mutated without its maintenance writer")
    print("managed DMR Net Bridge control self-test: PASS")


if __name__ == "__main__":
    main()
