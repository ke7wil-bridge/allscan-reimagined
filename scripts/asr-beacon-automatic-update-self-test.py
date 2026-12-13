import hashlib
import fcntl
import importlib.util
import json
import stat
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


class Tests(unittest.TestCase):
    def approval(self, sha):
        return {"schema": 1, "arch": "amd64", "sha256": sha,
                "version": "1.1.12", "binary_swap_reviewed": True,
                "release_notes_reviewed": True,
                "requires_asterisk_restart": False,
                "requires_configuration_change": False}

    def check(self, sha, now):
        return {"status": "artifact_changed", "automatic_install": False,
                "checked_at": now.isoformat(), "installed_sha256": hashlib.sha256(b"old").hexdigest(),
                "upstream_sha256": sha}

    def test_exact_compatibility_and_transaction(self):
        now = datetime.now(timezone.utc)
        sha = hashlib.sha256(b"new").hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); binary = root / "beacon"; state = root / "state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            runtime = Runtime(binary)
            result = a.execute(self.check(sha, now), self.approval(sha), binary,
                               state, runtime, lambda: True,
                               fetch=lambda path, arch: path.write_bytes(b"new"), now=now)
            self.assertEqual(result[0], "updated")
            self.assertEqual(binary.read_bytes(), b"new")

    def test_fail_closed_gates(self):
        now = datetime.now(timezone.utc)
        sha = hashlib.sha256(b"new").hexdigest()
        base = self.check(sha, now)
        for name, record, approval, permit, expected in (
            ("stale", dict(base, checked_at=(now-timedelta(hours=27)).isoformat()), self.approval(sha), True, "no_candidate"),
            ("not reviewed", base, dict(self.approval(sha), release_notes_reviewed=False), True, "release_review_required"),
            ("restart", base, dict(self.approval(sha), requires_asterisk_restart=True), True, "release_review_required"),
            ("no admission", base, self.approval(sha), False, "maintenance_blocked")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); binary=root/"beacon"; state=root/"state"
                binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
                result=a.execute(record,approval,binary,state,Runtime(binary),lambda:permit,
                                 fetch=lambda p,arch:p.write_bytes(b"new"),now=now)
                self.assertEqual(result[0],expected)
                self.assertEqual(binary.read_bytes(),b"old")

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
            self.assertEqual(a.execute(record,self.approval(sha),binary,state,runtime,lambda:True,now=now)[0],"no_candidate")
            self.assertFalse(runtime.calls)

    def test_recovery_without_offer(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); binary=root/"beacon"; state=root/"state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            (state/"pending.json").touch()
            with patch.object(a.UPDATER,"recover",return_value="reconciled_old") as recovery:
                result=a.execute({}, {}, binary, state, Runtime(binary), lambda:False)
                self.assertEqual(result[0],"recovered_old")
                recovery.assert_called_once()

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
