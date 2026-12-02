#!/usr/bin/env python3
"""Offline tests for the room-scoped command boundary."""
import importlib.util
from pathlib import Path
from datetime import datetime, timezone
spec=importlib.util.spec_from_file_location("beacon_ctl",Path(__file__).with_name("asr-beacon-control.py"))
m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
now=2000000000
config={"node":"123456","callsign":"N0LOCAL","bridges":[{"id":"beacon","mode":"beacon","node":"1006"}]}
status={"schema":1,"heartbeat":datetime.fromtimestamp(now,timezone.utc).isoformat(),"runtime":{"name":"beacon-link","running":True},"bridge":{"kind":"allstar","target":"123456","connected":True,"held":False},"participants":{"authoritative":True,"list":[{"callsign":"N0QA","type":"user"}]},"audio":{"out":{"gain_db":-3},"in":{"gain_db":0}}}
calls=[]
def invoke(args):
    calls.append(args)
    return {"ok":True,"bans":["N0QA",{"callsign":"N0OTHER","secret":"private"}]}
def run(verb,**fields):
    return m.control({"bridgeId":"beacon","verb":verb,**fields},config=config,status_reader=lambda:status,caller=invoke,clock=lambda:now,sleeper=lambda _:None)
def reject(verb,**fields):
    try: run(verb,**fields)
    except m.ControlError: return
    raise AssertionError("unsafe control accepted")
assert run("connect")["ok"]
status["bridge"].update(connected=False,held=True)
assert run("disconnect")["ok"]
status["bridge"].update(connected=True,held=False)
assert run("gain",direction="in",gainDb=-3)["ok"] and calls[-1]==["gain","out","-3"]
assert run("kick",callsign="N0QA")["ok"]
assert run("ban",callsign="N0QA")["ok"]
assert run("unban",callsign="N0QA")["ok"]
assert run("bans")["bans"]==["N0OTHER","N0QA"]
# Verified v1.1.2 wire shape on the authorized MasterHub (empty list).
def ban_reply(payload):
    return m.control({"bridgeId":"beacon","verb":"bans"},config=config,status_reader=lambda:status,caller=lambda _:payload,clock=lambda:now)
assert ban_reply({"ok":True,"banned":[]})["bans"]==[]
assert ban_reply({"ok":True,"banned":["N0QA",{"callsign":"N0OTHER","secret":"private"},"N0QA","invalid value"]})["bans"]==["N0OTHER","N0QA"]
try:
    ban_reply({"ok":True,"banned":None})
except m.ControlError:
    pass
else:
    raise AssertionError("malformed ban list accepted")

reject("kick",callsign="N0LOCAL")
reject("kick",callsign="N0UNKNOWN")
reject("ban",callsign="N0QA;id")
reject("gain",direction="out",gainDb=99)
reject("gain",direction="out",gainDb=-1.1)
reject("restart")
reject("disconnect") # vendor acknowledgment alone is insufficient
reject("gain",direction="in",gainDb=-2) # must match status
status["bridge"]["target"]="999999"
reject("connect")
print("Beacon control: room scope, identity, gain direction, stale/foreign status and command validation PASS")
