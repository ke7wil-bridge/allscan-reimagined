#!/usr/bin/env python3
"""Offline fixtures only; no network, secrets, system services or VMs."""
import importlib.util
import os
import tempfile
from pathlib import Path

path = Path(__file__).with_name("asr-radioid-refresh.py")
spec = importlib.util.spec_from_file_location("refresh", path)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)

def reject(fn):
    try:
        fn()
    except (ValueError, OSError, UnicodeError):
        return
    raise AssertionError("invalid input accepted")

fixture = b"RADIO_ID,CALLSIGN,FIRST_NAME,LAST_NAME\r\n12345,K1ABC,Test,\r\n12346,N2ABC,Other,\r\n"
dmr, count = r.normalize(fixture, "dmr", 2)
assert dmr == b"12345 K1ABC\n12346 N2ABC\n" and count == 2
nxdn, count = r.normalize(fixture, "nxdn", 2)
assert nxdn == b"RADIO_ID,CALLSIGN\n12345,K1ABC\n12346,N2ABC\n"
reject(lambda: r.normalize(b"<html>error</html>", "dmr", 1))
reject(lambda: r.normalize(fixture, "dmr", 3))
reject(lambda: r.normalize(b"RADIO_ID,CALLSIGN\n999999,N2ABC\n", "nxdn", 1))
reject(lambda: r.normalize(b"RADIO_ID,CALLSIGN\n12345,K1ABC\n12345,N2ABC\n", "dmr", 1))
reject(lambda: r.normalize(b"RADIO_ID,CALLSIGN\n12345\n", "dmr", 1))
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "DMRIds.dat"
    assert r.publish(p, dmr, 2, owner=os.getuid())
    inode = p.stat().st_ino
    assert not r.publish(p, dmr, 2, owner=os.getuid())
    assert p.stat().st_ino == inode
    assert r.publish(p, b"12345 N3ABC\n12346 N2ABC\n", 2, owner=os.getuid())
    assert p.stat().st_ino != inode
    saved = p.read_bytes()
    reject(lambda: r.publish(p, b"", 0, owner=os.getuid()))
    assert p.read_bytes() == saved
    p.unlink()
    p.symlink_to(Path(td) / "unrelated")
    reject(lambda: r.publish(p, dmr, 2, owner=os.getuid()))
assert r.NoRedirect().redirect_request(None, None, None, None, None, None) is None
print("RadioID refresh offline tests PASS")
