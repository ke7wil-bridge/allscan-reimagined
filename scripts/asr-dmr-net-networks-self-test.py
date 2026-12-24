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
        continue  # finished adapters are tested in their own section below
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
import tempfile
from pathlib import Path as _P
_plus = networks.DMRPlus(control)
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
# amcomm:
# vkdmr:
# custom:

print("DMR Net Bridge network adapters: registry and dispatch PASS")
