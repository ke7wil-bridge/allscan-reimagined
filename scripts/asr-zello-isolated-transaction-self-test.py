#!/usr/bin/env python3
"""Fault injection against actual temporary filesystem and simulated services."""
import json
import os
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE/"asr-bridge-setup-zello-isolated.py"))
legacy = SimpleNamespace(**runpy.run_path(str(HERE/"asr-bridge-setup-zello-install.py")))
planner = legacy.planner

class Lifecycle:
    def __init__(self, fault=None):
        self.fault = fault
        self.events = []
    def preflight(self):
        self.events.append("preflight")
        if self.fault == "preflight":
            raise RuntimeError("preflight failed")
    def start(self, changed):
        assert changed
        self.events.append("start")
        if self.fault == "start":
            raise RuntimeError("start failed")
    def verify(self, plan):
        self.events.append("verify")
        if self.fault == "verify":
            raise RuntimeError("verification failed")
    def stop(self):
        self.events.append("stop")
    def restore_radio(self, changed):
        assert changed
        self.events.append("radio")
    def restore_firewall(self):
        self.events.append("firewall")
    def restore_legacy(self):
        self.events.append("legacy")

def exercise(fail_after=None, fault=None, migration=False):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        originals={}
        outputs={}
        for p in (planner.CONFIG,planner.RPT,planner.MODULES):
            f=root/p.lstrip("/")
            f.parent.mkdir(parents=True,exist_ok=True)
            f.write_bytes(b"original")
            f.chmod(0o640)
            originals[p]=f.read_bytes()
            outputs[p]=(b"new",0o640,None,None)
        outputs.update({m["MANAGER"]:(b"manager",0o600,0,0),
                        m["BASE"]+"/settings/trusted.json":(b"settings",0o640,0,1234),
                        m["BASE"]+"/credentials/zello.json":(b"secret",0o640,0,1234),
                        m["BASE"]+"/credentials/zello.key":(b"key",0o640,0,1234),
                        m["UNIT"]:(b"unit",0o644,0,0)})
        outputs = {p:(data,mode,os.getuid() if uid is not None else None,
                      os.getgid() if gid is not None else None)
                   for p,(data,mode,uid,gid) in outputs.items()}
        plan={"digest":"test","bridgeNode":1889,"ports":{"usrp_rx":34001,"usrp_tx":32001},
              "legacyMigration":migration}
        dirs={p:(mode,os.getuid(),os.getgid())
              for p,(mode,_,_) in m["directory_spec"](1234,1234,33).items()}
        prior_record=b'{"schema":1,"service":"allscan-reimagined-zello.service"}\n'
        if migration:
            base=root/m["BASE"].lstrip("/")
            base.mkdir(parents=True)
            base.chmod(dirs[m["BASE"]][0])
            record=root/m["RECORD"].lstrip("/")
            record.parent.mkdir(parents=True,exist_ok=True)
            record.write_bytes(prior_record)
            record.chmod(0o600)
        lifecycle=Lifecycle(fault)
        try:
            result=m["transact"](root,plan,outputs,dirs,legacy,planner,lifecycle,
                                 fail_after=fail_after,ownership=lambda *_:None)
        except RuntimeError:
            assert fail_after or fault
            assert all((root/p.lstrip("/")).read_bytes()==data for p,data in originals.items())
            assert all(not (root/p.lstrip("/")).exists() for p in outputs if p not in originals)
            record=root/m["RECORD"].lstrip("/")
            assert (record.read_bytes()==prior_record) if migration else not record.exists()
            assert all((p==m["BASE"] and migration) or not (root/p.lstrip("/")).exists() for p in dirs)
            if "start" in lifecycle.events:
                expected=["stop","radio","firewall"]+(["legacy"] if migration else [])
                assert lifecycle.events[-len(expected):]==expected
        else:
            assert not fail_after and not fault
            assert result["provisioningVerified"] and not result["liveAudioVerified"]
            record=json.loads((root/m["RECORD"].lstrip("/")).read_text())
            assert record["runtimeProfile"]==m["PROFILE"]
            assert lifecycle.events==["preflight","start","verify"]
            for p in outputs:
                assert (root/p.lstrip("/")).read_bytes()==outputs[p][0]
            try:
                m["transact"](root,plan,outputs,dirs,legacy,planner,lifecycle,ownership=lambda *_:None)
            except ValueError:
                pass
            else:
                raise AssertionError("existing install overwritten")
for n in range(1,10):
    exercise(fail_after=n)
for fault in ("preflight","start","verify"):
    exercise(fault=fault)
exercise()
exercise(fault="verify",migration=True)
exercise(migration=True)
print("Zello isolated transaction: nine file fault points, migration restore, preflight/start/verify rollback, success, existing install refusal PASS")
