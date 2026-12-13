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

CARD_DEFAULTS = {
    "detailTitle": "Connected Clients", "friendlyName": "",
    "gainInDb": 0, "gainOutDb": 0, "clientUrl": "", "clientUsername": "",
    "abinfoPath": "", "dvswitchScript": "", "analogConfig": "",
    "ysfGatewayConfig": "", "mmdvmConfig": "", "ysfGatewayService": "",
    "mmdvmService": "", "analogBridgeService": "", "emulatorService": "",
    "ysfHostsPath": "", "ysfCustomReflectors": [], "commandTransport": "",
}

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
    rendered = json.loads(outputs[m.CONFIG])
    assert rendered["bridges"][0] == cfg["bridges"][0]
    fresh_card = rendered["bridges"][1]
    assert fresh_card["mode"] == "beacon"
    assert {key: fresh_card[key] for key in CARD_DEFAULTS} == CARD_DEFAULTS
    assert (root/m.RPT.lstrip("/")).read_text() == rpt
    reject(root,{"bridgeNode":1999})
    reject(root,{"bridgeNode":1001})
    reject(root,{"unsupported":"field"})
    write(root,m.RPT,rpt+"\n[1006](node-main)\n")
    reject(root,{})
    write(root,m.RPT,rpt+"\n[1100]\nrxchannel=USRP/127.0.0.1:34001:32100\n")
    reject(root,{})
    write(root,m.RPT,rpt+'\n#tryinclude "custom/*.conf"\n')
    write(root,"/etc/asterisk/custom/extra.conf","[1006](node-main)\n")
    reject(root,{})
    (root/"etc/asterisk/custom/extra.conf").unlink()
    assert m.plan(root,{})["bridgeNode"] == 1006
    write(root,m.RPT,rpt)
    write(root,m.CONFIG,json.dumps(dict(cfg,bridges=cfg["bridges"]+[{"id":"other","mode":"ysf","node":"1100","setupPorts":{"usrp_rx":32001}}])))
    reject(root,{})
    write(root,m.CONFIG,json.dumps(cfg))
    write(root,m.IAX,"[general]\nbindport=4569\n")
    try:
        m.integration_files(root,p)
    except m.PlanError:
        pass
    else:
        raise AssertionError("stale plan accepted")
    write(root,m.IAX,"[general]\nbindport=4574\n")
    write(root,m.RPT,outputs[m.RPT].decode())
    reject(root,{})
    write(root,m.RUNTIME,"synthetic binary")
    write(root,m.VENDOR_CONFIG,"private=1006\n")
    write(root,m.UNIT,"[Service]\n")
    p = m.plan(root,{})
    assert p["adoptExisting"] and p["runtimePresent"] and not p["asteriskRestartRequired"]
    adopted = m.integration_files(root,p)
    assert adopted[m.RPT] == outputs[m.RPT]
    assert adopted[m.CONFIG] == outputs[m.CONFIG], "default fresh/adopted cards differ"
    write(root,m.CONFIG,outputs[m.CONFIG].decode())
    p = m.plan(root,{})
    assert p["adoptExisting"]
    assert m.integration_files(root,p)[m.CONFIG] == outputs[m.CONFIG], "repeat adoption changed config"
    customized = json.loads(outputs[m.CONFIG])
    customized["bridges"][1].update({"detailTitle":"My Beacon Room", "friendlyName":"Local Beacon"})
    write(root,m.CONFIG,json.dumps(customized))
    p = m.plan(root,{})
    preserved = json.loads(m.integration_files(root,p)[m.CONFIG])["bridges"][1]
    assert preserved["detailTitle"] == "My Beacon Room" and preserved["friendlyName"] == "Local Beacon"
    # Deliberate detach removes custom card metadata; re-adoption starts from
    # normalized defaults and does not invent recovery of the removed values.
    write(root,m.CONFIG,json.dumps(cfg))
    p = m.plan(root,{})
    readopted = json.loads(m.integration_files(root,p)[m.CONFIG])["bridges"][1]
    assert {key: readopted[key] for key in CARD_DEFAULTS} == CARD_DEFAULTS
    assert readopted["detailTitle"] != "My Beacon Room" and readopted["friendlyName"] != "Local Beacon"
    write(root,m.VENDOR_CONFIG,"private=1977\n")
    reject(root,{})
    # netoholics-vps#105: a fresh block holds the key across sub-second
    # bridge gaps and carries no ID/courtesy tones toward Beacon.
    fresh = outputs[m.RPT].decode()
    assert m.TUNED_KEYING in fresh and m.STOCK_KEYING not in fresh, "fresh Beacon block is not tuned"
    # The exact stock beacon-link block is adopted and upgraded on apply.
    write(root,m.VENDOR_CONFIG,"private=1006\n")
    stock_rpt = fresh.replace(m.TUNED_KEYING, m.STOCK_KEYING, 1)
    assert stock_rpt != fresh
    write(root,m.RPT,stock_rpt)
    p = m.plan(root,{})
    assert p["adoptExisting"] and p["keyingUpgrade"] and p["asteriskRestartRequired"], p
    upgraded = m.integration_files(root,p)[m.RPT].decode()
    assert upgraded == fresh, "stock block was not upgraded to the tuned keying"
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
samples=iter([False,False,True])
m.wait_for_vendor_receiver(probe=lambda:next(samples),sleep=lambda _:None,attempts=3)
try:
    m.wait_for_vendor_receiver(probe=lambda:False,sleep=lambda _:None,attempts=3)
except m.PlanError:
    pass
else:
    raise AssertionError("unverified receiver accepted")
print("Beacon receiver startup delay and strict ownership checks: PASS")

# Adoption may have no listeners while disconnected. A matching configured
# endpoint must not exempt a foreign process at either receiver.
asterisk_socket = socket.replace("34001", "32001").replace("beacon-link", "asterisk").replace("pid=123", "pid=456")
m.verify_existing_receivers("", "", "")
m.verify_existing_receivers(asterisk_socket, "", "456")
m.verify_existing_receivers(socket + "\n" + asterisk_socket, "123", "456")
for rows, beacon_pid, asterisk_pid in (
    (socket, "789", "456"),
    (socket, "", "456"),
    (asterisk_socket, "123", "789"),
    (asterisk_socket, "123", ""),
    (socket.replace("127.0.0.1", "0.0.0.0"), "123", "456"),
    (asterisk_socket.replace("127.0.0.1", "[::]"), "123", "456"),
    (socket.split(" users:")[0], "123", "456"),
    (socket + "\n" + socket, "123", "456"),
    (socket.replace("pid=123,fd=24", "pid=123,fd=24),(\"foreign\",pid=789,fd=25"), "123", "456"),
):
    try:
        m.verify_existing_receivers(rows, beacon_pid, asterisk_pid)
    except m.PlanError:
        pass
    else:
        raise AssertionError("foreign or ambiguous Beacon receiver accepted")
print("Beacon adoption receiver ownership: absent, matching, foreign, wildcard, unattributed and duplicate sockets PASS")
