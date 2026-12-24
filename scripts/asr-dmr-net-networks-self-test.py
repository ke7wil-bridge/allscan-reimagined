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
# vkdmr:
# custom:

print("DMR Net Bridge network adapters: registry and dispatch PASS")
