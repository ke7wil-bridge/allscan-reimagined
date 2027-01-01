#!/usr/bin/env python3
"""Transactional Beacon provisioning for native ASL3.

Fresh installs use the separately downloaded vendor executable; ASR never
bundles it. The vendor config stays root-only, and the web-facing plan never
contains the room credential. No Asterisk restart without explicit approval.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import importlib.util
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("beacon_install_plan", HERE / "asr-bridge-setup-beacon.py")
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)

BASE = "https://tiles.qso1.net/beacon-link/"
STATE = "/var/lib/allscan-reimagined/bridge-setup/installations/beacon.json"
SERVICE = "beacon-link.service"
COLLECTOR = "allscan-reimagined-standard-bridge-status.service"
UNIT = b"""[Unit]
Description=QSO One Beacon link
After=network-online.target asterisk.service sound.target
Wants=network-online.target

[Service]
ExecStart=/usr/local/bin/beacon-link
Restart=always
RestartSec=5
User=root

[Install]
WantedBy=multi-user.target
"""


class InstallError(RuntimeError):
    pass


INSTALLER_URL = BASE + "install.sh"
MIN_VERSION = (1, 1, 8)
# Do not inherit BEACON_DOWNLOAD, BEACON_PANEL, shell startup hooks, proxy
# overrides or user-controlled PATH from the panel process.
INSTALLER_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root",
                 "LANG": "C", "LC_ALL": "C"}
VENDOR_PATHS = frozenset((planner.RUNTIME, planner.VENDOR_CONFIG, planner.UNIT))


def validate_link_key(key: object, main_node: str) -> str:
    if not isinstance(key, str) or not re.fullmatch(
            r"QL1-" + re.escape(main_node) + r"-[A-Za-z0-9_-]{12,128}", key):
        raise InstallError("Enter an authorized Beacon link key for this node.")
    return key


def vendor_install(key: str, main_node: str, *, runner=subprocess.run) -> None:
    """Fetch the unmodified official installer and run its documented argv contract.

    This primitive is not a transaction or an endpoint allocation mechanism.
    It must only be called after native provisioning qualification. Vendor argv
    is transient but visible to privileged process/audit observers; the caller
    must verify that the host does not persist command arguments or stdin.
    """
    key = validate_link_key(key, main_node)
    if os.geteuid() != 0:
        raise InstallError("Beacon vendor installation requires the native root helper.")
    try:
        fetched = runner(
            ["/usr/bin/curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
             "--max-time", "60", "--max-filesize", "262144", INSTALLER_URL],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(INSTALLER_ENV), timeout=65, check=False)
    except (OSError, subprocess.SubprocessError):
        raise InstallError("Beacon installer download failed.") from None
    if fetched.returncode != 0 or not isinstance(fetched.stdout, bytes) or not (
            0 < len(fetched.stdout) <= 262144) or not fetched.stdout.startswith(b"#!"):
        raise InstallError("Beacon installer download failed.")
    try:
        result = runner(["/bin/sh", "-s", "--", key, "-panel", "asr"],
                        input=fetched.stdout, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, env=dict(INSTALLER_ENV),
                        timeout=180, check=False)
    except (OSError, subprocess.SubprocessError):
        # Subprocess exceptions may include argv, including the key.
        raise InstallError("Beacon installer failed; inspect vendor state locally.") from None
    if result.returncode:
        raise InstallError("Beacon installer failed; inspect vendor state locally.")


def supported_runtime_version(value: object) -> bool:
    if not isinstance(value, str):
        return False
    match = re.fullmatch(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})", value)
    return bool(match and tuple(map(int, match.groups())) >= MIN_VERSION)


def fetch_runtime() -> bytes:
    # Only synthetic fixture injection may exercise the old transaction.
    # No fallback may download the vendor binary directly.
    raise InstallError("Direct Beacon runtime download is prohibited; use the official installer.")


def atomic(path: Path, data: bytes, mode: int, owner: tuple[int, int] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            if owner is not None:
                os.fchown(f.fileno(), *owner)
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(name).unlink(missing_ok=True)


def run(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
    if result.returncode:
        raise InstallError(f"service operation failed: {args[0]} {args[1]}")
    return result.stdout


def is_service(state: str, service: str) -> bool:
    return subprocess.run(("systemctl", state, "--quiet", service), capture_output=True, timeout=15).returncode == 0


def verify(plan: dict[str, Any]) -> None:
    for _ in range(30):
        try:
            status = json.loads(Path("/run/beacon-link/status.json").read_text())
            from datetime import datetime
            heartbeat = datetime.fromisoformat(status["heartbeat"].replace("Z", "+00:00")).timestamp()
            if (status["schema"] == 1 and -2 <= time.time() - heartbeat <= 5
                    and status["runtime"]["running"] is True
                    and status["bridge"]["connected"] is True
                    and str(status["bridge"]["target"]) == plan["mainNode"]
                    and is_service("is-active", SERVICE)):
                links = run("/usr/sbin/asterisk", "-rx", f"rpt nodes {plan['mainNode']}")
                if re.search(r"\bT" + str(plan["bridgeNode"]) + r"\b", links):
                    return
        except (OSError, ValueError, KeyError, TypeError, InstallError):
            pass
        time.sleep(1)
    raise InstallError("Beacon room and AllStar transport were not both verified")


FRESH_PENDING = planner.FRESH_PENDING


qa_enabled = planner.qa_enabled


def assert_no_direct_links(main_node: str) -> None:
    output = run("/usr/sbin/asterisk", "-rx", f"rpt lstats {main_node}")
    # Refuse unrecognized CLI output as well as any direct link.
    if not all(word in output for word in ("NODE", "DIRECTION", "CONNECT STATE")):
        raise InstallError("Cannot verify that the test node is isolated.")
    if re.search(r"(?m)^\s*\S+\s+\S+\s+\d+\s+(?:IN|OUT)\b", output):
        raise InstallError("Disconnect all other direct AllStar and bridge links before Beacon QA.")
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 2 or not lines[1].startswith("----"):
        raise InstallError("Test node link table is not empty.")


def qa_vendor_stage(root: Path, plan: dict[str, Any], request: dict[str, Any], *,
                    installer: Callable[[str, str], None] = vendor_install,
                    isolation_check: Callable[[str], None] = assert_no_direct_links) -> dict[str, Any]:
    """First vendor stage: no ASR card or Asterisk configuration is changed."""
    if not qa_enabled(root, plan["mainNode"]):
        raise InstallError("Beacon fresh installation is paused pending upstream installer qualification.")
    if request.get("vendorDownloadApproved") is not True:
        raise InstallError("Vendor download authorization is required.")
    key = validate_link_key(request.get("linkKey"), plan["mainNode"])
    marker = planner.path(root, FRESH_PENDING)
    if marker.exists():
        raise InstallError("An earlier Beacon installation requires review before retrying.")
    isolation_check(plan["mainNode"])
    for logical in VENDOR_PATHS:
        if planner.path(root, logical).exists():
            raise InstallError("Existing vendor files detected; fresh QA installation refused.")
    atomic(marker, b'{"schema":1,"operation":"install","state":"pending"}\n', 0o600)
    try:
        installer(key, plan["mainNode"])
        if not all(planner.path(root, logical, required=True).is_file() for logical in VENDOR_PATHS):
            raise InstallError("Vendor installation did not create expected files.")
        config = planner.path(root, planner.VENDOR_CONFIG, required=True)
        if config.stat().st_uid != 0 or stat.S_IMODE(config.stat().st_mode) != 0o600:
            raise InstallError("Vendor config is not private.")
        if [line.partition("=")[2].strip() for line in config.read_text().splitlines()
                if line.startswith("panel=")] != ["asr"]:
            raise InstallError("Vendor panel attribution not confirmed.")
        planner.vendor_transport(root, plan["bridgeNode"])
        for logical, prior in plan["hostState"].items():
            if hashlib.sha256(planner.path(root, logical, required=True).read_bytes()).hexdigest() != prior:
                raise InstallError("Installer changed ASR or Asterisk configuration unexpectedly.")
    except Exception:
        raise InstallError("Beacon vendor stage requires review; do not retry until recovered.") from None
    atomic(marker, b'{"schema":1,"operation":"install","state":"vendor-installed"}\n', 0o600)
    return {"ok": True, "vendorStageOnly": True, "bridgeNode": plan["bridgeNode"],
            "provisioningVerified": False,
            "message": "Official Beacon installer completed. Local AllStar transport setup and verification are pending."}


def enrollment_bytes(plan: dict[str, Any]) -> bytes:
    return (json.dumps({"schema":1,"bridgeType":"beacon","bridgeId":"beacon",
             "bridgeNode":plan["bridgeNode"],"ports":plan["ports"],"service":SERVICE,
             "vendorRuntimeOwned":True,"provisioningVerified":True},sort_keys=True)+"\n").encode()


def write_native_enrollment(root: Path, config_bytes: bytes, enrollment: bytes, metadata: list[int]) -> str:
    module = planner.load("asr_native_beacon_activation_journal", "asr-native-install-journal.py")
    journal = module.Journal.prepare(root,"beacon","beacon",{
        planner.CONFIG:(config_bytes,*metadata),
        STATE:(enrollment,0o600,os.geteuid(),os.getegid())},(COLLECTOR,),systemd=module.Systemd())
    journal.write(planner.CONFIG,config_bytes)
    journal.write(STATE,enrollment)
    journal.touch((COLLECTOR,))
    run("systemctl","enable","--now",COLLECTOR)
    if not is_service("is-active",COLLECTOR):
        raise InstallError("Beacon status collector did not start.")
    journal.commit()
    return str(journal.directory)


def clear_activation_marker(marker: Path) -> None:
    marker.unlink()
    fd=os.open(marker.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reconcile_native_enrollment(root: Path) -> dict[str, Any]:
    """Complete only a previously verified vendor transport; never touch the vendor or radio."""
    record=planner.fresh_pending_record(root)
    if record is None:
        return {"ok":True,"recovery":"no-pending-transaction"}
    if record["state"]!="transport-verified":
        return {"ok":False,"recovery":"beacon-vendor-review-required",
                "vendorRecoveryReviewRequired":True}
    if not qa_enabled(root,record["mainNode"]):
        raise InstallError("Beacon enrollment recovery requires the existing QA authorization.")
    plan=planner.plan(root,{"bridgeNode":record["bridgeNode"],"title":record["title"]})
    if (not plan["adoptExisting"] or not plan["runtimePresent"] or plan["mainNode"]!=record["mainNode"]
            or {k:v for k,v in plan["hostState"].items() if k!=planner.CONFIG}!=record["radioState"]):
        raise InstallError("Beacon transport changed; preserve recovery evidence for review.")
    facts=runtime_readiness(root,plan["mainNode"])
    if not all(facts[k] for k in ("versionSupported","connected","panelAsr","configPrivate")):
        raise InstallError("Beacon runtime readiness not verified; preserve recovery evidence.")
    verify(plan)
    validate_update_links(plan,run("/usr/sbin/asterisk","-rx",f"rpt lstats {plan['mainNode']}"))
    config=planner.path(root,planner.CONFIG,required=True)
    state=planner.path(root,STATE)
    st=config.stat()
    metadata=[stat.S_IMODE(st.st_mode),st.st_uid,st.st_gid]
    if metadata!=record["configMetadata"]:
        raise InstallError("ASR configuration metadata changed during recovery.")
    current=hashlib.sha256(config.read_bytes()).hexdigest()
    enrollment=enrollment_bytes(plan)
    if hashlib.sha256(enrollment).hexdigest()!=record["ownerAfter"]:
        raise InstallError("Beacon enrollment intent differs; preserve recovery evidence.")
    if current==record["configBefore"] and not state.exists():
        output=planner.integration_files(root,plan)[planner.CONFIG]
        if hashlib.sha256(output).hexdigest()!=record["configAfter"]:
            raise InstallError("ASR configuration intent differs; preserve recovery evidence.")
        backup=write_native_enrollment(root,output,enrollment,metadata)
    elif current==record["configAfter"] and state.is_file():
        st=state.stat()
        if (stat.S_IMODE(st.st_mode)!=0o600 or st.st_uid!=os.geteuid()
                or state.read_bytes()!=enrollment or not is_service("is-active",COLLECTOR)):
            raise InstallError("Committed Beacon enrollment differs; preserve recovery evidence.")
        backup=None
    else:
        raise InstallError("Unrelated or partial Beacon state; preserve recovery evidence.")
    clear_activation_marker(planner.path(root,FRESH_PENDING,required=True))
    return {"ok":True,"recovery":"verified-forward-completion","bridgeId":"beacon",
            "bridgeNode":plan["bridgeNode"],"provisioningVerified":True,"backup":backup}


def qa_activate(root: Path, plan: dict[str, Any], request: dict[str, Any], *, durable=False) -> dict[str, Any]:
    """Resume the approved QA install using the vendor's native Asterisk command."""
    if not qa_enabled(root, plan["mainNode"]) or not plan.get("vendorActivationPending"):
        raise InstallError("Beacon vendor activation is not qualified.")
    if request.get("allowRestart") is not True:
        raise InstallError("Approve the Asterisk restart before activation.")
    if request.get("linkKey"):
        raise InstallError("Activation must not submit a link key. Refresh Settings and check setup again.")
    assert_no_direct_links(plan["mainNode"])
    facts = runtime_readiness(root, plan["mainNode"])
    if not all(facts[name] for name in ("versionSupported", "connected", "panelAsr", "configPrivate")):
        raise InstallError("Beacon runtime readiness not verified.")
    if planner.vendor_transport(root, plan["bridgeNode"]) != plan["ports"]:
        raise InstallError("Vendor transport differs from the validated QA plan.")
    block = planner.block(plan["bridgeNode"], plan["iaxPort"], plan["ports"])
    proposed = run(planner.RUNTIME, "asterisk")
    if proposed.count(block) != 1:
        raise InstallError("Vendor Asterisk preview differs from the validated transport.")
    if planner.plan(root, {"bridgeNode":plan["bridgeNode"],"title":plan["title"]})["digest"] != plan["digest"]:
        raise InstallError("Host changed; check setup again.")
    marker = planner.path(root, FRESH_PENDING, required=True)
    if planner.fresh_pending_state(root) != "vendor-installed":
        raise InstallError("Beacon vendor activation marker is invalid; administrator review required.")
    state = planner.path(root, STATE)
    if state.exists():
        raise InstallError("Existing ownership record requires review.")
    config = planner.path(root, planner.CONFIG, required=True)
    original = config.read_bytes()
    st = config.stat()
    rpt = planner.path(root, planner.RPT, required=True)
    before_rpt = rpt.read_text()
    atomic(marker, b'{"schema":1,"operation":"install","state":"activation-pending"}\n', 0o600)
    try:
        run(planner.RUNTIME, "asterisk", "-apply")
        after_rpt = rpt.read_text()
        if after_rpt.count(block) != 1 or after_rpt.replace(block,"",1).rstrip() != before_rpt.rstrip():
            raise InstallError("Vendor Asterisk apply changed unrelated routing.")
        for logical, prior in plan["hostState"].items():
            if logical in (planner.RPT, planner.MODULES):
                continue
            if hashlib.sha256(planner.path(root,logical,required=True).read_bytes()).hexdigest() != prior:
                raise InstallError("Unrelated configuration changed.")
        post = planner.plan(root, {"bridgeNode":plan["bridgeNode"],"title":plan["title"]})
        if not post["adoptExisting"]:
            raise InstallError("Vendor transport could not be verified.")
        assert_no_direct_links(plan["mainNode"])
        run("systemctl","restart","asterisk.service")
        verify(post)
        outputs = planner.integration_files(root,post)
        if config.read_bytes() != original:
            raise InstallError("ASR configuration changed during activation.")
        # Only the ASR card and enrollment are written by ASR. Vendor
        # runtime/config/unit and Asterisk files remain vendor-managed.
        enrollment=enrollment_bytes(post)
        backup=None
        if durable:
            metadata=[stat.S_IMODE(st.st_mode),st.st_uid,st.st_gid]
            record={"schema":2,"operation":"install","state":"transport-verified",
                    "mainNode":post["mainNode"],"bridgeNode":post["bridgeNode"],"title":post["title"],
                    "configBefore":hashlib.sha256(original).hexdigest(),
                    "configAfter":hashlib.sha256(outputs[planner.CONFIG]).hexdigest(),
                    "ownerAfter":hashlib.sha256(enrollment).hexdigest(),
                    "configMetadata":metadata,
                    "radioState":{k:v for k,v in post["hostState"].items() if k!=planner.CONFIG}}
            atomic(marker,(json.dumps(record,sort_keys=True)+"\n").encode(),0o600)
            backup=write_native_enrollment(root,outputs[planner.CONFIG],enrollment,metadata)
        else:
            atomic(config,outputs[planner.CONFIG],stat.S_IMODE(st.st_mode),(st.st_uid,st.st_gid))
            atomic(state,enrollment,0o600)
            run("systemctl","enable","--now",COLLECTOR)
            if not is_service("is-active",COLLECTOR):
                raise InstallError("Beacon status collector did not start.")
        clear_activation_marker(marker)
    except Exception:
        raise InstallError("Beacon activation requires recovery review; prior state is not guaranteed.") from None
    result={"ok":True,"bridgeNode":post["bridgeNode"],"provisioningVerified":True,
            "message":"Beacon installed and AllStar transport verified."}
    if durable:
        result["backup"]=backup
    return result


def install(root: Path, request: dict[str, Any], *, manage_services: bool = False,
            runtime_source: Callable[[], bytes] = fetch_runtime,
            fail_after: int | None = None, durable: bool = False) -> dict[str, Any]:
    if set(request) - {"bridgeNode", "title", "planDigest", "allowRestart", "linkKey", "vendorDownloadApproved"}:
        raise InstallError("unsupported Beacon install fields")
    if manage_services and (root != Path("/") or os.geteuid() != 0):
        raise InstallError("live provisioning requires the native root helper")
    if root == Path("/") and not manage_services:
        raise InstallError("fixture-only mode cannot write to the live host")
    if manage_services and any(planner.path(root, p).exists() for p in (UPDATE_PENDING, REMOVE_PENDING)):
        raise InstallError("Previous Beacon operation requires recovery review.")
    plan = planner.plan(root, {k: request[k] for k in ("bridgeNode", "title") if k in request})
    if plan["digest"] != request.get("planDigest"):
        raise InstallError("preview is stale; preview again")
    if plan["asteriskRestartRequired"] and request.get("allowRestart") is not True:
        raise InstallError("Asterisk restart requires explicit approval")
    if durable and manage_services:
        # The existing node-specific lifecycle gate remains mandatory.
        if plan.get("vendorStageOnly") is True:
            if request.get("allowRestart") is True:
                raise InstallError("Vendor stage must not authorize a radio restart; preview activation separately.")
            return qa_vendor_stage(root, plan, request)
        if plan.get("vendorActivationPending") is True:
            return qa_activate(root, plan, request, durable=True)
    if durable:
        # The upstream two-stage operation cannot be rolled back by the ASR
        # journal. Native backup recovery can currently adopt only a verified
        # pre-existing vendor transport; do not start or resume a vendor
        # transaction under the old single-stage recovery contract.
        if not plan["runtimePresent"] or not plan["adoptExisting"] or plan.get("vendorActivationPending"):
            raise InstallError("Backup-driven fresh Beacon installation requires separate upstream lifecycle qualification.")
        if any(planner.path(root, p).exists() for p in (FRESH_PENDING, UPDATE_PENDING, REMOVE_PENDING)):
            raise InstallError("Previous Beacon operation requires recovery review.")
        if plan["asteriskRestartRequired"]:
            raise InstallError("Backup-driven Beacon adoption requires an already configured radio transport.")
        if manage_services:
            facts = runtime_readiness(root, plan["mainNode"])
            if not all(facts[k] for k in ("versionSupported", "connected", "panelAsr", "configPrivate")):
                raise InstallError("Existing Beacon runtime must be qualified before backup-driven adoption.")
            verify(plan)
    if manage_services and plan.get("vendorActivationPending"):
        return qa_activate(root, plan, request, durable=True)
    if manage_services and any(planner.path(root, p).exists() for p in (FRESH_PENDING, UPDATE_PENDING, REMOVE_PENDING)):
        raise InstallError("Beacon operation is pending review; do not retry through the legacy path.")
    fresh = not plan["runtimePresent"]
    if fresh and manage_services:
        return qa_vendor_stage(root, plan, request)
    outputs = planner.integration_files(root, plan)
    if durable:
        # Existing vendor routing must remain byte-identical during adoption.
        for logical in (planner.RPT, planner.MODULES):
            if outputs[logical] != planner.path(root, logical, required=True).read_bytes():
                raise InstallError("Backup-driven Beacon adoption cannot change radio configuration.")
            del outputs[logical]
    if fresh:
        if request.get("vendorDownloadApproved") is not True:
            raise InstallError("vendor download authorization is required")
        key = validate_link_key(request.get("linkKey"), plan["mainNode"])
        binary = runtime_source()
        if not isinstance(binary, bytes) or not binary.startswith(b"\x7fELF"):
            raise InstallError("invalid Beacon executable")
        outputs.update({
            planner.RUNTIME: binary,
            planner.VENDOR_CONFIG: (f"key={key}\napi=https://beacon-api.qso1.net\nprivate={plan['bridgeNode']}\n"
                                    f"usrp-listen=127.0.0.1:{plan['ports']['usrp_rx']}\n"
                                    f"usrp-peer=127.0.0.1:{plan['ports']['usrp_tx']}\nconnect=yes\n").encode(),
            planner.UNIT: UNIT,
        })
    elif request.get("linkKey"):
        raise InstallError("existing runtime adoption does not accept a replacement key")
    # Recheck inventory after network download and before changing files.
    if planner.plan(root, {k: request[k] for k in ("bridgeNode", "title") if k in request})["digest"] != plan["digest"]:
        raise InstallError("host configuration changed; preview again")
    record = planner.path(root, STATE)
    if record.exists():
        previous = json.loads(record.read_text())
        if previous.get("bridgeType") != "beacon" or previous.get("bridgeNode") != plan["bridgeNode"]:
            raise InstallError("Beacon ownership record conflicts with requested setup")
    else:
        previous = {}
    outputs[STATE] = (json.dumps({"schema": 1, "bridgeType": "beacon", "bridgeId": "beacon",
                                 "bridgeNode": plan["bridgeNode"], "ports": plan["ports"],
                                 "service": SERVICE, "vendorRuntimeOwned": fresh or previous.get("vendorRuntimeOwned") is True,
                                 "provisioningVerified": manage_services}, sort_keys=True, indent=2) + "\n").encode()
    paths = {logical: planner.path(root, logical) for logical in outputs}
    before = {}
    modes = {planner.RUNTIME: 0o755, planner.VENDOR_CONFIG: 0o600, planner.UNIT: 0o644, STATE: 0o600}
    for logical, path in paths.items():
        if path.exists():
            st = path.stat()
            before[logical] = (path.read_bytes(), stat.S_IMODE(st.st_mode), (st.st_uid, st.st_gid))
        else:
            before[logical] = None
    backup_root = root / "var/lib/allscan-reimagined/bridge-setup/backups"
    for parent in (backup_root, *backup_root.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise InstallError("unsafe backup directory")
    backup = backup_root / f"{time.time_ns()}-beacon"
    backup.mkdir(parents=True, mode=0o700)
    os.chmod(backup, 0o700)
    manifest = {}
    for i, (logical, original) in enumerate(before.items()):
        if logical in VENDOR_PATHS:
            continue
        if original is None:
            manifest[logical] = None
        else:
            data, mode, owner = original
            name = f"file-{i}"
            atomic(backup / name, data, 0o600)
            manifest[logical] = {"file": name, "mode": mode, "uid": owner[0], "gid": owner[1],
                                 "sha256": hashlib.sha256(data).hexdigest()}
    atomic(backup / "manifest.json", (json.dumps(manifest, sort_keys=True) + "\n").encode(), 0o600)
    was_active = is_service("is-active", SERVICE) if manage_services else False
    was_enabled = is_service("is-enabled", SERVICE) if manage_services else False
    collector_active = is_service("is-active", COLLECTOR) if manage_services else False
    collector_enabled = is_service("is-enabled", COLLECTOR) if manage_services else False
    recovery_timer = "allscan-reimagined-fixed-bridge-recovery.timer"
    recovery_active = is_service("is-active", recovery_timer) if manage_services else False
    recovery_enabled = is_service("is-enabled", recovery_timer) if manage_services else False
    recovery_touched = False
    collector_touched = False
    service_touched = False
    asterisk_touched = False
    journal = None
    # The native journal also protects ordinary adoption/keying upgrades.
    # Fresh vendor installation is handled separately; fixture-only fresh
    # installation never puts vendor-managed files in this journal.
    if durable or not fresh:
        module = planner.load("asr_native_beacon_journal", "asr-native-install-journal.py")
        expected = {}
        for logical, data in outputs.items():
            original = before[logical]
            mode = modes.get(logical, original[1] if original else 0o640)
            uid, gid = original[2] if original else (os.geteuid(), os.getegid())
            expected[logical] = (data, mode, uid, gid)
        services = (COLLECTOR,) if durable else (SERVICE, COLLECTOR, recovery_timer)
        journal = module.Journal.prepare(root, "beacon", "beacon", expected,
            services if manage_services else (),
            systemd=module.Systemd() if manage_services else None)
    changed = []
    try:
        if manage_services and plan["asteriskRestartRequired"] and was_active:
            if journal:
                journal.touch((SERVICE,))
            service_touched = True
            run("systemctl", "stop", SERVICE)
        for logical, data in outputs.items():
            original = before[logical]
            mode = modes.get(logical, original[1] if original else 0o640)
            if original is not None and original[:2] == (data, mode):
                continue
            if journal:
                journal.write(logical, data)
            else:
                atomic(paths[logical], data, mode, original[2] if original else None)
            changed.append(logical)
            if fail_after is not None and len(changed) >= fail_after:
                raise InstallError("injected transaction failure")
        if manage_services:
            if fresh:
                if journal:
                    journal.touch(reload=True)
                run("systemctl", "daemon-reload")
            if plan["asteriskRestartRequired"]:
                if journal:
                    journal.touch(radio=True)
                asterisk_touched = True
                run("systemctl", "restart", "asterisk.service")
            if not durable and (not was_enabled or not was_active or plan["asteriskRestartRequired"]):
                if journal:
                    journal.touch((SERVICE,))
                service_touched = True
                run("systemctl", "enable", "--now", SERVICE)
            verify(plan)
            if not collector_active or not collector_enabled:
                if journal:
                    journal.touch((COLLECTOR,))
                collector_touched = True
                run("systemctl", "enable", "--now", COLLECTOR)
            if not durable and (not recovery_active or not recovery_enabled):
                if journal:
                    journal.touch((recovery_timer,))
                recovery_touched = True
                run("systemctl", "enable", "--now", recovery_timer)
        if journal:
            journal.commit()
        return {"ok": True, "bridgeId": "beacon", "bridgeNode": plan["bridgeNode"],
                "backup": str(backup), "changedFiles": len(changed),
                "provisioningVerified": manage_services, "adoptExisting": plan["adoptExisting"]}
    except Exception as exc:
        if journal:
            try:
                journal.recover()
            except Exception as rollback:
                raise InstallError("Beacon installation interrupted; preserve native recovery journal") from rollback
            raise InstallError("Beacon installation failed; previous configuration restored") from exc
        try:
            service_errors = []
            def restore_service(*args: str) -> None:
                try:
                    run(*args)
                except Exception:
                    service_errors.append(args[1])
            if manage_services and recovery_touched:
                if not recovery_active:
                    restore_service("systemctl", "stop", recovery_timer)
                if not recovery_enabled:
                    restore_service("systemctl", "disable", recovery_timer)
            if manage_services and service_touched:
                restore_service("systemctl", "stop", SERVICE)
                if not was_enabled:
                    restore_service("systemctl", "disable", SERVICE)
            if manage_services and collector_touched:
                if not collector_active:
                    restore_service("systemctl", "stop", COLLECTOR)
                if not collector_enabled:
                    restore_service("systemctl", "disable", COLLECTOR)
            for logical in reversed(changed):
                original = before[logical]
                if original is None:
                    paths[logical].unlink(missing_ok=True)
                else:
                    atomic(paths[logical], *original)
            if manage_services:
                if fresh:
                    restore_service("systemctl", "daemon-reload")
                if asterisk_touched:
                    restore_service("systemctl", "restart", "asterisk.service")
                if service_touched and was_active:
                    restore_service("systemctl", "start", SERVICE)
                if service_errors:
                    raise InstallError("rollback service operation failed")
            for logical in changed:
                original = before[logical]
                path = paths[logical]
                if original is None and path.exists() or original is not None and (
                        not path.is_file() or path.read_bytes() != original[0]
                        or stat.S_IMODE(path.stat().st_mode) != original[1]):
                    raise InstallError("rollback verification failed")
        except Exception as rollback:
            raise InstallError(f"Beacon installation failed; rollback requires review of {backup}") from rollback
        raise InstallError("Beacon installation failed; previous configuration restored") from exc


def runtime_readiness(root: Path, main_node: str, *, now: float | None = None) -> dict[str, Any]:
    """Only allowlisted, non-secret facts from the local vendor status/config."""
    from datetime import datetime
    result = {"version": None, "versionSupported": False, "statusFresh": False,
              "connected": False, "panelAsr": False, "configPrivate": False}
    try:
        path = planner.path(root, "/run/beacon-link/status.json", required=True)
        if path.stat().st_size > 2_000_000:
            return result
        status = json.loads(path.read_text())
        version = status["runtime"]["version"]
        if isinstance(version, str) and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", version):
            result["version"] = version
            result["versionSupported"] = supported_runtime_version(version)
        heartbeat = datetime.fromisoformat(status["heartbeat"].replace("Z", "+00:00")).timestamp()
        fresh = status["schema"] == 1 and -2 <= (time.time() if now is None else now) - heartbeat <= 5
        result["statusFresh"] = fresh
        result["connected"] = bool(fresh and status["runtime"]["running"] is True
                                   and status["bridge"]["connected"] is True
                                   and str(status["bridge"]["target"]) == main_node)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, planner.PlanError):
        pass
    try:
        config = planner.path(root, planner.VENDOR_CONFIG, required=True)
        st = config.stat()
        result["configPrivate"] = bool(st.st_mode & 0o077 == 0 and
                                       (root != Path("/") or st.st_uid == 0))
        if result["configPrivate"] and st.st_size <= 65536:
            result["panelAsr"] = [line.partition("=")[2].strip() for line in config.read_text().splitlines()
                                  if line.startswith("panel=")] == ["asr"]
    except (OSError, ValueError, planner.PlanError):
        pass
    return result


def lifecycle_plan(root: Path) -> dict[str, Any]:
    """Only manage an explicitly enrolled installation; never claim external files."""
    cfg = json.loads(planner.path(root, planner.CONFIG, required=True).read_text())
    cards = [b for b in cfg.get("bridges", []) if isinstance(b, dict) and (b.get("id") == "beacon" or b.get("mode") == "beacon")]
    record_path = planner.path(root, STATE)
    if not record_path.exists():
        if not cards:
            raise InstallError("Beacon is no longer enrolled in ASR. Refresh Settings before making changes.")
        raise InstallError("Beacon ownership record is missing. No changes made; ask an administrator to review the installation.")
    record = json.loads(record_path.read_text())
    if record.get("schema") != 1 or record.get("bridgeType") != "beacon" or record.get("bridgeId") != "beacon":
        raise InstallError("Invalid Beacon ownership record.")
    if any(b.get("id") != "beacon" or b.get("mode") != "beacon" for b in cards):
        raise InstallError("Beacon ownership does not match configured card.")
    if len(cards) != 1 or str(cards[0].get("node")) != str(record.get("bridgeNode")):
        raise InstallError("Beacon ownership does not match configured card.")
    plan = planner.plan(root, {"bridgeNode": record["bridgeNode"], "title": cards[0].get("title", "Beacon")})
    if not plan["adoptExisting"] or not plan["runtimePresent"]:
        raise InstallError("Beacon installation differs from its enrolled configuration.")
    if record.get("ports") != plan["ports"] or cards[0].get("setupPorts") != plan["ports"]:
        raise InstallError("Beacon endpoint ownership differs from the vendor transport.")
    owned = record.get("vendorRuntimeOwned") is True
    # Fingerprint the executable and unit, never publish a credential-file hash.
    for logical in (planner.RUNTIME, planner.UNIT, STATE):
        file = planner.path(root, logical, required=True)
        st = file.stat()
        if st.st_mode & 0o022 or (root == Path("/") and st.st_uid != 0):
            raise InstallError("Beacon runtime ownership is unsafe.")
        plan["hostState"][logical] = hashlib.sha256(file.read_bytes()).hexdigest()
    plan.pop("digest", None)
    plan["runtimeOwned"] = owned
    plan["updateAvailable"] = owned
    plan["uninstallAvailable"] = owned
    plan["detachAvailable"] = not owned
    plan["asteriskRestartRequired"] = owned
    plan["digest"] = planner.digest(plan)
    # Only the digest and actionable facts leave this helper.
    plan.pop("hostState", None)
    plan["runtimeReadiness"] = runtime_readiness(root, plan["mainNode"])
    if root == Path("/"):
        pending = any(planner.path(root, path).exists() for path in (FRESH_PENDING, UPDATE_PENDING, REMOVE_PENDING))
        plan["updateAvailable"] = qa_enabled(root, plan["mainNode"]) and not pending
        plan["uninstallAvailable"] = owned and qa_enabled(root, plan["mainNode"]) and not pending
        plan["runtimeChangesBlocked"] = not plan["updateAvailable"]
        plan["recoveryReviewRequired"] = pending
    return plan


UPDATE_PENDING = "/var/lib/allscan-reimagined/bridge-setup/beacon-update-pending.json"
REMOVE_PENDING = "/var/lib/allscan-reimagined/bridge-setup/beacon-remove-pending.json"


def transport_snapshot(root: Path, plan: dict[str, Any]) -> dict[str, Any]:
    """Snapshot only ASR fingerprints and allowlisted vendor transport facts."""
    local = planner.plan(root, {"bridgeNode": plan["bridgeNode"], "title": plan["title"]})
    if not local["adoptExisting"] or not local["runtimePresent"]:
        raise InstallError("Beacon transport is not enrolled.")
    path = planner.path(root, planner.VENDOR_CONFIG, required=True)
    st = path.stat()
    if st.st_mode & 0o077 or st.st_size > 65536 or (root == Path("/") and st.st_uid != 0):
        raise InstallError("Beacon vendor configuration is not private.")
    fields = {}
    for line in path.read_text().splitlines():
        name, sep, value = line.partition("=")
        if sep and name in ("private", "usrp-listen", "usrp-peer", "connect"):
            if name in fields:
                raise InstallError("Beacon transport settings are ambiguous.")
            fields[name] = value.strip()
    if fields.get("private") != str(plan["bridgeNode"]):
        raise InstallError("Beacon private node does not match the enrolled bridge.")
    # Compare in memory only; never include vendor configuration in a journal.
    return {"hostState": local["hostState"], "transport": fields,
            "ownership": hashlib.sha256(planner.path(root, STATE, required=True).read_bytes()).hexdigest()}


def validate_update_links(plan: dict[str, Any], output: str) -> None:
    """Only the enrolled Beacon transport may be connected for QA update."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if (len(lines) != 3 or not all(word in lines[0] for word in ("NODE", "DIRECTION", "CONNECT STATE"))
            or not lines[1].startswith("----")):
        raise InstallError("Disconnect other AllStar and bridge links before the Beacon QA update.")
    fields = lines[2].split()
    if (len(fields) != 6 or fields[0] != str(plan["bridgeNode"]) or fields[1] != "127.0.0.1"
            or fields[3] != "OUT" or fields[5] != "ESTABLISHED"):
        raise InstallError("Beacon must be the only established direct link before update.")


def validate_update_idle(status: dict[str, Any], facts: dict[str, Any]) -> None:
    if (not facts["connected"] or status["bridge"].get("held") is not False
            or status["bridge"].get("paused") is not False or status["transmission"].get("active") is not False):
        raise InstallError("Beacon must be connected and idle before update.")


def assert_update_idle(plan: dict[str, Any]) -> None:
    validate_update_links(plan, run("/usr/sbin/asterisk", "-rx", f"rpt lstats {plan['mainNode']}"))
    status = json.loads(planner.path(Path("/"), "/run/beacon-link/status.json", required=True).read_text())
    validate_update_idle(status, runtime_readiness(Path("/"), plan["mainNode"]))


def official_update(root: Path, request: dict[str, Any], *,
                    installer: Callable[[str, str], None],
                    verifier: Callable[[dict[str, Any]], bool],
                    live: bool = False) -> dict[str, Any]:
    """Use the unmodified official installer; never copy vendor data.
    A failed or interrupted vendor change is marked for review.
    """
    if (root.resolve() == Path("/")) != live or (live and os.geteuid() != 0):
        raise InstallError("Invalid Beacon update execution context.")
    if set(request) != {"operation", "planDigest", "vendorDownloadApproved", "linkKey"} or request["operation"] != "update":
        raise InstallError("Invalid Beacon update request.")
    marker = planner.path(root, UPDATE_PENDING)
    if marker.exists() or planner.path(root, FRESH_PENDING).exists() or planner.path(root, REMOVE_PENDING).exists():
        raise InstallError("Previous Beacon operation requires recovery review.")
    plan = lifecycle_plan(root)
    if live and not plan["updateAvailable"]:
        raise InstallError("Beacon update is not qualified on this host.")
    if request["planDigest"] != plan["digest"]:
        raise InstallError("Beacon update preview is stale.")
    if request["vendorDownloadApproved"] is not True:
        raise InstallError("Vendor download authorization is required.")
    key = validate_link_key(request["linkKey"], plan["mainNode"])
    if live:
        assert_update_idle(plan)
    before = transport_snapshot(root, plan)
    if live:
        assert_update_idle(plan)
    # No vendor data, script, executable, key or credential hash in this marker.
    atomic(marker, b'{"schema":1,"operation":"update","state":"pending"}\n', 0o600)
    try:
        installer(key, plan["mainNode"])
        if not verifier(plan):
            raise InstallError("Beacon local AllStar transport was not verified.")
        if transport_snapshot(root, plan) != before:
            raise InstallError("Beacon transport or ownership changed.")
        facts = runtime_readiness(root, plan["mainNode"])
        if not all(facts[name] for name in ("versionSupported", "connected", "panelAsr", "configPrivate")):
            raise InstallError("Beacon post-update readiness was not verified.")
    except Exception:
        raise InstallError("Beacon update requires recovery review; prior state is not guaranteed.") from None
    marker.unlink()
    return {"ok": True, "message": "Beacon update verified.", "runtimeReadiness": facts,
            "runtimeOwned": plan["runtimeOwned"]}


def qualified_update_fixture(root: Path, request: dict[str, Any], *,
                             installer: Callable[[str, str], None],
                             verifier: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    return official_update(root, request, installer=installer, verifier=verifier)


def verify_live_update(plan: dict[str, Any]) -> bool:
    verify(plan)
    return True


def removal_preflight(root: Path, plan: dict[str, Any]) -> dict[str, bytes]:
    """Refuse stale upstream Asterisk backups rather than restoring unrelated routing."""
    rpt = planner.path(root, planner.RPT, required=True).read_text()
    block = planner.present_block(rpt, plan["bridgeNode"], plan["iaxPort"], plan["ports"])
    if rpt.count(block) != 1:
        raise InstallError("Beacon routing block is not exact.")
    expected = rpt.replace(block, "", 1).rstrip()
    backup = planner.path(root, planner.RPT + ".before-beacon")
    if not backup.is_file() or backup.read_text().rstrip() != expected:
        raise InstallError("Vendor routing backup differs from current non-Beacon routing; removal refused.")
    modules = planner.path(root, planner.MODULES, required=True).read_bytes()
    modules_backup = planner.path(root, planner.MODULES + ".before-beacon")
    if modules_backup.exists() and modules_backup.read_bytes() != modules:
        raise InstallError("Vendor module backup differs from current configuration; removal refused.")
    config = planner.path(root, planner.CONFIG, required=True).read_bytes()
    return {planner.RPT: expected.encode(), planner.MODULES: modules,
            planner.IAX: planner.path(root, planner.IAX, required=True).read_bytes(),
            planner.CONFIG: config, STATE: planner.path(root, STATE, required=True).read_bytes()}


def verify_removed_transport(plan: dict[str, Any], *, attempts=30, sleep=time.sleep) -> None:
    """Asterisk's service may be active before app_rpt loads its nodes."""
    for attempt in range(attempts):
        try:
            nodes = run("/usr/sbin/asterisk", "-rx", "rpt localnodes")
            if (is_service("is-active", "asterisk.service")
                    and re.search(r"(?m)^\s*" + re.escape(str(plan["mainNode"])) + r"\s*$", nodes)
                    and not re.search(r"(?m)^\s*" + re.escape(str(plan["bridgeNode"])) + r"\s*$", nodes)):
                assert_no_direct_links(plan["mainNode"])
                return
        except (InstallError, OSError, subprocess.SubprocessError):
            pass
        if attempt + 1 < attempts:
            sleep(1)
    raise InstallError("Asterisk removal verification timed out.")


def validate_remove_idle(plan: dict[str, Any], status: dict[str, Any], facts: dict[str, Any]) -> None:
    """Removal need not reconnect an intentionally disconnected room."""
    bridge = status.get("bridge", {})
    if (not facts.get("statusFresh") or status.get("runtime", {}).get("running") is not True
            or str(bridge.get("target")) != str(plan["mainNode"])
            or status.get("transmission", {}).get("active") is not False
            or not ((facts.get("connected") and bridge.get("held") is False and bridge.get("paused") is False)
                    or (bridge.get("connected") is False and bridge.get("held") is True and bridge.get("paused") is False))):
        raise InstallError("Beacon must be idle with a verified connection or intentional disconnect before removal.")


def assert_remove_idle(plan: dict[str, Any]) -> None:
    try:
        validate_update_links(plan, run("/usr/sbin/asterisk", "-rx", f"rpt lstats {plan['mainNode']}"))
    except InstallError:
        raise InstallError("Disconnect other AllStar and bridge links before Beacon removal; leave the local Beacon transport connected.") from None
    status = json.loads(planner.path(Path("/"), "/run/beacon-link/status.json", required=True).read_text())
    validate_remove_idle(plan, status, runtime_readiness(Path("/"), plan["mainNode"]))


def official_remove(root: Path, request: dict[str, Any]) -> dict[str, Any]:
    if root != Path("/") or os.geteuid() != 0:
        raise InstallError("Beacon removal is limited to native QA hosts.")
    plan = lifecycle_plan(root)
    if not plan["uninstallAvailable"] or request.get("planDigest") != plan["digest"]:
        raise InstallError("Beacon removal is not qualified or preview is stale.")
    if request.get("allowRestart") is not True:
        raise InstallError("Approve Asterisk restart before Beacon removal.")
    assert_remove_idle(plan)
    before = removal_preflight(root, plan)
    # Refuse changes to included files as well as top-level routing.
    included = planner.plan(root, {"bridgeNode":plan["bridgeNode"],"title":plan["title"]})["hostState"]
    assert_remove_idle(plan)
    marker = planner.path(root, REMOVE_PENDING)
    runtime = planner.path(root, planner.RUNTIME, required=True)
    runtime_digest = hashlib.sha256(runtime.read_bytes()).hexdigest()
    # Preserve only non-vendor fingerprints for interrupted-removal review.
    atomic(marker, (json.dumps({"schema":1,"operation":"remove","state":"pending",
        "expected":{k:hashlib.sha256(v).hexdigest() for k,v in before.items()},
        "included":{k:v for k,v in included.items() if k != planner.RPT},
        "runtimeDigest":runtime_digest},sort_keys=True)+"\n").encode(), 0o600)
    try:
        run(planner.RUNTIME, "remove")
        for logical in (planner.VENDOR_CONFIG, planner.UNIT):
            if planner.path(root, logical).exists():
                raise InstallError("Vendor removal incomplete.")
        if is_service("is-active", SERVICE):
            raise InstallError("Vendor service remains active.")
        # Beacon 1.1.8 remove leaves its executable behind. Retire only the
        # exact enrolled executable, never replace or modify its contents.
        if runtime.exists():
            st = runtime.stat()
            if st.st_uid != 0 or st.st_mode & 0o022 or hashlib.sha256(runtime.read_bytes()).hexdigest() != runtime_digest:
                raise InstallError("Remaining vendor executable differs from the enrolled runtime.")
            runtime.unlink()
        for logical, expected in before.items():
            actual = planner.path(root, logical, required=True).read_bytes()
            if logical == planner.RPT:
                actual = actual.rstrip()
            if actual != expected:
                raise InstallError("Vendor removal changed unrelated configuration.")
        for logical, digest in included.items():
            if logical != planner.RPT and hashlib.sha256(planner.path(root, logical, required=True).read_bytes()).hexdigest() != digest:
                raise InstallError("Included configuration changed.")
        run("systemctl", "daemon-reload")
        # User explicitly approved restart. Ensure the private node is unloaded.
        nodes = run("/usr/sbin/asterisk", "-rx", "rpt localnodes")
        if re.search(r"\b"+str(plan["bridgeNode"])+r"\b", nodes):
            run("systemctl", "restart", "asterisk.service")
        verify_removed_transport(plan)
        # Recheck persistent settings after the asynchronous service startup.
        for logical, expected in before.items():
            actual = planner.path(root, logical, required=True).read_bytes()
            if (actual.rstrip() if logical == planner.RPT else actual) != expected:
                raise InstallError("Configuration changed during Asterisk startup.")
        config = planner.path(root, planner.CONFIG, required=True)
        st = config.stat()
        cfg = json.loads(before[planner.CONFIG])
        cfg["bridges"] = [b for b in cfg["bridges"] if not isinstance(b,dict) or b.get("id") != "beacon"]
        atomic(config,(json.dumps(cfg,sort_keys=True,indent=2)+"\n").encode(),stat.S_IMODE(st.st_mode),(st.st_uid,st.st_gid))
        planner.path(root, STATE, required=True).unlink()
        marker.unlink()
    except Exception:
        raise InstallError("Beacon removal requires recovery review; prior state is not guaranteed.") from None
    return {"ok":True,"message":"Beacon removed and AllStar transport verified."}


def plain_beacon_plan_error(exc: Exception) -> str:
    """Settings shows this text: name what is wrong without file paths (#612)."""
    labels = {STATE: "Beacon ownership record", planner.CONFIG: "ASR bridge settings",
              planner.RPT: "AllStar node settings", planner.IAX: "AllStar network settings",
              planner.MODULES: "AllStar module settings", planner.RUNTIME: "Beacon program",
              planner.VENDOR_CONFIG: "Beacon connection settings", planner.UNIT: "Beacon startup settings"}
    text = str(exc).strip()
    for prefix in ("missing or unsafe file: ", "unsafe symbolic link: "):
        if text.startswith(prefix):
            label = labels.get(text[len(prefix):], "a required Beacon setup file")
            return (f"ASR cannot manage Beacon because the {label} is missing or was changed outside ASR. "
                    "Nothing was changed; Beacon was not updated or removed. Ask an administrator to review the installation.")
    return f"Beacon was not updated or removed, and nothing was changed: {text.rstrip('.')}."


def lifecycle(root: Path, request: dict[str, Any], *, manage_services: bool = False,
              runtime_source: Callable[[], bytes] = fetch_runtime,
              fail_after: int | None = None) -> dict[str, Any]:
    if set(request) - {"operation", "planDigest", "allowRestart", "vendorDownloadApproved", "linkKey"}:
        raise InstallError("Unsupported Beacon lifecycle fields.")
    if (root == Path("/")) != manage_services or (manage_services and os.geteuid() != 0):
        raise InstallError("Live lifecycle requires the native root helper.")
    operation = request.get("operation")
    try:
        plan = lifecycle_plan(root)
    except planner.PlanError as exc:
        raise InstallError(plain_beacon_plan_error(exc)) from exc
    if operation != "update" and "linkKey" in request:
        raise InstallError("Beacon link key is accepted only for update.")
    if operation == "preview":
        return plan
    if operation not in ("update", "uninstall", "detach") or request.get("planDigest") != plan["digest"]:
        raise InstallError("Beacon lifecycle preview is stale or invalid.")
    if manage_services and any(planner.path(root,p).exists() for p in (FRESH_PENDING, UPDATE_PENDING, REMOVE_PENDING)):
        raise InstallError("Previous Beacon operation requires recovery review.")
    if manage_services and operation == "update":
        if request.get("allowRestart") is True:
            raise InstallError("Beacon update does not authorize an Asterisk restart.")
        return official_update(root, {k: request[k] for k in ("operation", "planDigest", "vendorDownloadApproved", "linkKey") if k in request},
                               installer=vendor_install, verifier=verify_live_update, live=True)
    if operation == "detach" and not plan["detachAvailable"] or operation != "detach" and not plan["runtimeOwned"]:
        raise InstallError("External Beacon runtime is not owned by ASR; detach its card instead.")
    if manage_services and operation == "uninstall":
        return official_remove(root, request)
    if operation == "uninstall" and request.get("allowRestart") is not True:
        raise InstallError("Asterisk restart requires explicit approval.")
    outputs: dict[str, bytes | None] = {}
    if operation == "update":
        validate_link_key(request.get("linkKey"), plan["mainNode"])
        if request.get("vendorDownloadApproved") is not True:
            raise InstallError("Vendor download authorization is required.")
        binary = runtime_source()
        if not isinstance(binary, bytes) or not binary.startswith(b"\x7fELF"):
            raise InstallError("Invalid Beacon executable.")
        outputs[planner.RUNTIME] = binary
    else:
        cfg = json.loads(planner.path(root, planner.CONFIG, required=True).read_text())
        cfg["bridges"] = [b for b in cfg["bridges"] if not isinstance(b, dict) or b.get("id") != "beacon"]
        outputs[planner.CONFIG] = (json.dumps(cfg, sort_keys=True, indent=2) + "\n").encode()
        outputs[STATE] = None
        if operation == "uninstall":
            rpt = planner.path(root, planner.RPT, required=True).read_text()
            block = planner.present_block(rpt, plan["bridgeNode"], plan["iaxPort"], plan["ports"])
            if rpt.count(block) != 1:
                raise InstallError("Beacon transport block changed; removal refused.")
            outputs[planner.RPT] = rpt.replace(block, "", 1).encode()
            outputs.update({planner.RUNTIME: None, planner.VENDOR_CONFIG: None, planner.UNIT: None})
    if lifecycle_plan(root)["digest"] != plan["digest"]:
        raise InstallError("Beacon installation changed; preview again.")
    paths = {key: planner.path(root, key, required=True) for key in outputs}
    before = {}
    for key, path in paths.items():
        st = path.stat()
        before[key] = (path.read_bytes(), stat.S_IMODE(st.st_mode), (st.st_uid, st.st_gid))
    if operation == "update" and before[planner.RUNTIME][0] == outputs[planner.RUNTIME]:
        return {"ok":True, "message":"Beacon runtime is already current.", "changedFiles":0}
    base = root / "var/lib/allscan-reimagined/bridge-setup/backups"
    for parent in (base, *base.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise InstallError("Unsafe backup directory.")
    backup = base / f"{time.time_ns()}-beacon-{operation}"
    backup.mkdir(parents=True, mode=0o700)
    manifest = {}
    for i, (logical, (data, mode, owner)) in enumerate(before.items()):
        if logical in VENDOR_PATHS:
            continue
        name = f"file-{i}"
        atomic(backup / name, data, 0o600)
        manifest[logical] = {"file":name,"mode":mode,"uid":owner[0],"gid":owner[1],"sha256":hashlib.sha256(data).hexdigest()}
    atomic(backup / "manifest.json", json.dumps(manifest,sort_keys=True).encode(),0o600)
    active = is_service("is-active", SERVICE) if manage_services else False
    if manage_services and active and operation == "update":
        try:
            live = json.loads(Path("/run/beacon-link/status.json").read_text())
            from datetime import datetime
            heartbeat = datetime.fromisoformat(live["heartbeat"].replace("Z", "+00:00")).timestamp()
            if not (-2 <= time.time() - heartbeat <= 5 and live["bridge"]["connected"] is True and live["bridge"]["held"] is False and str(live["bridge"]["target"]) == plan["mainNode"]):
                raise InstallError("Reconnect Beacon before updating an active runtime.")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise InstallError("Cannot verify active Beacon state before update.")
    enabled = is_service("is-enabled", SERVICE) if manage_services else False
    changed = []
    service_touched = False
    asterisk_touched = False
    try:
        if manage_services and operation != "detach":
            service_touched = True
            if active:
                run("systemctl","stop",SERVICE)
            if operation == "uninstall" and enabled:
                run("systemctl","disable",SERVICE)
        for key, data in outputs.items():
            if data is None:
                paths[key].unlink()
            else:
                atomic(paths[key],data,*before[key][1:])
            changed.append(key)
            if fail_after is not None and len(changed) >= fail_after:
                raise InstallError("Injected lifecycle failure.")
        if manage_services and operation == "update" and active:
            run("systemctl","start",SERVICE)
            verify(plan)
        if manage_services and operation == "uninstall":
            run("systemctl","daemon-reload")
            asterisk_touched = True
            run("systemctl","restart","asterisk.service")
            if is_service("is-active",SERVICE):
                raise InstallError("Beacon service still active.")
            nodes = run("/usr/sbin/asterisk","-rx","rpt localnodes")
            if re.search(r"\b"+str(plan["bridgeNode"])+r"\b",nodes):
                raise InstallError("Beacon private node still loaded.")
        return {"ok":True,"message":"Beacon "+operation+" completed.","changedFiles":len(changed),"backup":str(backup)}
    except Exception as exc:
        errors = []
        def restore(*args):
            try:
                run(*args)
            except Exception:
                errors.append(args[1])
        if manage_services and service_touched:
            restore("systemctl","stop",SERVICE)
        for key in reversed(changed):
            try:
                atomic(paths[key],*before[key])
            except Exception:
                errors.append(key)
        if manage_services and operation == "uninstall":
            restore("systemctl","daemon-reload")
            if asterisk_touched:
                restore("systemctl","restart","asterisk.service")
            if enabled:
                restore("systemctl","enable",SERVICE)
        if manage_services and service_touched and active:
            restore("systemctl","start",SERVICE)
        if errors:
            raise InstallError(f"Beacon lifecycle failed; review protected backup {backup}") from exc
        raise InstallError("Beacon lifecycle failed; prior files restored.") from exc
