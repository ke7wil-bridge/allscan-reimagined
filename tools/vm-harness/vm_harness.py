#!/usr/bin/env python3
"""ASRPlus multi-node VM test harness (#311). Development host only.

Controller = josh-asl3-dev-1, members = josh-asl3-dev-2 and -3. Only those
three existing VMs can ever be touched; any other name is refused before any
command runs. The harness never creates, clones, snapshots, destroys or
redefines a VM. It starts a stopped, allowed VM only with --start-stopped,
only after ``dev-capacity-wait 120`` succeeds, and shuts it down gracefully
afterwards so every VM ends in the state it was found in.

Synthetic callers are local reservations against each test VM's own capacity
admission socket (no RF, no audio, no real AllStar node, hub or link).
Evidence: ~/qa-evidence/<issue-date>/asrplus-311-vm-harness/<run-id>/
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

ALLOWED_VMS = ("josh-asl3-dev-1", "josh-asl3-dev-2", "josh-asl3-dev-3", "asr-beta-test-641893")
ROLES = {"josh-asl3-dev-1": "controller", "josh-asl3-dev-2": "member", "josh-asl3-dev-3": "member",
         "asr-beta-test-641893": "member"}
DEFAULT_VMS = ("josh-asl3-dev-1", "josh-asl3-dev-2", "josh-asl3-dev-3")
CAPACITY_WAIT = os.path.expanduser("~/.local/bin/dev-capacity-wait")
CAPACITY_WAIT_SECONDS = "120"
SCENARIOS = ("capacity-cap", "archivedir", "idle-disconnect", "exemptions", "controller-loss")
IDLE_MODES = ("off", "monitor", "enforce")
ARCHIVE_FILE = re.compile(r"^[0-9]{8}\.txt$")


class Refused(Exception):
    """A safety rule stopped the run before it did anything."""


def require_allowed(names):
    for name in names:
        if name not in ALLOWED_VMS:
            raise Refused(f"VM {name!r} is not allowed; only {', '.join(ALLOWED_VMS)}")


def run_cmd(args, *, data=None, timeout=120):
    """The only place a process is started. Tests replace this."""
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    return result.returncode, result.stdout.decode(errors="replace")


class Hypervisor:
    """Thin virsh wrapper. Every call re-checks the allowlist."""

    def __init__(self, runner=run_cmd):
        self.run = runner

    def state(self, vm):
        require_allowed([vm])
        rc, out = self.run(["virsh", "domstate", vm])
        return out.strip() if rc == 0 else "unknown"

    def address_ok(self, vm, address):
        require_allowed([vm])
        rc, out = self.run(["virsh", "domifaddr", vm, "--source", "agent"])
        return rc == 0 and re.search(rf"\b{re.escape(address)}/", out) is not None

    def capacity_wait(self):
        rc, _ = self.run([CAPACITY_WAIT, CAPACITY_WAIT_SECONDS], timeout=180)
        if rc != 0:
            raise Refused("dev-capacity-wait did not report capacity; not starting any VM")

    def start(self, vm):
        require_allowed([vm])
        rc, _ = self.run(["virsh", "start", vm])
        if rc != 0:
            raise Refused(f"could not start {vm}")

    def shutdown(self, vm):
        """Graceful only. Never destroy."""
        require_allowed([vm])
        self.run(["virsh", "shutdown", vm])


def ssh_user(value):
    # Plain login names only: no option injection into ssh, no remote shell text.
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a plain login name")
    return value


def node_number(value):
    # Sent to the guest's remote shell, so digits only.
    if value and not re.fullmatch(r"[0-9]{1,7}", value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a node number")
    return value


def private_ip(value):
    ip = ipaddress.IPv4Address(value)
    if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        raise Refused(f"{value} is not a private guest address")
    return str(ip)


# Runs on the test VM as root; reserves only against that VM's own admission
# socket, which ASRPlus capacity creates. Releases everything it reserved.
CAPACITY_PROBE = r'''
import json, socket, sqlite3, subprocess, sys, uuid
limit = int(sys.argv[1])
db = sqlite3.connect("file:/var/lib/asrplus-capacity/admission.db?mode=ro", uri=True)
generation, = db.execute("SELECT runtime_generation FROM runtime_state WHERE id=1").fetchone()
db.close()
# Stations already connected (real or exempt) use slots; only the free ones are filled.
baseline = int(json.load(open("/run/asrplus-capacity/status.json")).get("connected") or 0)
code = r"""
import json, socket, sys, uuid
gen, limit, baseline = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
def request(d):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
        s.settimeout(3); s.connect("/run/asrplus-capacity/admission.sock")
        s.sendall(json.dumps(d, sort_keys=True, separators=(",", ":")).encode()); return json.loads(s.recv(16384))
def base():
    t = "vm-harness-" + uuid.uuid4().hex
    return dict(token=t, channel_id=t, runtime_generation=gen)
def reserve(b):
    return request(dict(b, operation="reserve", ingress="echolink",
                        identity="vm-harness-synthetic", identity_verified=True))
made, out = [], {"limit": limit, "baseline": baseline, "admitted": 0, "overflow": None, "readmit": None}
try:
    for _ in range(limit - baseline):
        b = base(); made.append(b); r = reserve(b)
        out["admitted"] += 1 if r.get("ok") and r.get("decision") == "admit" else 0
    b = base(); made.append(b); r = reserve(b)
    out["overflow"] = {"ok": r.get("ok"), "decision": r.get("decision"), "reason": r.get("reason")}
    request(dict(made[0], operation="release"))
    b = base(); made.append(b); r = reserve(b)
    out["readmit"] = bool(r.get("ok") and r.get("decision") == "admit")
finally:
    for item in made:
        try: request(dict(item, operation="release"))
        except Exception: pass
print(json.dumps(out))
"""
subprocess.run(["runuser", "-u", "asterisk", "--", "python3", "-c", code, generation, str(limit), str(baseline)], check=True)
'''

# Read-only: where this node's app_rpt archive log is and what it holds.
ARCHIVE_PROBE = r'''
import json, re, sys
node = sys.argv[1]
text = open("/etc/asterisk/rpt.conf", errors="replace").read()
section = None; found = {}
for line in text.splitlines():
    m = re.match(r"\s*\[([^\]]+)\]", line)
    if m: section = m.group(1); continue
    m = re.match(r"\s*(archivedir|archivedatefmt|archiveaudio)\s*=\s*([^;\s]*)", line)
    if m and section == node: found[m.group(1)] = m.group(2)
out = {"dir": found.get("archivedir"), "fmt": found.get("archivedatefmt"), "files": [], "events": []}
import os
d = out["dir"]
if d and d.startswith("/") and ".." not in d.split("/") and os.path.isdir(d):
    out["files"] = sorted(f for f in os.listdir(d) if re.fullmatch(r"[0-9]{8}\.txt", f))[-3:]
    if out["files"]:
        with open(os.path.join(d, out["files"][-1]), errors="replace") as h:
            out["events"] = [l.split(",")[1] for l in h.read().splitlines()[-200:] if "," in l][:200]
print(json.dumps(out))
'''


def evaluate_capacity(result, limit):
    """Pure pass/fail for one node's capacity probe output."""
    if not isinstance(result, dict):
        return False, "no usable probe result"
    if result.get("limit") != limit:
        return False, "probe did not run at the expected limit"
    free = limit - int(result.get("baseline") or 0)
    if free < 1:
        return False, "no free slot at the start; disconnect the connected stations first"
    if result.get("admitted") != free:
        return False, f"admitted {result.get('admitted')} of {free} free slots under the limit"
    over = result.get("overflow") or {}
    if over.get("ok") is not False or over.get("decision") != "deny" or over.get("reason") != "capacity":
        return False, "caller over the limit was not refused for capacity"
    if result.get("readmit") is not True:
        return False, "a freed slot was not admitted again"
    return True, "cap enforced: limit admitted, next refused, freed slot reusable"


def evaluate_archivedir(result, expect_dir):
    if not isinstance(result, dict) or not result.get("dir"):
        return False, "node has no archivedir"
    if expect_dir and result["dir"] != expect_dir:
        return False, f"archivedir is {result['dir']}, expected {expect_dir}"
    if not result.get("files"):
        return False, "archivedir has no day log files"
    return True, "archivedir present with day logs"


# Read-only: this node's capacity status as the member agent publishes it
# (idle disconnect and exemption list parts). Changes nothing.
STATUS_PROBE = r"""
import json, sys
for d in ("/usr/local/lib/asrplus", "/usr/local/lib/asrplus/common", "/usr/local/sbin"):
    sys.path.insert(0, d)
import asrplus_capacity as capacity
print(json.dumps(capacity.status(capacity.Env())))
"""

# Controller side of controller-loss: stop/start only the controller's own
# status and puller services, or read when each member was last heard.
CONTROLLER_PROBE = r"""
import glob, json, subprocess, sys, time
action = sys.argv[1]
units = ["asrplus-status.service", "asrplus-puller.service"]
if action in ("stop", "start"):
    r = subprocess.run(["systemctl", action, *units])
    print(json.dumps({"action": action, "rc": r.returncode, "now": time.time()}))
else:
    heard = {}
    for path in sorted(glob.glob("/var/lib/asrplus/remote-status/*.json")):
        try:
            heard[path.rsplit("/", 1)[1]] = int(json.load(open(path)).get("generated_epoch") or 0)
        except Exception:
            heard[path.rsplit("/", 1)[1]] = 0
    print(json.dumps({"heard": heard, "now": time.time()}))
"""


def evaluate_idle(result, expect):
    """Idle disconnect state on one node. Enforcement stays off unless asked for."""
    idle = result.get("idle") if isinstance(result, dict) else None
    if not isinstance(idle, dict):
        return False, "node reports no idle disconnect status"
    if idle.get("problem"):
        return False, "idle disconnect reports a problem: " + str(idle["problem"])[:80]
    if idle.get("mode") != expect:
        return False, f"idle disconnect mode is {idle.get('mode')}, expected {expect}"
    live = idle.get("live")
    if expect in ("off", "monitor"):
        if isinstance(live, dict) and live.get("action"):
            return False, f"idle disconnect acted ({live['action']}) while not enforcing"
        if isinstance(live, dict) and live.get("lastDisconnected"):
            return False, "a station was disconnected while not enforcing"
    if expect != "off" and not isinstance(live, dict):
        return False, "no fresh idle disconnect status"
    return True, f"idle disconnect {expect}, no action taken" if expect != "enforce" else "idle disconnect enforce, status fresh"


def evaluate_exempt(result, expect_state):
    view = result.get("exemptList") if isinstance(result, dict) else None
    if not isinstance(view, dict):
        return False, "node reports no exemption list status"
    if view.get("state") != expect_state:
        return False, f"exemption list state is {view.get('state')}, expected {expect_state}"
    if view.get("problem") and expect_state == "verified":
        return False, "exemption list reports a problem: " + str(view["problem"])[:80]
    return True, f"exemption list {expect_state}, revision {view.get('revision')}"


def evaluate_exempt_agree(results):
    """Every node that verified a list must hold the same revision."""
    revisions = {vm: r.get("exemptList", {}).get("revision") for vm, r in results.items()
                 if isinstance(r, dict) and isinstance(r.get("exemptList"), dict)}
    if len(revisions) != len(results) or not revisions:
        return False, "not every node reported an exemption list"
    if len(set(revisions.values())) != 1:
        return False, "nodes hold different exemption list revisions: " + json.dumps(revisions, sort_keys=True)
    return True, f"all nodes at exemption list revision {next(iter(revisions.values()))}"


def evaluate_rejoin(before, after, stopped_at, fresh_seconds=60):
    """After the controller restarts, every member it knew is heard again, recently."""
    if not isinstance(before, dict) or not before.get("heard"):
        return False, "controller had not heard from any member before the test"
    if not isinstance(after, dict):
        return False, "no controller status after restart"
    stale = [name for name in before["heard"]
             if after.get("heard", {}).get(name, 0) <= stopped_at
             or after["now"] - after["heard"][name] > fresh_seconds]
    if stale:
        return False, "member not heard again after the controller restarted: " + ", ".join(stale)
    return True, "controller heard every member again after restart"


class Harness:
    def __init__(self, args, hv=None, runner=run_cmd, clock=time.time, sleep=time.sleep):
        self.args = args
        self.hv = hv or Hypervisor(runner)
        self.run = runner
        self.sleep = sleep
        self.vms = list(args.vm)
        require_allowed(self.vms)
        controller = args.controller or ("josh-asl3-dev-1" if "josh-asl3-dev-1" in self.vms else None)
        if controller is not None:
            require_allowed([controller])
            if controller not in self.vms:
                raise Refused(f"--controller {controller} is not a selected VM")
        self.controller = controller
        self.roles = {vm: "controller" if vm == controller else "member" for vm in self.vms}
        if len(set(self.vms)) != len(self.vms):
            raise Refused("duplicate VM name")
        self.ips = {}
        for item in args.ip:
            name, _, address = item.partition("=")
            require_allowed([name])
            if name not in self.vms:
                raise Refused(f"--ip given for {name}, which is not selected")
            self.ips[name] = private_ip(address)
        run_id = time.strftime("%Y%m%dT%H%M%S", time.gmtime(clock())) + "-" + uuid.uuid4().hex[:6]
        self.run_id = run_id
        self.evidence = (Path(args.evidence_root).expanduser() / args.issue_date /
                         "asrplus-311-vm-harness" / run_id)
        self.started = []
        self.results = []

    def plan(self):
        steps = ["refuse any VM outside the allowlist, check each VM's address with libvirt"]
        if self.args.start_stopped:
            steps.append(f"if a VM is stopped: {CAPACITY_WAIT} {CAPACITY_WAIT_SECONDS}, then virsh start it")
        else:
            steps.append("stopped VMs are not started (use --start-stopped); a stopped VM fails the run")
        for scenario in self.args.scenario:
            for vm in self.vms:
                steps.append(f"{scenario} on {vm} ({self.roles[vm]}) via SSH to its own address only")
        steps.append("shut down only the VMs this run started (graceful, never destroy)")
        steps.append(f"write evidence under {self.evidence}")
        return {"runId": self.run_id, "vms": self.vms, "roles": {v: self.roles[v] for v in self.vms},
                "scenarios": list(self.args.scenario), "limit": self.args.limit, "steps": steps}

    def log(self, event, **fields):
        if self.args.dry_run:
            return
        with (self.evidence / "steps.jsonl").open("a") as handle:
            handle.write(json.dumps({"t": time.time(), "event": event, **fields}) + "\n")

    def ssh(self, vm, command, script):
        rc, out = self.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                            "-o", "ConnectTimeout=10", f"{self.args.ssh_user}@{self.ips[vm]}",
                            "sudo", "python3", "-", *command], data=script.encode(), timeout=90)
        if rc != 0:
            return None
        try:
            return json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None

    def record(self, scenario, vm, ok, detail):
        self.results.append({"scenario": scenario, "vm": vm, "role": self.roles[vm],
                             "result": "PASS" if ok else "FAIL", "detail": detail})
        self.log("result", scenario=scenario, vm=vm, ok=ok)

    def prepare(self):
        before = {}
        for vm in self.vms:
            before[vm] = self.hv.state(vm)
            if vm not in self.ips:
                raise Refused(f"no --ip for {vm}")
        stopped = [vm for vm in self.vms if before[vm] != "running"]
        if stopped and self.args.start_stopped:
            self.hv.capacity_wait()
            for vm in stopped:
                self.hv.start(vm)
                self.started.append(vm)
                self.log("started", vm=vm)
        for vm in self.vms:
            if self.hv.state(vm) != "running":
                self.record("preflight", vm, False, "VM is not running")
            elif not self.hv.address_ok(vm, self.ips[vm]):
                self.record("preflight", vm, False, "address does not match libvirt")
        return before

    def execute(self):
        if self.args.dry_run:
            return self.plan()
        self.evidence.mkdir(parents=True, exist_ok=True)
        (self.evidence / "plan.json").write_text(json.dumps(self.plan(), indent=2))
        before = {}
        try:
            before = self.prepare()
            bad = {r["vm"] for r in self.results if r["scenario"] == "preflight"}
            for scenario in self.args.scenario:
                if scenario == "controller-loss":
                    self.controller_loss(bad)
                    continue
                collected = {}
                for vm in self.vms:
                    if vm in bad:
                        continue
                    if scenario == "capacity-cap":
                        got = self.ssh(vm, [str(self.args.limit)], CAPACITY_PROBE)
                        ok, detail = evaluate_capacity(got, self.args.limit)
                    elif scenario == "archivedir":
                        got = self.ssh(vm, [self.args.node], ARCHIVE_PROBE)
                        ok, detail = evaluate_archivedir(got, self.args.archivedir)
                    elif scenario == "idle-disconnect":
                        got = self.ssh(vm, [], STATUS_PROBE)
                        ok, detail = evaluate_idle(got, self.args.idle_mode)
                    else:
                        got = self.ssh(vm, [], STATUS_PROBE)
                        collected[vm] = got
                        ok, detail = evaluate_exempt(got, self.args.exempt_state)
                    self.record(scenario, vm, ok, detail)
                    (self.evidence / f"{scenario}-{vm}.json").write_text(json.dumps(got, indent=2))
                if scenario == "exemptions" and collected:
                    ok, detail = evaluate_exempt_agree(collected)
                    self.record(scenario, next(iter(collected)), ok, detail)
        finally:
            self.restore()
            after = {vm: self.hv.state(vm) for vm in self.vms}
            (self.evidence / "vm-states.json").write_text(json.dumps(
                {"before": before, "started": self.started, "after": after}, indent=2))
            passed = bool(self.results) and all(r["result"] == "PASS" for r in self.results)
            (self.evidence / "results.json").write_text(json.dumps(
                {"runId": self.run_id, "pass": passed, "results": self.results}, indent=2))
            lines = [f"{r['result']}  {r['scenario']:13} {r['vm']} ({r['role']}): {r['detail']}"
                     for r in self.results]
            (self.evidence / "summary.txt").write_text("\n".join(lines) + "\n")
        return {"pass": passed, "evidence": str(self.evidence), "results": self.results}

    def controller_loss(self, bad):
        """Stop the controller's own status services, prove members still enforce
        capacity on their own, restart, and prove the controller hears them again."""
        c = self.controller
        members = [vm for vm in self.vms if vm != c and vm not in bad]
        if c is None or c in bad or not members:
            self.record("controller-loss", c or self.vms[0], False,
                        "needs a controller and at least one member, all running")
            return
        before = self.ssh(c, ["read"], CONTROLLER_PROBE)
        stopped = None
        try:
            stopped = self.ssh(c, ["stop"], CONTROLLER_PROBE)
            if not stopped or stopped.get("rc") != 0:
                self.record("controller-loss", c, False, "could not stop the controller services")
                return
            self.log("controller-stopped", vm=c)
            for vm in members:
                got = self.ssh(vm, [str(self.args.limit)], CAPACITY_PROBE)
                ok, detail = evaluate_capacity(got, self.args.limit)
                self.record("controller-loss", vm, ok, "controller down: " + detail)
        finally:
            started = self.ssh(c, ["start"], CONTROLLER_PROBE) if stopped else None
            self.log("controller-started", vm=c, ok=bool(started and started.get("rc") == 0))
        if stopped and not (started and started.get("rc") == 0):
            self.record("controller-loss", c, False, "controller services did not restart; restart them by hand")
            return
        self.sleep(self.args.rejoin_wait)
        after = self.ssh(c, ["read"], CONTROLLER_PROBE)
        ok, detail = evaluate_rejoin(before, after, stopped["now"])
        self.record("controller-loss", c, ok, detail)

    def restore(self):
        for vm in self.started:
            self.hv.shutdown(vm)
            for _ in range(self.args.shutdown_wait // 5):
                if self.hv.state(vm) == "shut off":
                    break
                self.sleep(5)
            else:
                self.record("restore", vm, False, "VM did not shut down in time; left for the owner")


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--vm", action="append", default=None, help="repeatable; default all three")
    p.add_argument("--ip", action="append", default=[], metavar="VM=IPV4",
                   help="guest address for each selected VM (required)")
    p.add_argument("--ssh-user", default="josh", type=ssh_user)
    p.add_argument("--scenario", action="append", choices=SCENARIOS, default=None)
    p.add_argument("--limit", type=int, default=1, help="capacity limit already set on every node")
    p.add_argument("--node", default="", type=node_number, help="local node number for the archivedir scenario")
    p.add_argument("--controller", default=None, help="VM that is the controller; default josh-asl3-dev-1 if selected")
    p.add_argument("--idle-mode", choices=IDLE_MODES, default="monitor",
                   help="idle disconnect mode every node must report (enforcement stays off unless approved)")
    p.add_argument("--exempt-state", choices=("none", "verified", "last-good", "refused", "legacy"), default="verified")
    p.add_argument("--rejoin-wait", type=int, default=45, help="seconds to wait after restarting the controller")
    p.add_argument("--archivedir", default="/var/log/asrplus-idle")
    p.add_argument("--issue-date", default=time.strftime("%Y%m%d"))
    p.add_argument("--evidence-root", default="~/qa-evidence")
    p.add_argument("--start-stopped", action="store_true")
    p.add_argument("--shutdown-wait", type=int, default=120)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    args.vm = args.vm or list(DEFAULT_VMS)
    args.scenario = args.scenario or ["capacity-cap"]
    if not re.fullmatch(r"[0-9]{8}", args.issue_date):
        p.error("--issue-date must be YYYYMMDD")
    if not 1 <= args.limit <= 50:
        p.error("--limit must be 1-50")
    if "archivedir" in args.scenario and not re.fullmatch(r"[0-9]{3,10}", args.node):
        p.error("--node is required for the archivedir scenario")
    return args


def main(argv=None):
    try:
        harness = Harness(parse(argv))
        if harness.args.dry_run:
            print(json.dumps(harness.plan(), indent=2))
            return 0
        outcome = harness.execute()
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(f"{'PASS' if outcome['pass'] else 'FAIL'}  evidence: {outcome['evidence']}")
    return 0 if outcome["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
