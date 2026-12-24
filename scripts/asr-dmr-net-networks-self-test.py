#!/usr/bin/env python3
"""DMR Net Bridge network adapters: every non-TGIF network has an adapter and the
control dispatches to it. Add each network's own checks in its section below."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


control = load("dmr_net_control_under_test", "asr-managed-dmr-net-control.py")
networks = load("asr_dmr_net_networks_under_test", "asr-dmr-net-networks.py")
planner = load("dmr_planner_under_test", "asr-bridge-setup-dmr.py")


def raises(function, *args) -> str:
    try:
        function(*args)
    except control.ControlError as exc:
        return str(exc)
    raise AssertionError("expected ControlError")


# Every planner network except TGIF has an adapter, and none is BrandMeister.
assert set(networks.ADAPTERS) == set(planner.NETWORKS) - {"tgif"}, networks.ADAPTERS.keys()
assert "brandmeister" not in networks.ADAPTERS
for key, cls in networks.ADAPTERS.items():
    assert cls.NETWORK == key and cls.LABEL
    if "net" in cls.ROLES:
        continue  # a finished adapter is tested in its own section below
    adapter = cls(control)
    for operation, args in (("verify_access", ({}, {}, None)), ("status", ({}, {}, None, None)),
                            ("connect", ({}, {}, None, 91, None)), ("disconnect", ({}, {}, None, None))):
        message = raises(getattr(adapter, operation), *args)
        assert cls.LABEL in message, message

# TGIF stays in the control file; others dispatch to their adapter.
assert control.network_adapter({"dmrNetwork": "tgif"}) is None
assert control.network_adapter({}) is None
assert control.network_adapter({"dmrNetwork": "freedmr"}).NETWORK == "freedmr"
raises(control.network_adapter, {"dmrNetwork": "brandmeister"})
raises(control.network_adapter, {"dmrNetwork": "nonsense"})

# ---- per-network sections (each network thread adds its own checks here) ----
# freedmr:
# dmrplus:
# systemx:
import subprocess
import tempfile

sx = networks.SystemX(control)
assert "net" in networks.SystemX.ROLES and networks.SystemX.ROLES == ("standard", "net")
TEMPLATE_BODY = (
    "[General]\nId=322493913\n\n[DMR Network]\nEnable=1\nPassword=__DMR_MASTER_PASSWORD__\n"
    "{opts}Slot1=0\nSlot2=1\nDebug=0\n[System Fusion Network]\nEnable=0\n")
text = TEMPLATE_BODY.format(opts="")
assert sx._with_target(text, "TS2", 3100) == TEMPLATE_BODY.format(opts="Options=TS2=3100\n")
assert sx._with_target(TEMPLATE_BODY.format(opts="Options=TS2=9;DIAL=0\n"), "TS2", 3100).count("Options=TS2=3100;DIAL=0\n") == 1
assert sx._with_target(TEMPLATE_BODY.format(opts="Options=TS2=3100;DIAL=0\n"), "TS2", None) == TEMPLATE_BODY.format(opts="Options=DIAL=0\n")
assert sx._with_target(TEMPLATE_BODY.format(opts="Options=TS2=3100\n"), "TS2", None) == text
assert sx._with_target(TEMPLATE_BODY.format(opts="Options=TS1=5;TS2=3100\n"), "TS2", 7) == TEMPLATE_BODY.format(opts="Options=TS2=7;TS1=5\n")
assert sx._configured_tg(TEMPLATE_BODY.format(opts="Options=TS2=3100;DIAL=0\n"), "TS2") == 3100
assert sx._configured_tg(text, "TS2") is None
raises(sx._with_target, text.replace("[DMR Network]", "[Other]"), "TS2", 5)
raises(sx._with_target, text + "Options=A=1\nOptions=B=2\n", "TS2", 5)


class FakeHost:
    """Fake systemctl and Asterisk: records restarts and keeps the 1999 link state."""

    def __init__(self, fail_link=False, fail_restart=False):
        self.linked, self.restarts, self.fail_link, self.fail_restart = False, 0, fail_link, fail_restart

    def __call__(self, argv):
        out = lambda code=0, text="": subprocess.CompletedProcess(argv, code, text, "")
        if argv[0] == control.SYSTEMCTL:
            if argv[1] == "restart":
                self.restarts += 1
                return out(1 if self.fail_restart else 0)
            return out()
        command = argv[-1]
        if command == "rpt show channels 1999":
            return out(0, "rxchannel: usrp/127.0.0.1:52000:52001\n")
        if command.startswith("rpt lstats"):
            row = "1999 127.0.0.1 0 OUT 00:00:01 ESTABLISHED\n" if self.linked else ""
            return out(0, "NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n" + row + "\n")
        if "ilink" in command:
            if not self.fail_link:
                self.linked = " ilink 3 " in command
            return out()
        raise AssertionError(argv)


with tempfile.TemporaryDirectory() as scratch:
    root = Path(scratch) / "bridges"
    (root / "dmr_sx" / "mmdvm").mkdir(parents=True)
    template = root / "dmr_sx" / "mmdvm" / "MMDVM_Bridge.ini.template"
    template.write_text(text, encoding="utf-8")
    template.chmod(0o640)
    target = Path(scratch) / "net-target"
    saved = control.ROOT, control.ASTERISK
    control.ROOT, control.ASTERISK = root, Path("/usr/sbin/asterisk")
    time_sleep = networks.time.sleep
    networks.time.sleep = control.time.sleep = lambda _seconds: None
    try:
        bridge = {"id": "dmr_sx", "dmrId": "3224939", "dmrNetworkId": "322493913", "tgifEssid": "13",
                  "timeslot": 2, "cardType": "dmr_net", "mode": "dmr", "dmrNetwork": "systemx"}
        config = {"node": "641893", "netBridgeMode": "dmr", "bridges": [bridge]}
        host = FakeHost()
        sx.verify_access(config, bridge, host)
        assert sx.status(config, bridge, target, host)["linked"] is False
        connected = sx.connect(config, bridge, target, 3100, host)
        assert connected["linked"] and connected["currentTg"] == "3100", connected
        assert "Options=TS2=3100\n" in template.read_text() and host.linked and host.restarts == 1
        assert oct(template.stat().st_mode & 0o777) == "0o640"
        # Same target again changes nothing and does not restart.
        sx.connect(config, bridge, target, 3100, host)
        assert host.restarts == 1
        # Moving to another talkgroup rewrites the one item and restarts once.
        assert sx.connect(config, bridge, target, 3101, host)["currentTg"] == "3101" and host.restarts == 2
        assert "TS2=3100" not in template.read_text()
        # A failed link rolls the template and target back to the previous talkgroup.
        failing = FakeHost(fail_link=True)
        failing.linked = False
        raises(sx.connect, config, bridge, target, 3200, failing)
        assert "TS2=3101" in template.read_text() and "3200" not in template.read_text()
        assert control.read_target(target) == 3101
        # A failed restart is refused and rolled back too.
        raises(sx.connect, config, bridge, target, 3300, FakeHost(fail_restart=True))
        assert "TS2=3101" in template.read_text() and control.read_target(target) == 3101
        # Disconnect clears both halves and confirms.
        done = sx.disconnect(config, bridge, target, host)
        assert done["linked"] is False and done["currentTg"] == "" and not host.linked
        assert "Options=" not in template.read_text() and not target.exists()
        # Disconnect still unlinks AllStar when the digital side is damaged, then reports it.
        host.linked = True
        template.unlink()
        assert "System X MMDVM configuration is unavailable" in raises(sx.disconnect, config, bridge, target, host)
        assert not host.linked
        raises(sx.connect, config, bridge, target, 4000, host)
        # Unsafe layouts are refused.
        template.write_text(text, encoding="utf-8")
        template.unlink()
        template.symlink_to(Path(scratch) / "elsewhere")
        raises(sx.verify_access, config, bridge, host)
    finally:
        control.ROOT, control.ASTERISK = saved
        networks.time.sleep = control.time.sleep = time_sleep
print("System X adapter PASS")
# amcomm:
# vkdmr:
# custom:

print("DMR Net Bridge network adapters: registry and dispatch PASS")
