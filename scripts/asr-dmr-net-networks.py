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
    """DMR+ / IPSC2 has no talkgroup web API and no static-TG token.  The ASR proxy
    retargets outbound audio to the TG in the net-target file and the master links
    that talkgroup dynamically on the first transmission; Disconnect sends TG 4000
    (DMR+ "unlink") and unlinks the AllStar side."""
    NETWORK, LABEL = "dmrplus", "DMR+"
    ROLES = ("standard", "net")

    def _check(self, bridge: dict) -> None:
        c = self.control
        if str(bridge.get("dmrNetwork") or "").lower() != "dmrplus":
            raise c.ControlError("this Net Bridge is not set to DMR+")
        c.verified_dmr_network_id(bridge)

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        self._check(bridge)
        self.control.verify_owner(config, bridge, runner)

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        c = self.control
        talkgroup = c.read_target(path)
        error = ""
        ready = False
        try:
            self._check(bridge)
            c.verify_owner(config, bridge, runner)
            ready = True
        except c.ControlError as exc:
            error = str(exc)
        try:
            allstar = c.direct_linked(str(config["node"]), runner)
        except c.ControlError as exc:
            allstar, error = False, error or str(exc)
        pending = c.dynamic_pending_path(path)
        remote_pending = pending.exists() or pending.is_symlink()
        if remote_pending:
            error = error or "DMR+ disconnect is not confirmed; retry Disconnect"
        digital = talkgroup is not None and ready
        result = {
            "ok": True, "bridgeId": bridge["id"], "currentTg": str(talkgroup or ""),
            "linked": digital and allstar, "digitalLinked": digital,
            "allstarLinked": allstar, "ready": ready,
            "staticControlConfigured": True, "staticMembershipConfirmed": digital,
            "remoteDisconnectPending": remote_pending,
        }
        if error:
            result["error"] = error
        return result

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        c = self.control
        self.verify_access(config, bridge, runner)
        pending = c.dynamic_pending_path(path)
        if pending.exists() or pending.is_symlink():
            raise c.ControlError("Previous DMR+ disconnect is not confirmed; retry Disconnect before connecting")
        old = c.read_target(path)
        c.write_target(path, talkgroup)
        try:
            c.set_direct_link(str(config["node"]), True, runner)
        except Exception:
            if old is None:
                path.unlink(missing_ok=True)
            else:
                c.write_target(path, old)
            raise
        result = self.status(config, bridge, path, runner)
        if not result["linked"]:
            raise c.ControlError("DMR+ target and AllStar transport were not both confirmed")
        return result

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        c = self.control
        errors = []
        pending = c.dynamic_pending_path(path)
        c.write_dynamic_pending(pending)
        try:
            self.verify_access(config, bridge, runner)
            c.signal_dynamic_disconnect(bridge, path)
            pending.unlink(missing_ok=True)
        except c.ControlError as exc:
            errors.append(str(exc).replace("TGIF", "DMR+"))
        path.unlink(missing_ok=True)
        c.set_direct_link(str(config["node"]), False, runner)
        result = self.status(config, bridge, path, runner)
        if result["allstarLinked"] or result["currentTg"]:
            raise c.ControlError("DMR+ disconnect was not confirmed")
        result.update({"linked": False, "digitalLinked": False})
        if errors:
            raise c.ControlError("; ".join(dict.fromkeys(errors)))
        return result


# ---- systemx -------------------------------------------------------------
class SystemX(NetworkAdapter):
    NETWORK, LABEL = "systemx", "System X"


# ---- amcomm --------------------------------------------------------------
class AmComm(NetworkAdapter):
    NETWORK, LABEL = "amcomm", "AmComm"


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
