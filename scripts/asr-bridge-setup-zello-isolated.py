#!/usr/bin/env python3
"""Preview and file rendering for locally supplied unmodified Zello images.

The local administrator supplies both image IDs and the provenance declaration.
No source fetching, image building, retagging or third-party redistribution.
This checkpoint deliberately does not activate the systemd service.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

HERE = Path(__file__).resolve().parent
MANIFEST = "/etc/allscan-reimagined/zello-local-runtime.json"
MANAGER = "/etc/allscan-reimagined/zello-isolated.json"
BASE = "/opt/allscan-reimagined-bridges/zello"
UNIT = "/etc/systemd/system/allscan-reimagined-zello-isolated.service"
PROFILE = "external-isolated-v1"
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")


def read_manifest(path, *, owner=0):
    path = Path(path).absolute()
    if path.resolve() != path:
        raise ValueError("local Zello runtime manifest cannot be a symbolic link")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner
                or info.st_nlink != 1 or info.st_mode & 0o077 or info.st_size > 8192):
            raise ValueError("local Zello runtime manifest must be private and administrator owned")
        raw = stream.read(8193)
    data = json.loads(raw)
    required = {"schema", "contract", "source", "version", "permissionReference",
                "localUnmodifiedBuild", "localUseOnly", "runtimeImage", "trustedImage"}
    if (not isinstance(data, dict) or set(data) != required
            or type(data["schema"]) is not int or data["schema"] != 1
            or data["contract"] != PROFILE or data["localUnmodifiedBuild"] is not True
            or data["localUseOnly"] is not True):
        raise ValueError("local Zello runtime provenance or compatibility declaration missing")
    for key in ("source", "version", "permissionReference"):
        if not isinstance(data[key], str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,160}", data[key]):
            raise ValueError("invalid local Zello runtime provenance field")
    for key in ("runtimeImage", "trustedImage"):
        if not isinstance(data[key], str) or not IMAGE.fullmatch(data[key]):
            raise ValueError("local Zello runtime requires immutable image IDs")
    if data["runtimeImage"] == data["trustedImage"]:
        raise ValueError("trusted and external runtime images must differ")
    return {**data, "manifestSha256": hashlib.sha256(raw).hexdigest(), "path": MANIFEST}


def inspect_images(metadata):
    for key in ("runtimeImage", "trustedImage"):
        image = metadata[key]
        result = subprocess.run(["/usr/bin/docker", "image", "inspect", "--format", "{{.Id}}", image],
                                capture_output=True, text=True, timeout=15)
        if result.returncode or result.stdout.strip() != image:
            raise ValueError("declared local Zello image is unavailable")


def preview(root, settings, planner, *, owner=0, image_check=inspect_images):
    metadata = read_manifest(root / MANIFEST.lstrip("/"), owner=owner)
    if settings.bridge_id != "zello" or settings.ws_endpoint != "wss://zello.io/ws":
        raise ValueError("isolated Zello requires the standard Zello identity and Free endpoint")
    image_check(metadata)
    plan = planner.plan(root, settings)
    # First activation is fresh-only. Existing managed/legacy installation
    # migration must have a separate, verified stop-and-restore transaction.
    cfg = json.loads((root / planner.CONFIG.lstrip("/")).read_text())
    if any(isinstance(b, dict) and str(b.get("mode", "")).lower() == "zello"
           for b in cfg.get("bridges", [])):
        raise ValueError("existing Zello bridge migration is not yet supported by isolated installer")
    plan["runtime"] = metadata
    plan["image"] = metadata["runtimeImage"]
    plan["digest"] = hashlib.sha256(json.dumps({k:v for k,v in plan.items() if k != "digest"},
                                               sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return plan


def render(root, plan, secrets, planner, legacy, *, uid, gid, unit):
    if plan["runtime"]["contract"] != PROFILE:
        raise ValueError("incorrect isolated Zello runtime profile")
    if any(type(x) is not int or not 0 < x < 2**31 for x in (uid,gid)):
        raise ValueError("dedicated service identity required")
    settings = plan["settings"]
    password = legacy.clean_secret(secrets.get("password", ""), "Zello password", 256)
    key = legacy.validate_private_key(secrets.get("privateKey", ""))
    credentials = {"schema":1, "username":settings["username"],"password":password,
                   "channel":settings["channel"],"issuer":settings["issuer"],
                   "wsEndpoint":settings["ws_endpoint"]}
    trusted = {"schema":1, "channel":settings["channel"], **plan["ports"],
               "inbound_db":settings["zello_to_asl_gain_db"],"outbound_db":settings["asl_to_zello_gain_db"]}
    manager = {"schema":1,"uid":uid,"gid":gid,
               **{k:plan["runtime"][k] for k in ("runtimeImage","trustedImage")}}
    def encode(value):
        return (json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode()
    outputs = planner.integration_files(root, plan)
    config, mode = outputs[planner.CONFIG]
    config = json.loads(config)
    entry = next(b for b in config["bridges"] if b["id"] == settings["bridge_id"])
    entry["zelloRuntimeProfile"] = PROFILE
    outputs[planner.CONFIG] = (encode(config), mode)
    # Ownership is explicit; caller must apply and verify it transactionally.
    result = {p:(data,mode,None,None) for p,(data,mode) in outputs.items()}
    result.update({
        MANAGER:(encode(manager),0o600,0,0),
        BASE+"/settings/trusted.json":(encode(trusted),0o640,0,gid),
        BASE+"/credentials/zello.json":(encode(credentials),0o640,0,gid),
        BASE+"/credentials/zello.key":(key.encode(),0o640,0,gid),
        UNIT:(unit,0o644,0,0),
    })
    return result

STATE = "/var/lib/allscan-reimagined/zello-pair"
RECORD = "/var/lib/allscan-reimagined/bridge-setup/installations/zello.json"


def directory_spec(uid, gid, web_gid):
    """Fresh install only; never repurpose preexisting service directories."""
    return {
        BASE: (0o755, 0, 0),
        BASE+"/settings": (0o750, 0, gid),
        BASE+"/credentials": (0o750, 0, gid),
        BASE+"/dashboard": (0o2750, uid, web_gid),
        STATE: (0o755, 0, 0),
        STATE+"/generations": (0o700, 0, 0),
        STATE+"/history": (0o700, uid, gid),
    }


def transact(root, plan, outputs, directories, legacy, planner, lifecycle,
             *, fail_after=None, ownership=os.chown):
    """Fresh-only file/service transaction; lifecycle callbacks own host actions.

    Caller must hold the bridge setup lock. Rollback never removes files or
    directories it did not create, or restores over an unverified service.
    The production lifecycle adapter is not yet wired to browser apply.
    """
    import shutil
    existing_files = {planner.CONFIG, planner.RPT, planner.MODULES}
    # Refuse any unexpected prior state before any mutation.
    record_path = legacy.rooted(root, RECORD)
    if os.path.lexists(record_path):
        raise ValueError("existing isolated installation record")
    before = {}
    for logical in (*outputs, RECORD):
        target = legacy.rooted(root, logical)
        if target.exists():
            info = target.lstat()
            if logical not in existing_files or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("unexpected existing managed path: "+logical)
            before[logical] = (target.read_bytes(), stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
        else:
            if logical in existing_files:
                raise ValueError("missing ASL integration file")
            before[logical] = None
    for logical in directories:
        target = legacy.rooted(root, logical)
        if os.path.lexists(target):
            raise ValueError("existing isolated service directory: "+logical)
    lifecycle.preflight()
    created_dirs, written = [], []
    started = False
    radio_changed = False

    def mkdirs(path):
        if path.exists():
            if not path.is_dir() or path.is_symlink():
                raise ValueError("unsafe managed parent")
            return
        mkdirs(path.parent)
        path.mkdir(mode=0o755)
        created_dirs.append(path)

    def write(logical, value):
        data, mode, uid, gid = value
        target = legacy.rooted(root, logical)
        mkdirs(target.parent)
        # Track before calling atomic() so a failure after rename is covered.
        written.append(logical)
        legacy.atomic(target, data, mode)
        if uid is not None:
            ownership(target, uid, gid)
        info = target.lstat()
        if (target.read_bytes() != data or stat.S_IMODE(info.st_mode) != mode
                or (uid is not None and (info.st_uid,info.st_gid) != (uid,gid))):
            raise RuntimeError("managed file verification failed")
        if fail_after is not None and len(written) >= fail_after:
            raise RuntimeError("injected isolated installer failure")

    try:
        for logical,(mode,uid,gid) in directories.items():
            target = legacy.rooted(root, logical)
            mkdirs(target.parent)
            target.mkdir(mode=0o700)
            created_dirs.append(target)
            ownership(target,uid,gid)
            target.chmod(mode)
            info = target.stat()
            if (stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid) != (mode,uid,gid):
                raise RuntimeError("managed directory verification failed")
        # Write service settings and credentials before publishing the card.
        for logical in outputs:
            if logical not in existing_files:
                write(logical,outputs[logical])
        for logical in (planner.RPT, planner.MODULES, planner.CONFIG):
            if before[logical][0] != outputs[logical][0]:
                if logical in (planner.RPT, planner.MODULES):
                    radio_changed = True
                write(logical,outputs[logical])
        started = True
        lifecycle.start(radio_changed)
        lifecycle.verify(plan)
        record = {"schema":1,"bridgeType":"zello","bridgeId":"zello",
                  "runtimeProfile":PROFILE,"bridgeNode":plan["bridgeNode"],
                  "ports":plan["ports"],"ownedFiles":sorted(set(outputs)-existing_files),
                  "service":"allscan-reimagined-zello-isolated.service",
                  "provisioningVerified":True,"liveAudioVerified":False}
        record_owner = root.stat()
        write(RECORD,((json.dumps(record,sort_keys=True)+"\n").encode(),0o600,
                      record_owner.st_uid,record_owner.st_gid))
        return {"ok":True,"digest":plan["digest"],"bridgeId":"zello",
                "bridgeNode":plan["bridgeNode"],"service":record["service"],
                "provisioningVerified":True,"liveAudioVerified":False}
    except Exception:
        # Stop and verify container absence BEFORE restoring config or
        # removing secrets. A failed stop is a visible rollback blocker.
        if started:
            lifecycle.stop()
        for logical in reversed(written):
            target = legacy.rooted(root,logical)
            old = before[logical]
            if old is None:
                target.unlink(missing_ok=True)
            else:
                legacy.atomic(target,old[0],old[1])
                ownership(target,old[2],old[3])
        if started:
            lifecycle.restore_radio(radio_changed)
            lifecycle.restore_firewall()
        # Only the explicitly allocated service state trees may contain
        # generated runtime/history files. All other created parents are
        # removed only if empty.
        for path in reversed(created_dirs):
            if path in (legacy.rooted(root,BASE+"/dashboard"),
                        legacy.rooted(root,STATE+"/history"),
                        legacy.rooted(root,STATE+"/generations")):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
            else:
                path.rmdir()
        for logical,old in before.items():
            target = legacy.rooted(root,logical)
            if old is None:
                if os.path.lexists(target):
                    raise RuntimeError("rollback left managed file")
            elif (target.read_bytes(),stat.S_IMODE(target.stat().st_mode),
                  target.stat().st_uid,target.stat().st_gid) != old:
                raise RuntimeError("rollback did not restore original file")
        raise
