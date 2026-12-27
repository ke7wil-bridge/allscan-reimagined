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
    plan={"settings":dataclasses.asdict(settings),"bridgeNode":1001,"iaxBindPort":4569,"ports":planner.port_block("zello"),"digest":"fixture"}
    outputs={p:(v[0],v[1],None,None) for p,v in planner.integration_files(root,plan).items()}
    cfg=json.loads(outputs[planner.CONFIG][0])
    cfg["bridges"][-1]["zelloRuntimeProfile"]=m["PROFILE"]
    outputs[planner.CONFIG]=(json.dumps(cfg).encode(),0o600,None,None)
    dedicated=m["fixed_paths"](planner)-{planner.CONFIG,planner.RPT,planner.MODULES,m["RECORD"]}
    for p in dedicated:
        outputs[p]=(b"fixture owned file\n",0o600,None,None)
    # The exact planned custom IAX port is part of doorway ownership.
    for port in (4569, 4572, 4574):
        write("/etc/asterisk/iax.conf",f"[general]\nbindport={port}\n".encode())
        port_plan=dict(plan,iaxBindPort=port)
        port_outputs={p:(v[0],v[1],None,None) for p,v in planner.integration_files(root,port_plan).items()}
        rendered=port_outputs[planner.RPT][0]
        assert f"1001 = radio@127.0.0.1:{port}/1001,NONE".encode() in rendered
        m["retirement_evidence"](root,port_plan,port_outputs,legacy,planner,1234)
        mismatched=dict(port_outputs)
        old_mapping=f"1001 = radio@127.0.0.1:{port}/1001,NONE".encode()
        wrong_mapping=f"1001 = radio@127.0.0.1:{port+1}/1001,NONE".encode()
        mismatched[planner.RPT]=(rendered.replace(old_mapping,wrong_mapping),*port_outputs[planner.RPT][1:])
        refuse(lambda: m["retirement_evidence"](root,port_plan,mismatched,legacy,planner,1234))
    file("/etc/asterisk/iax.conf").unlink()
    # Older installations may have shared defaults inserted inside the
    # marker before the node header. Migration must move only the marker,
    # keep the exact prefix, and bind future retirement to the node alone.
    marker=b"; ASR BRIDGE SETUP BEGIN zello\n"
    prefix=(b"\n; shared transport defaults\n"
            b"hangtime = 0\nalthangtime = 0\ntotime = 180000\n"
            b"nounkeyct = 1\nlinkunkeyct = 1\nholdofftelem = 1\n"
            b"telemdefault = 0\ntelemdynamic = 0\n"
            b"echolinkdefault = 0\necholinkdynamic = 0\n"
              b"phonelinkdefault = 0\nphonelinkdynamic = 0\n"
              b"guilinkdefault = 0\nguilinkdynamic = 0\n"
              b"link_functions = functions\nphone_functions = functions\n"
              b"dphone_functions = functions\nwait_times = wait-times\n\n")
    canonical=outputs[planner.RPT][0]
    prior=canonical.replace(marker,marker+prefix)
    write(planner.RPT,prior)
    migrated_plan=dict(plan,legacyMigration=True)
    migration_outputs=m["render"](root,dict(migrated_plan,runtime={"contract":m["PROFILE"],
        "runtimeImage":"sha256:"+"a"*64,"trustedImage":"sha256:"+"b"*64}),
        {"password":"fixture-only","privateKey":"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"},
        planner,legacy,uid=1234,gid=1234,unit=b"fixture unit")
    migrated_rpt=migration_outputs[planner.RPT][0]
    assert migrated_rpt==canonical.replace(marker,prefix+marker)
    assert migrated_rpt.replace(marker,b"",1)==prior.replace(marker,b"",1)
    migrated_evidence=m["retirement_evidence"](root,migrated_plan,migration_outputs,legacy,planner,1234,existing=True)
    for p,v in migration_outputs.items():
        write(p,v[0])
    write(m["RECORD"],json.dumps({"schema":2,"bridgeId":"zello","bridgeNode":1001,
        "ports":plan["ports"],"runtimeProfile":m["PROFILE"],"service":m["HostLifecycle"].SERVICE,
        "retirement":migrated_evidence}).encode())
    _,migration_retired=m["retirement_preview"](root,legacy,planner)
    assert prefix in migration_retired[planner.RPT]
    assert marker not in migration_retired[planner.RPT] and b"[1001]" not in migration_retired[planner.RPT]
    for bad in (prior.replace(prefix,prefix+b"[unrelated]\n"),
                prior.replace(prefix,prefix+b"unknown = 1\n"),
                prior.replace(prefix,prefix+b"hangtime = 1\n"),
                prior.replace(b"duplex = 0",b"duplex = 1")):
        refuse(lambda: m["migration_doorway"](bad.decode(),canonical.decode(),1001))
    refuse(lambda: m["migration_doorway"](prior.decode(),canonical.decode()+"; unrelated edit\n",1001))
    # Restore the fresh fixture before the remaining retirement tests.
    write(planner.CONFIG,json.dumps(config).encode())
    write(planner.RPT,original)
    write(planner.MODULES,b"load = chan_usrp.so\n")
    file(m["RECORD"]).unlink()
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

class Retiring:
    def __init__(self,uid,fail=False):
        self.uid=uid
        self.active=True
        self.firewall=True
        self.events=[]
        self.fail=fail
    def stop(self):
        self.events.append("stop")
        if self.fail:
            raise RuntimeError("injected stop refusal")
        self.active=False
    def assert_stopped(self):
        assert not self.active
    def restore_radio(self,changed):
        assert not self.active
        self.events.append("radio" if changed else "reload")
    def verify_retired_node(self,node):
        assert not self.active and node==1001
        assert b"[1001]" not in file(planner.RPT).read_bytes()
    def restore_firewall(self):
        assert not self.active
        self.firewall=False

def retirement_fixture(root):
    uid=os.getuid() or 1234
    gid=os.getgid() or 1234
    for p,raw in before.items():
        write(p,raw)
    r=json.loads(before[m["RECORD"]])
    r["retirement"]["serviceUid"]=uid
    write(m["RECORD"],json.dumps(r).encode())
    for p in m["directory_spec"](uid,gid,gid):
        d=file(p)
        d.mkdir(parents=True,exist_ok=True)
        d.chmod(0o750)
        if p in (m["BASE"]+"/dashboard",m["STATE"]+"/history"):
            if os.geteuid()==0:
                os.chown(d,uid,gid)
        else:
            if os.geteuid()==0:
                os.chown(d,0,0)
    for p,names in m["retirement_generated"]().items():
        for name in names:
            f=file(p)/name
            f.write_bytes(b"synthetic generated data")
            f.chmod(0o600)
            if os.geteuid()==0:
                os.chown(f,file(p).stat().st_uid,file(p).stat().st_gid)
    return Retiring(uid)

def finish_check(lifecycle):
    assert not lifecycle.active and not lifecycle.firewall
    assert json.loads(file(planner.CONFIG).read_bytes())==config
    assert b"[1999]" in file(planner.RPT).read_bytes() and b"[1002]" in file(planner.RPT).read_bytes()
    assert b"[1001]" not in file(planner.RPT).read_bytes()
    assert file(planner.MODULES).read_bytes()==before[planner.MODULES]
    assert all(not file(p).exists() for p in dedicated|{m["RECORD"],m["RETIRE_PENDING"]})
    assert all(not file(p).exists() for p in m["directory_spec"](1,1,1))

def begin(lifecycle,checkpoint=lambda _:None):
    digest=m["retirement_preview"](root,legacy,planner)[0]["digest"]
    return m["retirement_begin"](root,legacy,planner,lifecycle,digest,checkpoint=checkpoint)

# Record every checkpoint during one successful retirement and test a
# simulated interruption at each one using separate temporary roots.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    lifecycle=retirement_fixture(root)
    checkpoints=[]
    assert begin(lifecycle,checkpoints.append)["retired"]
    finish_check(lifecycle)
for interrupt in checkpoints:
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        lifecycle=retirement_fixture(root)
        def crash(phase):
            if phase==interrupt:
                raise RuntimeError("injected interruption")
        refuse(lambda:begin(lifecycle,crash))
        assert file(m["RETIRE_PENDING"]).is_file()
        if interrupt=="journal":
            assert lifecycle.active and file(m["RECORD"]).exists()
        assert m["retirement_resume"](root,legacy,planner,lifecycle)["retired"]
        finish_check(lifecycle)

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    lifecycle=retirement_fixture(root)
    digest=m["retirement_preview"](root,legacy,planner)[0]["digest"]
    refuse(lambda:m["retirement_begin"](root,legacy,planner,lifecycle,"0"*64))
    assert not file(m["RETIRE_PENDING"]).exists() and lifecycle.active
    lifecycle.fail=True
    refuse(lambda:m["retirement_begin"](root,legacy,planner,lifecycle,digest))
    assert lifecycle.active and lifecycle.firewall and file(m["RECORD"]).exists()
    assert file(planner.CONFIG).read_bytes()==before[planner.CONFIG]
    lifecycle.fail=False
    changed=before[planner.CONFIG]+b" "
    write(planner.CONFIG,changed)
    refuse(lambda:m["retirement_resume"](root,legacy,planner,lifecycle))
    assert lifecycle.active and file(planner.CONFIG).read_bytes()==changed
    write(planner.CONFIG,before[planner.CONFIG])
    unexpected=file(m["BASE"])/"unrelated"
    unexpected.write_bytes(b"preserve")
    refuse(lambda:m["retirement_resume"](root,legacy,planner,lifecycle))
    assert lifecycle.firewall and unexpected.read_bytes()==b"preserve"
    assert file(m["RECORD"]).exists()
    unexpected.unlink()
    assert m["retirement_resume"](root,legacy,planner,lifecycle)["retired"]
    finish_check(lifecycle)
print("Zello retirement forward recovery:",len(checkpoints),"interruption points, stop gate, stale digest and unrelated data refusal PASS")

# Known leftovers of an older Zello install are removed with the bridge;
# anything unknown stops the removal BEFORE the service is stopped, by name.
def plant_leftovers(root):
    uid=os.getuid() if os.geteuid()!=0 else 0
    for logical in sorted(m["LEFTOVER_FILES"]):
        f=file(logical)
        if not f.parent.exists():
            f.parent.mkdir(parents=True)
            f.parent.chmod(0o755)
        f.write_bytes(("leftover "+logical).encode())
        f.chmod(0o644)
    return

def refusal_text(fn):
    try:
        fn()
    except m["RetirementRefused"] as error:
        return str(error)
    raise AssertionError("unknown item accepted")

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    lifecycle=retirement_fixture(root)
    plant_leftovers(root)
    plan,_=m["retirement_preview"](root,legacy,planner)
    assert sorted(plan["leftoverFiles"])==sorted(m["LEFTOVER_FILES"])
    assert begin(lifecycle)["retired"]
    finish_check(lifecycle)
    assert not file(m["BASE"]).exists() and not file(m["STATE"]).exists()

# Josh's case: a journal written before leftovers were recognised, still in the
# stopping phase, with the leftovers present. Resume adopts them and finishes.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    lifecycle=retirement_fixture(root)
    def crash(phase):
        if phase=="journal":
            raise RuntimeError("injected interruption")
    refuse(lambda:begin(lifecycle,crash))
    journal=json.loads(file(m["RETIRE_PENDING"]).read_bytes())
    assert journal["phase"]=="stopping" and not (set(journal["owned"])&m["LEFTOVER_FILES"])
    plant_leftovers(root)
    assert lifecycle.active
    assert m["retirement_resume"](root,legacy,planner,lifecycle)["retired"]
    finish_check(lifecycle)
    assert not file(m["BASE"]).exists()

# Unknown or unsafe items: refused before the service stops, naming the item.
for label,make,expect in (
    ("unknown file",lambda: (file(m["BASE"])/"notes.txt").write_bytes(b"x"),"notes.txt"),
    ("unknown file inside leftover dir",lambda: (file(m["BASE"]+"/secrets")/"extra.key").write_bytes(b"x"),"extra.key"),
    ("symlink leftover",lambda: os.symlink("/etc/passwd",file(m["BASE"])/"compose.yml"),"compose.yml"),
    ("group-writable leftover",lambda: (file(m["BASE"]+"/secrets")/"zello.key").chmod(0o664),"zello.key"),
):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        lifecycle=retirement_fixture(root)
        if label!="unknown file":
            plant_leftovers(root)
        if label=="symlink leftover":
            (file(m["BASE"])/"compose.yml").unlink()
        make()
        said=refusal_text(lambda:m["retirement_preview"](root,legacy,planner))
        assert expect in said and "nothing was changed" in said, (label,said)
        assert lifecycle.active and file(m["RECORD"]).exists() and not file(m["RETIRE_PENDING"]).exists()
        # Same refusal from a journal that is already pending (resume path).
        if label=="unknown file":
            (file(m["BASE"])/"notes.txt").unlink()
            def crash2(phase):
                if phase=="journal":
                    raise RuntimeError("injected interruption")
            refuse(lambda:begin(lifecycle,crash2))
            make()
            said=refusal_text(lambda:m["retirement_resume"](root,legacy,planner,lifecycle))
            assert expect in said and lifecycle.active, said
print("Zello retirement leftovers: known leftovers removed, pending journal adopted, unknown or unsafe items refused by name before stop PASS")
