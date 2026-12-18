#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "setup_m17", HERE / "asr-bridge-setup-m17.py"
)
assert spec and spec.loader
m17 = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m17
spec.loader.exec_module(m17)


def write(path: Path, content: str, mode: int = 0o640) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


def fake_root(root: Path) -> None:
    write(root / "etc/os-release", "ID=debian\n")
    write(root / "etc/allscan-reimagined/config.json",
          json.dumps({"node": "641890", "bridges": []}) + "\n")
    write(root / "etc/asterisk/rpt.conf",
          "[general]\nnode_lookup_method=both\n\n[nodes]\n"
          "641890 = radio@127.0.0.1/641890,NONE\n\n"
          "[node-main](!)\nrxchannel = Local/pseudo\n"
          "[641890](node-main)\nrxchannel = Local/pseudo\n")
    write(root / "etc/asterisk/modules.conf", "load = app_rpt.so\n")
    write(root / "usr/local/sbin/allscan-reimagined-m17-bridge-control",
          "#!/bin/sh\nexit 0\n", 0o755)
    write(root / "usr/local/sbin/allscan-reimagined-m17-usrp-connector",
          "#!/bin/sh\nexit 0\n", 0o755)
    write(root / "etc/systemd/system/allscan-reimagined-m17-bridge@.service",
          "[Service]\nExecStart=/usr/local/sbin/allscan-reimagined-m17-usrp-connector\n")
    write(root / "usr/lib/asterisk/modules/chan_usrp.so", "test\n")


def digest_files(root: Path) -> dict[str, str]:
    result = {}
    for logical in (m17.CONFIG_PATH, m17.RPT_PATH, m17.MODULES_PATH):
        path = m17.rooted(root, logical)
        result[logical] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def expect_error(callable_value, phrase: str) -> None:
    try:
        callable_value()
        raise AssertionError(f"expected failure containing {phrase!r}")
    except m17.InstallError as exc:
        assert phrase in str(exc), str(exc)


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        fake_root(root)
        config = root / "etc/asterisk"
        assert m17.configured_iax_port(config) == 4569
        assert m17.configured_iax_port(config, container=True) == 4572
        write(config / "iax.conf", "[general]\n#include local-iax.conf\n[peer]\nbindport=1234\n")
        write(config / "local-iax.conf", "bindport = 4574 ; custom\n")
        assert m17.configured_iax_port(config) == 4574
        assert m17.configured_iax_port(config, container=True) == 4574
        settings = m17.M17Settings("m17_test", "N0CALL", "M17-TST", "127.0.0.1", 17000, "A")
        result = m17.plan(root, settings)
        node = result["bridgeNode"]
        assert f"{node} = radio@127.0.0.1:4574/{node},NONE" in result["files"][m17.RPT_PATH]
        assert "641890 = radio@127.0.0.1/641890,NONE" in result["files"][m17.RPT_PATH]
        digital = m17.load_module("iax_test_digital", "asr-bridge-setup-digital-install.py")
        zello = m17.load_module("iax_test_zello", "asr-bridge-setup-zello.py")
        for mode in ("p25", "nxdn", "ysf"):
            request = digital.planner.DigitalSettings(mode, f"{mode}_test", "KE7WIL", 1234567, 15846, "127.0.0.1", 41400)
            plan = digital.planner.plan(root, request)
            outputs = {}
            digital.integration_files(root, plan, outputs, {"username": "test", "password": "test", "passwordHash": "$7$101$offline-test-hash"})
            node = plan["bridgeNode"]
            assert f"{node} = radio@127.0.0.1:4574/{node},NONE" in outputs[digital.planner.RPT][0].decode()
            assert plan["iaxBindPort"] == 4574
        request = zello.ZelloSettings("zello_test", "fixture", "fixture", "fixture")
        plan = zello.plan(root, request, require_compose=False)
        rendered = zello.integration_files(root, plan)[zello.RPT][0].decode()
        node = plan["bridgeNode"]
        assert f"{node} = radio@127.0.0.1:4574/{node},NONE" in rendered
        entry = next(b for b in json.loads(zello.integration_files(root, plan)[zello.CONFIG][0])["bridges"]
                     if b.get("id") == "zello_test")
        assert entry["fixedBridgeRecovery"] is True, "fresh Zello install must restore its hub link after reboot"
        config_file = root / "etc/allscan-reimagined/config.json"
        original_config = config_file.read_text(encoding="utf-8")
        saved = json.loads(original_config)
        saved.setdefault("bridges", []).append({**entry, "fixedBridgeRecovery": False})
        config_file.write_text(json.dumps(saved), encoding="utf-8")
        record = root / "var/lib/allscan-reimagined/bridge-setup/installations/zello_test.json"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text("{}", encoding="utf-8")
        replan = zello.plan(root, request, require_compose=False)
        kept = next(b for b in json.loads(zello.integration_files(root, replan)[zello.CONFIG][0])["bridges"]
                    if b.get("id") == "zello_test")
        assert kept["fixedBridgeRecovery"] is False, "reinstall must keep an administrator's explicit recovery choice"
        config_file.write_text(original_config, encoding="utf-8")
        record.unlink()
        write(config / "local-iax.conf", "bindport=4575\n")
        assert zello.plan(root, request, require_compose=False)["digest"] != plan["digest"]
        try:
            zello.integration_files(root, plan)
        except RuntimeError as exc:
            assert "changed since provisioning preview" in str(exc)
        else:
            raise AssertionError("stale IAX plan accepted")
        old = "[nodes]\n1001 = radio@127.0.0.1:4569/1001,NONE\n1002 = radio@127.0.0.1:4569/1002,NONE\n"
        repaired = m17.insert_nodes_mapping(old, 1001, 4574)
        assert "1001 = radio@127.0.0.1:4574/1001,NONE" in repaired
        assert "1002 = radio@127.0.0.1:4569/1002,NONE" in repaired
        for invalid in ("0", "65536", "bad", "4574\nbindport=4575"):
            write(config / "local-iax.conf", "bindport=" + invalid + "\n")
            expect_error(lambda: m17.configured_iax_port(config), "IAX bindport")
        write(config / "local-iax.conf", "#include iax.conf\n")
        expect_error(lambda: m17.configured_iax_port(config), "include limit")
        (config / "local-iax.conf").unlink()
        (config / "local-iax.conf").symlink_to(config / "rpt.conf")
        expect_error(lambda: m17.configured_iax_port(config), "symbolic link")
    print("IAX bindport defaults/custom/include/invalid/preservation: PASS")

    # #117: adding USRP must never rewrite an unrelated EchoLink module
    # directive, whether it is explicitly loaded or disabled by the operator.
    for echolink_line in ('load = chan_echolink.so', 'noload = chan_echolink.so'):
        original = f'[modules]\n{echolink_line}\nnoload = chan_usrp.so\n'
        updated = m17.ensure_usrp_module(original)
        assert echolink_line in updated.splitlines(), updated
        assert updated.count(echolink_line) == 1
        assert 'load = chan_usrp.so' in updated
        assert 'noload = chan_usrp.so' not in updated
        assert m17.ensure_usrp_module(updated) == updated

    migrated_states = m17.ensure_bridge_control_states(
        "[asr-bridge-controlstates]\n"
        "0 = rptena,lnkena,apdis,totena,ufdis,noice\n"
    )
    assert "ufdis,noicd" in migrated_states and "ufdis,noice" not in migrated_states
    reapply = (HERE / "asr-reapply.sh").read_text(encoding="utf-8")
    assert "asr-bridge-setup-core.py asr-bridge-setup-m17.py asr-bridge-setup-helper.py" in reapply
    assert reapply.count("asr-bridge-setup-helper.py m17-plan") == 1
    assert reapply.count("asr-bridge-setup-helper.py m17-install") == 1

    settings = m17.M17Settings(
        bridge_id="m17_test", callsign="N0CALL",
        reflector="M17-TST", host="127.0.0.1", port=17000,
        module="A", title="Test M17 Bridge",
    )

    entry = m17.bridge_entry(settings, 1006, (17000, 17001, 17002))
    assert entry["fixedBridgeRecovery"] is True
    for old, expected in ((False, False), (True, True), (None, True)):
        previous = {"id": "m17_test", "mode": "m17", "node": "1006"}
        if old is not None:
            previous["fixedBridgeRecovery"] = old
        updated = m17.update_config({"bridges": [previous]}, dict(entry))
        assert updated["bridges"][0]["fixedBridgeRecovery"] is expected
    held = {"id": "m17_test", "mode": "m17", "node": "1006", "manualDisconnect": True}
    assert m17.update_config({"bridges": [held]}, dict(entry))["bridges"][0]["manualDisconnect"] is True
    assert "manualDisconnect" not in m17.update_config({"bridges": [{**held, "node": "1007"}]}, dict(entry))["bridges"][0]
    net_entry_for_update = m17.bridge_entry(
        m17.M17Settings(**{**settings.__dict__, "card_type": "m17_net"}),
        1999, (17000, 52000, 52001),
    )
    assert m17.update_config({"bridges": [{"id": "m17_test", "mode": "m17", "fixedBridgeRecovery": True}]},
                             net_entry_for_update)["bridges"][0]["fixedBridgeRecovery"] is False

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fake_root(root)
        net_settings = m17.M17Settings(**{**settings.__dict__, "bridge_id": "m17_net_test", "card_type": "m17_net"})
        net_plan = m17.plan(root, net_settings)
        net_config = json.loads(net_plan["files"][m17.CONFIG_PATH])
        net_entry = next(item for item in net_config["bridges"] if item["id"] == "m17_net_test")
        assert net_entry["cardType"] == "m17_net"
        assert net_plan["bridgeNode"] == 1999 and net_entry["node"] == "1999"
        assert net_entry["allowTune"] is True
        assert net_entry["m17BindAddress"] == "0.0.0.0"
        assert net_entry["m17UsrpBindAddress"] == "127.0.0.1"
        assert (net_entry["m17UsrpRxPort"], net_entry["m17UsrpTxPort"]) == (52000, 52001)
        assert (
            f"rxchannel = USRP/127.0.0.1:{net_entry['m17UsrpRxPort']}:{net_entry['m17UsrpTxPort']}"
            in net_plan["files"][m17.RPT_PATH]
        )
        assert "controlstates = asr-bridge-controlstates" in net_plan["files"][m17.RPT_PATH]
        assert "0 = rptena,lnkena,apdis,totena,ufdis,noicd" in net_plan["files"][m17.RPT_PATH]
        assert "[1999] ; Unified Net Bridge (m17_net_test)" in net_plan["files"][m17.RPT_PATH]
        assert net_entry["approvedDestinations"] == [{
            "reflector": "M17-TST", "host": "127.0.0.1", "port": 17000,
            "module": "A", "encrypted": False,
        }]
        assert m17.find_existing_bridge(
            m17.read_json(m17.rooted(root, m17.CONFIG_PATH)), "m17_test"
        ) is None

        install_plan = m17.plan(root, settings)
        assert install_plan["bridgeNode"] == 1001
        assert install_plan["changed"] == [
            m17.CONFIG_PATH, m17.RPT_PATH, m17.MODULES_PATH
        ]
        assert install_plan["ports"]["usrpRx"] == install_plan["ports"]["m17"] + 1
        assert "Setup" not in json.dumps(install_plan)

        before = digest_files(root)
        result = m17.install(root, settings, expected_digest=install_plan["digest"])
        assert result["ok"] and result["qualificationRequired"]
        committed = Path(result["committed"])
        assert committed.is_file()
        assert json.loads(committed.read_text())["bridgeId"] == "m17_test"
        m17.verify(root, m17.plan(root, settings))
        installed = digest_files(root)
        assert installed != before
        config = m17.read_json(m17.rooted(root, m17.CONFIG_PATH))
        bridge = m17.find_existing_bridge(config, "m17_test")
        assert bridge and bridge["m17AudioQualified"] is False
        assert bridge["m17QualificationState"] == "not_qualified"

        repeat = m17.install(root, settings)
        assert repeat["changed"] == []
        assert digest_files(root) == installed

        stale = Path(tmp) / "stale"
        fake_root(stale)
        stale_before = digest_files(stale)
        expect_error(
            lambda: m17.install(stale, settings, expected_digest="0" * 64),
            "plan changed",
        )
        assert digest_files(stale) == stale_before

        clean = Path(tmp) / "rollback"
        fake_root(clean)
        rollback_before = digest_files(clean)
        expect_error(lambda: m17.install(clean, settings, fail_after=2),
                     "injected apply failure")
        assert digest_files(clean) == rollback_before
        assert m17.find_existing_bridge(
            m17.read_json(m17.rooted(clean, m17.CONFIG_PATH)), "m17_test"
        ) is None

        missing = Path(tmp) / "missing"
        fake_root(missing)
        (missing / "usr/lib/asterisk/modules/chan_usrp.so").unlink()
        expect_error(lambda: m17.plan(missing, settings), "chan_usrp")

        unsafe = Path(tmp) / "unsafe"
        external = Path(tmp) / "external"
        fake_root(unsafe)
        external.mkdir()
        (unsafe / "etc/allscan-reimagined/config.json").unlink()
        (unsafe / "etc/allscan-reimagined").rmdir()
        (unsafe / "etc/allscan-reimagined").symlink_to(external)
        expect_error(lambda: m17.plan(unsafe, settings), "symbolic link")

        collision = Path(tmp) / "collision"
        fake_root(collision)
        config_path = m17.rooted(collision, m17.CONFIG_PATH)
        config = m17.read_json(config_path)
        config["bridges"] = [{"id": "occupied", "mode": "ysf", "node": "1001"}]
        write(config_path, json.dumps(config) + "\n")
        collision_plan = m17.plan(collision, settings)
        assert collision_plan["bridgeNode"] == 1002

        expect_error(
            lambda: m17.plan(root, m17.M17Settings(
                bridge_id="m17_bad", callsign="bad",
                reflector="M17-TST", host="127.0.0.1", port=17000,
                module="A",
            )),
            "callsign",
        )

    print("M17 scratch installer self-test: PASS")


if __name__ == "__main__":
    main()
