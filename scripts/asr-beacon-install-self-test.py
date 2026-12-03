#!/usr/bin/env python3
"""Offline transaction tests. No real credentials, downloads or service changes."""
import importlib.util
import json
import os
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

with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    init(root)
    m.install(root,request(root),runtime_source=fake)
    preview=m.lifecycle(root,{"operation":"preview"})
    assert preview["runtimeOwned"] and preview["updateAvailable"]
    update={"operation":"update","planDigest":preview["digest"],"vendorDownloadApproved":True}
    newer=lambda:b"\x7fELF updated fixture"
    reject(lambda:m.lifecycle(root,dict(update,vendorDownloadApproved=False),runtime_source=newer))
    reject(lambda:m.lifecycle(root,update,runtime_source=newer,fail_after=1))
    assert (root/p.RUNTIME.lstrip("/")).read_bytes()==fake()
    assert m.lifecycle(root,update,runtime_source=newer)["ok"]
    assert (root/p.RUNTIME.lstrip("/")).read_bytes()==newer()
    reject(lambda:m.lifecycle(root,update,runtime_source=newer))
    preview=m.lifecycle_plan(root)
    remove={"operation":"uninstall","planDigest":preview["digest"],"allowRestart":True}
    reject(lambda:m.lifecycle(root,dict(remove,allowRestart=False)))
    for n in range(1,7):
        reject(lambda:m.lifecycle(root,remove,fail_after=n))
        assert m.lifecycle_plan(root)["digest"]==preview["digest"]
    assert m.lifecycle(root,remove)["ok"]
    assert not (root/p.RUNTIME.lstrip("/")).exists()
    assert not (root/p.VENDOR_CONFIG.lstrip("/")).exists()
    assert not (root/m.STATE.lstrip("/")).exists()
    assert "1006" not in (root/p.RPT.lstrip("/")).read_text()
    assert json.loads((root/p.CONFIG.lstrip("/")).read_text())["bridges"]==[]
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    init(root)
    m.install(root,request(root),runtime_source=fake)
    record=root/m.STATE.lstrip("/")
    data=json.loads(record.read_text());data["vendorRuntimeOwned"]=False
    record.write_text(json.dumps(data))
    preview=m.lifecycle_plan(root)
    assert preview["detachAvailable"] and not preview["uninstallAvailable"]
    reject(lambda:m.lifecycle(root,{"operation":"uninstall","planDigest":preview["digest"],"allowRestart":True}))
    assert m.lifecycle(root,{"operation":"detach","planDigest":preview["digest"]})["ok"]
    assert (root/p.RUNTIME.lstrip("/")).exists()
    assert "1006" in (root/p.RPT.lstrip("/")).read_text()
print("Beacon lifecycle: update, stale preview, six uninstall rollback points, explicit restart, external detach PASS")

# Hard interruption is simulated by a BaseException from the write boundary,
# so the normal Exception rollback is not reached. No host service is touched.
# Native installation uses a root-owned, non-group-writable state tree.
os.umask(0o022)
journal_module = p.load("beacon_test_native_journal", "asr-native-install-journal.py")
class SimulatedInterruption(BaseException):
    pass
for boundary in range(1,8):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        originals = init(root)
        req = request(root)
        expected_modes = {logical:(root/logical.lstrip("/")).stat().st_mode & 0o777 for logical in originals}
        original_loader = p.load
        original_write = journal_module.Journal.write
        count = [0]
        def write_and_interrupt(self, logical, data):
            original_write(self,logical,data)
            count[0] += 1
            if count[0] == boundary:
                raise SimulatedInterruption()
        def loader(name, filename):
            return journal_module if filename == "asr-native-install-journal.py" else original_loader(name,filename)
        with patch.object(p,"load",side_effect=loader), patch.object(journal_module.Journal,"write",write_and_interrupt):
            try:
                m.install(root,req,runtime_source=fake,durable=True)
            except SimulatedInterruption:
                pass
            else:
                raise AssertionError("No simulated interruption")
        assert journal_module.pending(root)
        persisted = journal_module.Journal.open(root)
        assert persisted.record["kind"]=="beacon"
        persisted.recover()
        assert not journal_module.pending(root)
        for logical,value in originals.items():
            path=root/logical.lstrip("/")
            assert path.read_bytes()==value and path.stat().st_mode & 0o777 == expected_modes[logical]
        for logical in (p.RUNTIME,p.VENDOR_CONFIG,p.UNIT,m.STATE):
            assert not (root/logical.lstrip("/")).exists(), logical
        assert m.install(root,request(root),runtime_source=fake,durable=True)["ok"]
        assert not journal_module.pending(root)
print("Beacon durable installation: seven simulated interruption boundaries, exact rollback, clean retry PASS")
