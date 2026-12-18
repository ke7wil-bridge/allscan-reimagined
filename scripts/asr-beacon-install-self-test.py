#!/usr/bin/env python3
"""Offline transaction tests. No real credentials, downloads or service changes."""
import importlib.util
import json
import os
import signal
import sys
import tempfile
import subprocess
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

# Special child mode exercises only the disposable fixture; no service calls.
if len(sys.argv) == 4 and sys.argv[1] == "--legacy-hardkill":
    root = Path(sys.argv[2])
    boundary = sys.argv[3]
    assert root != Path("/") and root.name.startswith("asr-beacon-legacy-")
    assert (root / ".disposable-test").read_text() == "yes"
    original_load = p.load
    def load_with_fault(name, filename):
        module = original_load(name, filename)
        if filename == "asr-native-install-journal.py":
            original_write = module.Journal.write
            def write_and_kill(self, logical, data):
                original_write(self, logical, data)
                if logical == boundary:
                    os.kill(os.getpid(), signal.SIGKILL)
            module.Journal.write = write_and_kill
        return module
    p.load = load_with_fault
    preview = p.plan(root, {})
    assert preview["keyingUpgrade"] and preview["asteriskRestartRequired"]
    m.install(root, {"planDigest":preview["digest"], "allowRestart":True})
    raise AssertionError("Expected child SIGKILL")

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
    update={"operation":"update","planDigest":preview["digest"],"vendorDownloadApproved":True,"linkKey":"QL1-123456-synthetic-test-only"}
    reject(lambda:m.lifecycle(root,dict(update,linkKey=""),runtime_source=fake))
    reject(lambda:m.lifecycle(root,{"operation":"preview","linkKey":update["linkKey"]}))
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
    removed=m.lifecycle(root,remove)
    assert removed["ok"]
    for backup_file in (root/"var/lib/allscan-reimagined/bridge-setup/backups").rglob("*"):
        if backup_file.is_file():
            assert b"synthetic-test-only" not in backup_file.read_bytes(), backup_file.name
            assert b"fixture only" not in backup_file.read_bytes(), backup_file.name
            assert b"updated fixture" not in backup_file.read_bytes(), backup_file.name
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
# A stale Settings page must not touch external runtime or recreate ownership.
    for operation in ("preview", "uninstall", "detach", "update"):
        try:
            m.lifecycle(root, {"operation":operation,"planDigest":preview["digest"]})
        except m.InstallError as exc:
            assert "no longer enrolled" in str(exc)
        else:
            raise AssertionError("stale removal accepted")
    assert (root/p.RUNTIME.lstrip("/")).exists()
    cfg_path=root/p.CONFIG.lstrip("/")
    cfg=json.loads(cfg_path.read_text())
    cfg["bridges"]=[{"id":"beacon","mode":"beacon","node":"1006"}]
    cfg_path.write_text(json.dumps(cfg))
    try:
        m.lifecycle_plan(root)
    except m.InstallError as exc:
        assert "ownership record is missing" in str(exc)
    else:
        raise AssertionError("missing ownership accepted")
# #612: an unsafe ownership record is reported in plain language, never as a file path.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    init(root)
    m.install(root,request(root),runtime_source=fake)
    record=root/m.STATE.lstrip("/")
    os.link(record, record.with_name("beacon-copy.json"))
    for operation in ("preview", "uninstall"):
        try:
            m.lifecycle(root, {"operation":operation,"planDigest":"0"*64,"allowRestart":True})
        except m.InstallError as exc:
            message=str(exc)
            assert "Beacon ownership record" in message and "not updated or removed" in message, message
            assert "beacon.json" not in message and "/var/lib" not in message and "unsafe file" not in message, message
        else:
            raise AssertionError("unsafe Beacon ownership record accepted")
    assert record.exists() and (root/p.RUNTIME.lstrip("/")).exists()
    assert m.plain_beacon_plan_error(p.PlanError("missing or unsafe file: /etc/asterisk/rpt.conf")).startswith("ASR cannot manage Beacon because the AllStar node settings")
print("Beacon lifecycle: update, stale preview, six uninstall rollback points, explicit restart, external detach, stale removal and missing ownership PASS")

# Native adoption fixture: no vendor files or radio configuration are managed.
os.umask(0o022)
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    originals=init(root)
    reject(lambda:m.install(root,request(root),runtime_source=fake,durable=True))
    m.install(root,request(root),runtime_source=fake)
    config=root/p.CONFIG.lstrip("/")
    config.write_bytes(originals[p.CONFIG])
    (root/m.STATE.lstrip("/")).unlink()
    preserved={logical:(root/logical.lstrip("/")).read_bytes()
               for logical in (*m.VENDOR_PATHS,p.RPT,p.MODULES)}
    request_adopt={"planDigest":p.plan(root,{})["digest"]}
    result=m.install(root,request_adopt,durable=True)
    assert result["ok"] and result["adoptExisting"]
    assert all((root/logical.lstrip("/")).read_bytes()==data for logical,data in preserved.items())
    assert not json.loads((root/m.STATE.lstrip("/")).read_text())["vendorRuntimeOwned"]
    journal_base=root/"var/lib/allscan-reimagined/bridge-setup/native-install-journal"
    assert not (journal_base/"pending").exists()
    receipts=list(journal_base.glob("committed-*/manifest.json"))
    assert len(receipts)==1
    assert set(json.loads(receipts[0].read_text())["files"])=={p.CONFIG,m.STATE}
print("Native Beacon adoption: no fresh dispatch, ASR-only committed journal, vendor ownership preserved PASS")

# Exercise the real command construction without invoking curl, sh or a vendor
# executable. The upstream script bytes must be passed unchanged every time.
key = "QL1-123456-synthetic-test-only"
script = b"#!/bin/sh\n# synthetic upstream installer\n"
calls = []
def runner(argv, **kwargs):
    calls.append((argv, kwargs))
    if argv[0] == "/usr/bin/curl":
        return subprocess.CompletedProcess(argv, 0, stdout=script)
    return subprocess.CompletedProcess(argv, 0)
with patch.object(m.os, "geteuid", return_value=0):
    m.vendor_install(key, "123456", runner=runner)
    m.vendor_install(key, "123456", runner=runner)
    assert len(calls) == 4 and calls[0] == calls[2] and calls[1] == calls[3]
    assert calls[0][0][-1] == "https://tiles.qso1.net/beacon-link/install.sh"
    assert key not in str(calls[0])
    assert calls[1][0] == ["/bin/sh", "-s", "--", key, "-panel", "asr"]
    assert calls[1][1]["input"] == script
    assert calls[1][1]["stdout"] == calls[1][1]["stderr"] == subprocess.DEVNULL
    assert set(calls[1][1]["env"]) == {"PATH", "HOME", "LANG", "LC_ALL"}
    reject(lambda: m.vendor_install(key, "654321", runner=runner))
    assert len(calls) == 4
    def download_failure(argv, **kwargs):
        assert argv[0] == "/usr/bin/curl"
        return subprocess.CompletedProcess(argv, 1, stdout=script)
    reject(lambda: m.vendor_install(key, "123456", runner=download_failure))
    def exec_failure(argv, **kwargs):
        if argv[0] == "/usr/bin/curl":
            return subprocess.CompletedProcess(argv, 0, stdout=script)
        raise subprocess.TimeoutExpired(argv, 180, output=key)
    try:
        m.vendor_install(key, "123456", runner=exec_failure)
    except m.InstallError as exc:
        assert key not in str(exc) and exc.__suppress_context__
    else:
        raise AssertionError("installer timeout was not rejected")
with patch.object(m.os, "geteuid", return_value=1000):
    reject(lambda: m.vendor_install(key, "123456", runner=runner))
for version in ("1.1.8", "1.1.10", "1.2.0", "2.0.0"):
    assert m.supported_runtime_version(version)
for version in ("1.1.7", "1.0.99", "1.1.8-rc1", "01.1.8", "1.1", "", None):
    assert not m.supported_runtime_version(version)
reject(m.fetch_runtime)
print("Beacon official installer command, fresh fetch, failure redaction, minimum version, credential-free backup: PASS (mocked vendor)")

# The browser readiness report contains only explicitly allowed facts.
with tempfile.TemporaryDirectory() as tmp:
    from datetime import datetime, timezone
    root = Path(tmp)
    init(root)
    m.install(root, request(root), runtime_source=fake)
    config = root / p.VENDOR_CONFIG.lstrip("/")
    config.write_text(config.read_text() + "panel=asr\n")
    status = root / "run/beacon-link/status.json"
    status.parent.mkdir(parents=True)
    timestamp = 1800000000
    data = {"schema": 1, "heartbeat": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
            "runtime": {"version": "1.1.8", "running": True},
            "bridge": {"target": "123456", "connected": True}, "ignored": key}
    status.write_text(json.dumps(data))
    facts = m.runtime_readiness(root, "123456", now=timestamp)
    assert facts == {"version": "1.1.8", "versionSupported": True, "statusFresh": True,
                     "connected": True, "panelAsr": True, "configPrivate": True}
    assert key not in json.dumps(facts)
    assert not m.runtime_readiness(root, "123456", now=timestamp+6)["connected"]
    assert not m.runtime_readiness(root, "654321", now=timestamp)["connected"]
    data["runtime"]["version"] = "1.1.6"
    status.write_text(json.dumps(data))
    assert not m.runtime_readiness(root, "123456", now=timestamp)["versionSupported"]
    config.chmod(0o644)
    facts = m.runtime_readiness(root, "123456", now=timestamp)
    assert not facts["configPrivate"] and not facts["panelAsr"]
    data["runtime"]["version"] = key
    status.write_text(json.dumps(data))
    assert m.runtime_readiness(root, "123456", now=timestamp)["version"] is None
    assert key not in json.dumps(m.runtime_readiness(root, "123456", now=timestamp))
print("Beacon readiness: minimum version, stale/wrong-node status, attribution, private file, redacted output PASS")

# Simulate the vendor's in-place update on an adopted MasterHub-shaped fixture.
# No subprocess or production service is started.
with tempfile.TemporaryDirectory() as tmp:
    from datetime import datetime, timezone
    root = Path(tmp)
    init(root)
    m.install(root, request(root), runtime_source=fake)
    record = root / m.STATE.lstrip("/")
    ownership = json.loads(record.read_text())
    ownership["vendorRuntimeOwned"] = False
    selected={"usrp_rx":35111,"usrp_tx":35112}
    ownership["ports"]=selected
    record.write_text(json.dumps(ownership))
    config = root / p.VENDOR_CONFIG.lstrip("/")
    config.write_text(config.read_text().replace("127.0.0.1:34001","127.0.0.1:35111")
                      .replace("127.0.0.1:32001","127.0.0.1:35112"))
    rpt=p.path(root,p.RPT)
    rpt.write_text(rpt.read_text().replace(p.block(1006,4574),p.block(1006,4574,selected)))
    asr_config=p.path(root,p.CONFIG)
    cards=json.loads(asr_config.read_text())
    cards["bridges"][0]["setupPorts"]=selected
    asr_config.write_text(json.dumps(cards))
    status = root / "run/beacon-link/status.json"
    status.parent.mkdir(parents=True)
    def ready(version):
        status.write_text(json.dumps({"schema": 1, "heartbeat": datetime.now(timezone.utc).isoformat(),
                                       "runtime": {"version": version, "running": True},
                                       "bridge": {"target": "123456", "connected": True}}))
    ready("1.1.6")
    calls = []
    def update_vendor(received, node):
        assert received == key and node == "123456"
        calls.append(node)
        if "panel=asr" not in config.read_text():
            config.write_text(config.read_text() + "panel=asr\n")
        ready("1.1.8")
    def update_request():
        return {"operation": "update", "planDigest": m.lifecycle_plan(root)["digest"],
                "vendorDownloadApproved": True, "linkKey": key}
    def apply(req, vendor=update_vendor, verifier=lambda plan: True):
        return m.qualified_update_fixture(root, req, installer=vendor, verifier=verifier)
    marker = root / m.UPDATE_PENDING.lstrip("/")
    reject(lambda: apply(dict(update_request(), vendorDownloadApproved=False)))
    reject(lambda: apply(dict(update_request(), planDigest="stale")))
    reject(lambda: apply(dict(update_request(), linkKey="")))
    assert not calls and not marker.exists()
    for _ in range(2):
        result = apply(update_request())
        assert result["ok"] and not result["runtimeOwned"] and result["runtimeReadiness"]["versionSupported"]
        assert key not in json.dumps(result) and not marker.exists()
        assert json.loads(record.read_text()) == ownership
    assert len(calls) == 2 and not m.lifecycle_plan(root)["uninstallAvailable"]
    def drift(received, node):
        update_vendor(received, node)
        config.write_text(config.read_text().replace("usrp-peer=127.0.0.1:35112", "usrp-peer=127.0.0.1:35113"))
    drift_request=update_request()
    reject(lambda: apply(drift_request, vendor=drift))
    assert marker.exists() and key.encode() not in marker.read_bytes()
    assert marker.stat().st_mode & 0o777 == 0o600
    count = len(calls)
    reject(lambda: apply(drift_request))
    assert len(calls) == count
    # Only fixture cleanup: there is intentionally no unqualified live clear action.
    marker.unlink()
    config.write_text(config.read_text().replace("usrp-peer=127.0.0.1:35113", "usrp-peer=127.0.0.1:35112"))
    reject(lambda: apply(update_request(), verifier=lambda plan: False))
    assert marker.exists()
    marker.unlink()
    def interrupted(received, node):
        raise KeyboardInterrupt()
    try:
        apply(update_request(), vendor=interrupted)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("interruption was not propagated")
    assert marker.exists()
    assert key.encode() not in marker.read_bytes()
print("Beacon official update fixture: adopted ownership, repeated update, consent, endpoint drift, verification and interruption gates PASS")

# First vendor stage is explicitly gated and never touches ASR/Asterisk files.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    originals=init(root)
    plan=p.plan(root,{})
    req=request(root)
    def no_links(node):
        assert node=="123456"
    def simulated_vendor(received,node):
        assert received==req["linkKey"] and node=="123456"
        for logical,data in ((p.RUNTIME,b"fixture"),(p.VENDOR_CONFIG,b"private=1006\nusrp-listen=127.0.0.1:35111\nusrp-peer=127.0.0.1:35112\npanel=asr\n"),(p.UNIT,b"fixture")):
            path=p.path(root,logical)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o600)
    reject(lambda:m.qa_vendor_stage(root,plan,req,installer=simulated_vendor,isolation_check=no_links))
    with patch.object(m,"qa_enabled",return_value=True):
        reject(lambda:m.qa_vendor_stage(root,plan,dict(req,vendorDownloadApproved=False),installer=simulated_vendor,isolation_check=no_links))
        def linked(node):
            raise m.InstallError("links present")
        reject(lambda:m.qa_vendor_stage(root,plan,req,installer=simulated_vendor,isolation_check=linked))
        assert not p.path(root,m.FRESH_PENDING).exists()
        # The fixture runs as an unprivileged user; exercise the pending path
        # and require failure rather than accepting a non-root vendor config.
        if __import__("os").geteuid()!=0:
            reject(lambda:m.qa_vendor_stage(root,plan,req,installer=simulated_vendor,isolation_check=no_links))
        else:
            result=m.qa_vendor_stage(root,plan,req,installer=simulated_vendor,isolation_check=no_links)
            assert result["vendorStageOnly"]
        assert p.path(root,m.FRESH_PENDING).exists()
        assert req["linkKey"].encode() not in p.path(root,m.FRESH_PENDING).read_bytes()
        reject(lambda:m.qa_vendor_stage(root,plan,req,installer=simulated_vendor,isolation_check=no_links))
    for logical,data in originals.items():
        assert p.path(root,logical).read_bytes()==data
print("Beacon first-stage QA guard, isolation, consent, nonroot config rejection and pending marker PASS")

# Exercise the durable activation enrollment against a real disposable file
# tree and journal, but entirely mocked vendor and systemd operations.
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)
    originals=init(root)
    for logical,data,mode in (
            (p.RUNTIME,b"fixture executable",0o755),
            (p.VENDOR_CONFIG,b"private=1977\nusrp-listen=127.0.0.1:34001\nusrp-peer=127.0.0.1:32001\npanel=asr\n",0o600),
            (p.UNIT,b"fixture unit",0o644),
            (m.FRESH_PENDING,b'{"schema":1,"operation":"install","state":"vendor-installed"}',0o600)):
        path=p.path(root,logical)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)
    real_plan=p.plan
    real_load=p.load
    journal_module=p.load("beacon_stage_journal_test","asr-native-install-journal.py")
    requested={"bridgeNode":1977,"title":"Beacon"}
    def staged_plan(root,request):
        plan=real_plan(root,request)
        if not plan["adoptExisting"]:
            plan["vendorActivationPending"]=True
            plan["digest"]=p.digest({k:v for k,v in plan.items() if k!="digest"})
        return plan
    def fixture_loader(name,filename):
        return journal_module if filename=="asr-native-install-journal.py" else real_load(name,filename)
    class FixtureServices:
        def state(self,name,**kwargs):
            return ["loaded","active","enabled"]
    before=staged_plan(root,requested)
    block=p.block(1977,before["iaxPort"])
    def vendor_command(*args):
        if args==(p.RUNTIME,"asterisk"):
            return block
        if args==(p.RUNTIME,"asterisk","-apply"):
            rpt=p.path(root,p.RPT,required=True)
            rpt.write_text(rpt.read_text().rstrip()+"\n\n"+block+"\n")
            return ""
        if args in (("systemctl","restart","asterisk.service"),
                    ("systemctl","enable","--now",m.COLLECTOR)):
            return ""
        raise AssertionError("Unexpected fixture command")
    saved_marker=[]
    original_clear=m.clear_activation_marker
    def capture_marker(marker):
        saved_marker.append(json.loads(marker.read_text()))
        original_clear(marker)
    with patch.object(m,"clear_activation_marker",side_effect=capture_marker), \
            patch.object(m,"qa_enabled",return_value=True), patch.object(m,"assert_no_direct_links"), \
            patch.object(m,"runtime_readiness",return_value={k:True for k in ("versionSupported","connected","panelAsr","configPrivate")}), \
            patch.object(m,"verify"), patch.object(m,"run",side_effect=vendor_command), \
            patch.object(m,"is_service",return_value=True), patch.object(p,"plan",side_effect=staged_plan), \
            patch.object(p,"fresh_pending_state",return_value="vendor-installed"), \
            patch.object(p,"load",side_effect=fixture_loader), patch.object(journal_module,"Systemd",return_value=FixtureServices()):
        reject(lambda:m.qa_activate(root,before,{"allowRestart":False},durable=True))
        reject(lambda:m.qa_activate(root,before,{"allowRestart":True,"linkKey":"fixture"},durable=True))
        result=m.qa_activate(root,before,{"allowRestart":True},durable=True)
    assert result["ok"] and result["provisioningVerified"] and result["bridgeNode"]==1977
    receipt=Path(result["backup"])
    assert receipt.name.startswith("committed-")
    assert set(json.loads((receipt/"manifest.json").read_text())["files"])=={p.CONFIG,m.STATE}
    assert not p.path(root,m.FRESH_PENDING).exists()
    assert json.loads(p.path(root,m.STATE).read_text())["vendorRuntimeOwned"]
    assert json.loads(p.path(root,p.CONFIG).read_text())["bridges"][0]["node"]=="1977"
    record=saved_marker[0]
    assert record["state"]=="transport-verified"
    assert set(record["radioState"])=={p.RPT,p.IAX,p.MODULES}
    before_vendor={logical:p.path(root,logical).read_bytes() for logical in (*m.VENDOR_PATHS,p.RPT,p.MODULES)}
    marker=p.path(root,m.FRESH_PENDING)
    marker.write_text(json.dumps(record));marker.chmod(0o600)
    # A retained verified receipt must reconcile without any vendor or radio command.
    link_table=("NODE PEER RECONNECTS DIRECTION CONNECT TIME CONNECT STATE\n"
                "---- ---- ---------- --------- ------------ -------------\n"
                "1977 127.0.0.1 0 OUT 00:01:00:123 ESTABLISHED\n")
    def recovery_command(*args):
        if args==("/usr/sbin/asterisk","-rx","rpt lstats 123456"):
            return link_table
        if args==("systemctl","enable","--now",m.COLLECTOR):
            return ""
        raise AssertionError("Recovery attempted a vendor or radio mutation")
    with patch.object(p,"fresh_pending_record",return_value=record), patch.object(m,"qa_enabled",return_value=True), \
            patch.object(m,"runtime_readiness",return_value={k:True for k in ("versionSupported","connected","panelAsr","configPrivate")}), \
            patch.object(m,"verify"), patch.object(m,"run",side_effect=recovery_command), \
            patch.object(m,"is_service",return_value=True), patch.object(p,"load",side_effect=fixture_loader), \
            patch.object(journal_module,"Systemd",return_value=FixtureServices()):
        assert m.reconcile_native_enrollment(root)["recovery"]=="verified-forward-completion"
        assert not marker.exists()
        # Model an exact pre-enrollment fixture after verified ASR rollback.
        p.path(root,p.CONFIG).write_bytes(originals[p.CONFIG])
        p.path(root,m.STATE).unlink()
        marker.write_text(json.dumps(record));marker.chmod(0o600)
        p.path(root,p.RPT).write_bytes(before_vendor[p.RPT]+b"\n; foreign change\n")
        reject(lambda:m.reconcile_native_enrollment(root))
        assert marker.exists() and not p.path(root,m.STATE).exists()
        p.path(root,p.RPT).write_bytes(before_vendor[p.RPT])
        recovered=m.reconcile_native_enrollment(root)
        assert recovered["recovery"]=="verified-forward-completion" and recovered["backup"]
        assert not marker.exists()
    assert all(p.path(root,logical).read_bytes()==data for logical,data in before_vendor.items())
    assert not journal_module.pending(root)
print("Beacon staged activation: separate consent, ASR-only receipt, verified forward reconciliation, drift refusal PASS (fixture)")

# Real ASL3 link-table shape observed on 641893, with synthetic identifiers.
link_plan = {"mainNode":"123456","bridgeNode":1977}
head = "NODE PEER RECONNECTS DIRECTION CONNECT TIME CONNECT STATE\n---- ---- ---------- --------- ------------ -------------\n"
own = "1977 127.0.0.1 0 OUT 00:01:00:123 ESTABLISHED\n"
m.validate_update_links(link_plan, head + own)
for links in (head, head+own+"12345 192.0.2.1 0 IN 00:00:03:123 ESTABLISHED\n",
              head+own.replace("ESTABLISHED","CONNECTING"), head+own.replace("127.0.0.1","192.0.2.2"), "unrecognized"):
    reject(lambda: m.validate_update_links(link_plan, links))
idle = {"bridge":{"held":False,"paused":False},"transmission":{"active":False}}
m.validate_update_idle(idle, {"connected":True})
for bad in ({"bridge":{"held":True,"paused":False},"transmission":{"active":False}},
            {"bridge":{"held":False,"paused":True},"transmission":{"active":False}},
            {"bridge":{"held":False,"paused":False},"transmission":{"active":True}},
            {"bridge":{"held":False,"paused":False},"transmission":{}}):
    reject(lambda:m.validate_update_idle(bad,{"connected":True}))
reject(lambda:m.validate_update_idle(idle,{"connected":False}))
print("Beacon QA update: direct link isolation and idle-state gates PASS")

# Vendor removal must never restore stale Asterisk routing or module backups.
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    init(root)
    m.install(root,request(root),runtime_source=fake)
    plan = m.lifecycle_plan(root)
    rpt = p.path(root,p.RPT)
    backup = p.path(root,p.RPT+".before-beacon")
    prior = rpt.read_text().replace(p.block(plan["bridgeNode"],plan["iaxPort"]),"",1).rstrip()
    reject(lambda:m.removal_preflight(root,plan))
    backup.write_text(prior+"\n")
    assert m.removal_preflight(root,plan)[p.RPT] == prior.encode()
    backup.write_text(prior+"\n; stale backup\n")
    reject(lambda:m.removal_preflight(root,plan))
    backup.write_text(prior+"\n")
    modules = p.path(root,p.MODULES+".before-beacon")
    modules.write_text("stale")
    reject(lambda:m.removal_preflight(root,plan))
    modules.write_bytes(p.path(root,p.MODULES).read_bytes())
    assert m.removal_preflight(root,plan)[p.RPT] == prior.encode()
print("Beacon vendor removal: exact routing backup and module safety gates PASS")

# Service active does not imply the main app_rpt node has finished loading.
plan = {"mainNode":"123456","bridgeNode":1977}
with patch.object(m,"run",side_effect=["", "Node\n----\n123456\n1977\n", "Node\n----\n123456\n", "Node\n----\n123456\n"]), patch.object(m,"is_service",return_value=True), patch.object(m,"assert_no_direct_links",side_effect=[m.InstallError("initializing"),None]):
    m.verify_removed_transport(plan,attempts=4,sleep=lambda _:None)
with patch.object(m,"run",return_value="Node\n----\n"), patch.object(m,"is_service",return_value=True):
    reject(lambda:m.verify_removed_transport(plan,attempts=2,sleep=lambda _:None))
print("Beacon removal: delayed Asterisk readiness and missing main node gates PASS")

# Removing an intentionally disconnected Beacon must not require rejoining the room.
held = {"runtime":{"running":True},"bridge":{"target":"123456","connected":False,"held":True,"paused":False},"transmission":{"active":False}}
m.validate_remove_idle(plan,held,{"statusFresh":True,"connected":False})
reject(lambda:m.validate_update_idle(held,{"connected":False}))
reject(lambda:m.validate_remove_idle(plan,held,{"statusFresh":False,"connected":False}))
reject(lambda:m.validate_remove_idle(plan,dict(held,transmission={"active":True}),{"statusFresh":True,"connected":False}))
reject(lambda:m.validate_remove_idle(plan,dict(held,bridge=dict(held["bridge"],held=False)),{"statusFresh":True,"connected":False}))
print("Beacon removal: intentional disconnect allowed, active/stale/unverified state refused PASS")

# Actual process death at each changed output of the ordinary stock-keying path.
# These files are disposable; the vendor and all real host services are untouched.
os.umask(0o022)
journal = p.load("beacon_legacy_interruption_journal", "asr-native-install-journal.py")
for boundary in (p.CONFIG, p.RPT, m.STATE):
    with tempfile.TemporaryDirectory(prefix="asr-beacon-legacy-") as tmp:
        root=Path(tmp)
        (root/".disposable-test").write_text("yes")
        originals=init(root)
        m.install(root,request(root),runtime_source=fake)
        config=root/p.CONFIG.lstrip("/")
        config.write_bytes(originals[p.CONFIG])
        (root/m.STATE.lstrip("/")).unlink()
        rpt=root/p.RPT.lstrip("/")
        rpt.write_text(rpt.read_text().replace(p.TUNED_KEYING,p.STOCK_KEYING,1))
        logicals=(p.CONFIG,p.RPT,p.IAX,p.MODULES,m.STATE,*m.VENDOR_PATHS)
        before={k:journal.current(root/k.lstrip("/")) for k in logicals}
        assert p.plan(root,{})["keyingUpgrade"]
        child=subprocess.run([sys.executable,"-B",__file__,"--legacy-hardkill",str(root),boundary],timeout=20)
        assert child.returncode==-signal.SIGKILL, child.returncode
        assert journal.pending(root)
        tx=journal.Journal.open(root)
        assert set(tx.record["files"])=={p.CONFIG,p.RPT,p.MODULES,m.STATE}
        assert all(journal.current(root/k.lstrip("/"))==before[k] for k in m.VENDOR_PATHS)
        tx.recover()
        assert not journal.pending(root)
        assert {k:journal.current(root/k.lstrip("/")) for k in logicals}==before
        print("Legacy Beacon stock-keying hard interruption: exact rollback after",boundary,"PASS")
