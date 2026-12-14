import hashlib
import json
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("updater", Path(__file__).with_name("asr-beacon-runtime-update.py"))
u = importlib.util.module_from_spec(spec)
spec.loader.exec_module(u)

class Fake:
    def __init__(self, verify=(True,)):
        self.calls = []
        self.results = iter(verify)
    def snapshot(self):
        return dict(version="1.1.11", pid=1, asterisk_pid=2, room="fixture", target="1006", tx=False)
    def stop(self): self.calls.append("stop")
    def start(self): self.calls.append("start")
    def verify(self, old, version):
        self.calls.append(version)
        return next(self.results)

class Tests(unittest.TestCase):
    def test_transaction(self):
        for outcome, verify, permit, payload, review in (
            ("updated", (True,), True, b"new", True),
            ("rolled_back", (False, True), True, b"new", True),
            ("recovery_required", (False, False), True, b"new", True),
            ("maintenance_blocked", (), False, b"new", True),
            ("checksum_failed", (), True, b"wrong", True),
            ("release_review_required", (), True, b"new", False)):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                binary, state = root/"beacon", root/"state"
                binary.write_bytes(b"old")
                binary.chmod(0o755)
                state.mkdir(mode=0o700)
                sha = hashlib.sha256(b"new").hexdigest()
                approved = dict(arch="amd64", sha256=sha, version="1.1.12", binary_swap_reviewed=review)
                r = Fake(verify)
                result = u.apply(binary, state, "amd64", sha, "1.1.12", approved,
                                 lambda: permit, r, lambda p,a: p.write_bytes(payload))
                self.assertEqual(result, outcome)
                self.assertEqual(binary.read_bytes(), b"new" if outcome=="updated" else b"old")
                self.assertEqual((state/"pending.json").exists(), outcome=="recovery_required")
                if outcome in ("maintenance_blocked", "checksum_failed", "release_review_required"):
                    self.assertEqual(r.calls, [])
    def test_interrupted_recovery(self):
        for case, current, service, tx, permit, expected in (
            ("old intact", b"old", "active", True, False, "reconciled_old"),
            ("stopped before replacement", b"old", "inactive", False, True, "rolled_back"),
            ("stopped after replacement", b"new", "inactive", False, True, "rolled_back"),
            ("new connected", b"new", "active", False, True, "rolled_back"),
            ("active traffic", b"new", "active", True, True, "recovery_required"),
            ("no admission", b"new", "active", False, False, "maintenance_blocked"),
            ("unknown binary", b"other", "inactive", False, True, "recovery_required"),
            ("transition", b"new", "activating", False, True, "recovery_required"),
            ("bad backup", b"new", "inactive", False, True, "recovery_required"),
            ("bad marker", b"new", "inactive", False, True, "recovery_required")):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as d:
                root=Path(d); binary=root/"beacon"; state=root/"state"
                binary.write_bytes(current); binary.chmod(0o755); state.mkdir(mode=0o700)
                backup=state/"beacon-link.prev"; backup.write_bytes(b"bad" if case=="bad backup" else b"old")
                backup.chmod(0o700)
                record=dict(schema=2, old_sha256=hashlib.sha256(b"old").hexdigest(),
                            new_sha256=hashlib.sha256(b"new").hexdigest(),
                            old_version="1.1.11",new_version="1.1.12",
                            transport_fingerprint=u.baseline_fingerprint(dict(room="fixture",target="1006")))
                marker=state/"pending.json"
                marker.write_text(json.dumps(record) if case!="bad marker" else "{")
                marker.chmod(0o600)
                class Recovery:
                    def __init__(self):
                        self.state=service; self.calls=[]
                    def snapshot(self):
                        if self.state!="active": raise ValueError("not running")
                        return dict(version="1.1.11" if binary.read_bytes()==b"old" else "1.1.12",
                                    pid=1,asterisk_pid=2,room="fixture",target="1006",
                                    tx=tx if not self.calls else False)
                    def asterisk_pid(self): return 2
                    def service_state(self): return self.state
                    def stop(self): self.calls.append("stop"); self.state="inactive"
                    def start(self): self.calls.append("start"); self.state="active"
                r=Recovery()
                self.assertEqual(u.recover(binary,state,lambda:permit,r), expected)
                cleared=expected in ("reconciled_old","rolled_back")
                self.assertEqual(marker.exists(),not cleared)
                if cleared:
                    self.assertEqual(binary.read_bytes(),b"old")
                if expected!="rolled_back":
                    self.assertFalse(r.calls)
    def test_current(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); binary=root/"beacon"; state=root/"state"
            binary.write_bytes(b"old"); binary.chmod(0o755); state.mkdir(mode=0o700)
            sha=u.digest(binary); r=Fake(())
            self.assertEqual(u.apply(binary,state,"amd64",sha,"1.1.11",
                dict(arch="amd64",sha256=sha,version="1.1.11",binary_swap_reviewed=True),
                lambda: False,r), "current")
            self.assertEqual(r.calls, [])

if __name__ == "__main__":
    unittest.main()
