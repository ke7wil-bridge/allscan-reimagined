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
import re
import stat
import subprocess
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
    NETWORK, LABEL = "freedmr", "FreeDMR"


# ---- dmrplus -------------------------------------------------------------
class DMRPlus(NetworkAdapter):
    NETWORK, LABEL = "dmrplus", "DMR+"


# ---- systemx -------------------------------------------------------------
class SystemX(NetworkAdapter):
    """System X (FreeSTAR) has no talkgroup web API.  Its master takes static
    talkgroups from the RPTO options string MMDVM_Bridge sends at login, so a
    talkgroup change rewrites the ``TS<slot>=<tg>`` item in the bridge's MMDVM
    template and restarts only that bridge's mmdvm unit.  Nothing is ever keyed."""

    NETWORK, LABEL = "systemx", "System X"
    ROLES = ("standard", "net")

    def _bridge_id(self, bridge: dict) -> str:
        bridge_id = str(bridge.get("id") or "")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", bridge_id):
            raise self.control.ControlError("invalid DMR bridge ID")
        return bridge_id

    def _unit(self, bridge: dict) -> str:
        return f"asr-dmr-mmdvm-{self._bridge_id(bridge)}.service"

    def _slot_key(self, bridge: dict) -> str:
        slot = str(bridge.get("timeslot") or 2)
        if slot not in ("1", "2"):
            raise self.control.ControlError("System X bridge timeslot is invalid; reinstall the bridge")
        return f"TS{slot}"

    def _template(self, bridge: dict) -> Path:
        control = self.control
        root = Path(control.ROOT)
        path = root / self._bridge_id(bridge) / "mmdvm" / "MMDVM_Bridge.ini.template"
        for parent in (root, root / self._bridge_id(bridge), path.parent):
            if parent.is_symlink():
                raise control.ControlError("unsafe System X MMDVM path")
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            raise control.ControlError("System X MMDVM configuration is unavailable") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise control.ControlError("unsafe System X MMDVM configuration")
        return path

    def _read(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise self.control.ControlError("System X MMDVM configuration could not be read") from exc

    def _write(self, path: Path, text: str) -> None:
        mode = stat.S_IMODE(path.lstat().st_mode)
        descriptor, temporary = tempfile.mkstemp(prefix=".mmdvm-template.", dir=path.parent)
        try:
            os.write(descriptor, text.encode("utf-8"))
            os.fchmod(descriptor, mode)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, path)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            Path(temporary).unlink(missing_ok=True)

    def _with_target(self, text: str, slot_key: str, talkgroup: int | None) -> str:
        """The template with this slot's static talkgroup set (or removed); other options stay."""
        lines = text.splitlines(keepends=True)
        indexes = [i for i, line in enumerate(lines) if line.startswith("Options=")]
        if len(indexes) > 1:
            raise self.control.ControlError("System X MMDVM configuration has duplicate Options lines")
        items = []
        if indexes:
            items = [item for item in lines[indexes[0]][len("Options="):].strip().split(";")
                     if item and not item.upper().startswith(f"{slot_key}=")]
        if talkgroup is not None:
            items.insert(0, f"{slot_key}={talkgroup}")
        new_line = f"Options={';'.join(items)}\n" if items else ""
        if indexes:
            lines[indexes[0]:indexes[0] + 1] = [new_line] if new_line else []
        elif new_line:
            # Options belongs in the [DMR Network] section, before the next section.
            start = next((i for i, line in enumerate(lines) if line.strip() == "[DMR Network]"), None)
            if start is None:
                raise self.control.ControlError("System X MMDVM configuration has no [DMR Network] section")
            end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
            password = next((i for i in range(start + 1, end) if lines[i].startswith("Password=")), None)
            if password is not None:
                end = password + 1  # same place the installer writes it
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            if end > 0 and not lines[end - 1].endswith("\n"):
                lines[end - 1] += "\n"
            lines.insert(end, new_line)
        return "".join(lines)

    def _configured_tg(self, text: str, slot_key: str) -> int | None:
        for line in text.splitlines():
            if line.startswith("Options="):
                for item in line[len("Options="):].strip().split(";"):
                    key, _, value = item.partition("=")
                    if key.upper() == slot_key and value.isdigit():
                        return int(value)
        return None

    def _restart(self, bridge: dict, runner: Any) -> None:
        control, unit = self.control, self._unit(bridge)
        try:
            result = runner([control.SYSTEMCTL, "restart", unit])
        except (OSError, subprocess.SubprocessError) as exc:
            raise control.ControlError("System X MMDVM restart failed") from exc
        if result.returncode:
            raise control.ControlError("System X MMDVM restart failed")
        for _ in range(20):
            if not runner([control.SYSTEMCTL, "is-active", "--quiet", unit]).returncode:
                return
            time.sleep(0.25)
        raise control.ControlError("System X MMDVM did not come back after the restart")

    def _unit_active(self, bridge: dict, runner: Any) -> bool:
        return not runner([self.control.SYSTEMCTL, "is-active", "--quiet", self._unit(bridge)]).returncode

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        control = self.control
        control.verified_dmr_network_id(bridge)
        template = self._template(bridge)
        text = self._read(template)
        self._with_target(text, self._slot_key(bridge), None)  # shape check only
        if not self._unit_active(bridge, runner):
            raise control.ControlError("System X MMDVM is not running")

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        control = self.control
        talkgroup = control.read_target(path)
        error = ""
        ready = False
        try:
            control.verify_owner(config, bridge, runner)
            control.verified_dmr_network_id(bridge)
            ready = True
        except control.ControlError as exc:
            error = str(exc)
        configured = None
        try:
            configured = self._configured_tg(self._read(self._template(bridge)), self._slot_key(bridge))
        except control.ControlError as exc:
            ready = False
            error = error or str(exc)
        try:
            allstar_linked = control.direct_linked(str(config["node"]), runner)
        except control.ControlError as exc:
            allstar_linked = False
            error = error or str(exc)
        confirmed = talkgroup is not None and configured == talkgroup
        digital_linked = bool(ready and confirmed)
        result = {
            "ok": True, "bridgeId": bridge["id"], "currentTg": str(talkgroup or ""),
            "linked": digital_linked and allstar_linked, "digitalLinked": digital_linked,
            "allstarLinked": allstar_linked, "ready": ready,
            "staticControlConfigured": True, "staticMembershipConfirmed": confirmed,
            "remoteDisconnectPending": talkgroup is None and configured is not None,
        }
        if talkgroup is None and configured is not None:
            error = error or "System X talkgroup removal is not confirmed; retry Disconnect"
        if error:
            result["error"] = error
        return result

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        control = self.control
        control.verify_owner(config, bridge, runner)
        control.verified_dmr_network_id(bridge)
        if not 1 <= int(talkgroup) <= 16777215 or int(talkgroup) == control.DISCONNECT_TG:
            raise control.ControlError("invalid DMR talkgroup")
        template = self._template(bridge)
        slot_key = self._slot_key(bridge)
        original = self._read(template)
        old_target = control.read_target(path)
        updated = self._with_target(original, slot_key, int(talkgroup))
        try:
            if updated != original:
                self._write(template, updated)
                self._restart(bridge, runner)
            control.write_target(path, int(talkgroup))
            control.set_direct_link(str(config["node"]), True, runner)
        except Exception:
            try:
                if updated != original:
                    self._write(template, original)
                    self._restart(bridge, runner)
            except (control.ControlError, OSError):
                pass
            if old_target is None:
                path.unlink(missing_ok=True)
            else:
                control.write_target(path, old_target)
            raise
        result = self.status(config, bridge, path, runner)
        if not result["linked"]:
            raise control.ControlError("System X target and AllStar transport were not both confirmed")
        return result

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        # Attempt both halves so a damaged side cannot leave node 1999 linked.
        control = self.control
        errors = []
        path.unlink(missing_ok=True)  # media stops first: the proxy drops traffic with no target
        try:
            template = self._template(bridge)
            slot_key = self._slot_key(bridge)
            original = self._read(template)
            updated = self._with_target(original, slot_key, None)
            if updated != original:
                self._write(template, updated)
                self._restart(bridge, runner)
        except (control.ControlError, OSError) as exc:
            errors.append(exc)
        try:
            control.set_direct_link(str(config["node"]), False, runner)
        except control.ControlError as exc:
            errors.append(exc)
        result = self.status(config, bridge, path, runner)
        if result["allstarLinked"] or result["currentTg"] or result["remoteDisconnectPending"]:
            errors.append(control.ControlError("System X disconnect was not confirmed"))
        if errors:
            raise control.ControlError("; ".join(dict.fromkeys(str(e) for e in errors)))
        result.update({"linked": False, "digitalLinked": False})
        return result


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
