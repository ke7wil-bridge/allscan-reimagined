#!/usr/bin/env python3
"""Exact ownership planning with synthetic file bytes and actual ASL renderer."""
import dataclasses
import json
import os
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace

here=Path(__file__).resolve().parent
m=runpy.run_path(str(here/"asr-bridge-setup-zello-isolated.py"))
legacy=SimpleNamespace(**runpy.run_path(str(here/"asr-bridge-setup-zello-install.py")))
planner=legacy.planner
def refuse(fn):
    try:
        fn()
    except (OSError,ValueError,RuntimeError):
        return
    raise AssertionError("ambiguous ownership accepted")
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    def file(p):
        return root/p.lstrip("/")
    def write(p,data):
        f=file(p)
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_bytes(data)
        f.chmod(0o600)
    config={"node":"1999","bridges":[{"id":"m17","mode":"m17","node":"1002"}]}
    original=b"[nodes]\n1999 = radio@127.0.0.1:4569/1999,NONE\n[1999]\nduplex=0\n[1002]\nduplex=0\n"
    write(planner.CONFIG,json.dumps(config).encode())
    write(planner.RPT,original)
    write(planner.MODULES,b"load = chan_usrp.so\n")
    settings=planner.ZelloSettings("zello","fixture","fixture","fixture")
    plan={"settings":dataclasses.asdict(settings),"bridgeNode":1001,"ports":planner.port_block("zello"),"digest":"fixture"}
    outputs={p:(v[0],v[1],None,None) for p,v in planner.integration_files(root,plan).items()}
    cfg=json.loads(outputs[planner.CONFIG][0])
    cfg["bridges"][-1]["zelloRuntimeProfile"]=m["PROFILE"]
    outputs[planner.CONFIG]=(json.dumps(cfg).encode(),0o600,None,None)
    dedicated=m["fixed_paths"](planner)-{planner.CONFIG,planner.RPT,planner.MODULES,m["RECORD"]}
    for p in dedicated:
        outputs[p]=(b"fixture owned file\n",0o600,None,None)
    evidence=m["retirement_evidence"](root,plan,outputs,legacy,planner,1234)
    assert set(evidence["files"])==dedicated
    for p,v in outputs.items():
        write(p,v[0])
    record={"schema":2,"bridgeId":"zello","bridgeNode":1001,"ports":plan["ports"],"runtimeProfile":m["PROFILE"],
            "service":m["HostLifecycle"].SERVICE,"retirement":evidence}
    write(m["RECORD"],json.dumps(record).encode())
    def preview():
        return m["retirement_preview"](root,legacy,planner)
    before={p:file(p).read_bytes() for p in (*outputs,m["RECORD"])}
    result,revised=preview()
    assert result["activationBlocked"] and result["bridgeNode"]==1001
    assert json.loads(revised[planner.CONFIG])==config
    rpt=revised[planner.RPT]
    assert b"ASR BRIDGE SETUP BEGIN zello" not in rpt and b"[1001]" not in rpt
    assert b"[1002]\nduplex=0" in rpt and b"[1999]\nduplex=0" in rpt
    assert b"[asr-bridge-controlstates]" in rpt
    assert planner.MODULES not in revised and file(planner.MODULES).read_bytes()==before[planner.MODULES]
    assert all(file(p).read_bytes()==v for p,v in before.items())
    # A later edit to another card is preserved rather than rolled back.
    cfg["bridges"][0]["title"]="Changed M17"
    write(planner.CONFIG,json.dumps(cfg).encode())
    updated,revised=preview()
    assert updated["digest"]!=result["digest"]
    assert json.loads(revised[planner.CONFIG])["bridges"]==[cfg["bridges"][0]]
    cfg["bridges"][0]["node"]="1001"
    write(planner.CONFIG,json.dumps(cfg).encode())
    refuse(preview)
    write(planner.CONFIG,before[planner.CONFIG])
    write(planner.RPT,before[planner.RPT].replace(b"duplex = 0",b"duplex = 1"))
    refuse(preview)
    write(planner.RPT,before[planner.RPT])
    owned=m["MANAGER"]
    write(owned,b"modified")
    refuse(preview)
    write(owned,before[owned])
    write(m["RECORD"],json.dumps(dict(record,schema=1)).encode())
    refuse(preview)
    write(m["RECORD"],before[m["RECORD"]])
    write(m["PENDING"],b"fixture")
    refuse(preview)
    file(m["PENDING"]).unlink()
    assert preview()[0]["digest"]==result["digest"]
print("Zello retirement ownership preview: real renderer, exact removal, unrelated edits preserved, ambiguous ownership refusal PASS")
