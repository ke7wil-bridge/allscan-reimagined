#!/usr/bin/env python3
"""Test proposed trusted entry-point contracts; no real host commands."""
import importlib.util
import json
import datetime as dt
import contextlib
import hashlib
from types import SimpleNamespace
from unittest import mock
from pathlib import Path
import tempfile
import unittest
import uuid

def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

core = load("asr-maintenance-coordinator")
a = load("asr-maintenance-adapters")
b = load("asr-maintenance-backup-supervisor")
schedule = load("asr-maintenance-backup-schedule")
reboot = load("asr-maintenance-reboot-proof")
JOB = "20261216-031000-abcdef12"
SNAP = "a" * 64


class Backend:
    def __init__(self):
        self.state = "queued"
        self.runs = 0
        self.recoveries = 0
        self.valid = True
        self.exit_code = 0
        self.recovery_job = JOB

    def read_status(self, job):
        return {"state": self.state, "jobId": job}

    def run_job(self, job):
        self.runs += 1
        self.state = "complete" if self.exit_code == 0 else "installing"
        return self.exit_code

    def public_completion_evidence(self, job):
        return {"ok": self.valid, "node": "641890", "jobId": job,
                "installedVersion": "test", "sha256": SNAP,
                **{k: True for k in ("healthVerified", "storageVerified",
                     "backupVerified", "echoLinkVerified", "configurationVerified")}}

    def requires_recovery(self, status):
        return status["state"] == "installing"

    def recover(self, *, expected_job):
        self.recoveries += 1
        assert expected_job == JOB
        if self.recovery_job != expected_job:
            return {"ok": False}
        self.state = "failed"
        return {"ok": True, "jobId": expected_job, "status": "restored"}

    def active_jobs(self):
        return self.state == "installing"


class RollbackBackend(Backend):
    """Queued user rollback; failure fields as the updater writes them."""
    def __init__(self):
        super().__init__()
        self.failure = None
        self.proof = True

    def read_status(self, job):
        data = {"state": self.state, "jobId": job, "rollback": {"sourceJob": JOB}}
        if self.state == "failed":
            data.update(self.failure)
        return data

    def run_rollback(self, job):
        self.runs += 1
        if self.failure is None:
            self.state = "complete"
            return 0
        self.state = "failed"
        return 1

    def public_rollback_evidence(self, job):
        return {"ok": self.valid, "jobId": job, "healthVerified": True, "echoLinkVerified": True}

    def public_failure_evidence(self, job):
        if not self.proof:
            raise RuntimeError("producer not healthy")
        return {"ok": True, "jobId": job, "healthVerified": True}

    def active_jobs(self):
        return False


class AdapterTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = Path(t.name) / "state"
        self.c = core.Coordinator(self.path)
        self.c.initialize()
        self.backend = Backend()

    def backup_evidence(self):
        reference, invocation, boot = "a"*32, "b"*32, "c"*32
        unit=b.unit_name(reference)
        result={"reference":reference,"invocation":invocation,"snapshot_id":SNAP,
                "started_at":100,"checked_at":110,"ok":True,"status":"verified"}
        row={"_SYSTEMD_UNIT":unit,"_SYSTEMD_INVOCATION_ID":invocation,
             "_UID":"1000","_BOOT_ID":boot,"MESSAGE":b.PREFIX+json.dumps(result)}
        return reference,invocation,boot,unit,result,row

    def test_backup_journal_proof_bound_to_exact_worker(self):
        ref,inv,boot,unit,result,row=self.backup_evidence()
        self.assertEqual(b.read_receipt([row],ref,inv,unit,1000,boot,111),result)
        for changed in (dict(row,_UID="0"),dict(row,_BOOT_ID="d"*32),
                        dict(row,_SYSTEMD_INVOCATION_ID="d"*32),
                        dict(row,_SYSTEMD_UNIT=b.unit_name("d"*32)),
                        dict(row,MESSAGE=b.PREFIX+json.dumps(dict(result,reference="d"*32))),
                        dict(row,MESSAGE=b.PREFIX+json.dumps(dict(result,checked_at=112)))):
            self.assertIsNone(b.read_receipt([changed],ref,inv,unit,1000,boot,111))
        self.assertIsNone(b.read_receipt([row,row],ref,inv,unit,1000,boot,111))
        self.assertIsNone(b.read_receipt([row],ref,inv,unit,1000,boot,9000))

    def test_worker_cgroup_must_be_empty(self):
        ref,inv,boot,unit,result,row=self.backup_evidence()
        group=self.path.parent/"system.slice"/unit
        group.mkdir(parents=True)
        events=group/"cgroup.events"
        state={"ControlGroup":"/system.slice/"+unit,"Job":"","MainPID":"0","ControlPID":"0"}
        events.write_text("populated 1\n")
        self.assertFalse(b.worker_idle(unit,state,self.path.parent))
        events.write_text("populated 0\n")
        self.assertTrue(b.worker_idle(unit,state,self.path.parent))
        self.assertFalse(b.worker_idle(unit,dict(state,MainPID="42"),self.path.parent))
        self.assertFalse(b.worker_idle(unit,dict(state,Job="42"),self.path.parent))
        self.assertFalse(b.worker_idle(unit,dict(state,ControlGroup="/other"),self.path.parent))

    def test_fixed_backup_supervisor_holds_host_guard(self):
        ref,inv,boot,unit,result,row=self.backup_evidence()
        initial={"ActiveState":"inactive","SubState":"dead","InvocationID":"0"*32,
                 "User":"josh","FragmentPath":b.TEMPLATE,"DropInPaths":""}
        def start(*args,**kw):
            self.assertEqual(args,("/usr/bin/systemctl","start",unit))
            self.assertEqual(self.c.status()["state"],"busy")
            with self.assertRaises(core.Blocked):
                a.run_public_virtual_update(self.c,self.backend,JOB)
            return ""
        with mock.patch.object(b,"is_root",return_value=True),mock.patch.object(
                b,"properties",return_value=initial),mock.patch.object(
                b,"worker_idle",return_value=True),mock.patch.object(b,"run",side_effect=start) as call,mock.patch.object(
                b,"completed",return_value=result),mock.patch.object(b,"persist_completed") as persist,mock.patch.object(
                b,"cleanup_verified") as cleanup:
            self.assertEqual(b.supervise(self.c,a,ref)["status"],"verified")
            with self.assertRaises(core.Blocked):
                b.supervise(self.c,a,ref)
            self.assertEqual(call.call_count,1)
            persist.assert_called_once_with(ref,result)
            cleanup.assert_called_once_with(self.c,a,ref)
        self.assertEqual(self.c.receipt(a.request_id("backup",ref))["state"],"succeeded")

    def test_backup_wrong_template_is_never_started(self):
        initial={"ActiveState":"inactive","SubState":"dead","InvocationID":"0"*32,
                 "User":"root","FragmentPath":b.TEMPLATE,"DropInPaths":""}
        with mock.patch.object(b,"is_root",return_value=True),mock.patch.object(
                b,"properties",return_value=initial),mock.patch.object(b,"run") as start:
            with self.assertRaises(RuntimeError):
                b.supervise(self.c,a,"a"*32)
            start.assert_not_called()
        self.assertEqual(self.c.status()["state"],"ready")

    def test_backup_lost_ack_requires_proof_and_never_restarts(self):
        ref,inv,boot,unit,result,row=self.backup_evidence()
        initial={"ActiveState":"inactive","SubState":"dead","InvocationID":"0"*32,
                 "User":"josh","FragmentPath":b.TEMPLATE,"DropInPaths":""}
        # Once started, a successful worker remains active/exited.
        exited=dict(initial,ActiveState="active",SubState="exited")
        current=[initial]
        def submit(*args,**kw):
            current[0]=exited
            return ""
        with mock.patch.object(b,"is_root",return_value=True),mock.patch.object(
                b,"properties",side_effect=lambda _:current[0]),mock.patch.object(
                b,"worker_idle",return_value=True),mock.patch.object(b,"run",side_effect=submit) as start,mock.patch.object(
                b,"completed",return_value=None),mock.patch.object(b,"persisted_proof",return_value=None):
            with self.assertRaises(RuntimeError):
                b.supervise(self.c,a,ref)
            with self.assertRaises(core.Blocked):
                self.c.recover_verified({"backup":b.recover})
            self.assertEqual(start.call_count,1)
        with mock.patch.object(b,"completed",return_value=result),mock.patch.object(b,"run") as start, mock.patch.object(
                b,"persisted_proof",return_value=None),mock.patch.object(b,"persist_completed") as persist:
            self.assertEqual(self.c.recover_verified({"backup":b.recover}),"succeeded")
            start.assert_not_called()
            persist.assert_called_once_with(ref,result)

    def test_failed_backup_does_not_block_later_backups(self):
        initial={"ActiveState":"inactive","SubState":"dead","InvocationID":"0"*32,
                 "User":"josh","FragmentPath":b.TEMPLATE,"DropInPaths":""}
        failed=dict(initial,ActiveState="failed",SubState="failed")
        current=[initial]
        def submit(*args,**kw):
            current[0]=failed
            raise b.subprocess.CalledProcessError(1,args)
        with mock.patch.object(b,"is_root",return_value=True),mock.patch.object(
                b,"properties",side_effect=lambda _:current[0]),mock.patch.object(
                b,"worker_idle",return_value=True),mock.patch.object(b,"run",side_effect=submit):
            with self.assertRaises(b.subprocess.CalledProcessError):
                b.supervise(self.c,a,"a"*32)
        self.assertEqual(self.c.status()["state"],"ready")
        # Recorded as released, never as a success, and never replayed.
        self.assertEqual(self.c.receipt(a.request_id("backup","a"*32))["state"],"recovered")
        with self.assertRaises(core.Blocked):
            with self.c.admit("backup",a.request_id("backup","a"*32),reference="a"*32):
                pass

    def test_ended_or_live_interrupted_backup_release(self):
        ref="b"*32
        with self.c.admit("backup",a.request_id("backup",ref),reference=ref) as op:
            op.start()
        state={"ActiveState":"activating","InvocationID":"c"*32}
        with mock.patch.object(b,"properties",return_value=state),mock.patch.object(
                b,"worker_idle",return_value=False),mock.patch.object(
                b,"completed",return_value=None),mock.patch.object(b,"persisted_proof",return_value=None):
            b.release_ended(self.c,core.Blocked)
            self.assertEqual(self.c.status()["state"],"recovery_required")
        state["ActiveState"]="failed"
        with mock.patch.object(b,"properties",return_value=state),mock.patch.object(
                b,"worker_idle",return_value=True),mock.patch.object(
                b,"completed",return_value=None),mock.patch.object(b,"persisted_proof",return_value=None):
            b.release_ended(self.c,core.Blocked)
        self.assertEqual(self.c.status()["state"],"ready")
        self.assertEqual(self.c.receipt(a.request_id("backup",ref))["state"],"recovered")

    def test_manual_source_uses_separate_fixed_template(self):
        ref="manual-source-"+"a"*32
        self.assertEqual(b.unit_name(ref),"asr-maintenance-manual-source@"+ref+".service")
        self.assertEqual(b.template_for(ref),"/etc/systemd/system/asr-maintenance-manual-source@.service")
        with self.assertRaises(ValueError):
            b.unit_name("manual-source-invalid")
        with self.c.admit("install",a.request_id("install",JOB),reference=JOB):
            with mock.patch.object(b,"is_root",return_value=True),mock.patch.object(b,"run") as start:
                with self.assertRaises(core.Blocked):
                    b.supervise(self.c,a,ref)
                start.assert_not_called()

    def test_monitoring_notice_deferral_and_no_replay(self):
        now=dt.datetime(2026,12,16,11,5,tzinfo=dt.timezone.utc)
        notices=[]
        def publish(day,status,*,filename):
            notices.append((day,status,filename))
        calls=[]
        def worker(c,adapters,ref):
            calls.append(ref)
            with c.admit("backup",adapters.request_id("backup",ref),reference=ref) as op:
                op.start()
                op.finish_verified()
            return {"ok":True,"status":"verified"}
        def run():
            return b.run_monitoring(self.c,a,core.Blocked,"monitor-copy-",now,publish,worker)
        with self.c.admit("install",a.request_id("install",JOB),reference=JOB) as op:
            self.assertEqual(run()["status"],"deferred")
            self.assertEqual(calls,[])
            op.cancel_before_start()
        self.assertEqual(run()["status"],"verified")
        self.assertEqual(run()["status"],"verified")
        self.assertEqual(len(calls),1)
        self.assertEqual([x[1] for x in notices],["deferred","attempting","verified","verified"])
        self.assertTrue(all(x[2]=="monitoring-copy.json" for x in notices))

    def test_monitoring_daily_identity_and_fixed_template(self):
        now=dt.datetime(2026,12,16,12,tzinfo=dt.timezone.utc)
        copy=b.monitoring_reference("monitor-copy-",now)
        verify=b.monitoring_reference("monitor-verify-",now)
        self.assertNotEqual(copy,verify)
        self.assertEqual(copy,b.monitoring_reference("monitor-copy-",now+dt.timedelta(hours=1)))
        self.assertNotEqual(copy,b.monitoring_reference("monitor-copy-",now+dt.timedelta(days=1)))
        self.assertEqual(b.unit_name(copy),"asr-maintenance-monitoring-copy@"+copy+".service")
        self.assertEqual(b.template_for(verify),"/etc/systemd/system/asr-maintenance-monitoring-verify@.service")
        with self.assertRaises(ValueError):
            b.unit_name("monitor-copy-../../unsafe")
        initial={"ActiveState":"inactive","SubState":"dead","InvocationID":"0"*32,
                 "User":"josh","FragmentPath":b.TEMPLATE,"DropInPaths":""}
        with mock.patch.object(b,"is_root",return_value=True),mock.patch.object(
                b,"properties",return_value=initial),mock.patch.object(b,"run") as start:
            with self.assertRaises(RuntimeError):
                b.supervise(self.c,a,copy)
            start.assert_not_called()

    def test_backup_cross_boot_requires_root_proof_and_no_new_worker(self):
        ref,inv,boot,unit,result,row=self.backup_evidence()
        record={"schema":1,"boot":boot,"proof":result}
        state={"ActiveState":"inactive","InvocationID":"0"*32}
        with mock.patch.object(b,"persisted_proof",return_value=record),mock.patch.object(
                b,"current_boot",return_value="d"*32),mock.patch.object(b,"properties",return_value=state),mock.patch.object(
                b,"worker_idle",return_value=True) as idle,mock.patch.object(b,"completed") as completed,mock.patch.object(b,"run") as run:
            self.assertEqual(b.recover(ref),"succeeded")
            state["InvocationID"]="e"*32
            self.assertIsNone(b.recover(ref))
            state["InvocationID"]="0"*32
            state["ActiveState"]="active"
            self.assertIsNone(b.recover(ref))
            state["ActiveState"]="inactive"
            idle.return_value=False
            self.assertIsNone(b.recover(ref))
            completed.assert_not_called()
            run.assert_not_called()

    def test_cleanup_requires_exact_verified_terminal_invocation(self):
        ref,inv,boot,unit,result,row=self.backup_evidence()
        state={"ActiveState":"active","SubState":"exited","InvocationID":inv,
               "FragmentPath":b.TEMPLATE,"DropInPaths":"","User":"josh","Result":"success"}
        record={"schema":1,"boot":boot,"proof":result}
        with mock.patch.object(b,"persisted_proof",return_value=record),mock.patch.object(
                b,"current_boot",return_value=boot),mock.patch.object(b,"properties",return_value=state),mock.patch.object(
                b,"worker_idle",return_value=True),mock.patch.object(b,"run") as run:
            self.assertFalse(b.cleanup_verified(self.c,a,ref))
            with self.c.admit("backup",a.request_id("backup",ref),reference=ref) as op:
                op.start()
                op.finish_verified()
            state["InvocationID"]="d"*32
            self.assertFalse(b.cleanup_verified(self.c,a,ref))
            run.assert_not_called()
            state["InvocationID"]=inv
            self.assertTrue(b.cleanup_verified(self.c,a,ref))
            run.assert_called_once_with("/usr/bin/systemctl","stop",unit)

    def scheduled_time(self, minute, day=16):
        return dt.datetime(2026,12,day,3,minute,tzinfo=schedule.ZONE)

    def test_schedule_retries_only_unadmitted_slot(self):
        policy=schedule.Schedule(self.path.parent/"schedule")
        policy.initialize()
        calls=[]
        def supervisor(c, adapters, ref):
            calls.append(ref)
            with c.admit("backup",adapters.request_id("backup",ref),reference=ref) as op:
                op.start()
                op.finish_verified()
            return {"status":"verified"}
        def tick(minute, mode, day=16):
            return policy.tick(self.scheduled_time(minute,day),mode,self.c,a,core.Blocked,supervisor)["status"]
        self.assertEqual(tick(15,"retry"),"not_scheduled")
        with self.c.admit("install",str(uuid.uuid4())) as op:
            op.start()
            self.assertEqual(tick(0,"scheduled"),"deferred")
            self.assertEqual(tick(0,"scheduled"),"already_checked")
            self.assertEqual(tick(15,"retry"),"deferred")
            op.finish_verified()
        # Reopen the persisted scheduler across a simulated restart.
        policy=schedule.Schedule(policy.directory)
        self.assertEqual(tick(30,"retry"),"verified")
        self.assertEqual(tick(45,"retry"),"verified")
        self.assertEqual(calls,[schedule.reference_for("2026-12-16")])
        self.assertEqual(tick(15,"retry",17),"not_scheduled")
        self.assertEqual(tick(0,"scheduled",17),"verified")
        self.assertEqual(len(calls),2)

    def test_schedule_does_not_replay_interrupted_worker(self):
        policy=schedule.Schedule(self.path.parent/"schedule")
        policy.initialize()
        ref=schedule.reference_for("2026-12-16")
        def interrupted(c,adapters,reference):
            self.assertEqual(reference,ref)
            with c.admit("backup",adapters.request_id("backup",reference),reference=reference) as op:
                op.start()
                raise RuntimeError("interrupted worker")
        with self.assertRaises(RuntimeError):
            policy.tick(self.scheduled_time(0),"scheduled",self.c,a,core.Blocked,interrupted)
        self.assertEqual(policy.tick(self.scheduled_time(15),"retry",self.c,a,core.Blocked,self.fail)["status"],
                         "review_required")
        self.assertEqual(self.c.status()["state"],"recovery_required")

    def test_schedule_bounded_window_and_corruption(self):
        policy=schedule.Schedule(self.path.parent/"schedule")
        policy.initialize()
        with self.c.admit("install",str(uuid.uuid4())) as op:
            op.start()
            for minute,mode,result in ((0,"scheduled","deferred"),(15,"retry","deferred"),
                    (30,"retry","deferred"),(45,"retry","retry_window_exhausted"),
                    (50,"retry","outside_window")):
                self.assertEqual(policy.tick(self.scheduled_time(minute),mode,self.c,a,core.Blocked,self.fail)["status"],result)
            op.finish_verified()
        policy.state.write_text("invalid")
        with self.assertRaises(ValueError):
            policy.tick(self.scheduled_time(0,17),"scheduled",self.c,a,core.Blocked,self.fail)

    def test_schedule_notices_are_bound_to_slot(self):
        policy=schedule.Schedule(self.path.parent/"schedule")
        policy.initialize()
        notices=[]
        def notify(day,status):
            notices.append((day,status))
        def supervisor(c,adapters,ref):
            with c.admit("backup",adapters.request_id("backup",ref),reference=ref) as op:
                op.start()
                op.finish_verified()
            return {"status":"verified"}
        def tick(minute,mode):
            return policy.tick(self.scheduled_time(minute),mode,self.c,a,core.Blocked,supervisor,notify=notify)
        self.assertEqual(tick(15,"retry")["status"],"not_scheduled")
        self.assertEqual(notices,[])
        with self.c.admit("install",str(uuid.uuid4())) as op:
            op.start()
            self.assertEqual(tick(0,"scheduled")["status"],"deferred")
            op.finish_verified()
        self.assertEqual(tick(15,"retry")["status"],"verified")
        self.assertEqual(tick(30,"retry")["status"],"verified")
        self.assertEqual(notices,[("2026-12-16",status) for status in
                         ("deferred","attempting","verified","verified")])

    def test_notice_publication_restricts_schema_and_directory(self):
        import stat
        directory=self.path.parent/"notice"
        directory.mkdir()
        day="2026-12-16"
        stamp=int(self.scheduled_time(0).timestamp())
        with mock.patch.object(schedule.os,"geteuid",return_value=1000):
            with self.assertRaises(PermissionError):
                schedule.publish_notice(day,"verified",directory=directory,now=stamp)
        original=Path.lstat
        def trusted(path):
            st=original(path)
            return SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=0,
                                   st_nlink=st.st_nlink,st_size=st.st_size)
        with mock.patch.object(schedule.os,"geteuid",return_value=0),mock.patch.object(Path,"lstat",trusted):
            for invalid in (("2026-12-15","verified"),(day,"arbitrary")):
                with self.assertRaises(ValueError):
                    schedule.publish_notice(*invalid,directory=directory,now=stamp)
            schedule.publish_notice(day,"deferred",directory=directory,now=stamp)
            target=directory/"scheduled-backup.json"
            self.assertEqual(json.loads(target.read_text()),{"schema":1,"day":day,
                             "status":"deferred","observedEpoch":stamp})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode),0o644)
            schedule.publish_notice(day,"verified",directory=directory,now=stamp+60)
            self.assertEqual(json.loads(target.read_text())["status"],"verified")
            self.assertEqual(list(directory.iterdir()),[target])
        with mock.patch.object(schedule.os,"geteuid",return_value=0):
            with self.assertRaises(PermissionError):
                schedule.publish_notice(day,"verified",directory=directory,now=stamp)

    def test_notification_failure_after_completion_does_not_replay_backup(self):
        policy=schedule.Schedule(self.path.parent/"schedule")
        policy.initialize()
        calls=[]
        def supervisor(c,adapters,ref):
            calls.append(ref)
            with c.admit("backup",adapters.request_id("backup",ref),reference=ref) as op:
                op.start()
                op.finish_verified()
            return {"status":"verified"}
        def failing_notice(day,status):
            if status=="verified":
                raise OSError("notification unavailable")
        with self.assertRaises(OSError):
            policy.tick(self.scheduled_time(0),"scheduled",self.c,a,core.Blocked,supervisor,notify=failing_notice)
        notices=[]
        result=policy.tick(self.scheduled_time(15),"retry",self.c,a,core.Blocked,supervisor,
                           notify=lambda day,status:notices.append((day,status)))
        self.assertEqual(result["status"],"verified")
        self.assertEqual(len(calls),1)
        self.assertEqual(notices,[("2026-12-16","verified")])

    def test_recovery_scopes_never_clear_other_operation(self):
        rid=str(uuid.uuid4())
        with self.c.admit("reboot",rid,reference="boot"):
            pass
        self.assertEqual(self.c.recover_verified({"install":self.fail},only_kind="install"),"other_pending")
        self.assertEqual(self.c.receipt(rid)["state"],"prepared")
        self.assertEqual(self.c.recover_verified({},only_kind="reboot"),"aborted")
        rid=str(uuid.uuid4())
        with self.c.admit("backup",rid,reference="backup") as op:
            op.start()
        self.assertEqual(self.c.recover_verified({"install":self.fail},only_kind="install"),"other_pending")
        self.assertEqual(self.c.receipt(rid)["state"],"running")

    def test_reboot_snapshot_requires_unchanged_legacy_authority(self):
        container={"Id":"container","Image":"sha256:"+"a"*64,"State":{"Health":{"Status":"healthy"}}}
        echo={"UnitFileState":"disabled","ActiveState":"inactive"}
        digest=hashlib.sha256(b"1\n").hexdigest()
        def probe(argv,timeout):
            if argv[-2]=="sha256sum" or argv[-2]=="/usr/bin/sha256sum":
                return SimpleNamespace(returncode=0,stdout=digest+"  "+argv[-1])
            return SimpleNamespace(returncode=0,stdout="")
        backend=SimpleNamespace(guard=contextlib.nullcontext,active_jobs=lambda:False,
                profile=lambda:SimpleNamespace(web_container=reboot.WEB,asterisk_container=reboot.ASL),
                backend=lambda:SimpleNamespace(validate_active_profile=lambda profile:None),
                inspect=lambda name:container,installed_version=lambda name:"1.0.0-beta.8.9.3",
                VERSION_RE=__import__("re").compile(r"1\.0\.0-beta\.8\.9\.3"),
                systemd_properties=lambda unit:echo,ECHOLINK_DOCKER_UNIT="echo",run=probe)
        snapshot=reboot.snapshot(backend)
        self.assertEqual(snapshot["authority"],"legacy_stopped")
        self.assertEqual(snapshot["image"],container["Image"])
        self.assertEqual(set(snapshot["markers"]),set(reboot.MARKERS))
        echo.update(ActiveState="active",UnitFileState="enabled")
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend)
        echo.update(ActiveState="inactive",UnitFileState="disabled")
        backend.run=lambda *args,**kwargs:SimpleNamespace(returncode=1,stdout="")
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend)

    def test_public_authority_snapshot_requires_exact_reviewed_files_and_fresh_feed(self):
        import shutil
        unit="allscan-reimagined-echolink-docker-641890.service"
        source=Path(__file__).resolve().parents[1]
        directory=self.path.parent/"producer"
        directory.mkdir()
        for name,digest in reboot.PUBLIC_FILES.items():
            path=source/("ops/talker-authority" if name==unit else "scripts")/name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),digest)
            shutil.copyfile(path,directory/name)
        link=self.path.parent/"enabled"
        link.symlink_to(directory/unit)
        container={"Id":"container","Image":"sha256:"+"a"*64,"State":{"Health":{"Status":"healthy"}}}
        marker_digest=hashlib.sha256(b"1\n").hexdigest()
        markers={Path(path).name:marker_digest for path in reboot.MARKERS}
        host_markers=(directory/"enabled-marker",directory/"logging-marker")
        state={"UnitFileState":"enabled","ActiveState":"active","SubState":"running",
               "Result":"success","NRestarts":"0"}
        backend=SimpleNamespace(guard=contextlib.nullcontext,active_jobs=lambda:False,
                profile=lambda:SimpleNamespace(web_container=reboot.WEB,asterisk_container=reboot.ASL),
                backend=lambda:SimpleNamespace(validate_active_profile=lambda profile:None),
                inspect=lambda name:container,installed_version=lambda name:"1.0.0-beta.8.9.3",
                VERSION_RE=__import__("re").compile(r"1\.0\.0-beta\.8\.9\.3"),
                systemd_properties=lambda unit:state,ECHOLINK_DOCKER_UNIT=unit,
                require_public_boot_interlock=mock.Mock(),read_public_authority_hold=mock.Mock(return_value=None),
                approved_compose=lambda m:m,compose_metadata=lambda c:{},
                public_consumer_snapshot=lambda:markers,
                require_persistent_echolink_consumer=mock.Mock(),require_public_consumer_state=mock.Mock(),
                ECHOLINK_DOCKER_UNIT_PATH=directory/unit,ECHOLINK_DOCKER_DEST=directory,
                host_existing=lambda path:path.is_file(),ECHOLINK_HOST_MARKERS=host_markers,
                trusted_marker=lambda path:marker_digest,ECHOLINK_DOCKER_SERVICE_PATHS=(None,None,link),
                run=lambda *args,**kwargs:SimpleNamespace(returncode=0,stdout="feed"),
                fresh_echolink_feed=mock.Mock(return_value=True))
        proof=reboot.snapshot(backend,public_authority=True)
        self.assertEqual(proof["authority"],"public_active")
        self.assertEqual(proof["files"],reboot.PUBLIC_FILES)
        self.assertEqual(proof["consumerMarkers"],markers)
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend)  # old default veto is unchanged
        for key,value in (("UnitFileState","disabled"),("ActiveState","failed"),("NRestarts","1")):
            old=state[key]
            state[key]=value
            with self.assertRaises(RuntimeError):
                reboot.snapshot(backend,public_authority=True)
            state[key]=old
        backend.read_public_authority_hold.return_value={"hold":True}
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend,public_authority=True)
        backend.read_public_authority_hold.return_value=None
        backend.fresh_echolink_feed.return_value=False
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend,public_authority=True)
        backend.fresh_echolink_feed.return_value=True
        backend.require_persistent_echolink_consumer.side_effect=RuntimeError("unapproved bind")
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend,public_authority=True)
        backend.require_persistent_echolink_consumer.side_effect=None
        backend.require_public_boot_interlock.side_effect=RuntimeError("missing interlock")
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend,public_authority=True)
        backend.require_public_boot_interlock.side_effect=None
        (directory/unit).write_bytes(b"changed")
        with self.assertRaises(RuntimeError):
            reboot.snapshot(backend,public_authority=True)

    def test_public_reboot_recovery_never_accepts_legacy_or_changed_proof(self):
        old,current=str(uuid.uuid4()),str(uuid.uuid4())
        invocation="a"*32
        ref=invocation+":"+old
        proof={"schema":1,"authority":"public_active","image":"sha256:"+"a"*64}
        record={"requested_at":100,"boot_id":old,"invocation":invocation,
                "status":"requested","maintenanceProof":proof}
        with mock.patch.object(reboot,"snapshot",return_value=proof) as snapshot:
            self.assertEqual(reboot.verify(ref,current,a,None,reader=lambda:record,now=200,check=lambda:True),"succeeded")
            self.assertEqual(snapshot.call_args_list,[mock.call(None,public_authority=True)]*2)
        for changed in (dict(proof,authority="legacy_stopped"),dict(proof,image="sha256:"+"b"*64)):
            with mock.patch.object(reboot,"snapshot",return_value=changed):
                self.assertIsNone(reboot.verify(ref,current,a,None,reader=lambda:record,now=200,check=self.fail))

    def test_reboot_recovery_requires_exact_durable_record_and_proof(self):
        old,current=str(uuid.uuid4()),str(uuid.uuid4())
        invocation="a"*32
        ref=invocation+":"+old
        proof={"schema":1,"authority":"legacy_stopped","image":"sha256:"+"a"*64}
        record={"requested_at":100,"boot_id":old,"invocation":invocation,
                "status":"requested","maintenanceProof":proof}
        with mock.patch.object(reboot,"snapshot",return_value=proof):
            self.assertEqual(reboot.verify(ref,current,a,None,reader=lambda:record,now=200,check=lambda:True),"succeeded")
            self.assertIsNone(reboot.verify(ref,old,a,None,reader=lambda:record,now=200,check=self.fail))
            self.assertIsNone(reboot.verify(ref,current,a,None,reader=lambda:record,now=200,check=lambda:False))
            for changed in (dict(record,invocation="b"*32),dict(record,status="failed"),
                            dict(record,boot_id=current),dict(record,maintenanceProof={}),
                            dict(record,requested_at=201)):
                self.assertIsNone(reboot.verify(ref,current,a,None,reader=lambda:changed,now=200,check=self.fail))
        with mock.patch.object(reboot,"snapshot",side_effect=[proof,{}]):
            self.assertIsNone(reboot.verify(ref,current,a,None,reader=lambda:record,now=200,check=lambda:True))

    def test_update_proof_and_replay(self):
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 0)
        rid = a.request_id("install", JOB)
        self.assertEqual(self.c.receipt(rid)["state"], "succeeded")
        with self.assertRaises(core.Blocked):
            a.run_public_virtual_update(self.c, self.backend, JOB)
        self.assertEqual(self.backend.runs, 1)

    def test_backup_first_blocks_update(self):
        def execute():
            with self.assertRaises(core.Blocked):
                a.run_public_virtual_update(self.c, self.backend, JOB)
            return {"ok": True, "status": "verified", "snapshot_id": SNAP}
        a.run_verified_backup(self.c, "scheduled-20261216", execute, lambda ref, result: SNAP)
        self.assertEqual(self.backend.runs, 0)
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 0)

    def test_update_first_blocks_backup_and_reboot(self):
        orig = self.backend.run_job
        def run(job):
            with self.assertRaises(core.Blocked):
                a.run_verified_backup(self.c, "scheduled-20261216", self.fail, self.fail)
            with self.assertRaises(core.Blocked):
                a.run_scheduled_reboot(self.c, "weekly", str(uuid.uuid4()), self.fail, self.fail)
            return orig(job)
        self.backend.run_job = run
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 0)

    def test_lost_completion_proof_recovers_without_replay(self):
        self.backend.valid = False
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 1)
        handlers = {"install": lambda job: a.recover_public_virtual_update(self.backend, job)}
        restarted = core.Coordinator(self.path)
        with self.assertRaises(core.Blocked):
            restarted.recover_verified(handlers)
        self.backend.valid = True
        self.assertEqual(restarted.recover_verified(handlers), "succeeded")
        self.assertEqual(self.backend.runs, 1)

    def test_failed_update_recovers_exact_job_only(self):
        self.backend.exit_code = 1
        self.assertEqual(a.run_public_virtual_update(self.c, self.backend, JOB), 1)
        handlers = {"install": lambda job: a.recover_public_virtual_update(self.backend, job)}
        self.backend.recovery_job = "other"
        with self.assertRaises(core.Blocked):
            self.c.recover_verified(handlers)
        self.assertEqual(self.c.status()["state"], "recovery_required")
        self.backend.recovery_job = JOB
        self.assertEqual(self.c.recover_verified(handlers), "recovered")
        self.assertEqual(self.c.receipt(a.request_id("install", JOB))["state"], "recovered")
        self.assertEqual(self.backend.runs, 1)
        a.run_verified_backup(self.c, "after-recovery",
                              lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP},
                              lambda ref, result: SNAP)

    def test_public_rollback_proof_and_no_replay(self):
        backend = RollbackBackend()
        self.assertEqual(a.run_public_virtual_rollback(self.c, backend, JOB), 0)
        self.assertEqual(self.c.receipt(a.request_id("install", JOB))["state"], "succeeded")
        self.assertEqual(self.c.status()["state"], "ready")
        with self.assertRaises(core.Blocked):
            a.run_public_virtual_rollback(self.c, backend, JOB)
        self.assertEqual(backend.runs, 1)

    def test_refused_or_self_recovered_job_clears_only_on_fresh_proof(self):
        for failure in ({"manualInterventionRequired": False, "restoration": "not_needed"},
                        {"manualInterventionRequired": False, "restoration": "succeeded"}):
            with self.subTest(failure=failure):
                t = tempfile.TemporaryDirectory()
                self.addCleanup(t.cleanup)
                c = core.Coordinator(Path(t.name) / "state")
                c.initialize()
                backend = RollbackBackend()
                backend.failure = failure
                self.assertEqual(a.run_public_virtual_rollback(c, backend, JOB), 1)
                self.assertEqual(c.status()["state"], "recovery_required")
                handlers = {"install": lambda job: a.recover_public_virtual_update(backend, job)}
                backend.proof = False
                with self.assertRaises(core.Blocked):
                    c.recover_verified(handlers)
                self.assertEqual(c.status()["state"], "recovery_required")
                backend.proof = True
                self.assertEqual(c.recover_verified(handlers), "recovered")
                self.assertEqual(c.status()["state"], "ready")
                self.assertEqual((backend.runs, backend.recoveries), (1, 0))

    def test_failed_job_needing_attention_is_never_cleared_by_failure_proof(self):
        backend = RollbackBackend()
        backend.failure = {"manualInterventionRequired": True, "restoration": "failed"}
        backend.public_failure_evidence = self.fail
        backend.requires_recovery = lambda status: True
        backend.recovery_job = "other"
        self.assertEqual(a.run_public_virtual_rollback(self.c, backend, JOB), 1)
        handlers = {"install": lambda job: a.recover_public_virtual_update(backend, job)}
        with self.assertRaises(core.Blocked):
            self.c.recover_verified(handlers)
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_invalid_backup_proof_blocks_and_preserves_reference(self):
        with self.assertRaises(RuntimeError):
            a.run_verified_backup(self.c, "scheduled-20261216",
                                  lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP},
                                  lambda ref, result: False)
        self.assertEqual(self.c.status()["operation"], "backup")
        self.assertEqual(self.c.receipt(a.request_id("backup", "scheduled-20261216"))["reference"],
                         "scheduled-20261216")
        with self.assertRaises(core.Blocked):
            self.c.recover_verified({"install": self.fail})
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_short_backup_id_must_resolve_to_matching_full_id(self):
        a.run_verified_backup(self.c, "short-good",
            lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP[:8]},
            lambda ref, result: SNAP)
        with self.assertRaises(RuntimeError):
            a.run_verified_backup(self.c, "short-bad",
                lambda: {"ok": True, "status": "verified", "snapshot_id": SNAP[:8]},
                lambda ref, result: "b" * 64)
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_reboot_deferred_and_changed_boot_verified(self):
        previous, current = str(uuid.uuid4()), str(uuid.uuid4())
        self.assertEqual(a.run_scheduled_reboot(self.c, "weekly-deferred", previous,
                                               lambda: ["Radio busy"], self.fail)["status"], "deferred")
        self.assertEqual(self.c.status()["state"], "ready")
        self.assertEqual(a.run_scheduled_reboot(self.c, "weekly-next", previous,
                                               lambda: [], lambda: None)["status"], "requested")
        self.assertEqual(self.c.status()["state"], "recovery_required")
        for boot, health in ((previous, True), (current, False)):
            with self.assertRaises(core.Blocked):
                self.c.recover_verified({"reboot": lambda ref: a.recover_reboot(
                    ref, boot, lambda *args: health)})
        self.assertEqual(self.c.recover_verified({"reboot": lambda ref: a.recover_reboot(
            ref, current, lambda *args: True)}), "succeeded")
        self.assertEqual(self.c.status()["state"], "ready")

    def test_recovery_handler_failure_never_clears(self):
        with self.c.admit("backup", str(uuid.uuid4()), reference="exact") as op:
            op.start()
        def bad(ref):
            raise OSError("unavailable")
        with self.assertRaises(core.Blocked):
            self.c.recover_verified({"backup": bad})
        self.assertEqual(self.c.status()["state"], "recovery_required")

    def test_recovery_holds_exclusion_and_is_idempotent(self):
        rid = str(uuid.uuid4())
        with self.c.admit("backup", rid, reference="exact") as op:
            op.start()
        def recover(ref):
            self.assertEqual(ref, "exact")
            self.assertEqual(self.c.status()["state"], "busy")
            with self.assertRaises(core.Blocked):
                with self.c.admit("install", str(uuid.uuid4())):
                    self.fail("overlap")
            return "recovered"
        self.assertEqual(self.c.recover_verified({"backup": recover}), "recovered")
        self.assertEqual(self.c.recover_verified({"backup": self.fail}), "nothing_pending")
        self.assertEqual(self.c.receipt(rid)["state"], "recovered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
