#!/usr/bin/env python3
"""Exercise the actual browser helper dispatch and JSON output contract."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("zello_browser_helper",HERE/"asr-bridge-setup-helper.py")
helper=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=helper
spec.loader.exec_module(helper)
planner=helper.load_module("fixture_zello_planner",helper.ZELLO_PLAN_PATH)
calls=[]
def preview(root,settings,module):
    calls.append("preview")
    assert root==Path("/") and module is planner
    return {"bridgeNode":1001,"digest":"a"*64,"runtime":{"contract":"external-isolated-v1"}}
def install(settings,fields,digest,module,legacy,*,report):
    calls.append("install")
    assert digest=="a"*64 and module is planner and legacy is compatible
    assert fields=={"password":"fixture-only","privateKey":"fixture-only"}
    report("Zello qualification phase: ready")
    return {"ok":True,"bridgeNode":1001,"provisioningVerified":True,"liveAudioVerified":False}
compatible=SimpleNamespace(runtime_plan=lambda *_:calls.append("legacy-preview") or {"legacy":True})
isolated=SimpleNamespace(preview=preview,install_host=install)
def load(name,path):
    return {helper.ZELLO_PLAN_PATH:planner,helper.ZELLO_INSTALL_PATH:compatible,
            HERE/"asr-bridge-setup-zello-isolated.py":isolated,
            HERE/"asr-native-install-journal.py":native_journal}[path]
payload={"bridgeId":"zello","username":"fixture","channel":"fixture",
         "issuer":"fixture","wsEndpoint":"wss://zello.io/ws"}
with tempfile.TemporaryDirectory() as raw:
    root=Path(raw)
    manifest=root/"manifest.json"
    pending=root/"pending.json"
    retiring=root/"retiring.json"
    native_pending=root/"native-pending"
    native_journal=SimpleNamespace(pending=lambda:native_pending.exists())
    real_setup_lock=helper.setup_lock
    # The test runs unprivileged. Exercise the real lock validation with
    # the fixture owner's UID, never the host lock or host journal.
    def fixture_lock():
        return real_setup_lock(expected_uid=os.getuid())
    def fixture_container_context():
        return bool(os.environ.get("ASR_CONTAINER_PROVISIONING_PROFILE"))
    def invoke(action,body):
        stdout,stderr=io.StringIO(),io.StringIO()
        with patch.object(sys,"argv",["helper",action]),patch.object(helper,"read_request",return_value=dict(body)),contextlib.redirect_stdout(stdout),contextlib.redirect_stderr(stderr):
            rc=helper.main()
        data=json.loads(stdout.getvalue() if rc==0 else stderr.getvalue())
        assert "fixture-only" not in json.dumps(data)
        return rc,data
    with patch.multiple(helper,ZELLO_LOCAL_MANIFEST=manifest,ZELLO_PENDING_INSTALL=pending,
                        ZELLO_PENDING_RETIREMENT=retiring,LOCK_PATH=root/"setup.lock",load_module=load,
                        require_root=lambda:None,append_audit=lambda *_:None,
                        setup_lock=fixture_lock,container_recovery_context=fixture_container_context),patch.dict(os.environ,{"ASR_CONTAINER_PROVISIONING_PROFILE":""}):
        native_pending.touch()
        for action in ("zello-plan","zello-install","zello-retire-plan","zello-retire"):
            rc,data=invoke(action,payload)
            assert rc==1 and "administrator recovery required" in data["error"]
        assert not calls
        native_pending.unlink()
        rc,data=invoke("zello-plan",payload)
        assert rc==0 and data["legacy"]
        manifest.write_text("{}")
        rc,data=invoke("zello-plan",payload)
        assert rc==0 and data.get("activationBlocked") is not True
        assert calls==["legacy-preview","preview"]
        rc,data=invoke("zello-install",payload)
        assert rc==1 and "preview digest" in data["error"] and calls[-1]=="preview"
        request={**payload,"planDigest":"a"*64,"password":"fixture-only","privateKey":"fixture-only"}
        rc,data=invoke("zello-install",request)
        assert rc==0 and data["provisioningVerified"] and data["qualificationPhases"]==["Zello qualification phase: ready"]
        assert not data["liveAudioVerified"] and calls[-1]=="install"
        pending.touch()
        rc,data=invoke("zello-install",request)
        assert rc==1 and "recovery required" in data["error"]
        pending.unlink()
        retiring.touch()
        rc,data=invoke("zello-plan",payload)
        assert rc==1 and "retirement" in data["error"]
        rc,data=invoke("zello-install",request)
        assert rc==1 and "retirement" in data["error"]
        retiring.unlink()
        def failure(*args,**kwargs):
            kwargs["report"]("Zello qualification phase: auth_not_authorized")
            raise RuntimeError("fixture-only")
        isolated.install_host=failure
        rc,data=invoke("zello-install",request)
        assert rc==1 and "auth_not_authorized" in data["error"]
        def retire(module,legacy,*,expected_digest):
            assert module is planner and legacy is compatible
            calls.append("retire" if expected_digest else "retire-preview")
            if expected_digest:
                assert expected_digest=="b"*64
                return {"retired":True,"bridgeId":"zello","bridgeNode":1001}
            return {"bridgeId":"zello","bridgeNode":1001,"service":"fixture",
                    "ownedFiles":["fixture"],"preserve":["other nodes"],"digest":"b"*64,
                    "serviceUid":1234,"privateMetadata":"fixture-only"}
        isolated.retirement_host=retire
        rc,data=invoke("zello-retire-plan",{"bridgeId":"zello"})
        assert rc==0 and data["digest"]=="b"*64 and "serviceUid" not in data
        remove={"bridgeId":"zello","planDigest":"b"*64,"confirmation":"REMOVE ZELLO"}
        for invalid in (dict(remove,confirmation=""),dict(remove,planDigest="bad"),
                        dict(remove,bridgeId="other"),dict(remove,extra="fixture-only")):
            rc,data=invoke("zello-retire",invalid)
            assert rc==1 and calls[-1]=="retire-preview"
        rc,data=invoke("zello-retire",remove)
        assert rc==0 and data["retired"] and calls[-1]=="retire"
        def retire_failure(*args,**kwargs):
            retiring.touch()
            raise RuntimeError("fixture-only")
        isolated.retirement_host=retire_failure
        rc,data=invoke("zello-retire",remove)
        assert rc==1 and "stopped part-way" in data["error"], data; assert "fixture-only" not in data["error"]
        retiring.unlink()
        with patch.dict(os.environ,{"ASR_CONTAINER_PROVISIONING_PROFILE":"fixture"}):
            # Docker profile (#891): no native-only refusal any more.
            rc,data=invoke("zello-plan",payload)
            assert "native ASL3" not in json.dumps(data)
print("Zello browser helper: native dispatch, digest, recovery, clean JSON and redaction PASS")
