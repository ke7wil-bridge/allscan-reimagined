#!/usr/bin/env python3
"""Offline transaction tests. No real credentials, downloads or service changes."""
import importlib.util
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("beacon_install", Path(__file__).with_name("asr-bridge-setup-beacon-install.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
p = m.planner

def init(root):
    originals = {
        p.CONFIG: json.dumps({"node":"123456","bridges":[]}).encode(),
        p.RPT: b"[node-main](!)\nduplex=2\n[123456](node-main)\n[nodes]\n123456=radio@127.0.0.1/123456,NONE\n",
        p.IAX: b"[general]\nbindport=4574\n",
        p.MODULES: b"[modules]\nautoload=yes\n",
    }
    for logical, value in originals.items():
        f = root / logical.lstrip("/")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(value)
    return originals

def reject(fn):
    try:
        fn()
    except m.InstallError:
        return
    raise AssertionError("expected rejection")

def request(root):
    return dict(planDigest=p.plan(root,{})["digest"], allowRestart=True,
                vendorDownloadApproved=True, linkKey="QL1-123456-synthetic-test-only")

def fake():
    return b"\x7fELF fixture only"

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    originals=init(root)
    req=request(root)
    reject(lambda:m.install(root,dict(req,allowRestart=False),runtime_source=fake))
    reject(lambda:m.install(root,dict(req,vendorDownloadApproved=False),runtime_source=fake))
    reject(lambda:m.install(root,dict(req,planDigest="stale"),runtime_source=fake))
    reject(lambda:m.install(root,dict(req,linkKey="invalid"),runtime_source=fake))
    for n in range(1,8):
        reject(lambda:m.install(root,req,runtime_source=fake,fail_after=n))
        for logical,value in originals.items():
            assert (root/logical.lstrip("/")).read_bytes()==value, logical
        for logical in (p.RUNTIME,p.VENDOR_CONFIG,p.UNIT,m.STATE):
            assert not (root/logical.lstrip("/")).exists(), logical
    result=m.install(root,req,runtime_source=fake)
    assert result["ok"] and not result["provisioningVerified"] and not result["adoptExisting"]
    assert "synthetic-test-only" not in json.dumps(result)
    assert (root/p.VENDOR_CONFIG.lstrip("/")).stat().st_mode & 0o777 == 0o600
    assert (root/p.RUNTIME.lstrip("/")).stat().st_mode & 0o777 == 0o755
    assert "1006 = radio@127.0.0.1:4574/1006,NONE" in (root/p.RPT.lstrip("/")).read_text()
    assert "private=1006" in (root/p.VENDOR_CONFIG.lstrip("/")).read_text()
    assert (Path(result["backup"])/"manifest.json").is_file()
    preview=p.plan(root,{})
    assert preview["adoptExisting"] and not preview["asteriskRestartRequired"]
    prior=(root/p.VENDOR_CONFIG.lstrip("/")).read_bytes()
    again=m.install(root,{"planDigest":preview["digest"]},runtime_source=lambda: (_ for _ in ()).throw(AssertionError("unwanted download")))
    assert again["adoptExisting"] and (root/p.VENDOR_CONFIG.lstrip("/")).read_bytes()==prior
    assert again["changedFiles"]==0
print("Beacon transaction: restart/download consent, stale plan, all seven rollback points, secure config, idempotent adoption PASS")
