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
    if "net" in cls.ROLES:  # finished adapters are tested in their own section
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
_fd.master_logged_in = lambda b: True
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
# systemx:
# amcomm:
# vkdmr:
# custom:

print("DMR Net Bridge network adapters: registry and dispatch PASS")
