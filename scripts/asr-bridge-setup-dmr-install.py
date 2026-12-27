#!/usr/bin/env python3
"""Transactional installer for ASR-managed direct DVSwitch DMR bridges."""
from __future__ import annotations

import contextlib
import grp
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


class InstallError(RuntimeError):
    pass


def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise InstallError(f"missing {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


planner = load("direct_dmr_install_plan", "asr-bridge-setup-dmr.py")
renderer = load("direct_dmr_install_render", "asr-bridge-setup-dmr-render.py")
sources = load("direct_dmr_install_sources", "asr-bridge-runtime-sources.py")
m17 = load("direct_dmr_install_m17", "asr-bridge-setup-m17.py")
lifecycle = load("direct_dmr_install_lifecycle", "asr-bridge-lifecycle.py")
SECRETS = "/etc/allscan-reimagined/bridge-mqtt-secrets.json"


def rooted(root: Path, logical: str) -> Path:
    if not logical.startswith("/") or ".." in Path(logical).parts:
        raise InstallError("unsafe managed path")
    backend = load("direct_dmr_install_backend", "asr-provisioning-backend.py")
    path = backend.map_path(root, logical)
    if root == Path("/") and backend.load_profile() is not None:
        return path
    current = root.resolve()
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise InstallError(f"symbolic link in managed path: {logical}")
    return path


def container_backend():
    """Return the provisioning backend on a Docker host, or None on a standard node."""
    backend = load("direct_dmr_install_container", "asr-provisioning-backend.py")
    return backend if backend.load_profile() is not None else None


def host_root_map():
    """Resolve lifecycle paths the same way this installer writes them."""
    backend = container_backend()
    return lifecycle.RootMap() if backend is None else lifecycle.container_root_map(backend)


def atomic(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data); handle.flush(); os.fchmod(handle.fileno(), mode); os.fsync(handle.fileno())
            if path.exists():
                owner = path.stat(); os.fchown(handle.fileno(), owner.st_uid, owner.st_gid)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def log_parent_mode_ok(st: os.stat_result) -> bool:
    """No other-write ever; group-write only for root's group or the system log group.

    Ubuntu's rsyslog tmpfiles rule makes /var/log 0775 root:syslog, which is
    the stock layout, not an unsafe parent.  Any other group-writable parent
    is still refused.
    """
    if st.st_mode & 0o002:
        return False
    if not st.st_mode & 0o020:
        return True
    trusted = {0}
    try:
        trusted.add(grp.getgrnam("syslog").gr_gid)
    except KeyError:
        pass
    return st.st_gid in trusted


def prepare_shared_log_dirs(root: Path, *, owner_uid: int, bridge_uid: int, bridge_gid: int, owner_gid: int = 0) -> None:
    """Prepare shared service log mounts without changing any existing logs."""
    log_root = root / "var/log"
    for parent in (log_root, *log_root.parents):
        if parent != root and root not in parent.parents:
            break
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != owner_uid or not log_parent_mode_ok(st):
            raise InstallError("Unsafe DMR log directory parent")
    for name in ("mmdvm", "dvswitch"):
        path = log_root / name
        try:
            path.mkdir(mode=0o775)
        except FileExistsError:
            pass
        else:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchown(fd, owner_uid, bridge_gid)
                os.fchmod(fd, 0o775)
                os.fsync(fd)
            finally:
                os.close(fd)
        st = path.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid not in (owner_uid, bridge_uid)
                or st.st_mode & 0o002):
            raise InstallError("Unsafe existing DMR log directory")
        mode = stat.S_IMODE(st.st_mode)
        # The native YSF/P25/NXDN installer creates this exact root-owned
        # default directory. Grant only the managed bridge group access,
        # retaining root ownership and existing log metadata; sticky protects
        # other owners' log entries against unlink/rename by that group.
        if (st.st_uid, st.st_gid, mode) == (owner_uid, owner_gid, 0o755):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                actual = os.fstat(fd)
                if (actual.st_dev, actual.st_ino, actual.st_uid, actual.st_gid,
                        stat.S_IMODE(actual.st_mode)) != (st.st_dev, st.st_ino, owner_uid, owner_gid, 0o755):
                    raise InstallError("DMR log directory changed during preparation")
                os.fchown(fd, owner_uid, bridge_gid)
                os.fchmod(fd, 0o1775)
                os.fsync(fd)
            finally:
                os.close(fd)
            st = path.lstat()
            mode = stat.S_IMODE(st.st_mode)
        if not ((st.st_uid == bridge_uid and mode & 0o700 == 0o700)
                or (st.st_gid == bridge_gid and mode & 0o070 == 0o070)):
            raise InstallError("Existing DMR log directory is not writable by asr-bridge")


def managed_rpt_owner(owner: tuple[int, int], mode: int, asterisk_uid: int) -> tuple[int, int]:
    """Root owns ASR provenance; retain the original Asterisk-readable group."""
    uid, gid = owner
    if uid not in (0, asterisk_uid) or mode & 0o022:
        raise InstallError("Unsafe Asterisk configuration owner or writable mode")
    return 0, gid


def container_rpt_owner(path: Path) -> tuple[int, int]:
    """Docker: leave rpt.conf with the account that already runs Asterisk."""
    info = path.stat()
    if info.st_mode & 0o022 or not lifecycle.config_owner_is_trusted(
            info, path.parent.stat(), allow_directory_owner=True):
        raise InstallError("Unsafe Asterisk configuration owner or writable mode")
    return info.st_uid, info.st_gid


def saved_dmr_network(config: dict) -> str:
    """The selected DMR network; without a saved choice TGIF is it, or the first set up."""
    saved = str(config.get("netBridgeDmrNetwork") or "").lower()
    present = [str(item.get("dmrNetwork") or "tgif").lower() for item in config.get("bridges", [])
               if isinstance(item, dict) and item.get("cardType") == "dmr_net"]
    return saved or ("tgif" if "tgif" in present or not present else present[0])


def dmr_net_selected(config: dict, network: str) -> bool:
    """True when this DMR Net bridge's network is the one the Net Bridge has selected.

    Each DMR network is its own Net Bridge mode (saved as netBridgeMode "dmr" plus
    netBridgeDmrNetwork). A Net bridge for any other network installs stopped, so
    two backends never share node 1999's audio ports.
    """
    if str(config.get("netBridgeMode") or "").lower() != "dmr":
        return False
    return saved_dmr_network(config) == network


def is_net(plan: dict) -> bool:
    return str(plan.get("role") or plan["settings"].get("bridge_role") or "standard") == "net"


def file_spec(plan: dict, stage: Path, password: str, creation_id: str,
              static_token: str = "") -> dict[str, tuple[bytes, int]]:
    if not password or len(password) > 128 or any(ord(ch) < 33 or ord(ch) == 127 for ch in password):
        raise InstallError("a valid DMR master credential is required")
    base = plan["resources"]["root"]
    outputs: dict[str, tuple[bytes, int]] = {}
    for folder, name in (("analog", "Analog_Bridge"), ("mmdvm", "MMDVM_Bridge"),
                         ("vocoder", "md380-emu"), ("vocoder", "qemu-arm-static")):
        source = stage / name
        if source.is_symlink() or not source.is_file():
            raise InstallError(f"missing verified binary {name}")
        outputs[f"{base}/{folder}/{name}"] = source.read_bytes(), 0o750
    proxy = HERE.parent / "runtime/dmr/asr-tgif-dmr-proxy.py"
    if not proxy.is_file():
        proxy = HERE / "asr-tgif-dmr-proxy.py"
    if proxy.is_symlink() or not proxy.is_file():
        raise InstallError("direct DMR TGIF proxy is unavailable")
    proxy_data = proxy.read_bytes()
    if (b"TGIF_TARGET_FILE" not in proxy_data or b"banned_callsigns" not in proxy_data
            or b"dmr-local-media-v1" not in proxy_data or b"admin_media_allowed" not in proxy_data):
        raise InstallError("direct DMR TGIF proxy lacks verified direct-mode enforcement support")
    outputs.update({
        f"{base}/analog/Analog_Bridge.ini": (renderer.analog_ini(plan).encode(), 0o640),
        f"{base}/mmdvm/DVSwitch.ini": (renderer.dvswitch_ini(plan).encode(), 0o640),
        f"{base}/mmdvm/MMDVM_Bridge.ini.template": (renderer.mmdvm_template(plan).encode(), 0o640),
        f"{base}/mmdvm/run-mmdvm.sh": (renderer.run_mmdvm(plan).encode(), 0o750),
        f"{base}/mmdvm/asr-tgif-dmr-proxy.py": (proxy_data, 0o750),
        f"{base}/mmdvm/DMRIds.dat": ((f"{plan['settings']['dmr_id']} {plan['settings']['callsign']}\n"
                                      f"{plan['dmrNetworkId']} {plan['settings']['callsign']}\n").encode(), 0o640),
        f"{base}/secrets/master-password": ((password + "\n").encode(), 0o640),
    })
    # Stage the legacy standalone relay for explicit, separately validated
    # migration. Do not switch the active proxy or create a duplicate service.
    legacy_relay = HERE / "bridge-relays/asr-tgif-standalone-relay.py"
    if legacy_relay.is_symlink() or not legacy_relay.is_file():
        raise InstallError("standalone TGIF relay source is unavailable")
    outputs[f"{base}/mmdvm/asr-tgif-standalone-relay.py"] = legacy_relay.read_bytes(), 0o750
    admin = HERE / "asr-dmr-standalone-admin-adapter.py"
    if admin.is_symlink() or not admin.is_file():
        raise InstallError("direct DMR administration adapter is unavailable")
    outputs[f"{base}/admin/asr-dmr-standalone-admin-adapter.py"] = admin.read_bytes(), 0o750
    if is_net(plan) and str(plan["settings"].get("network") or "tgif") == "tgif":
        # Static talkgroup membership is how the managed Net DMR controller
        # moves this TGIF session between destinations. Other networks have no
        # such API; their adapters (asr-dmr-net-networks.py) control the talkgroup.
        token = static_token.strip()
        if not 16 <= len(token) <= 4096 or any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
            raise InstallError("the DMR Net Bridge requires a valid TGIF Static TG API token")
        outputs[plan["resources"]["staticToken"]] = (token + "\n").encode(), 0o600
    for path, content in renderer.unit_texts(plan, creation_id).items():
        outputs[path] = content.encode(), 0o644
    marker = lifecycle.ownership_payload(plan["settings"]["bridge_id"], creation_id)
    # Mark the exact dedicated directories created by this installer. The
    # markers are ordinary transaction outputs, so rollback covers them too.
    marker_bytes = json.dumps(marker, sort_keys=True).encode() + b"\n"
    directories = {Path(base)}
    if is_net(plan):
        # The control process creates transient membership state here.
        # Register the directory, but do not claim mutable contents. A
        # disconnect must remove the known state before lifecycle retirement.
        directories.add(Path(base) / "tgif-run")
    for logical in tuple(outputs):
        path = Path(logical)
        if Path(base) in path.parents:
            directories.update(parent for parent in path.parents
                               if parent == Path(base) or Path(base) in parent.parents)
    for directory in sorted(directories):
        outputs[str(directory / ".asr-bridge-owner.json")] = (marker_bytes, 0o640)
    return outputs


def integration_files(root: Path, plan: dict, outputs: dict[str, tuple[bytes, int]],
                      password: str, creation_id: str) -> None:
    identity, s, p = plan["settings"]["bridge_id"], plan["settings"], plan["ports"]
    config_path = rooted(root, planner.CONFIG)
    config = json.loads(config_path.read_text(encoding="utf-8"))
    entry = {
        "id": identity, "mode": "dmr", "node": str(plan["bridgeNode"]), "title": s["title"],
        "detailTitle": "Connected DMR Clients", "cardType": "standard",
        "architecture": "direct-dvswitch", "instance": identity,
        "backendMode": "managed", "bridgePermission": "self_owned", "clientSource": "local_json",
        "clientUrl": f"/run/asr-direct-dmr-{identity}/dmr-clients.json",
        "fixedDestination": str(s["talkgroup"]), "dmrNetwork": s["network"],
        "dmrNetworkLabel": planner.network_label(s["network"]),
        "dmrCapabilities": planner.network_capabilities(s["network"]),
        "dmrNetworkSchema": planner.NETWORK_SCHEMA,
        "dmrMasterHost": s["master_host"], "dmrMasterPort": s["master_port"],
        "dmrCallsign": s["callsign"],
        "dmrId": str(s["dmr_id"]), "dmrNetworkId": str(plan["dmrNetworkId"]),
        "tgifEssid": "" if s["tgif_essid"] is None else str(s["tgif_essid"]),
        "dmrTimeslot": s["timeslot"], "dmrColorCode": s["color_code"],
        "dmrToAslGainDb": s["dmr_to_asl_gain_db"], "aslToDmrGainDb": s["asl_to_dmr_gain_db"],
        "setupPorts": p, "vocoderService": plan["services"][0],
        "mmdvmService": plan["services"][1], "analogBridgeService": plan["services"][2],
        "adminService": plan["services"][3],
        "credentialRef": f"{plan['resources']['root']}/secrets/master-password",
        "fixedBridgeRecovery": True, "liveAudioVerified": False,
    }
    if s.get("options"):
        entry["dmrOptions"] = s["options"]
    net = is_net(plan)
    if net:
        entry.update({
            "cardType": "dmr_net", "title": s["title"] or "DMR Net Bridge",
            "managedNetControl": True, "fixedBridgeRecovery": False,
            "managedTargetFile": plan["resources"]["netTarget"],
            "allowTune": True, "approvedDestinations": [],
        })
        if str(s.get("network") or "tgif") == "tgif":
            entry["tgifStaticTokenPath"] = plan["resources"]["staticToken"]
        entry.pop("fixedDestination", None)
    bridges = config.setdefault("bridges", [])
    prior_net_ids = [str(item.get("id")) for item in bridges
                     if isinstance(item, dict) and item.get("cardType") in planner.NET_CARD_TYPES
                     and str(item.get("node", "")) == str(planner.NET_NODE) and item.get("id")]
    matches = [index for index, item in enumerate(bridges) if isinstance(item, dict) and item.get("id") == identity]
    if len(matches) > 1:
        raise InstallError("duplicate DMR bridge identity")
    if net and prior_net_ids and str(config.get("netBridgeMode") or "").lower() == "dmr":
        # Record today's selection before adding a network, so the new one cannot become the default.
        config["netBridgeDmrNetwork"] = saved_dmr_network(config)
    if matches:
        previous = bridges[matches[0]]
        if (not net and previous.get("cardType", "standard") == "standard"
                and str(previous.get("node", "")) == str(entry.get("node", ""))):
            for key in ("fixedBridgeRecovery", "manualDisconnect"):
                if isinstance(previous.get(key), bool):
                    entry[key] = previous[key]
        bridges[matches[0]] = entry
    else:
        bridges.append(entry)
    network = str(s.get("network") or "tgif").lower()
    if net and (not prior_net_ids or "netBridgeMode" not in config):
        config["netBridgeMode"] = "dmr"
        config["netBridgeDmrNetwork"] = network
    outputs[planner.CONFIG] = json.dumps(config, indent=2, sort_keys=True).encode() + b"\n", config_path.stat().st_mode & 0o777
    rpt_path = rooted(root, planner.RPT)
    # Net backends share node 1999. Only the selected Net mode owns its
    # rpt.conf section; installing an inactive DMR Net backend leaves the live
    # transport alone and the mode controller performs later swaps.
    if net and not dmr_net_selected(config, network):
        modules_path = rooted(root, planner.MODULES)
        outputs[planner.MODULES] = m17.ensure_usrp_module(modules_path.read_text()).encode(), modules_path.stat().st_mode & 0o777
        integration_secrets(root, outputs, identity, password, creation_id)
        return
    rpt_text = rpt_path.read_text()
    if net:
        for old_id in prior_net_ids:
            if old_id == identity:
                continue
            for prefix in (m17.MANAGED_PREFIX, "; ASR MANAGED "):
                begin, end = f"{prefix}BEGIN {old_id}", f"{prefix}END {old_id}"
                rpt_text = re.sub(rf"(?ms)^[ \t]*{re.escape(begin)}\n.*?^[ \t]*{re.escape(end)}[ \t]*\n?", "", rpt_text)
    rpt = m17.insert_nodes_mapping(rpt_text, plan["bridgeNode"], m17.checked_iax_port(root, plan["iaxBindPort"]))
    # Convert only this bridge's exact owned block to the M17 helper's
    # temporary marker format, so an update can replace its existing node.
    owned_begin = f"; BEGIN ASR BRIDGE {identity} {creation_id}"
    owned_end = f"; END ASR BRIDGE {identity} {creation_id}"
    if owned_begin in rpt or owned_end in rpt:
        if rpt.count(owned_begin) != 1 or rpt.count(owned_end) != 1:
            raise InstallError("direct DMR node ownership markers are incomplete or duplicated")
        rpt = rpt.replace(owned_begin, f"{m17.MANAGED_PREFIX}BEGIN {identity}", 1)
        rpt = rpt.replace(owned_end, f"{m17.MANAGED_PREFIX}END {identity}", 1)
    rpt = m17.upsert_node_section(rpt, identity, plan["bridgeNode"], p["usrp_rx"], p["usrp_tx"])
    label = "DMR Net Bridge" if net else "Direct DMR Bridge"
    rpt = rpt.replace(f"[{plan['bridgeNode']}] ; M17 Bridge ({identity})", f"[{plan['bridgeNode']}] ; {label} ({identity})")
    rpt = rpt.replace(f"{m17.MANAGED_PREFIX}BEGIN {identity}", f"; BEGIN ASR BRIDGE {identity} {creation_id}")
    rpt = rpt.replace(f"{m17.MANAGED_PREFIX}END {identity}", f"; END ASR BRIDGE {identity} {creation_id}")
    outputs[planner.RPT] = rpt.encode(), rpt_path.stat().st_mode & 0o777
    modules_path = rooted(root, planner.MODULES)
    outputs[planner.MODULES] = m17.ensure_usrp_module(modules_path.read_text()).encode(), modules_path.stat().st_mode & 0o777
    integration_secrets(root, outputs, identity, password, creation_id)


def integration_secrets(root: Path, outputs: dict[str, tuple[bytes, int]], identity: str,
                        password: str, creation_id: str) -> None:
    secrets_path = rooted(root, SECRETS)
    secrets = json.loads(secrets_path.read_text()) if secrets_path.is_file() else {"schema": 1, "bridges": {}}
    if not isinstance(secrets, dict) or not isinstance(secrets.get("bridges"), dict):
        raise InstallError("bridge credential store is invalid")
    secrets["bridges"][identity] = {
        "dmrMasterPassword": password,
        "credentialType": "dmr-master",
        "asrOwnership": lifecycle.ownership_payload(identity, creation_id),
    }
    outputs[SECRETS] = json.dumps(secrets, indent=2, sort_keys=True).encode() + b"\n", 0o600


def verify_asterisk(node: int, restart: bool) -> None:
    if restart:
        subprocess.run(["systemctl", "restart", "asterisk.service"], check=True, capture_output=True, text=True)
    for _ in range(20):
        result = subprocess.run(["asterisk", "-rx", f"rpt stats {node}"], capture_output=True, text=True)
        if result.returncode == 0 and f"NODE {node} STATISTICS" in result.stdout:
            return
        time.sleep(0.5)
    raise InstallError(f"Asterisk did not register direct DMR node {node}")


def asterisk_verify_grant(plan: dict):
    """Docker: let the root Asterisk adapter answer `rpt stats` for this new node."""
    if container_backend() is None:
        return contextlib.nullcontext()
    adapter = load("direct_dmr_container_asterisk", "asr-container-asterisk.py")
    return adapter.install_verify_grant(plan["settings"]["bridge_id"], plan["bridgeNode"])


def restart_service(service: str, check: bool = True) -> None:
    """Restart one unit without tripping systemd's start rate limit.

    Restarting vocoder or MMDVM restarts Analog Bridge too (Requires=), and a
    crash-looping unit has already used up its start budget.  Without this,
    systemd answers "Start request repeated too quickly" and the install
    fails with a bare exit status 1.
    """
    subprocess.run(["systemctl", "reset-failed", service], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["systemctl", "restart", service], check=check,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def apply_services(plan: dict, restart_asterisk: bool) -> None:
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    with asterisk_verify_grant(plan):
        verify_asterisk(plan["bridgeNode"], restart_asterisk)
    health = Path(f"/run/asr-direct-dmr-{plan['settings']['bridge_id']}/tgif-health")
    health.unlink(missing_ok=True)
    for service in plan["services"]:
        subprocess.run(["systemctl", "enable", service], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for service in plan["services"]:
        restart_service(service)
    # A dependency restart also restarts Analog Bridge; make sure the last
    # one left every unit started instead of rate-limited.
    for service in plan["services"]:
        subprocess.run(["systemctl", "reset-failed", service], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["systemctl", "start", service], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # TGIF may retain the previous connection briefly during a managed
    # replacement.  Allow the old master session to expire and the new proxy
    # to complete its challenge/response before classifying authentication as
    # failed.  The loop remains bounded so installation still rolls back.
    for _ in range(180):
        if health.is_file() and time.time() - health.stat().st_mtime < 15:
            return
        time.sleep(0.5)
    label = planner.network_label(plan["settings"].get("network") or "tgif")
    raise InstallError(f"{label} authentication did not become healthy")


def stop_services(plan: dict) -> None:
    """Install an inactive Net Bridge backend without leaving it enabled."""
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    for service in reversed(plan["services"]):
        subprocess.run(["systemctl", "disable", "--now", service], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def quiesce_new_services(plan: dict, runner=None) -> None:
    """Stop newly created units while their definitions and runtime ownership exist."""
    runner = runner or subprocess.run
    for service in reversed(plan["services"]):
        runner(["systemctl", "disable", "--now", service], check=True,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        state = runner(["systemctl", "show", "-p", "ActiveState", "--value", service],
                       check=True, capture_output=True, text=True).stdout.strip()
        if state not in {"inactive", "failed"}:
            raise InstallError("New DMR unit did not stop; rollback requires administrator review")
        if state == "failed":
            runner(["systemctl", "reset-failed", service], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def owned_rpt_block(path: Path, identity: str, creation_id: str, *, inactive_net: bool):
    if inactive_net:
        # This backend does not own the shared doorway. Inspect only to
        # reject a contradictory marker; never claim or change its owner.
        if lifecycle.marked_block(path, identity, creation_id, require_root=False) is not None:
            raise InstallError("Inactive DMR must not own the selected Asterisk doorway")
        return None
    found = lifecycle.marked_block(path, identity, creation_id,
                                   allow_directory_owner=container_backend() is not None)
    if found is None:
        raise InstallError("direct DMR Asterisk ownership block is missing")
    return found


def dedicated_ownership(plan: dict, outputs: dict[str, tuple[bytes, int]]) -> list[dict]:
    """Bind every generated dedicated file and directory to this transaction."""
    root = Path(plan["resources"]["root"])
    entries = []
    for logical, (data, _mode) in sorted(outputs.items()):
        path = Path(logical)
        if root not in path.parents:
            continue
        if path.name == ".asr-bridge-owner.json":
            entries.append({"path": str(path.parent), "kind": "directory",
                            "marker": str(path)})
        else:
            entries.append({"path": logical, "kind": "file",
                            "sha256": hashlib.sha256(data).hexdigest()})
    return entries


def validate_owned_edit(root: Path, manifest: dict, plan: dict, outputs: dict) -> bool:
    """Require the old registered files to be intact before refreshing hashes."""
    previous = manifest["ownedPaths"]
    if not any(entry["kind"] == "file" for entry in previous):
        return False  # legacy directory-only records require separate reconciliation
    generated = dedicated_ownership(plan, outputs)
    def inventory(entries):
        return {(entry["path"], entry["kind"]) for entry in entries}
    if inventory(previous) != inventory(generated):
        raise InstallError("DMR edit would change registered resource inventory; reinstall required")
    for entry in previous:
        target = rooted(root, entry["path"])
        if entry["kind"] == "file":
            if not lifecycle.exact_file_is_owned(target, entry["sha256"]):
                raise InstallError("DMR owned file changed outside the installer; reconcile before editing")
        elif (target.is_symlink() or not target.is_dir()
              or lifecycle.read_json_regular(rooted(root, entry["marker"]), root_only=root == Path("/"))
              != lifecycle.ownership_payload(manifest["bridgeId"], manifest["creationId"])):
            raise InstallError("DMR directory ownership changed; reconcile before editing")
    return True


def ownership_manifest(plan: dict, creation_id: str, outputs: dict[str, tuple[bytes, int]], *, inactive_net: bool = False) -> dict:
    identity, root = plan["settings"]["bridge_id"], Path(plan["resources"]["root"])
    units = []
    marker = f"# ASR-BRIDGE-OWNER: {identity} {creation_id}"
    for name in plan["services"]:
        path = Path("/etc/systemd/system") / name
        units.append({"name": name, "unitFile": str(path), "sha256": lifecycle.sha256_path(path),
                      "ownerMarker": marker})
    if inactive_net and not is_net(plan):
        raise InstallError("Inactive doorway reservation requires a Net bridge")
    found = owned_rpt_block(rooted(Path("/"), planner.RPT), identity, creation_id, inactive_net=inactive_net)
    owned = found[1] if found is not None else []
    admin_root = Path("/run/asr-standalone-admin") / identity
    return {
        "schema": 1, "ownership": "asr", "createdBy": lifecycle.CREATED_BY,
        "creationId": creation_id, "bridgeId": identity, "mode": "dmr",
        "role": "net" if is_net(plan) else "standard",
        "mainNode": str(plan["mainNode"]), "bridgeNode": str(plan["bridgeNode"]),
        "asteriskBlocks": ([{"path": planner.RPT, "marker": identity, "creationId": creation_id,
                             "sha256": hashlib.sha256("".join(owned).encode()).hexdigest()}]
                           if found is not None else []),
        "units": units,
        "ownedPaths": dedicated_ownership(plan, outputs),
        "runtimePaths": [{"path": str(admin_root / "capabilities.json"),
                          "marker": str(admin_root / ".asr-bridge-owner.json")}],
        "credentialEntries": [{"path": SECRETS, "rootKey": "bridges", "key": identity,
                               "createdBy": lifecycle.CREATED_BY, "creationId": creation_id}],
        "firewallFiles": [],
        "listeners": [{"protocol": "udp", "port": port} for port in sorted(set(plan["ports"].values()))],
        "topics": [], "createdAt": int(time.time()),
    }


def reinstall_tombstone(path: Path, identity: str, *, root_only: bool = True) -> bytes | None:
    """Validate the exact completed-deletion record before explicit reinstall."""
    if not path.exists() and not path.is_symlink():
        return None
    data = lifecycle.read_json_regular(path, root_only=root_only)
    if (not isinstance(data, dict)
            or set(data) != {"schema", "bridgeId", "creationId", "manifestDigest", "deletedAt"}
            or data["schema"] != 1 or data["bridgeId"] != identity
            or not isinstance(data["deletedAt"], int)
            or not lifecycle.CREATION_RE.fullmatch(str(data["creationId"]))
            or not lifecycle.SHA_RE.fullmatch(str(data["manifestDigest"]))):
        raise InstallError("Invalid DMR reinstall tombstone; administrator reconciliation required")
    return path.read_bytes()


# Creation intents this process persisted; a failed install must not leave one
# behind, or the next attempt is refused as "preflight already pending".
CREATED_INTENTS: list[tuple[str, str]] = []


def discard_created_intents() -> None:
    for bridge_id, creation_id in CREATED_INTENTS:
        path = lifecycle.CREATION_INTENT_ROOT / f"{bridge_id}.json"
        try:
            intent = lifecycle.read_json_regular(path, root_only=True)
            if isinstance(intent, dict) and intent.get("creationId") == creation_id:
                path.unlink()
        except (FileNotFoundError, OSError, ValueError, lifecycle.LifecycleError):
            pass
    CREATED_INTENTS.clear()


def install(*args, **kwargs) -> dict:
    CREATED_INTENTS.clear()
    try:
        return _install(*args, **kwargs)
    except BaseException:
        discard_created_intents()
        raise
    finally:
        CREATED_INTENTS.clear()


def _install(root: Path, settings, stage: Path, password: str, *, expected_digest: str,
            manage_services: bool = False, fail_after: int | None = None,
            static_token: str = "", durable: bool = False) -> dict:
    if manage_services and root != Path("/"):
        raise InstallError("service management is valid only on the real host")
    plan = planner.plan(root, settings)
    if plan["digest"] != expected_digest:
        raise InstallError("preview is stale; preview again")
    sources.verify(stage, "dmr")
    record_logical = plan["resources"]["record"]
    record_path = rooted(root, record_logical)
    old_record = json.loads(record_path.read_text()) if record_path.is_file() else None
    new_lifecycle = False
    refresh_lifecycle = False
    manifest = None
    intent = None
    retired_tombstone = None
    tombstone_logical = str(lifecycle.TOMBSTONE_ROOT / f"{settings.bridge_id}.json")
    tombstone_path = rooted(root, tombstone_logical)
    creation_id = "0" * 32
    if manage_services:
        manifest_path = lifecycle.MANIFEST_ROOT / f"{settings.bridge_id}.json"
        if old_record:
            manifest = lifecycle.validate_manifest(lifecycle.read_json_regular(manifest_path, root_only=True))
            if manifest["bridgeId"] != settings.bridge_id or manifest["mode"] != "dmr":
                raise InstallError("direct DMR lifecycle ownership does not match its installation record")
            if old_record.get("creationId") != manifest["creationId"]:
                raise InstallError("DMR installation record creation identity differs from ownership")
            pending = lifecycle.PENDING_ROOT / f"{settings.bridge_id}.json"
            if pending.exists() or pending.is_symlink():
                raise InstallError("Pending DMR deletion must be reconciled before editing")
            creation_id = manifest["creationId"]
        else:
            pending = lifecycle.PENDING_ROOT / f"{settings.bridge_id}.json"
            if pending.exists() or pending.is_symlink():
                raise InstallError("Complete pending DMR deletion before reinstall")
            retired_tombstone = reinstall_tombstone(tombstone_path, settings.bridge_id)
            intent = lifecycle.preflight_creation({
                "bridgeId": settings.bridge_id, "mode": "dmr", "role": plan.get("role", "standard"),
                "mainNode": str(plan["mainNode"]), "bridgeNode": str(plan["bridgeNode"]),
                "units": plan["services"],
                "runtimePaths": [f"/run/asr-standalone-admin/{settings.bridge_id}/capabilities.json"],
                "firewallFiles": [], "credentialEntry": True,
            }, persist=not durable, root_map=host_root_map())
            creation_id = intent["creationId"]
            new_lifecycle = True
            if not durable:
                CREATED_INTENTS.append((settings.bridge_id, creation_id))
    outputs = file_spec(plan, stage, password, creation_id, static_token)
    if old_record:
        # Legacy records have only a root marker; an edit must not adopt
        # previously unregistered subdirectories. Upgrade ownership separately.
        recorded = set(old_record.get("ownedFiles", []))
        outputs = {path: value for path, value in outputs.items()
                   if not path.endswith("/.asr-bridge-owner.json") or path in recorded}
    integration_files(root, plan, outputs, password, creation_id)
    if manage_services and old_record:
        refresh_lifecycle = validate_owned_edit(root, manifest, plan, outputs)
    allowed = set(old_record.get("ownedFiles", [])) if isinstance(old_record, dict) else set()
    shared = {planner.CONFIG, planner.RPT, planner.MODULES, SECRETS, record_logical}
    for logical in (*outputs, record_logical):
        target = rooted(root, logical)
        if target.exists() and logical not in shared and logical not in allowed:
            raise InstallError(f"pre-existing resource is not owned by this DMR bridge: {logical}")
        if target.exists() and (not target.is_file() or target.is_symlink() or target.stat().st_nlink != 1):
            raise InstallError(f"unsafe managed file: {logical}")
    paths = list(outputs) + [record_logical]
    if retired_tombstone is not None:
        paths.append(tombstone_logical)
    if refresh_lifecycle:
        paths.append(str(manifest_path))
    before = {logical: (rooted(root, logical).read_bytes(), stat.S_IMODE(rooted(root, logical).stat().st_mode))
              if rooted(root, logical).is_file() else None for logical in paths}
    owners = {logical: (rooted(root, logical).stat().st_uid, rooted(root, logical).stat().st_gid)
              if rooted(root, logical).is_file() else None for logical in paths}
    rpt_owner = None
    if manage_services and planner.RPT in outputs:
        # The Asterisk account of a Docker node has no user on this host.
        rpt_owner = (container_rpt_owner(rooted(root, planner.RPT)) if container_backend() is not None
                     else managed_rpt_owner(owners[planner.RPT], outputs[planner.RPT][1],
                                            pwd.getpwnam("asterisk").pw_uid))
    backup = rooted(root, f"/var/lib/allscan-reimagined/bridge-setup/backups/{time.time_ns()}-{settings.bridge_id}")
    backup.mkdir(parents=True, mode=0o700)
    # Persist the actual pre-images before making any changes. A checksum-only
    # manifest cannot support recovery if this installer process is interrupted.
    backup_manifest = {}
    for index, (logical, original) in enumerate(before.items()):
        entry = {"existed": original is not None,
                 "sha256": hashlib.sha256(original[0]).hexdigest() if original is not None else None}
        if original is not None:
            slot = f"{index:04d}.bak"
            atomic(backup / slot, original[0], 0o600)
            entry.update({"backup": slot, "mode": original[1],
                          "uid": owners[logical][0], "gid": owners[logical][1]})
        backup_manifest[logical] = entry
    atomic(backup / "manifest.json",
           (json.dumps(backup_manifest, indent=2, sort_keys=True) + "\n").encode(), 0o600)
    for directory in (backup, backup.parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    # Track only absent directories inside this bridge's dedicated root.
    # Do not recursively delete anything, or remove any shared parent.
    dedicated = rooted(root, plan["resources"]["root"])
    absent_directories = set()
    for logical in outputs:
        parent = rooted(root, logical).parent
        while parent == dedicated or dedicated in parent.parents:
            if not parent.exists() and not parent.is_symlink():
                absent_directories.add(parent)
            parent = parent.parent
    net_inactive = is_net(plan) and not dmr_net_selected(
        json.loads(outputs[planner.CONFIG][0]), str(plan["settings"].get("network") or "tgif").lower())
    record = {"schema": 1, "bridgeType": "dmr", "architecture": "direct-dvswitch",
              "role": plan.get("role", "standard"),
              "bridgeId": settings.bridge_id, "bridgeNode": plan["bridgeNode"],
              "dmrNetworkId": plan["dmrNetworkId"], "ports": plan["ports"],
              "services": plan["services"], "credentialRef": f"{plan['resources']['root']}/secrets/master-password",
              "creationId": creation_id, "lifecycleOwned": manage_services,
              "ownedFiles": sorted(path for path in outputs if path not in shared),
              "provisioningVerified": manage_services and not net_inactive, "liveAudioVerified": False,
              "committedAt": old_record.get("committedAt", int(time.time())) if old_record else int(time.time())}
    record_bytes=(json.dumps(record,indent=2,sort_keys=True)+"\n").encode()
    if manage_services:
        prepare_shared_log_dirs(root, owner_uid=0,
                                bridge_uid=pwd.getpwnam("asr-bridge").pw_uid,
                                bridge_gid=grp.getgrnam("asr-bridge").gr_gid)
    journal = None
    intent_logical = str(lifecycle.CREATION_INTENT_ROOT / f"{settings.bridge_id}.json")
    ownership_logical = str(lifecycle.MANIFEST_ROOT / f"{settings.bridge_id}.json")
    intent_bytes = None
    if durable:
        module = load("native_dmr_journal", "asr-native-install-journal.py")
        expected = {}
        for logical,(data,mode) in {**outputs,record_logical:(record_bytes,0o600)}.items():
            uid,gid = owners[logical] or (os.geteuid(),os.getegid())
            if root == Path("/") and logical.startswith(plan["resources"]["root"] + "/"):
                uid,gid=0,grp.getgrnam("asr-bridge").gr_gid
            if logical == planner.RPT and rpt_owner is not None:
                uid,gid=rpt_owner
            expected[logical]=(data,mode,uid,gid)
        if new_lifecycle:
            # These directories are root-private lifecycle infrastructure,
            # not bridge-owned runtime paths; ensure their required mode.
            lifecycle.ensure_safe_state_root(lifecycle.MANIFEST_ROOT,create=True)
            intent_bytes=(json.dumps({k:v for k,v in intent.items() if k!="ok"},indent=2,sort_keys=True)+"\n").encode()
            expected[intent_logical]=(intent_bytes,0o600,0,0)
            expected[ownership_logical]=None
            if retired_tombstone is not None:
                expected[tombstone_logical]=None
        if refresh_lifecycle:
            expected[ownership_logical]=(before[ownership_logical][0],0o600,0,0)
        journal=module.Journal.prepare(root,"dmr",settings.bridge_id,expected,
            plan["services"] if manage_services else (),systemd=module.Systemd() if manage_services else None,
            net=manage_services and is_net(plan))
    changed = 0
    asterisk_changed = False
    services_attempted = False
    try:
        if journal and intent_bytes is not None:
            journal.write(intent_logical,intent_bytes)
        for logical, (data, mode) in outputs.items():
            if journal:
                if not journal.write(logical,data):
                    continue
            else:
                if before[logical] == (data, mode):
                    continue
                atomic(rooted(root, logical), data, mode)
            changed += 1
            asterisk_changed |= logical in {planner.RPT, planner.MODULES}
            if fail_after is not None and changed >= fail_after:
                raise InstallError("injected apply failure")
        if root == Path("/") and not journal:
            if rpt_owner is not None:
                os.chown(rooted(root, planner.RPT), *rpt_owner)
            group = grp.getgrnam("asr-bridge").gr_gid
            for logical in outputs:
                if logical.startswith(plan["resources"]["root"] + "/"):
                    os.chown(rooted(root, logical), 0, group)
        net_inactive = is_net(plan) and not dmr_net_selected(
            json.loads(rooted(root, planner.CONFIG).read_text()),
            str(plan["settings"].get("network") or "tgif").lower())
        if manage_services:
            if journal:
                journal.touch(plan["services"],radio=asterisk_changed and not net_inactive,reload=True)
            services_attempted = True
            if net_inactive:
                stop_services(plan)
            else:
                apply_services(plan, asterisk_changed)
        if new_lifecycle:
            if retired_tombstone is not None:
                if reinstall_tombstone(tombstone_path, settings.bridge_id) != retired_tombstone:
                    raise InstallError("DMR reinstall tombstone changed during apply")
                if journal:
                    journal.remove(tombstone_logical)
                else:
                    tombstone_path.unlink()
            def journal_ownership(destination,manifest,intent_path):
                data=(json.dumps(manifest,indent=2,sort_keys=True)+"\n").encode()
                journal.update_expected(str(destination),(data,0o600,0,0))
                journal.write(str(destination),data)
                journal.update_expected(str(intent_path),None)
                journal.remove(str(intent_path))
            lifecycle.register_created_manifest(ownership_manifest(plan, creation_id, outputs, inactive_net=net_inactive),
                inactive_net_dmr=net_inactive,commit_writer=journal_ownership if journal else None,
                root_map=host_root_map())
        if refresh_lifecycle:
            refreshed = ownership_manifest(plan, creation_id, outputs, inactive_net=net_inactive)
            refreshed["createdAt"] = manifest["createdAt"]
            lifecycle.validate_manifest(refreshed)
            lifecycle.verify_created_resources(refreshed, host_root_map(), inactive_net_dmr=net_inactive)
            data = (json.dumps(refreshed, indent=2, sort_keys=True) + "\n").encode()
            if journal:
                journal.update_expected(ownership_logical,(data,0o600,0,0))
                journal.write(ownership_logical,data)
            else:
                atomic(manifest_path,data,0o600)
        if journal:
            journal.write(record_logical,record_bytes)
            journal.commit()
        else:
            atomic(record_path,record_bytes,0o600)
        return {"ok": True, "digest": plan["digest"], "bridgeId": settings.bridge_id,
                "bridgeNode": plan["bridgeNode"], "dmrNetworkId": str(plan["dmrNetworkId"]),
                "services": plan["services"], "changedFiles": changed, "backup": str(backup),
                "provisioningVerified": manage_services and not net_inactive, "liveAudioVerified": False}
    except Exception:
        if journal:
            journal.recover()
            raise
        # The unit definitions must still exist when stopping workers. Removing
        # them first leaves systemd unable to reliably retire RuntimeDirectory
        # resources, causing the next creation preflight to reject stale state.
        if manage_services and not old_record and services_attempted:
            quiesce_new_services(plan)
        for logical in reversed(paths):
            target, original = rooted(root, logical), before[logical]
            if original is None:
                target.unlink(missing_ok=True)
            else:
                atomic(target, original[0], original[1]); os.chown(target, *owners[logical])
        # Verify the byte and metadata pre-images rather than silently
        # treating an incomplete rollback as success.
        for logical, original in before.items():
            target = rooted(root, logical)
            if original is None:
                if target.exists() or target.is_symlink():
                    raise InstallError("DMR rollback left an unexpected managed file")
            else:
                info = target.stat()
                if (target.read_bytes() != original[0]
                        or stat.S_IMODE(info.st_mode) != original[1]
                        or (info.st_uid, info.st_gid) != owners[logical]):
                    raise InstallError("DMR rollback verification failed")
        for directory in sorted(absent_directories, key=lambda path: len(path.parts), reverse=True):
            try:
                directory.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                # Preserve unexpected contents. A subsequent setup preflight
                # must refuse adoption rather than deleting an unknown file.
                pass
        if manage_services:
            subprocess.run(["systemctl", "daemon-reload"], check=False)
            if old_record:
                if asterisk_changed:
                    subprocess.run(["systemctl", "restart", "asterisk.service"], check=False)
                for service in plan["services"]:
                    subprocess.run(["systemctl", "enable", service], check=False,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for service in plan["services"]:
                    restart_service(service, check=False)
            else:
                if asterisk_changed:
                    subprocess.run(["systemctl", "restart", "asterisk.service"], check=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if new_lifecycle:
            if manifest_path.exists() and not manifest_path.is_symlink():
                registered = lifecycle.read_json_regular(manifest_path, root_only=True)
                if (registered.get("bridgeId") == settings.bridge_id
                        and registered.get("creationId") == creation_id):
                    manifest_path.unlink()
            intent_path = lifecycle.CREATION_INTENT_ROOT / f"{settings.bridge_id}.json"
            try:
                intent = lifecycle.read_json_regular(intent_path, root_only=True)
                if (isinstance(intent, dict) and intent.get("bridgeId") == settings.bridge_id
                        and intent.get("creationId") == creation_id):
                    intent_path.unlink()
            except (FileNotFoundError, OSError, ValueError):
                pass
        raise
