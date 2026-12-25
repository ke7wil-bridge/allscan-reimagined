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
# Sections below patch the control module for their own fakes. Remember the real
# functions so a section can start from a clean module (see restore_control()).
_pristine = dict(vars(control))


def restore_control() -> None:
    for name, value in _pristine.items():
        setattr(control, name, value)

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
        continue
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

# The login check is shared: a fresh health file from the bridge's session proxy.
import os, tempfile, time
with tempfile.TemporaryDirectory() as tmp:
    control.RUNTIME_DIR = Path(tmp)
    for cls in networks.ADAPTERS.values():
        adapter, item = cls(control), {"id": f"net_{cls.NETWORK}"}
        health = adapter.health_path(item)
        health.parent.mkdir()
        assert not adapter.session_up(item)
        assert f"{cls.LABEL} is not logged in" in raises(adapter.require_session, item)
        health.touch()
        assert adapter.session_up(item)
        os.utime(health, (time.time() - 60,) * 2)
        assert not adapter.session_up(item)
        # After a restart the old login's file, however fresh, does not count.
        health.touch()
        waits = []
        def login(seconds):
            assert not health.exists() or waits
            waits.append(seconds)
            if len(waits) == 10:
                health.touch()
        saved_sleep, networks.time.sleep = networks.time.sleep, login
        try:
            adapter.await_new_login(item)
            assert len(waits) == 10, waits
            networks.time.sleep = lambda seconds: None
            assert "did not accept the bridge login" in raises(adapter.await_new_login, item)
        finally:
            networks.time.sleep = saved_sleep
restore_control()

# ---- per-network sections (each network thread adds its own checks here) ----
# freedmr:
import json as _json, subprocess as _sp, tempfile as _tf
from pathlib import Path as _Path
_fd = networks.FreeDMR(control)
assert "net" in _fd.ROLES
_tmp = _Path(_tf.mkdtemp())
control.ROOT = _tmp
_bridge = {"id": "dmr_freedmr", "dmrNetwork": "freedmr"}
(_tmp / "dmr_freedmr/mmdvm").mkdir(parents=True)
_tpl = _tmp / "dmr_freedmr/mmdvm/MMDVM_Bridge.ini.template"
_tpl.write_text("[DMR Network]\nEnable=1\nPassword=__DMR_MASTER_PASSWORD__\nOptions=TS2=9;DIAL=0\nSlot2=1\n")
assert _fd.read_options(_bridge) == "TS2=9;DIAL=0"
_fd.write_options(_bridge, "TS2=3100;DIAL=0")
assert _tpl.read_text() == "[DMR Network]\nEnable=1\nPassword=__DMR_MASTER_PASSWORD__\nOptions=TS2=3100;DIAL=0\nSlot2=1\n"
_fd.write_options(_bridge, "")
assert "Options" not in _tpl.read_text() and _fd.read_options(_bridge) == ""
_fd.write_options(_bridge, "TS2=3100;DIAL=0")
# The bridge account reads this file through its group, so a rewrite must keep the group and mode.
import os as _os
from unittest import mock as _mock
_tpl.chmod(0o640)
with _mock.patch.object(_os, "fchown") as _chown:
    _fd.write_options(_bridge, "TS2=3100;DIAL=0")
assert _chown.call_args.args[1:] == (_tpl.stat().st_uid, _tpl.stat().st_gid)
assert _tpl.stat().st_mode & 0o777 == 0o640
assert _fd.options_for(None) == "" and _fd.options_for(91) == "TS2=91;DIAL=0"
# full connect/disconnect against a fake asterisk + systemctl
_H = "NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n"
_state = {"linked": False, "restarts": 0}
def _runner(argv):
    cmd = " ".join(argv)
    if "is-active" in cmd:
        return _sp.CompletedProcess(argv, 0, "", "")
    if "restart" in cmd:
        _state["restarts"] += 1
        return _sp.CompletedProcess(argv, 0, "", "")
    if "rpt lstats" in cmd:
        return _sp.CompletedProcess(argv, 0, _H + ("1999 1.2.3.4 0 OUT 00:00:01 ESTABLISHED\n" if _state["linked"] else ""), "")
    if "ilink" in cmd:
        _state["linked"] = " 3 " in cmd
        return _sp.CompletedProcess(argv, 0, "", "")
    raise AssertionError(cmd)
_fd.session_up = lambda b: True
control.RUNTIME_DIR = _tmp / "run"
control.verify_owner = lambda c, b, r=None, require_runtime=True: None
control.time.sleep = lambda s: None
_target = _tmp / "dmr_freedmr/tgif-run/net-target"
_config = {"node": "641893"}
_result = _fd.connect(_config, _bridge, _target, 3100, _runner)
assert _result["linked"] and _result["currentTg"] == "3100" and _state["restarts"] == 1
assert _fd.read_options(_bridge) == "TS2=3100;DIAL=0"
_result = _fd.disconnect(_config, _bridge, _target, _runner)
assert not _result["linked"] and not _state["linked"] and _fd.read_options(_bridge) == ""
assert not _target.exists()
# failed link restores previous state
_fd.read_options  # noqa
def _failing(argv):
    if "ilink" in " ".join(argv):
        return _sp.CompletedProcess(argv, 1, "", "")
    return _runner(argv)
raises(_fd.connect, _config, _bridge, _target, 3100, _failing)
assert not _target.exists() and _fd.read_options(_bridge) == ""
# dmrplus:
import tempfile
from pathlib import Path as _P
_plus = networks.DMRPlus(control)
_plus_login = {"up": True}
_plus.session_up = lambda b: _plus_login["up"]
assert "net" in networks.DMRPlus.ROLES
_calls = []
_linked = {"on": False}
def _run(argv):
    class R:
        returncode = 0
        stdout = ""
    r = R()
    cmd = " ".join(argv)
    if "rpt lstats" in cmd:
        _h = "NODE PEER RECONNECTS DIRECTION CONNECT TIME CONNECT STATE\n"
        r.stdout = _h + ("1999 127.0.0.1 0 OUT 00:00:01 ESTABLISHED\n" if _linked["on"] else "")
    elif "ilink 3" in cmd:
        _linked["on"] = True
    elif "ilink 11" in cmd:
        _linked["on"] = False
    elif "rpt show channels" in cmd:
        r.stdout = "rxchannel : usrp/127.0.0.1:52000:52001\n"
    _calls.append(cmd)
    return r
_cfg = {"node": "641893", "netBridgeMode": "dmr"}
_bridge = {"id": "dmrplus", "dmrNetwork": "dmrplus", "dmrId": 3100001}
control.verified_dmr_network_id = lambda b: 3100001
control.time.sleep = lambda s: None
_dir = _P(tempfile.mkdtemp())
_target = _dir / "net-target"
assert "not set to DMR+" in raises(_plus.verify_access, _cfg, {**_bridge, "dmrNetwork": "tgif"}, _run)
_plus.verify_access(_cfg, _bridge, _run)
st = _plus.status(_cfg, _bridge, _target, _run)
assert not st["linked"] and st["currentTg"] == ""
st = _plus.connect(_cfg, _bridge, _target, 91, _run)
assert st["linked"] and st["currentTg"] == "91" and _linked["on"], st
st = _plus.connect(_cfg, _bridge, _target, 3100, _run)
assert st["currentTg"] == "3100" and _target.read_text().strip() == "3100"
# Disconnect: the 4000 burst is stubbed; its receipt is confirmed by the proxy.
_sent = []
control.signal_dynamic_disconnect = lambda b, t: _sent.append(t.read_text() if t.exists() else "")
st = _plus.disconnect(_cfg, _bridge, _target, _run)
assert _sent and not _linked["on"] and st["currentTg"] == "" and not st["linked"]
assert not control.dynamic_pending_path(_target).exists()
# Nothing selected: Disconnect has nothing to end on the network and never keys it.
_sent.clear()
_plus.disconnect(_cfg, _bridge, _target, _run)
assert not _sent and not control.dynamic_pending_path(_target).exists()
# A lost login is not reported as linked, and connect refuses.
_plus.connect(_cfg, _bridge, _target, 91, _run)
_plus_login["up"] = False
st = _plus.status(_cfg, _bridge, _target, _run)
assert not st["linked"] and st["error"] == "DMR+ is not logged in", st
assert "not logged in" in raises(_plus.connect, _cfg, _bridge, _target, 92, _run)
_plus_login["up"] = True
# An unconfirmed 4000 keeps the pending marker and reports it.
def _fail(b, t):
    raise control.ControlError("TGIF dynamic disconnect transmission was not confirmed")
control.signal_dynamic_disconnect = _fail
_plus.connect(_cfg, _bridge, _target, 91, _run)
msg = raises(_plus.disconnect, _cfg, _bridge, _target, _run)
assert "DMR+" in msg and "TGIF" not in msg and not _linked["on"], msg
assert _plus.status(_cfg, _bridge, _target, _run)["remoteDisconnectPending"]
assert "Previous DMR+ disconnect" in raises(_plus.connect, _cfg, _bridge, _target, 91, _run)
# systemx:
import subprocess
import tempfile

sx = networks.SystemX(control)
sx_login = {"up": True}
sx.session_up = lambda b: sx_login["up"]
assert sx._slot_key({"dmrTimeslot": 1}) == "TS1" and sx._slot_key({}) == "TS2"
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
                  "dmrTimeslot": 2, "cardType": "dmr_net", "mode": "dmr", "dmrNetwork": "systemx"}
        config = {"node": "641893", "netBridgeMode": "dmr", "bridges": [bridge]}
        host = FakeHost()
        sx.verify_access(config, bridge, host)
        assert sx.status(config, bridge, target, host)["linked"] is False
        connected = sx.connect(config, bridge, target, 3100, host)
        assert connected["linked"] and connected["currentTg"] == "3100", connected
        assert "Options=TS2=3100\n" in template.read_text() and host.linked and host.restarts == 1
        assert oct(template.stat().st_mode & 0o777) == "0o640"
        sx_login["up"] = False
        lost = sx.status(config, bridge, target, host)
        assert not lost["linked"] and lost["error"] == "System X is not logged in", lost
        raises(sx.verify_access, config, bridge, host)
        sx_login["up"] = True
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
import tempfile
from types import SimpleNamespace
_tmp = Path(tempfile.mkdtemp())
(_tmp / "Analog_Bridge.ini").write_text("txTg = 91\n")
_calls = []
_state = {"linked": False}
_AM_BRIDGE = {"id": "dmr5", "dmrId": "3201234", "setupPorts": {"analog_rx": 40000, "usrp_rx": 52000}}
_AM_CONFIG = {"node": "641893", "netBridgeMode": "dmr"}
def _am_runner(argv):
    return SimpleNamespace(returncode=0, stdout="", stderr="")
_am = networks.AmComm(control)
_am_login = {"up": True}
_am.session_up = lambda b: _am_login["up"]
_am_saved = {n: getattr(control, n) for n in ("verify_owner", "analog_config_path", "send_tune", "direct_linked", "set_direct_link")}
assert "net" in networks.AmComm.ROLES
control.verify_owner = lambda *a, **k: None
control.analog_config_path = lambda bridge, root=None: _tmp / "Analog_Bridge.ini"
control.send_tune = lambda port, tg: _calls.append((port, tg))
control.direct_linked = lambda node, runner=None: _state["linked"]
def _am_link(node, linked, runner=None): _state["linked"] = linked
control.set_direct_link = _am_link
_target = _tmp / "net-target"
assert "DMR ID" in raises(_am.verify_access, _AM_CONFIG, {"id": "dmr5", "setupPorts": _AM_BRIDGE["setupPorts"]}, _am_runner)
_am.verify_access(_AM_CONFIG, _AM_BRIDGE, _am_runner)
assert _am.status(_AM_CONFIG, _AM_BRIDGE, _target, _am_runner)["linked"] is False
assert "invalid" in raises(_am.connect, _AM_CONFIG, _AM_BRIDGE, _target, 4000, _am_runner)
_r = _am.connect(_AM_CONFIG, _AM_BRIDGE, _target, 3100, _am_runner)
assert _r["linked"] and _r["currentTg"] == "3100" and _calls == [(40000, 3100)], (_r, _calls)
_am_login["up"] = False
assert not _am.status(_AM_CONFIG, _AM_BRIDGE, _target, _am_runner)["linked"]
assert "not logged in" in raises(_am.connect, _AM_CONFIG, _AM_BRIDGE, _target, 3101, _am_runner)
_am_login["up"] = True
_r = _am.disconnect(_AM_CONFIG, _AM_BRIDGE, _target, _am_runner)
assert not _r["linked"] and _r["currentTg"] == "" and not _target.exists()
assert _calls == [(40000, 3100)], "disconnect must not key or tune the network"
def _boom(node, linked, runner=None): raise control.ControlError("link failed")
control.set_direct_link = _boom
assert "link failed" in raises(_am.connect, _AM_CONFIG, _AM_BRIDGE, _target, 3101, _am_runner)
assert not _target.exists() and _calls[-1] == (40000, 91), _calls
control.set_direct_link = _am_link
for _n, _v in _am_saved.items():  # leave the shared control module untouched for other sections
    setattr(control, _n, _v)
# vkdmr:
import tempfile, time
from types import SimpleNamespace

vk = networks.VKDMR(control)
assert "net" in vk.ROLES and "net" in networks.ADAPTERS["vkdmr"].ROLES
raises(vk.verify_access, {}, {"dmrNetwork": "freedmr"}, None)  # wrong network refused
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    saved_runtime = control.RUNTIME_DIR
    control.RUNTIME_DIR = tmp
    bridge = {"id": "dmr_vk", "dmrNetwork": "vkdmr", "dmrId": "3201234", "dmrNetworkId": "320123401"}
    rundir = tmp / "asr-direct-dmr-dmr_vk"
    rundir.mkdir()
    target = tmp / "net-target"
    # No login health file: not logged in, verify and connect refuse.
    assert not vk.session_up(bridge)
    assert "not logged in" in raises(vk.verify_access, {}, bridge, None)
    (rundir / "tgif-health").write_text("ok")
    assert vk.session_up(bridge)
    old = time.time() - 60
    import os
    os.utime(rundir / "tgif-health", (old, old))
    assert not vk.session_up(bridge)
    os.utime(rundir / "tgif-health", None)
    # Stub the control calls that need Asterisk/systemd.
    linked = {"v": False}
    control.verify_owner = lambda *a, **k: None
    control.direct_linked = lambda *a, **k: linked["v"]
    control.set_direct_link = lambda node, on, runner=None: linked.__setitem__("v", on)
    control.signal_dynamic_disconnect = lambda b, p: control.write_target(p, 4000)
    config = {"node": "641893"}
    state = vk.connect(config, bridge, target, 91, None)
    assert state["linked"] and state["currentTg"] == "91" and linked["v"], state
    assert vk.status(config, bridge, target, None)["linked"]
    # Switching talkgroup keeps the link and updates the target.
    assert vk.connect(config, bridge, target, 92, None)["currentTg"] == "92"
    # Login lost: status reports not linked with a plain reason.
    (rundir / "tgif-health").unlink()
    lost = vk.status(config, bridge, target, None)
    assert not lost["linked"] and "not logged in" in lost["error"], lost
    raises(vk.connect, config, bridge, target, 93, None)
    assert control.read_target(target) == 92  # failed connect left target untouched
    # Disconnect clears target and unlinks, even when the master is unreachable.
    gone = vk.disconnect(config, bridge, target, None)
    assert not gone["linked"] and gone["currentTg"] == "" and not linked["v"], gone
    # A failed TG 4000 transmission is reported and keeps the pending marker.
    def failing(b, p):
        raise control.ControlError("VKDMR dynamic disconnect not confirmed")
    control.signal_dynamic_disconnect = failing
    (rundir / "tgif-health").write_text("ok")
    control.write_target(target, 91); linked["v"] = True
    assert "not confirmed" in raises(vk.disconnect, config, bridge, target, None)
    assert control.dynamic_pending_path(target).exists() and not linked["v"]
    assert "disconnect is not confirmed" in vk.status(config, bridge, target, None)["error"]
    control.RUNTIME_DIR = saved_runtime
# custom:
restore_control()
import os, tempfile, time
from pathlib import Path
custom = networks.Custom(control)
assert "net" in custom.ROLES and planner.NETWORKS["custom"]["roles"] == ("standard", "net")
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    control.RUNTIME_DIR = tmp
    (tmp / "asr-direct-dmr-adn").mkdir()
    health = tmp / "asr-direct-dmr-adn" / "tgif-health"
    target = tmp / "net-target"
    cfg = {"node": "641893", "netBridgeMode": "dmr"}
    br = {"id": "adn", "dmrNetwork": "custom", "dmrMasterHost": "master.adn.example"}
    state = {"linked": False}
    class R:
        def __init__(self, out="", rc=0): self.stdout, self.stderr, self.returncode = out, "", rc
    def runner(argv):
        cmd = " ".join(map(str, argv))
        if "rpt show channels" in cmd:
            return R("rxchannel : usrp/127.0.0.1:52000:52001\n")
        if "rpt lstats" in cmd:
            row = "1999 127.0.0.1 1 OUT 00:00:01 ESTABLISHED\n" if state["linked"] else ""
            return R("NODE      PEER                RECONNECTS  DIRECTION  CONNECT TIME        CONNECT STATE\n" + row)
        if "ilink 3" in cmd: state["linked"] = True
        if "ilink 11" in cmd: state["linked"] = False
        return R("ok")
    # No master session yet: refused with a plain message, nothing linked.
    msg = raises(custom.connect, cfg, br, target, 91, runner)
    assert "not connected to its master" in msg and not state["linked"] and not target.exists()
    health.write_text("ok")
    result = custom.connect(cfg, br, target, 91, runner)
    assert result["linked"] and result["currentTg"] == "91" and state["linked"]
    assert custom.status(cfg, br, target, runner)["linked"]
    custom.verify_access(cfg, br, runner)
    result = custom.connect(cfg, br, target, 92, runner)
    assert result["currentTg"] == "92"
    result = custom.disconnect(cfg, br, target, runner)
    assert not result["linked"] and result["currentTg"] == "" and not state["linked"] and not target.exists()
    # A stale master session is not linked.
    os.utime(health, (time.time() - 60,) * 2)
    control.write_target(target, 91)
    assert not custom.status(cfg, br, target, runner)["digitalLinked"]
    # BrandMeister hosts are refused.
    for host in ("stack.brandmeister.network", "brandmeister.network"):
        msg = raises(custom.connect, cfg, {**br, "dmrMasterHost": host}, target, 91, runner)
        assert "BrandMeister" in msg

print("DMR Net Bridge network adapters: registry and dispatch PASS")
