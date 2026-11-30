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
