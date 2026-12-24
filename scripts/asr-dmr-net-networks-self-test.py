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
# dmrplus:
# systemx:
# amcomm:
# vkdmr:
# custom:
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
