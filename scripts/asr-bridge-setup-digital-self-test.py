#!/usr/bin/env python3
"""Pure plan tests; installs and audio still require disposable ASL3 testing."""
import importlib.util
import json
import math
import os
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("digital_plan_test", HERE / "asr-bridge-setup-digital.py")
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def put(root, path, text):
    target = root / path.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return target


def fail(action, text):
    try:
        action()
        raise AssertionError("accepted invalid plan")
    except module.PlanError as error:
        assert text in str(error), str(error)


def dstar_self_test():
    """D-Star (#638): plan, render and install file set, without a host."""
    import stat
    render = module.load("digital_render_dstar_test", "asr-bridge-setup-digital-render.py")
    installer = module.load("digital_install_dstar_test", "asr-bridge-setup-digital-install.py")
    source = module.load("digital_source_dstar_test", "asr-bridge-runtime-sources.py")
    described = source.describe("dstar")
    assert described["softwareVocoder"] is None
    assert {"libcurl4-openssl-dev", "libboost-dev"} <= set(described["gateway"]["buildPackages"])
    assert described["gateway"]["commit"] == "0c1dbb5bd473f3e8f2380d13a6f2592a0844f046"
    assert "libcurl4" in source.runtime_packages_for_release({"ID": "debian", "VERSION_ID": "12"}, "dstar")
    assert "libcurl4t64" in source.runtime_packages_for_release({"ID": "debian", "VERSION_ID": "13"}, "dstar")
    assert not any("curl" in name for name in source.runtime_packages_for_release({"ID": "debian", "VERSION_ID": "12"}, "ysf"))
    assert source.describe("ysf")["softwareVocoder"] is not None
    stick = "/dev/serial/by-id/usb-FTDI_FT230X_Basic_UART_DT04SBYM-if00-port0"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        put(root, "/etc/os-release", "ID=debian\n")
        config = put(root, module.CONFIG, json.dumps({"node": "641890", "bridges": []}) + "\n")
        put(root, module.RPT, "[nodes]\n641890 = radio@127.0.0.1/641890,NONE\n[641890]\n")
        put(root, module.MODULES, "load = app_rpt.so\n")
        settings = module.DigitalSettings("dstar", "dstar_test", "ke7wil", 0, 0, "xlx307.example.net", 0,
                                          reflector_name="xlx307", reflector_module="c",
                                          ambe_device=stick)
        plan = module.plan(root, settings)
        chosen = plan["settings"]
        assert (chosen["callsign"], chosen["dstar_module"], chosen["reflector_name"],
                chosen["reflector_module"], chosen["reflector_port"]) == ("KE7WIL", "B", "XLX307", "C", 30051)
        assert plan["bridgeNode"] == 1001 and plan == module.plan(root, settings)
        assert plan["services"] == ["dstargateway-dstar_test.service", "mmdvm-bridge-dstar_test.service",
                                    "analog-bridge-dstar_test.service", "asr-ambe-dstar_test.service"]
        assert plan["resources"]["gateway"] == "/opt/DStarGateway_dstar_test/dstargateway.cfg"
        assert "emulator" not in plan["resources"] and plan["sources"]["softwareVocoder"] is None
        for family, port in (("XRF757", 30001), ("DCS006", 30051), ("REF030", 20001)):
            assert module.plan(root, replace(settings, reflector_name=family))["settings"]["reflector_port"] == port
        for change, text in (
                ({"callsign": "KE7WILXX"}, "callsign"), ({"callsign": "NOCALL"}, "callsign"),
                ({"dstar_module": "G"}, "module"), ({"dstar_module": "BB"}, "module"),
                ({"reflector_name": "M17-WIL"}, "reflector"), ({"reflector_name": "XLX30"}, "reflector"),
                ({"reflector_module": ""}, "reflector module"), ({"reflector_module": "1"}, "reflector module"),
                ({"reflector_port": 42000}, "port 30051"), ({"reflector_host": "bad host"}, "host"),
                ({"ambe_device": "/dev/ttyS0"}, "AMBE stick"),
                ({"ambe_device": "/dev/serial/by-id/../../sda"}, "AMBE stick"),
                ({"ambe_speed": "115200"}, "speed"), ({"bridge_role": "net"}, "Net Bridge"),
                ({"digital_to_asl_gain_db": 13}, "gain")):
            fail(lambda change=change: module.plan(root, replace(settings, **change)), text)
        fail(lambda: module.plan(root, module.DigitalSettings("ysf", "ysf_x", "KE7WIL", 1234567, 15846,
                                                               "127.0.0.1", 42000, ambe_device=stick)),
             "only valid for D-Star")
        # One D-Star bridge per node, one bridge per stick, fixed ports free.
        config.write_text(json.dumps({"node": "641890", "bridges": [
            {"id": "dstar_old", "mode": "dstar", "node": "1002"}]}) + "\n")
        fail(lambda: module.plan(root, settings), "already has a D-Star bridge")
        config.write_text(json.dumps({"node": "641890", "bridges": [
            {"id": "other", "mode": "ysf", "node": "1002", "ambeDevice": stick}]}) + "\n")
        fail(lambda: module.plan(root, settings), "one stick serves one bridge")
        config.write_text(json.dumps({"node": "641890", "bridges": []}) + "\n")
        put(root, "/proc/net/udp", "  sl  local_address rem_address st\n"
            "   0: 00000000:7531 00000000:0000 07 00000000:00000000 00:00000000 00000000 0 0 1\n")
        fail(lambda: module.plan(root, settings), "UDP port(s) 30001")
        (root / "proc/net/udp").unlink()

        gateway = render.gateway_ini(plan, Path(directory), "", "Aa" * 16)
        assert "[ircddb_1]\nenabled=false" in gateway and "[APRS]\nenabled=false" in gateway
        assert "[XLX]\nenabled=false" in gateway and "[DPlus]\nenabled=false" in gateway
        assert "reflector=XLX307 C\nreflectorAtStartup=true\nreflectorReconnect=fixed" in gateway
        assert f"hbPort={plan['ports']['gateway_rx']}" in gateway and f"port={plan['ports']['gateway_tx']}" in gateway
        assert f"[Remote]\nenabled=true\nport={plan['ports']['remote']}\npassword={'Aa' * 16}" in gateway
        assert "band=B\ncallsign=KE7WIL" in gateway and "data=/opt/DStarGateway_dstar_test/data/" in gateway
        ref_plan = module.plan(root, replace(settings, reflector_name="REF030"))
        assert "[DPlus]\nenabled=true" in render.gateway_ini(ref_plan, Path(directory), "", "Aa" * 16)
        try:
            render.gateway_ini(plan, Path(directory), "", "")
            raise AssertionError("rendered a gateway without a remote password")
        except render.RenderError:
            pass
        analog = render.analog_ini(plan)
        assert "ambeMode=DSTAR" in analog and "useEmulator=false" in analog
        assert f"[DV3000]\naddress=127.0.0.1\nrxPort={plan['ports']['emulator']}\nserial=false\n" in analog
        assert "gatewayDmrId=1\n" in analog
        hosts = render.hosts_files(plan)
        assert hosts["/opt/DStarGateway_dstar_test/data/DCS_Hosts.txt"] == "# ASR managed\nXLX307\txlx307.example.net\n"
        assert hosts["/opt/DStarGateway_dstar_test/data/DExtra_Hosts.txt"] == "# ASR managed\n"
        assert len(hosts) == 4
        units = render.service_units(plan)
        relay = units["/etc/systemd/system/asr-ambe-dstar_test.service"]
        assert f"--device {stick} --speed auto --port {plan['ports']['emulator']}" in relay
        assert "RuntimeDirectory=asr-ambe-dstar_test\n" in relay and "DevicePolicy=closed" in relay
        assert "After=mmdvm-bridge-dstar_test.service asr-ambe-dstar_test.service" in units[
            "/etc/systemd/system/analog-bridge-dstar_test.service"]
        assert "dstargateway /opt/DStarGateway_dstar_test/dstargateway.cfg" in units[
            "/etc/systemd/system/dstargateway-dstar_test.service"]
        assert "ExecStartPre=/bin/mkdir -p /var/log/mmdvm/DStarGateway_dstar_test\n" in units[
            "/etc/systemd/system/dstargateway-dstar_test.service"]

        # Installer file set from a fake verified stage (no host mutation).
        stage = root / "stage"
        for name in ("dstargateway", "Analog_Bridge", "MMDVM_Bridge", "RemoteCommand", "dvsm.macro",
                     "dvswitch.sh", "LICENCE.gateway"):
            put(stage, name, name + "\n")
        put(stage, "MMDVM_Bridge.ini.template", "".join(
            f"[{name}]\nEnable=0\n" for name in ("General", "Log", "DMR Id Lookup", "D-Star", "DMR",
                                                 "System Fusion", "P25", "NXDN", "D-Star Network",
                                                 "DMR Network", "System Fusion Network", "P25 Network",
                                                 "NXDN Network")))
        put(stage, "DVSwitch.ini.template", "[DSTAR]\naddress=0.0.0.0\ntxPort=32100\n")
        mmdvm = render.mmdvm_ini(plan, stage)
        assert "[D-Star]\nEnable=1\nModule=B" in mmdvm and "[D-Star Network]\nEnable=1" in mmdvm
        assert "[DMR]\nEnable=0" in mmdvm and "Callsign=KE7WIL" in mmdvm
        assert f"[DSTAR]\naddress=127.0.0.1\ntxPort={plan['ports']['analog_rx']}" in render.dvswitch_ini(plan, stage)
        outputs = installer.file_spec(plan, stage, {"username": "", "password": "Bb" * 16})
        assert outputs["/opt/DStarGateway_dstar_test/asr-ambe-usb-server.py"][0] == (
            HERE / "asr-ambe-usb-server.py").read_bytes()
        assert outputs["/opt/DStarGateway_dstar_test/dstargateway"][1] == 0o755
        assert outputs[plan["resources"]["gateway"]][1] == 0o600
        assert not any("md380" in path or "mosquitto" in path for path in outputs)
        installer.integration_files(root, plan, outputs)
        card = json.loads(outputs[module.CONFIG][0])["bridges"][0]
        assert (card["mode"], card["title"], card["cardType"], card["fixedDestination"]) == (
            "dstar", "D-Star Bridge", "standard", "XLX307 C")
        assert card["ambeDevice"] == stick and card["ambeService"] == "asr-ambe-dstar_test.service"
        assert card["ambeStatusPath"] == "/run/asr-ambe-dstar_test/status.json"
        assert card["dstarLogDirectory"] == "/var/log/mmdvm/DStarGateway_dstar_test"
        assert card["clientSource"] == "disabled" and "mqttHost" not in card and "emulatorService" not in card
        rpt = outputs[module.RPT][0].decode()
        assert "D-Star" not in rpt or "[1001]" in rpt
        assert installer.service_order(plan) == ["asr-ambe-dstar_test.service", "dstargateway-dstar_test.service",
                                                 "mmdvm-bridge-dstar_test.service", "analog-bridge-dstar_test.service"]
        assert stat.S_IMODE(0o755) == outputs["/opt/DStarGateway_dstar_test/asr-ambe-usb-server.py"][1]
    print("D-Star provisioning plan/render/install self-test: PASS")


def dstar_docker_self_test():
    """D-Star on a Docker install (#638): the host runs the D-Star services
    inside the Asterisk container's network namespace; the stick is on the host."""
    from types import SimpleNamespace
    stick = "/dev/serial/by-id/usb-FTDI_FT230X_Basic_UART_DT04SBYM-if00-port0"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        proc = root / "hostproc"
        (proc / "4321/net").mkdir(parents=True)
        profile = SimpleNamespace(asterisk_container="allstarlink3", host_proc=proc,
                                  asr_config=root / "asr-config")
        real_load = module.load
        backend = real_load("asr_backend_dstar_docker_test", "asr-provisioning-backend.py")
        state = {"Pid": 4321, "Running": True}
        backend.load_profile = lambda path=None: profile
        backend.docker_inspect = lambda name, runner=None: (
            {"State": dict(state)} if name == "allstarlink3" else {})
        def patched(name, filename):
            return backend if filename == "asr-provisioning-backend.py" else real_load(name, filename)
        module.load = patched
        try:
            put(root, "/etc/os-release", "ID=debian\n")
            put(root, module.CONFIG, json.dumps({"node": "641890", "bridges": []}) + "\n")
            put(root, module.RPT, "[nodes]\n641890 = radio@127.0.0.1/641890,NONE\n[641890]\n")
            put(root, module.MODULES, "load = app_rpt.so\n")
            settings = module.DigitalSettings("dstar", "dstar_test", "KE7WIL", 0, 0, "xlx307.example.net", 0,
                                              reflector_name="XLX307", reflector_module="C",
                                              ambe_device=stick)
            # A loaded container profile no longer refuses D-Star (it used to
            # say "needs a standard (non-Docker) ASL3 install").
            plan = module.plan(root, settings)
            assert plan["bridgeType"] == "dstar" and plan["services"][3] == "asr-ambe-dstar_test.service"
            # Fixed D-Star ports are checked in the Asterisk container's
            # network namespace, where DStarGateway will run.
            assert module.udp_tables(Path("/")) == [proc / "4321/net/udp", proc / "4321/net/udp6"]
            (proc / "4321/net/udp").write_text(
                "  sl  local_address rem_address st\n"
                "   0: 00000000:4E21 00000000:0000 07 00000000:00000000 00:00000000 00000000 0 0 1\n")
            assert module.udp_ports_in_use(Path("/"), module.udp_tables(Path("/"))) == {20001}
            state["Running"] = False
            fail(lambda: module.udp_tables(Path("/")), "Asterisk container is not running")
            state["Running"] = True
            # A native install (no profile) still reads the host tables.
            backend.load_profile = lambda path=None: None
            assert module.udp_tables(Path("/")) == [Path("/proc/net/udp"), Path("/proc/net/udp6")]
            backend.load_profile = lambda path=None: profile
        finally:
            module.load = real_load

        render = module.load("digital_render_dstar_docker_test", "asr-bridge-setup-digital-render.py")
        render.provisioning_backend = lambda: backend
        units = render.service_units(plan)
        netns = ("/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py"
                 f" --container allstarlink3 --proc-root {proc}")
        relay = units["/etc/systemd/system/asr-ambe-dstar_test.service"]
        gateway = units["/etc/systemd/system/dstargateway-dstar_test.service"]
        # The stick server stays root (serial device, root-owned status
        # folder) but joins the container network so Analog_Bridge reaches it.
        assert f"ExecStart={netns} -- /usr/bin/python3 " in relay and "--user" not in relay, relay
        assert "DevicePolicy=closed" in relay and "User=" not in relay
        for name in ("dstargateway", "mmdvm-bridge", "analog-bridge"):
            text = units[f"/etc/systemd/system/{name}-dstar_test.service"]
            assert f"ExecStart={netns} --user asr-bridge -- /opt/" in text and "User=" not in text, text
        assert ("ExecStartPre=/usr/bin/install -d -o asr-bridge -g asr-bridge -m 0755 "
                "/var/log/mmdvm/DStarGateway_dstar_test\n") in gateway
        render.provisioning_backend = lambda: SimpleNamespace(
            load_profile=lambda: None, systemd_exec=lambda command, user="": " ".join(command))
        native = render.service_units(plan)
        assert "ExecStartPre=/bin/mkdir -p /var/log/mmdvm/DStarGateway_dstar_test\n" in native[
            "/etc/systemd/system/dstargateway-dstar_test.service"]
        assert "netns" not in "".join(native.values())

    # Host-side pieces the Docker install path depends on.
    systemctl = module.load("dstar_docker_systemctl_test", "asr-container-systemctl.py")
    for args in (["enable", "asr-ambe-dstar_test.service"], ["restart", "dstargateway-dstar_test.service"],
                 ["is-active", "--quiet", "asr-ambe-dstar_test.service"],
                 ["disable", "--now", "dstargateway-dstar_test.service"]):
        assert systemctl.allowed_runtime_operation(args), args
    for args in (["enable", "dstargateway-../x.service"], ["restart", "asr-ambe-.service"],
                 ["enable", "--now", "dstargateway-a1.service", "asr-ambe-a1.service"]):
        assert not systemctl.allowed_runtime_operation(args), args
    broker = module.load("dstar_docker_broker_test", "asr-container-host-broker.py")
    broker.validate_control("service-status", ["show-batch", "dstargateway-dstar_test.service",
                                               "asr-ambe-dstar_test.service"])
    try:
        broker.validate_control("service-status", ["show-batch", "dstargateway-x.service", "docker.service"])
        raise AssertionError("broker accepted an unrelated unit")
    except broker.BrokerError:
        pass
    recovery = module.load("dstar_docker_recovery_test", "asr-container-bridge-recovery.py")
    record = {"bridgeType": "dstar", "bridgeId": "dstar_test", "services": plan["services"]}
    assert set(recovery.expected_units(record)) == set(plan["services"])
    assert recovery.expected_units({**record, "services": [*plan["services"], "x.service"]}) == []
    host = module.load("dstar_docker_host_install_test", "asr-container-host-install.py")
    assert "asr-ambe-usb-server.py" in host.HOST_FILES
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        serial, stage, config = root / "by-id", root / "stage", root / "asr"
        serial.mkdir(); stage.mkdir(); config.mkdir()
        profile = SimpleNamespace(asr_config=config)
        assert not host.dstar_runtime_wanted(profile, stage, serial)
        put(config, "/config.json", json.dumps({"bridges": [{"id": "d", "mode": "dstar"}]}))
        assert host.dstar_runtime_wanted(profile, stage, serial)
        (config / "config.json").unlink()
        (serial / "usb-FTDI_FT230X").touch()
        assert host.dstar_runtime_wanted(profile, stage, serial)
        (serial / "usb-FTDI_FT230X").unlink()
        (stage / "dstar").mkdir()
        assert host.dstar_runtime_wanted(profile, stage, serial)
        (stage / "dstar").rmdir()
        assert not host.dstar_runtime_wanted(profile, stage, root / "missing")
    dstar_docker_verify_authorization_self_test()
    print("D-Star Docker provisioning self-test: PASS")


def dstar_docker_verify_authorization_self_test():
    """#638: on Docker the installer's `rpt stats <new bridge node>` check goes
    through the root Asterisk adapter. Only the one bridge named in a root-owned,
    short-lived record (and already staged in config.json) may be read."""
    from types import SimpleNamespace
    adapter = module.load("dstar_docker_asterisk_test", "asr-container-asterisk.py")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        grant = root / "bridge-setup" / "asterisk-verify.json"
        config = {"node": "641890", "bridges": [
            {"id": "dstar_test", "mode": "dstar", "node": "1006", "cardType": "standard"},
            {"id": "ysf_old", "mode": "ysf", "node": "1007", "cardType": "standard"}]}
        profile = SimpleNamespace(asr_config=root / "asr")

        def loader(path):
            if path == profile.asr_config / "config.json":
                return json.loads(json.dumps(config))
            if path == grant:
                return json.loads(path.read_text())
            raise OSError("missing")

        def allowed(command, **kwargs):
            try:
                adapter.authorize_command(command, profile, loader, root / "installations",
                                          verify_grant=grant, **kwargs)
                return True
            except RuntimeError as error:
                assert "not authorized" in str(error), error
                return False

        root_adapter = {"allow_pending": True, "allow_install_verify": True}
        # Before the installer stages the grant: refused (the live #638 failure).
        assert allowed("rpt stats 641890", **root_adapter)
        assert not allowed("rpt stats 1006", **root_adapter)
        with adapter.install_verify_grant("dstar_test", 1006, grant):
            assert grant.stat().st_mode & 0o777 == 0o600
            assert allowed("rpt stats 1006", **root_adapter)
            # Unprivileged socket callers never get the install grant.
            assert not allowed("rpt stats 1006")
            assert not allowed("rpt stats 1006", allow_pending=True)
            # Only the installer's `rpt stats`; the broker's client-facing
            # asterisk-read (`lstats`) and other reads stay refused.
            assert not allowed("rpt lstats 1006", **root_adapter)
            assert not allowed("rpt show channels 1006", **root_adapter)
            # Never another node, and never link control.
            assert not allowed("rpt stats 1007", **root_adapter)
            try:
                adapter.authorize_command("rpt cmd 641890 ilink 3 1006", profile, loader,
                                          root / "installations", verify_grant=grant, **root_adapter)
                raise AssertionError("install grant authorized a link")
            except RuntimeError as error:
                assert "link pair is not authorized" in str(error)
            # Expired, or a card that does not match the staged config: refused.
            later = lambda: time.time() + adapter.INSTALL_VERIFY_TTL + 5
            assert not allowed("rpt stats 1006", now=later, **root_adapter)
            config["bridges"][0]["node"] = "1008"
            assert not allowed("rpt stats 1006", **root_adapter)
            config["bridges"][0]["node"] = "1006"
            # Real loader: a grant not owned by root is ignored.
            if os.geteuid() != 0:
                assert adapter.install_verify_node(config["bridges"], adapter.safe_root_json, grant) is None
        assert not grant.exists()
        assert not allowed("rpt stats 1006", **root_adapter)
        # A forged long-lived or malformed record is ignored.
        grant.write_text(json.dumps({"schema": 1, "bridgeId": "dstar_test", "bridgeNode": "1006",
                                     "expiresAt": int(time.time()) + 86400}))
        assert not allowed("rpt stats 1006", **root_adapter)
        grant.write_text(json.dumps({"schema": 1, "bridgeId": "dstar_test", "bridgeNode": "1006",
                                     "expiresAt": int(time.time()) + 60, "extra": 1}))
        assert not allowed("rpt stats 1006", **root_adapter)
        grant.unlink()
        for bad in (("../x", 1006), ("dstar_test", "10x6")):
            try:
                with adapter.install_verify_grant(*bad, grant):
                    pass
                raise AssertionError("invalid grant target accepted")
            except RuntimeError:
                pass

        # The installer holds the grant only around its Asterisk check, on
        # Docker only, and removes it when verification fails too.
        installer = module.load("dstar_docker_install_verify_test", "asr-bridge-setup-digital-install.py")
        plan = {"bridgeType": "dstar", "bridgeNode": 1006, "settings": {"bridge_id": "dstar_test"},
                "services": ["dstargateway-dstar_test.service", "mmdvm-bridge-dstar_test.service",
                             "analog-bridge-dstar_test.service", "asr-ambe-dstar_test.service"]}
        container = {"profile": SimpleNamespace()}
        real_grant = adapter.install_verify_grant
        fake_adapter = SimpleNamespace(
            install_verify_grant=lambda bridge, node: real_grant(bridge, node, grant))
        real_load, real_verify, real_run = installer.load, installer.verify_asterisk, installer.subprocess.run

        def load(name, filename):
            if filename == "asr-provisioning-backend.py":
                return SimpleNamespace(load_profile=lambda: container["profile"])
            assert filename == "asr-container-asterisk.py", filename
            return fake_adapter
        seen = []

        def verify(node, restart):
            seen.append((node, restart, json.loads(grant.read_text()) if grant.exists() else None))
            if container.get("fail"):
                raise installer.InstallError("Asterisk verification failed: test")
        try:
            installer.load, installer.verify_asterisk = load, verify
            installer.subprocess.run = lambda *args, **kwargs: SimpleNamespace(returncode=0)
            installer.apply_services(plan, True)
            node, restart, record = seen.pop()
            assert (node, restart) == (1006, True) and record["bridgeId"] == "dstar_test"
            assert record["bridgeNode"] == "1006" and not grant.exists()
            container["fail"] = True
            try:
                installer.apply_services(plan, True)
                raise AssertionError("verification failure was ignored")
            except installer.InstallError:
                pass
            assert seen.pop()[2] is not None and not grant.exists()
            container.update(profile=None, fail=False)
            installer.apply_services(plan, False)
            assert seen.pop() == (1006, False, None)
        finally:
            installer.load, installer.verify_asterisk, installer.subprocess.run = real_load, real_verify, real_run
    print("D-Star Docker install verification authorization self-test: PASS")


reapply = (HERE / "asr-reapply.sh").read_text(encoding="utf-8")
for script in ("asr-bridge-setup-digital.py", "asr-bridge-setup-digital-render.py",
               "asr-bridge-setup-digital-install.py", "asr-bridge-runtime-sources.py"):
    assert script in reapply
for mode in module.MODES:
    assert reapply.count(f"asr-bridge-setup-helper.py {mode}-plan") == 1
    assert reapply.count(f"asr-bridge-setup-helper.py {mode}-install") == 1

with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    put(root, "/etc/os-release", "ID=debian\n")
    config = put(root, module.CONFIG, json.dumps({"node": "641890", "bridges": []}) + "\n")
    put(root, module.RPT, "[nodes]\n641890 = radio@127.0.0.1/641890,NONE\n[641890]\n")
    put(root, module.MODULES, "load = app_rpt.so\n")
    original = {path: (root / path.lstrip("/")).read_bytes() for path in (module.CONFIG, module.RPT, module.MODULES)}
    for mode in (name for name in module.MODES if name != "dstar"):  # D-Star: below
        settings = module.DigitalSettings(mode, f"{mode}_test", "KE7WIL", 1234567,
                                          15846, "127.0.0.1", 41400)
        result = module.plan(root, settings)
        assert result["bridgeNode"] == 1001 and len(result["digest"]) == 64
        assert result["ports"]["emulator"] != result["ports"]["gateway_rx"]
        assert result == module.plan(root, settings)
        assert len(set(result["services"])) == len(result["services"])
        assert {path: (root / path.lstrip("/")).read_bytes() for path in original} == original
        for invalid in (float("nan"), float("inf"), -20.01, 12.01, True):
            fail(lambda invalid=invalid: module.plan(root, replace(settings, digital_to_asl_gain_db=invalid)), "gain")
            fail(lambda invalid=invalid: module.plan(root, replace(settings, asl_to_digital_gain_db=invalid)), "gain")
        assert module.plan(root, replace(settings, digital_to_asl_gain_db=5))["settings"]["digital_to_asl_gain_db"] == 5
        assert module.plan(root, replace(settings, asl_to_digital_gain_db=-3))["settings"]["asl_to_digital_gain_db"] == -3
        # 25 independently asymmetric gain pairs per protocol. Verify the
        # actual Analog_Bridge configuration, not merely plan persistence.
        render_spec = importlib.util.spec_from_file_location(
            f'digital_render_matrix_{mode}', HERE / 'asr-bridge-setup-digital-render.py')
        assert render_spec and render_spec.loader
        render = importlib.util.module_from_spec(render_spec)
        sys.modules[render_spec.name] = render
        render_spec.loader.exec_module(render)
        for i in range(25):
            incoming, outgoing = -20 + i * 1.25, 12 - i * 1.25
            gain_plan = module.plan(root, replace(settings,
                digital_to_asl_gain_db=incoming, asl_to_digital_gain_db=outgoing))
            ini = render.analog_ini(gain_plan)
            expected_in = 10 ** (incoming / 20)
            expected_out = 10 ** (outgoing / 20)
            assert f'usrpGain={expected_in:.4f}\n' in ini, (mode, incoming)
            assert f'tlvGain={expected_out:.4f}\n' in ini, (mode, outgoing)
            assert 'usrpAudio=AUDIO_USE_GAIN' in ini
            assert 'tlvAudio=AUDIO_USE_GAIN' in ini
            assert math.isfinite(expected_in) and math.isfinite(expected_out)
        fail(lambda: module.plan(root, replace(settings, destination=20)), "reserved")
        fail(lambda: module.plan(root, replace(settings, reflector_host="bad\nname")), "host")
        if mode == "ysf":
            fail(lambda: module.plan(root, replace(settings, destination=9999)), "reserved")
    net_p25 = module.DigitalSettings("p25", "p25_net", "KE7WIL", 3224939,
                                     64189, "127.0.0.1", 41000,
                                     bridge_role="net")
    net_plan = module.plan(root, net_p25)
    assert net_plan["bridgeNode"] == 1999
    assert (net_plan["ports"]["usrp_rx"], net_plan["ports"]["usrp_tx"]) == (52000, 52001)
    config.write_text(json.dumps({"node": "641890", "bridges": [{
        "id": "ysf_net", "mode": "ysf", "node": "1999", "cardType": "ysf_net",
    }]}) + "\n")
    assert module.plan(root, net_p25)["bridgeNode"] == 1999
    config.write_text(json.dumps({"node": "641890", "bridges": []}) + "\n")
    p25 = module.DigitalSettings("p25", "p25_test", "KE7WIL", 1234567,
                                  15846, "127.0.0.1", 41400)
    config.write_text(json.dumps({"node": "641890", "bridges": [{
        "id": "another", "mode": "nxdn", "node": "1001",
        "setupPorts": module.port_block("p25_test"),
    }]}) + "\n")
    fail(lambda: module.plan(root, p25), "port block")
    config.write_text(json.dumps({"node": "641890", "bridges": []}) + "\n")
    # Port-only HostFacts cannot prove the transport/bind-address overlap.
    # The shared endpoint guard tests exact TCP/UDP and address semantics.
    guard = module.load("asr_digital_guard_self_test", "asr-bridge-endpoint-collisions.py")
    same_number = module.port_block("p25_test")["mqtt"]
    assert not guard.collisions([
        guard.Endpoint("tcp", "listener", "tcp", "127.0.0.1", same_number),
        guard.Endpoint("udp", "listener", "udp", "127.0.0.1", same_number),
    ])
    assert guard.collisions([
        guard.Endpoint("tcp", "listener", "tcp", "127.0.0.1", same_number),
        guard.Endpoint("tcp2", "listener", "tcp", "0.0.0.0", same_number),
    ])
    gateway = root / module.plan(root, p25)["resources"]["gateway"].lstrip("/")
    gateway.parent.mkdir(parents=True)
    gateway.write_text("unmanaged\n")
    fail(lambda: module.plan(root, p25), "unmanaged")
dstar_self_test()
dstar_docker_self_test()
# The callsign must not also map to the repeater ID for D-Star: Analog_Bridge
# exits on the first reflector voice stream when the two IDs are equal (#638).
install_source = (Path(__file__).parent / "asr-bridge-setup-digital-install.py").read_text()
assert 'if mode == "dstar" else' in install_source and "can not be the same" in install_source

# Host reapply repairs a D-Star DMRIds.dat that maps the callsign to the repeater ID (#638).
import importlib.util as _ilu, os as _os, tempfile as _tf
_spec = _ilu.spec_from_file_location("hostinstall", Path(__file__).with_name("asr-container-host-install.py"))
mod = _ilu.module_from_spec(_spec); _spec.loader.exec_module(mod)
uid = _os.getuid()

with _tf.TemporaryDirectory() as d:
    f = Path(d) / "DMRIds.dat"
    f.write_text("1 KE7WIL\n101 KE7WIL\n")
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid) is True
    assert f.read_text() == "1 KE7WIL\n", f.read_text()
    assert (Path(d) / "DMRIds.dat.bak-dstar-fix").read_text() == "1 KE7WIL\n101 KE7WIL\n"
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid) is False  # already fixed, idempotent
    f.write_text("5 N0CALL\n7 OTHER\n")
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid) is False  # unrelated file untouched
    assert f.read_text() == "5 N0CALL\n7 OTHER\n"
    f.write_text("1 KE7WIL\n101 KE7WIL\n")
    assert mod.repair_dstar_dmrids(f, restart=False, owner_uid=uid + 1) is False  # not root-owned
    assert mod.repair_dstar_dmrids(Path(d) / "missing", restart=False, owner_uid=uid) is False



# The D-Star AMBE stick's FTDI latency timer is set to 1 ms and kept by a udev rule for that one stick (#638).
with _tf.TemporaryDirectory() as _d:
    _unit = Path(_d) / "asr-ambe-dstar.service"
    _rules = Path(_d) / "rules" / "90.rules"
    _unit.write_text("ExecStart=/usr/bin/python3 relay.py --device /dev/serial/by-id/usb-FTDI_FT230X_Basic_UART_DT04SBYM-if00-port0 --speed auto --port 51426\n")
    assert mod.tune_ambe_stick_latency(_unit, _rules, Path(_d) / "sys") is True
    assert _rules.read_text() == 'ACTION=="add", SUBSYSTEM=="usb-serial", DRIVER=="ftdi_sio", ATTRS{serial}=="DT04SBYM", ATTR{latency_timer}="1"\n', _rules.read_text()
    assert mod.tune_ambe_stick_latency(_unit, _rules, Path(_d) / "sys") is False  # idempotent
    _unit.write_text("ExecStart=/usr/bin/python3 relay.py --device /dev/ttyUSB0\n")
    _rules.unlink()
    assert mod.tune_ambe_stick_latency(_unit, _rules, Path(_d) / "sys") is False and not _rules.exists()  # only FTDI by-id sticks
    assert mod.tune_ambe_stick_latency(Path(_d) / "none", _rules, Path(_d) / "sys") is False
print("digital provisioning plan self-test: PASS")
