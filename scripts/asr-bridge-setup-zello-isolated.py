#!/usr/bin/env python3
"""Preview and file rendering for locally supplied unmodified Zello images.

The local administrator supplies both image IDs and the provenance declaration.
No source fetching, image building, retagging or third-party redistribution.
Fresh installation verifies the isolated service before committing.
"""
from __future__ import annotations

import hashlib
import base64
import shutil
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


def native_dependencies(*, runner=subprocess.run):
    """Read-only native dependency diagnostics, before any installation writes."""
    for executable, arguments, label in (
            ("/usr/bin/docker", ("version","--format","{{.Server.Version}}"), "Docker Engine"),
            ("/usr/bin/systemctl", ("--version",), "systemd"),
            ("/usr/sbin/nft", ("--version",), "nftables")):
        try:
            result=runner([executable,*arguments],capture_output=True,text=True,timeout=15)
        except (OSError,subprocess.TimeoutExpired):
            raise ValueError(f"{label} is unavailable; have the host administrator install or repair it") from None
        if result.returncode or not result.stdout.strip():
            raise ValueError(f"{label} is unavailable; have the host administrator install or repair it")


def inspect_images(metadata):
    for key in ("runtimeImage", "trustedImage"):
        image = metadata[key]
        try:
            result = subprocess.run(["/usr/bin/docker", "image", "inspect", "--format", "{{.Id}}", image],
                                    capture_output=True, text=True, timeout=15)
        except (OSError,subprocess.TimeoutExpired):
            raise ValueError("Docker image inspection unavailable; verify the local Docker Engine") from None
        if result.returncode or result.stdout.strip() != image:
            raise ValueError(f"declared {key} is unavailable; supply the exact locally authorized image ID")


def preview(root, settings, planner, *, owner=0, image_check=inspect_images,
            migration=False):
    metadata = read_manifest(root / MANIFEST.lstrip("/"), owner=owner)
    if any(os.path.lexists(root / p.lstrip("/")) for p in (PENDING,RETIRE_PENDING)):
        raise ValueError("unfinished isolated Zello lifecycle; recover before retry")
    if settings.bridge_id != "zello" or settings.ws_endpoint != "wss://zello.io/ws":
        raise ValueError("isolated Zello requires the standard Zello identity and Free endpoint")
    if root == Path("/"):
        native_dependencies()
    image_check(metadata)
    plan = planner.plan(root, settings, require_compose=False)
    # First activation is fresh-only. Existing managed/legacy installation
    # migration must have a separate, verified stop-and-restore transaction.
    cfg = json.loads(planner.rooted(root, planner.CONFIG).read_text())
    existing = [b for b in cfg.get("bridges", []) if isinstance(b, dict)
                and str(b.get("mode", "")).lower() == "zello"]
    if existing and not migration:
        raise ValueError("existing Zello bridge migration is not yet supported by isolated installer")
    if migration and (len(existing) != 1 or existing[0].get("id") != "zello"):
        raise ValueError("legacy Zello migration requires one managed Zello bridge")
    # The legacy renderer can upsert an existing marked doorway. The
    # independent profile is fresh-only, so do not adopt stale blocks or
    # existing node mappings even if the Settings card was deleted.
    rpt = planner.rooted(root, planner.RPT).read_text(encoding="utf-8")
    node = plan["bridgeNode"]
    if (not migration and (re.search(r"(?m)^[ 	]*; ASR BRIDGE SETUP (?:BEGIN|END) zello[ 	]*$", rpt)
            or re.search(rf"(?m)^[ 	]*\[{node}\](?:[ 	]*\([^\n]*\))?[ 	]*(?:;[^\n]*)?$", rpt)
            or re.search(rf"(?m)^[ 	]*{node}[ 	]*=", rpt))):
        raise ValueError("existing Zello doorway or node mapping; fresh installation refused")
    plan["resources"] = {
        "root": BASE,
        "credentials": BASE+"/credentials/zello.json",
        "privateKey": BASE+"/credentials/zello.key",
        "settings": BASE+"/settings/trusted.json",
        "dashboard": BASE+"/dashboard/external-dashboard.json",
        "manager": MANAGER, "unit": UNIT,
        "state": STATE, "record": RECORD,
        "config": planner.CONFIG, "rpt": planner.RPT, "modules": planner.MODULES,
    }
    plan["runtime"] = {**metadata,"dependencies":["Docker Engine","systemd","nftables","chan_usrp"]}
    plan["image"] = metadata["runtimeImage"]
    plan["legacyMigration"] = bool(migration)
    plan["digest"] = hashlib.sha256(json.dumps({k:v for k,v in plan.items() if k != "digest"},
                                               sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return plan


def migration_doorway(prior, rendered, node):
    """Separate legacy shared defaults from the exact owned node stanza.

    Some older ASR layouts inserted defaults immediately after the marker,
    before the private node header. Keep their bytes and ordering intact;
    moving the comment marker alone keeps them outside future retirement.
    Refuse unknown directives, extra sections, altered doorways or mappings.
    """
    begin = "; ASR BRIDGE SETUP BEGIN zello\n"
    end = "; ASR BRIDGE SETUP END zello"
    pattern = rf"(?m)^{re.escape(begin)}[\s\S]*?^{re.escape(end)}(?:\n|$)"
    old = list(re.finditer(pattern, prior))
    new = list(re.finditer(pattern, rendered))
    if (len(old) != 1 or len(new) != 1 or prior.count(begin) != 1
            or prior.count(end) != 1):
        raise ValueError("ambiguous legacy Zello doorway")
    header = f"[{node}] ; Zello Bridge (zello)\n"
    body = old[0].group()[len(begin):]
    if body.count(header) != 1:
        raise ValueError("invalid legacy Zello node header")
    prefix, stanza = body.split(header, 1)
    if begin + header + stanza != new[0].group():
        raise ValueError("legacy Zello node stanza changed")
    allowed = {"hangtime", "althangtime", "totime", "nounkeyct", "linkunkeyct",
               "holdofftelem", "telemdefault", "telemdynamic", "echolinkdefault",
               "echolinkdynamic", "phonelinkdefault", "phonelinkdynamic",
               "guilinkdefault", "guilinkdynamic", "link_functions",
               "phone_functions", "dphone_functions", "wait_times"}
    seen = set()
    for line in prefix.splitlines():
        if not line.strip() or line.lstrip().startswith(";"):
            continue
        match = re.fullmatch(r"[ \t]*([a-z_]+)[ \t]*=[ \t]*[^\r\n]+", line)
        if not match or match[1] not in allowed or match[1] in seen:
            raise ValueError("unrecognized legacy Zello shared default")
        seen.add(match[1])
    expected = prior[:old[0].start()] + new[0].group() + prior[old[0].end():]
    if expected != rendered:
        raise ValueError("migration would change unrelated Asterisk configuration")
    return prior[:old[0].start()] + prefix + new[0].group() + prior[old[0].end():]


def render(root, plan, secrets, planner, legacy, *, uid, gid, unit, container=None, policy_dir=None):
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
    if container:
        # Docker node: the manager joins this container's network namespace.
        manager["asteriskContainer"] = container
        if policy_dir:
            manager["policyDir"] = str(policy_dir)
    def encode(value):
        return (json.dumps(value,sort_keys=True,separators=(",",":"))+"\n").encode()
    outputs = planner.integration_files(root, plan)
    if plan.get("legacyMigration") is True:
        prior = planner.rooted(root, planner.RPT).read_bytes().decode("utf-8")
        data, mode = outputs[planner.RPT]
        outputs[planner.RPT] = (migration_doorway(prior, data.decode("utf-8"),
                                                 plan["bridgeNode"]).encode(), mode)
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


PENDING = "/etc/allscan-reimagined/zello-install-pending.json"


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_pending(root, legacy, journal):
    path = legacy.rooted(root, PENDING)
    raw=(json.dumps(journal, sort_keys=True)+"\n").encode()
    if len(raw)>16*1024*1024:
        raise ValueError("installer recovery journal exceeds size limit")
    legacy.atomic(path, raw, 0o600)
    sync_dir(path.parent)


def clear_pending(root, legacy):
    path = legacy.rooted(root, PENDING)
    path.unlink()
    sync_dir(path.parent)


def encode_prior(prior):
    if prior is None:
        return None
    data, mode, uid, gid = prior
    return {"data":base64.b64encode(data).decode("ascii"),"mode":mode,"uid":uid,"gid":gid}


def decode_prior(prior):
    if prior is None:
        return None
    if (not isinstance(prior,dict) or set(prior)!={"data","mode","uid","gid"}
            or any(type(prior[k]) is not int or prior[k]<0 for k in ("mode","uid","gid"))
            or prior["mode"]>0o7777):
        raise ValueError("invalid installer backup metadata")
    return (base64.b64decode(prior["data"],validate=True),prior["mode"],prior["uid"],prior["gid"])


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def fixed_paths(planner):
    return {planner.CONFIG,planner.RPT,planner.MODULES,MANAGER,UNIT,RECORD,
            BASE+"/settings/trusted.json",BASE+"/credentials/zello.json",
            BASE+"/credentials/zello.key"}


def read_pending(root, legacy, planner):
    path = legacy.rooted(root, PENDING)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != root.stat().st_uid
                or info.st_nlink!=1 or info.st_mode & 0o077 or info.st_size>16*1024*1024):
            raise ValueError("unsafe installer recovery journal")
        data=json.loads(stream.read(16*1024*1024+1))
    allowed=fixed_paths(planner)
    if (not isinstance(data,dict) or set(data)!={"schema","prior","expected","written","dirs","phase","radio","serviceUid","migration"}
            or data["schema"]!=1 or data["phase"] not in ("files","starting","stopped")
            or type(data["radio"]) is not bool
            or type(data["migration"]) is not bool
            or type(data["serviceUid"]) is not int or data["serviceUid"]<0
            or not isinstance(data["prior"],dict) or not isinstance(data["expected"],dict)
            or set(data["prior"])!=allowed or set(data["expected"])!=allowed
            or not isinstance(data["written"],list) or not set(data["written"])<=allowed
            or len(data["written"])!=len(set(data["written"]))
            or not isinstance(data["dirs"],list)):
        raise ValueError("invalid installer recovery journal")
    for logical in allowed:
        prior=decode_prior(data["prior"][logical])
        prior_allowed={planner.CONFIG,planner.RPT,planner.MODULES}
        if data["migration"]:
            prior_allowed.add(RECORD)
        if (prior is None)!=(logical not in prior_allowed):
            raise ValueError("invalid installer backup path")
        if not isinstance(data["expected"][logical],str) or not re.fullmatch(r"[a-f0-9]{64}",data["expected"][logical]):
            raise ValueError("invalid installer expected digest")
    allowed_dirs=set(directory_spec(1,1,1))
    for logical in allowed:
        allowed_dirs.update(str(parent) for parent in Path(logical).parents if str(parent)!="/")
    if not set(data["dirs"])<=allowed_dirs or len(data["dirs"])!=len(set(data["dirs"])):
        raise ValueError("invalid installer recovery directory")
    return data


def recover(root, legacy, planner, lifecycle, *, ownership=os.chown):
    """Explicit recovery under setup lock. Refuse unrelated config edits."""
    journal=read_pending(root,legacy,planner)
    if hasattr(lifecycle,"uid") and lifecycle.uid!=journal["serviceUid"]:
        raise ValueError("service identity differs from recovery journal")
    # Validate all written files before touching services or configuration.
    for logical in journal["written"]:
        target=legacy.rooted(root,logical)
        prior=decode_prior(journal["prior"][logical])
        if not target.exists():
            if prior is not None:
                raise RuntimeError("original integration file missing; recovery refused")
            continue
        info=target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            raise RuntimeError("unexpected recovery file type")
        digest=digest_bytes(target.read_bytes())
        if digest!=journal["expected"][logical] and (prior is None or digest!=digest_bytes(prior[0])):
            raise RuntimeError("managed file changed since installation; recovery refused")
    if journal["phase"]=="starting":
        lifecycle.stop()
        journal["phase"]="stopped"
        save_pending(root,legacy,journal)
    for logical in reversed(journal["written"]):
        target=legacy.rooted(root,logical)
        old=decode_prior(journal["prior"][logical])
        if old is None:
            target.unlink(missing_ok=True)
        else:
            legacy.atomic(target,old[0],old[1])
            ownership(target,old[2],old[3])
            target.chmod(old[1])
            if (target.read_bytes(),stat.S_IMODE(target.stat().st_mode),
                    target.stat().st_uid,target.stat().st_gid)!=old:
                raise RuntimeError("rollback did not restore original file")
        if target.parent.exists():
            sync_dir(target.parent)
    if journal["phase"]=="stopped":
        lifecycle.restore_radio(journal["radio"])
        lifecycle.restore_firewall()
        if journal["migration"]:
            lifecycle.restore_legacy()
    generated={BASE+"/dashboard",STATE+"/history",STATE+"/generations"}
    for logical in reversed(journal["dirs"]):
        path=legacy.rooted(root,logical)
        if not path.exists():
            continue
        if logical in generated:
            shutil.rmtree(path)
        else:
            path.rmdir()
        sync_dir(path.parent)
    clear_pending(root,legacy)


def retirement_evidence(root, plan, outputs, legacy, planner, uid, *, existing=False):
    """Bind retirement to exact new files and exact newly allocated doorway."""
    node=plan["bridgeNode"]
    ports=plan["ports"]
    iax_port=plan["iaxBindPort"]
    if type(iax_port) is not int or not 1<=iax_port<=65535:
        raise ValueError("invalid planned IAX bindport")
    prior=legacy.rooted(root,planner.RPT).read_text(encoding="utf-8")
    rendered=outputs[planner.RPT][0].decode("utf-8")
    begin="; ASR BRIDGE SETUP BEGIN zello"
    end="; ASR BRIDGE SETUP END zello"
    pattern=rf"(?m)^{re.escape(begin)}\n[\s\S]*?^{re.escape(end)}(?:\n|$)"
    blocks=re.findall(pattern,rendered)
    maps=re.findall(rf"(?m)^[ 	]*{node}[ 	]*=[^\n]*\n",rendered)
    prior_blocks=re.findall(pattern,prior)
    prior_maps=re.findall(rf"(?m)^[ 	]*{node}[ 	]*=[^\n]*\n",prior)
    if existing and len(prior_blocks)==1 and len(blocks)==1:
        # Independently prove that the only change was moving the marker
        # past the preserved shared prefix; never adopt a modified stanza.
        canonical = prior.replace(prior_blocks[0], blocks[0], 1)
        ownership_ok = (migration_doorway(prior, canonical, node)==rendered
                        and len(prior_maps)==1 and prior_maps==maps)
    else:
        ownership_ok = not existing and (
                  begin not in prior and end not in prior
                  and not re.search(rf"(?m)^[ 	]*{node}[ 	]*=",prior))
    if (not ownership_ok or len(blocks)!=1 or len(maps)!=1
            or f"[{node}] ; Zello Bridge (zello)\n" not in blocks[0]
            or f"rxchannel = USRP/127.0.0.1:{ports['usrp_rx']}:{ports['usrp_tx']}\n" not in blocks[0]
            or not re.fullmatch(rf"{node} = radio@127\.0\.0\.1:{iax_port}/{node},NONE\n",maps[0])):
        raise ValueError("cannot establish exclusive Zello doorway ownership")
    shared={planner.CONFIG,planner.RPT,planner.MODULES}
    return {"serviceUid":uid,"doorwaySha256":digest_bytes(blocks[0].encode()),
            "mappingSha256":digest_bytes(maps[0].encode()),
            "files":{p:digest_bytes(v[0]) for p,v in outputs.items() if p not in shared}}


class RetirementRefused(ValueError):
    """Carries a plain, safe sentence that Settings may show to the user."""


# Files an older (non-isolated) Zello install and the audio meter left inside
# the bridge folder. They are recognised by exact name only; anything else in
# that folder still stops the removal.
LEFTOVER_FILES = frozenset({
    BASE+"/compose.yml",
    BASE+"/secrets/zello.json", BASE+"/secrets/zello.key",
    BASE+"/runtime/audio-meter.json", BASE+"/runtime/status.json",
})
LEFTOVER_DIRS = frozenset({BASE+"/secrets", BASE+"/runtime"})


def retirement_refusal(logical):
    return RetirementRefused(
        "Zello was not removed and nothing was changed: the Zello folder holds an item ASR did not "
        "create ("+logical+"). Move or delete it yourself if you are sure, then check removal again.")


def retirement_leftovers(root, legacy, planner):
    """Exact, read-only inventory of known leftovers: ({path: sha256}, {dir: meta}).

    Regular root-owned files and directories only: no symlinks, mounts, hard
    links, group/world write, oversized files or unknown names."""
    uid=root.stat().st_uid
    base=legacy.rooted(root,BASE)
    planned_children={Path(p).name for p in directory_spec(1,1,1) if str(Path(p).parent)==BASE}
    files={}
    dirs={}
    if not base.is_dir():
        return files,dirs
    for child in sorted(base.iterdir()):
        logical=BASE+"/"+child.name
        if child.name in planned_children:
            continue
        info=child.lstat()
        if logical in LEFTOVER_FILES:
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_nlink!=1
                    or info.st_mode&0o022 or info.st_size>2*1024*1024):
                raise retirement_refusal(logical)
            files[logical]=digest_bytes(child.read_bytes())
        elif logical in LEFTOVER_DIRS:
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid or info.st_mode&0o022
                    or os.path.ismount(child)):
                raise retirement_refusal(logical)
            dirs[logical]=[info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode)]
            for inner in sorted(child.iterdir()):
                inner_logical=logical+"/"+inner.name
                inner_info=inner.lstat()
                if (inner_logical not in LEFTOVER_FILES or not stat.S_ISREG(inner_info.st_mode)
                        or inner_info.st_uid!=uid or inner_info.st_nlink!=1
                        or inner_info.st_mode&0o022 or inner_info.st_size>2*1024*1024):
                    raise retirement_refusal(inner_logical)
                files[inner_logical]=digest_bytes(inner.read_bytes())
        else:
            raise retirement_refusal(logical)
    return files,dirs


def retirement_preview(root, legacy, planner):
    """Read-only, exact retirement plan. Never remove shared ASL resources.

    Refuse modified owned files or ambiguous identity. The native administrator executor is separate from generic Settings.
    """
    if any(os.path.lexists(legacy.rooted(root,p)) for p in (PENDING,RETIRE_PENDING)):
        raise ValueError("unfinished lifecycle must be recovered first")
    record_path=legacy.rooted(root,RECORD)
    fd=os.open(record_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=root.stat().st_uid
                or info.st_nlink!=1 or info.st_mode&0o077 or info.st_size>16384):
            raise ValueError("unsafe installation ownership record")
        record=json.loads(stream.read(16385))
    if (not isinstance(record,dict) or record.get("schema")!=2
            or record.get("bridgeId")!="zello" or record.get("runtimeProfile")!=PROFILE
            or record.get("service")!=HostLifecycle.SERVICE):
        raise ValueError("missing exact isolated Zello ownership record")
    evidence=record.get("retirement")
    node=record.get("bridgeNode")
    ports=record.get("ports")
    dedicated=fixed_paths(planner)-{planner.CONFIG,planner.RPT,planner.MODULES,RECORD}
    if (type(node) is not int or not 1001<=node<=1998 or ports!=planner.port_block("zello")
            or not isinstance(evidence,dict)
            or set(evidence)!={"serviceUid","doorwaySha256","mappingSha256","files"}
            or type(evidence["serviceUid"]) is not int or evidence["serviceUid"]<=0
            or not isinstance(evidence["files"],dict) or set(evidence["files"])!=dedicated
            or not all(isinstance(h,str) and re.fullmatch(r"[a-f0-9]{64}",h)
                       for h in [evidence["doorwaySha256"],evidence["mappingSha256"],*evidence["files"].values()])):
        raise ValueError("invalid isolated Zello ownership metadata")
    for logical,digest in evidence["files"].items():
        path=legacy.rooted(root,logical)
        info=path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=root.stat().st_uid
                or info.st_nlink!=1 or info.st_mode&0o022
                or digest_bytes(path.read_bytes())!=digest):
            raise ValueError("owned Zello file changed; retirement refused: "+Path(logical).name)
    config_path=legacy.rooted(root,planner.CONFIG)
    rpt_path=legacy.rooted(root,planner.RPT)
    config_raw=config_path.read_bytes()
    rpt_raw=rpt_path.read_bytes()
    cfg=json.loads(config_raw)
    rows=cfg.get("bridges")
    if not isinstance(rows,list) or any(not isinstance(b,dict) for b in rows):
        raise ValueError("invalid ASR bridge configuration")
    candidates=[b for b in rows if b.get("id")=="zello"]
    if (len(candidates)!=1 or candidates[0].get("zelloRuntimeProfile")!=PROFILE
            or candidates[0].get("mode")!="zello" or str(candidates[0].get("node"))!=str(node)
            or candidates[0].get("setupPorts")!=ports
            or str(cfg.get("node"))==str(node)
            or any(b.get("id")!="zello" and str(b.get("node"))==str(node) for b in rows)):
        raise ValueError("Zello doorway ownership is ambiguous")
    text=rpt_raw.decode("utf-8")
    pattern=r"(?m)^; ASR BRIDGE SETUP BEGIN zello\n[\s\S]*?^; ASR BRIDGE SETUP END zello(?:\n|$)"
    blocks=list(re.finditer(pattern,text))
    maps=list(re.finditer(rf"(?m)^[ 	]*{node}[ 	]*=[^\n]*\n",text))
    if (len(blocks)!=1 or len(maps)!=1
            or digest_bytes(blocks[0].group().encode())!=evidence["doorwaySha256"]
            or digest_bytes(maps[0].group().encode())!=evidence["mappingSha256"]):
        raise ValueError("Zello Asterisk ownership changed; retirement refused")
    # Remove just the recorded stanza and mapping. Leave the shared chan_usrp
    # module, control-state stanza and all unrelated nodes intact.
    revised=text
    for match in sorted([blocks[0],maps[0]],key=lambda m:m.start(),reverse=True):
        revised=revised[:match.start()]+revised[match.end():]
    cfg["bridges"]=[b for b in rows if b.get("id")!="zello"]
    leftover_files,leftover_dirs=retirement_leftovers(root,legacy,planner)
    result={"bridgeId":"zello","bridgeNode":node,"service":HostLifecycle.SERVICE,
            "serviceUid":evidence["serviceUid"],"ownedFiles":sorted(dedicated),
            "leftoverFiles":sorted(leftover_files),
            "_leftovers":{"files":leftover_files,"directories":leftover_dirs},
            "recordSha256":digest_bytes(record_path.read_bytes()),
            "configSha256":digest_bytes(config_raw),"rptSha256":digest_bytes(rpt_raw),
            "preserve":["local images","service account","shared policies","chan_usrp module",
                        "shared bridge control states","other AllStar nodes"],
            "activationBlocked":True}
    result["digest"]=digest_bytes(json.dumps(result,sort_keys=True).encode())
    return result,{planner.CONFIG:(json.dumps(cfg,sort_keys=True,indent=2)+"\n").encode(),
                   planner.RPT:revised.encode()}



# Forward-only retirement journal. Native administrator operations only;
# never exposed through the generic Settings save handler.
RETIRE_PENDING = "/etc/allscan-reimagined/zello-retire-pending.json"


def retirement_paths(planner):
    return fixed_paths(planner)-{planner.CONFIG,planner.RPT,planner.MODULES,RECORD}


def retirement_generated():
    """Exact generated file allowlist. Never recursively sweep directories."""
    return {
        BASE+"/dashboard": {"external-dashboard.json"},
        STATE+"/history": {"history.json","status.json","zello-talkers.json",
                           "zello-relay.json","audio-meter.json"},
        STATE+"/generations": {"pair.lock"},
    }


def retirement_read(root, legacy, planner):
    path=legacy.rooted(root,RETIRE_PENDING)
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=root.stat().st_uid
                or info.st_nlink!=1 or info.st_mode&0o077 or info.st_size>16*1024*1024):
            raise ValueError("unsafe retirement journal")
        data=json.loads(stream.read(16*1024*1024+1))
    shared={planner.CONFIG,planner.RPT}
    owned=retirement_paths(planner)|{RECORD}
    sha=lambda value:isinstance(value,str) and re.fullmatch(r"[a-f0-9]{64}",value)
    if (not isinstance(data,dict) or set(data)!={"schema","phase","serviceUid","bridgeNode",
                 "before","after","owned","directories","generated"}
            or data["schema"]!=1 or data["phase"] not in ("stopping","stopped")
            or type(data["serviceUid"]) is not int or data["serviceUid"]<=0
            or type(data["bridgeNode"]) is not int or not 1001<=data["bridgeNode"]<=1998
            or not isinstance(data["before"],dict) or set(data["before"])!=shared
            or not all(sha(v) for v in data["before"].values())
            or not isinstance(data["after"],dict) or set(data["after"])!=shared
            or not isinstance(data["owned"],dict) or not owned<=set(data["owned"])
            or not set(data["owned"])-owned<=LEFTOVER_FILES
            or not all(sha(v) for v in data["owned"].values())
            or not isinstance(data["directories"],dict)
            or not set(directory_spec(1,1,1))<=set(data["directories"])
            or not set(data["directories"])-set(directory_spec(1,1,1))<=LEFTOVER_DIRS
            or not isinstance(data["generated"],dict)):
        raise ValueError("invalid retirement journal")
    allowed={p+"/"+name for p,names in retirement_generated().items() for name in names}
    if not set(data["generated"])<=allowed or not all(sha(v) for v in data["generated"].values()):
        raise ValueError("invalid generated retirement file")
    for p in shared:
        if decode_prior(data["after"][p]) is None:
            raise ValueError("missing retirement integration")
    for logical,meta in data["directories"].items():
        expected_uid=data["serviceUid"] if logical in (BASE+"/dashboard",STATE+"/history") else root.stat().st_uid
        if (not isinstance(meta,list) or len(meta)!=3 or
                any(type(v) is not int or v<0 for v in meta) or meta[0]!=expected_uid
                or meta[2]>0o7777 or meta[2]&0o022):
            raise ValueError("invalid retirement directory metadata")
    if data["phase"]=="stopping" and data["generated"]:
        raise ValueError("invalid retirement stop phase")
    return data


def retirement_save(root, legacy, data):
    path=legacy.rooted(root,RETIRE_PENDING)
    raw=(json.dumps(data,sort_keys=True)+"\n").encode()
    if len(raw)>16*1024*1024:
        raise ValueError("retirement journal exceeds size limit")
    legacy.atomic(path,raw,0o600)
    sync_dir(path.parent)


def retirement_directory_metadata(root,legacy,uid):
    result={}
    for logical in directory_spec(1,1,1):
        path=legacy.rooted(root,logical)
        info=path.lstat()
        expected_uid=uid if logical in (BASE+"/dashboard",STATE+"/history") else root.stat().st_uid
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=expected_uid
                or info.st_mode&0o022 or os.path.ismount(path)):
            raise ValueError("unsafe owned retirement directory")
        result[logical]=[info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode)]
    return result


def retirement_scan(root,legacy,data,*,capture=False):
    """Validate all paths before any unlink or shared configuration edit."""
    dirs=data["directories"]
    generated=retirement_generated()
    fixed=set(data["owned"])
    found={}
    for logical,meta in dirs.items():
        path=legacy.rooted(root,logical)
        if not path.exists():
            if capture:
                raise ValueError("retirement directory missing before stop")
            continue
        info=path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or os.path.ismount(path)
                or [info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode)]!=meta):
            raise ValueError("retirement directory ownership changed")
        for child in path.iterdir():
            name=logical+"/"+child.name
            if name in dirs or name in fixed:
                continue
            if child.name not in generated.get(logical,set()):
                raise retirement_refusal(name)
            info=child.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                    or info.st_uid!=meta[0] or info.st_mode&0o022
                    or info.st_size>2*1024*1024):
                raise ValueError("unsafe generated retirement file")
            found[name]=digest_bytes(child.read_bytes())
    if not capture and any(data["generated"].get(p)!=h for p,h in found.items()):
        raise ValueError("generated retirement data changed")
    return found


def retirement_validate_files(root,legacy,data):
    for p,old in data["before"].items():
        f=legacy.rooted(root,p)
        info=f.lstat()
        desired=decode_prior(data["after"][p])
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or (stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid)!=desired[1:]
                or digest_bytes(f.read_bytes()) not in (old,digest_bytes(desired[0]))):
            raise ValueError("shared integration changed during retirement")
    for p,expected in data["owned"].items():
        f=legacy.rooted(root,p)
        if not f.exists() and data["phase"]=="stopped":
            continue
        info=f.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or info.st_uid!=root.stat().st_uid or info.st_mode&0o022
                or digest_bytes(f.read_bytes())!=expected):
            raise ValueError("owned file changed during retirement")


def retirement_adopt_leftovers(root,legacy,planner,data):
    """A journal written before leftovers were recognised gains them here,
    before the service is stopped. Unknown items refuse by name."""
    files,dirs=retirement_leftovers(root,legacy,planner)
    before=(dict(data["owned"]),dict(data["directories"]))
    for logical,digest in files.items():
        if data["owned"].setdefault(logical,digest)!=digest:
            raise retirement_refusal(logical)
    for logical,meta in dirs.items():
        if data["directories"].setdefault(logical,meta)!=meta:
            raise retirement_refusal(logical)
    if before!=(data["owned"],data["directories"]):
        retirement_save(root,legacy,data)
    return data


def retirement_resume(root,legacy,planner,lifecycle,*,checkpoint=lambda _:None):
    """Resume only forward; never restore an old credential or restart Zello."""
    data=retirement_read(root,legacy,planner)
    if lifecycle.uid!=data["serviceUid"]:
        raise ValueError("retirement service identity changed")
    retirement_adopt_leftovers(root,legacy,planner,data)
    retirement_validate_files(root,legacy,data)
    if data["phase"]=="stopping":
        lifecycle.stop()
        lifecycle.assert_stopped()
        data["generated"]=retirement_scan(root,legacy,data,capture=True)
        data["phase"]="stopped"
        retirement_save(root,legacy,data)
        checkpoint("stopped")
    lifecycle.assert_stopped()
    retirement_validate_files(root,legacy,data)
    retirement_scan(root,legacy,data)
    # Only a verified stop permits changes. Resume tolerates our exact
    # already-written bytes, never a concurrent unrelated configuration edit.
    for p in (planner.RPT,planner.CONFIG):
        f=legacy.rooted(root,p)
        raw,mode,uid,gid=decode_prior(data["after"][p])
        current=f.read_bytes()
        if digest_bytes(current) not in (data["before"][p],digest_bytes(raw)):
            raise ValueError("shared integration changed before retirement write")
        if current!=raw:
            legacy.atomic(f,raw,mode)
            sync_dir(f.parent)
        info=f.lstat()
        if (f.read_bytes()!=raw or
                (stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid)!=(mode,uid,gid)):
            raise RuntimeError("retirement integration verification failed")
        checkpoint(p)
    lifecycle.restore_radio(True)
    lifecycle.verify_retired_node(data["bridgeNode"])
    lifecycle.restore_firewall()
    checkpoint("radio")
    lifecycle.assert_stopped()
    retirement_validate_files(root,legacy,data)
    retirement_scan(root,legacy,data)
    # Remove only recorded files and exact known generated outputs. Unit and
    # ownership record go last; the journal remains until final verification.
    ordered=sorted((set(data["owned"])|set(data["generated"]))-{UNIT,RECORD})+[UNIT,RECORD]
    for p in ordered:
        f=legacy.rooted(root,p)
        if f.exists():
            expected=data["owned"].get(p,data["generated"].get(p))
            if digest_bytes(f.read_bytes())!=expected:
                raise ValueError("retirement file changed before removal")
            f.unlink()
            sync_dir(f.parent)
        checkpoint(p)
    for p in sorted(data["directories"],key=lambda x:x.count("/"),reverse=True):
        f=legacy.rooted(root,p)
        if f.exists():
            f.rmdir()
            sync_dir(f.parent)
        checkpoint(p)
    lifecycle.restore_radio(False)
    lifecycle.assert_stopped()
    lifecycle.verify_retired_node(data["bridgeNode"])
    path=legacy.rooted(root,RETIRE_PENDING)
    path.unlink()
    sync_dir(path.parent)
    return {"ok":True,"bridgeId":"zello","bridgeNode":data["bridgeNode"],"retired":True}


def retirement_begin(root,legacy,planner,lifecycle,expected_digest,*,checkpoint=lambda _:None):
    """Internal qualification entry; caller must hold the bridge setup lock."""
    if os.path.lexists(legacy.rooted(root,RETIRE_PENDING)):
        raise ValueError("unfinished retirement; resume before retry")
    plan,revised=retirement_preview(root,legacy,planner)
    if plan["digest"]!=expected_digest or lifecycle.uid!=plan["serviceUid"]:
        raise ValueError("retirement preview or service identity changed")
    record=json.loads(legacy.rooted(root,RECORD).read_bytes())
    before={planner.CONFIG:plan["configSha256"],planner.RPT:plan["rptSha256"]}
    after={}
    for p,raw in revised.items():
        info=legacy.rooted(root,p).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            raise ValueError("unsafe shared integration file")
        after[p]=encode_prior((raw,stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid))
    data={"schema":1,"phase":"stopping","serviceUid":plan["serviceUid"],"bridgeNode":plan["bridgeNode"],
          "before":before,"after":after,"owned":{**record["retirement"]["files"],RECORD:plan["recordSha256"],
                                                   **plan["_leftovers"]["files"]},
          "directories":{**retirement_directory_metadata(root,legacy,lifecycle.uid),
                         **plan["_leftovers"]["directories"]},"generated":{}}
    retirement_validate_files(root,legacy,data)
    retirement_save(root,legacy,data)
    checkpoint("journal")
    return retirement_resume(root,legacy,planner,lifecycle,checkpoint=checkpoint)


def transact(root, plan, outputs, directories, legacy, planner, lifecycle,
             *, fail_after=None, ownership=os.chown, retirement=None):
    """Fresh-only transaction with durable write-ahead recovery metadata.

    Caller holds the setup lock. CLI and browser share this transaction.
    """
    migration=plan.get("legacyMigration") is True
    existing_files={planner.CONFIG,planner.RPT,planner.MODULES}
    if migration:
        existing_files.add(RECORD)
    if set(outputs)|{RECORD}!=fixed_paths(planner):
        raise ValueError("unexpected isolated installation file set")
    if any(os.path.lexists(legacy.rooted(root,p)) for p in (PENDING,RETIRE_PENDING)):
        raise ValueError("unfinished isolated Zello lifecycle; recover before retry")
    record_path=legacy.rooted(root,RECORD)
    if os.path.lexists(record_path) and not migration:
        raise ValueError("existing isolated installation record")
    record={"schema":1,"bridgeType":"zello","bridgeId":"zello",
            "runtimeProfile":PROFILE,"bridgeNode":plan["bridgeNode"],
            "ports":plan["ports"],"ownedFiles":sorted(set(outputs)-existing_files),
            "service":"allscan-reimagined-zello-isolated.service",
            "provisioningVerified":True,"liveAudioVerified":False}
    if retirement is not None:
        record.update(schema=2,retirement=retirement)
    owner=root.stat()
    outputs={**outputs,RECORD:((json.dumps(record,sort_keys=True)+"\n").encode(),
                              0o600,owner.st_uid,owner.st_gid)}
    before={}
    for logical in outputs:
        target=legacy.rooted(root,logical)
        if target.exists():
            info=target.lstat()
            if logical not in existing_files or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                raise ValueError("unexpected existing managed path: "+logical)
            before[logical]=(target.read_bytes(),stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid)
        else:
            if logical in existing_files:
                raise ValueError("missing ASL integration file")
            before[logical]=None
    for logical in directories:
        if os.path.lexists(legacy.rooted(root,logical)) and not (migration and logical==BASE):
            raise ValueError("existing isolated service directory: "+logical)
    lifecycle.preflight()
    journal={"schema":1,"prior":{p:encode_prior(v) for p,v in before.items()},
             "expected":{p:digest_bytes(v[0]) for p,v in outputs.items()},
             "written":[],"dirs":[],"phase":"files","radio":False,
             "serviceUid":directories[BASE+"/dashboard"][1],"migration":migration}
    def persist():
        save_pending(root,legacy,journal)
    persist()
    def mkdir(path,mode):
        logical="/"+str(path.relative_to(root))
        journal["dirs"].append(logical)
        persist()
        path.mkdir(mode=mode)
        sync_dir(path.parent)
    def mkdirs(path):
        if path.exists():
            if not path.is_dir() or path.is_symlink():
                raise ValueError("unsafe managed parent")
            return
        mkdirs(path.parent)
        mkdir(path,0o755)
    def write(logical):
        data,mode,uid,gid=outputs[logical]
        target=legacy.rooted(root,logical)
        mkdirs(target.parent)
        journal["written"].append(logical)
        persist()
        legacy.atomic(target,data,mode)
        if uid is not None:
            ownership(target,uid,gid)
        info=target.lstat()
        if (target.read_bytes()!=data or stat.S_IMODE(info.st_mode)!=mode
                or (uid is not None and (info.st_uid,info.st_gid)!=(uid,gid))):
            raise RuntimeError("managed file verification failed")
        fd=os.open(target,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        sync_dir(target.parent)
        if fail_after is not None and len(journal["written"])>=fail_after:
            raise RuntimeError("injected isolated installer failure")
    try:
        for logical,(mode,uid,gid) in directories.items():
            target=legacy.rooted(root,logical)
            if migration and logical==BASE:
                info=target.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid
                        or info.st_mode&0o022 or stat.S_IMODE(info.st_mode)!=mode):
                    raise ValueError("unsafe legacy Zello service root")
                continue
            mkdirs(target.parent)
            mkdir(target,0o700)
            ownership(target,uid,gid)
            target.chmod(mode)
            sync_dir(target)
            sync_dir(target.parent)
            info=target.stat()
            if (stat.S_IMODE(info.st_mode),info.st_uid,info.st_gid)!=(mode,uid,gid):
                raise RuntimeError("managed directory verification failed")
        for logical in outputs:
            if logical not in existing_files and logical!=RECORD:
                write(logical)
        for logical in (planner.RPT,planner.MODULES,planner.CONFIG):
            if before[logical][0]!=outputs[logical][0]:
                if logical in (planner.RPT,planner.MODULES):
                    journal["radio"]=True
                write(logical)
        journal["phase"]="starting"
        persist()
        lifecycle.start(journal["radio"])
        lifecycle.verify(plan)
        write(RECORD)
        return_value={"ok":True,"digest":plan["digest"],"bridgeId":"zello",
                "bridgeNode":plan["bridgeNode"],"service":record["service"],
                "installationRecord":RECORD,
                "provisioningVerified":True,"liveAudioVerified":False}
    except Exception:
        recover(root,legacy,planner,lifecycle,ownership=ownership)
        raise
    clear_pending(root,legacy)
    return return_value


class HostLifecycle:
    """Fresh-only host lifecycle adapter. No shell, pulls or production defaults.

    The dedicated service account must already exist. A separate installer
    provisioning step owns its allocation. CLI and browser setup use the
    same verified startup and rollback contract.
    """
    SERVICE = "allscan-reimagined-zello-isolated.service"
    LEGACY = "allscan-reimagined-zello.service"
    LABEL = "org.allscan-reimagined.zello.generation"
    LIB = Path("/usr/local/libexec/allscan-reimagined/zello-isolated")

    def __init__(self, uid, *, runner=subprocess.run, egress=None, migration=False,
                 wall=None, sleep=None, snapshot=None, report=None, container=False):
        import time
        import runpy
        self.uid = uid
        self.container = container  # False = read the provisioning profile
        self.runner = runner
        self.egress = egress if egress is not None else runpy.run_path(str(self.LIB/"asr-zello-egress.py"))
        self.fence_ready = egress is not None  # injected (tests) = already scoped
        self.wall = wall or time.time
        self.sleep = sleep or time.sleep
        self.snapshot = snapshot or self.read_snapshot
        self.migration = migration
        self.started_at = None
        self.report = report or (lambda message: print(message, flush=True))

    # Asterisk is a systemd service on native nodes and the allstarlink3-style
    # container on Docker nodes (selected by the provisioning profile).
    def asterisk_container(self):
        if self.container is False:
            import runpy
            profile = runpy.run_path(str(HERE/"asr-provisioning-backend.py"))["load_profile"]()
            self.container = profile.asterisk_container if profile is not None else None
        return self.container

    def fence(self):
        """Egress table operations; on Docker the fence lives in the Asterisk container's namespace."""
        if not self.fence_ready:
            container = self.asterisk_container()
            if container:
                self.egress["use_container_namespace"](
                    ["/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py",
                     "--container",container,"--proc-root","/proc","--"])
            self.fence_ready = True
        return self.egress

    def asterisk_active(self):
        container = self.asterisk_container()
        if container is None:
            return self.property("asterisk.service","ActiveState") == "active"
        out, rc = self.command("/usr/bin/docker","inspect","--format","{{.State.Running}}",
                               container,check=False)
        return rc == 0 and out == "true"

    def asterisk_rx(self, command):
        container = self.asterisk_container()
        if container is None:
            return self.command("/usr/sbin/asterisk","-rx",command,check=False)
        return self.command("/usr/bin/docker","exec",container,"asterisk","-rx",command,check=False)

    def asterisk_restart(self):
        container = self.asterisk_container()
        if container is None:
            self.command("/usr/bin/systemctl","restart","asterisk.service",timeout=60)
        else:
            self.command("/usr/bin/docker","restart",container,timeout=120)
            self.wait_asterisk_ready()

    def wait_asterisk_ready(self, attempts=90):
        """docker restart returns once the container starts, before Asterisk
        answers its console; wait (bounded) for a real local-node listing."""
        for _ in range(attempts):
            out, rc = self.asterisk_rx("rpt localnodes")
            if not rc and re.search(r"(?m)^\s*Node\s*\n\s*-{4,}\s*$", out):
                return
            self.sleep(1)
        raise RuntimeError("Asterisk did not answer after restart")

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
        if self.property(self.SERVICE,"LoadState") != "not-found":
            raise RuntimeError("existing isolated Zello service")
        legacy_load = self.property(self.LEGACY,"LoadState")
        if ((self.migration and (legacy_load == "not-found"
                                 or self.property(self.LEGACY,"ActiveState") != "active"))
                or (not self.migration and legacy_load != "not-found")):
            raise RuntimeError("legacy Zello service state is not eligible")
        if not self.asterisk_active():
            raise RuntimeError("Asterisk must be active before installation")
        if self.containers():
            raise RuntimeError("existing isolated Zello containers")
        names, _ = self.command("/usr/bin/docker","ps","-a","--format","{{.Names}}")
        if ("asr-zello-bridge" in names.splitlines()) != self.migration:
            raise RuntimeError("existing legacy Zello container")
        if self.fence()["installed"]():
            raise RuntimeError("existing Zello firewall table; fresh install refused")

    def start(self, changed):
        if self.migration:
            self.command("/usr/bin/systemctl","disable","--now",self.LEGACY,timeout=120)
            if (self.property(self.LEGACY,"ActiveState") != "inactive"
                    or "asr-zello-bridge" in self.command(
                        "/usr/bin/docker","ps","-a","--format","{{.Names}}")[0].splitlines()):
                raise RuntimeError("legacy Zello service did not stop cleanly")
        self.command("/usr/bin/systemctl","daemon-reload")
        if changed:
            self.asterisk_restart()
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
        phases = {"awaiting_client","connecting_upstream","upstream_connect_failed",
                  "awaiting_logon","invalid_logon","awaiting_auth_response","auth_rejected",
                  "auth_not_authorized","auth_missing_parameters","auth_server_error",
                  "auth_channel_limit","auth_unknown_error","auth_unexpected_response",
                  "awaiting_channel","channel_status_mismatch","channel_configuration_rejected",
                    "channel_error","channel_offline","channel_status_invalid",
                    "channel_invalid_password","channel_not_authorized","channel_not_found",
                    "channel_not_ready","channel_server_error","channel_server_closed","channel_kicked",
                  "local_closed_before_ready","upstream_closed_before_ready",
                    "local_closed_after_ready","upstream_closed_after_ready",
                    "upstream_pong_timeout","upstream_liveness_expired",
                  "channel_wait_timeout","relay_task_failed","policy_invalid","ready","disconnected","relay_failed",
                  "no_fresh_proxy_evidence"}
        observed = set()
        for _ in range(80):
            snapshot = self.snapshot()
            now = self.wall()
            if isinstance(snapshot,dict):
                sample = snapshot.get("sampleEpoch")
                status = snapshot.get("status")
                if (snapshot.get("schema")==1 and isinstance(status,dict)
                        and type(sample) in (int,float) and self.started_at <= sample <= now
                        and now-sample < 1):
                    history = status.get("qualificationObserved")
                    candidates = [status.get("qualificationPhase")]
                    if isinstance(history,list) and len(history) <= 64:
                        candidates.extend(history)
                    for phase in candidates:
                        if isinstance(phase,str) and phase in phases and phase not in observed:
                            self.report("Zello qualification phase: "+phase)
                            observed.add(phase)
                if (snapshot.get("schema")==1 and isinstance(status,dict)
                        and status.get("channelReady") is True
                        and type(sample) in (int,float)
                        and self.started_at <= sample <= now and now-sample < 1
                        and self.property(self.SERVICE,"ActiveState")=="active"):
                    break
            self.sleep(.5)
        else:
            self.report("Zello readiness timeout: "+(", ".join(sorted(observed)) if observed
                         else "no fresh service snapshot"))
            raise RuntimeError("fresh Zello channel authentication not verified")
        node = int(plan["bridgeNode"])
        for _ in range(20):
            out,rc = self.asterisk_rx(f"rpt stats {node}")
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

    def assert_stopped(self):
        if (self.property(self.SERVICE,"ActiveState") not in ("inactive","failed")
                or self.property(self.SERVICE,"MainPID")!="0"
                or self.property(self.SERVICE,"UnitFileState") in ("enabled","enabled-runtime","linked","linked-runtime")
                or self.containers()):
            raise RuntimeError("retired Zello service is not safely stopped")

    def verify_retired_node(self,node):
        out,rc=self.asterisk_rx("rpt localnodes")
        if (rc or not self.asterisk_active()
                or not re.search(r"(?m)^\s*Node\s*\n\s*-{4,}\s*$",out)):
            raise RuntimeError("retired Zello Asterisk verification unavailable")
        if re.search(rf"(?m)^\s*{node}\s*$",out):
            raise RuntimeError("retired Zello private node is still registered")

    def restore_radio(self, changed):
        self.command("/usr/bin/systemctl","daemon-reload")
        if changed:
            self.asterisk_restart()
            if not self.asterisk_active():
                raise RuntimeError("Asterisk restoration not verified")

    def restore_firewall(self):
        if self.containers():
            raise RuntimeError("refusing firewall removal while containers remain")
        self.fence()["remove_owned"](self.uid)

    def restore_legacy(self):
        if not self.migration:
            return
        self.command("/usr/bin/systemctl","daemon-reload")
        self.command("/usr/bin/systemctl","enable","--now",self.LEGACY,timeout=120)
        if (self.property(self.LEGACY,"ActiveState") != "active"
                or "asr-zello-bridge" not in self.command(
                    "/usr/bin/docker","ps","--format","{{.Names}}")[0].splitlines()):
            raise RuntimeError("legacy Zello restoration failed")


ACCOUNT = "asr-zello-isolated"


def validate_account():
    import pwd
    import grp
    account = pwd.getpwnam(ACCOUNT)
    group = grp.getgrnam(ACCOUNT)
    with open("/etc/shadow",encoding="utf-8") as stream:
        shadow = [line.rstrip("\n").split(":") for line in stream if line.startswith(ACCOUNT+":")]
    if len(shadow)!=1 or len(shadow[0])!=9:
        raise ValueError("missing dedicated local shadow identity")
    uid,gid=account.pw_uid,account.pw_gid
    if (uid<=0 or gid<=0 or group.gr_gid!=gid
            or account.pw_dir!="/nonexistent"
            or account.pw_shell!="/usr/sbin/nologin"
            or not shadow[0][1].startswith(("!","*"))
            or set(os.getgrouplist(ACCOUNT,gid))!={gid}
            or any(p.pw_uid==uid and p.pw_name!=ACCOUNT for p in pwd.getpwall())
            or any(p.pw_gid==gid and p.pw_name!=ACCOUNT for p in pwd.getpwall())
            or any(g.gr_gid==gid and g.gr_name!=ACCOUNT for g in grp.getgrall())
            or any(member!=ACCOUNT for member in group.gr_mem)):
        raise ValueError("unsafe existing isolated Zello service identity")
    return uid,gid


def provision_account():
    """Reserve a dedicated locked service identity, including across rollback.

    Do not delete or reuse a UID after a failed install: stale filesystem
    ownership or firewall state could otherwise be assigned to a new user.
    """
    import pwd
    import grp
    if os.geteuid()!=0:
        raise ValueError("service identity provisioning requires root")
    try:
        pwd.getpwnam(ACCOUNT)
    except KeyError:
        try:
            grp.getgrnam(ACCOUNT)
        except KeyError:
            subprocess.run(["/usr/sbin/useradd","--system","--user-group",
                            "--no-create-home","--home-dir","/nonexistent",
                            "--shell","/usr/sbin/nologin",ACCOUNT],
                           check=True,capture_output=True,timeout=30)
        else:
            raise ValueError("orphaned service group requires administrator review")
    return validate_account()


def legacy_migration_input(planner,legacy):
    """Read the installed legacy contract without exposing credential values."""
    def private(path, maximum):
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as stream:
            info=os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1
                    or info.st_mode&0o077 or info.st_size>maximum):
                raise ValueError("unsafe legacy Zello migration input")
            return stream.read(maximum+1)
    record=json.loads(private(RECORD,16384))
    expected={"/etc/systemd/system/allscan-reimagined-zello.service",
              BASE+"/compose.yml",BASE+"/secrets/zello.json",BASE+"/secrets/zello.key"}
    if (not isinstance(record,dict) or record.get("schema")!=1
            or record.get("bridgeId")!="zello" or record.get("bridgeType")!="zello"
            or record.get("service")!="allscan-reimagined-zello.service"
            or set(record.get("ownedFiles",[]))!=expected):
        raise ValueError("legacy Zello ownership record is not migration eligible")
    credentials=json.loads(private(BASE+"/secrets/zello.json",16384))
    if (not isinstance(credentials,dict)
            or set(credentials)!={"username","password","channel","issuer","wsEndpoint"}):
        raise ValueError("legacy Zello credential contract changed")
    config=json.loads(Path(planner.CONFIG).read_text(encoding="utf-8"))
    matches=[row for row in config.get("bridges",[]) if isinstance(row,dict)
             and row.get("id")=="zello" and row.get("mode")=="zello"]
    if len(matches)!=1 or matches[0].get("setupPorts")!=record.get("ports"):
        raise ValueError("legacy Zello configuration ownership is ambiguous")
    row=matches[0]
    settings=planner.ZelloSettings(
        bridge_id="zello",username=credentials["username"],channel=credentials["channel"],
        issuer=credentials["issuer"],ws_endpoint=credentials["wsEndpoint"],
        title=str(row.get("title") or "Zello Bridge"),bridge_node=int(row["node"]),
        zello_to_asl_gain_db=float(row.get("zelloToAslGainDb",0)),
        asl_to_zello_gain_db=float(row.get("aslToZelloGainDb",0)))
    secrets={"password":credentials["password"],
             "privateKey":private(BASE+"/secrets/zello.key",16384).decode("utf-8")}
    return settings,secrets


def profile_container():
    """Asterisk container name on a Docker node, else None (native)."""
    import runpy
    if not os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
        return None
    profile=runpy.run_path(str(HERE/"asr-provisioning-backend.py"))["load_profile"]()
    return profile.asterisk_container if profile is not None else None


def profile_policy_dir():
    """Docker node: host path of the web container's admin policy directory."""
    import runpy
    if not os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"):
        return None
    backend=runpy.run_path(str(HERE/"asr-provisioning-backend.py"))
    profile=backend["load_profile"]()
    if profile is None:
        return None
    web=backend["docker_inspect"](profile.web_container)
    return backend["mounted_source"](web,"/var/lib/allscan-reimagined")/"admin"


def install_host(settings,secrets,expected_digest,planner,legacy,*,report=None,
                 migration=False):
    """Fresh native host transaction; caller holds the setup lock."""
    import grp
    if os.geteuid()!=0:
        raise ValueError("isolated installation requires root")
    root=Path("/")
    plan=preview(root,settings,planner,migration=migration)
    if plan["digest"]!=expected_digest:
        raise ValueError("isolated Zello preview is stale; preview again")
    container=profile_container()
    policy_dir=profile_policy_dir()
    web_gid=grp.getgrnam("www-data").gr_gid
    if web_gid<=0:
        raise ValueError("invalid web reader group")
    unit_path=HostLifecycle.LIB/"allscan-reimagined-zello-isolated.service"
    info=unit_path.lstat()
    if (unit_path.resolve()!=unit_path or not stat.S_ISREG(info.st_mode)
            or info.st_uid!=0 or info.st_mode&0o022 or info.st_nlink!=1
            or info.st_size>65536):
        raise ValueError("unsafe staged service unit")
    unit=unit_path.read_bytes()
    # Reject missing/unsafe credentials and existing state before provisioning.
    render(root,plan,secrets,planner,legacy,uid=1,gid=1,unit=unit,container=container,policy_dir=policy_dir)
    for logical in (set(directory_spec(1,1,web_gid)) |
                    (fixed_paths(planner)-{planner.CONFIG,planner.RPT,planner.MODULES})):
        if os.path.lexists(legacy.rooted(root,logical)) and not (
                migration and logical in {BASE,RECORD}):
            raise ValueError("unexpected existing isolated installation path")
    HostLifecycle(1,migration=migration,container=container).preflight()
    uid,gid=provision_account()
    if web_gid==gid:
        raise ValueError("service and web groups must be distinct")
    outputs=render(root,plan,secrets,planner,legacy,uid=uid,gid=gid,unit=unit,container=container,policy_dir=policy_dir)
    evidence=retirement_evidence(root,plan,outputs,legacy,planner,uid,
                                 existing=migration)
    return transact(root,plan,outputs,directory_spec(uid,gid,web_gid),
                    legacy,planner,HostLifecycle(uid,report=report,migration=migration,container=container),
                    retirement=evidence)


def retirement_host(planner,legacy,*,expected_digest=None,recover_pending=False):
    """Native retirement under the caller's setup lock and Settings interlock."""
    import fcntl
    if os.geteuid()!=0:
        raise ValueError("retirement requires root")
    root=Path("/")
    config_fd=os.open(legacy.rooted(root,planner.CONFIG).parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(config_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if os.path.lexists(legacy.rooted(root,PENDING)):
            raise ValueError("unfinished installation; recover first")
        uid,_=validate_account()
        if recover_pending:
            return retirement_resume(root,legacy,planner,HostLifecycle(uid))
        plan,_=retirement_preview(root,legacy,planner)
        if plan["serviceUid"]!=uid:
            raise ValueError("retirement service account mismatch")
        if expected_digest is None:
            return plan
        if not isinstance(expected_digest,str) or not re.fullmatch(r"[a-f0-9]{64}",expected_digest):
            raise ValueError("retirement requires a current plan digest")
        return retirement_begin(root,legacy,planner,HostLifecycle(uid),expected_digest)
    finally:
        os.close(config_fd)


def host_entry(*, apply=False, migrate=False, retire_plan=False, retire_digest=None, retire_recover=False):
    """Administrator-only qualification or explicit recovery under setup lock."""
    import fcntl
    import pwd
    import runpy
    from types import SimpleNamespace

    if os.geteuid()!=0:
        raise ValueError("installer recovery requires root")
    legacy=SimpleNamespace(**runpy.run_path(str(HERE/"asr-bridge-setup-zello-install.py")))
    root=Path("/")
    fd=os.open("/run/lock/allscan-reimagined-bridge-setup.lock",
               os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_nlink!=1 or info.st_mode&0o022:
            raise ValueError("unsafe bridge setup lock")
        fcntl.flock(fd,fcntl.LOCK_EX)
        if retire_plan or retire_digest is not None or retire_recover:
            return retirement_host(legacy.planner,legacy,expected_digest=retire_digest,
                                   recover_pending=retire_recover)
        if migrate:
            settings,secrets=legacy_migration_input(legacy.planner,legacy)
            plan=preview(root,settings,legacy.planner,migration=True)
            return install_host(settings,secrets,plan["digest"],legacy.planner,legacy,
                                migration=True)
        if apply:
            import sys
            raw=sys.stdin.buffer.read(65537)
            if len(raw)>65536:
                raise ValueError("oversized isolated qualification request")
            payload=json.loads(raw)
            required={"settings","secrets","planDigest"}
            if (not isinstance(payload,dict) or set(payload)!=required
                    or not isinstance(payload["planDigest"],str)
                    or not re.fullmatch(r"[a-f0-9]{64}",payload["planDigest"])
                    or not isinstance(payload["settings"],dict)
                    or not isinstance(payload["secrets"],dict)
                    or set(payload["secrets"])!={"password","privateKey"}):
                raise ValueError("invalid isolated qualification request")
            settings=legacy.planner.ZelloSettings(**payload["settings"])
            return install_host(settings,payload["secrets"],payload["planDigest"],
                                legacy.planner,legacy)
        journal=read_pending(root,legacy,legacy.planner)
        account=pwd.getpwnam("asr-zello-isolated")
        if account.pw_uid==0 or account.pw_uid!=journal["serviceUid"]:
            raise ValueError("dedicated recovery account mismatch")
        recover(root,legacy,legacy.planner,HostLifecycle(account.pw_uid))
    finally:
        os.close(fd)


if __name__=="__main__":
    import argparse
    import sys
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--recover",action="store_true",
                         help="Recover an unfinished isolated installation under the setup lock")
    actions.add_argument("--qualify-install",action="store_true",
                         help="Disposable ASL3 qualification only; JSON request on stdin")
    actions.add_argument("--migrate-legacy",action="store_true",
                         help="Migrate an owned legacy Zello bridge to the isolated ASR adapter")
    actions.add_argument("--retire-plan",action="store_true",
                         help="Root-only exact owned-resource retirement preview")
    actions.add_argument("--retire",metavar="DIGEST",
                         help="Root-only retirement using a current preview digest")
    actions.add_argument("--recover-retirement",action="store_true",
                         help="Root-only forward recovery of unfinished retirement")
    args=parser.parse_args()
    try:
        result=host_entry(apply=args.qualify_install,migrate=args.migrate_legacy,retire_plan=args.retire_plan,
                          retire_digest=args.retire,retire_recover=args.recover_retirement)
        print(json.dumps(result) if result is not None else
              "ASR isolated Zello installation recovery: PASS")
    except Exception:
        # Never print the prior config snapshot or new credentials.
        print("ASR isolated Zello lifecycle operation refused or incomplete; preserve any recovery journal",file=sys.stderr)
        raise SystemExit(1)
