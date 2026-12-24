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

import os
import tempfile
import time
from pathlib import Path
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
    """FreeDMR has no talkgroup web API: the group is a static subscription the
    bridge asks for in its login options (Options=TS2=<tg>;DIAL=0).  connect()
    rewrites that line in the bridge's MMDVM template, restarts the MMDVM unit
    so it logs in with it, then points media at the group and links node 1999.
    disconnect() unlinks, clears the target and drops the subscription."""

    NETWORK, LABEL = "freedmr", "FreeDMR"
    ROLES = ("standard", "net")
    UNIT = "asr-dmr-mmdvm-{id}.service"

    def template_path(self, bridge: dict) -> Any:
        control = self.control
        bridge_id = str(bridge.get("id") or "")
        path = control.ROOT / bridge_id / "mmdvm" / "MMDVM_Bridge.ini.template"
        for parent in (control.ROOT, control.ROOT / bridge_id, path.parent):
            if parent.is_symlink():
                raise control.ControlError("unsafe FreeDMR configuration path")
        if path.is_symlink() or not path.is_file():
            raise control.ControlError("FreeDMR bridge configuration is missing; reinstall the Net Bridge")
        return path

    def read_options(self, bridge: dict) -> str:
        for line in self.template_path(bridge).read_text(encoding="utf-8").splitlines():
            if line.startswith("Options="):
                return line[len("Options="):]
        return ""

    def write_options(self, bridge: dict, options: str) -> None:
        path = self.template_path(bridge)
        lines = [line for line in path.read_text(encoding="utf-8").splitlines()
                 if not line.startswith("Options=")]
        for index, line in enumerate(lines):
            if line.startswith("Password="):
                if options:
                    lines.insert(index + 1, f"Options={options}")
                break
        else:
            raise self.control.ControlError("FreeDMR bridge configuration has no master login section")
        descriptor, temporary = tempfile.mkstemp(prefix=".mmdvm-ini.", dir=path.parent)
        try:
            os.write(descriptor, ("\n".join(lines) + "\n").encode())
            os.fchmod(descriptor, 0o640)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, path)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            Path(temporary).unlink(missing_ok=True)

    @staticmethod
    def options_for(talkgroup: int | None) -> str:
        return f"TS2={talkgroup};DIAL=0" if talkgroup else ""

    def unit_active(self, bridge: dict, runner: Any) -> bool:
        unit = self.UNIT.format(id=bridge["id"])
        return runner([self.control.SYSTEMCTL, "is-active", "--quiet", unit]).returncode == 0

    def master_logged_in(self, bridge: dict) -> bool:
        health = Path("/run") / f"asr-direct-dmr-{bridge['id']}" / "tgif-health"
        return health.is_file()

    def restart(self, bridge: dict, runner: Any) -> None:
        unit = self.UNIT.format(id=bridge["id"])
        if runner([self.control.SYSTEMCTL, "restart", unit]).returncode:
            raise self.control.ControlError("FreeDMR bridge could not be restarted")
        for _ in range(60):
            if self.unit_active(bridge, runner) and self.master_logged_in(bridge):
                return
            time.sleep(0.5)
        raise self.control.ControlError("FreeDMR master did not accept the bridge login")

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        control = self.control
        control.verify_owner(config, bridge, runner)
        self.template_path(bridge)
        if not self.master_logged_in(bridge):
            raise control.ControlError("FreeDMR master has not accepted the bridge login yet")

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        control = self.control
        talkgroup = control.read_target(path)
        error = ""
        ready = False
        try:
            control.verify_owner(config, bridge, runner)
            ready = True
        except control.ControlError as exc:
            error = str(exc)
        try:
            allstar = control.direct_linked(str(config["node"]), runner)
        except control.ControlError as exc:
            allstar = False
            error = error or str(exc)
        try:
            subscribed = talkgroup is not None and self.read_options(bridge) == self.options_for(talkgroup)
        except control.ControlError as exc:
            subscribed = False
            error = error or str(exc)
        logged_in = self.master_logged_in(bridge)
        digital = bool(talkgroup is not None and ready and subscribed and logged_in)
        result = {
            "ok": True, "bridgeId": bridge["id"], "currentTg": str(talkgroup or ""),
            "linked": digital and allstar, "digitalLinked": digital, "allstarLinked": allstar,
            "ready": ready, "staticControlConfigured": True,
            "staticMembershipConfirmed": subscribed and logged_in,
            "remoteDisconnectPending": False,
        }
        if error:
            result["error"] = error
        return result

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        control = self.control
        control.verify_owner(config, bridge, runner)
        old_target = control.read_target(path)
        old_options = self.read_options(bridge)
        try:
            self.write_options(bridge, self.options_for(talkgroup))
            self.restart(bridge, runner)
            control.write_target(path, talkgroup)
            control.set_direct_link(str(config["node"]), True, runner)
        except Exception:
            try:
                self.write_options(bridge, old_options)
                self.restart(bridge, runner)
            except control.ControlError:
                pass
            if old_target is None:
                path.unlink(missing_ok=True)
            else:
                control.write_target(path, old_target)
            raise
        result = self.status(config, bridge, path, runner)
        if not result["linked"]:
            raise control.ControlError("FreeDMR group and AllStar link were not both confirmed")
        return result

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        control = self.control
        errors = []
        path.unlink(missing_ok=True)  # media stops first
        try:
            control.set_direct_link(str(config["node"]), False, runner)
        except control.ControlError as exc:
            errors.append(exc)
        try:
            if self.read_options(bridge):
                self.write_options(bridge, "")
                self.restart(bridge, runner)
        except control.ControlError as exc:
            errors.append(exc)
        try:
            result = self.status(config, bridge, path, runner)
        except control.ControlError as exc:
            errors.append(exc)
            result = {}
        if result.get("allstarLinked") or result.get("currentTg"):
            errors.append(control.ControlError("FreeDMR disconnect was not confirmed"))
        if errors:
            raise control.ControlError("; ".join(dict.fromkeys(str(e) for e in errors)))
        result.update({"linked": False, "digitalLinked": False})
        return result


# ---- dmrplus -------------------------------------------------------------
class DMRPlus(NetworkAdapter):
    NETWORK, LABEL = "dmrplus", "DMR+"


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
