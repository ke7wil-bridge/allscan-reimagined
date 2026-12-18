import hashlib
import fcntl
import importlib.util
import json
import stat
import subprocess
import os
from types import SimpleNamespace
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "automatic", Path(__file__).with_name("asr-beacon-automatic-update.py"))
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


class Runtime:
    def __init__(self, binary, verify=True):
        self.binary = binary
        self.verify_result = verify
        self.calls = []
    def snapshot(self):
        return {"version": "1.1.11", "pid": 1, "asterisk_pid": 2,
                "room": "fixture", "target": "1006", "tx": False}
    def stop(self): self.calls.append("stop")
    def start(self): self.calls.append("start")
    def verify(self, old, version):
        self.calls.append(version)
        return self.verify_result
    def verify_upgrade(self, old):
        self.calls.append("verify_upgrade")
        return self.verify_result


def vendor(binary, payload=b"new"):
    """Fake keyless vendor update: the staged artifact installs itself."""
    def update(stage):
        binary.write_bytes(payload)
    return update


class Tests(unittest.TestCase):
    def check(self, sha, now):
        return {"status": "artifact_changed", "automatic_install": False,
                "checked_at": now.isoformat(), "installed_sha256": hashlib.sha256(b"old").hexdigest(),
                "upstream_sha256": sha}

    def test_keyless_vendor_transaction(self):
        now = datetime.now(timezone.utc)
        sha = hashlib.sha256(b"new").hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); binary = root / "beacon"; state = root / "state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            runtime = Runtime(binary)
            ran = []
            def update(stage):
                ran.append(stage.read_bytes())
                binary.write_bytes(b"new")
            result = a.execute(self.check(sha, now), binary, state, runtime, lambda: True,
                               fetch=lambda path, arch: path.write_bytes(b"new"),
                               update=update, now=now)
            self.assertEqual(result[0], "updated")
            self.assertEqual(ran, [b"new"])
            self.assertEqual(binary.read_bytes(), b"new")
            self.assertFalse((state / "pending.json").exists())

    def test_fail_closed_gates(self):
        now = datetime.now(timezone.utc)
        sha = hashlib.sha256(b"new").hexdigest()
        base = self.check(sha, now)
        for name, record, permit, payload, expected in (
            ("stale", dict(base, checked_at=(now-timedelta(hours=27)).isoformat()), True, b"new", "no_candidate"),
            ("no admission", base, False, b"new", "maintenance_blocked"),
            ("bad download", base, True, b"wrong", "checksum_failed")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); binary=root/"beacon"; state=root/"state"
                binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
                ran=[]
                result=a.execute(record,binary,state,Runtime(binary),lambda:permit,
                                 fetch=lambda p,arch:p.write_bytes(payload),
                                 update=lambda stage: ran.append(stage),now=now)
                self.assertEqual(result[0],expected)
                self.assertEqual(ran,[])
                self.assertEqual(binary.read_bytes(),b"old")

    def test_vendor_failure_rolls_back_and_defers(self):
        now = datetime.now(timezone.utc)
        sha = hashlib.sha256(b"new").hexdigest()
        for name, update in (
            ("nonzero exit", lambda stage: (_ for _ in ()).throw(subprocess.CalledProcessError(1, "update"))),
            ("wrong artifact", None)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); binary=root/"beacon"; state=root/"state"
                binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
                runtime=Runtime(binary)
                result=a.execute(self.check(sha,now),binary,state,runtime,lambda:True,
                                 fetch=lambda p,arch:p.write_bytes(b"new"),
                                 update=update or vendor(binary,b"other"),now=now)
                self.assertEqual(result[0],"rolled_back")
                self.assertEqual(binary.read_bytes(),b"old")
                self.assertFalse((state/"pending.json").exists())
                again=a.execute(self.check(sha,now),binary,state,runtime,lambda:True,
                                fetch=lambda p,arch:self.fail("retried too soon"),now=now)
                self.assertEqual(again[0],"retry_deferred")

    def test_coordinated_beacon_exact_update_and_contention(self):
        import runpy
        import uuid
        core=runpy.run_path(str(Path(__file__).with_name("asr-maintenance-coordinator.py")))
        now=datetime.now(timezone.utc)
        sha=hashlib.sha256(b"new").hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); binary=root/"beacon"; state=root/"state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            c=core["Coordinator"](root/"journal"); c.initialize()
            runtime=Runtime(binary)
            def fetch(path,arch):
                self.assertEqual(c.status()["state"],"busy")
                path.write_bytes(b"new")
            def invoke(record=None):
                return a.coordinated_execute(c,core["Blocked"],
                    self.check(sha,now) if record is None else record,binary,state,
                    runtime,lambda:True,fetch=fetch,update=vendor(binary),now=now)
            self.assertEqual(invoke({})[0],"no_candidate")
            with c._guard(), c._connect(read_only=True) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM operations").fetchone()[0],0)
            with c.admit("backup",str(uuid.uuid4())) as op:
                op.start()
                self.assertEqual(invoke()[0],"maintenance_blocked")
                self.assertEqual(runtime.calls,[])
                op.finish_verified()
            self.assertEqual(invoke()[0],"updated")
            self.assertEqual(c.status()["state"],"ready")
            self.assertEqual(binary.read_bytes(),b"new")

    def test_coordinated_beacon_unverified_swap_retains_receipt(self):
        import runpy
        core=runpy.run_path(str(Path(__file__).with_name("asr-maintenance-coordinator.py")))
        now=datetime.now(timezone.utc)
        sha=hashlib.sha256(b"new").hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); binary=root/"beacon"; state=root/"state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            c=core["Coordinator"](root/"journal"); c.initialize()
            runtime=Runtime(binary,verify=False)
            result=a.coordinated_execute(c,core["Blocked"],self.check(sha,now),
                binary,state,runtime,lambda:True,
                fetch=lambda path,arch:path.write_bytes(b"new"),update=vendor(binary),now=now)
            self.assertEqual(result[0],"recovery_required")
            self.assertTrue((state/"pending.json").exists())
            self.assertEqual(c.status()["state"],"recovery_required")
            self.assertEqual(c.status()["operation"],"system_maintenance")

    def test_lifecycle_lock_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"install.lock"
            with path.open("w") as lock:
                fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
                with patch.object(a,"INSTALL_LOCK",path), patch.object(a,"bridge_lifecycle_execute") as bridge:
                    self.assertEqual(a.lifecycle_execute(),("busy",None,None))
                    bridge.assert_not_called()

    def test_discovery_must_match_installed(self):
        now=datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); binary=root/"beacon"; state=root/"state"
            binary.write_bytes(b"other"); binary.chmod(0o755); state.mkdir(mode=0o700)
            sha=hashlib.sha256(b"new").hexdigest()
            record=self.check(sha,now)
            runtime=Runtime(binary)
            self.assertEqual(a.execute(record,binary,state,runtime,lambda:True,now=now)[0],"no_candidate")
            self.assertFalse(runtime.calls)

    def test_recovery_without_offer(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); binary=root/"beacon"; state=root/"state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            (state/"pending.json").touch()
            with patch.object(a.UPDATER,"recover",return_value="reconciled_old") as recovery:
                result=a.execute({}, binary, state, Runtime(binary), lambda:False)
                self.assertEqual(result[0],"recovered_old")
                recovery.assert_called_once()

    def test_recovery_receipt_digest(self):
        digest="a"*64
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with patch.object(a, "STATE", root), patch.object(a.UPDATER,"read_pending",return_value={"new_sha256":digest}), patch.object(a,"lifecycle_execute",return_value=("recovered_old",None,None)), patch.object(a,"write_result") as result:
                self.assertEqual(a.main([]),0)
                result.assert_called_once_with("recovered_old",offer=None,version=None,sha256=digest)
            with patch.dict(os.environ,{"INVOCATION_ID":"b"*32}):
                row=a.write_result("recovered_old",root/"result.json",sha256=digest)
            self.assertEqual(row["invocation_id"],"b"*32)
            self.assertEqual(json.loads((root/"result.json").read_text())["invocation_id"],"b"*32)
            self.assertEqual(row["sha256"],digest)
            self.assertNotIn("sha256",a.write_result("recovery_required",root/"result.json",sha256="invalid"))

    def test_discovery_and_guarded_evaluation_share_daytime_cadence(self):
        units=Path(__file__).resolve().parent/"systemd"
        for stem in ("allscan-reimagined-beacon-update-check",
                     "allscan-reimagined-beacon-runtime-update"):
            timer=(units/(stem+".timer")).read_text()
            self.assertIn("OnCalendar=*-*-* *:00/5:00",timer)
            self.assertIn("Persistent=false",timer)
        service=(units/"allscan-reimagined-beacon-runtime-update.service").read_text()
        for relationship in ("After=", "Wants="):
            self.assertTrue(any(line.startswith(relationship) and
                                "allscan-reimagined-beacon-update-check.service" in line
                                for line in service.splitlines()))

    def test_default_timer_policy(self):
        # Exercise the actual reapply block with a disposable filesystem and
        # fake systemd. Never create host units or call real systemctl.
        source=(Path(__file__).resolve().parent/"asr-reapply.sh").read_text()
        block=source[source.index("# Beacon daily discovery and guarded update"):source.index("cat > /etc/systemd/system/allscan-reimagined-rollback@.service")]
        for scenario in ("fresh","existing-disabled","explicit-optout","masked","neto-disabled","rollback"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); units=root/"units"; units.mkdir()
                master=root/"master"; (master/"scripts/systemd").mkdir(parents=True)
                (master/"scripts/asr-beacon-update-check.py").touch()
                for stem in ("allscan-reimagined-beacon-update-check","allscan-reimagined-beacon-runtime-update"):
                    for suffix in (".service",".timer"):
                        (master/"scripts/systemd"/(stem+suffix)).write_text("fixture")
                    if scenario=="existing-disabled":
                        (units/(stem+".timer")).touch()
                    if scenario=="masked":
                        (units/(stem+".timer")).symlink_to("/dev/null")
                (master/"scripts/systemd/asr-beacon-update-check.sysusers.conf").touch()
                (master/"scripts/systemd/allscan-reimagined-beacon-update-notify.service").write_text("fixture")
                binary=root/"beacon-link";binary.touch();binary.chmod(0o755)
                log=root/"calls"
                if scenario=="neto-disabled":
                    (units/"netoholics-beacon-runtime-update.timer").touch()
                optout=root/"beacon-automatic-updates.disabled"
                if scenario=="explicit-optout": optout.touch()
                shell=block.replace("/etc/systemd/system",str(units)).replace("/etc/sysusers.d",str(root/"sysusers")).replace("/etc/allscan-reimagined/beacon-automatic-updates.disabled",str(optout)).replace("/usr/local/bin/beacon-link",str(binary))
                preamble="""
systemctl() {
  printf '%s\n' "$*" >> "$LOG"
  if [ "$1" = show ]; then
    local name="${@: -1}"
    if [ -L "$UNITS/$name" ]; then echo masked
    elif [ -e "$UNITS/$name" ]; then echo loaded
    else echo not-found; return 1
    fi
  fi
}
install() {
  if [ "$1" = -d ]; then mkdir -p "${@: -1}"
  else local source="${@: -2:1}"; cp "$source" "${@: -1}"
  fi
}
systemd-sysusers() { :; }
"""
                subprocess.run(["bash","-euc",preamble+shell],check=True,env={**os.environ,"MASTER_DIR":str(master),"ROLLBACK_MODE":"1" if scenario=="rollback" else "0","LOG":str(log),"UNITS":str(units)})
                enabled=[line for line in log.read_text().splitlines() if line.startswith("enable --now ")]
                self.assertEqual(len(enabled),2 if scenario in ("fresh","existing-disabled") else (1 if scenario=="explicit-optout" else 0))
                if scenario=="masked":
                    self.assertTrue(all(p.is_symlink() for p in units.glob("*.timer")))
                if scenario=="neto-disabled":
                    self.assertFalse(list(units.glob("allscan-reimagined-*.timer")))

    def test_admission_contract(self):
        now=datetime.now(timezone.utc)
        digest="a"*64
        good={"schema":2,"action":"beacon-binary-update","authorized":True,"sha256":digest,
              "continuous_quiet_verified":True,"scheduled_net_clear":True,
              "backup_clear":True,"other_maintenance_clear":True,
              "checked_at":now.isoformat()}
        completed=type("Completed",(),{"stdout":json.dumps(good)})()
        with patch.object(a.subprocess,"run",return_value=completed), \
             patch.object(Path,"lstat",return_value=SimpleNamespace(st_mode=stat.S_IFREG|0o755,st_uid=0)):
            self.assertTrue(a.admission(digest,now=now))
            self.assertEqual(a.subprocess.run.call_args.args[0][-1],digest)
            completed.stdout=json.dumps(dict(good,sha256="b"*64))
            self.assertFalse(a.admission(digest,now=now))
            completed.stdout=json.dumps(dict(good,schema=1))
            self.assertFalse(a.admission(digest,now=now))
            completed.stdout=json.dumps(dict(good,continuous_quiet_verified=False))
            self.assertFalse(a.admission(digest,now=now))


if __name__ == "__main__":
    unittest.main()
