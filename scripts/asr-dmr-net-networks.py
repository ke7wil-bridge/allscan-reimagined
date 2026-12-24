#!/usr/bin/env python3
"""Per-network talkgroup control for the DMR Net Bridge (node 1999).

Every DMR network is its own Net Bridge mode ("dmr-<network>").  TGIF is the
only network with a talkgroup web API; its control lives in
asr-managed-dmr-net-control.py.  Every other network is handled here by an
adapter class with the same four operations, so each network can be built and
tested on its own.

HOW TO ADD A NETWORK (one section each; edit only your own section below):
  * Fill in the class for your network key.  ``control`` is the loaded
    asr-managed-dmr-net-control module (its helpers: ControlError, read_target,
    write_target, set_direct_link, direct_linked, verify_owner, run ...).
  * Set ROLES to include "net" only when the adapter works end to end; the
    planner in asr-bridge-setup-dmr.py reads it to allow a Net Bridge install.
  * connect()/disconnect() must leave the AllStar transport and the digital side
    in agreement and raise control.ControlError on any unconfirmed step.
  * Add tests to scripts/asr-dmr-net-networks-self-test.py (your section only).
"""
from __future__ import annotations

import re
from typing import Any


class NetworkAdapter:
    """Base adapter: a network is not usable on the Net Bridge until it overrides these."""

    NETWORK = ""
    LABEL = ""
    ROLES = ("standard",)  # add "net" when this adapter is complete

    def __init__(self, control: Any):
        self.control = control

    def unavailable(self) -> Any:
        return self.control.ControlError(
            f"{self.LABEL} talkgroup control on the Net Bridge is not available yet")

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        raise self.unavailable()

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        raise self.unavailable()

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        raise self.unavailable()

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        raise self.unavailable()


# ---- freedmr -------------------------------------------------------------
class FreeDMR(NetworkAdapter):
    NETWORK, LABEL = "freedmr", "FreeDMR"


# ---- dmrplus -------------------------------------------------------------
class DMRPlus(NetworkAdapter):
    NETWORK, LABEL = "dmrplus", "DMR+"


# ---- systemx -------------------------------------------------------------
class SystemX(NetworkAdapter):
    NETWORK, LABEL = "systemx", "System X"


# ---- amcomm --------------------------------------------------------------
class AmComm(NetworkAdapter):
    """AmComm is a plain Homebrew master with no talkgroup web API.

    A talkgroup is selected the way every DVSwitch dynamic network does it: the
    managed Analog Bridge is tuned to the talkgroup (``txTg``) and the master
    subscribes the hotspot to it when traffic is sent.  Nothing on AmComm can
    be read back, so "linked" means: Analog Bridge tuned, target file written,
    AllStar transport linked, runtime up.  Disconnect never keys the network:
    it clears the target and unlinks node 1999; the dynamic subscription ends
    on the network's own timeout."""

    NETWORK, LABEL = "amcomm", "AmComm"
    ROLES = ("standard", "net")

    def _identity(self, bridge: dict) -> None:
        if not re.fullmatch(r"[1-9][0-9]{5,8}", str(bridge.get("dmrNetworkId") or bridge.get("dmrId") or "").strip()):
            raise self.control.ControlError("AmComm DMR ID is unavailable; reinstall the DMR Net Bridge")

    def _port(self, bridge: dict) -> int:
        self._identity(bridge)
        self.control.analog_config_path(bridge)  # must exist and be a safe regular file
        return self.control.managed_ports(bridge)[0]

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        self._identity(bridge)
        self.control.verify_owner(config, bridge, runner)
        self._port(bridge)

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        control = self.control
        self._identity(bridge)
        talkgroup = control.read_target(path)
        ready, error = False, ""
        try:
            control.verify_owner(config, bridge, runner)
            self._port(bridge)
            ready = True
        except control.ControlError as exc:
            error = str(exc)
        try:
            allstar = control.direct_linked(str(config["node"]), runner)
        except control.ControlError as exc:
            allstar, error = False, error or str(exc)
        digital = talkgroup is not None and ready
        result = {
            "ok": True, "bridgeId": bridge.get("id"), "currentTg": str(talkgroup or ""),
            "linked": digital and allstar, "digitalLinked": digital, "allstarLinked": allstar,
            "ready": ready, "staticControlConfigured": True,
            "staticMembershipConfirmed": digital, "remoteDisconnectPending": False,
        }
        if error:
            result["error"] = error
        return result

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        control = self.control
        self._identity(bridge)
        if not 1 <= int(talkgroup) <= 16777215 or int(talkgroup) == control.DISCONNECT_TG:
            raise control.ControlError("AmComm: invalid talkgroup")
        control.verify_owner(config, bridge, runner)
        port = self._port(bridge)
        old = control.read_target(path)
        analog_old = control.analog_talkgroup(control.analog_config_path(bridge))
        try:
            control.send_tune(port, talkgroup)
            control.write_target(path, talkgroup)
            control.set_direct_link(str(config["node"]), True, runner)
        except Exception:
            try:
                if analog_old:
                    control.send_tune(port, analog_old)
            except control.ControlError:
                pass
            if old is None:
                path.unlink(missing_ok=True)
            else:
                control.write_target(path, old)
            raise
        result = self.status(config, bridge, path, runner)
        if not result["linked"] or result["currentTg"] != str(talkgroup):
            raise control.ControlError("AmComm target and AllStar transport were not both confirmed")
        return result

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        control = self.control
        self._identity(bridge)
        errors = []
        path.unlink(missing_ok=True)
        try:
            control.set_direct_link(str(config["node"]), False, runner)
        except control.ControlError as exc:
            errors.append(str(exc))
        result = self.status(config, bridge, path, runner)
        if result["allstarLinked"] or result["currentTg"]:
            raise control.ControlError("AmComm disconnect was not confirmed")
        result.update({"linked": False, "digitalLinked": False})
        if errors:
            raise control.ControlError("AmComm: " + "; ".join(errors))
        return result


# ---- vkdmr ---------------------------------------------------------------
class VKDMR(NetworkAdapter):
    NETWORK, LABEL = "vkdmr", "VKDMR"


# ---- custom (ADN and other masters) --------------------------------------
class Custom(NetworkAdapter):
    NETWORK, LABEL = "custom", "Custom (ADN)"


ADAPTERS = {item.NETWORK: item for item in (FreeDMR, DMRPlus, SystemX, AmComm, VKDMR, Custom)}


def adapter_for(network: str, control: Any) -> NetworkAdapter:
    """The adapter for a non-TGIF network key, or a clear ControlError."""
    cls = ADAPTERS.get(str(network or "").lower())
    if cls is None:
        raise control.ControlError(f"unsupported DMR network on the Net Bridge: {str(network)[:24]}")
    return cls(control)
