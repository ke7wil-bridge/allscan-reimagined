#!/usr/bin/env python3
"""Pure fixed-mount service plan and configuration validation."""
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
m = runpy.run_path(str(HERE / "asr-zello-service-manager.py"))
config = {"schema":1,"trustedImage":"sha256:"+"a"*64,
          "runtimeImage":"sha256:"+"b"*64,"uid":1234,"gid":1234}
images, commands, mounts = m["plan"](config)
assert images["runtime"] == config["runtimeImage"]
assert commands["runtime"][-1] == "runtime"
assert commands["trusted"][-1] == "trusted"
assert {dst for _,dst,_ in mounts["runtime"]} == {"/asr","/credentials"}
assert all(ro for _,_,ro in mounts["runtime"])
assert {dst for _,dst,_ in mounts["trusted"]} == {"/asr","/settings","/policy","/history","/dashboard"}
assert {dst for _,dst,ro in mounts["trusted"] if not ro} == {"/history","/dashboard"}
for bad in (dict(config,uid=0),dict(config,gid=True),dict(config,runtimeImage="latest"),
            dict(config,mounts=["/var/run/docker.sock"]),dict(config,schema=True),
            dict(config,trustedImage=config["runtimeImage"])):
    try:
        m["plan"](bad)
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe manager settings accepted")
unit = (HERE/"systemd/allscan-reimagined-zello-isolated.service").read_text()
assert "ExecStartPre=" in unit and " --check" in unit
assert "KillMode=mixed" in unit and "TimeoutStopSec=90" in unit
assert "Restart=on-failure" in unit and "StartLimitBurst=3" in unit
print("Zello manager fixed mount plan and service unit contract: PASS")

egress = m["egress"]
assert egress["addresses"](["1.1.1.1","1.1.1.1","8.8.8.8"]) == ["1.1.1.1","8.8.8.8"]
for invalid in ([], ["127.0.0.1"], ["192.168.1.1"], ["224.0.0.1"], ["::1"],
                ["1.1.1.1; flush ruleset"]):
    try:
        egress["addresses"](invalid)
    except ValueError:
        pass
    else:
        raise AssertionError("unsafe endpoint accepted")
closed = egress["rules"](1234,34001,32001,[],closed=True)
assert "tcp dport 443" not in closed and "counter reject" in closed
batch = egress["rules"](1234,34001,32001,["1.1.1.1"],replace=True)
assert batch.startswith("delete table inet asr_zello_egress")
assert "meta skuid 1234 ip daddr 127.0.0.1 udp sport 34001 udp dport 32001" in batch
assert "flush ruleset" not in batch
print("Zello dedicated-UID egress rules and address validation: PASS")

# Debian 12 nftables 1.0.6 leaves table comments out of JSON.
# Accept only the exact table-level marker; a matching rule comment is not ownership.
import json
from unittest.mock import patch
table = {"family": "inet", "name": egress["TABLE"]}
marker = egress["MARKER"]
def old_nft(text, comment=None):
    def invoke(*args, **kwargs):
        if args[:2] == ("-j", "list"):
            entry = dict(table)
            if comment is not None:
                entry["comment"] = comment
            return json.dumps({"nftables":[{"table": entry}]})
        assert args == ("list", "table", "inet", egress["TABLE"])
        return text
    return invoke
header = "table inet " + egress["TABLE"] + " {\n"
with patch.dict(egress["installed"].__globals__, {"nft":old_nft(header+'\tcomment "'+marker+'"\n}\n')}):
    assert egress["installed"]()
for wrong, comment in (
        (header+'\tchain output {\n\t\tcomment "'+marker+'"\n}\n}\n',None),
        (header+'\tcomment "other"\n}\n',None),
        (header+'\tcomment "'+marker+'"\n}\n',"other")):
    with patch.dict(egress["installed"].__globals__, {"nft":old_nft(wrong,comment)}):
        try:
            egress["installed"]()
        except RuntimeError:
            pass
        else:
            raise AssertionError("unowned legacy nft table accepted")
print("Zello Debian 12 nftables table ownership compatibility: PASS")
