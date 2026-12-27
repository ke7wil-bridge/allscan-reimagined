#!/usr/bin/env python3
"""Local-image manifest/preview/render tests; no host modifications."""
import json
import os
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE/"asr-bridge-setup-zello-isolated.py"))
legacy = runpy.run_path(str(HERE/"asr-bridge-setup-zello-install.py"))
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    path = root/m["MANIFEST"].lstrip("/")
    path.parent.mkdir(parents=True)
    cfg = path.parent/"config.json"
    cfg.write_text('{"node":"55553","bridges":[]}')
    rpt=path.parent/"rpt.conf"
    rpt.write_text("[nodes]\n")
    data = {"schema":1,"contract":m["PROFILE"],"source":"local-test","version":"1",
            "permissionReference":"admin-local-use","localUnmodifiedBuild":True,"localUseOnly":True,
            "runtimeImage":"sha256:"+"a"*64,"trustedImage":"sha256:"+"b"*64}
    def publish(value):
        path.write_text(json.dumps(value))
        path.chmod(0o600)
    def refuse(fn):
        try:
            fn()
        except (OSError,ValueError):
            return
        raise AssertionError("unsafe input accepted")
    publish(data)
    settings = SimpleNamespace(bridge_id="zello",ws_endpoint="wss://zello.io/ws")
    raw_settings = {"bridge_id":"zello","username":"fixture","channel":"fixture",
                    "issuer":"fixture","ws_endpoint":settings.ws_endpoint,
                    "zello_to_asl_gain_db":2.5,"asl_to_zello_gain_db":-1.5}
    planner = SimpleNamespace(rooted=lambda r, l: r / l.lstrip("/"), CONFIG="/etc/allscan-reimagined/config.json",
        RPT="/etc/allscan-reimagined/rpt.conf",MODULES="/etc/allscan-reimagined/modules.conf",
        plan=lambda *_,**kw: {"settings":raw_settings,"ports":{"usrp_rx":34001,"usrp_tx":32001},
                         "bridgeNode":1889,"digest":"base"},
        integration_files=lambda *_: {"/etc/allscan-reimagined/config.json":
            (b'{"bridges":[{"id":"zello","mode":"zello"}]}',0o644)})
    seen=[]
    def preview():
        return m["preview"](root,settings,planner,owner=os.getuid(),image_check=seen.append)
    first=preview()
    assert "compose" not in first["resources"] and first["resources"]["credentials"].endswith("/credentials/zello.json")
    for prior in ("; ASR BRIDGE SETUP BEGIN zello\n", "1889 = radio@127.0.0.1:4569/1889,NONE\n",
                  "[1889] ; previously allocated node\n", "[1889](node-main)\n"):
        rpt.write_text(prior)
        refuse(preview)
    rpt.write_text("[nodes]\n")
    assert seen and first["runtime"]["runtimeImage"]==data["runtimeImage"]
    assert first["digest"]==preview()["digest"]
    publish(dict(data,version="2"))
    assert first["digest"]!=preview()["digest"]
    for bad in (dict(data,localUseOnly=False),dict(data,localUnmodifiedBuild=False),
                dict(data,runtimeImage="latest"),dict(data,contract="other"),
                dict(data,trustedImage=data["runtimeImage"])):
        publish(bad)
        refuse(preview)
    publish(data)
    path.chmod(0o644)
    refuse(preview)
    path.chmod(0o600)
    cfg.write_text('{"bridges":[{"id":"zello","mode":"zello"}]}')
    refuse(preview)
    cfg.write_text('{"bridges":[]}')
    plan=preview()
    outputs=m["render"](root,plan,{"password":"fixture-only",
        "privateKey":"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"},
        planner,SimpleNamespace(**legacy),uid=1234,gid=1234,unit=b"fixture unit")
    manager=json.loads(outputs[m["MANAGER"]][0])
    assert manager["runtimeImage"]==data["runtimeImage"]
    assert "password" not in manager
    trusted=json.loads(outputs[m["BASE"]+"/settings/trusted.json"][0])
    assert trusted["inbound_db"]==2.5 and trusted["outbound_db"]==-1.5
    assert "password" not in trusted
    creds=outputs[m["BASE"]+"/credentials/zello.json"]
    assert creds[1:]==(0o640,0,1234)
    assert json.loads(creds[0])["password"]=="fixture-only"
    assert json.loads(outputs[planner.CONFIG][0])["bridges"][0]["zelloRuntimeProfile"]==m["PROFILE"]
    assert cfg.read_text()=='{"bridges":[]}'
    assert "asteriskContainer" not in manager
    docker=m["render"](root,plan,{"password":os.urandom(8).hex(),
        "privateKey":"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"},
        planner,SimpleNamespace(**legacy),uid=1234,gid=1234,unit=b"fixture unit",
        container="allstarlink3")
    assert json.loads(docker[m["MANAGER"]][0])["asteriskContainer"]=="allstarlink3"
    assert m["profile_container"]() is None  # no provisioning profile: native
    print("Zello isolated local-image manifest, preview digest, secret separation and fresh-only render: PASS")

# Dependency probing is read-only and reports the actual missing prerequisite.
seen=[]
def healthy(args,**kw):
    seen.append(args)
    return SimpleNamespace(returncode=0,stdout="fixture version")
m["native_dependencies"](runner=healthy)
assert [cmd[0] for cmd in seen]==["/usr/bin/docker","/usr/bin/systemctl","/usr/sbin/nft"]
def missing_nft(args,**kw):
    if args[0]=="/usr/sbin/nft":
        raise FileNotFoundError(args[0])
    return healthy(args,**kw)
try:
    m["native_dependencies"](runner=missing_nft)
except ValueError as exc:
    assert "nftables is unavailable" in str(exc)
else:
    raise AssertionError("missing nftables accepted")
print("Isolated Zello native dependency diagnostics: PASS")
