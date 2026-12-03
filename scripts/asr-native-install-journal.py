#!/usr/bin/env python3
"""Root-private write-ahead journal for native bridge installation.

Only known installer outputs are eligible. A prepared journal is durable
before any managed output is changed. Recovery is explicit and must run
under the bridge setup lock. No credentials are returned or printed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path

BASE = "/var/lib/allscan-reimagined/bridge-setup/native-install-journal"
SHARED = {"/etc/allscan-reimagined/config.json", "/etc/asterisk/rpt.conf",
          "/etc/asterisk/modules.conf"}
RADIO = "asterisk.service"
BEACON_SERVICES = {"beacon-link.service", "allscan-reimagined-standard-bridge-status.service",
                   "allscan-reimagined-fixed-bridge-recovery.timer"}
MAX_FILES = 4096
MAX_BYTES = 256 * 1024 * 1024


class JournalError(RuntimeError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def mapped(root, logical):
    p = Path(logical)
    if not p.is_absolute() or str(p) != logical or ".." in p.parts or logical == "/":
        raise JournalError("Invalid managed path")
    target = root
    for part in p.parts[1:]:
        target = target / part
        if target.is_symlink():
            raise JournalError("Symlink in managed path")
    return target


def service_names(kind, identity):
    if kind == "beacon":
        return BEACON_SERVICES
    if kind == "m17":
        return {f"allscan-reimagined-m17-bridge@{identity}.service"}
    if kind == "dmr":
        return {f"asr-dmr-{part}-{identity}.service" for part in ("vocoder","mmdvm","analog","admin")}
    if kind in ("ysf", "p25", "nxdn"):
        return {f"{kind}gateway-{identity}.service", f"mmdvm-bridge-{identity}.service",
                f"analog-bridge-{identity}.service", f"md380-emu-{identity}.service",
                f"asr-mqtt-{identity}.service"}
    return set()


def allowed(kind, identity, logical):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", identity):
        return False
    if kind not in ("beacon", "m17", "ysf", "p25", "nxdn", "dmr") or (kind == "beacon" and identity != "beacon"):
        return False
    if logical in SHARED or logical == f"/var/lib/allscan-reimagined/bridge-setup/installations/{identity}.json":
        return True
    if kind == "beacon":
        return logical in {"/usr/local/bin/beacon-link", "/etc/beacon-link.conf",
                           "/etc/systemd/system/beacon-link.service"}
    if kind == "m17":
        return False
    if kind == "dmr":
        return (logical.startswith(f"/opt/allscan-reimagined-bridges/{identity}/")
                or logical in {"/etc/allscan-reimagined/bridge-mqtt-secrets.json",
                    f"/var/lib/allscan-reimagined/bridge-ownership/{identity}.json",
                    f"/var/lib/allscan-reimagined/bridge-creation-intents/{identity}.json"}
                or logical in {f"/etc/systemd/system/{name}" for name in service_names(kind,identity)})
    gateway = {"ysf":"YSFGateway", "p25":"P25Gateway", "nxdn":"NXDNGateway"}[kind]
    bases = (gateway, "Analog_Bridge", "MMDVM_Bridge", "md380-emu")
    return (any(logical.startswith(f"/opt/{base}_{identity}/") for base in bases)
            or logical in {"/etc/allscan-reimagined/bridge-mqtt-secrets.json",
                           f"/var/log/mmdvm/.asr-{identity}",
                           f"/var/lib/mmdvm/ASR-{identity}-YSFHosts.txt"}
            or logical in {f"/etc/mosquitto/asr-{identity}.{ext}" for ext in ("conf","acl","passwords")}
            or logical in {f"/etc/systemd/system/{name}" for name in service_names(kind, identity)})


def read_regular(path, maximum=MAX_BYTES, private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > maximum:
            raise JournalError("Unsafe managed file")
        if private and (st.st_uid != os.geteuid() or st.st_mode & 0o077):
            raise JournalError("Unsafe private recovery file")
        data = f.read(maximum + 1)
        if len(data) != st.st_size:
            raise JournalError("Managed file changed during read")
    return data, {"sha256":digest(data), "mode":stat.S_IMODE(st.st_mode),
                  "uid":st.st_uid, "gid":st.st_gid}


def current(path):
    try:
        return read_regular(path)[1]
    except FileNotFoundError:
        return None


def create_file(path, data, mode=0o600, uid=None, gid=None):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        if uid is not None:
            os.fchown(f.fileno(), uid, gid)
        os.fchmod(f.fileno(), mode)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def private_base(root, create=False):
    path = mapped(root, BASE)
    if create:
        # Check the existing prefix before creating private directories.
        for parent in reversed(path.parents):
            if parent == root or root not in parent.parents or not parent.exists():
                continue
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise JournalError("Unsafe recovery directory parent")
        missing=[]
        for parent in (path,*path.parents):
            if parent==root or parent.exists():
                break
            missing.append(parent)
        for parent in reversed(missing):
            parent.mkdir(mode=0o700 if parent==path else 0o755)
            sync(parent.parent)
    if not path.exists():
        return path
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise JournalError("Unsafe recovery directory")
    # A private journal must not be replaceable by an unprivileged parent.
    for parent in path.parents:
        if parent == root:
            break
        info = parent.lstat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise JournalError("Unsafe recovery directory parent")
    return path


def pending(root=Path("/")):
    path = private_base(root) / "pending"
    return path.exists() or path.is_symlink()


class Systemd:
    def __init__(self, runner=subprocess.run):
        self.runner = runner

    def state(self, service, *, recovery=False):
        r = self.runner(["systemctl","show","--property=LoadState","--property=ActiveState",
                         "--property=UnitFileState",service], capture_output=True,text=True,timeout=60)
        values = dict(line.split("=",1) for line in r.stdout.splitlines() if "=" in line)
        if values.get("LoadState") == "not-found" and values.get("ActiveState") == "inactive":
            return ["not-found","inactive",""]
        state = [values.get(k) for k in ("LoadState","ActiveState","UnitFileState")]
        if r.returncode or state[0] != "loaded" or state[1] not in (("active","inactive","failed") if recovery else ("active","inactive")) or state[2] not in ("enabled","disabled","static","indirect","generated"):
            raise JournalError("Service is not in a stable recoverable state")
        return state

    def call(self, verb, service=None):
        args = ["systemctl",verb] + ([service] if service else [])
        r = self.runner(args,capture_output=True,text=True,timeout=90)
        if r.returncode:
            raise JournalError("Recovery service operation failed")


def ensure_root(root):
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise JournalError("Invalid recovery root")
    if root == Path("/") and (os.geteuid() != 0 or os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE")):
        raise JournalError("Native recovery requires a native root administrator")


class Journal:
    def __init__(self, root, directory, record, systemd=None):
        self.root, self.directory, self.record, self.systemd = root,directory,record,systemd

    @classmethod
    def prepare(cls, root, kind, identity, outputs, services=(), *, systemd=None):
        ensure_root(root)
        base = private_base(root,create=True)
        if (base/"pending").exists() or (base/"pending").is_symlink():
            raise JournalError("Unfinished native installation; recover before retry")
        if not outputs or len(outputs)>MAX_FILES or not all(allowed(kind,identity,p) for p in outputs):
            raise JournalError("Unsupported native installation output")
        services = list(services)
        if len(services)!=len(set(services)) or not set(services)<=service_names(kind,identity):
            raise JournalError("Unsupported recovery service")
        if services and systemd is None:
            raise JournalError("Service recovery adapter required")
        nonce = secrets.token_hex(16)
        stage = base / ("building-"+nonce)
        stage.mkdir(mode=0o700)
        files, dirs = {},set()
        total = 0
        for i,(logical,output) in enumerate(outputs.items()):
            if output is not None:
                data,mode,uid,gid=output
                if not isinstance(data,bytes) or len(data)>MAX_BYTES or any(type(v) is not int or v<0 for v in (mode,uid,gid)) or mode>0o7777:
                    raise JournalError("Invalid planned file metadata")
                after={"sha256":digest(data),"mode":mode,"uid":uid,"gid":gid}
            else:
                after=None
            target = mapped(root,logical)
            prior = None
            try:
                previous, prior = read_regular(target)
            except FileNotFoundError:
                pass
            if prior is not None:
                total += len(previous)
                if total>MAX_BYTES:
                    raise JournalError("Recovery backup exceeds bound")
                slot = str(i)
                create_file(stage/slot,previous)
            else:
                slot = None
            for parent in target.parents:
                if parent == root:
                    break
                if not parent.exists():
                    dirs.add("/"+str(parent.relative_to(root)))
            files[logical]={"before":prior,"slot":slot,"after":after,"intermediate":[]}
        states = {name:systemd.state(name) for name in services}
        if services:
            states[RADIO]=systemd.state(RADIO)
        record = {"schema":1,"kind":kind,"identity":identity,"nonce":nonce,
                  "files":files,"dirs":sorted(dirs),"services":states,"touched":[],"radio":False,"reload":False}
        create_file(stage/"manifest.json",json.dumps(record,sort_keys=True).encode())
        sync(stage)
        os.rename(stage,base/"pending")
        sync(base)
        return cls(root,base/"pending",record,systemd)

    def save(self):
        temp = self.directory/"manifest.next"
        self.remove_temp(temp)
        create_file(temp,json.dumps(self.record,sort_keys=True).encode())
        os.replace(temp,self.directory/"manifest.json")
        sync(self.directory)

    def remove_temp(self,path, owners=()):
        if not path.exists() and not path.is_symlink():
            return
        read_regular(path,private=False)
        if path.stat().st_uid not in {os.geteuid(), *owners}:
            raise JournalError("Unexpected staged file owner")
        path.unlink()
        sync(path.parent)

    def temp(self,logical):
        target=mapped(self.root,logical)
        return target.parent / ("."+target.name+".asr-native-"+self.record["nonce"])

    def replace(self,logical,data,info):
        target=mapped(self.root,logical)
        missing=[]
        for parent in target.parents:
            if parent==self.root or parent.exists():
                break
            if "/"+str(parent.relative_to(self.root)) not in self.record["dirs"]:
                raise JournalError("Unexpected missing target directory")
            missing.append(parent)
        for parent in reversed(missing):
            parent.mkdir(mode=0o755)
            sync(parent.parent)
        temp=self.temp(logical)
        self.remove_temp(temp, (info["uid"],))
        create_file(temp,data,info["mode"],info["uid"],info["gid"])
        os.replace(temp,target)
        sync(target.parent)
        if current(target)!=info:
            raise JournalError("Durable output verification failed")

    def write(self,logical,data):
        item=self.record["files"][logical]
        if item["after"] is None or digest(data)!=item["after"]["sha256"]:
            raise JournalError("Output differs from prepared installation")
        state=current(mapped(self.root,logical))
        if state==item["after"]:
            return False
        if state not in (item["before"],*item["intermediate"]):
            raise JournalError("Managed file changed since preview")
        self.replace(logical,data,item["after"])
        return True

    def update_expected(self, logical, output):
        """Persist a deterministic next output before an additional commit step."""
        item=self.record["files"][logical]
        state=current(mapped(self.root,logical))
        if state not in (item["before"],item["after"],*item["intermediate"]):
            raise JournalError("Managed file changed before commit step")
        if item["after"] not in item["intermediate"]:
            item["intermediate"].append(item["after"])
        item["after"] = (None if output is None else
            {"sha256":digest(output[0]),"mode":output[1],"uid":output[2],"gid":output[3]})
        self.save()

    def remove(self,logical):
        item=self.record["files"][logical]
        target=mapped(self.root,logical)
        if item["after"] is not None or current(target) not in (item["before"],None,*item["intermediate"]):
            raise JournalError("Unplanned file removal")
        if target.exists():
            target.unlink()
            sync(target.parent)

    def touch(self, services=(), *, radio=False, reload=False):
        if not set(services)<=set(self.record["services"])-{RADIO}:
            raise JournalError("Unplanned service mutation")
        self.record["touched"]=list(dict.fromkeys([*self.record["touched"],*services]))
        if radio:
            if RADIO not in self.record["services"]:
                raise JournalError("Unplanned Asterisk mutation")
            self.record["radio"]=True
        if reload:
            self.record["reload"]=True
        self.save()

    def retire(self,outcome):
        destination=self.directory.parent/(outcome+"-"+self.record["nonce"])
        os.rename(self.directory,destination)
        sync(destination.parent)
        self.directory=destination

    def commit(self):
        for logical,item in self.record["files"].items():
            if current(mapped(self.root,logical))!=item["after"]:
                raise JournalError("Installation output changed before commit")
        self.retire("committed")

    @classmethod
    def open(cls,root,systemd=None):
        ensure_root(root)
        directory=private_base(root)/"pending"
        st=directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.geteuid() or stat.S_IMODE(st.st_mode)!=0o700:
            raise JournalError("Unsafe pending installation")
        record=json.loads(read_regular(directory/"manifest.json",16*1024*1024,True)[0])
        if (not isinstance(record,dict) or set(record)!={"schema","kind","identity","nonce","files","dirs","services","touched","radio","reload"}
                or record["schema"]!=1 or not isinstance(record["nonce"],str)
                or not re.fullmatch(r"[0-9a-f]{32}",record["nonce"]) or not isinstance(record["files"],dict)
                or not 1<=len(record["files"])<=MAX_FILES or not isinstance(record["dirs"],list)
                or not isinstance(record["services"],dict) or not isinstance(record["touched"],list)
                or type(record["radio"]) is not bool or type(record["reload"]) is not bool):
            raise JournalError("Invalid installation journal")
        kind,identity=record["kind"],record["identity"]
        if not isinstance(kind,str) or not isinstance(identity,str):
            raise JournalError("Invalid recovery identity")
        if (not set(record["services"])<=service_names(kind,identity)|{RADIO}
                or not set(record["touched"])<=set(record["services"])-{RADIO}
                or record["radio"] and RADIO not in record["services"]):
            raise JournalError("Invalid recovery service inventory")
        for state in record["services"].values():
            if (not isinstance(state,list) or len(state)!=3 or state[0] not in ("loaded","not-found")
                    or state[1] not in ("active","inactive")
                    or state[2] not in ("enabled","disabled","static","indirect","generated","")):
                raise JournalError("Invalid recovery service state")
        parents=set()
        slots=set()
        for logical,item in record["files"].items():
            if not allowed(kind,identity,logical):
                raise JournalError("Unsupported recovery target")
            mapped(root,logical)
            parents.update(str(p) for p in Path(logical).parents if str(p)!="/")
            if not isinstance(item,dict) or set(item)!={"before","after","slot","intermediate"} or not isinstance(item["intermediate"],list) or len(item["intermediate"])>8:
                raise JournalError("Invalid recovery file record")
            for info in (item["before"],item["after"],*item["intermediate"]):
                if info is None:
                    continue
                if (not isinstance(info,dict) or set(info)!={"sha256","mode","uid","gid"}
                        or not isinstance(info["sha256"],str) or not re.fullmatch(r"[0-9a-f]{64}",info["sha256"])
                        or any(type(info[k]) is not int or info[k]<0 for k in ("mode","uid","gid"))
                        or info["mode"]>0o7777):
                    raise JournalError("Invalid recovery file metadata")
            if item["before"] is None:
                if item["slot"] is not None:
                    raise JournalError("Unexpected backup slot")
            else:
                slot=item["slot"]
                if not isinstance(slot,str) or not re.fullmatch(r"[0-9]{1,4}",slot) or slot in slots:
                    raise JournalError("Invalid backup slot")
                slots.add(slot)
        if len(record["dirs"])!=len(set(record["dirs"])) or not set(record["dirs"])<=parents:
            raise JournalError("Invalid recovery directory inventory")
        return cls(root,directory,record,systemd)

    def recover(self):
        if (self.record["services"] or self.record["reload"]) and self.systemd is None:
            raise JournalError("Service recovery adapter required")
        # Check every pre-image and target before making ANY recovery changes.
        for logical,item in self.record["files"].items():
            if current(mapped(self.root,logical)) not in (item["before"],item["after"],*item["intermediate"]):
                raise JournalError("Managed output changed outside interrupted transaction")
            if item["before"] is not None:
                data, _=read_regular(self.directory/item["slot"],private=True)
                if digest(data)!=item["before"]["sha256"]:
                    raise JournalError("Recovery backup hash mismatch")
        services=self.record["services"]
        touched=self.record["touched"]
        for service in reversed(touched):
            state=self.systemd.state(service,recovery=True)
            if state[1]=="active":
                self.systemd.call("stop",service)
            if state[1]=="failed":
                self.systemd.call("reset-failed",service)
            if state[2]=="enabled" and services[service][2]!="enabled":
                self.systemd.call("disable",service)
        for logical,item in reversed(list(self.record["files"].items())):
            target=mapped(self.root,logical)
            self.remove_temp(self.temp(logical), tuple(i["uid"] for i in (item["before"],item["after"],*item["intermediate"]) if i is not None))
            if current(target)==item["before"]:
                continue
            if item["before"] is None:
                target.unlink()
                sync(target.parent)
            else:
                data,_=read_regular(self.directory/item["slot"],private=True)
                self.replace(logical,data,item["before"])
        if touched or self.record["radio"] or self.record["reload"]:
            self.systemd.call("daemon-reload")
            if self.record["radio"]:
                prior=services[RADIO]
                if prior[1]=="active":
                    self.systemd.call("restart",RADIO)
                elif self.systemd.state(RADIO)[1]=="active":
                    self.systemd.call("stop",RADIO)
            for service in touched:
                prior=services[service]
                if prior[2]=="enabled" and self.systemd.state(service)[2]!="enabled":
                    self.systemd.call("enable",service)
                if prior[1]=="active":
                    self.systemd.call("start",service)
            for service in touched+([RADIO] if self.record["radio"] else []):
                if self.systemd.state(service)!=services[service]:
                    raise JournalError("Original service state was not restored")
        for logical in sorted(self.record["dirs"],key=lambda p:len(Path(p).parts),reverse=True):
            directory=mapped(self.root,logical)
            if directory.exists():
                directory.rmdir()
                sync(directory.parent)
        for logical,item in self.record["files"].items():
            if current(mapped(self.root,logical))!=item["before"]:
                raise JournalError("Original file state was not restored")
        self.retire("recovered")
