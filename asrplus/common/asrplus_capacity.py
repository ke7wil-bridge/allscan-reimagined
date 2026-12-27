#!/usr/bin/env python3
"""Optional capacity limit: install, settings, status and restart, per node.

Off unless the operator turns it on. When on for a node, this:

  1. checks the node runs an ASL3 release this package has a module for, and
     that its app_rpt module is the untouched stock one (a node that already
     has its own capacity limit, or any other changed module, is left alone);
  2. writes the node's settings for the admission service and starts it;
  3. puts the patched app_rpt in place of the stock one (a dpkg diversion, so
     the stock file is kept and comes back on removal) and holds the ASL3
     Asterisk packages, so an upgrade cannot swap the module underneath;
  4. adds one marked line to rpt.conf telling app_rpt where to ask.

It never restarts Asterisk. The new module and line take effect on the next
Asterisk restart, which the operator starts from the dashboard (or the node
restarts). Turning it off undoes each step; the service keeps answering until
that restart so no caller is refused in between.

Where the settings come from: on a member, its own verified signed settings
(policy); on the master, a root-only local file the master writes for itself.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import shutil
import tempfile
import time
from typing import Any, Callable

import asrplus_policy

MODULE = "usr/lib/x86_64-linux-gnu/asterisk/modules/app_rpt.so"
DIVERTED = MODULE + ".asrplus-stock"
SHIPPED = "usr/local/lib/asrplus/capacity-modules"
RPT_CONF = "etc/asterisk/rpt.conf"
SOCKET = "/run/asrplus-capacity/admission.sock"
SOCKET_LINE = f"capacity_socket={SOCKET}"
MARK = "; ASRPlus capacity limit: added and removed by ASRPlus. Do not edit."
CONFIG = "etc/asrplus-capacity/config.json"
LOCAL_SETTINGS = "etc/asrplus/capacity-local.json"
# Set on a node with `asrplus-capacity off`: off here, whatever the settings say
# (for a node whose master is gone). `asrplus-capacity on` clears it.
LOCAL_OFF = "etc/asrplus/capacity-off"
# Where app_rpt looks for the refusal recording. Root-owned, so only ASRPlus
# can put a file there; the module also checks the owner and permissions.
RECORDING_DIR = "var/lib/asterisk/sounds/asrplus"
RECORDING_FILE = RECORDING_DIR + "/capacity-recording.ulaw"
STATE = "var/lib/asrplus-capacity-apply/state.json"
LIVE_STATUS = "run/asrplus-capacity/status.json"
AGENT_CONFIG = "etc/asrplus-agent.json"
ROLE = "etc/asrplus/role"
NETWORK = "etc/allscan-reimagined/asrplus-network.json"
SERVICE = "asrplus-capacityd.service"
TIMER = "asrplus-capacity-apply.timer"
HELD = ("asl3-asterisk", "asl3-asterisk-modules")
LIVE_FRESH_SECONDS = 60
NODE = re.compile(r"[0-9]{3,10}")


class CapacityError(ValueError):
    """A request refused, with a plain-language reason."""


class Env:
    """Every path and outside effect, so tests can run without a real node."""

    def __init__(self, root: Path | None = None, *, clock: Callable[[], float] = time.time,
                 runner: Callable[..., subprocess.CompletedProcess] | None = None):
        self.root = Path(root or os.environ.get("ASRPLUS_ROOT", "/"))
        self.clock = clock
        self.runner = runner or self._run
        self._docker: Any = None

    @staticmethod
    def _run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
        return subprocess.run(command, text=True, capture_output=True, timeout=120, check=False, **kwargs)

    def path(self, relative: str) -> Path:
        return self.root / relative.lstrip("/")

    @property
    def docker(self) -> dict | None:
        """On a Docker node: the container and host folders (see asrplus_capacity_docker); else None."""
        if self._docker is None:
            import asrplus_capacity_docker
            self._docker = asrplus_capacity_docker.facts(self) or False
        return self._docker or None

    def run(self, *command: str) -> subprocess.CompletedProcess:
        info = self.docker
        if info and "container" in info:
            import asrplus_capacity_docker
            return self.runner(asrplus_capacity_docker.wrap(info, list(command)))
        return self.runner(list(command))

    def rpt_conf(self) -> Path:
        """rpt.conf on the host (for a Docker node, the folder the container mounts)."""
        info = self.docker
        if info and "container" in info:
            import asrplus_capacity_docker
            return asrplus_capacity_docker.rpt_conf(self, info)
        return self.path(RPT_CONF)

    def module_path(self) -> Path:
        """The file ASRPlus owns for the patched module (Docker: staged, then mounted over the stock one)."""
        if self.docker:
            import asrplus_capacity_docker
            return self.path(asrplus_capacity_docker.STAGED_MODULE)
        return self.path(MODULE)

    def live_module_hash(self) -> str | None:
        """The hash of the module Asterisk would load from this node's own file system."""
        if self.docker:
            result = self.run("sha256sum", "/" + MODULE)
            word = result.stdout.split()[0] if result.returncode == 0 and result.stdout.split() else ""
            return word if re.fullmatch(r"[0-9a-f]{64}", word) else None
        return _sha256(self.path(MODULE))


# ------------------------------------------------------------------ files


def _sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _atomic_bytes(path: Path, data: bytes, mode: int | None, group: str | int | None = None) -> None:
    """Write a file in one step. A fixed mode never gives anyone outside root and one named group access;
    mode None keeps the file's own owner and permissions (for edits to files other software owns)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is None:
            if path.exists():
                info = path.stat()
                shutil.copymode(path, temporary)
                if os.geteuid() == 0:
                    os.chown(temporary, info.st_uid, info.st_gid)
        else:
            os.chmod(temporary, mode & 0o640)  # owner and one group only, whatever the caller asks
            _set_group(temporary, group)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _set_group(path: Any, group: str | int | None) -> None:
    """Hand a file to one group (a name, or a number on a Docker node), when running as root."""
    if group is not None and group != "" and os.geteuid() == 0:
        if isinstance(group, int):
            os.chown(path, -1, group)
            return
        import grp
        try:
            os.chown(path, -1, grp.getgrnam(group).gr_gid)
        except KeyError:
            pass


def _atomic_json(path: Path, payload: Any, mode: int = 0o600) -> None:
    _atomic_bytes(path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode(), mode)


def load_state(env: Env) -> dict:
    value = _read_json(env.path(STATE))
    return value if isinstance(value, dict) else {"phase": "off"}


def save_state(env: Env, state: dict) -> None:
    state["updated"] = int(env.clock())
    _atomic_json(env.path(STATE), state, 0o644)


# ------------------------------------------------------------------ node facts


def vendor_version(env: Env) -> str:
    result = env.run("dpkg-query", "-W", "-f=${Version}", "asl3-asterisk-modules")
    return result.stdout.strip() if result.returncode == 0 else ""


def architecture(env: Env) -> str:
    result = env.run("dpkg", "--print-architecture")
    return result.stdout.strip() if result.returncode == 0 else ""


def shipped_module(env: Env, vendor: str) -> dict | None:
    """The patched module this package carries for one exact ASL3 release."""
    if not vendor or "/" in vendor or vendor.startswith("."):
        return None
    folder = env.path(SHIPPED) / vendor.split(":", 1)[-1]
    try:
        expected = (folder / "app_rpt.so.sha256").read_text(encoding="utf-8").strip()
        stock = (folder / "stock.sha256").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    module = folder / "app_rpt.so"
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or not re.fullmatch(r"[0-9a-f]{64}", stock):
        return None
    if _sha256(module) != expected:
        return None
    return {"path": module, "sha256": expected, "stock": stock}


def rpt_conf_line(text: str) -> str:
    """'ours', 'foreign' (a capacity_socket line ASRPlus did not add) or 'absent'."""
    lines = text.splitlines()
    found = "absent"
    for index, line in enumerate(lines):
        if re.match(r"\s*capacity_socket\s*=", line):
            ours = line.strip() == SOCKET_LINE and index > 0 and lines[index - 1].strip() == MARK
            if not ours:
                return "foreign"
            found = "ours"
    return found


def add_rpt_conf_line(text: str) -> str:
    """Put the marked line at the top of [general] (adding the section if missing)."""
    if rpt_conf_line(text) == "ours":
        return text
    lines = text.splitlines()
    block = [MARK, SOCKET_LINE]
    for index, line in enumerate(lines):
        if re.match(r"\s*\[general\]\s*(;.*)?$", line):
            return "\n".join(lines[:index + 1] + block + lines[index + 1:]) + "\n"
    return "\n".join(["[general]"] + block + [""] + lines) + "\n"


def remove_rpt_conf_line(text: str) -> str:
    lines = text.splitlines()
    kept, skip = [], False
    for line in lines:
        if line.strip() == MARK:
            skip = True
            continue
        if skip and line.strip() == SOCKET_LINE:
            skip = False
            continue
        skip = False
        kept.append(line)
    return "\n".join(kept) + ("\n" if text.endswith("\n") else "")


def diverted_by_us(env: Env) -> bool:
    if env.docker:
        return env.module_path().exists()
    result = env.run("dpkg-divert", "--listpackage", "/" + MODULE)
    return result.returncode == 0 and result.stdout.strip() == "asrplus"


def held_packages(env: Env) -> set[str]:
    result = env.run("apt-mark", "showhold")
    return set(result.stdout.split()) if result.returncode == 0 else set()


def asterisk_started(env: Env) -> tuple[str, int, bool]:
    """(boot id, monotonic start in microseconds, running) for asterisk.service."""
    if env.docker and "container" in env.docker:
        import asrplus_capacity_docker
        when, running = asrplus_capacity_docker.started(env, env.docker)
        return "docker", when, running
    try:
        boot = env.path("proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        boot = ""
    result = env.run("systemctl", "show", "asterisk.service",
                     "-p", "ExecMainStartTimestampMonotonic", "-p", "ActiveState")
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    try:
        started = int(values.get("ExecMainStartTimestampMonotonic", "0"))
    except ValueError:
        started = 0
    return boot, started, values.get("ActiveState") == "active"


def monotonic_now(env: Env) -> tuple[str, int]:
    if env.docker:
        return "docker", int(env.clock() * 1_000_000)   # the container's start time is wall-clock too
    try:
        boot = env.path("proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        boot = ""
    return boot, time.monotonic_ns() // 1000


def restart_needed(env: Env, state: dict) -> bool:
    """True while Asterisk still runs with what it had before the last change."""
    if env.docker and state.get("phase") == "installed" and state.get("liveModule") not in (None, state.get("module")):
        return True   # the container runs without our module (it was recreated without the override)
    if env.docker and state.get("phase") == "removing":
        import asrplus_capacity_docker as docker
        if docker.in_use(env, env.docker):
            return True   # restarted, not recreated: it still starts with our module mounted
    changed = state.get("changed")
    if not isinstance(changed, dict):
        return False
    boot, started, running = asterisk_started(env)
    if not running or not boot or boot != changed.get("boot"):
        return False
    return started < int(changed.get("monotonic") or 0)


def asterisk_uid(env: Env) -> int | None:
    result = env.run("id", "-u", "asterisk")
    try:
        return int(result.stdout.strip()) if result.returncode == 0 else None
    except ValueError:
        return None


def asterisk_uids(env: Env) -> list[int]:
    """The asterisk account, and the account Asterisk actually runs as (if different)."""
    uids = set()
    account = asterisk_uid(env)
    if account is not None:
        uids.add(account)
    if env.docker:
        # The account Asterisk actually runs as inside the container (root in the usual image).
        result = env.run("cat", "/proc/1/status")
        for line in result.stdout.splitlines():
            if line.startswith("Uid:") and len(line.split()) > 1 and line.split()[1].isdigit():
                uids.add(int(line.split()[1]))
        return sorted(uids)
    result = env.run("systemctl", "show", "asterisk.service", "-p", "MainPID")
    pid = result.stdout.strip().partition("=")[2]
    if pid.isdigit() and pid != "0":
        try:
            for line in env.path(f"proc/{pid}/status").read_text(encoding="utf-8").splitlines():
                if line.startswith("Uid:"):
                    uids.add(int(line.split()[1]))
        except (OSError, ValueError, IndexError):
            pass
    return sorted(uids)


def problems(env: Env) -> list[str]:
    """Why this node cannot take the capacity limit (empty: it can)."""
    found = []
    if env.docker and "problem" in env.docker:
        return [env.docker["problem"]]
    if architecture(env) != "amd64":
        found.append("The capacity limit needs a 64-bit PC (amd64) node for now.")
        return found
    if env.docker:
        import asrplus_capacity_docker as docker
        found.extend(docker_problems(env, docker))
        if found:
            return found
    vendor = vendor_version(env)
    if not vendor:
        found.append("AllStarLink 3 (asl3-asterisk-modules) is not installed.")
        return found
    module = shipped_module(env, vendor)
    if module is None:
        found.append(f"This ASRPlus has no capacity module for AllStarLink {vendor}. "
                     "A later ASRPlus release will add it.")
        return found
    try:
        conf = env.rpt_conf().read_text(encoding="utf-8")
    except OSError:
        found.append("rpt.conf could not be read.")
        conf = ""
    if rpt_conf_line(conf) == "foreign":
        found.append("This node already has its own capacity limit set up. It is left as it is.")
    current = env.live_module_hash()
    if not diverted_by_us(env) and current != module["stock"]:
        found.append("This node's app_rpt module is not the stock AllStarLink one "
                     "(it may already have its own capacity limit). It is left as it is.")
    if asterisk_uid(env) is None:
        found.append("The asterisk account was not found.")
    return found


def docker_problems(env: Env, docker: Any) -> list[str]:
    """What stops the capacity limit on a Docker node before any file is touched."""
    info = env.docker
    found = []
    inspected = docker.inspect(env, info)
    if not inspected:
        return ["The Asterisk container could not be inspected (is Docker reachable and the container present?)."]
    if (inspected.get("State") or {}).get("Running") is not True:
        found.append("The Asterisk container is not running.")
    if docker.compose_of(inspected, env) is None:
        found.append("The Asterisk container was not started by one Docker Compose file, so ASRPlus "
                     "cannot add its capacity module safely. It is left as it is.")
    if docker.mounts_foreign_module(inspected, env):
        found.append("Something else already replaces this container's app_rpt module. It is left as it is.")
    if env.run(info["docker"], "compose", "version").returncode != 0:
        found.append("Docker Compose is not available on this machine.")
    if not found:
        group = env.run("id", "-g", "asterisk")
        if group.returncode != 0 or not group.stdout.strip().isdigit():
            found.append("The asterisk group was not found in the container.")
    return found


# ------------------------------------------------------------------ settings


NO_LIST = {"state": "none", "revision": 0, "problem": ""}


def _clean_desired(capacity: Any, enforce: Any, limit: Any, exempt: Any, recording: Any = None,
                   idle: Any = None, signed: dict | None = None) -> dict:
    """signed: the verified exemption list (asrplus_exempt_list.effective), or None."""
    spec = asrplus_policy.SETTINGS
    values = {"capacity": capacity, "capacityEnforce": enforce, "capacityLimit": limit}
    for name, value in values.items():
        _, low, high, default = spec[name]
        if type(value) is not int or not low <= value <= high:
            values[name] = default
    exempt = {item for item in exempt if isinstance(item, str) and NODE.fullmatch(item)} \
        if isinstance(exempt, list) else set()
    scoped = {"echolink": [], "iax": []}
    if signed is not None:
        entries = signed["entries"]
        # Bridges and whitelisted node numbers: AllStar links (native and
        # outbound) only, like the network's own nodes.
        exempt |= set(entries["bridges"]) | set(entries["whitelist"]["allstar"])
        scoped = {scope: list(entries["whitelist"][scope]) for scope in scoped}
    return {"capacity": values["capacity"], "enforce": values["capacityEnforce"],
            "limit": values["capacityLimit"], "exempt": sorted(exempt)[:500], "scoped": scoped,
            "exemptList": {key: signed[key] for key in NO_LIST} if signed is not None else dict(NO_LIST),
            "recording": _clean_recording(recording), "idle": _clean_idle(idle)}


LEGACY_PROBLEM = "Using the older settings check; join again to use the signed exemption list."


def _no_key(env: Env, controller: bool) -> bool:
    import asrplus_exempt_list
    try:
        return asrplus_exempt_list.signer_key(env, controller) is None
    except Exception:  # noqa: BLE001
        return True


def _legacy(rejoin: bool) -> dict:
    import asrplus_exempt_list
    return {"state": "legacy", "revision": 0, "entries": asrplus_exempt_list.empty(),
            "problem": LEGACY_PROBLEM if rejoin else ""}


def _signed_exemptions(env: Env, blob: Any, controller: bool) -> dict:
    """The verified exemption list for this node (never raises: a failure means no extra exemptions)."""
    import asrplus_exempt_list
    network = None
    if controller:
        value = _read_json(env.path(NETWORK))
        network = value.get("networkId") if isinstance(value, dict) and isinstance(value.get("networkId"), str) else None
    try:
        return asrplus_exempt_list.effective(env, blob, controller, network)
    except Exception as error:  # noqa: BLE001 - never let the list stop the rest of the settings
        return {"state": "refused", "revision": 0, "entries": asrplus_exempt_list.empty(),
                "problem": f"The exemption list could not be checked ({error.__class__.__name__})."}


def _clean_idle(settings: Any) -> dict:
    import asrplus_idle
    return asrplus_idle.clean(settings)


def _clean_recording(value: Any) -> dict | None:
    try:
        return asrplus_policy.validate_settings({"capacityRecording": value})["capacityRecording"]
    except asrplus_policy.IntegrityError:
        return None


def network_nodes(env: Env) -> list[str]:
    value = _read_json(env.path(NETWORK))
    hubs = value.get("hubs") if isinstance(value, dict) else None
    return sorted({str(hub.get("node")) for hub in hubs or [] if isinstance(hub, dict)
                   and NODE.fullmatch(str(hub.get("node", "")))})


def role(env: Env) -> str:
    try:
        return env.path(ROLE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _local_recording(env: Env, local: dict) -> Any:
    """The master's own copy of the refusal recording, if the network turned it on."""
    pin = local.get("capacityRecording")
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
        return None
    try:
        data = env.path("etc/asrplus/capacity-recording.ulaw").read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != pin:
        return None
    return {"sha256": pin, "data": base64.b64encode(data).decode("ascii")}


def desired(env: Env, active_policy: Callable[[dict], dict] | None = None) -> dict:
    """What this node should run, from the master's local file or the node's verified policy."""
    if env.path(LOCAL_OFF).exists():
        return _clean_desired(0, 0, 60, [])
    if role(env) == "controller":
        local = _read_json(env.path(LOCAL_SETTINGS))
        signed = _signed_exemptions(env, local.get("capacityExemptList"), True) if isinstance(local, dict) else None
        local = local if isinstance(local, dict) else {}
        exempt = network_nodes(env)
        if signed is not None and _no_key(env, True):
            # This master has no Ed25519 key: the older local list, as before.
            extra = local.get("capacityExtraExempt")
            exempt = exempt + [item for item in (extra if isinstance(extra, list) else []) if isinstance(item, str)]
            signed = _legacy(False)
        return _clean_desired(local.get("capacity", 0), local.get("capacityEnforce", 0),
                              local.get("capacityLimit", 60), exempt, _local_recording(env, local),
                              local, signed)
    config = _read_json(env.path(AGENT_CONFIG))
    if not isinstance(config, dict) or active_policy is None:
        return _clean_desired(0, 0, 60, [])
    settings, signed = asrplus_policy.effective(None), None
    exempt = []
    try:
        policy = active_policy(config)
        if isinstance(policy, dict) and isinstance(policy.get("settings"), dict):
            settings = policy["settings"]
            exempt = settings.get("capacityExempt")
            own = settings.get("capacityNetwork")
            if _no_key(env, False):
                # No pinned Ed25519 key (joined before keys were pinned, or the
                # pin is not trustworthy): exactly as before, from the HMAC
                # settings alone. EchoLink and app entries need the signed list.
                signed = _legacy(True)
            elif not isinstance(own, list):
                signed = _legacy(False)   # a master that does not send the network's own nodes apart
            else:
                exempt = own              # the extras come only from the signed list
                signed = _signed_exemptions(env, settings.get("capacityExemptList"), False)
    except Exception:  # an unreadable policy means defaults: off (the last verified list is kept)
        pass
    return _clean_desired(settings.get("capacity"), settings.get("capacityEnforce"),
                          settings.get("capacityLimit"), exempt,
                          settings.get("capacityRecording"), settings, signed)


def service_config(want: dict, uids: list[int]) -> dict:
    return {"allowedUids": uids, "enforce": bool(want["enforce"]), "limit": want["limit"],
            "exempt": want["exempt"], "scoped": want.get("scoped") or {"echolink": [], "iax": []}}


# ------------------------------------------------------------------ apply


def _systemctl(env: Env, *arguments: str) -> None:
    result = env.run("systemctl", *arguments)
    if result.returncode != 0:
        raise CapacityError(f"systemctl {' '.join(arguments)} failed: {result.stderr.strip()[:160]}")


def _write_service_config(env: Env, want: dict) -> bool:
    uids = asterisk_uids(env)
    if not uids:
        raise CapacityError("The asterisk account was not found.")
    payload = json.dumps(service_config(want, uids), sort_keys=True, separators=(",", ":")).encode()
    target = env.path(CONFIG)
    try:
        if target.read_bytes() == payload:
            return False
    except OSError:
        pass
    _atomic_bytes(target, payload, 0o640, container_gid(env) if env.docker else "asterisk")  # the service reads it as that group
    return True


def container_gid(env: Env) -> int:
    """The asterisk group number inside the Asterisk container (Docker nodes only)."""
    result = env.run("id", "-g", "asterisk")
    if result.returncode != 0 or not result.stdout.strip().isdigit():
        raise CapacityError("The asterisk group was not found in the container.")
    return int(result.stdout.strip())


def _compose(env: Env) -> dict:
    import asrplus_capacity_docker as docker
    compose = docker.compose_of(docker.inspect(env, env.docker), env)
    if compose is None:
        raise CapacityError("The Asterisk container's Docker Compose project could not be found.")
    return compose


def _mark_changed(env: Env, state: dict) -> None:
    boot, now = monotonic_now(env)
    state["changed"] = {"boot": boot, "monotonic": now, "at": int(env.clock())}


def _install(env: Env, state: dict, want: dict) -> None:
    found = problems(env)
    if found:
        state.update(phase="off", message=" ".join(found))
        return
    vendor = vendor_version(env)
    module = shipped_module(env, vendor)
    # 1. Settings and the admission service first: it must answer before
    #    app_rpt ever asks.
    _write_service_config(env, want)
    if env.docker:
        _install_docker(env, state, want, module, vendor)
        return
    _systemctl(env, "enable", "--now", SERVICE)
    _systemctl(env, "enable", "--now", TIMER)
    # 2. The module, keeping the stock file under a diversion.
    if not diverted_by_us(env):
        result = env.run("dpkg-divert", "--package", "asrplus", "--divert", "/" + DIVERTED,
                         "--rename", "--add", "/" + MODULE)
        if result.returncode != 0:
            raise CapacityError(f"The stock module could not be set aside: {result.stderr.strip()[:160]}")
    if _sha256(env.path(DIVERTED)) != module["stock"]:
        raise CapacityError("The set-aside stock module does not match; stopping.")
    _atomic_bytes(env.path(MODULE), module["path"].read_bytes(), 0o640, "asterisk")
    # 3. Hold ASL3 Asterisk so an upgrade cannot replace the module unseen.
    already = held_packages(env)
    newly = [name for name in HELD if name not in already]
    if newly:
        env.run("apt-mark", "hold", *newly)
    state["held"] = sorted(set(state.get("held") or []) | set(newly))
    # 4. The rpt.conf line.
    conf_path = env.path(RPT_CONF)
    text = conf_path.read_text(encoding="utf-8")
    updated = add_rpt_conf_line(text)
    if updated != text:
        backup = conf_path.with_name("rpt.conf.asrplus-capacity.bak")
        if not backup.exists():
            _atomic_bytes(backup, text.encode(), 0o640)
        _atomic_bytes(conf_path, updated.encode(), None)
    state.update(phase="installed", vendor=vendor, module=module["sha256"], message="")
    _mark_changed(env, state)


def _install_docker(env: Env, state: dict, want: dict, module: dict, vendor: str) -> None:
    """Docker: stage the module and one compose override, add the rpt.conf line. The container is
    recreated later, only when the operator asks (restart)."""
    import asrplus_capacity_docker as docker
    gid = container_gid(env)
    try:
        docker.prepare(env, env.docker, _compose(env), module, gid, asterisk_uid(env))
        _systemctl(env, "enable", "--now", SERVICE)   # must answer before the module ever asks
        _systemctl(env, "enable", "--now", TIMER)
        _add_conf_line(env)
    except (CapacityError, OSError):
        # Nothing may stay half-installed: the container was never touched, so just unstage.
        env.run("systemctl", "disable", "--now", SERVICE)
        env.run("systemctl", "disable", "--now", TIMER)
        env.path(CONFIG).unlink(missing_ok=True)
        docker.unstage(env, everything=True)
        raise
    state.update(phase="installed", vendor=vendor, module=module["sha256"], message="", liveModule=env.live_module_hash())
    _mark_changed(env, state)


def _add_conf_line(env: Env) -> None:
    conf_path = env.rpt_conf()
    text = conf_path.read_text(encoding="utf-8")
    updated = add_rpt_conf_line(text)
    if updated != text:
        backup = conf_path.with_name("rpt.conf.asrplus-capacity.bak")
        if not backup.exists():
            _atomic_bytes(backup, text.encode(), 0o640)
        _atomic_bytes(conf_path, updated.encode(), None)


def _begin_removal(env: Env, state: dict, want: dict) -> None:
    # Count only while Asterisk still runs the patched module.
    try:
        _write_service_config(env, want | {"enforce": 0})
    except CapacityError:
        pass
    conf_path = env.rpt_conf()
    try:
        text = conf_path.read_text(encoding="utf-8")
        updated = remove_rpt_conf_line(text)
        if updated != text:
            _atomic_bytes(conf_path, updated.encode(), None)
    except OSError:
        pass
    if env.docker:
        import asrplus_capacity_docker as docker
        docker.unstage(env, everything=False)   # the next container start is the stock one
    elif diverted_by_us(env):
        env.path(MODULE).unlink(missing_ok=True)
        result = env.run("dpkg-divert", "--package", "asrplus", "--divert", "/" + DIVERTED,
                         "--rename", "--remove", "/" + MODULE)
        if result.returncode != 0:
            raise CapacityError(f"The stock module could not be put back: {result.stderr.strip()[:160]}")
    state.update(phase="removing", message="")
    _mark_changed(env, state)


def _finish_removal(env: Env, state: dict) -> None:
    if env.docker:
        import asrplus_capacity_docker as docker
        docker.unstage(env, everything=True)
        state.pop("liveModule", None)
    env.run("systemctl", "disable", "--now", SERVICE)
    held = [name for name in state.get("held") or [] if name in HELD]
    if held:
        env.run("apt-mark", "unhold", *held)
    env.path(CONFIG).unlink(missing_ok=True)
    env.run("systemctl", "disable", "--now", TIMER)
    state.update(phase="off", held=[], message="", changed=None)


def _clear_unfinished(env: Env, state: dict) -> None:
    """An install that stopped before the module went in leaves nothing running."""
    if state.get("phase", "off") != "off" or (diverted_by_us(env) and not env.docker):
        return
    if env.docker:
        import asrplus_capacity_docker as docker
        docker.unstage(env, everything=True)
    if env.path(CONFIG).exists():
        env.run("systemctl", "disable", "--now", SERVICE)
        env.run("systemctl", "disable", "--now", TIMER)
        env.path(CONFIG).unlink(missing_ok=True)


def _apply_recording(env: Env, state: dict, want: dict) -> None:
    """The refusal recording is a plain file the module reads when it refuses a caller.

    Only while the capacity limit is installed and the node has a verified
    recording. Never needs an Asterisk restart (the module checks the file each time).
    """
    import asrplus_capacity_recording as recording
    wanted = want.get("recording") if want["capacity"] == 1 and state.get("phase") == "installed" else None
    try:
        result = recording.install_on_node(env, wanted)
    except OSError as error:
        state["recordingProblem"] = f"The refusal recording could not be written: {error.__class__.__name__}"
        return
    state["recording"] = wanted["sha256"] if wanted and result != "bad" else ""
    state["recordingProblem"] = "The refusal recording did not match its hash and was not used." if result == "bad" else ""


def _apply_idle(env: Env, state: dict, want: dict) -> None:
    """The optional idle disconnect rides on the capacity limit (see asrplus_idle)."""
    import asrplus_idle
    try:
        asrplus_idle.apply(env, state, want)
    except (CapacityError, OSError) as error:
        state["idle"] = {"mode": 0, "problem": f"Idle disconnect could not be set up: {str(error)[:160]}",
                         "archive": ""}
        try:
            asrplus_idle._turn_off(env)
        except OSError:
            pass


def _docker_checks(env: Env, state: dict, vendor: str) -> None:
    """Docker: what the container really runs, and never keep an override for a different ASL3 release."""
    import asrplus_capacity_docker as docker
    if vendor and vendor != state.get("vendor"):
        docker.unstage(env, everything=False)   # a rebuilt image: the next start must be stock
        return
    inspected = docker.inspect(env, env.docker)
    state["liveModule"] = env.live_module_hash() if inspected else state.get("liveModule")
    if inspected and not docker.mounted_by_us(inspected, env) and state.get("liveModule") != state.get("module"):
        state["message"] = ("The Asterisk container was recreated without ASRPlus's capacity module. "
                            "Restart it from ASRPlus to put the module back.")


def apply(env: Env, want: dict) -> dict:
    """Bring this node to what it should run. Never restarts Asterisk."""
    state = load_state(env)
    phase = state.get("phase", "off")
    try:
        if want["capacity"] == 1:
            if phase != "installed":
                _install(env, state, want)
            else:
                _write_service_config(env, want)
                vendor = vendor_version(env)
                shipped = shipped_module(env, vendor) if vendor == state.get("vendor") else None
                owned = _sha256(env.module_path()) if env.docker else _sha256(env.path(MODULE))
                if (shipped and shipped["sha256"] != state.get("module") and diverted_by_us(env)
                        and owned == state.get("module")):
                    # A newer ASRPlus brought a rebuilt module: put it in place
                    # for the next Asterisk restart.
                    _atomic_bytes(env.module_path(), shipped["path"].read_bytes(), 0o640,
                                  container_gid(env) if env.docker else "asterisk")
                    state["module"] = shipped["sha256"]
                    _mark_changed(env, state)
                    owned = shipped["sha256"]
                if vendor != state.get("vendor") or owned != state.get("module"):
                    state["message"] = ("AllStarLink or its app_rpt module changed since the capacity "
                                        "limit was installed. Turn it off and on again for this node.")
                else:
                    state["message"] = ""
                if env.docker:
                    _docker_checks(env, state, vendor)
        elif phase == "installed":
            _begin_removal(env, state, want)
        elif phase == "off":
            state["message"] = ""
        if state.get("phase") == "removing" and want["capacity"] == 0 and not restart_needed(env, state):
            _finish_removal(env, state)
    except (CapacityError, OSError) as error:
        state["message"] = str(error)[:300]
        _clear_unfinished(env, state)
    if want["capacity"] == 0:
        _clear_unfinished(env, state)
    _apply_recording(env, state, want)
    _apply_idle(env, state, want)
    state["restartNeeded"] = restart_needed(env, state)
    state["want"] = {"capacity": want["capacity"], "enforce": want["enforce"], "limit": want["limit"]}
    state["exemptList"] = want.get("exemptList") or dict(NO_LIST)
    save_state(env, state)
    return status(env)


def _list_view(value: Any) -> dict:
    """How this node's exemption list stands (counts and state only, no stations)."""
    value = value if isinstance(value, dict) else {}
    revision = value.get("revision")
    return {"state": value.get("state") if value.get("state") in {"none", "verified", "last-good", "refused", "legacy"} else "none",
            "revision": revision if type(revision) is int and 0 <= revision < 2**53 else 0,
            "problem": str(value.get("problem") or "")[:160]}


def _restart_docker(env: Env, state: dict) -> None:
    """Recreate the Asterisk container once: with our override when installed, stock when removing."""
    import asrplus_capacity_docker as docker
    keep = state.get("phase") == "installed" and env.path(docker.OVERRIDE).exists()
    docker.recreate(env, env.docker, _compose(env), keep)
    state["liveModule"] = env.live_module_hash()
    state["message"] = ""
    if state.get("phase") == "installed" and state["liveModule"] != state.get("module"):
        state["message"] = "The container restarted but is not running ASRPlus's capacity module."


def restart(env: Env) -> dict:
    """Restart Asterisk, only when a capacity change is waiting for it."""
    state = load_state(env)
    if not restart_needed(env, state):
        return {"ok": True, "message": "No restart is needed.", "status": status(env)}
    if state.get("phase") == "installed":
        result = env.run("systemctl", "is-active", "--quiet", SERVICE)
        if result.returncode != 0:
            return {"ok": False, "message": "The admission service is not running; Asterisk was not restarted."}
    if env.docker:
        _restart_docker(env, state)
    else:
        _systemctl(env, "restart", "asterisk.service")
    state["restartNeeded"] = False
    state["restartedAt"] = int(env.clock())
    save_state(env, state)
    return {"ok": True, "message": "The Asterisk container was recreated." if env.docker else "Asterisk restarted.",
            "status": status(env)}


def status(env: Env) -> dict:
    """What the dashboard shows for this node. Reads files only."""
    state = load_state(env)
    live = _read_json(env.path(LIVE_STATUS))
    fresh = (isinstance(live, dict) and isinstance(live.get("updated"), int)
             and 0 <= env.clock() - live["updated"] <= LIVE_FRESH_SECONDS)
    want = state.get("want") if isinstance(state.get("want"), dict) else {}
    view = {
        "phase": state.get("phase", "off") if state.get("phase") in {"off", "installed", "removing"} else "off",
        "restartNeeded": state.get("restartNeeded") is True,
        "docker": bool(env.docker),
        "message": str(state.get("message") or "")[:300],
        "enforce": want.get("enforce") == 1, "limit": want.get("limit"),
        "recording": bool(state.get("recording")),
        # A leftover "asrplus-capacity off" marker silently overrides the master; show it.
        "localOff": env.path(LOCAL_OFF).exists(),
        "recordingProblem": str(state.get("recordingProblem") or "")[:200],
        "exemptList": _list_view(state.get("exemptList")),
        "live": None,
    }
    import asrplus_idle
    idle = asrplus_idle.status(env, state)
    if idle is not None:
        view["idle"] = idle
    if fresh:
        view["live"] = {key: live.get(key) for key in (
            "connected", "exempt", "limit", "enforce", "refused24h", "overLimit24h",
            "available", "reconciled", "problem")}
    return view


__all__ = ["CapacityError", "Env", "add_rpt_conf_line", "apply", "desired", "problems",
           "remove_rpt_conf_line", "restart", "rpt_conf_line", "status"]
