#!/usr/bin/env python3
"""Optional offline durable-install qualification using genuine verified upstream bundles.

No runtime is executed, no system services are managed, and all install
destinations are newly created scratch trees. No live credentials are used.
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
os.umask(0o022)

def load(name,filename):
    spec=importlib.util.spec_from_file_location(name,HERE/filename)
    module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module

journal=load("verified_bundle_journal","asr-native-install-journal.py")
digital=load("verified_bundle_digital","asr-bridge-setup-digital-install.py")
dmr=load("verified_bundle_dmr","asr-bridge-setup-dmr-install.py")
CONFIG=journal.CONFIG
RPT=journal.RPT
MODULES="/etc/asterisk/modules.conf"
STATE="/var/lib/allscan-reimagined/bridge-setup/"

class Interrupted(BaseException):
    pass

def put(root,path,data):
    target=root/path.lstrip("/")
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_bytes(data)
    target.chmod(0o640)

def snapshot(root):
    return {"/"+p.relative_to(root).as_posix():journal.current(p)
            for p in root.rglob("*") if p.is_file() and
            not ("/"+p.relative_to(root).as_posix()).startswith((STATE+"backups/",journal.BASE+"/"))}

def exercise(stage_root):
    count=0
    for mode in ("dmr","ysf","p25","nxdn"):
        installer=dmr if mode=="dmr" else digital
        stage=stage_root/mode
        installer.sources.verify(stage,mode)
        for role in ("standard","net"):
            with tempfile.TemporaryDirectory(prefix="asr-verified-native-fixture-") as tmp:
                root=Path(tmp)
                prior={"node":"55552","callsign":"N0TEST","bridges":[]}
                rpt=b"[nodes]\n55552 = radio@127.0.0.1/55552,NONE\n[55552]\n"
                if role=="net":
                    selected="p25" if mode!="p25" else "ysf"
                    prior.update(netBridgeMode=selected,bridges=[{"id":journal.NET_IDS[selected],
                        "mode":selected,"node":"1999","cardType":selected+"_net","manualDisconnect":True}])
                    rpt=b"[nodes]\n55552 = radio@127.0.0.1/55552,NONE\n1999 = radio@127.0.0.1/1999,NONE\n[55552]\n[1999]\n"
                put(root,CONFIG,json.dumps(prior).encode())
                put(root,RPT,rpt)
                put(root,MODULES,b"load = app_rpt.so\nload = chan_usrp.so\n")
                put(root,"/etc/os-release",b"ID=debian\n")
                put(root,"/etc/asterisk/unrelated.conf",b"unchanged")
                identity=mode+"_test" if role=="standard" else journal.NET_IDS[mode]
                if mode=="dmr":
                    settings=installer.planner.DmrSettings(bridge_id=identity,callsign="N0TEST",
                        dmr_id=1234567,talkgroup=0 if role=="net" else 67498,title="Fixture",
                        bridge_role=role,tgif_essid=98 if role=="net" else None)
                    inputs=("synthetic-fixture-key",)
                    kwargs={"static_token":"synthetic-fixture-token-"+"x"*24}
                else:
                    settings=installer.planner.DigitalSettings(mode,identity,"N0TEST",1234567,
                        15846,"127.0.0.1",41400,bridge_role=role)
                    inputs=({"username":"fixture","password":"synthetic-fixture","passwordHash":"$7$fixture"},)
                    kwargs={}
                plan=installer.planner.plan(root,settings)
                before=snapshot(root)
                record=STATE+"installations/"+identity+".json"
                original_load=installer.load
                original_write=journal.Journal.write
                def loader(name,filename):
                    return journal if filename=="asr-native-install-journal.py" else original_load(name,filename)
                def write(self,logical,data):
                    original_write(self,logical,data)
                    if logical==record:
                        raise Interrupted()
                # Exercise all genuine file specifications and the installation
                # record boundary, not a synthetic replacement file inventory.
                with patch.object(installer,"load",side_effect=loader),patch.object(journal.Journal,"write",write):
                    try:
                        installer.install(root,settings,stage,*inputs,expected_digest=plan["digest"],
                                          durable=True,**kwargs)
                    except Interrupted:
                        pass
                    else:
                        raise AssertionError("Installation record boundary not reached")
                assert journal.pending(root)
                pending=journal.Journal.open(root)
                assert len(pending.record["files"])>=10
                pending.recover()
                assert not journal.pending(root) and snapshot(root)==before
                result=installer.install(root,settings,stage,*inputs,expected_digest=plan["digest"],durable=True,**kwargs)
                assert result["ok"] and not journal.pending(root)
                final=json.loads((root/CONFIG.lstrip("/")).read_text())
                assert any(r["id"]==identity for r in final["bridges"])
                if role=="net":
                    assert final["netBridgeMode"]==selected and final["bridges"][0]==prior["bridges"][0]
                    assert (root/RPT.lstrip("/")).read_bytes()==rpt
                assert (root/"etc/asterisk/unrelated.conf").read_bytes()==b"unchanged"
                count+=1
                print(f"{mode.upper()} {role}: real verified file specification, durable rollback, clean retry PASS",flush=True)
    print(f"All {count} upstream-bundle durable installer scenarios PASS")

if __name__=="__main__":
    if len(sys.argv)!=2:
        raise SystemExit("Usage: asr-native-verified-bundle-self-test.py <verified-stage-root>")
    exercise(Path(sys.argv[1]).resolve())
