#!/usr/bin/env python3
"""Run only in a disposable network-none namespace with NET_ADMIN."""
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import threading

m = runpy.run_path(str(Path(__file__).with_name("asr-zello-egress.py")))
assert set(os.listdir("/sys/class/net")) == {"lo"}
assert not Path("/var/run/docker.sock").exists()
UID = 12345
RX, TX = 34001, 32001
# Public-looking fixture addresses are assigned only inside this isolated
# namespace; none of these packets can reach a real Internet endpoint.
for ip in ("1.1.1.1", "8.8.8.8"):
    subprocess.run(["/usr/sbin/ip", "addr", "add", ip+"/32", "dev", "lo"], check=True)
servers = []
def listener(ip, port, family=socket.AF_INET):
    s = socket.socket(family, socket.SOCK_STREAM)
    s.bind((ip, port))
    s.listen()
    servers.append(s)
    def serve():
        while True:
            try:
                conn, _ = s.accept()
                with conn:
                    conn.sendall(b"OK")
            except OSError:
                return
    threading.Thread(target=serve, daemon=True).start()
for ip, port in (("1.1.1.1",443), ("1.1.1.1",444), ("8.8.8.8",443), ("127.0.0.1",443)):
    listener(ip,port)
listener("::1",443,socket.AF_INET6)
udp = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
udp.bind(("127.0.0.1",TX))
udp.settimeout(1)
def probe(ip, port, allow, uid=UID):
    code = """import socket,sys
try:
    with socket.create_connection((sys.argv[1],int(sys.argv[2])), timeout=.5) as s:
        assert s.recv(2)==b'OK'
except OSError:
    sys.exit(2)
"""
    result = subprocess.run([sys.executable,"-c",code,ip,str(port)], user=uid, group=uid,extra_groups=[])
    assert result.returncode == (0 if allow else 2), (ip,port,allow,result.returncode)
def send(src, dst, allow):
    code = """import socket,sys
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.bind(('127.0.0.1',int(sys.argv[1])))
try:
    s.sendto(b'PCM',('127.0.0.1',int(sys.argv[2])))
except OSError:
    pass
"""
    subprocess.run([sys.executable,"-c",code,str(src),str(dst)],user=UID,group=UID,extra_groups=[],check=True)
    if dst==TX:
        try:
            packet,_=udp.recvfrom(16)
        except socket.timeout:
            assert not allow
        else:
            assert allow and packet==b"PCM"

m["install"](UID,RX,TX,[],closed=True)
probe("1.1.1.1",443,False)
m["install"](UID,RX,TX,["1.1.1.1"])
probe("1.1.1.1",443,True)
probe("1.1.1.1",444,False)
probe("8.8.8.8",443,False)
probe("127.0.0.1",443,False)
probe("::1",443,False)
probe("8.8.8.8",443,True,uid=0)
send(RX,TX,True)
send(RX+1,TX,False)
dns = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
dns.bind(("127.0.0.1",53))
dns.settimeout(.3)
send(RX,53,False)
try:
    dns.recvfrom(16)
except socket.timeout:
    pass
else:
    raise AssertionError("arbitrary DNS allowed")
m["install"](UID,RX,TX,["8.8.8.8"])
probe("1.1.1.1",443,False)
probe("8.8.8.8",443,True)
m["nft"]("add","table","inet","asr376_unrelated_fixture")
try:
    m["remove_owned"](UID+1)
except RuntimeError:
    pass
else:
    raise AssertionError("wrong UID permitted firewall removal")
assert m["installed"]()
m["remove_owned"](UID)
assert not m["installed"]()
assert "asr376_unrelated_fixture" in m["nft"]("list","tables")
m["nft"]("add","table","inet",m["TABLE"])
try:
    m["install"](UID,RX,TX,["1.1.1.1"])
except RuntimeError:
    pass
else:
    raise AssertionError("unowned table overwritten")
assert m["TABLE"] in m["nft"]("list","tables")
print("nft egress: closed startup, TLS IP/port, exact USRP, DNS/IPv6 denial, other UID unaffected, replacement, scoped rollback and unowned-table refusal PASS")
