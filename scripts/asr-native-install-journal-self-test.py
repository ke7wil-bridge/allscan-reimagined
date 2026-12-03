#!/usr/bin/env python3
"""Offline native write-ahead recovery tests; no live services or credentials."""
import importlib.util
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
os.umask(0o022)

def load(name, filename):
    spec=importlib.util.spec_from_file_location(name,HERE/filename)
    module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module

journal=load("native_test_journal","asr-native-install-journal.py")
digital=load("native_test_digital","asr-bridge-setup-digital-install.py")
m17=load("native_test_m17","asr-bridge-setup-m17.py")
uid,gid=os.getuid(),os.getgid()
CONFIG="/etc/allscan-reimagined/config.json"
RPT="/etc/asterisk/rpt.conf"
MODULES="/etc/asterisk/modules.conf"
BEACON="/etc/beacon-link.conf"

class Interrupted(BaseException):
    pass

def put(root,logical,data,mode=0o640):
    path=root/logical.lstrip("/")
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path

def check(condition):
    if not condition:
        raise AssertionError("Recovery invariant failed")

def reject(action):
    try:
        action()
    except (journal.JournalError,OSError,ValueError):
        return
    raise AssertionError("Unsafe recovery accepted")

def state(root,logical):
    return journal.current(root/logical.lstrip("/"))

def initialize(root):
    put(root,CONFIG,json.dumps({"node":"55552","callsign":"N0TEST","bridges":[]}).encode())
    put(root,RPT,b"[nodes]\n55552 = radio@127.0.0.1/55552,NONE\n[55552]\n")
    put(root,MODULES,b"load = app_rpt.so\n")
    put(root,"/etc/os-release",b"ID=debian\n")

def interrupt_after(module,loader_name,boundary,action):
    original_load=getattr(module,loader_name)
    original_write=journal.Journal.write
    count=0
    def loader(name,filename):
        return journal if filename=="asr-native-install-journal.py" else original_load(name,filename)
    def write(self,logical,data):
        nonlocal count
        result=original_write(self,logical,data)
        count+=1
        if count==boundary:
            raise Interrupted()
        return result
    with patch.object(module,loader_name,side_effect=loader),patch.object(journal.Journal,"write",write):
        try:
            action()
        except Interrupted:
            return
    raise AssertionError("Interruption boundary was not reached")

class Services:
    def __init__(self):
        self.states={
            journal.RADIO:["loaded","active","enabled"],
            "beacon-link.service":["not-found","inactive",""],
            "allscan-reimagined-standard-bridge-status.service":["loaded","active","enabled"],
        }
        self.calls=[]
    def state(self,name,**kwargs):
        return list(self.states[name])
    def call(self,verb,name=None):
        self.calls.append((verb,name))
        if verb=="daemon-reload":
            self.states["beacon-link.service"]=["not-found","inactive",""]
        elif verb=="stop":
            self.states[name][1]="inactive"
        elif verb=="disable":
            self.states[name][2]="disabled"
        elif verb in ("restart","start"):
            self.states[name][1]="active"
        elif verb=="enable":
            self.states[name][2]="enabled"
        else:
            raise AssertionError("Unexpected mocked service operation")

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);initialize(root)
    before={p:state(root,p) for p in (CONFIG,RPT,MODULES,BEACON)}
    service=Services()
    j=journal.Journal.prepare(root,"beacon","beacon",
        {CONFIG:(b"new",0o640,uid,gid),BEACON:(b"synthetic-only",0o600,uid,gid)},
        ("beacon-link.service","allscan-reimagined-standard-bridge-status.service"),systemd=service)
    j.write(CONFIG,b"new");j.write(BEACON,b"synthetic-only")
    j.touch(("beacon-link.service",),radio=True,reload=True)
    service.states["beacon-link.service"]=["loaded","active","enabled"]
    # Unrelated changes refuse the entire rollback before stopping services.
    put(root,CONFIG,b"unrelated update")
    reject(lambda:journal.Journal.open(root,service).recover())
    check(not service.calls and journal.pending(root))
    put(root,CONFIG,b"new")
    j=journal.Journal.open(root,service)
    slot=j.directory/j.record["files"][CONFIG]["slot"]
    original=slot.read_bytes()
    slot.write_bytes(b"tampered")
    reject(j.recover)
    check(not service.calls and journal.pending(root))
    slot.write_bytes(original)
    j.recover()
    check(not journal.pending(root) and all(state(root,p)==v for p,v in before.items()))
    check(service.calls==[("stop","beacon-link.service"),("disable","beacon-link.service"),
                         ("daemon-reload",None),("restart",journal.RADIO)])
    check(service.states["allscan-reimagined-standard-bridge-status.service"]==["loaded","active","enabled"])
print("Native journal: service rollback order, unrelated service preservation, conflict and backup tamper refusal PASS")

# Exact intent/manifest transitions are journaled before writes, and the final
# state may be absence rather than a file. A recorded temporary file is cleaned.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);initialize(root)
    identity="dmr_test"
    intent=f"/var/lib/allscan-reimagined/bridge-creation-intents/{identity}.json"
    owner=f"/var/lib/allscan-reimagined/bridge-ownership/{identity}.json"
    j=journal.Journal.prepare(root,"dmr",identity,{intent:(b"intent",0o600,uid,gid),owner:None})
    j.write(intent,b"intent")
    j.update_expected(owner,(b"ownership",0o600,uid,gid))
    j.write(owner,b"ownership")
    j.update_expected(intent,None)
    j.remove(intent)
    j=journal.Journal.open(root)
    j.recover()
    check(state(root,intent) is None and state(root,owner) is None and not journal.pending(root))
    j=journal.Journal.prepare(root,"dmr",identity,{intent:None,owner:(b"ownership",0o600,uid,gid)})
    # Simulate a process exiting in the middle of a staged file write.
    target=root/owner.lstrip("/")
    target.parent.mkdir(parents=True,exist_ok=True)
    j.temp(owner).write_bytes(b"partial")
    journal.Journal.open(root).recover()
    check(not target.exists() and not j.temp(owner).exists())
    reject(lambda:journal.Journal.prepare(root,"beacon","beacon",{"/etc/shadow":(b"x",0o600,uid,gid)}))
print("Native journal: write-ahead intent/ownership transitions, partial staging cleanup, path boundary PASS")

# Use real renderer integration and a synthetic runtime file-spec to isolate
# the installation transaction. This does not qualify downloaded binaries.
for mode in ("ysf","p25","nxdn"):
    for role in ("standard","net"):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);initialize(root)
            if role=="net":
                # Preserve a different selected Net mode and its exact doorway.
                existing="p25" if mode=="ysf" else "ysf"
                put(root,CONFIG,json.dumps({"node":"55552","callsign":"N0TEST","netBridgeMode":existing,
                    "bridges":[{"id":existing+"_net","mode":existing,"node":"1999","cardType":existing+"_net"}]}).encode())
                put(root,RPT,b"[nodes]\n55552 = radio@127.0.0.1/55552,NONE\n1999 = radio@127.0.0.1/1999,NONE\n[55552]\n[1999]\n")
            identity=mode+"_test" if role=="standard" else mode+"_net"
            settings=digital.planner.DigitalSettings(mode,identity,"N0TEST",1234567,15846,"127.0.0.1",41400,bridge_role=role)
            credentials={"username":"fixture","password":"synthetic","passwordHash":"$7$fixture"}
            plan=digital.planner.plan(root,settings)
            unit="/etc/systemd/system/"+plan["services"][0]
            runtime="/opt/"+digital.planner.MODES[mode]+"_"+identity+"/fixture"
            record=digital.planner.STATE+"/"+identity+".json"
            paths=(CONFIG,RPT,MODULES,unit,runtime,record,digital.MQTT_SECRETS)
            prior={p:state(root,p) for p in paths}
            with patch.object(digital.sources,"verify",return_value={"ok":True}),patch.object(digital,"file_spec",return_value={unit:(b"fixture unit",0o644),runtime:(b"fixture runtime",0o644)}):
                # Interrupt after first file, after shared config, and at the
                # final installation record, using separate recovered retries.
                outputs={unit:(b"fixture unit",0o644),runtime:(b"fixture runtime",0o644)}
                digital.integration_files(root,plan,outputs,credentials)
                for boundary in sorted({1,3,len(outputs)+1}):
                    interrupt_after(digital,"load",boundary,lambda:digital.install(root,settings,root,credentials,
                        expected_digest=plan["digest"],durable=True))
                    check(journal.pending(root))
                    journal.Journal.open(root).recover()
                    check(not journal.pending(root) and all(state(root,p)==v for p,v in prior.items()))
                result=digital.install(root,settings,root,credentials,expected_digest=plan["digest"],durable=True)
                check(result["ok"] and not journal.pending(root))
                config=json.loads((root/CONFIG.lstrip("/")).read_text())
                if role=="net":
                    check(config["netBridgeMode"]==existing and state(root,RPT)==prior[RPT])
print("Native digital: 18 simulated file/ownership interruption boundaries across YSF/P25/NXDN Standard/Net, exact rollback and retry PASS")

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);initialize(root)
    for path in (m17.CONTROL_PATH,m17.CONNECTOR_PATH):
        put(root,path,b"fixture",0o755)
    put(root,m17.UNIT_PATH,b"[Service]\nExecStart=/fixture\n")
    put(root,"/usr/lib/asterisk/modules/chan_usrp.so",b"fixture")
    settings=m17.M17Settings("m17_test","N0TEST","M17-TST","127.0.0.1",17000,"A")
    plan=m17.plan(root,settings)
    record=m17.STATE_PATH+"/installations/m17_test.json"
    prior={p:state(root,p) for p in (CONFIG,RPT,MODULES,record)}
    for boundary in range(1,len(plan["changed"])+2):
        interrupt_after(m17,"load_module",boundary,lambda:m17.install(root,settings,expected_digest=plan["digest"],durable=True))
        journal.Journal.open(root).recover()
        check(all(state(root,p)==v for p,v in prior.items()) and not journal.pending(root))
    check(m17.install(root,settings,expected_digest=plan["digest"],durable=True)["qualificationRequired"])
print("Native M17: durable file and installation-record boundaries, exact rollback and safe qualification state PASS")

dmr=load("native_test_dmr","asr-bridge-setup-dmr-install.py")
for role in ("standard","net"):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);initialize(root)
        if role=="net":
            put(root,CONFIG,json.dumps({"node":"55552","callsign":"N0TEST","netBridgeMode":"p25",
                "bridges":[{"id":"p25_net","mode":"p25","node":"1999","cardType":"p25_net"}]}).encode())
            put(root,RPT,b"[nodes]\n55552 = radio@127.0.0.1/55552,NONE\n1999 = radio@127.0.0.1/1999,NONE\n[55552]\n[1999]\n")
        identity="dmr_test" if role=="standard" else "dmr_tgif_net"
        settings=dmr.planner.DmrSettings(bridge_id=identity,callsign="N0TEST",dmr_id=1234567,talkgroup=67498,title="Fixture",bridge_role=role)
        stage=root/"stage";stage.mkdir()
        for name in ("Analog_Bridge","MMDVM_Bridge","md380-emu","qemu-arm-static"):
            (stage/name).write_bytes(b"synthetic runtime")
        plan=dmr.planner.plan(root,settings)
        record=plan["resources"]["record"]
        prior={p:state(root,p) for p in (CONFIG,RPT,MODULES,record,dmr.SECRETS)}
        password,token="fixture-hotspot","fixture-static-token-"+"x"*24
        with patch.object(dmr.sources,"verify",return_value={"ok":True}):
            outputs=dmr.file_spec(plan,stage,password,"0"*32,token)
            dmr.integration_files(root,plan,outputs,password,"0"*32)
            for boundary in sorted({1,len(outputs)//2,len(outputs)+1}):
                interrupt_after(dmr,"load",boundary,lambda:dmr.install(root,settings,stage,password,
                    expected_digest=plan["digest"],static_token=token,durable=True))
                journal.Journal.open(root).recover()
                check(not journal.pending(root) and all(state(root,p)==v for p,v in prior.items()))
                check(not (root/plan["resources"]["root"].lstrip("/")).exists())
            result=dmr.install(root,settings,stage,password,expected_digest=plan["digest"],static_token=token,durable=True)
            check(result["ok"] and not journal.pending(root))
            if role=="net":
                check(json.loads((root/CONFIG.lstrip("/")).read_text())["netBridgeMode"]=="p25" and state(root,RPT)==prior[RPT])
print("Native DMR: six simulated Standard/Net interruption boundaries, exact rollback and clean retry PASS")

# Inactive DMR registration must not invent an administration capability.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);initialize(root)
    identity="dmr_tgif_net"
    manifest={"mode":"dmr","role":"net","bridgeNode":"1999","bridgeId":identity,
              "runtimePaths":[{"path":f"/run/asr-standalone-admin/{identity}/capabilities.json"}],
              "units":[{"name":f"asr-dmr-admin-{identity}.service"}]}
    put(root,CONFIG,json.dumps({"netBridgeMode":"p25","bridges":[
      {"id":"p25_net","mode":"p25","cardType":"p25_net","node":"1999"},
      {"id":identity,"mode":"dmr","cardType":"dmr_net","node":"1999"}]}).encode())
    import subprocess
    inactive=lambda _:subprocess.CompletedProcess([],0,"ActiveState=inactive\nUnitFileState=disabled\n","")
    active=lambda _:subprocess.CompletedProcess([],0,"ActiveState=active\nUnitFileState=enabled\n","")
    dmr.lifecycle.verify_inactive_net_dmr(manifest,dmr.lifecycle.RootMap(root),inactive)
    for candidate,runner in ((manifest,active),(dict(manifest,role="standard"),inactive),
                             (dict(manifest,runtimePaths=[]),inactive)):
        try:
            dmr.lifecycle.verify_inactive_net_dmr(candidate,dmr.lifecycle.RootMap(root),runner)
        except dmr.lifecycle.LifecycleError:
            pass
        else:
            raise AssertionError("Unsafe inactive DMR registration accepted")
print("Inactive Net DMR: strict selected-mode, reserved runtime path and stopped-service registration PASS")
