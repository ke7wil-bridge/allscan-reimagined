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

    # The session proxy touches this file while the master holds the bridge's login.
    HEALTH_MAX_AGE = 15
    LOGIN_WAIT = 45  # seconds; MMDVM_Bridge itself waits about 10 before it logs in

    def health_path(self, bridge: dict) -> Path:
        return Path(self.control.RUNTIME_DIR) / f"asr-direct-dmr-{bridge.get('id')}" / "tgif-health"

    def session_up(self, bridge: dict) -> bool:
        """True while the bridge's login to the network's master is fresh."""
        try:
            return time.time() - self.health_path(bridge).lstat().st_mtime < self.HEALTH_MAX_AGE
        except OSError:
            return False

    def require_session(self, bridge: dict) -> None:
        if not self.session_up(bridge):
            raise self.control.ControlError(
                f"{self.LABEL} is not logged in. Check the node's internet connection and "
                f"the {self.LABEL} password, then try again")

    def await_new_login(self, bridge: dict) -> None:
        """After a bridge restart: the file left by the previous login proves nothing."""
        self.health_path(bridge).unlink(missing_ok=True)
        for _ in range(self.LOGIN_WAIT):
            if self.session_up(bridge):
                return
            time.sleep(1)
        raise self.control.ControlError(f"{self.LABEL} did not accept the bridge login after a restart")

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

    def restart(self, bridge: dict, runner: Any) -> None:
        unit = self.UNIT.format(id=bridge["id"])
        if runner([self.control.SYSTEMCTL, "restart", unit]).returncode:
            raise self.control.ControlError("FreeDMR bridge could not be restarted")
        self.await_new_login(bridge)
        if not self.unit_active(bridge, runner):
            raise self.control.ControlError("FreeDMR bridge stopped after a restart")

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        control = self.control
        control.verify_owner(config, bridge, runner)
        self.template_path(bridge)
        self.require_session(bridge)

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
        logged_in = self.session_up(bridge)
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
        self.require_session(bridge)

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
        session = self.session_up(bridge)
        if ready and not session:
            error = error or "DMR+ is not logged in"
        digital = talkgroup is not None and ready and session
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
        # With no talkgroup selected there is no membership to end: do not key the network.
        if c.read_target(path) is not None or pending.exists() or pending.is_symlink():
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
        slot = str(bridge.get("dmrTimeslot") or bridge.get("timeslot") or 2)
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
        self.await_new_login(bridge)
        if runner([control.SYSTEMCTL, "is-active", "--quiet", unit]).returncode:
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
        self.require_session(bridge)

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
        session = self.session_up(bridge)
        if ready and not session:
            error = error or "System X is not logged in"
        confirmed = talkgroup is not None and configured == talkgroup and session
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
        self.require_session(bridge)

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
        session = self.session_up(bridge)
        if ready and not session:
            error = error or "AmComm is not logged in"
        digital = talkgroup is not None and ready and session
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
        self.require_session(bridge)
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
    """VKDMR has no talkgroup web API.  Like any HBlink-style master it follows
    dynamic talkgroups: the session proxy (asr-tgif-dmr-proxy.py) retargets the
    node's transmissions to the talkgroup in ``net-target`` and TG 4000 ends the
    dynamic membership.  Connect therefore selects the talkgroup and links node
    1999; the master subscribes the talkgroup on the first transmission."""

    NETWORK, LABEL = "vkdmr", "VKDMR"
    ROLES = ("standard", "net")

    def require_vkdmr(self, bridge: dict) -> None:
        if str(bridge.get("dmrNetwork") or "").lower() != self.NETWORK:
            raise self.control.ControlError(
                f"{self.LABEL} Net Bridge control needs a bridge set to the {self.LABEL} network")

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        self.require_vkdmr(bridge)
        self.control.verified_dmr_network_id(bridge)
        self.require_session(bridge)

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        self.require_vkdmr(bridge)
        control = self.control
        talkgroup = control.read_target(path)
        error = ""
        try:
            control.verify_owner(config, bridge, runner)
            ready = True
        except control.ControlError as exc:
            ready, error = False, str(exc)
        try:
            control.verified_dmr_network_id(bridge)
        except control.ControlError as exc:
            ready, error = False, error or str(exc)
        try:
            allstar = control.direct_linked(str(config["node"]), runner)
        except control.ControlError as exc:
            allstar, error = False, error or str(exc)
        session = self.session_up(bridge)
        if ready and not session:
            error = error or f"{self.LABEL} is not logged in"
        pending = (control.dynamic_pending_path(path).exists()
                   or control.dynamic_pending_path(path).is_symlink())
        if pending:
            error = error or f"{self.LABEL} disconnect is not confirmed; retry Disconnect"
        digital = talkgroup is not None and ready and session and not pending
        result = {
            "ok": True, "bridgeId": bridge["id"], "currentTg": str(talkgroup or ""),
            "linked": digital and allstar, "digitalLinked": digital,
            "allstarLinked": allstar, "ready": ready,
            "staticControlConfigured": True, "staticMembershipConfirmed": digital,
            "remoteDisconnectPending": pending,
        }
        if error:
            result["error"] = error
        return result

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        self.require_vkdmr(bridge)
        control = self.control
        control.verify_owner(config, bridge, runner)
        control.verified_dmr_network_id(bridge)
        self.require_session(bridge)
        pending = control.dynamic_pending_path(path)
        if pending.exists() or pending.is_symlink():
            raise control.ControlError(
                f"Previous {self.LABEL} disconnect is not confirmed; retry Disconnect before connecting")
        old = control.read_target(path)
        try:
            control.write_target(path, talkgroup)
            control.set_direct_link(str(config["node"]), True, runner)
        except Exception:
            if old is None:
                path.unlink(missing_ok=True)
            else:
                control.write_target(path, old)
            raise
        result = self.status(config, bridge, path, runner)
        if not result["linked"]:
            raise control.ControlError(
                f"{self.LABEL} target and AllStar transport were not both confirmed")
        return result

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        self.require_vkdmr(bridge)
        control = self.control
        errors = []
        pending = control.dynamic_pending_path(path)
        # With no talkgroup selected there is no membership to end: do not key the network.
        if control.read_target(path) is not None or pending.exists() or pending.is_symlink():
            control.write_dynamic_pending(pending)
            try:
                control.verify_owner(config, bridge, runner)
                control.signal_dynamic_disconnect(bridge, path)
                pending.unlink(missing_ok=True)
            except control.ControlError as exc:
                errors.append(str(exc).replace("TGIF", self.LABEL))
        path.unlink(missing_ok=True)
        control.set_direct_link(str(config["node"]), False, runner)
        result = self.status(config, bridge, path, runner)
        if result["allstarLinked"] or result["currentTg"]:
            raise control.ControlError(f"{self.LABEL} disconnect was not confirmed")
        result.update({"linked": False, "digitalLinked": False})
        if errors:
            raise control.ControlError("; ".join(dict.fromkeys(str(e) for e in errors)))
        return result


# ---- custom (ADN and other masters) --------------------------------------
class Custom(NetworkAdapter):
    """Any MMDVM master (ADN etc.) that has no talkgroup web API.

    The talkgroup is the one this node transmits on: the runtime follows the
    ``net-target`` file.  What the master sends back is set by the account's
    own subscriptions or options at the network.  Linked means a target is
    set, the master session is up (fresh health marker) and node 1999 is
    linked in AllStar.  BrandMeister hosts are refused.
    """
    NETWORK, LABEL = "custom", "Custom (ADN)"
    ROLES = ("standard", "net")

    def _check_host(self, bridge: dict) -> None:
        host = str(bridge.get("dmrMasterHost") or "").strip().lower().rstrip(".")
        if host == "brandmeister.network" or host.endswith(".brandmeister.network"):
            raise self.control.ControlError(
                "BrandMeister does not allow bridging to AllStar or any other network. "
                "Choose another DMR network.")

    def _require_ready(self, config: dict, bridge: dict, runner: Any) -> None:
        self._check_host(bridge)
        self.control.verify_owner(config, bridge, runner)
        if not self.session_up(bridge):
            raise self.control.ControlError(
                f"{self.LABEL} is not connected to its master. "
                "Check the node's internet connection and the master settings, then try again")

    def verify_access(self, config: dict, bridge: dict, runner: Any) -> None:
        # No account API exists; the check is that the master session is live.
        self._require_ready(config, bridge, runner)

    def status(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        c = self.control
        talkgroup = c.read_target(path)
        error = ""
        ready = False
        try:
            self._require_ready(config, bridge, runner)
            ready = True
        except c.ControlError as exc:
            error = str(exc)
        try:
            allstar = c.direct_linked(str(config["node"]), runner)
        except c.ControlError as exc:
            allstar, error = False, error or str(exc)
        digital = talkgroup is not None and ready
        result = {
            "ok": True, "bridgeId": bridge["id"], "currentTg": str(talkgroup or ""),
            "linked": digital and allstar, "digitalLinked": digital,
            "allstarLinked": allstar, "ready": ready,
            "staticControlConfigured": True, "staticMembershipConfirmed": digital,
            "remoteDisconnectPending": False,
        }
        if error:
            result["error"] = error
        return result

    def connect(self, config: dict, bridge: dict, path: Any, talkgroup: int, runner: Any) -> dict:
        c = self.control
        self._require_ready(config, bridge, runner)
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
            raise c.ControlError(f"{self.LABEL} target and AllStar link were not both confirmed")
        return result

    def disconnect(self, config: dict, bridge: dict, path: Any, runner: Any) -> dict:
        c = self.control
        path.unlink(missing_ok=True)
        c.set_direct_link(str(config["node"]), False, runner)
        result = self.status(config, bridge, path, runner)
        if result["allstarLinked"] or result["currentTg"]:
            raise c.ControlError(f"{self.LABEL} disconnect was not confirmed")
        result.update({"linked": False, "digitalLinked": False})
        return result


ADAPTERS = {item.NETWORK: item for item in (FreeDMR, DMRPlus, SystemX, AmComm, VKDMR, Custom)}


def adapter_for(network: str, control: Any) -> NetworkAdapter:
    """The adapter for a non-TGIF network key, or a clear ControlError."""
    cls = ADAPTERS.get(str(network or "").lower())
    if cls is None:
        raise control.ControlError(f"unsupported DMR network on the Net Bridge: {str(network)[:24]}")
    return cls(control)
