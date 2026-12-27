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
    assert {key: json.loads(adopted_outputs[m.CONFIG])["bridges"][-1][key] for key in CARD_DEFAULTS} == CARD_DEFAULTS
    expected = json.loads(outputs[m.CONFIG])
    expected["bridges"][-1]["setupPorts"] = selected
    assert json.loads(adopted_outputs[m.CONFIG]) == expected
    assert m.integration_files(root,m.plan(root,{}))[m.CONFIG] == adopted_outputs[m.CONFIG]
    customized = json.loads(adopted_outputs[m.CONFIG])
    customized["bridges"][-1].update({"title":"Custom Beacon", "detailTitle":"My Beacon Room", "friendlyName":"Local Beacon", "gainInDb":3,"gainOutDb":-2,"manualDisconnect":True})
    write(root,m.CONFIG,json.dumps(customized))
    preserved = json.loads(m.integration_files(root,m.plan(root,{}))[m.CONFIG])["bridges"][-1]
    assert preserved == customized["bridges"][-1]
    assert m.plan(root, {})["title"] == "Custom Beacon"
    assert m.plan(root, {"title":"Explicit rename"})["title"] == "Explicit rename"
    assert preserved["setupPorts"] == selected
    write(root,m.CONFIG,json.dumps(cfg))
    readopted = json.loads(m.integration_files(root,m.plan(root,{}))[m.CONFIG])["bridges"][-1]
    assert {key: readopted[key] for key in CARD_DEFAULTS} == CARD_DEFAULTS
    assert readopted["setupPorts"] == selected
    write(root,m.CONFIG,adopted_outputs[m.CONFIG].decode())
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
    # #867: Connect Announcements may spell "telemdynamic = 0" as "no". That
    # one spelling is the same block; nothing else is.
    drifted = fresh.replace("telemdynamic = 0", "telemdynamic = no", 1)
    assert drifted != fresh
    write(root,m.RPT,drifted)
    p = m.plan(root,{})
    assert p["adoptExisting"] and not p["keyingUpgrade"], p
    assert m.integration_files(root,p)[m.RPT].decode() == drifted, "drifted block was rewritten"
    write(root,m.RPT,drifted.replace(m.TUNED_KEYING, m.STOCK_KEYING, 1))
    p = m.plan(root,{})
    assert p["keyingUpgrade"]
    assert m.integration_files(root,p)[m.RPT].decode() == drifted, "stock upgrade did not keep the saved spelling"
    write(root,m.RPT,fresh.replace("telemdynamic = 0", "telemdynamic = 2", 1))
    reject(root,{})
    write(root,m.RPT,drifted.replace("hangtime = 600", "hangtime = 900", 1))
    reject(root,{})
    # Any other edit inside the block still needs explicit migration.
    write(root,m.RPT,fresh.replace("hangtime = 600", "hangtime = 900", 1))
    reject(root,{})
# #867: the live block on 641893 (node 1977) as the announcements feature left it.
LIVE_641893 = """; >>> QSO One Beacon link (added by beacon-link; remove with: beacon-link remove)
[1977](node-main)
rxchannel = USRP/127.0.0.1:34001:32001
duplex = 1
hangtime = 600
althangtime = 600
; #105: hang bridges sub-second gaps so chopped bridge audio is not Beacon chatter;
; duplex=1 would add ID/courtesy tones toward Beacon, so blank them for this node
idtime = 0
idrecording =
linkunkeyct =
unlinkedct =
remotect =
holdofftelem = 1
telemdefault = 0
telemdynamic = no
linktolink = no
nounkeyct = 1
totime = 180000

[nodes](+)
1977 = radio@127.0.0.1:4574/1977,NONE
; <<< QSO One Beacon link"""
live_ports = {"usrp_rx": 34001, "usrp_tx": 32001}
assert m.block(1977, 4574, live_ports, telemdynamic="no") == LIVE_641893, "live 641893 block no longer matches"
assert m.present_block("x\n" + LIVE_641893 + "\n", 1977, 4574, live_ports) == LIVE_641893
assert m.present_block("x", 1977, 4574, live_ports) == m.block(1977, 4574, live_ports)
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

# Actual vendor-selected ports must receive the same collision checks.
custom_ports = {"usrp_rx":35111,"usrp_tx":35112}
custom_rx = socket.replace("34001","35111")
custom_tx = asterisk_socket.replace("32001","35112")
m.verify_existing_receivers(custom_rx+"\n"+custom_tx,"123","456",custom_ports)
for bad in (custom_rx.replace("pid=123","pid=789"), custom_tx.replace("127.0.0.1","0.0.0.0")):
    try:
        m.verify_existing_receivers(bad,"123","456",custom_ports)
    except m.PlanError:
        pass
    else:
        raise AssertionError("unverified vendor-selected receiver accepted")
print("Vendor-selected receiver checks PASS")
