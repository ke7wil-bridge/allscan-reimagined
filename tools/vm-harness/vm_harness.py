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

ALLOWED_VMS = ("josh-asl3-dev-1", "josh-asl3-dev-2", "josh-asl3-dev-3")
ROLES = {"josh-asl3-dev-1": "controller", "josh-asl3-dev-2": "member", "josh-asl3-dev-3": "member"}
CAPACITY_WAIT = os.path.expanduser("~/.local/bin/dev-capacity-wait")
CAPACITY_WAIT_SECONDS = "120"
SCENARIOS = ("capacity-cap", "archivedir")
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
code = r"""
import json, socket, sys, uuid
gen, limit = sys.argv[1], int(sys.argv[2])
def request(d):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
        s.settimeout(3); s.connect("/run/asrplus-capacity/admission.sock")
        s.sendall(json.dumps(d).encode()); return json.loads(s.recv(16384))
def base():
    t = "vm-harness-" + uuid.uuid4().hex
    return dict(token=t, channel_id=t, runtime_generation=gen)
def reserve(b):
    return request(dict(b, operation="reserve", ingress="echolink",
                        identity="vm-harness-synthetic", identity_verified=True))
made, out = [], {"limit": limit, "admitted": 0, "overflow": None, "readmit": None}
try:
    for _ in range(limit):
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
subprocess.run(["runuser", "-u", "asterisk", "--", "python3", "-c", code, generation, str(limit)], check=True)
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
    if result.get("admitted") != limit:
        return False, f"admitted {result.get('admitted')} of {limit} callers under the limit"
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


class Harness:
    def __init__(self, args, hv=None, runner=run_cmd, clock=time.time, sleep=time.sleep):
        self.args = args
        self.hv = hv or Hypervisor(runner)
        self.run = runner
        self.sleep = sleep
        self.vms = list(args.vm)
        require_allowed(self.vms)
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
                steps.append(f"{scenario} on {vm} ({ROLES[vm]}) via SSH to its own address only")
        steps.append("shut down only the VMs this run started (graceful, never destroy)")
        steps.append(f"write evidence under {self.evidence}")
        return {"runId": self.run_id, "vms": self.vms, "roles": {v: ROLES[v] for v in self.vms},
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
        self.results.append({"scenario": scenario, "vm": vm, "role": ROLES[vm],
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
                for vm in self.vms:
                    if vm in bad:
                        continue
                    if scenario == "capacity-cap":
                        got = self.ssh(vm, [str(self.args.limit)], CAPACITY_PROBE)
                        ok, detail = evaluate_capacity(got, self.args.limit)
                    else:
                        got = self.ssh(vm, [self.args.node], ARCHIVE_PROBE)
                        ok, detail = evaluate_archivedir(got, self.args.archivedir)
                    self.record(scenario, vm, ok, detail)
                    (self.evidence / f"{scenario}-{vm}.json").write_text(json.dumps(got, indent=2))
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
    p.add_argument("--archivedir", default="/var/log/asrplus-idle")
    p.add_argument("--issue-date", default=time.strftime("%Y%m%d"))
    p.add_argument("--evidence-root", default="~/qa-evidence")
    p.add_argument("--start-stopped", action="store_true")
    p.add_argument("--shutdown-wait", type=int, default=120)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    args.vm = args.vm or list(ALLOWED_VMS)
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
