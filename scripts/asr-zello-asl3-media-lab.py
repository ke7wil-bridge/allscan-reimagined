#!/usr/bin/env python3
"""Offline ASL3 audio fixture using two actual chan_usrp private doorways.

Only on the named disposable QA guest, never a production node. Restore
the original Asterisk configuration and restart on completion.
"""
import math
import os
from pathlib import Path
import runpy
import socket
import subprocess
import time
from types import SimpleNamespace

assert os.geteuid()==0
assert socket.gethostname()=="asr376-qualification"
assert not subprocess.check_output(["ip","route","show","default"],text=True).strip()
base=Path("/usr/local/libexec/allscan-reimagined")
legacy=SimpleNamespace(**runpy.run_path(str(base/"asr-bridge-setup-zello-install.py")))
m17=runpy.run_path(str(base/"asr-bridge-setup-m17.py"))
u=runpy.run_path(str(base/"zello-isolated/asr-zello-usrp-adapter.py"))
rpt=Path("/etc/asterisk/rpt.conf")
modules=Path("/etc/asterisk/modules.conf")
paths=(rpt,modules)
original={p:(p.read_bytes(),p.stat().st_mode&0o7777,p.stat().st_uid,p.stat().st_gid) for p in paths}
def ast(cmd):
    return subprocess.check_output(["/usr/sbin/asterisk","-rx",cmd],text=True)
def restart():
    subprocess.run(["systemctl","restart","asterisk"],check=True,timeout=60)
    time.sleep(3)
def write(path,data):
    old=original[path]
    legacy.atomic(path,data,old[1])
    os.chown(path,old[2],old[3])
def node_ready(n):
    for _ in range(30):
        if f"NODE {n} STATISTICS" in ast(f"rpt stats {n}"):
            return
        time.sleep(.25)
    raise AssertionError("private node did not register")
plan=legacy.planner.plan(Path("/"),legacy.planner.ZelloSettings(
    bridge_id="zello",username="fixture",channel="fixture",issuer="fixture"),require_compose=False)
n=plan["bridgeNode"]
assert n==1001
rx,tx=plan["ports"]["usrp_rx"],plan["ports"]["usrp_tx"]
other=1002
assert "1002" not in ast("rpt localnodes").split()
rx2,tx2=rx+2,tx+2
a=u["connected_socket"](("127.0.0.1",rx),("127.0.0.1",tx))
b=u["connected_socket"](("127.0.0.1",rx2),("127.0.0.1",tx2))
rendered=legacy.planner.integration_files(Path("/"),plan)
rpt_text=rendered[str(rpt)][0].decode()
rpt_text=m17["insert_nodes_mapping"](rpt_text,other)
rpt_text=m17["upsert_node_section"](rpt_text,"asr376-audio-fixture",other,rx2,tx2)
def drain(s):
    for _ in range(1024):
        try:s.recv(2048)
        except (BlockingIOError,ConnectionRefusedError):break
def transfer(src,dst,freq):
    drain(src);drain(dst)
    packets=[]
    def collect():
        for _ in range(64):
            try: packets.append(dst.recv(2048))
            except (BlockingIOError,ConnectionRefusedError): break
    for i in range(100):
        pcm=u["PCM"].pack(*[round(6000*math.sin(2*math.pi*freq*(i*160+j)/8000)) for j in range(160)])
        src.send(u["make_voice"](i,pcm))
        time.sleep(.02)
        collect()
    src.send(u["make_voice"](100))
    for _ in range(60):
        time.sleep(.02);collect()
    voiced=[];eot=0;unexpected={}
    for packet in packets:
        try:
            keyed,pcm=u["parse_voice"](packet)
        except ValueError:
            unexpected[len(packet)]=unexpected.get(len(packet),0)+1
            continue
        if keyed: voiced.extend(u["PCM"].unpack(pcm))
        else:eot+=1
    print("media",freq,"Hz",len(packets),"packets",len(voiced),"samples",eot,"EOT",unexpected,flush=True)
    assert len(voiced)>=1600
    # Energy at the injected frequency must exceed a distant control bin.
    def energy(f):
        return abs(sum(v*complex(math.cos(2*math.pi*f*i/8000),math.sin(2*math.pi*f*i/8000)) for i,v in enumerate(voiced)))
    assert energy(freq)>5*energy(freq+150) and max(map(abs,voiced))>500
    assert eot>0
try:
    write(rpt,rpt_text.encode())
    write(modules,rendered[str(modules)][0])
    restart()
    node_ready(n);node_ready(other)
    print(ast(f"rpt cmd {n} ilink 3 {other}"),flush=True)
    time.sleep(2)
    print(ast(f"rpt nodes {n}"),flush=True)
    transfer(a,b,400)
    transfer(b,a,650)
    print("Actual ASL3 chan_usrp bidirectional PCM and EOT: PASS",flush=True)
finally:
    a.close();b.close()
    for p,old in original.items():
        write(p,old[0])
    restart()
    for p,old in original.items():
        assert (p.read_bytes(),p.stat().st_mode&0o7777,p.stat().st_uid,p.stat().st_gid)==old
    node_ready(1999)
    print("Original ASL3 config and node restored: PASS",flush=True)
