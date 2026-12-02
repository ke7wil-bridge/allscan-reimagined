#!/usr/bin/env python3
"""Host command contract and failure gates using an injected runner."""
from pathlib import Path
from types import SimpleNamespace
import runpy

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE/"asr-bridge-setup-zello-isolated.py"))
Host = m["HostLifecycle"]


class Fixture:
    def __init__(self):
        self.loaded = False
        self.active = False
        self.enabled = False
        self.ids = []
        self.firewall = False
        self.radio = True
        self.commands = []
        self.sample = {"schema":1,"sampleEpoch":100.25,"status":{"channelReady":True}}
        self.cleanup_allowed = True
        self.stop_allowed = True
        self.legacy = False
        self.node = True
        self.egress = {"installed":lambda:self.firewall,"remove_owned":self.remove}
        self.host = Host(1234,runner=self.run,egress=self.egress,
                         wall=lambda:100.5,sleep=lambda _:None,snapshot=lambda:self.sample)

    def remove(self,uid):
        assert uid==1234 and not self.ids and not self.active
        self.firewall=False

    def run(self,args,**kw):
        self.commands.append(args)
        name=Path(args[0]).name
        action=args[1]
        out=""
        rc=0
        if name=="systemctl":
            service=args[-1]
            if action=="show":
                prop=args[2].split("=",1)[1]
                if service=="asterisk.service":
                    out="active" if self.radio else "failed"
                elif service==Host.LEGACY:
                    out="loaded" if self.legacy else "not-found"
                else:
                    out={"LoadState":"loaded" if self.loaded else "not-found",
                         "ActiveState":"active" if self.active else "inactive",
                         "MainPID":"123" if self.active else "0",
                         "UnitFileState":"enabled" if self.enabled else "disabled"}[prop]
            elif action=="start":
                self.loaded=True
                self.active=True
                self.ids=["a"*64,"b"*64]
                self.firewall=True
            elif action=="stop":
                if self.stop_allowed:
                    self.active=False
                else:
                    rc=1
            elif action=="enable":
                self.enabled=True
            elif action=="disable":
                self.enabled=False
            elif action=="restart":
                self.radio=True
            elif action!="daemon-reload":
                raise AssertionError(args)
        elif name=="docker":
            out="\n".join(self.ids) if "--filter" in args else ""
        elif name=="python3":
            assert args[-1]=="--cleanup"
            if self.cleanup_allowed:
                self.ids=[]
            else:
                rc=1
        elif name=="asterisk":
            out="NODE 1889 STATISTICS" if self.node else "not found"
        else:
            raise AssertionError(args)
        return SimpleNamespace(returncode=rc,stdout=out,stderr="")

def reject(fn):
    try:
        fn()
    except RuntimeError:
        return
    raise AssertionError("failure gate accepted")

f=Fixture()
f.host.preflight()
f.host.start(True)
f.sample["sampleEpoch"]=100.5
f.host.verify({"bridgeNode":1889})
assert f.enabled
f.host.stop()
f.host.restore_radio(True)
f.host.restore_firewall()
assert not f.ids and not f.active and not f.enabled and not f.firewall
for field in ("loaded","legacy","firewall"):
    f=Fixture()
    setattr(f,field,True)
    reject(f.host.preflight)
    assert not any("start" in c for c in f.commands)
f=Fixture()
f.host.start(True)
messages = []
f.host.report = messages.append
f.sample = {"schema":1,"sampleEpoch":100.5,
            "status":{"channelReady":False,"qualificationPhase":"awaiting_client",
                      "qualificationObserved":["ready","upstream_closed_before_ready","private payload",{}]}}
reject(lambda:f.host.verify({"bridgeNode":1889}))
assert not f.enabled
assert any("upstream_closed_before_ready" in m for m in messages)
assert not any("private payload" in m for m in messages)
f=Fixture()
f.host.start(True)
reject(lambda:f.host.verify({"bridgeNode":1889})) # stale sample
assert not f.enabled
f.sample["sampleEpoch"]=100.5
f.node=False
reject(lambda:f.host.verify({"bridgeNode":1889}))
assert not f.enabled
f.stop_allowed=False
reject(f.host.stop)
reject(f.host.restore_firewall)
assert f.firewall and f.ids
f.stop_allowed=True
f.cleanup_allowed=False
reject(f.host.stop)
assert f.ids and f.firewall
print("Zello host lifecycle: fresh-only checks, authenticated startup, ASL registration, stop/cleanup and firewall rollback guards PASS")
