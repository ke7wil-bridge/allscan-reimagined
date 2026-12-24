#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> None:
    core = load("setup_core_test", "asr-bridge-setup-core.py")
    helper = load("setup_helper_test", "asr-bridge-setup-helper.py")
    # Native setup/recovery locks must not follow a symlink or a hardlink,
    # and cannot be group/world writable.
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp); lock=root/"setup.lock"
        with helper.setup_lock(lock,expected_uid=os.getuid()):
            assert lock.stat().st_mode & 0o777 == 0o600
        alternate=root/"alternate"
        os.link(lock,alternate)
        for candidate in (lock,):
            try:
                with helper.setup_lock(candidate,expected_uid=os.getuid()):
                    raise AssertionError("Hardlinked lock accepted")
            except helper.HelperError:
                pass
        alternate.unlink()
        lock.chmod(0o666)
        try:
            with helper.setup_lock(lock,expected_uid=os.getuid()):
                raise AssertionError("Writable lock accepted")
        except helper.HelperError:
            pass
        lock.chmod(0o600)
        alternate.symlink_to(lock)
        try:
            with helper.setup_lock(alternate,expected_uid=os.getuid()):
                raise AssertionError("Symlink lock accepted")
        except OSError:
            pass
        with helper.setup_lock(lock,expected_uid=os.getuid()):
            pass
    # The host adapter profile is sufficient to reject native recovery even
    # when a privileged direct invocation does not inherit the broker env.
    with patch.dict(os.environ,{},clear=True),patch.object(Path,"exists",return_value=False):
        assert not helper.container_recovery_context()
        with patch.dict(os.environ,{"ASR_CONTAINER_PROVISIONING_PROFILE":"fixture"}):
            assert helper.container_recovery_context()
    for marker in ("/etc/allscan-reimagined/container-provisioning.json","/.dockerenv","/run/.containerenv"):
        with patch.dict(os.environ,{},clear=True),patch.object(Path,"exists",lambda path:str(path)==marker):
            assert helper.container_recovery_context()
    facts = core.HostFacts("asl3", "/etc/asterisk", "/etc/asterisk/rpt.conf",
                           (641890, 1001), True, False, False, "test")
    plan = core.make_plan(
        facts, "m17", "m17_test",
        [core.PlanAction("create", "/opt/allscan-reimagined-bridges/m17_test/config.json",
                         "create M17 bridge config")],
    )
    payload = json.loads(json.dumps(asdict(plan)))
    parsed = helper.plan_from_payload(core, payload)
    assert parsed == plan
    assert parsed.digest() == plan.digest()

    invalid = dict(payload)
    invalid["unexpected"] = True
    try:
        helper.plan_from_payload(core, invalid)
        raise AssertionError("unsupported plan field accepted")
    except helper.HelperError:
        pass

    m17 = helper.load_m17()
    m17_request = {
        "bridgeId": "m17_test", "callsign": "N0CALL",
        "reflector": "M17-TST", "host": "127.0.0.1",
        "port": 17000, "module": "A",
    }
    settings = helper.m17_settings(m17, m17_request)
    assert settings.bridge_id == "m17_test" and settings.port == 17000
    try:
        helper.m17_settings(m17, {**m17_request, "unexpected": True})
        raise AssertionError("unsupported M17 request field accepted")
    except helper.HelperError:
        pass

    digital = helper.load_module("setup_digital_test", helper.DIGITAL_PLAN_PATH)
    digital_request = {
        "bridgeId": "p25_test", "callsign": "N0CALL", "digitalId": 1234567,
        "destination": 64189, "host": "127.0.0.1", "port": 41000,
    }
    digital_value = helper.digital_settings(digital, "p25", digital_request)
    assert digital_value.mode == "p25" and digital_value.destination == 64189
    gain_value = helper.digital_settings(digital, "p25", {
        **digital_request, "digitalToAslGainDb": 5, "aslToDigitalGainDb": -3,
    })
    assert gain_value.digital_to_asl_gain_db == 5
    assert gain_value.asl_to_digital_gain_db == -3
    try:
        helper.digital_settings(digital, "p25", {**digital_request, "unexpected": True})
        raise AssertionError("unsupported digital request field accepted")
    except helper.HelperError:
        pass

    dmr = helper.load_module("setup_dmr_test", helper.DYNAMIC_DMR_PLAN_PATH)
    dmr_request = {
        "bridgeId": "dmr_tgif", "callsign": "KE7WIL", "digitalId": 3224939,
        "destination": 86753,
    }
    dmr_value = helper.direct_dmr_settings(dmr, dmr_request)
    assert dmr_value.talkgroup == 86753 and dmr_value.bridge_role == "standard"
    assert dmr.validate(dmr_value).master_host == "tgif.network"
    net_value = helper.direct_dmr_settings(dmr, {**dmr_request, "bridgeId": "dmr_tgif_net",
                                                 "bridgeRole": "net", "bridgeNode": "1999"})
    assert net_value.bridge_role == "net" and net_value.bridge_node == 1999
    assert dmr.network_id(3224939, 50) == 322493950
    assert dmr.network_id(314133, None) == 314133
    try:
        helper.direct_dmr_settings(dmr, {**dmr_request, "bridgeRole": "reflector"})
        raise AssertionError("unsupported DMR bridge role accepted")
    except helper.HelperError:
        pass
    try:
        dmr.validate(dmr.DmrSettings("dmr_tgif", "N1YKT", 314133, 42450, tgif_essid=50))
        raise AssertionError("repeater DMR ID accepted a hotspot ESSID")
    except dmr.PlanError as error:
        assert "must not use" in str(error)
    try:
        dmr.validate(dmr.DmrSettings("dmr_tgif", "N1YKT", 3205161, 42450, network="custom"))
        raise AssertionError("unsupported DMR network accepted")
    except dmr.PlanError:
        pass
    # URF reflector bridges are retired (#177): the request fails before planning.
    try:
        helper.dmr_command({**dmr_request, "bridgePath": "urf"}, False)
        raise AssertionError("retired URF DMR bridge path accepted")
    except helper.HelperError as error:
        assert "Unsupported bridge path" in str(error)
    try:
        helper.direct_dmr_command({**dmr_request, "reflector": "URFWIL"}, False)
        raise AssertionError("retired URF DMR field accepted")
    except helper.HelperError:
        pass

    net_request = {
        "callsign": "KE7WIL", "digitalId": 3224939, "mainNode": 641890,
        "modes": {
            "dmr": {"hotspotEssid": 2, "authMode": "legacy", "tgifPassword": ""},
            "ysf": {"destination": 64189, "name": "US-KE7WIL-YSF", "host": "127.0.0.1", "port": 42000},
            "p25": {"destination": 64189, "host": "127.0.0.1", "port": 41000},
            "nxdn": {"destination": 6749, "identity": 15846, "host": "127.0.0.1", "port": 41400},
            "m17": {"reflector": "M17-WIL", "host": "127.0.0.1", "port": 17000, "module": "A"},
        },
    }
    net_modes = helper.net_bridge_mode_payloads(net_request)
    assert set(net_modes) == {"dmr", "ysf", "p25", "nxdn", "m17"}
    assert all(value.get("bridgeNode") == "1999" for value in net_modes.values())
    assert net_modes["dmr"]["destination"] == "0"
    idle_settings = helper.direct_dmr_settings(dmr, net_modes["dmr"])
    assert dmr.validate(idle_settings).talkgroup == 0
    legacy = {**net_request, "modes": {"dmr": {**net_request["modes"]["dmr"], "destination": 86753}}}
    assert helper.net_bridge_mode_payloads(legacy)["dmr"]["destination"] == "0"

    assert net_modes["dmr"]["hotspotEssid"] == "2"
    assert net_modes["nxdn"]["destination"] == "6749"
    assert net_modes["nxdn"]["identity"] == "15846"
    dmr_ysf_request = {**net_request, "modes": {
        "dmr": net_request["modes"]["dmr"],
        "ysf": net_request["modes"]["ysf"],
    }}
    dmr_ysf_modes = helper.net_bridge_mode_payloads(dmr_ysf_request)
    assert list(dmr_ysf_modes) == ["dmr", "ysf"]
    try:
        helper.net_bridge_mode_payloads({**net_request, "modes": {}})
        raise AssertionError("empty Net Bridge mode selection accepted")
    except helper.HelperError:
        pass
    try:
        helper.net_bridge_mode_payloads({**net_request, "command": "systemctl restart anything"})
        raise AssertionError("unrestricted Net Bridge command field accepted")
    except helper.HelperError:
        pass
    for invalid_essid in (None, 0, 100, "bogus"):
        invalid_request = {**net_request, "modes": {**net_request["modes"], "dmr": {
            **net_request["modes"]["dmr"], "hotspotEssid": invalid_essid,
        }}}
        try:
            helper.net_bridge_mode_payloads(invalid_request)
            raise AssertionError("invalid Net DMR hotspot ESSID accepted")
        except (helper.HelperError, ValueError):
            pass
    active_config = {"netBridgeMode":"p25", "bridges":[{"id":"p25_net","mode":"p25","cardType":"p25_net","node":"1999"}]}
    assert helper.net_active_selection(active_config, ["dmr"]) == ("p25", True)
    assert helper.net_active_selection(active_config, ["p25"]) == ("p25", False)
    assert helper.net_active_selection(active_config, ["dmr","p25"]) == ("p25", False)
    assert helper.net_active_selection({"netBridgeMode":"p25","bridges":[]}, ["dmr"]) == ("dmr", False)
    assert helper.net_active_selection({}, ["p25"]) == ("p25", False)
    # Two DMR networks are two Net bridges; adding another mode keeps the selected one.
    two_dmr = {"netBridgeMode": "dmr", "netBridgeDmrNetwork": "freedmr", "bridges": [
        {"id": f"dmr_{name}_net", "mode": "dmr", "cardType": "dmr_net", "node": "1999", "dmrNetwork": name}
        for name in ("tgif", "freedmr")]}
    assert helper.net_active_selection(two_dmr, ["ysf"]) == ("dmr", True)
    assert helper.net_active_selection(dict(two_dmr, netBridgeDmrNetwork=""), ["ysf"]) == ("dmr", True)
    # A one-mode add to a configured P25 Net must not call the mode
    # controller or reconnect an existing manually disconnected transport.
    with tempfile.TemporaryDirectory() as tmp:
        config_path = Path(tmp) / "config.json"
        config_path.write_text(json.dumps(active_config))
        digest = "a" * 64
        dmr_plan = type("Planner", (), {"plan": staticmethod(lambda *_: {"digest":digest})})()
        preview = {"digest":digest,"activeMode":"p25","preservedActiveMode":True}
        result = {"ok":True,"backup":"/fixture/backup","services":["fixture-dmr.service"]}
        with patch.object(helper,"net_bridge_plan",return_value=preview), \
             patch.object(helper,"net_bridge_mode_payloads",return_value={"dmr":{}}), \
             patch.object(helper,"require_root"), patch.object(helper,"load_module",return_value=dmr_plan), \
             patch.object(helper,"direct_dmr_settings",return_value={}), \
             patch.object(helper,"direct_dmr_command",return_value=result), \
             patch.object(helper,"provisioning_config_path",return_value=config_path), \
             patch.object(helper,"append_audit"), \
             patch.object(helper.subprocess,"run",return_value=helper.subprocess.CompletedProcess([],0,"ActiveState=inactive\nUnitFileState=disabled\n","")) as runner:
            installed = helper.net_bridge_command({"planDigest":digest},True)
            assert installed["activeMode"] == "p25" and installed["inactiveProvisioningVerified"]
            assert runner.call_count == 1 and runner.call_args.args[0][:2] == ["systemctl","show"]
            runner.return_value = helper.subprocess.CompletedProcess([],0,"ActiveState=active\nUnitFileState=enabled\n","")
            try:
                helper.net_bridge_command({"planDigest":digest},True)
                raise AssertionError("Unsafe inactive Net service was credited")
            except helper.HelperError:
                pass
    sync_calls = []
    def sync_runner(argv, **kwargs):
        sync_calls.append((argv, kwargs))
        return helper.subprocess.CompletedProcess(argv, 0, "ok", "")
    helper.sync_net_ysf_custom_hosts(sync_runner)
    assert sync_calls[0][0][-1] == "--sync-custom-hosts"
    try:
        helper.sync_net_ysf_custom_hosts(
            lambda argv, **kwargs: helper.subprocess.CompletedProcess(argv, 1, "", "failed")
        )
        raise AssertionError("failed YSF catalog activation accepted")
    except helper.HelperError:
        pass

    with tempfile.TemporaryDirectory() as tmp:
        controller = Path(tmp) / "allscan-reimagined-net-bridge-mode-control"
        controller.write_text("test\n")
        original_require_root = helper.require_root
        original_audit = helper.append_audit
        audited = []
        helper.require_root = lambda: None
        helper.append_audit = lambda event: audited.append(event)
        try:
            reset = helper.net_bridge_reset(
                {"confirmation": "RESET NET BRIDGE"}, controller,
                lambda argv, **kwargs: helper.subprocess.CompletedProcess(
                    argv, 0, json.dumps({"ok": True, "reset": True, "mode": "dmr"}), ""
                ),
            )
            assert reset["reset"] and reset["mode"] == "dmr"
            assert audited == [{"action": "net-bridge-reset", "bridgeId": "net_bridge", "result": "ok"}]
            try:
                helper.net_bridge_reset({"confirmation": "wrong"}, controller)
                raise AssertionError("unsafe Net Bridge reset confirmation accepted")
            except helper.HelperError:
                pass
        finally:
            helper.require_root = original_require_root
            helper.append_audit = original_audit

    zello = helper.load_module("setup_zello_test", helper.ZELLO_PLAN_PATH)
    zello_request = {
        "bridgeId": "zello", "username": "bridge-user", "channel": "My Channel",
        "issuer": "issuer-1", "wsEndpoint": "wss://zello.io/ws",
    }
    zello_value = helper.zello_settings(zello, zello_request)
    assert zello_value.bridge_id == "zello" and zello_value.channel == "My Channel"
    gained_zello = helper.zello_settings(zello, {
        **zello_request, "zelloToAslGainDb": 4, "aslToZelloGainDb": -6,
    })
    assert gained_zello.zello_to_asl_gain_db == 4
    assert gained_zello.asl_to_zello_gain_db == -6
    for invalid in (-21, 13, float("nan"), float("inf"), True):
        try:
            zello.validate(zello.ZelloSettings(**{
                **gained_zello.__dict__, "zello_to_asl_gain_db": invalid,
            }))
            raise AssertionError("out-of-range Zello gain accepted")
        except zello.PlanError:
            pass
    try:
        helper.zello_settings(zello, {**zello_request, "unexpected": True})
        raise AssertionError("unsupported Zello request field accepted")
    except helper.HelperError:
        pass

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config = root / "etc/allscan-reimagined/config.json"
        token_path = root / "opt/allscan-reimagined-bridges/dmr_tgif_net/secrets/tgif-static-token"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"bridges": [{
            "id": "dmr_tgif_net", "cardType": "dmr_net", "managedNetControl": True,
            "dmrNetworkId": "322493904",
            "tgifStaticTokenPath": "/opt/allscan-reimagined-bridges/dmr_tgif_net/secrets/tgif-static-token",
        }]}))
        original_map = helper.provisioning_config_path
        original_require_root = helper.require_root
        original_audit = helper.append_audit
        original_context = helper.container_recovery_context
        helper.container_recovery_context = lambda: True
        helper.provisioning_config_path = lambda logical: root / str(logical).lstrip("/")
        helper.require_root = lambda: None
        helper.append_audit = lambda event: None
        token = "TGIFSTG1.0123456789ABCDEF.FEDCBA9876543210.abcdefghijklmnop"
        try:
            result = helper.dmr_security_update({"bridgeId": "dmr_tgif_net", "tgifPassword": "", "tgifStaticToken": token})
            assert result["dmrNetworkId"] == "322493904"
            assert token_path.read_text() == token
            assert token_path.stat().st_mode & 0o777 == 0o600

            # Existing bridges created before Static TG maintenance have no
            # saved token path. They must use the same fixed canonical path as
            # the managed DMR controller without trusting an arbitrary path.
            token_path.unlink()
            config.write_text(json.dumps({"bridges": [{
                "id": "dmr_tgif_net", "cardType": "dmr_net", "managedNetControl": True,
                "dmrNetworkId": "322493904",
            }]}))
            legacy = helper.dmr_security_update({
                "bridgeId": "dmr_tgif_net", "tgifPassword": "", "tgifStaticToken": token,
            })
            assert legacy["staticTokenUpdated"] is True
            assert token_path.read_text() == token

            token_path.unlink()
            config.write_text(json.dumps({"bridges": [{
                "id": "dmr_tgif_net", "cardType": "dmr_net", "managedNetControl": True,
                "dmrNetworkId": "322493904",
                "tgifStaticTokenPath": "/tmp/untrusted-token",
            }]}))
            try:
                helper.dmr_security_update({
                    "bridgeId": "dmr_tgif_net", "tgifPassword": "", "tgifStaticToken": token,
                })
                raise AssertionError("untrusted TGIF token path was accepted")
            except helper.HelperError as exc:
                assert "token path is not trusted" in str(exc)
            assert not token_path.exists()
            assert not (root / "tmp/untrusted-token").exists()
        finally:
            helper.provisioning_config_path = original_map
            helper.require_root = original_require_root
            helper.append_audit = original_audit
            helper.container_recovery_context = original_context

    # Exercise the actual ownership-bound native rotation with synthetic
    # credentials, including refusal of a changed file and journal recovery.
    with tempfile.TemporaryDirectory() as tmp:
        import hashlib
        root = Path(tmp)
        lifecycle = load("rotation_fixture_lifecycle", "asr-bridge-lifecycle.py")
        identity = "dmr_tgif_net"
        creation = "3"*32
        logical_root = Path("/opt/allscan-reimagined-bridges") / identity
        logical_secret = logical_root / "secrets/tgif-static-token"
        local = lambda p: root / str(p).lstrip("/")
        for logical_dir in (logical_root, logical_root / "secrets", logical_root / "tgif-run"):
            directory = local(logical_dir)
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o755)
            marker = directory / ".asr-bridge-owner.json"
            marker.write_text(json.dumps(lifecycle.ownership_payload(identity,creation)))
            marker.chmod(0o640)
        token_path = local(logical_secret)
        token_path.write_bytes(b"fixture-previous-token")
        token_path.chmod(0o600)
        manifest = {"schema":1,"ownership":"asr","createdBy":lifecycle.CREATED_BY,
            "creationId":creation,"bridgeId":identity,"mode":"dmr","role":"net",
            "mainNode":"55552","bridgeNode":"1999","createdAt":1786500000,
            "asteriskBlocks":[],"units":[],"runtimePaths":[],"credentialEntries":[],
            "firewallFiles":[],"listeners":[],"topics":[],
            "ownedPaths":[
                *[{"path":str(d),"kind":"directory","marker":str(d/".asr-bridge-owner.json")}
                    for d in (logical_root,logical_root/"secrets",logical_root/"tgif-run")],
                {"path":str(logical_secret),"kind":"file",
                 "sha256":hashlib.sha256(token_path.read_bytes()).hexdigest()}]}
        ownership = local(lifecycle.MANIFEST_ROOT / (identity+".json"))
        ownership.parent.mkdir(parents=True)
        ownership.write_text(json.dumps(manifest))
        ownership.chmod(0o600)
        record = local(lifecycle.STATE_ROOT / "bridge-setup/installations" / (identity+".json"))
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({"creationId":creation,"bridgeId":identity,"role":"net",
                                      "lifecycleOwned":True,"ownedFiles":[str(logical_secret)]}))
        record.chmod(0o600)
        for directory in (root/"var",root/"var/lib",root/"var/lib/allscan-reimagined",record.parent.parent):
            directory.chmod(0o755)
        confirmation=local(logical_root/"tgif-run/static-membership.json")
        confirmation_bytes=json.dumps({"schema":1,"device":123456704,"slot":2,"talkgroup":67498,"confirmedEpoch":1786500000}).encode()
        confirmation.write_bytes(confirmation_bytes)
        confirmation.chmod(0o600)
        replacement = [(logical_secret,"fixture-replacement-token",0o600)]
        assert helper.rotate_registered_dmr_secrets(root,identity,replacement)
        assert token_path.read_text()=="fixture-replacement-token" and not confirmation.exists()
        updated = json.loads(ownership.read_text())
        assert updated["ownedPaths"][-1]["sha256"]==hashlib.sha256(token_path.read_bytes()).hexdigest()
        saved = ownership.read_bytes()
        token_path.write_text("outside-edit")
        try:
            helper.rotate_registered_dmr_secrets(root,identity,replacement)
            raise AssertionError("tampered credential was adopted")
        except helper.HelperError:
            assert ownership.read_bytes()==saved and token_path.read_text()=="outside-edit"
        token_path.write_text("fixture-replacement-token")
        # A real journal failure after the first write restores both files.
        original_load=helper.load_module
        injected = load("rotation_fixture_journal","asr-native-install-journal.py")
        original_write=injected.Journal.write
        def fail_second(self,logical,data):
            result=original_write(self,logical,data)
            if logical=="/"+str(ownership.relative_to(root)):
                raise RuntimeError("fixture failure")
            return result
        confirmation.write_bytes(confirmation_bytes)
        confirmation.chmod(0o600)
        with patch.object(helper,"load_module",side_effect=lambda n,p: injected if str(p).endswith("asr-native-install-journal.py") else original_load(n,p)),patch.object(injected.Journal,"write",fail_second):
            try:
                helper.rotate_registered_dmr_secrets(root,identity,[(logical_secret,"fixture-third-token",0o600)])
                raise AssertionError("failed rotation accepted")
            except RuntimeError:
                pass
        assert token_path.read_text()=="fixture-replacement-token" and ownership.read_bytes()==saved
        assert confirmation.read_bytes()==confirmation_bytes
        assert not injected.pending(root)
        # Explicit clear keeps only an empty registered private placeholder,
        # and a later replacement remains possible without adopting anything.
        assert helper.rotate_registered_dmr_secrets(root,identity,[(logical_secret,"",0o600)])
        assert token_path.read_bytes()==b"" and token_path.stat().st_mode & 0o777 == 0o600
        assert json.loads(ownership.read_text())["ownedPaths"][-1]["sha256"]==hashlib.sha256(b"").hexdigest()
        assert helper.rotate_registered_dmr_secrets(root,identity,replacement)
        assert token_path.read_text()=="fixture-replacement-token"
        # Exercise combined hotspot and token update without real service
        # actions. A failed service restart restores both credentials,
        # their ownership checksums, and the previous service state.
        logical_password=logical_root/"secrets/master-password"
        password_path=local(logical_password)
        password_path.write_bytes(b"fixture-old-hotspot")
        password_path.chmod(0o640)
        manifest=json.loads(ownership.read_text())
        manifest["ownedPaths"].append({"path":str(logical_password),"kind":"file",
            "sha256":hashlib.sha256(password_path.read_bytes()).hexdigest()})
        ownership.write_text(json.dumps(manifest))
        registration=json.loads(record.read_text())
        registration["ownedFiles"].append(str(logical_password))
        record.write_text(json.dumps(registration))
        unit=f"asr-dmr-mmdvm-{identity}.service"
        class FakeServices:
            def __init__(self):
                self.values={unit:["loaded","active","enabled"],
                             "asterisk.service":["loaded","active","enabled"]}
                self.calls=[]
            def state(self,name,**kwargs):
                return list(self.values[name])
            def call(self,verb,name=None):
                self.calls.append((verb,name))
                if verb=="start": self.values[name][1]="active"
                elif verb=="stop": self.values[name][1]="inactive"
                elif verb!="daemon-reload": raise AssertionError(verb)
        services=FakeServices()
        saved=ownership.read_bytes()
        both=[(logical_password,"fixture-new-hotspot",0o640),
              (logical_secret,"fixture-new-token",0o600)]
        def fail_restart(name):
            assert name==unit
            services.values[name][1]="inactive"
            raise RuntimeError("fixture restart failure")
        try:
            helper.rotate_registered_dmr_secrets(root,identity,both,systemd=services,restart=fail_restart)
            raise AssertionError("failed restart accepted")
        except RuntimeError as exc:
            assert str(exc)=="fixture restart failure"
        assert password_path.read_bytes()==b"fixture-old-hotspot"
        assert token_path.read_bytes()==b"fixture-replacement-token"
        assert ownership.read_bytes()==saved and services.values[unit][1]=="active"
        assert all(name!="asterisk.service" for _,name in services.calls)
        assert helper.rotate_registered_dmr_secrets(root,identity,both,systemd=services,restart=lambda name: None)
        assert password_path.read_bytes()==b"fixture-new-hotspot"
        assert token_path.read_bytes()==b"fixture-new-token"
    print("Registered DMR Net credential rotation, clear/replacement, tamper refusal, restart and rollback: PASS")

    with tempfile.TemporaryDirectory() as tmp:
        audit = Path(tmp) / "log" / "audit.jsonl"
        helper.append_audit({"action": "test", "result": "ok"}, audit)
        record = json.loads(audit.read_text().strip())
        assert record["action"] == "test" and record["result"] == "ok"
        assert audit.stat().st_mode & 0o777 == 0o640

        target = Path(tmp) / "existing.conf"
        target.write_text("before\n")
        backup_plan = core.make_plan(
            facts, "m17", "m17_backup",
            [core.PlanAction("modify", str(target), "test backup")],
        )
        backup_dir = helper.backup_existing(backup_plan, Path(tmp) / "state")
        manifest = json.loads((backup_dir / "manifest.json").read_text())
        assert manifest[0]["target"] == str(target)
        assert (backup_dir / manifest[0]["backup"]).read_text() == "before\n"

    with tempfile.TemporaryDirectory() as tmp:
        secret = Path(tmp) / "credentials.json"
        secret.write_text(json.dumps({"bridges": {"p25_test": {
            "username": "asr_p25_test", "password": "existing-secret",
            "passwordHash": "$7$101$existing-hash",
        }}}))
        secret.chmod(0o600)
        original_path = helper.MQTT_SECRETS_PATH
        original_run = helper.subprocess.run
        class RootOwnedSecret:
            def is_file(self): return True
            def is_symlink(self): return False
            def stat(self):
                from types import SimpleNamespace
                return SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o100600)
            def read_text(self, **kwargs): return secret.read_text(**kwargs)
        helper.MQTT_SECRETS_PATH = RootOwnedSecret()
        helper.subprocess.run = lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("existing credential must not be rehashed"))
        try:
            credential = helper.digital_credentials("p25", "p25_test")
            assert credential["passwordHash"] == "$7$101$existing-hash"
        finally:
            helper.MQTT_SECRETS_PATH = original_path
            helper.subprocess.run = original_run

    original_audit = helper.append_audit
    helper.append_audit = lambda event: None
    try:
        class DiagnosticResult:
            returncode = 0
            stdout = "LoadState=not-found\nActiveState=inactive\n"
            stderr = ""
        # Use isolated paths: host DMR runtime may already contain this bridge.
        with tempfile.TemporaryDirectory() as tmp:
            diagnostic = helper.dmr_diagnose(
                {"bridgeId": "dmr_tgif_net"},
                runner=lambda *args, **kwargs: DiagnosticResult(),
                runtime_base=Path(tmp) / "runtime", state_root=Path(tmp) / "state")
        assert diagnostic["readOnly"] is True
        assert diagnostic["classification"] == "missing_runtime_files"
        assert "password" not in json.dumps(diagnostic).lower()

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "runtime"
            (base / "dmr_tgif_net").mkdir(parents=True)
            (base / "dmr_tgif_net" / "run-mmdvm.sh").write_text("managed\n")
            class FailedServiceResult:
                returncode = 0
                stderr = ""
                stdout = ("LoadState=loaded\nActiveState=failed\nSubState=failed\n"
                          "Result=failed\nExecMainStatus=1\n")
            failed = helper.dmr_diagnose(
                {"bridgeId": "dmr_tgif_net"}, runner=lambda *args, **kwargs: FailedServiceResult(),
                runtime_base=base, state_root=Path(tmp) / "state")
            assert failed["classification"] == "service_startup_failure"

            class AuthResult:
                returncode = 0
                stderr = ""
                stdout = ""
            def auth_runner(command, **kwargs):
                result = AuthResult()
                result.stdout = ("authentication failed\n" if "journalctl" in command[0] else
                                 "LoadState=loaded\nActiveState=active\nSubState=running\nResult=success\nExecMainStatus=0\n")
                return result
            auth = helper.dmr_diagnose(
                {"bridgeId": "dmr_tgif_net"}, runner=auth_runner,
                runtime_base=base, state_root=Path(tmp) / "state")
            assert auth["classification"] == "tgif_authentication_failure"
            assert "authentication failed" not in json.dumps(auth).lower()
        try:
            helper.dmr_diagnose({"bridgeId": "dmr_tgif_net", "secret": "unsafe"})
            raise AssertionError("DMR diagnostics accepted a secret-bearing payload")
        except helper.HelperError:
            pass
    finally:
        helper.append_audit = original_audit

    print("bridge setup helper self-test: PASS")


if __name__ == "__main__":
    main()
