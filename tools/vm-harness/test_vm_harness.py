#!/usr/bin/env python3
"""Offline tests: hypervisor and SSH are mocked; no VM is ever touched."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vm_harness as h  # noqa: E402

IPS = ["--ip", "josh-asl3-dev-1=192.168.122.11", "--ip", "josh-asl3-dev-2=192.168.122.12",
       "--ip", "josh-asl3-dev-3=192.168.122.13"]


class Fake:
    def __init__(self, states=None, probe=None, wait_rc=0):
        self.calls = []
        self.states = dict(states or {})
        self.probe = probe or {"limit": 1, "admitted": 1, "readmit": True,
                               "overflow": {"ok": False, "decision": "deny", "reason": "capacity"}}
        self.wait_rc = wait_rc

    def __call__(self, args, data=None, timeout=0):
        self.calls.append(list(args))
        if args[0] == h.CAPACITY_WAIT:
            return self.wait_rc, ""
        if args[0] == "virsh":
            vm = args[2] if len(args) > 2 else ""
            if args[1] == "domstate":
                return 0, self.states.get(vm, "running") + "\n"
            if args[1] == "domifaddr":
                return 0, " vnet0 52:54:00:00:00:01 ipv4 192.168.122.1%s/24\n" % vm[-1]
            if args[1] == "start":
                self.states[vm] = "running"
            if args[1] == "shutdown":
                self.states[vm] = "shut off"
            return 0, ""
        if args[0] == "ssh":
            return 0, json.dumps(self.probe) + "\n"
        raise AssertionError(args)

    def virsh(self, verb):
        return [c for c in self.calls if c[0] == "virsh" and c[1] == verb]


def make(argv, fake):
    root = tempfile.mkdtemp()
    args = h.parse(["--evidence-root", root, "--issue-date", "20261221", *IPS, *argv])
    return h.Harness(args, runner=fake, sleep=lambda s: None), root


class Tests(unittest.TestCase):
    def test_refuses_vm_outside_allowlist(self):
        for bad in ("asr-qa-asl3-template", "asr-beta-test-641894", "josh-asl3-dev-4", "thomas-asl3-test-1"):
            fake = Fake()
            args = h.parse(["--vm", bad, "--ip", f"{bad}=192.168.122.9", "--dry-run"])
            with self.assertRaises(h.Refused):
                h.Harness(args, runner=fake)
            self.assertEqual(fake.calls, [])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(h.main(["--vm", "asr-qa-asl3-template", "--ip", "x=1.2.3.4"]), 2)

    def test_hypervisor_layer_refuses_directly(self):
        fake = Fake()
        hv = h.Hypervisor(fake)
        for call in (hv.state, hv.start, hv.shutdown):
            with self.assertRaises(h.Refused):
                call("asr-qa-asl3-template")
        self.assertEqual(fake.calls, [])

    def test_public_or_loopback_ip_refused(self):
        for ip in ("8.8.8.8", "127.0.0.1"):
            args = h.parse(["--vm", "josh-asl3-dev-1", "--ip", f"josh-asl3-dev-1={ip}"])
            with self.assertRaises(h.Refused):
                h.Harness(args, runner=Fake())

    def test_dry_run_prints_plan_and_runs_nothing(self):
        fake = Fake()
        args = h.parse(["--dry-run", "--evidence-root", "/nonexistent-root", *IPS])
        harness = h.Harness(args, runner=fake)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(h.main(["--dry-run", "--evidence-root", "/nonexistent-root", *IPS]), 0)
        plan = json.loads(out.getvalue())
        self.assertEqual(plan["vms"], list(h.DEFAULT_VMS))
        self.assertEqual(plan["roles"]["josh-asl3-dev-1"], "controller")
        self.assertTrue(any("capacity-cap on josh-asl3-dev-2" in s for s in plan["steps"]))
        self.assertEqual(fake.calls, [])
        self.assertFalse(Path("/nonexistent-root").exists())
        harness.execute()
        self.assertEqual(fake.calls, [])

    def test_capacity_wait_before_start_and_state_restored(self):
        fake = Fake(states={"josh-asl3-dev-2": "shut off"})
        harness, root = make(["--start-stopped"], fake)
        outcome = harness.execute()
        names = [c[0] if c[0] != "virsh" else "virsh " + c[1] for c in fake.calls]
        self.assertLess(names.index(h.CAPACITY_WAIT), names.index("virsh start"))
        self.assertEqual(fake.calls[names.index(h.CAPACITY_WAIT)], [h.CAPACITY_WAIT, "120"])
        self.assertEqual(fake.virsh("start"), [["virsh", "start", "josh-asl3-dev-2"]])
        self.assertEqual(fake.virsh("shutdown"), [["virsh", "shutdown", "josh-asl3-dev-2"]])
        self.assertEqual(fake.states["josh-asl3-dev-2"], "shut off")
        self.assertFalse(fake.virsh("destroy") or fake.virsh("create") or fake.virsh("define"))
        self.assertTrue(outcome["pass"])

    def test_no_capacity_means_no_start(self):
        fake = Fake(states={"josh-asl3-dev-3": "shut off"}, wait_rc=1)
        harness, _ = make(["--start-stopped"], fake)
        with self.assertRaises(h.Refused):
            harness.execute()
        self.assertEqual(fake.virsh("start"), [])
        self.assertEqual(fake.virsh("shutdown"), [])

    def test_stopped_vm_not_started_without_flag_and_fails(self):
        fake = Fake(states={"josh-asl3-dev-3": "shut off"})
        harness, _ = make([], fake)
        outcome = harness.execute()
        self.assertEqual(fake.virsh("start"), [])
        self.assertFalse(outcome["pass"])

    def test_evidence_layout_and_pass(self):
        fake = Fake()
        harness, root = make([], fake)
        outcome = harness.execute()
        self.assertTrue(outcome["pass"])
        d = Path(root) / "20261221" / "asrplus-311-vm-harness" / harness.run_id
        for name in ("plan.json", "steps.jsonl", "results.json", "summary.txt", "vm-states.json",
                     "capacity-cap-josh-asl3-dev-1.json", "capacity-cap-josh-asl3-dev-3.json"):
            self.assertTrue((d / name).is_file(), name)
        self.assertEqual(json.loads((d / "vm-states.json").read_text())["started"], [])
        self.assertEqual(sum(1 for c in fake.calls if c[0] == "ssh"), 3)
        self.assertTrue(all("@192.168.122.1" in " ".join(c) for c in fake.calls if c[0] == "ssh"))

    def test_capacity_cap_fails_when_over_limit_admitted(self):
        bad = {"limit": 1, "admitted": 1, "readmit": True,
               "overflow": {"ok": True, "decision": "admit", "reason": None}}
        harness, root = make([], Fake(probe=bad))
        outcome = harness.execute()
        self.assertFalse(outcome["pass"])
        summary = (Path(harness.evidence) / "summary.txt").read_text()
        self.assertIn("FAIL", summary)

    def test_evaluate_capacity_cases(self):
        good = {"limit": 2, "admitted": 2, "readmit": True,
                "overflow": {"ok": False, "decision": "deny", "reason": "capacity"}}
        self.assertTrue(h.evaluate_capacity(good, 2)[0])
        self.assertFalse(h.evaluate_capacity(good, 3)[0])
        self.assertFalse(h.evaluate_capacity(dict(good, admitted=1), 2)[0])
        self.assertFalse(h.evaluate_capacity(dict(good, readmit=False), 2)[0])
        self.assertFalse(h.evaluate_capacity(dict(good, overflow={"ok": False, "decision": "deny",
                                                                   "reason": "other"}), 2)[0])
        self.assertFalse(h.evaluate_capacity(None, 2)[0])
        self.assertTrue(h.evaluate_capacity(dict(good, baseline=1, admitted=1), 2)[0])
        self.assertFalse(h.evaluate_capacity(dict(good, baseline=2, admitted=0), 2)[0])

    def test_evaluate_archivedir(self):
        self.assertTrue(h.evaluate_archivedir({"dir": "/var/log/asrplus-idle", "files": ["20261221.txt"]},
                                              "/var/log/asrplus-idle")[0])
        self.assertFalse(h.evaluate_archivedir({"dir": "/x", "files": ["20261221.txt"]}, "/y")[0])
        self.assertFalse(h.evaluate_archivedir({"dir": "/y", "files": []}, "/y")[0])
        self.assertFalse(h.evaluate_archivedir({}, "/y")[0])

    def test_probe_scripts_compile(self):
        for name in ("CAPACITY_PROBE", "ARCHIVE_PROBE", "STATUS_PROBE", "CONTROLLER_PROBE"):
            compile(getattr(h, name), name, "exec")

    def test_capacity_probe_sends_canonical_json(self):
        # The daemon refuses requests that are not sorted compact JSON ("noncanonical").
        self.assertIn('sort_keys=True, separators=(",", ":")', h.CAPACITY_PROBE)

    def test_evaluate_idle(self):
        live = {"updated": 1, "action": None}
        view = lambda mode, **k: {"idle": dict({"mode": mode, "problem": "", "live": live}, **k)}
        self.assertTrue(h.evaluate_idle(view("monitor"), "monitor")[0])
        self.assertFalse(h.evaluate_idle(view("enforce"), "monitor")[0])
        self.assertFalse(h.evaluate_idle(view("monitor", problem="x"), "monitor")[0])
        self.assertFalse(h.evaluate_idle(view("monitor", live={"action": "disconnected"}), "monitor")[0])
        self.assertFalse(h.evaluate_idle(view("monitor", live={"lastDisconnected": {"node": "1"}}), "monitor")[0])
        self.assertFalse(h.evaluate_idle(view("monitor", live=None), "monitor")[0])
        self.assertTrue(h.evaluate_idle(view("off", live=None), "off")[0])
        self.assertFalse(h.evaluate_idle({}, "monitor")[0])

    def test_evaluate_exempt(self):
        ok = {"exemptList": {"state": "verified", "revision": 4, "problem": ""}}
        self.assertTrue(h.evaluate_exempt(ok, "verified")[0])
        self.assertFalse(h.evaluate_exempt(ok, "none")[0])
        bad = {"exemptList": {"state": "verified", "revision": 4, "problem": "list refused"}}
        self.assertFalse(h.evaluate_exempt(bad, "verified")[0])
        self.assertFalse(h.evaluate_exempt({}, "verified")[0])
        self.assertTrue(h.evaluate_exempt_agree({"a": ok, "b": ok})[0])
        other = {"exemptList": {"state": "verified", "revision": 3, "problem": ""}}
        self.assertFalse(h.evaluate_exempt_agree({"a": ok, "b": other})[0])
        self.assertFalse(h.evaluate_exempt_agree({"a": ok, "b": {}})[0])

    def test_evaluate_rejoin(self):
        before = {"heard": {"m.json": 100}, "now": 101}
        self.assertTrue(h.evaluate_rejoin(before, {"heard": {"m.json": 250}, "now": 260}, 200)[0])
        self.assertFalse(h.evaluate_rejoin(before, {"heard": {"m.json": 150}, "now": 260}, 200)[0])
        self.assertFalse(h.evaluate_rejoin(before, {"heard": {"m.json": 200}, "now": 400}, 150)[0])
        self.assertFalse(h.evaluate_rejoin({"heard": {}}, before, 0)[0])
        self.assertFalse(h.evaluate_rejoin(before, None, 0)[0])


class ArgumentHygieneTest(unittest.TestCase):
    def test_rejects_shell_text_in_node_and_option_like_ssh_user(self):
        import argparse as _ap
        with self.assertRaises(_ap.ArgumentTypeError):
            h.node_number("1; rm -rf /")
        with self.assertRaises(_ap.ArgumentTypeError):
            h.ssh_user("-oProxyCommand=sh")
        self.assertEqual(h.node_number("1999"), "1999")
        self.assertEqual(h.ssh_user("josh"), "josh")


if __name__ == "__main__":
    unittest.main()


class NewScenarioTests(unittest.TestCase):
    PAIR = ["--vm", "josh-asl3-dev-3", "--vm", "asr-beta-test-641893", "--controller", "josh-asl3-dev-3"]

    def make(self, fake, extra):
        root = tempfile.mkdtemp()
        ips = ["--ip", "josh-asl3-dev-3=192.168.122.13", "--ip", "asr-beta-test-641893=192.168.122.13"]
        args = h.parse(["--evidence-root", root, "--issue-date", "20261221", *self.PAIR, *ips, *extra])
        return h.Harness(args, runner=fake, sleep=lambda s: None)

    def test_641893_allowed_template_still_refused(self):
        fake = Fake()
        args = h.parse(["--vm", "asr-qa-asl3-template", "--ip", "asr-qa-asl3-template=192.168.122.9", "--dry-run"])
        with self.assertRaises(h.Refused):
            h.Harness(args, runner=fake)
        self.assertEqual(self.make(fake, ["--dry-run"]).roles,
                         {"josh-asl3-dev-3": "controller", "asr-beta-test-641893": "member"})

    def test_idle_and_exemptions_pass_and_fail(self):
        good = {"idle": {"mode": "monitor", "problem": "", "live": {"updated": 1, "action": None}},
                "exemptList": {"state": "verified", "revision": 2, "problem": ""}}
        outcome = self.make(Fake(probe=good), ["--scenario", "idle-disconnect", "--scenario", "exemptions"]).execute()
        self.assertTrue(outcome["pass"])
        self.assertEqual(len(outcome["results"]), 5)  # 2 idle + 2 exempt + agreement
        enforcing = dict(good, idle=dict(good["idle"], mode="enforce"))
        self.assertFalse(self.make(Fake(probe=enforcing), ["--scenario", "idle-disconnect"]).execute()["pass"])

    def test_controller_loss_stops_checks_and_always_restarts(self):
        state = {"n": 0}

        class Loss(Fake):
            def __call__(self, args, data=None, timeout=0):
                if args[0] == "ssh":
                    self.calls.append(list(args))
                    ip = [a for a in args if "@" in a][0]
                    script = data.decode()
                    if "CONTROLLER" in args or "systemctl" in script:
                        verb = args[-1]
                        if verb == "read":
                            state["n"] += 1
                            return 0, json.dumps({"heard": {"m.json": 100 if state["n"] == 1 else 300},
                                                  "now": 110 if state["n"] == 1 else 310}) + "\n"
                        return 0, json.dumps({"action": verb, "rc": 0, "now": 200}) + "\n"
                    return 0, json.dumps(self.probe) + "\n"
                return super().__call__(args, data, timeout)

        fake = Loss()
        outcome = self.make(fake, ["--scenario", "controller-loss"]).execute()
        self.assertTrue(outcome["pass"], outcome["results"])
        verbs = [c[-1] for c in fake.calls if c[0] == "ssh" and c[-1] in ("stop", "start")]
        self.assertEqual(verbs, ["stop", "start"])

    def test_controller_loss_restarts_even_if_member_check_fails(self):
        class Boom(Fake):
            def __call__(self, args, data=None, timeout=0):
                if args[0] == "ssh":
                    self.calls.append(list(args))
                    if "systemctl" in data.decode():
                        verb = args[-1]
                        return 0, json.dumps({"action": verb, "rc": 0, "now": 200, "heard": {"m.json": 1}}) + "\n"
                    raise RuntimeError("ssh broke")
                return super().__call__(args, data, timeout)

        fake = Boom()
        with self.assertRaises(RuntimeError):
            self.make(fake, ["--scenario", "controller-loss"]).execute()
        verbs = [c[-1] for c in fake.calls if c[0] == "ssh" and c[-1] in ("stop", "start")]
        self.assertEqual(verbs, ["stop", "start"])
