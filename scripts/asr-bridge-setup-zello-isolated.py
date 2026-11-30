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


class HostLifecycle:
    """Fresh-only host lifecycle adapter. No shell, pulls or production defaults.

    The dedicated service account must already exist. A separate installer
    provisioning step will own its allocation. This class is intentionally
    not reachable from browser apply until disposable-host qualification.
    """
    SERVICE = "allscan-reimagined-zello-isolated.service"
    LEGACY = "allscan-reimagined-zello.service"
    LABEL = "org.allscan-reimagined.zello.generation"
    LIB = Path("/usr/local/libexec/allscan-reimagined/zello-isolated")

    def __init__(self, uid, *, runner=subprocess.run, egress=None,
                 wall=None, sleep=None, snapshot=None):
        import time
        import runpy
        self.uid = uid
        self.runner = runner
        self.egress = egress if egress is not None else runpy.run_path(str(self.LIB/"asr-zello-egress.py"))
        self.wall = wall or time.time
        self.sleep = sleep or time.sleep
        self.snapshot = snapshot or self.read_snapshot
        self.started_at = None

    def command(self, *args, check=True, timeout=30):
        result = self.runner(list(args), capture_output=True, text=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError("isolated Zello host operation failed: " + " ".join(args[:2]))
        return result.stdout.strip(), result.returncode

    def property(self, service, name):
        value, _ = self.command("/usr/bin/systemctl", "show", "--property="+name,
                                "--value", service, check=False)
        return value

    def containers(self):
        value, _ = self.command("/usr/bin/docker","ps","-aq","--no-trunc",
                                "--filter","label="+self.LABEL)
        ids = value.splitlines()
        if any(not re.fullmatch(r"[0-9a-f]{64}",cid) for cid in ids):
            raise RuntimeError("invalid container identity result")
        return ids

    def preflight(self):
        for service in (self.SERVICE,self.LEGACY):
            if self.property(service,"LoadState") != "not-found":
                raise RuntimeError("existing Zello service is not eligible for fresh install")
        if self.property("asterisk.service","ActiveState") != "active":
            raise RuntimeError("Asterisk must be active before installation")
        if self.containers():
            raise RuntimeError("existing isolated Zello containers")
        names, _ = self.command("/usr/bin/docker","ps","-a","--format","{{.Names}}")
        if "asr-zello-bridge" in names.splitlines():
            raise RuntimeError("existing legacy Zello container")
        if self.egress["installed"]():
            raise RuntimeError("existing Zello firewall table; fresh install refused")

    def start(self, changed):
        self.command("/usr/bin/systemctl","daemon-reload")
        if changed:
            self.command("/usr/bin/systemctl","restart","asterisk.service",timeout=60)
        self.started_at = self.wall()
        self.command("/usr/bin/systemctl","start",self.SERVICE,timeout=90)

    def read_snapshot(self):
        path = Path(BASE)/"dashboard/external-dashboard.json"
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != self.uid
                        or info.st_nlink != 1 or info.st_mode & 0o027 or info.st_size > 2*1024*1024):
                    return None
                return json.loads(stream.read(2*1024*1024+1))
        except (OSError,ValueError):
            return None

    def verify(self, plan):
        # An active systemd unit is insufficient; require a fresh authenticated
        # sample after this attempt began and actual private node registration.
        for _ in range(80):
            snapshot = self.snapshot()
            now = self.wall()
            if isinstance(snapshot,dict):
                sample = snapshot.get("sampleEpoch")
                status = snapshot.get("status")
                if (snapshot.get("schema")==1 and isinstance(status,dict)
                        and status.get("channelReady") is True
                        and type(sample) in (int,float)
                        and self.started_at <= sample <= now and now-sample < 1
                        and self.property(self.SERVICE,"ActiveState")=="active"):
                    break
            self.sleep(.5)
        else:
            raise RuntimeError("fresh Zello channel authentication not verified")
        node = int(plan["bridgeNode"])
        for _ in range(20):
            out,rc = self.command("/usr/sbin/asterisk","-rx",f"rpt stats {node}",check=False)
            if not rc and f"NODE {node} STATISTICS" in out:
                break
            self.sleep(.5)
        else:
            raise RuntimeError("isolated Zello Asterisk node not registered")
        self.command("/usr/bin/systemctl","enable",self.SERVICE)

    def stop(self):
        self.command("/usr/bin/systemctl","stop",self.SERVICE,check=False,timeout=100)
        if (self.property(self.SERVICE,"ActiveState") not in ("inactive","failed")
                or self.property(self.SERVICE,"MainPID") != "0"):
            raise RuntimeError("isolated service stop not verified")
        self.command("/usr/bin/systemctl","disable",self.SERVICE,check=False)
        if self.property(self.SERVICE,"UnitFileState") in ("enabled","enabled-runtime","linked","linked-runtime"):
            raise RuntimeError("isolated service disable not verified")
        if self.containers():
            self.command("/usr/bin/python3",str(self.LIB/"asr-zello-service-manager.py"),
                         "--cleanup",timeout=100)
        if self.containers():
            raise RuntimeError("isolated container cleanup not verified")

    def restore_radio(self, changed):
        self.command("/usr/bin/systemctl","daemon-reload")
        if changed:
            self.command("/usr/bin/systemctl","restart","asterisk.service",timeout=60)
            if self.property("asterisk.service","ActiveState") != "active":
                raise RuntimeError("Asterisk restoration not verified")

    def restore_firewall(self):
        if self.containers():
            raise RuntimeError("refusing firewall removal while containers remain")
        self.egress["remove_owned"](self.uid)
