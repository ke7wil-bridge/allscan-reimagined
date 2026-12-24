#!/usr/bin/env python3
"""Focused tests for the serialized unified Net Bridge lifecycle."""
from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location(
    "asr_net_bridge_mode_control_test", HERE / "asr-net-bridge-mode-control.py"
)
assert SPEC and SPEC.loader
control = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = control
SPEC.loader.exec_module(control)


def rejected(function, *args) -> None:
    try:
        function(*args)
    except control.ModeError:
        return
    raise AssertionError("unsafe input was accepted")


def bridge(mode: str, destination: str) -> dict:
    usrp_rx, usrp_tx = control.core.unified_net_usrp_ports()
    bridge_id = f"{mode}_net"
    value = {
        "id": bridge_id, "mode": mode, "cardType": f"{mode}_net",
        "node": str({"dmr": 1004, "ysf": 1005, "p25": 1006,
                     "nxdn": 1007, "m17": 1008}[mode]),
        "fixedDestination": destination,
    }
    if mode == "dmr":
        value.update({
            "backendMode": "managed", "managedNetControl": True,
            "architecture": "direct-dvswitch",
            "managedTargetFile": f"/opt/allscan-reimagined-bridges/{bridge_id}/tgif-run/net-target",
            "approvedDestinations": [destination],
            "setupPorts": {"usrp_rx": usrp_rx, "usrp_tx": usrp_tx},
        })
    elif mode == "m17":
        value.update({
            "m17UsrpRxPort": usrp_rx, "m17UsrpTxPort": usrp_tx,
            "m17AudioQualified": True,
            "m17Reflector": "M17-WIL", "m17Module": "A",
        })
    else:
        value.update({
            "setupPorts": {"usrp_rx": usrp_rx, "usrp_tx": usrp_tx},
            "gatewayService": f"{mode}gateway-{bridge_id}.service",
            "mmdvmService": f"mmdvm-bridge-{bridge_id}.service",
            "analogBridgeService": f"analog-bridge-{bridge_id}.service",
        })
        if mode != "p25":
            value["emulatorService"] = f"md380-emu-{bridge_id}.service"
    return value


class FakeRunner:
    def __init__(self, old_mode: str = "dmr", fail_mode: str = "",
                 unloaded_dmr_workers: bool = False):
        self.active = {mode: mode == old_mode for mode in control.MODES}
        self.fail_mode = fail_mode
        self.unloaded_dmr_workers = unloaded_dmr_workers
        self.commands: list[list[str]] = []
        self.reload_count = 0
        self.transport_linked = False
        self.channel_ports = control.selected_ports(old_mode, bridge(old_mode, "1"))

    def __call__(self, argv: list[str], _check: bool) -> subprocess.CompletedProcess[str]:
        self.commands.append(argv)
        joined = " ".join(argv)
        mode = next((item for item in control.MODES if item in joined), "")
        if argv[0] == control.ASTERISK and argv[-1].startswith("rpt stats "):
            node = argv[-1].rsplit(" ", 1)[-1]
            return subprocess.CompletedProcess(argv, 0, f"NODE {node} STATISTICS\n", "")
        if argv[0] == control.ASTERISK and argv[-1].startswith("rpt lstats "):
            row = "1999 1999 0 OUT 00:00:02 ESTABLISHED\n" if self.transport_linked else ""
            output = ("NODE PEER RECONNECTS DIRECTION CONNECT TIME CONNECT STATE\n" + row)
            return subprocess.CompletedProcess(argv, 0, output, "")
        if argv[0] == control.ASTERISK and "ilink 11" in argv[-1]:
            self.transport_linked = False
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == control.ASTERISK and argv[-1] == "rpt cmd 1999 ilink 3 641890":
            self.transport_linked = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == control.ASTERISK and argv[-1].startswith("rpt show channels "):
            rx, tx = self.channel_ports
            return subprocess.CompletedProcess(
                argv, 0,
                f"RPT channels for node 1999\nrxchannel                : usrp/127.0.0.1:{rx}:{tx}\n",
                "",
            )
        if argv[0] == control.ASTERISK and argv[-1] == "core reload":
            self.reload_count += 1
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == control.ASTERISK or argv[-2:] == ["restart", "asterisk.service"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if (argv[0].startswith("/usr/local/sbin/allscan-reimagined-")
                or argv[0].endswith("asr-container-netns-exec.py")):
            return subprocess.CompletedProcess(argv, 0, '{"ok":true}\n', "")
        if argv[0] == control.SYSTEMCTL and argv[1] == "reset-failed":
            return subprocess.CompletedProcess(
                argv, 1 if self.unloaded_dmr_workers else 0, "",
                "Unit is not loaded.\n" if self.unloaded_dmr_workers else "",
            )
        if "disable" in argv:
            if mode:
                self.active[mode] = False
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "enable" in argv:
            if mode == self.fail_mode:
                return subprocess.CompletedProcess(argv, 1, "", "injected")
            if mode:
                self.active[mode] = True
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "is-active --quiet" in joined:
            return subprocess.CompletedProcess(argv, 0 if self.active.get(mode) else 3, "", "")
        raise AssertionError(f"unexpected command: {argv}")


def fixture(root: Path) -> tuple[SimpleNamespace, dict]:
    asr = root / "asr"
    asterisk = root / "asterisk"
    asr.mkdir(); asterisk.mkdir()
    config = {
        "node": "641890", "netBridgeMode": "dmr",
        "bridges": [
            bridge("dmr", "86753"), bridge("ysf", "64189"),
            bridge("p25", "64189"), bridge("nxdn", "15846"),
            bridge("m17", "M17-WIL A"),
        ],
    }
    (asr / "config.json").write_text(json.dumps(config, indent=2) + "\n")
    rpt = "[nodes]\n" + "".join(
        f"{1004 + index} = radio@127.0.0.1:4572/{1004 + index},NONE\n"
        for index in range(5)
    )
    for item in config["bridges"]:
        rpt = control.m17.upsert_node_section(
            rpt, item["id"], int(item["node"]),
            *control.selected_ports(item["mode"], item),
        )
    (asterisk / "rpt.conf").write_text(rpt)
    (asterisk / "iax.conf").write_text("[general]\nbindport=4574\n")
    return SimpleNamespace(
        asr_config=asr, asterisk_config=asterisk,
        asterisk_container="allstarlink3", host_proc=Path("/proc"),
    ), config


class UnitRunner(FakeRunner):
    """Tracks systemd units by name so two DMR networks can be told apart."""

    def __init__(self):
        super().__init__("dmr")
        self.units: set[str] = set()

    def __call__(self, argv, check):
        if argv[0] == control.SYSTEMCTL and argv[1] in {"enable", "disable"}:
            self.commands.append(argv)
            names = [item for item in argv[2:] if item.endswith(".service")]
            (self.units.update if argv[1] == "enable" else self.units.difference_update)(names)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == control.SYSTEMCTL and argv[1] == "is-active":
            self.commands.append(argv)
            return subprocess.CompletedProcess(argv, 0 if argv[-1] in self.units else 3, "", "")
        return super().__call__(argv, check)


def multi_dmr_test() -> None:
    """Every DMR network is its own Net Bridge: pick any, switch between them."""
    with tempfile.TemporaryDirectory() as directory:
        profile, config = fixture(Path(directory))
        free = bridge("dmr", "86753")
        free.update(id="dmr_freedmr_net", dmrNetwork="freedmr", node="1004",
                    managedTargetFile="/opt/allscan-reimagined-bridges/dmr_freedmr_net/tgif-run/net-target")
        config["bridges"].append(free)
        for item in config["bridges"]:
            if item["id"] == "dmr_net":
                item["dmrNetwork"] = "tgif"
        (profile.asr_config / "config.json").write_text(json.dumps(config))
        keys = control.net_bridges(config)
        assert {key for key in keys if control.is_dmr(key)} == {"dmr-tgif", "dmr-freedmr"}
        assert keys.canon("dmr") == "dmr-tgif" and "dmr" in keys
        rejected(control.net_bridges, {"bridges": [free, dict(free, id="other_net")]})
        rejected(control.requested_key, "dmr", "Bad Net!", keys)
        runner = UnitRunner()
        runner.units.update(control.dmr_units(keys["dmr-tgif"]))
        state = lambda: json.loads((profile.asr_config / "config.json").read_text())
        tgif_units = set(control.dmr_units(keys["dmr-tgif"]))
        free_units = set(control.dmr_units(keys["dmr-freedmr"]))
        result = control.switch_mode("dmr", profile, runner, network="freedmr")
        assert result["ok"] and result["mode"] == "dmr-freedmr" and result["family"] == "dmr" and result["network"] == "freedmr"
        assert result["previousMode"] == "dmr-tgif" and result["previousNetwork"] == "tgif" and result["bridgeId"] == "dmr_freedmr_net"
        assert state()["netBridgeMode"] == "dmr" and state()["netBridgeDmrNetwork"] == "freedmr"
        assert runner.units == free_units, runner.units
        assert not runner.transport_linked
        assert control.selected_key(state(), control.net_bridges(state())) == "dmr-freedmr"
        # The DMR runtime of the old network was disconnected before it stopped.
        assert any("--bridge" in argv and "dmr_net" in argv and "--disconnect" in argv
                   for argv in runner.commands)
        # Away to YSF and back: the saved network is remembered.
        assert control.switch_mode("ysf", profile, runner)["ok"]
        assert state()["netBridgeMode"] == "ysf" and state()["netBridgeDmrNetwork"] == "freedmr"
        assert not (runner.units & (tgif_units | free_units))
        back = control.switch_mode("dmr", profile, runner, network="tgif")
        assert back["network"] == "tgif" and runner.units == tgif_units
        # Network is refused for any other mode, and unknown networks are not provisioned.
        rejected(lambda: control.switch_mode("ysf", profile, runner, network="freedmr"))
        rejected(lambda: control.switch_mode("dmr", profile, runner, network="systemx"))
        assert state()["netBridgeDmrNetwork"] == "tgif"
        # A network other than TGIF is ready only once its master accepts the login,
        # about 10 seconds after the bridge starts. TGIF answers at once or not at all.
        class LoginRunner(UnitRunner):
            def __init__(self, ready_after):
                super().__init__()
                self.checks, self.ready_after = 0, ready_after

            def __call__(self, argv, check):
                if "--verify-static-access" in argv:
                    self.checks += 1
                    if self.checks <= self.ready_after:
                        return subprocess.CompletedProcess(argv, 1, '{"ok":false,"error":"not logged in"}', "")
                return super().__call__(argv, check)
        waits = []
        original_sleep, control.time.sleep = control.time.sleep, waits.append
        try:
            runner = LoginRunner(10)
            runner.units.update(tgif_units)
            assert control.switch_mode("dmr", profile, runner, network="freedmr")["ok"]
            assert runner.checks == 11 and waits.count(1) == 10 and runner.units == free_units
            runner = LoginRunner(10_000)
            runner.units.update(free_units)
            rejected(lambda: control.switch_mode("dmr", profile, runner, network="tgif"))
            assert runner.checks == 1 and state()["netBridgeDmrNetwork"] == "freedmr" and runner.units == free_units
            rejected(control.verify_dmr_access, keys["dmr-freedmr"], LoginRunner(10_000))
        finally:
            control.time.sleep = original_sleep
        # Docker: after Asterisk is replaced only the selected network's units come back.
        recovery = control.load("net_mode_test_recovery", "asr-container-bridge-recovery.py")
        recovery.owned_units = lambda: ["asr-dmr-mmdvm-dmr_net.service", "asr-dmr-mmdvm-dmr_freedmr_net.service"]
        for network, unit in (("freedmr", "asr-dmr-mmdvm-dmr_freedmr_net.service"),
                              ("tgif", "asr-dmr-mmdvm-dmr_net.service"), ("", "asr-dmr-mmdvm-dmr_net.service")):
            (profile.asr_config / "config.json").write_text(json.dumps(dict(state(), netBridgeDmrNetwork=network)))
            assert recovery.recovery_units(profile) == [unit], (network, recovery.recovery_units(profile))
        print("Multiple DMR networks: pick any, switch between them, remember the choice PASS")


def native_completion_test() -> None:
    for mode in control.MODES:
        card=bridge(mode,"64189")
        card["node"]="1999"
        if mode=="m17":
            card["m17AudioQualified"]=False
        units=control.dmr_units(card) if mode=="dmr" else control.service_units(mode,card)
        for preserved in (False,True):
            active="p25" if mode!="p25" else "nxdn"
            selected=active if preserved else mode
            cards=[card]
            if preserved:
                cards.insert(0,dict(bridge(active,"64189"),node="1999",manualDisconnect=True))
            cfg={"node":"641890","netBridgeMode":selected,"bridges":cards}
            record={"kind":mode,"identity":card["id"],"net":{"preserved":preserved,"activeMode":selected},
                    "services":dict.fromkeys([*units,"asterisk.service"])}
            runner=FakeRunner(mode)
            def inactive(argv,check):
                runner.commands.append(argv)
                return subprocess.CompletedProcess(argv,0,"ActiveState=inactive\nUnitFileState=disabled\n","")
            if preserved or mode=="m17":
                evidence=control.complete_native_install(record,cfg,inactive)
                assert evidence["inactive"] and evidence["verified"]
                assert all(argv[1]=="show" for argv in runner.commands)
                def unsafe(argv,check):
                    return subprocess.CompletedProcess(argv,0,"ActiveState=active\nUnitFileState=enabled\n","")
                rejected(control.complete_native_install,record,cfg,unsafe)
            else:
                result=control.complete_native_install(record,cfg,runner)
                assert result["verified"] and not result["inactive"]
                assert runner.transport_linked == (mode != "dmr")
                if mode == "dmr":
                    assert any("--verify-static-access" in argv for argv in runner.commands)
                    assert not any("--connect" in argv for argv in runner.commands)
                assert not any("disable" in argv or "--disconnect" in argv or ("ilink 11" in argv[-1] and mode != "dmr")
                               or "--sync-custom-hosts" in argv or "restart" in argv for argv in runner.commands)
                assert runner.reload_count==1
                assert control.complete_native_install(record,cfg,runner)["verified"]
                assert runner.transport_linked == (mode != "dmr")
            rejected(control.complete_native_install,dict(record,services={"sshd.service":None}),cfg,runner)
            rejected(control.complete_native_install,record,dict(cfg,netBridgeMode="bogus"),runner)
    print("Native Net completion: five modes, preserved/first selection, idempotent resume, safe M17 gate PASS")


def registered_dmr_handoff_test():
    lifecycle = control.load("net_handoff_test_lifecycle", "asr-bridge-lifecycle.py")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        profile, config = fixture(root)
        config["bridges"] = [b for b in config["bridges"] if b["mode"] in {"dmr", "ysf"}]
        for card in config["bridges"]:
            card["node"] = "1999"
        cards = control.net_bridges(config)
        card = cards["dmr"]
        # The real installer gives the dynamic Net DMR this reserved identity.
        card["id"] = identity = "dmr_tgif_net"
        card["managedTargetFile"] = f"/opt/allscan-reimagined-bridges/{identity}/tgif-run/net-target"
        config_path = profile.asr_config / "config.json"
        config_path.write_text(json.dumps(config))
        rpt = profile.asterisk_config / "rpt.conf"
        creation = "a" * 32
        text = control.unified_rpt("[nodes]\n[unrelated]\nkeep=yes\n", cards, "dmr", 4574)
        text = text.replace(f"{control.m17.MANAGED_PREFIX}BEGIN {identity}", f"; BEGIN ASR BRIDGE {identity} {creation}")
        text = text.replace(f"{control.m17.MANAGED_PREFIX}END {identity}", f"; END ASR BRIDGE {identity} {creation}")
        rpt.write_text(text)
        block = lifecycle.marked_block(rpt, identity, creation, require_root=False)[1]
        manifests = root / "manifests"
        manifests.mkdir()
        path = manifests / f"{identity}.json"
        owned = f"/opt/allscan-reimagined-bridges/{identity}"
        manifest = {"schema":1,"ownership":"asr","createdBy":lifecycle.CREATED_BY,
                    "creationId":creation,"createdAt":1786500000,"bridgeId":identity,
                    "mode":"dmr","role":"net","mainNode":"641890","bridgeNode":"1999",
                    "asteriskBlocks":[{"path":str(lifecycle.RPT_PATH),"marker":identity,
                        "creationId":creation,"sha256":hashlib.sha256("".join(block).encode()).hexdigest()}],
                    "units":[],"ownedPaths":[{"path":owned,"kind":"directory",
                                              "marker":owned+"/.asr-bridge-owner.json"}],
                    "runtimePaths":[],"credentialEntries":[],"firewallFiles":[],
                    "listeners":[],"topics":[]}
        lifecycle.validate_manifest(manifest)
        path.write_text(json.dumps(manifest))
        path.chmod(0o600)
        def check_active():
            actual = json.loads(path.read_text())
            assert actual == manifest
            found = lifecycle.marked_block(rpt, identity, creation, require_root=False)
            assert found and hashlib.sha256("".join(found[1]).encode()).hexdigest() == manifest["asteriskBlocks"][0]["sha256"]
            assert rpt.read_text().count("[1999]") == 1
            assert "[unrelated]\nkeep=yes" in rpt.read_text()
        def select(mode, runner):
            return control.switch_mode(mode, profile, runner, manifest_root=manifests)
        assert select("dmr",FakeRunner())["ok"]
        check_active()
        assert select("ysf",FakeRunner())["ok"]
        assert lifecycle.reserved_dmr_doorway(json.loads(path.read_text()))
        assert lifecycle.marked_block(rpt,identity,creation,require_root=False) is None
        control.validate_registered_dmr_selection(profile,cards,"ysf",manifests)
        # Model interruption after rewriting the RPT and config but before
        # updating the manifest: startup must not activate contradictory state.
        inactive = path.read_bytes()
        path.write_text(json.dumps(manifest))
        rejected(control.validate_registered_dmr_selection,profile,cards,"ysf",manifests)
        path.write_bytes(inactive)
        prior=(config_path.read_bytes(),rpt.read_bytes(),path.read_bytes())
        try:
            select("dmr",FakeRunner(old_mode="ysf",fail_mode="dmr"))
        except control.ModeError:
            pass
        else:
            raise AssertionError("failed DMR activation accepted")
        assert prior==(config_path.read_bytes(),rpt.read_bytes(),path.read_bytes())
        assert select("dmr",FakeRunner(old_mode="ysf"))["ok"]
        check_active()
        # Both file and manifest preimages survive a failed handoff.
        prior=(config_path.read_bytes(),rpt.read_bytes(),path.read_bytes())
        try:
            select("ysf",FakeRunner(fail_mode="ysf"))
        except control.ModeError:
            pass
        else:
            raise AssertionError("failed switch accepted")
        assert prior==(config_path.read_bytes(),rpt.read_bytes(),path.read_bytes())
        check_active()
        # Reproduce the actual browser installer defect, which used
        # unregistered setup markers in place of exact creation markers.
        prior = rpt.read_text()
        rpt.write_text(prior.replace(f"; BEGIN ASR BRIDGE {identity} {creation}",
                                     f"{control.m17.MANAGED_PREFIX}BEGIN {identity}")
                            .replace(f"; END ASR BRIDGE {identity} {creation}",
                                     f"{control.m17.MANAGED_PREFIX}END {identity}"))
        runner=FakeRunner()
        rejected(control.validate_registered_dmr_selection,profile,cards,"dmr",manifests)
        try:
            select("dmr",runner)
        except control.ModeError:
            pass
        else:
            raise AssertionError("missing creation markers accepted")
        assert not any("disable" in cmd or "--disconnect" in cmd for cmd in runner.commands)
        rpt.write_text(prior)
        # Missing or altered immutable ownership never authorizes a switch.
        rpt.write_text(rpt.read_text().replace("beaconing = 0","beaconing = 1"))
        runner=FakeRunner()
        try:
            select("ysf",runner)
        except control.ModeError:
            pass
        else:
            raise AssertionError("tampered doorway accepted")
        assert not any("disable" in cmd or "--disconnect" in cmd for cmd in runner.commands)
        print("Registered Net DMR: same-mode ownership, reservation handoff both ways, rollback and tamper refusal PASS")


def installed_layout_mode_cycle_test():
    """Drive the installed ownership checks on standard and Docker layouts.

    The handoff test above passes its own manifest root, which skips every check
    that applies only to an installed node. Beta 8.9 broke Docker mode changes
    in exactly those checks: the Asterisk container's account owns rpt.conf.
    """
    identity, creation = "dmr_tgif_net", "b" * 32
    logical = f"/opt/allscan-reimagined-bridges/{identity}"
    originals = (control.CONTAINERIZED, control.SYSTEMCTL, control.ASTERISK, control.load,
                 control.installed_root, control.backend.load_profile)

    def scenario(containerized: bool, state: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, config = fixture(root)
            if not containerized:
                (root / "etc").mkdir()
                profile.asr_config = profile.asr_config.rename(root / "etc/allscan-reimagined")
                profile.asterisk_config = profile.asterisk_config.rename(root / "etc/asterisk")
            profile.runtime_host_root = root / "opt/allscan-reimagined-bridges"
            for item in config["bridges"]:
                item["node"] = "1999"
            cards = control.net_bridges(config)
            cards["dmr"]["id"] = identity
            cards["dmr"]["managedTargetFile"] = logical + "/tgif-run/net-target"
            config_path = profile.asr_config / "config.json"
            config_path.write_text(json.dumps(config))
            rpt = profile.asterisk_config / "rpt.conf"
            legacy = control.unified_rpt("[nodes]\n[unrelated]\nkeep=yes\n", cards, "dmr", 4574)
            registered = legacy
            for edge in ("BEGIN", "END"):
                registered = registered.replace(f"{control.m17.MANAGED_PREFIX}{edge} {identity}",
                                                f"; {edge} ASR BRIDGE {identity} {creation}")
            rpt.write_text(registered if state == "registered" else legacy)
            rpt.chmod(0o644)
            if os.geteuid() == 0:  # model the Asterisk service account
                os.chown(profile.asterisk_config, 100, 101)
                os.chown(rpt, 100, 101)

            bridge_dir = profile.runtime_host_root / identity
            (bridge_dir / "mmdvm").mkdir(parents=True)
            proxy = bridge_dir / "mmdvm/asr-tgif-dmr-proxy.py"
            proxy.write_text("installed\n"); proxy.chmod(0o750)
            unit = root / f"etc/systemd/system/asr-dmr-mmdvm-{identity}.service"
            unit.parent.mkdir(parents=True)
            owner = f"# ASR-BRIDGE-OWNER: {identity} {creation}"
            unit.write_text(owner + "\n[Unit]\n"); unit.chmod(0o644)
            lifecycle = originals[3]("net_installed_layout_lifecycle", "asr-bridge-lifecycle.py")
            marker = bridge_dir / ".asr-bridge-owner.json"
            marker.write_text(json.dumps(lifecycle.ownership_payload(identity, creation)))
            begin = f"; BEGIN ASR BRIDGE {identity} {creation}"
            end = f"; END ASR BRIDGE {identity} {creation}\n"
            block = registered[registered.index(begin):registered.index(end) + len(end)]
            blocks = [{"path": str(lifecycle.RPT_PATH), "marker": identity, "creationId": creation,
                       "sha256": hashlib.sha256(block.encode()).hexdigest()}]
            runtime = f"/run/asr-standalone-admin/{identity}"
            manifest = {
                "schema": 1, "ownership": "asr", "createdBy": lifecycle.CREATED_BY,
                "creationId": creation, "createdAt": 1786500000, "bridgeId": identity,
                "mode": "dmr", "role": "net", "mainNode": "641890", "bridgeNode": "1999",
                "asteriskBlocks": [] if state == "legacy-reserved" else blocks,
                "units": [{"name": unit.name, "unitFile": f"/etc/systemd/system/{unit.name}",
                           "sha256": lifecycle.sha256_path(unit), "ownerMarker": owner}],
                "ownedPaths": [
                    {"path": logical, "kind": "directory", "marker": logical + "/.asr-bridge-owner.json"},
                    {"path": logical + "/mmdvm/asr-tgif-dmr-proxy.py", "kind": "file",
                     "sha256": lifecycle.sha256_path(proxy)}],
                "runtimePaths": [{"path": runtime + "/capabilities.json",
                                  "marker": runtime + "/.asr-bridge-owner.json"}],
                "credentialEntries": [], "firewallFiles": [], "listeners": [], "topics": [],
            }
            lifecycle.validate_manifest(manifest)
            # An ASR update refreshes the proxy and units after registration.
            proxy.write_text("refreshed by an update\n")
            unit.write_text(owner + "\n[Unit]\n# refreshed\n")
            state_root = root / "state"
            (state_root / "owned").mkdir(parents=True)
            manifest_path = state_root / f"owned/{identity}.json"
            manifest_path.write_text(json.dumps(manifest)); manifest_path.chmod(0o600)

            def load(name, filename):
                module = originals[3](name, filename)
                if filename == "asr-bridge-lifecycle.py":
                    read = module.read_json_regular
                    module.MANIFEST_ROOT = state_root / "owned"
                    module.PENDING_ROOT = state_root / "pending"
                    module.ensure_safe_state_root = lambda path, **_: None
                    module.read_json_regular = lambda path, root_only=False: read(path)
                    module.verify_created_resources.__defaults__ = (module.RootMap(), lambda argv:
                        subprocess.CompletedProcess(argv, 0, "ActiveState=inactive\nUnitFileState=disabled\n", ""))
                return module

            def installed_root(module):
                actual = originals[4](module)
                class Sandbox(module.RootMap):
                    def path(self, original):
                        mapped = actual.path(original)
                        return mapped if root in mapped.parents else root / original.relative_to("/")
                return Sandbox(root)

            control.CONTAINERIZED = containerized
            control.load, control.installed_root = load, installed_root
            control.backend.load_profile = lambda path=None: profile if containerized else None

            selected = "dmr"
            def select(mode):
                nonlocal selected
                result = control.switch_mode(mode, profile, FakeRunner(old_mode=selected))
                assert result["ok"] and result["mode"] == mode
                selected = mode
                record = json.loads(manifest_path.read_text())
                assert (record["asteriskBlocks"] == blocks if mode == "dmr"
                        else record["asteriskBlocks"] == []), (containerized, state, mode)
                text = rpt.read_text()
                assert text.count("[1999]") == 1 and "[unrelated]\nkeep=yes" in text
                assert (block in text) == (mode == "dmr")

            def refused(mode):
                before = (rpt.read_bytes(), config_path.read_bytes(), manifest_path.read_bytes())
                runner = FakeRunner(old_mode=selected)
                rejected(control.switch_mode, mode, profile, runner)
                assert not any("disable" in cmd or "--disconnect" in cmd for cmd in runner.commands)
                assert before == (rpt.read_bytes(), config_path.read_bytes(), manifest_path.read_bytes())

            # Safety checks still refuse a world-writable or hand-edited doorway.
            rpt.chmod(0o646); refused("nxdn"); rpt.chmod(0o644)
            prior = rpt.read_text()
            rpt.write_text(prior.replace("beaconing = 0", "beaconing = 1")); refused("nxdn")
            rpt.write_text(prior)
            for mode in ("nxdn", "ysf", "p25", "m17", "dmr", "nxdn", "dmr"):
                select(mode)
            select("ysf")
            # Returning to DMR still needs its markers and protected files.
            proxy.chmod(0o777); refused("dmr"); proxy.chmod(0o750)
            unit_text = unit.read_text()
            unit.write_text("[Unit]\n"); refused("dmr"); unit.write_text(unit_text)
            select("dmr")

    try:
        for containerized in (False, True):
            for state in ("registered", "legacy", "legacy-reserved"):
                scenario(containerized, state)
    finally:
        (control.CONTAINERIZED, control.SYSTEMCTL, control.ASTERISK, control.load,
         control.installed_root, control.backend.load_profile) = originals
    lifecycle = control.load("net_owner_rule_lifecycle", "asr-bridge-lifecycle.py")
    def trusted(file_uid, directory_uid, directory_mode=0o755, allowed=True):
        return lifecycle.config_owner_is_trusted(
            SimpleNamespace(st_uid=file_uid), SimpleNamespace(st_uid=directory_uid, st_mode=directory_mode),
            allow_directory_owner=allowed)
    card = dict(bridge("dmr", "1"), id=identity)
    doorway = control.m17.upsert_node_section("[nodes]\n", identity, 1999, *control.selected_ports("dmr", card))
    assert control.pre_registration_doorway(doorway, "dmr", card)
    assert not control.pre_registration_doorway(doorway + "[1999]\n", "dmr", card)
    assert not control.pre_registration_doorway(doorway.replace("duplex = 0", "duplex = 1"), "dmr", card)
    assert trusted(0, 0) and trusted(0, 100) and trusted(100, 100, 0o775)
    assert not trusted(1000, 100) and not trusted(1000, 0)
    assert not trusted(100, 100, 0o777) and not trusted(100, 100, allowed=False)
    print("Installed Net mode cycle: standard and Docker, registered and pre-8.9 doorways, unsafe files refused PASS")


def shared_ysf_reflector_test():
    """Selecting YSF must not join a reflector a Standard bridge already uses."""
    standard = {"id": "ysf_1002", "mode": "ysf", "cardType": "standard", "node": "1002"}
    def connects(runner):
        return [cmd for cmd in runner.commands if "--connect" in cmd and "ysf_net" in cmd]
    cases = (
        ({"fixedDestination": "64189"}, True),
        ({"fixedDestination": "11111", "reflectorHost": "127.0.0.1", "reflectorPort": 42000}, True),
        ({"fixedDestination": "11111", "reflectorHost": "127.0.0.1", "reflectorPort": 42001}, False),
        ({"mode": "p25", "fixedDestination": "64189"}, False),
        ({}, False),
    )
    for change, shared in cases:
        with tempfile.TemporaryDirectory() as tmp:
            profile, config = fixture(Path(tmp))
            card = control.net_bridges(config)["ysf"]
            card.update(reflectorHost="127.0.0.1", reflectorPort=42000)
            config["bridges"].append({**standard, **change})
            path = profile.asr_config / "config.json"
            path.write_text(json.dumps(config))
            runner = FakeRunner()
            assert control.switch_mode("ysf", profile, runner)["ok"]
            assert json.loads(path.read_text())["netBridgeMode"] == "ysf"
            assert runner.active["ysf"] and bool(connects(runner)) is not shared, change
            assert runner.transport_linked is not shared, change
            # A failed change away from YSF must not join it either.
            runner = FakeRunner(old_mode="ysf", fail_mode="nxdn")
            runner.transport_linked = True
            rejected(control.switch_mode, "nxdn", profile, runner)
            assert json.loads(path.read_text())["netBridgeMode"] == "ysf" and runner.active["ysf"]
            assert bool(connects(runner)) is not shared, change
            assert runner.transport_linked is not shared, change
    print("YSF Net selection leaves a Standard bridge's reflector alone: PASS")


def main() -> None:
    original_native_flags=(control.CONTAINERIZED,control.SYSTEMCTL,control.ASTERISK)
    try:
        control.CONTAINERIZED=False
        control.SYSTEMCTL="/usr/bin/systemctl"
        control.ASTERISK="/usr/sbin/asterisk"
        native_completion_test()
        shared_ysf_reflector_test()
    finally:
        control.CONTAINERIZED,control.SYSTEMCTL,control.ASTERISK=original_native_flags
    if control.PROFILE.is_file():
        assert control.CONTAINERIZED
        assert "asr-container-systemctl.py" in control.SYSTEMCTL
        assert "asr-container-asterisk.py" in control.ASTERISK
    original_refresh = control.backend.refresh_watch_snapshots
    refreshes = []
    control.backend.refresh_watch_snapshots = lambda profile: refreshes.append(profile)
    try:
        registered_dmr_handoff_test()
        installed_layout_mode_cycle_test()
        refreshes.clear()
        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            # Reproduce a native node where stopped DMR worker units are no
            # longer loaded and systemctl reset-failed therefore returns 1.
            runner = FakeRunner(unloaded_dmr_workers=True)
            result = control.switch_mode("ysf", profile, runner)
            assert result["ok"] and result["mode"] == "ysf" and result["node"] == 1999
            if control.CONTAINERIZED:
                assert len(refreshes) >= 3 and refreshes[0] is profile
            assert runner.transport_linked is True
            assert runner.active == {mode: mode == "ysf" for mode in control.MODES}
            assert [
                "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
                "--connect", "ysf_net", "64189", "--user", "mode-switch",
            ] in runner.commands
            disconnect = [
                command for command in runner.commands
                if command and command[0].endswith("managed-dmr-net-control")
            ]
            assert disconnect == [[
                "/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
                "--bridge", "dmr_net", "--disconnect",
            ]]
            ysf_runner = FakeRunner(old_mode="ysf")
            control.disconnect_backend("ysf", bridge("ysf", "64189"), profile, ysf_runner)
            assert ysf_runner.commands[-1] == [
                "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
                "--disconnect", "ysf_net", "--user", "mode-switch",
                "--allow-unconfirmed",
            ]
            dmr_commands = [" ".join(command) for command in runner.commands]
            assert sum(command.startswith(control.SYSTEMCTL + " disable --now") for command in dmr_commands) == 5
            assert [control.SYSTEMCTL, "disable", "--now", *reversed(control.dmr_units(bridge("dmr", "86753")))] in runner.commands
            assert [control.SYSTEMCTL, "enable", "--now", *control.service_units("ysf", bridge("ysf", "64189"))] in runner.commands
            assert set(result["phaseSeconds"]) == {"prepare_and_disconnect", "stop_all_backends", "configuration_and_transport", "start_backend", "complete_selection"}
            assert all(value >= 0 for value in result["phaseSeconds"].values())
            assert sum(" reset-failed asr-dmr-" in command for command in dmr_commands) == 4
            assert not any("urf" in command or "docker compose" in command for command in dmr_commands)
            assert not any("channel request hangup" in " ".join(command)
                           for command in runner.commands)
            updated = json.loads((profile.asr_config / "config.json").read_text())
            assert updated["netBridgeMode"] == "ysf"
            assert {item["node"] for item in updated["bridges"]} == {"1999"}
            assert [item["fixedDestination"] for item in updated["bridges"]] == [
                item["fixedDestination"] for item in original["bridges"]
            ]
            rpt = (profile.asterisk_config / "rpt.conf").read_text()
            assert rpt.count("[1999]") == 1
            assert rpt.count("1999 = radio@127.0.0.1:4574/1999,NONE") == 1
            assert all(f"[{node}]" not in rpt for node in range(1004, 1009))
            assert "controlstates = asr-bridge-controlstates" in rpt
            assert "0 = rptena,lnkena,apdis,totena,ufdis,noicd" in rpt
            # chan_usrp is host:remote:local.  For every backend, Asterisk's
            # remote port must be the backend Rx/bind port and Asterisk's local
            # port must be the backend Tx/destination port.
            for mode in control.MODES:
                rendered = control.unified_rpt("[nodes]\n", {
                    item["mode"]: item for item in original["bridges"]
                }, mode)
                backend_rx, backend_tx = control.selected_ports(
                    mode, next(item for item in original["bridges"] if item["mode"] == mode)
                )
                assert f"rxchannel = USRP/127.0.0.1:{backend_rx}:{backend_tx}" in rendered
            direct_id = next(item["id"] for item in original["bridges"] if item["mode"] == "dmr")
            direct_owned = (
                "; BEGIN ASR BRIDGE " + direct_id + " " + "a" * 32 + "\n"
                "[1999] ; Unified Net Bridge (" + direct_id + ")\n"
                "rxchannel = USRP/127.0.0.1:52000:52001\n"
                "; END ASR BRIDGE " + direct_id + " " + "a" * 32 + "\n"
            )
            rendered = control.unified_rpt(direct_owned + "[nodes]\n", {
                item["mode"]: item for item in original["bridges"]
            }, "ysf")
            assert rendered.count("[1999]") == 1
            assert "BEGIN ASR BRIDGE " + direct_id not in rendered

        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            original["netBridgeMode"] = "ysf"
            next(item for item in original["bridges"] if item["mode"] == "dmr").pop("fixedDestination")
            (profile.asr_config / "config.json").write_text(json.dumps(original, indent=2) + "\n")
            dmr_runner = FakeRunner(old_mode="ysf")
            dmr_result = control.switch_mode("dmr", profile, dmr_runner)
            assert dmr_result["ok"] and not dmr_runner.transport_linked
            assert [
                "/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
                "--bridge", "dmr_net", "--connect", "86753",
            ] not in dmr_runner.commands

        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            original["netBridgeMode"] = "ysf"
            (profile.asr_config / "config.json").write_text(json.dumps(original, indent=2) + "\n")
            m17_runner = FakeRunner(old_mode="ysf")
            m17_result = control.switch_mode("m17", profile, m17_runner)
            assert m17_result["ok"] and not m17_runner.transport_linked
            assert not any(cmd[0].endswith("m17-bridge-control") and "connect" in cmd
                           for cmd in m17_runner.commands)
            assert m17_runner.active == {mode: mode == "m17" for mode in control.MODES}

        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            original["netBridgeMode"] = "ysf"
            m17 = next(item for item in original["bridges"] if item["mode"] == "m17")
            m17.update(m17AudioQualified=False, m17QualificationState="qualifying")
            (profile.asr_config / "config.json").write_text(json.dumps(original))
            runner = FakeRunner(old_mode="ysf")
            result = control.switch_mode("m17", profile, runner)
            assert result["ok"] and runner.transport_linked
            assert [
                "/usr/local/sbin/allscan-reimagined-m17-bridge-control",
                "--bridge", "m17_net", "--user", "mode-switch", "connect",
                "--reflector", "M17-WIL", "--module", "A",
            ] in runner.commands

        with tempfile.TemporaryDirectory() as temporary:
            profile, _original = fixture(Path(temporary))
            runner = FakeRunner()
            restored = control.restore_transport(profile, runner)
            assert restored["ok"] and restored["mode"] == "dmr"
            assert restored["transportLinked"] is False
            assert runner.transport_linked is False
            assert not any(command[-1] == "rpt cmd 1999 ilink 3 641890"
                       for command in runner.commands)

        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            runner = FakeRunner()
            reset = control.reset_runtime(profile, runner)
            assert reset["ok"] and reset["reset"] and reset["mode"] == "dmr"
            assert reset["transportLinked"] is False
            assert runner.active == {mode: mode == "dmr" for mode in control.MODES}
            assert json.loads((profile.asr_config / "config.json").read_text()) == original
            assert any(command and command[0].endswith("managed-dmr-net-control")
                       for command in runner.commands)

        with tempfile.TemporaryDirectory() as temporary:
            profile, _original = fixture(Path(temporary))
            runner = FakeRunner(fail_mode="p25")
            rejected(control.switch_mode, "p25", profile, runner)
            restored = json.loads((profile.asr_config / "config.json").read_text())
            assert restored["netBridgeMode"] == "dmr"
            assert runner.active == {mode: mode == "dmr" for mode in control.MODES}
            assert [control.SYSTEMCTL, "enable", "--now", *control.dmr_units(bridge("dmr", "86753"))] in runner.commands

        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            for item in original["bridges"]:
                if item["mode"] == "m17":
                    item["m17AudioQualified"] = False
            (profile.asr_config / "config.json").write_text(
                json.dumps(original, indent=2) + "\n"
            )
            runner = FakeRunner()
            rejected(control.switch_mode, "m17", profile, runner)
            preserved = json.loads((profile.asr_config / "config.json").read_text())
            assert preserved["netBridgeMode"] == "dmr"
            assert runner.commands == []
            assert runner.active == {mode: mode == "dmr" for mode in control.MODES}

        # A failed mode switch restores the actual operator-selected DMR
        # talkgroup, not the legacy configured default.
        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            runner = FakeRunner(fail_mode="p25")
            runner.transport_linked = True
            def with_current_target(argv, check):
                if argv[0].endswith("managed-dmr-net-control") and "--status" in argv:
                    runner.commands.append(argv)
                    return subprocess.CompletedProcess(argv, 0, '{"linked":true,"currentTg":"12345"}', "")
                return runner(argv, check)
            rejected(control.switch_mode, "p25", profile, with_current_target)
            assert ["/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
                    "--bridge", "dmr_net", "--connect", "12345"] in runner.commands
            assert runner.transport_linked

        # Failed mode selection must not reconnect an explicitly disconnected M17 Net.
        with tempfile.TemporaryDirectory() as temporary:
            profile, original = fixture(Path(temporary))
            original["netBridgeMode"] = "m17"
            (profile.asr_config / "config.json").write_text(json.dumps(original))
            runner = FakeRunner(old_mode="m17", fail_mode="dmr")
            rejected(control.switch_mode, "dmr", profile, runner)
            assert not runner.transport_linked
            assert not any(cmd[0].endswith("m17-bridge-control") and "connect" in cmd
                           for cmd in runner.commands)
            assert json.loads((profile.asr_config / "config.json").read_text())["netBridgeMode"] == "m17"

        with tempfile.TemporaryDirectory() as temporary:
            profile, _original = fixture(Path(temporary))
            runner = FakeRunner()
            base = runner.__call__
            def stuck(argv, check):
                if argv[0] == control.SYSTEMCTL and argv[1] == "is-active" and argv[-1] == "asr-dmr-admin-dmr_net.service":
                    return subprocess.CompletedProcess(argv, 0, "", "")
                return base(argv, check)
            rejected(control.switch_mode, "ysf", profile, stuck)
            assert not any(cmd[0] == control.SYSTEMCTL and cmd[1] == "enable" and "ysfgateway-ysf_net.service" in cmd for cmd in runner.commands)
        systemctl = control.load("asr_net_mode_test_systemctl", "asr-container-systemctl.py")
        # Every generated batch must be accepted by the host adapter, for all
        # protocols, with no expansion of the broker-facing service-status API.
        for mode in control.MODES:
            for verb in ("start", "stop"):
                commands = control.runtime_argv(mode, bridge(mode, "12345"), verb)
                assert len(commands) == 1
                assert systemctl.allowed_runtime_operation(commands[0][1:])
        assert systemctl.allowed_runtime_operation(["enable", "--now",
            "asr-dmr-mmdvm-qa_dmr.service", "asr-dmr-admin-qa_dmr.service"])
        assert systemctl.allowed_runtime_operation(["disable", "--now",
            "p25gateway-qa_p25.service", "mmdvm-bridge-qa_p25.service", "asr-mqtt-qa_p25.service"])
        for args in (
            ["enable", "--now", "asr-dmr-mmdvm-qa_dmr.service", "asr-dmr-admin-other.service"],
            ["disable", "--now", "p25gateway-qa_p25.service", "nxdngateway-qa_p25.service"],
            ["enable", "--now", "asr-dmr-mmdvm-qa_dmr.service", "p25gateway-qa_dmr.service"],
            ["enable", "--now", "p25gateway-qa_p25.service", "asterisk.service"],
            ["enable", "--now", "p25gateway-qa_p25.service", "p25gateway-qa_p25.service"],
            ["restart", "p25gateway-qa_p25.service", "asr-mqtt-qa_p25.service"],
            ["enable", "--now", "p25gateway-qa_p25.service", "--force"],
        ):
            assert not systemctl.allowed_runtime_operation(args), args
        broker = control.load("asr_net_mode_test_broker", "asr-container-host-broker.py")
        try:
            broker.validate_control("service-status", ["enable", "--now", "asr-dmr-mmdvm-qa_dmr.service", "asr-dmr-admin-qa_dmr.service"])
        except (ValueError, RuntimeError):
            pass
        else:
            raise AssertionError("broker exposed a mutating service operation")
        rejected(control.switch_mode, "shell", SimpleNamespace())
        bad = bridge("ysf", "64189")
        bad["gatewayService"] = "sshd.service"
        rejected(control.service_units, "ysf", bad)
        rejected(control.runtime_argv, "ysf", bridge("ysf", "64189"), "exec")
        legacy = bridge("dmr", "1")
        legacy["setupPorts"]["usrp_rx"] = 39800
        rejected(control.selected_ports, "dmr", legacy)
        rewritten = control.rewrite_usrp_ini(
            "[USRP]\naddress=127.0.0.1\ntxPort=1\nrxPort=2\n\n[DV3000]\n",
            *control.core.unified_net_usrp_ports(), False,
        )
        assert "RxPort=52000" in rewritten and "TxPort=52001" in rewritten
        multi_dmr_test()
        print("unified Net Bridge mode-control self-test: PASS")
    finally:
        control.backend.refresh_watch_snapshots = original_refresh


if __name__ == "__main__":
    main()
