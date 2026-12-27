#!/usr/bin/env python3
"""Isolated success, failure, rollback, persistence, and authorization tests."""
from __future__ import annotations

import importlib.util
import json
import io
import os
import tarfile
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    if hasattr(module, "bridge_runtime_root"):
        # Never read or refresh this machine's real bridges from a self-test.
        module.bridge_runtime_root = lambda: Path("/nonexistent/asr-self-test-bridges")
    return module


def completed(code: int = 0, stdout: str = ""):
    return subprocess.CompletedProcess([], code, stdout, "")


def release(version: str = "1.0.0-beta.8.7"):
    return {"version": version, "url": "https://example.invalid/release", "sha256": "0" * 64}


def exercise_job(up, root: Path, *, health: bool, restored: bool | None,
                 backup_failure: bool = False, private: bool = False) -> dict:
    job = "20261124-120000-aabbccdd" if health else "20261124-120001-aabbccdd"
    private_record = None
    if private:
        archive = root / "private.tar.gz"
        archive.write_bytes(b"payload")
        private_record = {"archive": str(archive),
                          "sha256": __import__("hashlib").sha256(b"payload").hexdigest(),
                          "version": "1.0.0-beta.8.7", "image": "allscan-reimagined:private-test",
                          "imageId": "sha256:" + "2" * 64, "workflowSha256": "b" * 64}
        up.status(job, "queued", privateCandidate=private_record)
    else:
        up.status(job, "queued")
    staged = root / ("staged-ok" if health else "staged-fail")
    (staged / "container").mkdir(parents=True, exist_ok=True)
    (staged / "container/Dockerfile.layered").write_text("FROM scratch\n")
    verifier = SimpleNamespace(
        MAX_ARCHIVE=1024,
        fetch=lambda *_args: b"payload",
        stage_release=lambda *_args: staged,
    )
    selected = SimpleNamespace(web_container="asr-web")
    checks = {
        "ok": True, "installedVersion": "1.0.0-beta.8.6.1",
        "availableVersion": "1.0.0-beta.8.7", "release": {
            **release(), "sha256": __import__("hashlib").sha256(b"payload").hexdigest()},
        "compose": {"image": "asr:old", "imageId": "sha256:" + "1" * 64,
                    "service": "layered-allscan",
                    "webContainer": "asr-web", "workingDir": str(root),
                    "configFiles": [str(root / "compose.yml")], "project": "asr"},
        "mounts": [],
    }
    if private:
        checks.update({"privateCandidate": private_record,
                       "echoLinkAuthority": {"schema": 1, "unit": up.ECHOLINK_DOCKER_UNIT,
                                             "wasActive": True, "files": {}, "markers": {}}})
    backup = root / ("backup-ok" if health else "backup-fail")
    backup.mkdir(exist_ok=True)
    patches = [
        mock.patch.object(up, "preflight", return_value=checks),
        mock.patch.object(up, "native_updater", return_value=verifier),
        mock.patch.object(up, "run", return_value=completed()),
        mock.patch.object(up, "profile", return_value=selected),
        mock.patch.object(up, "legacy_history_plan", return_value="history-plan"),
        mock.patch.object(up, "migrate_stopped_legacy_history"),
        mock.patch.object(up, "create_backup", side_effect=OSError("simulated backup failure") if backup_failure else None, return_value=backup),
        mock.patch.object(up, "release_inventory", return_value={}),
        mock.patch.object(up, "host_payload", return_value={}),
        mock.patch.object(up, "backup_host_helpers"),
        mock.patch.object(up, "install_host_helpers"),
        mock.patch.object(up, "docker_compose", return_value=completed()),
        mock.patch.object(up, "healthy", return_value=health),
        mock.patch.object(up, "validate_private_candidate", return_value=private_record),
        mock.patch.object(up, "image_identity", return_value="sha256:" + "2" * 64),
        mock.patch.object(up, "verify_echolink_snapshot"),
        mock.patch.object(up, "inspect", return_value={}),
        mock.patch.object(up, "require_persistent_echolink_consumer"),
        mock.patch.object(up, "quiesce_echolink_before_rollback", return_value=True),
        mock.patch.object(up, "stop_echolink_authority"),
        mock.patch.object(up, "restore_echolink_authority"),
    ]
    if restored is not None:
        patches.append(mock.patch.object(up, "restore_backup", return_value=restored))
    for item in patches:
        item.start()
    try:
        outcome = up.run_job(job)
        assert outcome == (0 if health and not backup_failure else 1), up.read_status(job)
        up.legacy_history_plan.assert_called_once_with(selected, [])
        up.migrate_stopped_legacy_history.assert_called_once_with("history-plan")
        if not backup_failure:
            up.backup_host_helpers.assert_called_once_with(backup, {})
            if private:
                installed_payload, installed_inventory = up.install_host_helpers.call_args.args
                assert installed_inventory == {}
                assert set(installed_payload) == {"asr-container-updater.py"}
            else:
                up.install_host_helpers.assert_called_once_with({}, {})
        if backup_failure:
            up.run.assert_any_call(["/usr/bin/docker", "start", "asr-web"], timeout=120)
        if restored is not None:
            up.restore_backup.assert_called_once_with(
                backup, "sha256:" + "1" * 64, "1.0.0-beta.8.6.1")
        if private:
            up.stop_echolink_authority.assert_called_once()
            up.restore_echolink_authority.assert_called_once()
    finally:
        for item in reversed(patches):
            item.stop()
    return up.read_status(job)


def exercise_public_forward(up, root: Path, *, fail_at: str | None = None) -> None:
    import hashlib
    from contextlib import ExitStack
    job = "20261215-220000-" + {None:"11111111","backup":"22222222","restore":"33333333","offer":"44444444"}[fail_at]
    web = "allscan-reimagined-layered-allscan-1"
    payload = b"fixture archive"
    offer = {"version":"1.0.0-beta.8.9.3","sha256":hashlib.sha256(payload).hexdigest()}
    expected = dict(offer,sha256="c"*64) if fail_at=="offer" else offer
    up.status(job,"queued",offer=expected)
    staged = root / "public-stage"
    (staged/"container").mkdir(parents=True,exist_ok=True)
    (staged/"container/Dockerfile.layered").write_text("FROM scratch\n")
    release = dict(offer,url="https://example.invalid/release")
    verifier = load("native_public_forward_test", "asr-updater.py")
    meta = {"webContainer":web,"imageId":"sha256:"+"a"*64,"service":"asr"}
    markers = {n:hashlib.sha256(b"1\n").hexdigest() for n in up.PRIVATE_CONSUMER_MARKERS}
    authority = {"hold":{"schema":1,"node":"641890","jobId":job,**offer},"consumerMarkers":markers,
        "files":{**{n:"b"*64 for n in up.ECHOLINK_DOCKER_FILES},up.ECHOLINK_DOCKER_UNIT:up.PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA},
        "hostMarkers":{p.name:hashlib.sha256(b"1\n").hexdigest() for p in up.ECHOLINK_HOST_MARKERS}}
    checks = {"installedVersion":"1.0.0-beta.8.8.3","release":release,"compose":meta,"mounts":[],"publicAuthorityQualified":True}
    order=[]
    def quiesce(a):
        assert up.read_transaction(job)["phase"]=="prepared"
        assert a==authority
        order.append("quiesce")
    def backup(*args):
        order.append("backup")
        if fail_at=="backup":raise up.UpdateError("fixture backup failed")
        return root / "fixture-backup"
    def install(*args):
        assert up.read_transaction(job)["phase"]=="backup_ready"
        order.append("install")
    def restore(a,m,v):
        assert (a,m,v)==(authority,meta,offer["version"])
        order.append("authority-restore")
        if fail_at=="restore":raise up.UpdateError("fixture feed failed")
    def recover(j,r):
        assert j==job and r["publicAuthority"]==authority
        assert r["phase"]==("prepared" if fail_at=="backup" else "backup_ready")
        order.append("recovery")
        up.status(j,"failed",restoration="succeeded",manualInterventionRequired=False)
    def run_cmd(args,**kwargs):
        if args[:2]==["/usr/bin/docker","stop"]:order.append("container-stop")
        return completed()
    with ExitStack() as stack:
        def patch(name,**kw):return stack.enter_context(mock.patch.object(up,name,**kw))
        patch("preflight",return_value=checks);patch("native_updater",return_value=verifier)
        stack.enter_context(mock.patch.object(verifier,"fetch",return_value=payload));stack.enter_context(mock.patch.object(verifier,"stage_release",return_value=staged))
        patch("profile",return_value=SimpleNamespace(web_container=web));patch("run",side_effect=run_cmd)
        patch("release_inventory",return_value={});patch("host_payload",return_value={})
        candidate=patch("public_authority_candidate",return_value=authority)
        patch("image_identity",return_value="sha256:"+"d"*64);patch("inspect",return_value={"Image":"sha256:"+"d"*64})
        idle=patch("require_public_radio_idle")
        patch("legacy_history_plan");patch("migrate_stopped_legacy_history")
        patch("verify_public_authority_files");patch("require_public_consumer_state");patch("read_public_authority_hold",return_value=authority["hold"])
        patch("quiesce_public_authority",side_effect=quiesce);patch("create_backup",side_effect=backup);patch("backup_host_helpers")
        patch("verify_public_update_backup")
        patch("install_host_helpers",side_effect=install);patch("docker_compose",return_value=completed());patch("healthy",return_value=True)
        patch("restore_public_authority",side_effect=restore);patch("recover_transaction",side_effect=recover)
        old_gate=patch("require_echolink_service_removed")
        assert up.run_job(job)==(0 if fail_at is None else 1),up.read_status(job)
        if fail_at=="offer":
            candidate.assert_not_called();assert order==[];assert not up.transaction_path(job).exists()
        else:
            old_gate.assert_not_called();candidate.assert_called_once();assert idle.call_count==2
            assert order[:3]==["quiesce","container-stop","backup"]
            if fail_at=="backup":assert order==["quiesce","container-stop","backup","recovery"]
            elif fail_at=="restore":assert order==["quiesce","container-stop","backup","install","authority-restore","recovery"]
            else:
                assert order==["quiesce","container-stop","backup","install","authority-restore"]
                assert up.read_status(job)["echoLinkAuthority"]=="restored"
                assert up.read_status(job)["offer"]==offer
                assert up.read_status(job)["imageId"]=="sha256:"+"d"*64
            up.transaction_path(job).unlink()
    up.status(job,"complete" if fail_at is None else "failed",manualInterventionRequired=False)


def exercise_public_completion(up):
    from contextlib import ExitStack
    job="20261215-220000-abcdef12";web="allscan-reimagined-layered-allscan-1"
    version="1.0.0-beta.8.9.3";digest="a"*64;image="sha256:"+"b"*64
    authority={"hold":{"version":version,"sha256":digest},"consumerMarkers":{}}
    meta={"webContainer":web};mounts=[]
    result={"state":"complete","backupId":job,"echoLinkAuthority":"restored","currentVersion":version,
            "availableVersion":version,"offer":{"version":version,"sha256":digest},"imageId":image}
    record={"phase":"backup_ready","publicAuthority":authority,"compose":meta}
    container={"Image":image,"Id":"fixture"}
    with ExitStack() as stack:
        def patch(name,**kw):return stack.enter_context(mock.patch.object(up,name,**kw))
        patch("guard",return_value=__import__("contextlib").nullcontext())
        active=patch("active_jobs",return_value=False)
        patch("read_status",return_value=result);patch("read_transaction",return_value=record)
        patch("validate_public_authority_record");patch("profile",return_value=SimpleNamespace(web_container=web,asterisk_container="allstarlink3"))
        patch("backend");patch("inspect",return_value=container)
        patch("installed_version",return_value=version);patch("healthy",return_value=True)
        patch("persistent_mounts",return_value=mounts)
        backup=patch("verify_public_update_backup");patch("verify_public_authority_files")
        preserve=patch("verify_public_preservation")
        patch("require_persistent_echolink_consumer")
        patch("systemd_properties",return_value={"ActiveState":"active","SubState":"running","Result":"success","NRestarts":"0"})
        patch("run",return_value=completed());fresh=patch("fresh_echolink_feed",return_value=True)
        stack.enter_context(mock.patch.object(up.time,"sleep"))
        proof=up.public_completion_evidence(job)
        assert proof["backupVerified"] and proof["storageVerified"] and proof["echoLinkVerified"]
        assert proof["configurationVerified"] is True
        preserve.assert_called_once_with(up.BACKUPS/job,mounts)
        backup.assert_called_once_with(up.BACKUPS/job,job,meta,mounts)
        def denied():
            try:up.public_completion_evidence(job)
            except up.UpdateError:pass
            else:raise AssertionError("Unverified completion accepted")
        result["offer"]["sha256"]="c"*64;denied();result["offer"]["sha256"]=digest
        container["Image"]="sha256:"+"d"*64;denied();container["Image"]=image
        fresh.return_value=False;denied();fresh.return_value=True
        backup.side_effect=up.UpdateError("backup corrupt");denied();backup.side_effect=None
        preserve.side_effect=up.UpdateError("configuration changed");denied();preserve.side_effect=None
        active.return_value=True;denied()


def exercise_public_failure_evidence(up):
    """A refused or self-recovered coordinated job clears only on live proof."""
    from contextlib import ExitStack
    job="20261225-230000-abcdef12";web="allscan-reimagined-layered-allscan-1"
    result={"state":"failed","restoration":"not_needed","manualInterventionRequired":False}
    container={"Image":"sha256:"+"b"*64,"Id":"fixture"}
    unit=b"reviewed unit"
    with ExitStack() as stack:
        def patch(name,**kw):return stack.enter_context(mock.patch.object(up,name,**kw))
        patch("guard",return_value=__import__("contextlib").nullcontext())
        active=patch("active_jobs",return_value=False)
        patch("read_status",return_value=result)
        selected=SimpleNamespace(web_container=web,asterisk_container="allstarlink3")
        patch("profile",return_value=selected);patch("backend");patch("inspect",return_value=container)
        patch("installed_version",return_value="1.0.0-rc.1");health=patch("healthy",return_value=True)
        patch("compose_metadata");patch("approved_compose",return_value={})
        patch("PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA",new=__import__("hashlib").sha256(unit).hexdigest())
        patch("host_existing",return_value=True);marker=patch("trusted_marker")
        patch("require_public_boot_interlock");patch("public_consumer_snapshot",return_value={})
        consumer=patch("require_persistent_echolink_consumer")
        props={"ActiveState":"active","SubState":"running","Result":"success","NRestarts":"0"}
        patch("systemd_properties",return_value=props)
        patch("run",return_value=completed());fresh=patch("fresh_echolink_feed",return_value=True)
        sleep=stack.enter_context(mock.patch.object(up.time,"sleep"))
        link=up.ECHOLINK_DOCKER_SERVICE_PATHS[2]
        stack.enter_context(mock.patch.object(up.os.path,"lexists",return_value=True))
        stack.enter_context(mock.patch.object(Path,"read_bytes",return_value=unit))
        stack.enter_context(mock.patch.object(Path,"is_symlink",return_value=True))
        stack.enter_context(mock.patch.object(Path,"resolve",return_value=up.ECHOLINK_DOCKER_UNIT_PATH))
        for restoration in ("not_needed","succeeded"):
            result["restoration"]=restoration
            proof=up.public_failure_evidence(job)
            assert proof=={"ok":True,"node":"641890","jobId":job,"installedVersion":"1.0.0-rc.1","healthVerified":True}
        consumer.assert_called()
        def denied():
            try:up.public_failure_evidence(job)
            except up.UpdateError:pass
            else:raise AssertionError("Unverified failed job cleared")
        result["restoration"]="failed";denied();result["restoration"]="not_needed"
        result["manualInterventionRequired"]=True;denied();result["manualInterventionRequired"]=False
        health.return_value=False;denied();health.return_value=True
        marker.side_effect=up.UpdateError("disarmed");denied();marker.side_effect=None
        props["ActiveState"]="failed";denied();props["ActiveState"]="active"
        # One stale sample is absorbed; a feed that stays stale is refused.
        sleep.reset_mock();fresh.side_effect=[False,True];up.public_failure_evidence(job)
        assert sleep.call_count==1;fresh.side_effect=None
        fresh.return_value=False;denied();assert fresh.call_count>=10;fresh.return_value=True
        selected.web_container="other";denied();selected.web_container=web
        active.return_value=True;denied()


def exercise_public_candidate(up, root: Path) -> None:
    import hashlib
    from contextlib import ExitStack
    staged = root / "candidate-stage"
    installed = root / "candidate-installed"
    producer = installed / "producer"
    producer.mkdir(parents=True)
    scripts = staged / "payload/scripts"
    scripts.mkdir(parents=True)
    unit_src = staged / "payload/ops/talker-authority" / up.ECHOLINK_DOCKER_UNIT
    unit_src.parent.mkdir(parents=True)
    unit = installed / up.ECHOLINK_DOCKER_UNIT
    unit_bytes = (ROOT / "ops/talker-authority" / up.ECHOLINK_DOCKER_UNIT).read_bytes()
    unit_src.write_bytes(unit_bytes);unit.write_bytes(unit_bytes)
    worker = Path(up.__file__).resolve();worker_bytes = worker.read_bytes()
    (installed/worker.name).write_bytes(worker_bytes)
    for name in up.ECHOLINK_DOCKER_FILES:
        data=(ROOT/"scripts"/name).read_bytes()
        (scripts/name).write_bytes(data);(producer/name).write_bytes(data)
    for fixture in (installed/worker.name,unit,*producer.iterdir()):fixture.chmod(0o644)
    offer = {"version":"1.0.0-beta.8.9.3","sha256":"a"*64}
    meta={"webContainer":"allscan-reimagined-layered-allscan-1"}
    markers={n:hashlib.sha256(b"1\n").hexdigest() for n in up.PRIVATE_CONSUMER_MARKERS}
    state={"ActiveState":"active","SubState":"running","Result":"success","NRestarts":"0"}
    with ExitStack() as stack:
        def patch(name,**kw):return stack.enter_context(mock.patch.object(up,name,**kw))
        stack.enter_context(mock.patch.object(up,"__file__",str(installed/worker.name)));stack.enter_context(mock.patch.object(up,"HOST_DEST",installed));stack.enter_context(mock.patch.object(up,"ECHOLINK_DOCKER_DEST",producer));stack.enter_context(mock.patch.object(up,"ECHOLINK_DOCKER_UNIT_PATH",unit))
        patch("public_consumer_snapshot",return_value=markers);patch("trusted_marker",return_value=hashlib.sha256(b"1\n").hexdigest())
        patch("verify_public_authority_files");hold=patch("read_public_authority_hold",return_value=None)
        sandbox=patch("require_public_marker_writable")
        svc=patch("systemd_properties",return_value=state);patch("inspect");patch("require_persistent_echolink_consumer")
        def check(pinned=offer,files=None):
            return up.public_authority_candidate(staged,"20261215-220001-aabbccdd",offer,meta,pinned,{worker.name:worker_bytes} if files is None else files)
        def veto(*args,**kwargs):
            try:check(*args,**kwargs)
            except up.UpdateError:return
            raise AssertionError("Unqualified public candidate accepted")
        assert check()["consumerMarkers"]==markers
        veto(None);veto(dict(offer,sha256="b"*64));veto(files={worker.name:b"old worker"});veto(files={})
        newer=worker_bytes+b"\n# newer release\n"
        assert check(files={worker.name:newer})["consumerMarkers"]==markers
        line=f"\nRECOVERY_CONTRACT = {up.RECOVERY_CONTRACT}\n".encode();assert newer.count(line)==1
        veto(files={worker.name:newer.replace(line,f"\nRECOVERY_CONTRACT = {up.RECOVERY_CONTRACT+1}\n".encode())})
        veto(files={worker.name:newer.replace(line,b"\n")})
        unit.write_bytes(unit_bytes.replace(up.PUBLIC_ECHOLINK_STOP_POLICY,b"",1));veto();unit.write_bytes(unit_bytes)
        first=producer/up.ECHOLINK_DOCKER_FILES[0];original=first.read_bytes();first.write_bytes(b"modified");veto();first.write_bytes(original)
        hold.return_value={"foreign":True};veto();hold.return_value=None
        svc.return_value=dict(state,NRestarts="1");veto();svc.return_value=state
        sandbox.side_effect=up.UpdateError("read-only");veto();sandbox.side_effect=None
        assert check()["hold"]["sha256"]==offer["sha256"]


def exercise_recovery_contract(up):
    """Changing how recovery state is written or read needs a deliberate review."""
    import hashlib, inspect as source_of
    names = ("write_transaction", "read_transaction", "recover_transaction",
             "validate_public_authority_hold", "validate_public_authority_record",
             "validate_echolink_snapshot_record", "backup_host_helpers", "read_host_backup",
             "restore_host_helpers", "create_backup", "restore_backup")
    digest = hashlib.sha256("".join(source_of.getsource(getattr(up, n)) for n in names).encode()).hexdigest()
    assert (up.RECOVERY_CONTRACT, digest) == (1, "34301cdd07f57031edc0180a6be3bd989c14de137c204842052ac9acee6e90c0"), (  # #891: additive "zello" backup location kind; older backups still restore
        f"Recovery state handling changed ({digest}). If an older worker's journal or backup can no longer "
        "be recovered, raise RECOVERY_CONTRACT; then update this pin.")


def exercise_public_admission(up, root):
    """Preflight admission: True only when every reviewed precondition holds."""
    import hashlib
    from contextlib import ExitStack
    base = root / "admission"
    unit_dir = base / "system"; wants = unit_dir / "multi-user.target.wants"
    producer = base / "producer"; installed = base / "installed"
    for d in (wants, producer, installed):
        d.mkdir(parents=True)
    unit = unit_dir / up.ECHOLINK_DOCKER_UNIT
    unit_bytes = (ROOT / "ops/talker-authority" / up.ECHOLINK_DOCKER_UNIT).read_bytes()
    unit.write_bytes(unit_bytes)
    link = wants / up.ECHOLINK_DOCKER_UNIT; link.symlink_to(unit)
    for name in up.ECHOLINK_DOCKER_FILES:
        (producer / name).write_bytes(b"producer")
    worker = Path(up.__file__).resolve()
    (installed / worker.name).write_bytes(worker.read_bytes())
    for f in (unit, installed / worker.name, *producer.iterdir()):
        f.chmod(0o644)
    paths = (producer, unit, link, *up.ECHOLINK_HOST_MARKERS)
    selected = SimpleNamespace(web_container="allscan-reimagined-layered-allscan-1", asterisk_container="allstarlink3")
    markers = {n: hashlib.sha256(b"1\n").hexdigest() for n in up.PRIVATE_CONSUMER_MARKERS}
    state = {"ActiveState": "active", "SubState": "running", "UnitFileState": "enabled",
             "Result": "success", "NRestarts": "0"}
    with ExitStack() as stack:
        def patch(name, **kw):
            return stack.enter_context(mock.patch.object(up, name, **kw))
        patch("ECHOLINK_DOCKER_SERVICE_PATHS", new=paths); patch("ECHOLINK_DOCKER_UNIT_PATH", new=unit)
        patch("ECHOLINK_DOCKER_DEST", new=producer); patch("HOST_DEST", new=installed)
        marker = patch("trusted_marker", return_value=markers[next(iter(markers))])
        interlock = patch("require_public_boot_interlock")
        writable = patch("require_public_job_write_access")
        hold = patch("read_public_authority_hold", return_value=None)
        svc = patch("systemd_properties", return_value=state)
        snapshot = patch("public_consumer_snapshot", return_value=markers)
        consumer = patch("require_persistent_echolink_consumer", return_value=markers)
        idle = patch("require_public_radio_idle")
        removed = patch("require_echolink_service_removed")

        def admit(sel=selected):
            return up.public_authority_admission(sel, {"c": 1}, {"m": 1})

        def refuse(label, sel=selected):
            try:
                admit(sel)
            except up.UpdateError:
                return
            raise AssertionError("public admission accepted: " + label)

        assert admit() is True
        removed.assert_not_called(); idle.assert_called_once_with(selected)
        consumer.assert_called_once_with({"c": 1}, {"m": 1}, markers)
        # Other containers and hosts without the producer keep the old gate.
        other = SimpleNamespace(web_container="different-web", asterisk_container="allstarlink3")
        assert admit(other) is False; removed.assert_called_with("different-web")
        with mock.patch.object(up, "ECHOLINK_DOCKER_SERVICE_PATHS", (base / "absent",)):
            assert admit() is False
        refuse("wrong asterisk peer", SimpleNamespace(web_container=selected.web_container, asterisk_container="other"))
        # Legacy (pre stop-policy) or edited unit needs the reviewed migration.
        unit.write_bytes(unit_bytes.replace(up.PUBLIC_ECHOLINK_STOP_POLICY, b"", 1)); refuse("legacy unit")
        unit.write_bytes(unit_bytes + b"#"); refuse("edited unit"); unit.write_bytes(unit_bytes)
        first = producer / up.ECHOLINK_DOCKER_FILES[0]; first.unlink(); refuse("missing producer")
        first.write_bytes(b"producer"); first.chmod(0o644)
        link.unlink(); link.symlink_to(base / "elsewhere"); refuse("foreign enablement")
        link.unlink(); refuse("missing enablement"); link.symlink_to(unit)
        for target, error in ((marker, up.UpdateError("marker")), (interlock, up.UpdateError("interlock")),
                              (writable, up.UpdateError("sandbox")),
                              (snapshot, up.UpdateError("consumer")), (consumer, up.UpdateError("bind")),
                              (idle, up.UpdateError("busy"))):
            target.side_effect = error; refuse(str(error)); target.side_effect = None
        hold.return_value = {"jobId": "x"}; refuse("existing hold"); hold.return_value = None
        for key, value in (("ActiveState", "inactive"), ("SubState", "exited"), ("UnitFileState", "disabled"),
                           ("Result", "exit-code"), ("NRestarts", "1")):
            svc.return_value = dict(state, **{key: value}); refuse("producer " + key)
        svc.return_value = state
        (installed / worker.name).write_bytes(b"older worker"); refuse("worker differs")
        (installed / worker.name).write_bytes(worker.read_bytes())
        assert admit() is True

    # preflight reports qualification only to the update job, never to the UI.
    container = {"HostConfig": {}}
    with ExitStack() as stack:
        def patch(name, **kw):
            return stack.enter_context(mock.patch.object(up, name, **kw))
        patch("profile", return_value=selected); patch("backend"); patch("inspect", return_value=container)
        patch("compose_metadata", return_value={}); patch("approved_compose", return_value={})
        patch("validate_restart_policy"); patch("persistent_mounts", return_value=[])
        patch("run", return_value=completed())
        patch("release_check", return_value={"installedVersion": "1.0.0-beta.8.8.3", "availableVersion": "1.0.0-beta.8.9.5",
                                              "updateAvailable": True, "release": {"version": "1.0.0-beta.8.9.5"}})
        patch("shutil", new=SimpleNamespace(disk_usage=lambda _p: SimpleNamespace(free=10 * 1024 ** 3)))
        gate = patch("public_authority_admission", return_value=True)
        assert up.preflight(include_release=True)["publicAuthorityQualified"] is True
        assert "publicAuthorityQualified" not in up.preflight()
        gate.return_value = False
        assert "publicAuthorityQualified" not in up.preflight(include_release=True)
        gate.side_effect = up.UpdateError("refused")
        try:
            up.preflight(include_release=True)
        except up.UpdateError:
            pass
        else:
            raise AssertionError("refused admission did not stop preflight")


def exercise_clear_resolved_failed_units(up, root):
    """Recovered/refused jobs must not leave a failed unit for health monitors."""
    import types
    state = root / "clear-failed"; state.mkdir()
    jobs = {"20261217-190231-73e620c5": {"state": "failed", "manualInterventionRequired": False},
            "20261217-191239-94d1adef": {"state": "complete"},
            "20261217-200000-aaaaaaaa": {"state": "failed", "manualInterventionRequired": True},
            "20261217-210000-bbbbbbbb": {"state": "failed", "manualInterventionRequired": False}}
    for job, data in jobs.items():
        (state / f"{job}.json").write_text(json.dumps({"jobId": job, **data}))
    calls = []
    def fake_run(argv, **_kw):
        calls.append(argv)
        unit = argv[-1]
        out = "failed\n" if argv[1] == "show" and ("190231" in unit or "200000" in unit or "210000" in unit) else "inactive\n"
        return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
    with mock.patch.object(up, "STATE", new=state), mock.patch.object(up, "run", side_effect=fake_run):
        cleared = up.clear_resolved_failed_units("20261217-210000-bbbbbbbb")
    resets = [a[-1] for a in calls if a[1] == "reset-failed"]
    assert cleared == ["20261217-190231-73e620c5"], cleared
    assert resets == ["allscan-reimagined-container-update@20261217-190231-73e620c5.service"], resets
    with mock.patch.object(up, "STATE", new=state), mock.patch.object(up, "run", side_effect=OSError("no systemd")):
        assert up.clear_resolved_failed_units() == []


def exercise_public_write_access(up, root):
    """The job sandbox must be able to change the consumer marker (live 8.9.5 failure)."""
    from contextlib import ExitStack
    base = root / "write-access"; consumer = base / "consumer"; state = base / "state"
    consumer.mkdir(parents=True); state.mkdir()
    units = base / "system"
    with ExitStack() as stack:
        def patch(name, **kw):
            return stack.enter_context(mock.patch.object(up, name, **kw))
        patch("ECHOLINK_CONSUMER_SOURCE", new=consumer)
        patch("PUBLIC_AUTHORITY_HOLD", new=state / "hold.json")
        up.require_public_marker_writable()
        with mock.patch.object(up.os, "access", return_value=False):
            try:
                up.require_public_marker_writable()
            except up.UpdateError:
                pass
            else:
                raise AssertionError("read-only consumer directory accepted")
        real_path = up.Path
        def fake_path(value, *rest):
            text = str(value)
            if text == "/etc/systemd/system":
                return real_path(units)
            return real_path(value, *rest)
        patch("Path", side_effect=fake_path)
        for unit in up.PUBLIC_AUTHORITY_WRITE_UNITS:
            d = units / (unit + ".d"); d.mkdir(parents=True)
            f = d / up.PUBLIC_AUTHORITY_WRITE_DROPIN; f.write_bytes(up.PUBLIC_AUTHORITY_WRITE_CONFIG); f.chmod(0o644)
        shown = completed(stdout="ReadWritePaths=/usr/local/libexec/allscan-reimagined " + str(consumer) + "\n")
        command = patch("run", return_value=shown)
        up.require_public_job_write_access()
        assert command.call_count == 2
        def refuse(label):
            try:
                up.require_public_job_write_access()
            except up.UpdateError:
                return
            raise AssertionError("job write access accepted: " + label)
        command.return_value = completed(stdout="ReadWritePaths=/usr/local/libexec/allscan-reimagined\n"); refuse("not loaded")
        command.return_value = completed(1, shown.stdout); refuse("systemctl failed")
        command.return_value = shown
        f = units / (up.RECOVERY_UNIT + ".d") / up.PUBLIC_AUTHORITY_WRITE_DROPIN
        f.write_bytes(b"[Service]\nReadWritePaths=/etc\n"); refuse("broad drop-in")
        f.unlink(); refuse("missing drop-in")


def exercise_public_activity(up):
    selected=SimpleNamespace(web_container="allscan-reimagined-layered-allscan-1",asterisk_container="allstarlink3")
    names=("RPT_TXKEYED","RPT_ETXKEYED","RPT_RXKEYED","RPT_AUTOPATCHUP")
    quiet="\n".join(n+"=0" for n in names)+"\n"
    with mock.patch.object(up,"backend"),mock.patch.object(up,"run",return_value=completed(stdout=quiet)) as command:
        up.require_public_radio_idle(selected)
        command.assert_called_once_with(["/usr/bin/docker","exec","allstarlink3","asterisk","-rx","rpt xnode 641890"],timeout=10)
        for bad in (completed(1,quiet),completed(stdout=quiet+"RPT_RXKEYED=0\n"),completed(stdout=quiet.replace("RPT_TXKEYED=0","RPT_TXKEYED=1")),completed(stdout="RPT_TXKEYED=0")):
            command.return_value=bad
            try:up.require_public_radio_idle(selected)
            except up.UpdateError:pass
            else:raise AssertionError("Unverified or busy radio activity accepted")
        try:up.require_public_radio_idle(SimpleNamespace(web_container=selected.web_container,asterisk_container="other"))
        except up.UpdateError:pass
        else:raise AssertionError("Wrong Asterisk peer accepted")


def exercise_release_signature(up, root: Path) -> None:
    verifier = load("asr_native_signature_verifier", "asr-updater.py")
    keys = root / "signature-keys"
    keys.mkdir(mode=0o700)
    def keypair(name):
        key = keys / (name + ".key")
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)],
                       check=True, capture_output=True)
        return key, subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"],
                                   check=True, capture_output=True, text=True).stdout
    def sign(key, data):
        (keys / "data").write_bytes(data)
        subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in",
                        str(keys / "data"), "-out", str(keys / "sig")], check=True, capture_output=True)
        return (keys / "sig").read_bytes()
    release_key, release_public = keypair("release")
    rogue_key, _rogue_public = keypair("rogue")
    version = "1.0.0-beta.8.9.5"
    name = f"allscan-reimagined-{version}.tar.gz"
    base = f"https://github.com/ke7wil-bridge/allscan-reimagined/releases/download/v{version}/"
    checksum = ("a" * 64 + "  " + name + "\n").encode()
    def check(signature, *, listed=True, pinned=None):
        assets = [{"name": name, "browser_download_url": base + name},
                  {"name": name + ".sha256", "browser_download_url": base + name + ".sha256"}]
        if listed:
            assets.append({"name": name + ".sha256.sig", "browser_download_url": base + name + ".sha256.sig"})
        bodies = {verifier.API: json.dumps([{"tag_name": "v" + version, "draft": False, "assets": assets}]).encode(),
                  base + name + ".sha256": checksum, base + name + ".sha256.sig": signature}
        def fetch(url, _accept, limit):
            if len(bodies[url]) > limit:
                raise verifier.UpdateError("Release exceeds size limit")
            return bodies[url]
        with mock.patch.object(verifier, "fetch", side_effect=fetch), mock.patch.object(
                verifier, "RELEASE_SIGNING_KEYS", (release_public,) if pinned is None else pinned), mock.patch.object(
                up, "native_updater", return_value=verifier), mock.patch.object(
                up, "installed_version", return_value="1.0.0-beta.8.9.4"):
            return up.release_check("asr-web")
    offered = check(sign(release_key, checksum))
    assert offered["updateAvailable"] and offered["release"]["sha256"] == "a" * 64
    good = sign(release_key, checksum)
    for signature, listed, pinned, message in (
            (b"", False, None, verifier.UNSIGNED_RELEASE),
            (sign(rogue_key, checksum), True, None, verifier.UNSIGNED_RELEASE),
            (sign(release_key, checksum.replace(b"a", b"b")), True, None, verifier.UNSIGNED_RELEASE),
            (good + b"\0", True, None, verifier.UNSIGNED_RELEASE),
            (good, True, (), verifier.NO_RELEASE_KEY)):
        try:
            check(signature, listed=listed, pinned=pinned)
        except up.UpdateError as exc:
            assert str(exc) == message, str(exc)
        else:
            raise AssertionError("container updater offered an unsigned release")


def exercise_rollback(up, root: Path) -> None:
    """User-requested rollback to the version before the last update."""
    src, now_job = "20261225-100000-aabbccdd", "20261225-110000-aabbccdd"
    old_image, new_image = "sha256:" + "1" * 64, "sha256:" + "3" * 64
    meta_old = {"image": "asr:old", "imageId": old_image, "service": "layered-allscan",
                "webContainer": "asr-web", "workingDir": str(root),
                "configFiles": [str(root / "compose.yml")], "project": "asr"}
    meta_now = dict(meta_old, imageId=new_image)
    (up.BACKUPS / src).mkdir(exist_ok=True)
    (up.BACKUPS / src / "manifest.json").write_text(json.dumps({"jobId": src, "compose": meta_old}))
    up.status(src, "complete", currentVersion="1.0.0-beta.8.7", backupId=src)
    up.transaction_path(src).write_text(json.dumps({
        "schema": 1, "jobId": src, "phase": "backup_ready", "compose": meta_old,
        "previousVersion": "1.0.0-beta.8.6.1"}))
    up.transaction_path(src).chmod(0o600)
    selected = SimpleNamespace(web_container="asr-web")
    image_ok = completed(0, old_image + "\n")
    common = [mock.patch.object(up, "profile", return_value=selected),
              mock.patch.object(up, "installed_version", return_value="1.0.0-beta.8.7"),
              mock.patch.object(up, "coordinator_enrolled", return_value=False),
              mock.patch.object(up, "read_host_backup", return_value={}),
              mock.patch.object(up, "host_existing", return_value=True),
              mock.patch.object(up, "validate_restart_policy"),
              mock.patch.object(up, "run", return_value=image_ok)]
    for item in common:
        item.start()
    try:
        info = up.rollback_info()
        assert info["available"] is True and info["toVersion"] == "1.0.0-beta.8.6.1", info
        # Wrong current version, a missing image or authority records hide it.
        with mock.patch.object(up, "installed_version", return_value="9.9.9"):
            assert up.rollback_info()["available"] is False
        with mock.patch.object(up, "run", return_value=completed(0, "sha256:" + "9" * 64)):
            assert up.rollback_info()["available"] is False
        # Success: safety backup first, then the old backup and image are restored.
        up.status(now_job, "queued", rollback={"sourceJob": src, "fromVersion": "1.0.0-beta.8.7",
                                               "toVersion": "1.0.0-beta.8.6.1"})
        safety = up.BACKUPS / now_job
        safety.mkdir(exist_ok=True)
        order = []
        with mock.patch.object(up, "inspect", return_value={}), \
                mock.patch.object(up, "compose_metadata", return_value=meta_now), \
                mock.patch.object(up, "approved_compose", return_value=meta_now), \
                mock.patch.object(up, "persistent_mounts", return_value=[]), \
                mock.patch.object(up, "create_backup", side_effect=lambda *a: order.append("safety") or safety), \
                mock.patch.object(up, "backup_host_helpers"), \
                mock.patch.object(up.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024 ** 3)), \
                mock.patch.object(up, "restore_backup", side_effect=lambda *a: order.append(a) or True) as restore:
            assert up.run_rollback(now_job) == 0, up.read_status(now_job)
            assert order[0] == "safety" and restore.call_count == 1
            assert restore.call_args.args == (up.BACKUPS / src, old_image, "1.0.0-beta.8.6.1")
        done = up.read_status(now_job)
        assert done["state"] == "complete" and done["currentVersion"] == "1.0.0-beta.8.6.1"
        # After a rollback the same update cannot be rolled back twice.
        with mock.patch.object(up, "installed_version", return_value="1.0.0-beta.8.6.1"):
            assert up.rollback_info()["available"] is False
        # Failure: the safety backup is put back and the job reports it.
        fail_job = "20261225-120000-aabbccdd"
        up.status(fail_job, "queued", rollback={"sourceJob": src, "fromVersion": "1.0.0-beta.8.7",
                                                "toVersion": "1.0.0-beta.8.6.1"})
        (up.BACKUPS / fail_job).mkdir(exist_ok=True)
        calls = []
        with mock.patch.object(up, "inspect", return_value={}), \
                mock.patch.object(up, "compose_metadata", return_value=meta_now), \
                mock.patch.object(up, "approved_compose", return_value=meta_now), \
                mock.patch.object(up, "persistent_mounts", return_value=[]), \
                mock.patch.object(up, "create_backup", return_value=up.BACKUPS / fail_job), \
                mock.patch.object(up, "backup_host_helpers"), \
                mock.patch.object(up.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024 ** 3)), \
                mock.patch.object(up, "installed_version", return_value="1.0.0-beta.8.7"), \
                mock.patch.object(up, "restore_backup", side_effect=lambda b, i, v: calls.append((b, i)) or len(calls) > 1):
            # The older done-rollback is newest-complete-skipped; the source job is still eligible.
            assert up.run_rollback(fail_job) == 1
        failed = up.read_status(fail_job)
        assert failed["state"] == "failed" and failed["restoration"] == "succeeded", failed
        assert calls[1] == (up.BACKUPS / fail_job, new_image), calls
    finally:
        for item in reversed(common):
            item.stop()


def exercise_public_rollback(up, root: Path) -> None:
    """641890-style rollback: authority is quiesced first and restored last."""
    import hashlib
    from contextlib import ExitStack
    src = "20261225-200000-aaaaaaaa"
    web = "allscan-reimagined-layered-allscan-1"
    old_image, new_image = "sha256:" + "1" * 64, "sha256:" + "3" * 64
    meta_old = {"webContainer": web, "imageId": old_image, "service": "asr"}
    meta_now = dict(meta_old, imageId=new_image)
    markers = {n: hashlib.sha256(b"1\n").hexdigest() for n in up.PRIVATE_CONSUMER_MARKERS}
    src_auth = {"hold": {"schema": 1, "node": "641890", "jobId": src, "version": "1.0.0-rc.1", "sha256": "a" * 64},
                "consumerMarkers": markers,
                "files": {**{n: hashlib.sha256(b"x").hexdigest() for n in up.ECHOLINK_DOCKER_FILES},
                          up.ECHOLINK_DOCKER_UNIT: hashlib.sha256(b"x").hexdigest()},
                "hostMarkers": {p.name: hashlib.sha256(b"1\n").hexdigest() for p in up.ECHOLINK_HOST_MARKERS}}
    (up.BACKUPS / src).mkdir(exist_ok=True)
    (up.BACKUPS / src / "manifest.json").write_text(json.dumps({"jobId": src, "compose": meta_old}))
    up.status(src, "complete", currentVersion="1.0.0-rc.1", backupId=src)
    up.transaction_path(src).write_text(json.dumps({
        "schema": 1, "jobId": src, "phase": "backup_ready", "compose": meta_old,
        "previousVersion": "1.0.0-beta.8.9.6", "publicAuthority": src_auth}))
    up.transaction_path(src).chmod(0o600)
    selected = SimpleNamespace(web_container=web, asterisk_container="allstarlink3")
    for enrolled, expect in ((False, True), (True, True)):
        with ExitStack() as stack:
            def patch(name, **kw): return stack.enter_context(mock.patch.object(up, name, **kw))
            patch("profile", return_value=selected); patch("installed_version", return_value="1.0.0-rc.1")
            patch("coordinator_enrolled", return_value=enrolled); patch("read_host_backup", return_value={})
            patch("host_existing", return_value=True); patch("run", return_value=completed(0, old_image + "\n"))
            patch("validate_public_authority_record")
            patch("read_public_authority_hold", return_value=None)
            pathmock = mock.patch.object(Path, "read_bytes", return_value=b"x")
            with pathmock:
                info = up.rollback_info()
            assert info["available"] is expect, info
            if expect:
                assert info["publicAuthority"] is True
    # A changed producer file hides rollback.
    with ExitStack() as stack:
        def patch(name, **kw): return stack.enter_context(mock.patch.object(up, name, **kw))
        patch("profile", return_value=selected); patch("installed_version", return_value="1.0.0-rc.1")
        patch("coordinator_enrolled", return_value=True); patch("read_host_backup", return_value={})
        patch("host_existing", return_value=True); patch("run", return_value=completed(0, old_image + "\n"))
        patch("validate_public_authority_record"); patch("read_public_authority_hold", return_value=None)
        with mock.patch.object(Path, "read_bytes", return_value=b"changed"):
            assert up.rollback_info()["available"] is False
    for fail in (False, True):
        job = "20261225-210000-" + ("bbbbbbbb" if not fail else "cccccccc")
        request = {"sourceJob": src, "fromVersion": "1.0.0-rc.1", "toVersion": "1.0.0-beta.8.9.6"}
        up.status(job, "queued", rollback=request)
        (up.BACKUPS / job).mkdir(exist_ok=True)
        info = {"available": True, "sourceJob": src, "fromVersion": "1.0.0-rc.1", "toVersion": "1.0.0-beta.8.9.6", "publicAuthority": True}
        order = []
        held = {"hold": None}
        def quiesce(a):
            assert up.read_transaction(job)["phase"] == "prepared"
            assert a["hold"]["jobId"] == job and a["hold"]["version"] == "1.0.0-beta.8.9.6"
            order.append("quiesce")
            held["hold"] = a["hold"]
        def restore(b, i, v):
            assert (b, i, v) == (up.BACKUPS / src, old_image, "1.0.0-beta.8.9.6")
            assert up.read_transaction(job)["phase"] == "backup_ready"
            order.append("restore")
            return True
        def authority_restore(a, m, v):
            order.append("authority-restore")
            if fail: raise up.UpdateError("fixture feed failed")
        def recover(j, r):
            assert j == job and r["publicAuthority"]["hold"]["jobId"] == job and r["compose"]["imageId"] == new_image
            order.append("recovery")
            up.status(j, "failed", restoration="succeeded", manualInterventionRequired=False)
        def cmd(args, **kwargs):
            if args[:2] == ["/usr/bin/docker", "stop"]: order.append("container-stop")
            return completed()
        with ExitStack() as stack:
            def patch(name, **kw): return stack.enter_context(mock.patch.object(up, name, **kw))
            patch("rollback_info", return_value=info); patch("profile", return_value=selected)
            patch("inspect", return_value={"Image": new_image}); patch("compose_metadata", return_value=meta_now)
            patch("approved_compose", return_value=meta_now); patch("persistent_mounts", return_value=[])
            patch("public_authority_admission", return_value=True)
            patch("public_consumer_snapshot", return_value=markers)
            patch("verify_public_authority_files"); patch("require_public_marker_writable")
            patch("validate_public_authority_record")
            patch("read_public_authority_hold", side_effect=lambda: held["hold"]); patch("require_persistent_echolink_consumer")
            idle = patch("require_public_radio_idle"); patch("require_public_consumer_state")
            patch("maintenance_writer_guard", return_value=ExitStack())
            patch("quiesce_public_authority", side_effect=quiesce); patch("restore_backup", side_effect=restore)
            patch("restore_public_authority", side_effect=authority_restore)
            patch("recover_transaction", side_effect=recover)
            patch("run", side_effect=cmd); patch("create_backup", return_value=up.BACKUPS / job)
            patch("backup_host_helpers")
            patch("trusted_marker", return_value=hashlib.sha256(b"1\n").hexdigest())
            patch("shutil", **{}) if False else None
            stack.enter_context(mock.patch.object(up.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024 ** 3)))
            patch("require_echolink_service_removed")
            patch("inspect", return_value={"Image": new_image})
            assert up.run_rollback(job) == (1 if fail else 0), up.read_status(job)
        if fail:
            assert order == ["quiesce", "container-stop", "restore", "authority-restore", "recovery"], order
            assert up.read_status(job)["state"] == "failed"
        else:
            assert order == ["quiesce", "container-stop", "restore", "authority-restore"], order
            done = up.read_status(job)
            assert done["state"] == "complete" and done["echoLinkAuthority"] == "restored"
            assert done["offer"]["version"] == "1.0.0-beta.8.9.6" and done["currentVersion"] == "1.0.0-beta.8.9.6"
        up.transaction_path(job).unlink()
        up.status(job, "complete" if not fail else "failed", manualInterventionRequired=False)


def exercise_asrplus_update(up, root: Path) -> None:
    """A finished Docker update also updates ASRPlus on the host, and never undoes ASR."""
    lib = root / "asrplus-lib"
    staged = root / "staged-ok"
    installer = staged / "payload/asrplus/install.sh"
    installer.parent.mkdir(parents=True, exist_ok=True)
    installer.write_text("# fixture\n")
    job = "20261124-120000-aabbccdd"
    for present, code in ((False, 0), (True, 0), (True, 1)):
        if present:
            lib.mkdir(exist_ok=True)
        calls = []

        def fake_run(argv, **_kwargs):
            if argv[0] == "/usr/bin/systemd-run":
                calls.append((argv, up.read_status(job)["state"]))
                return completed(code)
            return completed()

        real = up.update_asrplus
        with mock.patch.object(up, "ASRPLUS_LIB", lib), mock.patch.object(
                up, "update_asrplus", lambda s, j: _with_run(up, fake_run, real, s, j)):
            assert exercise_job(up, root, health=True, restored=None)["state"] == "complete"
        if not present:
            assert calls == []
            continue
        (argv, state), = calls
        assert argv[-3:] == ["/bin/sh", str(installer), "--upgrade"] and "--wait" in argv
        assert state == "complete"
    installer.unlink()


def _with_run(up, fake_run, real, staged, job):
    with mock.patch.object(up, "run", fake_run):
        real(staged, job)


def main() -> int:
    up = load("asr_container_updater_test", "asr-container-updater.py")
    broker = load("asr_container_broker_update_test", "asr-container-host-broker.py")
    with tempfile.TemporaryDirectory(prefix="asr-container-update-test-") as temporary:
        root = Path(temporary)
        up.STATE = root / "state"
        up.BACKUPS = root / "backups"
        up.WORK = root / "work"
        up.GATE = root / "gate"
        up.STATE.mkdir(); up.BACKUPS.mkdir(); up.WORK.mkdir()
        (root / "compose.yml").write_text("services: {}\n")
        for failure in (None,"backup","restore","offer"):
            exercise_public_forward(up,root,fail_at=failure)
        exercise_public_candidate(up,root)
        exercise_public_completion(up)
        exercise_public_failure_evidence(up)
        exercise_public_activity(up)
        exercise_recovery_contract(up)
        exercise_public_admission(up,root)
        exercise_public_write_access(up,root)
        exercise_clear_resolved_failed_units(up,root)
        exercise_asrplus_update(up,root)
        exercise_rollback(up,root)
        exercise_public_rollback(up,root)

        class FakeUpdateError(RuntimeError):
            pass
        with mock.patch.object(up, "installed_version", return_value="1.0.0-beta.8.6.1"), mock.patch.object(
                up, "native_updater", return_value=SimpleNamespace(
                    UpdateError=FakeUpdateError,
                    release_for_update=lambda _version: release())):
            available = up.release_check("asr-web")
            assert available["updateAvailable"] and available["updateMode"] == "container"
        with mock.patch.object(up, "installed_version", return_value="1.0.0-beta.8.7"), mock.patch.object(
                up, "native_updater", return_value=SimpleNamespace(
                    UpdateError=FakeUpdateError,
                    release_for_update=lambda _version: (_ for _ in ()).throw(FakeUpdateError("ASR is up to date")))):
            current = up.release_check("asr-web")
            assert not current["updateAvailable"] and current["availableVersion"] == "1.0.0-beta.8.7"

        # The host updater reuses the native verifier unchanged: a public
        # release is offered only when its checksum carries a pinned signature.
        exercise_release_signature(up, root)

        with mock.patch.object(up.os, "geteuid", return_value=0):
            try:
                up.queue_private_candidate(root / "missing", "a" * 64, "1.0.0-beta.8.7",
                                           "allscan-reimagined:test", "sha256:" + "2" * 64,
                                           "b" * 64)
            except up.UpdateError as exc:
                assert "authorization" in str(exc)
            else:
                raise AssertionError("mismatched private-candidate authorization was accepted")

        # #480: replacement of the offered archive must abort before download,
        # backup, Docker stop, or host helper changes.
        offer = {"version":"1.0.0-beta.8.7","sha256":"a" * 64}
        job = "20261207-150000-aabbccdd"
        up.status(job, "queued", offer=offer)
        with mock.patch.object(up, "preflight", return_value={"release":dict(offer,sha256="b"*64)}), mock.patch.object(up,"run") as command, mock.patch.object(up,"create_backup") as backup:
            assert up.run_job(job) == 1
            command.assert_not_called(); backup.assert_not_called()
        failed = up.read_status(job)
        assert failed["restoration"] == "not_needed" and not failed["manualInterventionRequired"]
        assert "Update offer changed" in failed["failureReason"]

        # Installed #509 regression: a writable-layer consumer marker is
        # lost on both candidate recreation and rollback. Refuse before stop.
        model = {"service": "asr", "approvedModel": {"services": {"asr": {"volumes": []}}}}
        for live in ([], [{"Type": "bind", "Destination": up.ECHOLINK_CONSUMER_MARKER,
                          "Source": "/etc/fixture-consumer", "RW": True}]):
            try:
                up.require_persistent_echolink_consumer({"Mounts": live}, model)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("volatile consumer authorization accepted")
        target = up.ECHOLINK_CONSUMER_DIRECTORY
        source = root / "fixture-consumer"
        source.mkdir()
        marker = source / Path(up.ECHOLINK_CONSUMER_MARKER).name
        marker.write_text("fixture")
        declared = {"type": "bind", "target": target, "source": str(source), "read_only": True}
        model["approvedModel"]["services"]["asr"]["volumes"] = [declared]
        live = {"Mounts": [{"Type": "bind", "Destination": target, "Source": str(source), "RW": False}]}
        with mock.patch.object(up, "trusted_marker", return_value="fixture"), mock.patch.object(
                up, "ECHOLINK_CONSUMER_SOURCE", source), mock.patch.object(
                Path, "lstat", return_value=SimpleNamespace(st_mode=0o40755, st_uid=0)):
            baseline = up.require_persistent_echolink_consumer(live, model)
            assert set(baseline) == {Path(up.ECHOLINK_CONSUMER_MARKER).name}
            m17 = source / Path(up.M17_CONSUMER_MARKER).name
            m17.write_text("fixture")
            both = up.require_persistent_echolink_consumer(live, model)
            assert set(both) == {
                Path(up.ECHOLINK_CONSUMER_MARKER).name,
                Path(up.M17_CONSUMER_MARKER).name,
            }
            up.require_persistent_echolink_consumer(live, model, both)
            m17.unlink()
            try:
                up.require_persistent_echolink_consumer(live, model, both)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("consumer authorization mutation accepted")
            digest = "0" * 64
            snapshot = {
                "schema": 1,
                "unit": up.ECHOLINK_DOCKER_UNIT,
                "wasActive": True,
                "files": {name: digest for name in (*up.ECHOLINK_DOCKER_FILES,
                                                       up.ECHOLINK_DOCKER_UNIT)},
                "markers": {path.name: digest for path in up.ECHOLINK_HOST_MARKERS},
                "consumerMarkers": {name: digest for name in both},
            }
            up.validate_echolink_snapshot_record(snapshot)
            for invalid in (
                {Path(up.M17_CONSUMER_MARKER).name: digest},
                {**snapshot["consumerMarkers"], "m17-external-authority-enabled": digest},
            ):
                try:
                    up.validate_echolink_snapshot_record({**snapshot, "consumerMarkers": invalid})
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("invalid consumer authorization journal accepted")
            for mutation in ("source", "nested", "extra"):
                if mutation == "source":
                    declared["source"] = "/etc/different"
                elif mutation == "nested":
                    live["Mounts"].append({"Destination": up.ECHOLINK_CONSUMER_MARKER})
                else:
                    (source / "unexpected").write_text("fixture")
                try:
                    up.require_persistent_echolink_consumer(live, model)
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("Invalid consumer directory accepted: " + mutation)
                finally:
                    declared["source"] = str(source)
                    live["Mounts"] = live["Mounts"][:1]
                    if mutation == "extra":
                        (source / "unexpected").unlink()
        # The public migration may recognize exactly one reviewed older unit,
        # not arbitrary local overrides or a modified package. The old public
        # refusal remains in force pending the full transaction qualification.
        unit = (ROOT / "ops/talker-authority" / up.ECHOLINK_DOCKER_UNIT).read_bytes()
        legacy = unit.replace(up.PUBLIC_ECHOLINK_STOP_POLICY, b"", 1)
        assert up.reviewed_public_echolink_unit(unit, unit) == "current"
        assert up.reviewed_public_echolink_unit(legacy, unit) == "legacy-stop-policy"
        for before, after in ((legacy + b"\n", unit), (unit, unit + b"\n"),
                              (legacy.replace(b"Restart=no", b"Restart=always"), unit),
                              (legacy, legacy)):
            try:
                up.reviewed_public_echolink_unit(before, after)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Unreviewed authority unit accepted")

        # Persistent boot hold identity and fail-closed reconciliation. These
        # fixtures never manipulate systemd or the real host state.
        hold = root / "state/641890-authority-hold.json"
        record = {"schema": 1, "node": "641890", "jobId": "20261215-120000-aabbccdd",
                  "version": "1.0.0-beta.8.9.3", "sha256": "a" * 64}
        with mock.patch.object(up, "PUBLIC_AUTHORITY_HOLD", hold), mock.patch.object(
                up, "require_public_boot_interlock") as interlock:
            assert up.read_public_authority_hold() is None
            up.claim_public_authority_hold(record)
            assert hold.stat().st_mode & 0o777 == 0o600
            assert up.read_public_authority_hold() == record
            up.claim_public_authority_hold(record)  # recovery after restart
            other = dict(record, jobId="20261215-120000-12345678")
            for operation in (up.claim_public_authority_hold, up.release_public_authority_hold):
                try:
                    operation(other)
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("Foreign authority hold was accepted")
            assert up.read_public_authority_hold() == record
            interlock.side_effect = up.UpdateError("boot interlock missing")
            try:
                up.release_public_authority_hold(record)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Hold released without loaded boot interlock")
            assert hold.exists()
            interlock.side_effect = None
            up.release_public_authority_hold(record)
            assert not hold.exists()
            for invalid in (dict(record, node="641893"), dict(record, schema=True),
                            dict(record, sha256="x"), dict(record, jobId="../other")):
                try:
                    up.claim_public_authority_hold(invalid)
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("Invalid authority hold accepted")
            hold.symlink_to(root / "missing")
            try:
                up.read_public_authority_hold()
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Symlinked hold accepted")
            hold.unlink()

        # A written drop-in alone is insufficient: systemd must have loaded
        # precisely the expected drop-in and fragment with no pending reload.
        interlock = root / "fixture-interlock.conf"
        interlock.write_bytes(up.PUBLIC_AUTHORITY_BOOT_CONFIG)
        props = {"NeedDaemonReload": "no", "DropInPaths": str(interlock),
                 "FragmentPath": str(up.ECHOLINK_DOCKER_UNIT_PATH)}
        with mock.patch.object(up, "PUBLIC_AUTHORITY_BOOT_DROPIN", interlock), mock.patch.object(
                up, "PUBLIC_AUTHORITY_HOLD", hold), mock.patch.object(
                Path, "lstat", return_value=SimpleNamespace(st_mode=0o40755, st_uid=0)), mock.patch.object(
                up, "host_existing", return_value=True), mock.patch.object(up, "run") as cmd:
            cmd.return_value = completed(stdout="\n".join(k + "=" + v for k,v in props.items()))
            up.require_public_boot_interlock()
            for change in ({"NeedDaemonReload": "yes"}, {"DropInPaths": str(interlock) + " /other.conf"},
                           {"FragmentPath": "/unexpected.service"}):
                cmd.return_value = completed(stdout="\n".join(k + "=" + v for k,v in (props | change).items()))
                try:
                    up.require_public_boot_interlock()
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("Unloaded or overridden boot interlock accepted")
            interlock.write_bytes(b"[Unit]\n")
            try:
                up.require_public_boot_interlock()
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Modified boot interlock accepted")

        # Public consumer mutation is limited to the exact EchoLink marker;
        # the M17 inode and contents must survive revocation and restoration.
        import hashlib
        consumer = root / "public-consumer"
        consumer.mkdir()
        echo = consumer / Path(up.ECHOLINK_CONSUMER_MARKER).name
        m17 = consumer / Path(up.M17_CONSUMER_MARKER).name
        for marker in (echo, m17):
            marker.write_bytes(b"1\n"); marker.chmod(0o644)
        m17_inode = m17.stat().st_ino
        pair = {p.name: hashlib.sha256(b"1\n").hexdigest() for p in (echo,m17)}
        authority = {"hold":record,"consumerMarkers":pair,
                     "files":{**{n:"b"*64 for n in up.ECHOLINK_DOCKER_FILES},
                              up.ECHOLINK_DOCKER_UNIT:up.PUBLIC_ECHOLINK_REVIEWED_UNIT_SHA},
                     "hostMarkers":{p.name:hashlib.sha256(b"1\n").hexdigest() for p in up.ECHOLINK_HOST_MARKERS}}
        journal = up.transaction_path(record["jobId"])
        up.atomic_host_file(journal, json.dumps({"schema":1,"jobId":record["jobId"],
            "phase":"prepared","publicAuthority":authority}).encode(),0o600)
        def fixture_snapshot(*, allow_revoked=False):
            return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in consumer.iterdir()}
        stopped = {"ActiveState":"inactive","MainPID":"0","Result":"success"}
        with mock.patch.object(up,"ECHOLINK_CONSUMER_SOURCE",consumer), mock.patch.object(
                up,"consumer_marker_snapshot",side_effect=fixture_snapshot), mock.patch.object(
                up,"require_public_boot_interlock"), mock.patch.object(
                up,"verify_public_authority_files"), mock.patch.object(
                up,"read_public_authority_hold",return_value=record) as read_hold, mock.patch.object(
                up,"systemd_properties",return_value=stopped) as systemd:
            assert up.public_consumer_snapshot()==pair
            read_hold.return_value=None
            try: up.revoke_public_echolink_consumer(record,pair)
            except up.UpdateError: pass
            else: raise AssertionError("Unowned marker revocation accepted")
            assert echo.exists()
            read_hold.return_value=record
            systemd.return_value=dict(stopped,ActiveState="active",MainPID="123")
            try: up.revoke_public_echolink_consumer(record,pair)
            except up.UpdateError: pass
            else: raise AssertionError("Marker revocation while producer active accepted")
            systemd.return_value=stopped
            up.revoke_public_echolink_consumer(record,pair)
            assert not echo.exists() and m17.stat().st_ino==m17_inode
            m17.write_bytes(b"changed")
            try: up.restore_public_echolink_consumer(record,pair)
            except up.UpdateError: pass
            else: raise AssertionError("Changed M17 authority accepted")
            assert not echo.exists()
            m17.write_bytes(b"1\n")
            (consumer/"unexpected").write_bytes(b"1\n")
            try: up.restore_public_echolink_consumer(record,pair)
            except up.UpdateError: pass
            else: raise AssertionError("Unexpected consumer authorization accepted")
            (consumer/"unexpected").unlink()
            up.restore_public_echolink_consumer(record,pair)
            assert echo.read_bytes()==b"1\n" and m17.stat().st_ino==m17_inode
            assert echo.stat().st_nlink==1 and echo.stat().st_mode & 0o777==0o644
            assert set(consumer.iterdir())=={echo,m17}
            try: up.publish_consumer_marker(echo)
            except FileExistsError: pass
            else: raise AssertionError("Exclusive marker publication overwrote an existing marker")
            assert echo.stat().st_nlink==1 and set(consumer.iterdir())=={echo,m17}
            assert up.public_consumer_snapshot()==pair
            try: up.restore_public_echolink_consumer(record,pair)
            except up.UpdateError: pass
            else: raise AssertionError("Existing marker overwrite accepted")
        journal.unlink()
        # Journal integration: commit only after the corresponding hold and
        # consumer state, then recover under ordered quiescence/health/restore.
        web = "allscan-reimagined-layered-allscan-1"
        meta = {"webContainer":web,"imageId":"sha256:"+"c"*64}
        previous = "1.0.0-beta.8.8.3"
        job = record["jobId"]
        with mock.patch.object(up,"profile",return_value=SimpleNamespace(web_container=web)), mock.patch.object(
                up,"verify_public_authority_files"), mock.patch.object(up,"require_public_consumer_state") as state_check, mock.patch.object(
                up,"read_public_authority_hold",return_value=None) as hold_read:
            up.write_transaction(job,meta,previous,"prepared",public_authority=authority)
            assert up.read_transaction(job)["publicAuthority"]==authority
            state_check.assert_called_with(pair,revoked=False)
            try:up.write_transaction(job,meta,previous,"backup_ready",public_authority=authority)
            except up.UpdateError:pass
            else:raise AssertionError("Backup commit accepted without hold")
            hold_read.return_value=record
            up.write_transaction(job,meta,previous,"backup_ready",public_authority=authority)
            state_check.assert_called_with(pair,revoked=True)
            up.write_transaction(job,meta,previous,"prepared",public_authority=authority)
            prepared=up.read_transaction(job)
        order=[]
        with mock.patch.object(up,"quiesce_public_authority",side_effect=lambda a:order.append("quiesce")), mock.patch.object(
                up,"inspect",return_value={"Image":meta["imageId"]}), mock.patch.object(
                up,"run",side_effect=lambda *a,**k:(order.append("container-start"),completed())[1]), mock.patch.object(
                up,"healthy",side_effect=lambda *a:(order.append("health"),True)[1]), mock.patch.object(
                up,"restore_public_authority",side_effect=lambda *a:order.append("authority-restore")):
            assert up.recover_transaction(job,prepared)["status"]=="restored"
            assert order==["quiesce","container-start","health","authority-restore"]
        with mock.patch.object(up,"quiesce_public_authority",side_effect=up.UpdateError("producer veto")), mock.patch.object(
                up,"run") as run_cmd, mock.patch.object(up,"restore_public_authority") as restore:
            try:up.recover_transaction(job,prepared)
            except up.UpdateError:pass
            else:raise AssertionError("Failed quiescence accepted")
            run_cmd.assert_not_called();restore.assert_not_called()
            assert up.read_status(job)["manualInterventionRequired"] is True
        with mock.patch.object(up,"PUBLIC_AUTHORITY_HOLD",hold):
            up.status(job,"failed",manualInterventionRequired=False)
            up.atomic_host_file(hold,json.dumps(record).encode(),0o600)
            assert up.active_jobs()
            try:up.recover()
            except up.UpdateError:pass
            else:raise AssertionError("Orphaned hold ignored")
            hold.unlink()
        journal.unlink()

        stamp = 100
        good = {"schema": 1, "authority": "asr_echolink_session", "node": "641890",
                "generated": stamp, "current": {}, "sessions": {}}
        assert up.fresh_echolink_feed(json.dumps(good), now=101, not_before=100)
        for changes, now, boundary in (
            ({}, 106, 100), ({}, 99, 100), ({}, 101, 101),
            ({"node": "641893"}, 101, 100), ({"schema": True}, 101, 100),
            ({"current": []}, 101, 100), ({"generated": True}, 101, 100),
        ):
            assert not up.fresh_echolink_feed(json.dumps(dict(good, **changes)), now=now, not_before=boundary)
        assert not up.fresh_echolink_feed("{}", now=101, not_before=100)
        assert not up.fresh_echolink_feed("not json", now=101, not_before=100)

        active_state = {"ActiveState": "active", "SubState": "running",
                        "UnitFileState": "disabled", "NRestarts": "0", "Result": "success"}
        with mock.patch.object(up, "verify_echolink_snapshot") as verify, mock.patch.object(
                up, "systemd_properties", return_value=active_state), mock.patch.object(
                up.time, "time", return_value=101), mock.patch.object(up.time, "sleep"), mock.patch.object(
                up, "run", side_effect=[completed(), completed(stdout=json.dumps(good)),
                                      completed(stdout=json.dumps(dict(good, generated=101)))]) as commands:
            up.restore_echolink_authority({}, "asr-web")
            assert commands.call_count == 3, "Pre-start identity evidence accepted"
            assert verify.call_count == 2
        with mock.patch.object(up, "verify_echolink_snapshot"), mock.patch.object(
                up, "systemd_properties", return_value={"ActiveState": "failed"}), mock.patch.object(
                up, "run", return_value=completed()) as commands:
            try:
                up.restore_echolink_authority({}, "asr-web")
            except up.UpdateError:
                assert commands.call_count == 1, "Failed producer must not be automatically rearmed"
            else:
                raise AssertionError("Failed authority accepted")

        # Rollback cannot race an active producer or re-arm a failed one.
        failed_state = {"ActiveState": "failed", "MainPID": "0", "Result": "exit-code"}
        stopped_state = {"ActiveState": "inactive", "MainPID": "0", "Result": "success"}
        with mock.patch.object(up, "systemd_properties", return_value=failed_state), mock.patch.object(
                up, "stop_echolink_authority") as stop:
            assert not up.quiesce_echolink_before_rollback({})
            stop.assert_not_called()
        with mock.patch.object(up, "systemd_properties", side_effect=[active_state, stopped_state]), mock.patch.object(
                up, "stop_echolink_authority") as stop:
            assert up.quiesce_echolink_before_rollback({})
            stop.assert_called_once_with({})
        with mock.patch.object(up, "systemd_properties", return_value={"ActiveState": "deactivating", "MainPID": "100"}):
            try:
                up.quiesce_echolink_before_rollback({})
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Rollback under live producer accepted")

        private_result = exercise_job(up, root, health=True, restored=None, private=True)
        assert private_result["state"] == "complete"
        assert private_result["echoLinkAuthority"] == "restored"
        private_failed = exercise_job(up, root, health=False, restored=True, private=True)
        assert private_failed["state"] == "failed"
        assert private_failed["restoration"] == "succeeded"

        # The separately installed manual EchoLink unit is not part of the
        # updater inventory. Reject it (even a dangling symlink) before stop.
        dedicated = root / 'dedicated-echo-service'
        disarmed = root / 'disarmed-consumer'
        disarmed.mkdir()
        with mock.patch.object(up, 'ECHOLINK_DOCKER_SERVICE_PATHS', (dedicated,)), mock.patch.object(
                up, 'ECHOLINK_CONSUMER_SOURCE', disarmed), mock.patch.object(
                Path, 'lstat', return_value=SimpleNamespace(st_mode=0o40755, st_uid=0)):
            up.require_echolink_service_removed('allscan-reimagined-layered-allscan-1')
            dedicated.symlink_to(root / 'missing')
            up.require_echolink_service_removed('different-web')
            try:
                up.require_echolink_service_removed('allscan-reimagined-layered-allscan-1')
            except up.UpdateError:
                pass
            else:
                raise AssertionError('manual producer upgrade was allowed')
            with mock.patch.object(up.os, 'geteuid', return_value=0), mock.patch.object(up, 'guard') as lock, mock.patch.object(up, 'active_jobs', return_value=False), mock.patch.object(up, 'profile', return_value=SimpleNamespace(web_container='allscan-reimagined-layered-allscan-1')), mock.patch.object(up, 'backend'), mock.patch.object(up, 'release_inventory') as inventory:
                try:
                    up.bootstrap_host(root)
                except up.UpdateError as exc:
                    assert 'manual 641890' in str(exc)
                else:
                    raise AssertionError('manual producer host bootstrap was allowed')
                inventory.assert_not_called()
            dedicated.unlink()

        # The dedicated directory can outlive removal; residual authorization
        # (including dangling links) must still block ordinary updates.
        residue = root / 'consumer-residue'
        residue.mkdir()
        with mock.patch.object(up, 'ECHOLINK_DOCKER_SERVICE_PATHS', ()), mock.patch.object(
                up, 'ECHOLINK_CONSUMER_SOURCE', residue), mock.patch.object(
                Path, 'lstat', return_value=SimpleNamespace(st_mode=0o40755, st_uid=0)):
            for entry in ('unexpected', 'echolink-session-authority-enabled'):
                path = residue / entry
                path.symlink_to(root / 'absent')
                try:
                    up.require_echolink_service_removed('allscan-reimagined-layered-allscan-1')
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError('residual consumer authorization accepted')
                path.unlink()
            up.require_echolink_service_removed('allscan-reimagined-layered-allscan-1')

        # The supported restart policy must also match the approved snapshot.
        model = {"service": "web", "approvedModel": {"services": {"web": {"restart": "unless-stopped"}}}}
        def restart(name):
            return {"HostConfig": {"RestartPolicy": {"Name": name}}}
        up.validate_restart_policy(restart("unless-stopped"), model)
        for bad in ("always", "on-failure", "no"):
            try:
                up.validate_restart_policy(restart(bad), model)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("unsafe or mismatched restart policy accepted")
        with mock.patch.object(up, "run", side_effect=[
                completed(1), subprocess.CompletedProcess([], 1, "[]", "Error response from daemon: No such container: asr-web")]):
            assert up.stop_for_restore("asr-web")
        with mock.patch.object(up, "run", side_effect=[
                completed(1), subprocess.CompletedProcess([], 1, "", "Docker daemon unavailable")]):
            assert not up.stop_for_restore("asr-web")

        # A verified upgrade adds absent host helpers, replaces stale ones,
        # and restores both old bytes and absent files on rollback.
        host = root / "host"
        control = root / "control"
        host.mkdir(mode=0o755); control.mkdir(mode=0o755); (host / "bridge-relays").mkdir(mode=0o755)
        stage = root / "host-stage"
        with mock.patch.object(up, "HOST_DEST", host), mock.patch.object(up, "CONTROL_DEST", control), mock.patch.object(up, "ZELLO_DIR", host / "zello-isolated"), mock.patch.object(up, "STANDARD_ACTIVITY_UNIT", root / "fixture-publisher.service"):
            inventory = up.host_inventory()
            installer = stage / "payload/scripts/asr-container-host-install.py"
            installer.parent.mkdir(parents=True, exist_ok=True)
            source = (HERE / "asr-container-host-install.py").read_text()
            installer.write_text(source)
            assert up.release_inventory(stage) == inventory
            installer.write_text(source.replace('    "asr-host-bridge-clients.py",\n', ""))
            assert set(up.release_inventory(stage)) == set(inventory) - {"asr-host-bridge-clients.py"}
            maintenance = tuple(name for name in up.HOST_FILES if name.startswith("asr-maintenance-"))
            assert maintenance
            partial = tuple(name for name in up.HOST_FILES if name != maintenance[0])
            legacy = tuple(name for name in up.HOST_FILES if name not in maintenance)
            try:
                up.host_inventory(partial)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Partial coordinator inventory accepted")
            with mock.patch.object(up.os.path,"lexists",return_value=False):
                assert set(maintenance).isdisjoint(up.host_inventory(legacy))
            with mock.patch.object(up.os.path,"lexists",return_value=True):
                try:
                    up.host_inventory(legacy)
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("Enrolled host accepted legacy coordinator-less release")
                assert set(maintenance) <= set(up.host_inventory())

            installer.write_text(source.replace('    "asr-bridge-control.py",\n', ""))
            assert set(up.release_inventory(stage)) == set(inventory) - {"asr-bridge-control.py"}
            installer.write_text(source.replace("HOST_UPDATER_INFRASTRUCTURE_SCHEMA = 2", "HOST_UPDATER_INFRASTRUCTURE_SCHEMA = 1"))
            try:
                up.release_inventory(stage)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("unqualified host infrastructure migration accepted")
            for name, (relative, target, mode) in inventory.items():
                source = stage / relative
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(("# new:" + name).encode())
                if name != "asr-container-standard-link.py":
                    target.write_bytes(("# old:" + name).encode())
                    target.chmod(mode)
            transaction = root / "host-transaction"
            transaction.mkdir()
            data = up.host_payload(stage)
            up.backup_host_helpers(transaction)
            unit = up.STANDARD_ACTIVITY_UNIT
            unit.write_text("[Service]\nType=exec\n"); unit.chmod(0o644)
            with mock.patch.object(up, "run", return_value=completed(0)) as reload:
                up.install_host_helpers(data)
                reload.assert_called_once_with(["/usr/bin/systemctl", "try-restart", unit.name], timeout=30)
                reload.reset_mock()
                up.install_host_helpers(data)
                reload.assert_not_called()
                up.restore_host_helpers(transaction)
                reload.assert_called_once_with(["/usr/bin/systemctl", "try-restart", unit.name], timeout=30)
                reload.reset_mock()
                reload.return_value=completed(1)
                try:
                    up.install_host_helpers(data)
                except up.UpdateError as exc:
                    assert "publisher reload failed" in str(exc)
                else:
                    raise AssertionError("failed publisher refresh accepted")
            unit.unlink()
            up.install_host_helpers(data)
            assert (host / "asr-container-standard-link.py").is_file()
            assert all(target.read_bytes() == data[name] for name, (_, target, _) in inventory.items())
            up.restore_host_helpers(transaction)
            assert not (host / "asr-container-standard-link.py").exists()
            assert all(target.read_bytes() == ("# old:" + name).encode() for name, (_, target, _) in inventory.items() if name != "asr-container-standard-link.py")
            # A partial replacement must restore stale bytes and remove newly
            # introduced files. Also reject corrupt backups before touching live files.
            backup2 = root / "partial-host-transaction"
            backup2.mkdir()
            up.backup_host_helpers(backup2)
            real_write = up.atomic_host_file
            def fail_mid_install(target, content, mode):
                if target.name == "asr-fixed-bridge-recovery.py":
                    raise OSError("simulated partial host install")
                return real_write(target, content, mode)
            with mock.patch.object(up, "atomic_host_file", side_effect=fail_mid_install):
                try:
                    up.install_host_helpers(data)
                except OSError:
                    pass
                else:
                    raise AssertionError("partial host installation did not fail")
            assert (host / "asr-container-standard-link.py").exists()
            up.restore_host_helpers(backup2)
            assert not (host / "asr-container-standard-link.py").exists()
            assert all(target.read_bytes() == ("# old:" + name).encode()
                       for name, (_, target, _) in inventory.items()
                       if name != "asr-container-standard-link.py")
            up.install_host_helpers(data)
            damaged = backup2 / "host-helpers/asr-container-host-broker.py"
            damaged.write_bytes(b"corrupt")
            try:
                up.restore_host_helpers(backup2)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("corrupt host backup accepted")
            assert all(target.read_bytes() == data[name] for name, (_, target, _) in inventory.items())
            # Repeated install is idempotent; required files and modes match.
            up.install_host_helpers(data)
            assert all(target.read_bytes() == data[name] and target.stat().st_mode & 0o777 == mode
                       for name, (_, target, mode) in inventory.items())
            # Reject malformed Python and symlink targets before downtime.
            invalid = stage / inventory["asr-container-standard-link.py"][0]
            original = invalid.read_bytes()
            invalid.write_text("def invalid syntax")
            try:
                up.host_payload(stage)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("malformed host helper accepted")
            invalid.write_bytes(original)
            target = inventory["asr-container-standard-link.py"][1]
            target.unlink()
            target.symlink_to(invalid)
            try:
                up.host_payload(stage)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("symlink host helper target accepted")
            target.unlink()
            missing = stage / inventory["asr-container-standard-link.py"][0]
            missing.unlink()
            try:
                up.host_payload(stage)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Missing release host helper was accepted")

        successful = exercise_job(up, root, health=True, restored=None)
        assert successful["state"] == "complete"
        assert successful["currentVersion"] == "1.0.0-beta.8.7"
        assert successful["availableVersion"] == "1.0.0-beta.8.7"

        failed = exercise_job(up, root, health=False, restored=True)
        assert failed["state"] == "failed" and failed["restoration"] == "succeeded"
        assert failed["manualInterventionRequired"] is False

        backup_failed = exercise_job(up, root, health=True, restored=None, backup_failure=True)
        assert backup_failed["restoration"] == "succeeded"
        assert backup_failed["manualInterventionRequired"] is False

        # Legacy history is read from a stopped container, before its writable
        # layer disappears. All archive content is inspected, never extracted.
        uid, gid = os.getuid(), os.getgid()
        history = {"updated_epoch": 1796816520, "last_talkers": [{"node": "1002", "source": "YSF",
                    "info": "KE7WIL", "duration": 10.7, "started_epoch": 1796816508, "event_epoch": 1796816519}]}
        raw = json.dumps(history).encode()
        state = root / "history-state"; state.mkdir(mode=0o755)
        selected = SimpleNamespace(web_container="asr-web", client_uid=uid, client_gid=gid)
        container = {"Id": "fixture", "State": {"Running": True}, "Config": {"Env": ["ASR_NODE_NUMBER=641890"]},
                     "Mounts": [{"Destination": "/var/lib/allscan-reimagined", "Source": str(state), "RW": True}], "HostConfig": {"Tmpfs": None}}
        state_mount = [{"destination": "/var/lib/allscan-reimagined", "source": str(state)}]
        with mock.patch.object(up, "inspect", return_value=container):
            plan = up.legacy_history_plan(selected, state_mount)
        def rejects(call):
            try:
                call()
            except (up.UpdateError, OSError):
                return
            raise AssertionError("Unsafe history migration accepted")
        with mock.patch.object(up, "inspect", return_value=dict(container, Mounts=[])):
            rejects(lambda: up.legacy_history_plan(selected, state_mount))
        with mock.patch.object(up, "inspect", return_value=dict(container, HostConfig={"Tmpfs": {"/run": "rw"}})):
            rejects(lambda: up.legacy_history_plan(selected, state_mount))
        with mock.patch.object(up, "inspect", return_value=dict(container, Config={"Env": ["ASR_NODE_NUMBER=../../bad"]})):
            rejects(lambda: up.legacy_history_plan(selected, state_mount))
        with mock.patch.object(up, "inspect", return_value=container), mock.patch.object(up, "read_stopped_legacy_history") as copy:
            rejects(lambda: up.migrate_stopped_legacy_history(plan)); copy.assert_not_called()
        stopped = dict(container, State={"Running": False})
        def archive_reply(name="talkers-641890.json", member_type=tarfile.REGTYPE, content=raw, mode=0o644, owner=uid, extra=False):
            def reply(argv, **kwargs):
                assert argv[0]=="/usr/bin/prlimit" and argv[-3:]==["cp", "asr-web:/run/allscan-reimagined/talkers-641890.json", "-"]
                with tarfile.open(fileobj=kwargs["stdout"], mode="w") as archive:
                    info=tarfile.TarInfo(name); info.type=member_type; info.uid=owner; info.gid=gid; info.mode=mode; info.size=len(content)
                    archive.addfile(info, io.BytesIO(content))
                    if extra: archive.addfile(tarfile.TarInfo("extra"))
                return subprocess.CompletedProcess(argv, 0, None, b"")
            return reply
        with mock.patch.object(up, "inspect", return_value=stopped), mock.patch.object(up.subprocess, "run", side_effect=archive_reply()):
            assert up.migrate_stopped_legacy_history(plan)
            target=state / "talker-history/talkers-641890.json"
            assert target.read_bytes()==raw and target.stat().st_mode & 0o777==0o640
            assert not up.migrate_stopped_legacy_history(plan)
        for reply in (archive_reply(name="../escape"), archive_reply(member_type=tarfile.SYMTYPE), archive_reply(mode=0o666),
                      archive_reply(owner=uid+1), archive_reply(content=b"bad json"), archive_reply(extra=True)):
            with mock.patch.object(up.subprocess, "run", side_effect=reply):
                rejects(lambda: up.read_stopped_legacy_history("asr-web", "641890", uid, gid))
        with mock.patch.object(up.subprocess, "run", return_value=subprocess.CompletedProcess([],1,None,b"Docker daemon unavailable")):
            rejects(lambda: up.read_stopped_legacy_history("asr-web", "641890", uid, gid))
        missing=b"Error response from daemon: Could not find the file /run/allscan-reimagined/talkers-641890.json in container asr-web"
        with mock.patch.object(up.subprocess,"run",return_value=subprocess.CompletedProcess([],1,None,missing)):
            assert up.read_stopped_legacy_history("asr-web","641890",uid,gid) is None
        conflicting=dict(history,last_talkers=[dict(history["last_talkers"][0],info="N0OTHER")])
        rejects(lambda: up.publish_legacy_history(state,"641890",uid,gid,json.dumps(conflicting).encode()))
        assert target.read_bytes()==raw
        target.unlink(); target.symlink_to(root/"unrelated")
        rejects(lambda: up.publish_legacy_history(state,"641890",uid,gid,raw)); assert target.is_symlink()

        # Real archive/restore coverage proves all four persistent volume roots
        # survive a failed replacement, including bridge configuration/state.
        mounts = []
        expected = {}
        for index, destination in enumerate(sorted(up.PERSISTENT_DESTINATIONS)):
            source = root / f"volume-{index}"
            source.mkdir()
            (source / "sentinel.txt").write_text(f"preserved:{destination}\n")
            mounts.append({"destination": destination, "source": str(source)})
            expected[str(source)] = (source / "sentinel.txt").read_bytes()
        assert up.EPHEMERAL_WRITABLE_DESTINATIONS == {"/run/asr-standalone-admin"}
        meta = {"image": "asr:old", "imageId": "sha256:" + "1" * 64,
                "service": "layered-allscan", "webContainer": "asr-web",
                "workingDir": str(root), "configFiles": [str(root / "compose.yml")], "project": "asr"}
        rendered = {"services": {"layered-allscan": {
            "image": "allscan-reimagined:asr-update-preflight",
            "environment": {"ASR_UPDATE_MODE": "container"}}}}
        with mock.patch.object(up, "docker_compose", return_value=completed(stdout=json.dumps(rendered))):
            up.validate_compose_model(meta)
        rendered["services"]["layered-allscan"]["image"] = "hard-coded:old"
        with mock.patch.object(up, "docker_compose", return_value=completed(stdout=json.dumps(rendered))):
            try:
                up.validate_compose_model(meta)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("hard-coded Compose image bypass was accepted")
        # Browser operations must not read or execute the mutable original Compose.
        snapshot = {"name": "asr", "services": {"layered-allscan": {
            "image": "asr:approved", "environment": {"ASR_UPDATE_MODE": "container",
            "LITERAL": "$SECRET"}}}}
        approved = {**meta, "approvedModel": snapshot}
        (root / "compose.yml").write_text("malicious replacement")
        def inspect_command(argv, **kwargs):
            config = Path(argv[argv.index("-f") + 1])
            assert config.parent.parent == up.WORK
            assert "--env-file" in argv and "/dev/null" in argv
            service = json.loads(config.read_text())["services"]["layered-allscan"]
            assert service["image"] == "asr:new"
            assert service["environment"]["LITERAL"] == "$$SECRET"
            assert str(root / "compose.yml") not in argv
            return completed()
        with mock.patch.object(up, "run", side_effect=inspect_command):
            up.docker_compose(approved, "asr:new", "up", "-d")
        assert snapshot["services"]["layered-allscan"]["image"] == "asr:approved"
        with mock.patch.object(up.subprocess, "run", return_value=completed()) as invoked:
            up.run(["/usr/bin/docker", "inspect", "asr-web"])
            environment = invoked.call_args.kwargs["env"]
            assert environment == up.docker_environment()
            assert environment["HOME"] != "/root"
        try:
            up.approved_compose(meta)
        except up.UpdateError:
            pass
        else:
            raise AssertionError("Unapproved Compose accepted")
        restart_failed = exercise_job(up, root, health=False, restored=None, backup_failure=True)
        assert restart_failed["restoration"] == "failed"
        assert restart_failed["manualInterventionRequired"] is True
        backup = up.create_backup("20261124-120002-aabbccdd", meta, mounts)
        # Fixed configuration/favorites preservation evidence uses actual files and archives.
        preservation_mounts=[]
        for i,dest in enumerate(sorted(up.PERSISTENT_DESTINATIONS)):
            volume=root/f"preserve-volume-{i}";volume.mkdir()
            for name in up.PUBLIC_PRESERVATION_FILES.get(dest,()):
                (volume/name).write_bytes(b"fixture configuration\n")
            preservation_mounts.append({"destination":dest,"source":str(volume)})
        preserve_backup=up.create_backup("20261124-120003-aabbccdd",meta,preservation_mounts)
        up.verify_public_preservation(preserve_backup,preservation_mounts)
        cfg=next(Path(row["source"])/"config.json" for row in preservation_mounts if row["destination"]=="/etc/allscan-reimagined")
        def rejects_preservation():
            try:up.verify_public_preservation(preserve_backup,preservation_mounts)
            except (up.UpdateError,OSError):pass
            else:raise AssertionError("Changed configuration preservation accepted")
        cfg.write_bytes(b"changed\n");rejects_preservation()
        cfg.unlink();rejects_preservation()
        cfg.symlink_to(root/"unrelated");rejects_preservation();cfg.unlink()
        cfg.write_bytes(b"fixture configuration\n")
        up.verify_public_preservation(preserve_backup,preservation_mounts)
        # A favorites file that was never created and is still absent is preserved;
        # one that appears or disappears after the backup is not.
        fav=next(Path(row["source"])/"favorites-user.json" for row in preservation_mounts if row["destination"]=="/etc/allscan")
        fav.unlink()
        sparse_backup=up.create_backup("20261124-120004-aabbccdd",meta,preservation_mounts)
        up.verify_public_preservation(sparse_backup,preservation_mounts)
        rejects_preservation()
        fav.write_bytes(b"new favorites\n")
        try:up.verify_public_preservation(sparse_backup,preservation_mounts)
        except up.UpdateError:pass
        else:raise AssertionError("Favorites created after the backup accepted")
        fav.write_bytes(b"fixture configuration\n")
        up.verify_public_preservation(preserve_backup,preservation_mounts)
        # Public completion must independently verify the durable backup.
        with mock.patch.object(up, "read_host_backup", return_value=({}, {}, {})):
            up.verify_public_update_backup(backup, backup.name, meta, mounts)
            archive = backup / "volume-0.tar.gz"
            original = archive.read_bytes()
            archive.write_bytes(original + b"corrupted")
            try:
                up.verify_public_update_backup(backup, backup.name, meta, mounts)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Corrupt volume backup was accepted")
            archive.write_bytes(original)
            try:
                up.verify_public_update_backup(backup, backup.name, meta, mounts[:-1])
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Incomplete expected volume inventory was accepted")
        try:
            up.verify_public_update_backup(backup, backup.name, meta, mounts)
        except up.UpdateError:
            pass
        else:
            raise AssertionError("Missing host backup was accepted")
        for mount in mounts:
            source = Path(mount["source"])
            (source / "sentinel.txt").write_text("damaged\n")
            (source / "new-file").write_text("remove me\n")
        with mock.patch.object(up, "run", return_value=completed()), mock.patch.object(
                up, "docker_compose", return_value=completed()), mock.patch.object(
                up, "healthy", return_value=True), mock.patch.object(
                up, "profile", return_value=SimpleNamespace(web_container="asr-web")):
            assert up.restore_backup(backup, "sha256:" + "1" * 64, "1.0.0-beta.8.6.1")
            up.healthy.assert_called_once_with("asr-web", "1.0.0-beta.8.6.1")
        for source, content in expected.items():
            assert (Path(source) / "sentinel.txt").read_bytes() == content
            assert not (Path(source) / "new-file").exists()

        # Older Debian Python versions have no PEP 706 extraction filter.
        # Simulate that API and verify the same validated archive restores.
        real_extractall = up.tarfile.TarFile.extractall
        legacy_filter = getattr(up.tarfile, "fully_trusted_filter", None)
        def legacy_extractall(archive, path=".", members=None, *, numeric_owner=False):
            if legacy_filter is None:
                return real_extractall(archive, path, members, numeric_owner=numeric_owner)
            return real_extractall(archive, path, members, numeric_owner=numeric_owner, filter=legacy_filter)
        with mock.patch.object(up.tarfile, "fully_trusted_filter", None, create=True), mock.patch.object(
                up.tarfile.TarFile, "extractall", legacy_extractall), mock.patch.object(
                up, "run", return_value=completed()), mock.patch.object(
                up, "docker_compose", return_value=completed()), mock.patch.object(
                up, "healthy", return_value=True), mock.patch.object(
                up, "profile", return_value=SimpleNamespace(web_container="asr-web")):
            assert up.restore_backup(backup, "sha256:" + "1" * 64, "1.0.0-beta.8.6.1")

        # A failure after one volume was replaced rolls every touched volume
        # back to its exact pre-restore contents instead of leaving a mixture.
        for mount in mounts:
            source = Path(mount["source"])
            (source / "sentinel.txt").write_text("pre-restore\n")
            (source / "new-file").write_text("retain on failed restore\n")
        real_replace = up.os.replace
        displaced_moves = 0
        def fail_second_volume(source, destination):
            nonlocal displaced_moves
            source_path, destination_path = Path(source), Path(destination)
            if (source_path.parent in {Path(item["source"]) for item in mounts}
                    and destination_path.parent.name.startswith(".asr-displaced-")):
                displaced_moves += 1
                if displaced_moves == 3:
                    raise OSError("simulated partial restoration failure")
            return real_replace(source, destination)
        with mock.patch.object(up.os, "replace", side_effect=fail_second_volume), mock.patch.object(
                up, "run", return_value=completed()):
            assert not up.restore_backup(
                backup, "sha256:" + "1" * 64, "1.0.0-beta.8.6.1")
        for mount in mounts:
            source = Path(mount["source"])
            assert (source / "sentinel.txt").read_text() == "pre-restore\n"
            assert (source / "new-file").read_text() == "retain on failed restore\n"

        for source, content in expected.items():
            path = Path(source)
            (path / "sentinel.txt").write_bytes(content)
            (path / "new-file").unlink()

        # Corrupt the last archive: no earlier volume may be erased.
        last_archive = backup / f"volume-{len(mounts)-1}.tar.gz"
        last_archive.write_bytes(b"invalid archive")
        with mock.patch.object(up, "run", return_value=completed()) as docker:
            assert not up.restore_backup(backup, "sha256:" + "1" * 64, "1.0.0-beta.8.6.1")
            docker.assert_not_called()
        for source, content in expected.items():
            assert (Path(source) / "sentinel.txt").read_bytes() == content

        # Provisioning/lifecycle operations must not overlap host replacement.
        writer_lock = up.GATE.parent / "allscan-reimagined-bridge-setup.lock"
        with writer_lock.open("a+") as writer:
            up.fcntl.flock(writer, up.fcntl.LOCK_EX | up.fcntl.LOCK_NB)
            try:
                with up.maintenance_writer_guard():
                    raise AssertionError("concurrent provisioning was not excluded")
            except up.UpdateError:
                pass
        with up.maintenance_writer_guard():
            pass

        # Interrupted jobs are recovered from the durable phase, not inferred
        # from a browser-visible status. Failure remains retryable and blocks queue.
        job = restart_failed["jobId"]
        assert up.active_jobs()
        with mock.patch.object(up, "profile", return_value=SimpleNamespace(web_container="asr-web")), mock.patch.object(
                up, "inspect", return_value={"Image": meta["imageId"]}), mock.patch.object(
                up, "run", return_value=completed()), mock.patch.object(up, "healthy", return_value=True):
            assert up.recover()["status"] == "restored"
            # Exactly one container action; the only other calls are read-only
            # unit-state checks for resolved jobs (clear_resolved_failed_units).
            calls = up.run.call_args_list
            assert calls[0] == mock.call(["/usr/bin/docker", "start", "asr-web"], timeout=120), calls
            assert all(c.args[0][:2] == ["/usr/bin/systemctl", "show"] for c in calls[1:]), calls
        assert not up.active_jobs()

        private_recovery_job = "20261124-120009-aabbccdd"
        echo_record = {"schema": 1, "unit": up.ECHOLINK_DOCKER_UNIT,
                       "wasActive": True, "files": {}, "markers": {}}
        private_recovery = {"phase": "prepared", "compose": meta,
                            "previousVersion": "1.0.0-beta.8.6.1",
                            "echoLinkAuthority": echo_record}
        with mock.patch.object(up, "inspect", return_value={"Image": meta["imageId"]}), mock.patch.object(
                up, "run", return_value=completed()), mock.patch.object(
                up, "healthy", return_value=True), mock.patch.object(
                up, "quiesce_echolink_before_rollback", return_value=True), mock.patch.object(
                up, "require_persistent_echolink_consumer"), mock.patch.object(
                up, "restore_echolink_authority") as restore_authority:
            assert up.recover_transaction(private_recovery_job, private_recovery)["status"] == "restored"
            restore_authority.assert_called_once_with(echo_record, "asr-web")
        # Interrupted rollback can recover the web without falsely reporting
        # success or re-arming a producer that failed closed.
        with mock.patch.object(up, "inspect", return_value={"Image": meta["imageId"]}), mock.patch.object(
                up, "run", return_value=completed()) as command, mock.patch.object(
                up, "healthy", return_value=True), mock.patch.object(
                up, "quiesce_echolink_before_rollback", return_value=False), mock.patch.object(
                up, "restore_echolink_authority") as restore_authority:
            try:
                up.recover_transaction(private_recovery_job, private_recovery)
            except up.UpdateError:
                command.assert_called_once_with(["/usr/bin/docker", "start", "asr-web"], timeout=120)
                restore_authority.assert_not_called()
                assert up.read_status(private_recovery_job)["manualInterventionRequired"]
            else:
                raise AssertionError("Failed authority reported as recovered")
        up.status(private_recovery_job, "failed", manualInterventionRequired=False)

        assert up.recover()["status"] == "nothing_to_recover"
        early_job = "20261124-120010-aabbccdd"
        up.status(early_job, "building")
        with mock.patch.object(up, "recover_transaction") as restore:
            try:
                up.recover(expected_job="20261124-120099-aabbccdd")
            except up.UpdateError:
                assert up.read_status(early_job)["state"] == "building"
                restore.assert_not_called()
            else:
                raise AssertionError("Unrelated coordinator recovery was accepted")
        assert up.recover(expected_job=early_job)["status"] == "not_needed"
        try:
            up.recover(expected_job=early_job)
        except up.UpdateError:
            pass
        else:
            raise AssertionError("Missing bound recovery was accepted")
        queued_job = "20261124-120011-aabbccdd"
        up.status(queued_job, "queued")
        with mock.patch.object(up, "run", return_value=completed(stdout="ActiveState=activating\nJob=123\n")):
            try:
                up.recover()
            except up.UpdateError:
                pass
            else:
                raise AssertionError("active queued job was canceled")
        with mock.patch.object(up, "run", return_value=completed(stdout="ActiveState=inactive\nJob=\n")):
            assert up.recover()["status"] == "not_needed"
        assert not up.active_jobs()

        # Older state without a journal must not be guessed safe or cleared.
        legacy_job = "20261124-120012-aabbccdd"
        legacy_status = up.status(legacy_job, "installing")
        legacy_status.pop("transactionSchema")
        (up.STATE / f"{legacy_job}.json").write_text(json.dumps(legacy_status))
        try:
            up.recover()
        except up.UpdateError:
            assert up.active_jobs()
        else:
            raise AssertionError("unverified interrupted legacy update accepted")
        up.status(legacy_job, "failed", manualInterventionRequired=False)
        # Existing release discovery can carry a narrow, non-authorizing
        # maintenance snapshot without new remote commands or raw diagnostics.
        with mock.patch.object(up, "maintenance_module", side_effect=OSError("missing")):
            assert up.maintenance_projection()["state"] == "unavailable"
        for original, expected_state in (("ready","idle"), ("busy","busy"),
                ("blocked","blocked"), ("recovery_required","recovery_required"),
                ("unsafe","unavailable")):
            candidate = SimpleNamespace(Coordinator=lambda: SimpleNamespace(
                status=lambda: {"state": original, "message": "private detail"}))
            with mock.patch.object(up,"maintenance_module",return_value=candidate):
                projection = up.maintenance_projection()
                assert projection["state"] == expected_state
                assert set(projection) == {"schema","node","state","observedEpoch"}

        # The explicit coordinator worker uses the actual backend functions
        # without introducing a broker capability or replacing legacy tests.
        core = load("coordinator_core", "asr-maintenance-coordinator.py")
        adapters = load("coordinator_adapters", "asr-maintenance-adapters.py")
        coordinator = core.Coordinator(root / "coordinator-integration")
        coordinator.initialize()
        coordinated_job = "20261216-031000-abcdef12"
        with mock.patch.object(up.os, "geteuid", return_value=1000):
            try:
                up.coordinated_worker(["run-coordinated-job", coordinated_job])
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Non-root coordinated worker accepted")
        # Mock euid only for the entry point; keep the journal ownership check
        # consistent with the actual fixture user's UID.
        core_fixture = SimpleNamespace(Coordinator=lambda: coordinator, Blocked=core.Blocked)
        proof = {"ok": True, "node": "641890", "jobId": coordinated_job,
                 "installedVersion": "1.0.0-beta.8.9.3", "sha256": "a" * 64,
                 **{key: True for key in ("healthVerified", "storageVerified",
                     "backupVerified", "echoLinkVerified", "configurationVerified")}}
        with mock.patch.object(up, "maintenance_module", side_effect=[core_fixture, adapters]), mock.patch.object(
                up.os, "geteuid", return_value=0), mock.patch.object(core, "_secure"), mock.patch.object(
                up, "read_status", return_value={"state": "queued", "offer": {"version": proof["installedVersion"], "sha256": proof["sha256"]}}), mock.patch.object(
                up, "profile", return_value=SimpleNamespace(web_container="allscan-reimagined-layered-allscan-1", asterisk_container="allstarlink3")), mock.patch.object(
                up, "native_updater", return_value=SimpleNamespace(validate_offer=lambda offer: offer)), mock.patch.object(
                up, "run_job", return_value=0) as worker, mock.patch.object(
                up, "public_completion_evidence", return_value=proof):
            assert up.coordinated_worker(["run-coordinated-job", coordinated_job]) == 0
            worker.assert_called_once_with(coordinated_job)
        assert coordinator.receipt(adapters.request_id("install", coordinated_job))["state"] == "succeeded"
        # The existing fixed systemd run-job route selects the coordinator
        # only after explicit host enrollment. No new browser capability.
        with mock.patch.object(up, "coordinator_enrolled", return_value=False), mock.patch.object(
                up, "run_job", return_value=0) as legacy, mock.patch.object(
                up, "coordinated_worker") as coordinated:
            assert up.dispatch_update_worker(coordinated_job) == 0
            legacy.assert_called_once_with(coordinated_job)
            coordinated.assert_not_called()
        with mock.patch.object(up, "coordinator_enrolled", return_value=True), mock.patch.object(
                up, "run_job") as legacy, mock.patch.object(
                up, "coordinated_worker", return_value=0) as coordinated:
            assert up.dispatch_update_worker(coordinated_job) == 0
            coordinated.assert_called_once_with(["run-coordinated-job", coordinated_job])
            legacy.assert_not_called()
        race_job = "20261216-031100-abcdef12"
        up.status(race_job, "queued")
        with mock.patch.object(up, "coordinator_enrolled", return_value=True), mock.patch.object(
                up, "coordinated_worker", side_effect=up.UpdateError("busy")):
            try:
                up.dispatch_update_worker(race_job)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Denied admission accepted")
        assert up.read_status(race_job)["state"] == "failed"
        assert up.read_status(race_job)["restoration"] == "not_needed"
        # Losing admission to the 15 s routine repair is retried, for updates
        # and rollbacks alike; a rollback that is never admitted keeps its
        # request and is recorded as not started.
        busy = up.UpdateError("Another maintenance operation is in progress.")
        for request in (None, {"sourceJob": "20261216-031000-abcdef12"}):
            up.status(race_job, "queued", **({"rollback": request} if request else {}))
            with mock.patch.object(up, "coordinator_enrolled", return_value=True), mock.patch.object(
                    up, "coordinated_worker", side_effect=[busy, busy, 0]) as worker, \
                    mock.patch.object(up.time, "sleep"):
                assert up.dispatch_update_worker(race_job) == 0
            assert worker.call_args.args[0] == ["run-coordinated-rollback" if request else "run-coordinated-job", race_job]
            assert worker.call_count == 3
        clock = iter([0, 5, 11, 12, 13])
        with mock.patch.object(up, "coordinator_enrolled", return_value=True), mock.patch.object(
                up, "coordinated_worker", side_effect=busy), mock.patch.object(up.time, "sleep"), \
                mock.patch.object(up.time, "monotonic", side_effect=lambda: next(clock)):
            try:
                up.dispatch_update_worker(race_job)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Never-admitted rollback accepted")
        denied = up.read_status(race_job)
        assert denied["state"] == "failed" and denied["restoration"] == "not_needed"
        assert denied["rollback"] == {"sourceJob": "20261216-031000-abcdef12"}
        assert denied["message"].startswith("Rollback was not admitted")
        # A transaction, hold, or changed status must never be rewritten as
        # a harmless denial. Existing recovery evidence remains intact.
        up.status(race_job, "installing")
        with mock.patch.object(up, "coordinator_enrolled", return_value=True), mock.patch.object(
                up, "coordinated_worker", side_effect=up.UpdateError("interrupted")):
            try:
                up.dispatch_update_worker(race_job)
            except up.UpdateError:
                pass
            else:
                raise AssertionError("Interrupted update accepted")
        assert up.read_status(race_job)["state"] == "installing"
        up.status(race_job, "failed", manualInterventionRequired=False)
        # A brief routine-repair "busy" is waited out; anything else refuses at once.
        states = iter(["busy", "busy", "ready"])
        with mock.patch.object(up, "maintenance_module", return_value=SimpleNamespace(
                Coordinator=lambda: SimpleNamespace(status=lambda: {"state": next(states)}))), \
                mock.patch.object(up.time, "sleep") as pause:
            up.require_coordinator_ready()
            assert pause.call_count == 2
        for state in ("busy", "blocked", "recovery_required", "unavailable"):
            with mock.patch.object(up, "maintenance_module", return_value=SimpleNamespace(
                    Coordinator=lambda: SimpleNamespace(status=lambda: {"state":state}))):
                try:
                    up.require_coordinator_ready(wait_seconds=0 if state == "busy" else 5)
                except up.UpdateError:
                    pass
                else:
                    raise AssertionError("Non-ready queue accepted")

        for command in ("run-coordinated-job", "recover-coordinated", "reboot-snapshot", "reboot-snapshot-public", "recover-coordinated-reboot"):
            try:
                broker.read_request(io.BytesIO(json.dumps({"schema":1,"update":command}).encode()))
            except broker.BrokerError:
                pass
            else:
                raise AssertionError("Coordinated root worker was exposed to broker")

        # Root-only recovery command is not a broker capability.
        try:
            broker.read_request(__import__("io").BytesIO(b'{"schema":1,"update":"recover-interrupted"}'))
        except broker.BrokerError:
            pass
        else:
            raise AssertionError("root-only recovery was exposed to the broker")

        # The broker rejects an otherwise valid update request from any UID
        # other than the installed web identity.
        request = broker.read_request(__import__("io").BytesIO(
            b'{"schema":1,"update":"queue"}'))
        helper = root / "asr-container-updater.py"
        helper.write_text("#!/bin/sh\n")
        helper.chmod(0o755)
        old = broker.load_backend, broker.peer_uid, broker.UPDATER
        broker.load_backend = lambda: SimpleNamespace(
            load_profile=lambda _path: SimpleNamespace(client_uid=33),
            validate_active_profile=lambda _profile: None)
        broker.peer_uid = lambda: 34
        broker.UPDATER = helper
        try:
            try:
                broker.execute(request, root / "profile")
            except broker.BrokerError as exc:
                assert "not authorized" in str(exc)
            else:
                raise AssertionError("unauthorized container update was accepted")
        finally:
            broker.load_backend, broker.peer_uid, broker.UPDATER = old

    api = (ROOT / "server/asr-api.php").read_text()
    ui = (ROOT / "src/components/UpdateAsrDialog.tsx").read_text()
    compose = (ROOT / "docker-compose.yml").read_text()
    assert "asr_require_admin();" in api and "asr_require_same_origin();" in api
    assert "ASR updates are managed outside this container." in api
    assert "hasUpdate && !externallyManaged" in ui
    assert "ASR_IMAGE" in compose and "ASR_UPDATE_MODE" in compose
    print("container updater self-test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
