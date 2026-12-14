#!/usr/bin/env python3
"""Focused regression tests for managed DMR target and AllStar link control."""
from __future__ import annotations

import importlib.util
import io
import urllib.error
import json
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
                 channel: str = "usrp/127.0.0.1:52000:52001") -> None:
        self.linked = linked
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
            return subprocess.CompletedProcess(argv, 0, "", "")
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
                "setupPorts": {"usrp_rx": 52000, "usrp_tx": 52001},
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
        original_set = control.set_static_membership
        original_remove = control.remove_static_membership
        original_open = control.STATIC_OPENER.open
        control.ROOT = root
        memberships: set[int] = set()
        control.set_static_membership = lambda bridge, token, tg: memberships.add(tg)
        control.remove_static_membership = lambda bridge, token, tg: memberships.discard(tg)
        try:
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

            # Retirement uses a read-only device-scoped membership check.
            requests.clear()
            replies = iter([{"ok":True,"device":322493904,"memberships":[]}])
            control.STATIC_OPENER.open = fake_urlopen
            control.verify_retirement_ready(loaded, bridge, target, runner)
            assert [request.get_method() for request in requests] == ["GET"]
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
            control.set_static_membership = original_set
            control.remove_static_membership = original_remove
            control.STATIC_OPENER.open = original_open
    print("managed DMR Net Bridge control self-test: PASS")


if __name__ == "__main__":
    main()
