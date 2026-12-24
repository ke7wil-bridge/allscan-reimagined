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
# custom:

print("DMR Net Bridge network adapters: registry and dispatch PASS")
