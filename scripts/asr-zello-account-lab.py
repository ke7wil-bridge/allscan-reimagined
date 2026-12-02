#!/usr/bin/env python3
"""Real local account tests, run only in a disposable network-none container."""
import os
from pathlib import Path
import runpy
import subprocess

assert os.geteuid()==0
assert set(os.listdir("/sys/class/net"))=={"lo"}
assert not Path("/var/run/docker.sock").exists()
m=runpy.run_path(str(Path(__file__).with_name("asr-bridge-setup-zello-isolated.py")))
account=m["ACCOUNT"]
uid,gid=m["provision_account"]()
assert m["provision_account"]()==(uid,gid)
assert uid>0 and gid>0

def reject():
    try:
        m["provision_account"]()
    except ValueError:
        return
    raise AssertionError("unsafe account accepted")

subprocess.run(["/usr/sbin/usermod","--shell","/bin/sh",account],check=True)
reject()
subprocess.run(["/usr/sbin/usermod","--shell","/usr/sbin/nologin",account],check=True)
subprocess.run(["/usr/sbin/groupadd","asr376_fixture_extra"],check=True)
subprocess.run(["/usr/sbin/usermod","-aG","asr376_fixture_extra",account],check=True)
reject()
subprocess.run(["/usr/bin/gpasswd","-d",account,"asr376_fixture_extra"],check=True)
assert m["provision_account"]()==(uid,gid)
print("actual locked dedicated account creation, repeat, unsafe shell and supplementary group refusal PASS")
