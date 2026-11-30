#!/usr/bin/env python3
"""Real SIGKILL at transaction boundaries; explicit recovery on temp root."""
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
m=runpy.run_path(str(HERE/"asr-bridge-setup-zello-isolated.py"))
legacy=SimpleNamespace(**runpy.run_path(str(HERE/"asr-bridge-setup-zello-install.py")))
planner=legacy.planner
originals=(planner.CONFIG,planner.RPT,planner.MODULES)

class Lifecycle:
    def __init__(self,root,kill=False,stop_fail=False):
        self.root=root
        self.kill=kill
        self.stop_fail=stop_fail
        self.events=[]
    def preflight(self): pass
    def start(self,changed):
        self.events.append("start")
        (self.root/"service-active").touch()
        if self.kill:
            os.kill(os.getpid(),signal.SIGKILL)
    def verify(self,plan): pass
    def stop(self):
        self.events.append("stop")
        if self.stop_fail:
            raise RuntimeError("stop failed")
        (self.root/"service-active").unlink(missing_ok=True)
    def restore_radio(self,changed):
        self.events.append("radio")
        assert changed
    def restore_firewall(self):
        self.events.append("firewall")

def fixture(root):
    outputs={}
    for path in originals:
        f=root/path.lstrip("/")
        f.parent.mkdir(parents=True,exist_ok=True)
        if not f.exists():
            f.write_bytes(b"original")
            f.chmod(0o640)
        outputs[path]=(b"replacement",0o640,None,None)
    for path in m["fixed_paths"](planner)-set(originals)-{m["RECORD"]}:
        outputs[path]=(b"fixture-secret" if "credentials" in path else b"fixture",
                       0o600,os.getuid(),os.getgid())
    dirs={p:(mode,os.getuid(),os.getgid()) for p,(mode,_,_) in
          m["directory_spec"](1234,1234,33).items()}
    plan={"digest":"fixture","bridgeNode":1889,"ports":{"usrp_rx":34001,"usrp_tx":32001}}
    return outputs,dirs,plan

def child(root,phase):
    outputs,dirs,plan=fixture(root)
    real_atomic=legacy.atomic
    def atomic(path,data,mode):
        real_atomic(path,data,mode)
        if phase=="files" and path==root/planner.RPT.lstrip("/"):
            os.kill(os.getpid(),signal.SIGKILL)
    legacy.atomic=atomic
    m["transact"](root,plan,outputs,dirs,legacy,planner,Lifecycle(root,kill=phase=="starting"),
                  ownership=lambda *_:None)

def test(phase):
    with tempfile.TemporaryDirectory() as raw:
        root=Path(raw)
        outputs,dirs,plan=fixture(root)
        result=subprocess.run([sys.executable,__file__,"--child",str(root),phase])
        assert result.returncode==-signal.SIGKILL
        pending=root/m["PENDING"].lstrip("/")
        assert pending.exists() and pending.stat().st_mode & 0o777==0o600
        raw=pending.read_bytes()
        assert b"fixture-secret" not in raw
        journal=m["read_pending"](root,legacy,planner)
        assert journal["phase"]==phase
        try:
            m["transact"](root,plan,outputs,dirs,legacy,planner,Lifecycle(root),ownership=lambda *_:None)
        except ValueError:
            pass
        else:
            raise AssertionError("second install accepted")
        target=root/planner.RPT.lstrip("/")
        prior=target.read_bytes()
        target.write_bytes(b"unrelated administrator edit")
        try:
            m["recover"](root,legacy,planner,Lifecycle(root),ownership=lambda *_:None)
        except RuntimeError:
            assert target.read_bytes()==b"unrelated administrator edit" and pending.exists()
        else:
            raise AssertionError("unrelated edits overwritten")
        target.write_bytes(prior)
        if phase=="starting":
            try:
                m["recover"](root,legacy,planner,Lifecycle(root,stop_fail=True),ownership=lambda *_:None)
            except RuntimeError:
                assert pending.exists() and (root/"service-active").exists()
            else:
                raise AssertionError("failed stop ignored")
        life=Lifecycle(root)
        m["recover"](root,legacy,planner,life,ownership=lambda *_:None)
        assert not pending.exists()
        assert all((root/p.lstrip("/")).read_bytes()==b"original" for p in originals)
        assert all(not (root/p.lstrip("/")).exists() for p in dirs)
        assert all(not (root/p.lstrip("/")).exists() for p in outputs if p not in originals)
        assert life.events==(["stop","radio","firewall"] if phase=="starting" else [])
        assert not (root/"service-active").exists()

if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--child":
        child(Path(sys.argv[2]),sys.argv[3])
    else:
        for phase in ("files","starting"):
            test(phase)
        print("Zello installer SIGKILL: durable recovery, no new secret bytes, stale retry refusal, concurrent edit protection and failed-stop preservation PASS")
