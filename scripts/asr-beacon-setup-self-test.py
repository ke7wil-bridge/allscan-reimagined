#!/usr/bin/env python3
"""Exercise fresh and adopted configuration with no network or host writes."""
import importlib.util
import json
import tempfile
from pathlib import Path

spec = importlib.util.spec_from_file_location("beacon_setup", Path(__file__).with_name("asr-bridge-setup-beacon.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

def write(root, logical, value):
    p = root / logical.lstrip("/")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(value)

def reject(root, request):
    try:
        m.plan(root, request)
    except (m.PlanError, ValueError):
        return
    raise AssertionError("unsafe plan accepted")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    cfg = {"node":"123456","bridges":[{"id":"dmr","mode":"dmr","node":"1001","setupPorts":{"usrp_rx":40000,"usrp_tx":40001}}]}
    rpt = "[node-main](!)\nduplex=2\n[123456](node-main)\n[nodes]\n123456 = radio@127.0.0.1/123456,NONE\n"
    write(root,m.CONFIG,json.dumps(cfg))
    write(root,m.RPT,rpt)
    write(root,m.IAX,"[general]\nbindport = 4574 ; custom\n")
    write(root,m.MODULES,"[modules]\nautoload=yes\nload = chan_usrp.so\n")
    p = m.plan(root,{})
    assert p["bridgeNode"] == 1006 and p["iaxPort"] == 4574 and not p["runtimePresent"]
    assert p["asteriskRestartRequired"] and not p["adoptExisting"]
    outputs = m.integration_files(root,p)
    assert "1006 = radio@127.0.0.1:4574/1006,NONE" in outputs[m.RPT].decode()
    assert outputs[m.RPT].decode().startswith(rpt.rstrip())
    assert json.loads(outputs[m.CONFIG])["bridges"][0] == cfg["bridges"][0]
    assert json.loads(outputs[m.CONFIG])["bridges"][1]["mode"] == "beacon"
    assert (root/m.RPT.lstrip("/")).read_text() == rpt
    reject(root,{"bridgeNode":1999})
    reject(root,{"bridgeNode":1001})
    reject(root,{"unsupported":"field"})
    write(root,m.RPT,rpt+"\n[1006](node-main)\n")
    reject(root,{})
    # Before vendor installation these formerly fixed endpoints are only
    # defaults; the official installer chooses free ports at runtime.
    write(root,m.RPT,rpt+"\n[1100]\nrxchannel=USRP/127.0.0.1:34001:32100\n")
    assert not m.plan(root,{})["runtimePresent"]
    write(root,m.RPT,rpt+'\n#tryinclude "custom/*.conf"\n')
    write(root,"/etc/asterisk/custom/extra.conf","[1006](node-main)\n")
    reject(root,{})
    (root/"etc/asterisk/custom/extra.conf").unlink()
    assert m.plan(root,{})["bridgeNode"] == 1006
    write(root,m.RPT,rpt)
    write(root,m.CONFIG,json.dumps(dict(cfg,bridges=cfg["bridges"]+[{"id":"other","mode":"ysf","node":"1100","setupPorts":{"usrp_rx":32001}}])))
    assert not m.plan(root,{})["runtimePresent"]
    write(root,m.CONFIG,json.dumps(cfg))
    write(root,m.IAX,"[general]\nbindport=4569\n")
    try:
        m.integration_files(root,p)
    except m.PlanError:
        pass
    else:
        raise AssertionError("stale plan accepted")
    write(root,m.IAX,"[general]\nbindport=4574\n")
    selected = {"usrp_rx":35111,"usrp_tx":35112}
    selected_rpt = outputs[m.RPT].decode().replace(
        m.block(1006,4574),m.block(1006,4574,selected))
    write(root,m.RPT,selected_rpt)
    reject(root,{})
    write(root,m.RUNTIME,"synthetic binary")
    write(root,m.VENDOR_CONFIG,"private=1006\nusrp-listen=127.0.0.1:35111\nusrp-peer=127.0.0.1:35112\n")
    (root/m.VENDOR_CONFIG.lstrip("/")).chmod(0o600)
    write(root,m.UNIT,"[Service]\n")
    p = m.plan(root,{})
    assert p["adoptExisting"] and p["runtimePresent"] and not p["asteriskRestartRequired"]
    assert p["ports"]==selected and m.integration_files(root,p)[m.RPT] == selected_rpt.encode()
    adopted_outputs=m.integration_files(root,p)
    assert json.loads(adopted_outputs[m.CONFIG])["bridges"][-1]["setupPorts"]==selected
    write(root,m.CONFIG,adopted_outputs[m.CONFIG].decode())
    assert m.plan(root,{})["adoptExisting"]
    adopted_config=json.loads(adopted_outputs[m.CONFIG])
    adopted_config["bridges"].append({"id":"other","mode":"ysf","node":"1100",
                                       "setupPorts":{"usrp_rx":35111}})
    write(root,m.CONFIG,json.dumps(adopted_config))
    reject(root,{})
    write(root,m.CONFIG,adopted_outputs[m.CONFIG].decode())
    write(root,m.VENDOR_CONFIG,"private=1006\nusrp-listen=0.0.0.0:35111\nusrp-peer=127.0.0.1:35112\n")
    reject(root,{})
    write(root,m.VENDOR_CONFIG,"private=1977\n")
    reject(root,{})
    # netoholics-vps#105: a fresh block holds the key across sub-second
    # bridge gaps and carries no ID/courtesy tones toward Beacon.
    fresh = outputs[m.RPT].decode()
    assert m.TUNED_KEYING in fresh and m.STOCK_KEYING not in fresh, "fresh Beacon block is not tuned"
    # The exact stock beacon-link block is adopted and upgraded on apply.
    write(root,m.VENDOR_CONFIG,"private=1006\nusrp-listen=127.0.0.1:34001\nusrp-peer=127.0.0.1:32001\n")
    write(root,m.CONFIG,json.dumps(cfg))
    stock_rpt = fresh.replace(m.TUNED_KEYING, m.STOCK_KEYING, 1)
    assert stock_rpt != fresh
    write(root,m.RPT,stock_rpt)
    p = m.plan(root,{})
    assert p["adoptExisting"] and p["keyingUpgrade"] and p["asteriskRestartRequired"], p
    upgraded = m.integration_files(root,p)[m.RPT].decode()
    assert upgraded == fresh, "stock block was not upgraded to the tuned keying"
    # The same stock upgrade must preserve nondefault vendor-selected endpoints.
    write(root,m.VENDOR_CONFIG,"private=1006\nusrp-listen=127.0.0.1:35111\nusrp-peer=127.0.0.1:35112\n")
    custom_stock = selected_rpt.replace(m.TUNED_KEYING,m.STOCK_KEYING,1)
    write(root,m.RPT,custom_stock)
    p = m.plan(root,{})
    assert p["keyingUpgrade"] and p["asteriskRestartRequired"] and p["ports"] == selected
    assert m.integration_files(root,p)[m.RPT].decode() == selected_rpt
    write(root,m.VENDOR_CONFIG,"private=1006\nusrp-listen=127.0.0.1:34001\nusrp-peer=127.0.0.1:32001\n")
    write(root,m.CONFIG,json.dumps(cfg))
    # An already tuned block is left untouched.
    write(root,m.RPT,fresh)
    p = m.plan(root,{})
    assert p["adoptExisting"] and not p["keyingUpgrade"]
    assert m.integration_files(root,p)[m.RPT].decode() == fresh
    # Any other edit inside the block still needs explicit migration.
    write(root,m.RPT,fresh.replace("hangtime = 600", "hangtime = 900", 1))
    reject(root,{})
print("Beacon fresh/adopt preview, custom IAX, collisions, reserved node, stale plan, preserved config: PASS")

# A startup delay must not bypass ownership checks or require reinstalling.
socket = 'udp UNCONN 0 0 127.0.0.1:34001 0.0.0.0:* users:(("beacon-link",pid=123,fd=24))'
assert m.receiver_owned("123",socket)
assert not m.receiver_owned("456",socket)
assert not m.receiver_owned("123",socket.replace("127.0.0.1","0.0.0.0"))
assert not m.receiver_owned("123",socket+"\n"+socket)
custom = socket.replace("34001","35111")
assert m.receiver_owned("123",custom,35111)
assert not m.receiver_owned("123",custom,34001)
samples=iter([False,False,True])
m.wait_for_vendor_receiver(probe=lambda:next(samples),sleep=lambda _:None,attempts=3)
try:
    m.wait_for_vendor_receiver(probe=lambda:False,sleep=lambda _:None,attempts=3)
except m.PlanError:
    pass
else:
    raise AssertionError("unverified receiver accepted")
print("Beacon receiver startup delay and strict ownership checks: PASS")
