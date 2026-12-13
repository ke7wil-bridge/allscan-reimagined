#!/usr/bin/env python3
"""Durability across fresh Python interpreters using only disposable fixture files.

Children exit normally at selected transaction boundaries. No live services,
signals, external network, credentials, or host configuration are touched.
"""
from __future__ import annotations
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("native_process_journal",HERE/"asr-native-install-journal.py")
journal=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=journal
spec.loader.exec_module(journal)
CONFIG=journal.CONFIG
RPT=journal.RPT
UID,GID=os.getuid(),os.getgid()
BASE_CONFIG={"node":"55552","callsign":"N0TEST","bridges":[]}
BASE_RPT=b"[55552]\n"
MODES=("dmr","ysf","p25","nxdn","m17","beacon")

def put(root,logical,data,mode=0o640):
    path=root/logical.lstrip("/")
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)

def initialize(root):
    put(root,CONFIG,json.dumps(BASE_CONFIG).encode())
    put(root,RPT,BASE_RPT)
    put(root,"/etc/asterisk/unrelated.conf",b"must remain untouched")

def snapshot(root,paths):
    return {p:journal.current(root/p.lstrip("/")) for p in paths}

def record_path(identity):
    return f"/var/lib/allscan-reimagined/bridge-setup/installations/{identity}.json"

def normal_paths(mode):
    identity="beacon" if mode=="beacon" else mode+"_test"
    return identity,{CONFIG:(b'{"fixture":true}',0o640,UID,GID),
        RPT:(b"[55552]\n[1001]\n",0o640,UID,GID),
        record_path(identity):(b'{"fixture":"installation"}',0o600,UID,GID)}

class FixtureServices:
    """Pure, deterministic service-state adapter for forward journal tests."""
    def __init__(self,units,active):
        self.states={unit:["loaded","active" if active else "inactive",
                           "enabled" if active else "disabled"] for unit in units}
        self.states[journal.RADIO]=["loaded","active","enabled"]
    def state(self,name,**kwargs):
        return list(self.states[name])
    def call(self,*args):
        raise AssertionError("Forward fixture must not invoke service rollback")

def net_plan(mode,preserved):
    identity=journal.NET_IDS[mode]
    other="p25" if mode!="p25" else "ysf"
    before=dict(BASE_CONFIG,bridges=[])
    if preserved:
        before.update(netBridgeMode=other,bridges=[{"id":journal.NET_IDS[other],
            "mode":other,"node":"1999","cardType":other+"_net","manualDisconnect":True}])
    else:
        # Deliberately stale default without a corresponding backend.
        before["netBridgeMode"]=other
    after=dict(before,netBridgeMode=other if preserved else mode,
        bridges=[*before["bridges"],{"id":identity,"mode":mode,"node":"1999","cardType":mode+"_net"}])
    services=sorted(journal.service_names(mode,identity))
    adapter=FixtureServices(services,not preserved and mode!="m17")
    outputs={CONFIG:(json.dumps(after).encode(),0o640,UID,GID),
             record_path(identity):(b'{"fixture":"net"}',0o600,UID,GID)}
    return identity,before,after,services,adapter,outputs

def child(root,mode,phase,variant):
    if root==Path("/") or not root.is_dir() or not (root/".fixture").is_file():
        raise RuntimeError("Not a disposable fixture root")
    if variant in {"first","preserved"}:
        preserved=variant=="preserved"
        identity,before,after,units,adapter,outputs=net_plan(mode,preserved)
        if phase=="prepare":
            put(root,CONFIG,json.dumps(before).encode())
            j=journal.Journal.prepare(root,mode,identity,outputs,units,systemd=adapter,net=True)
            for logical,output in outputs.items():
                j.write(logical,output[0])
            j.commit()
            return
        j=journal.Journal.open(root,adapter)
        def activate(record,config):
            assert config==after and record["net"]["preserved"]==preserved
            # Only a synthetic activation marker; no commands or network.
            (root/".activation").write_text(record["identity"])
            if phase=="pause-forward":
                raise SystemExit(0)
            return {"verified":True}
        j.finish_net(activate)
        return
    identity,outputs=normal_paths(mode)
    if phase=="prepare":
        j=journal.Journal.prepare(root,mode,identity,outputs)
        if variant=="prepared":
            return
        if variant=="partial-stage":
            j.temp(CONFIG).write_bytes(b"unfinished fixture file")
            return
        j.write(CONFIG,outputs[CONFIG][0])
        if variant=="partial-write":
            return
        for logical in (RPT,record_path(identity)):
            j.write(logical,outputs[logical][0])
        return
    j=journal.Journal.open(root)
    if phase=="pause-rollback":
        original=j.replace
        def pause(logical,data,info):
            original(logical,data,info)
            raise SystemExit(0)
        j.replace=pause
    j.recover()

def run_child(root,mode,phase,variant):
    subprocess.run([sys.executable,str(Path(__file__).resolve()),"--child",str(root),mode,phase,variant],
                   check=True,timeout=30,capture_output=True)

def main():
    count=0
    for mode in MODES:
        for variant in ("prepared","partial-stage","partial-write","all-writes","paused-rollback"):
            with tempfile.TemporaryDirectory(prefix="asr-native-process-fixture-") as tmp:
                root=Path(tmp);(root/".fixture").touch();initialize(root)
                identity,outputs=normal_paths(mode)
                paths=(*outputs,"/etc/asterisk/unrelated.conf")
                before=snapshot(root,paths)
                run_child(root,mode,"prepare",variant)
                assert journal.pending(root)
                if variant=="paused-rollback":
                    run_child(root,mode,"pause-rollback",variant)
                    assert journal.pending(root)
                run_child(root,mode,"recover",variant)
                assert not journal.pending(root) and snapshot(root,paths)==before
                assert not any(p.name.startswith(".") and ".asr-native-" in p.name
                               for p in root.rglob("*"))
                count+=1
    print(f"Native journal: {count} separate-process prepare/partial-write/rollback-resume fixtures PASS")
    count=0
    for mode in journal.NET_IDS:
        for variant in ("first","preserved"):
            with tempfile.TemporaryDirectory(prefix="asr-native-net-process-fixture-") as tmp:
                root=Path(tmp);(root/".fixture").touch();initialize(root)
                identity,before,after,_,_,outputs=net_plan(mode,variant=="preserved")
                run_child(root,mode,"prepare",variant)
                assert journal.pending(root)
                snapshot_after=snapshot(root,(*outputs,RPT,"/etc/asterisk/unrelated.conf"))
                run_child(root,mode,"pause-forward",variant)
                assert journal.pending(root) and (root/".activation").read_text()==identity
                run_child(root,mode,"complete-forward",variant)
                assert not journal.pending(root) and snapshot(root,tuple(snapshot_after))==snapshot_after
                assert json.loads((root/CONFIG.lstrip("/")).read_text())==after
                count+=1
    print(f"Native Net journal: {count} separate-process forward-completion fixtures PASS")

if __name__=="__main__":
    if len(sys.argv)==6 and sys.argv[1]=="--child":
        child(Path(sys.argv[2]),*sys.argv[3:])
    elif len(sys.argv)==1:
        main()
    else:
        raise SystemExit("Invalid fixture arguments")
