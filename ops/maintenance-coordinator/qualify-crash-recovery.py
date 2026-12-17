#!/usr/bin/python3 -I
"""Root-only isolated admission and real systemd crash recovery rehearsal.

No production journal, actual backup, ASR update, radio action or reboot.
Uses a private root-owned temporary journal and uniquely named transient units.
"""
import importlib.util
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = load("asr-maintenance-coordinator")
adapters = load("asr-maintenance-adapters")
supervisor = load("asr-maintenance-backup-supervisor")
PREFIX = "asr568-crash-fixture-"
WORKER = """import json,os,sys,time
reference=sys.argv[1]
stamp=int(time.time())
time.sleep(2)
print('ASR_MAINTENANCE_RECEIPT '+json.dumps(dict(reference=reference,
    invocation=os.environ['INVOCATION_ID'],snapshot_id='a'*64,
    started_at=stamp,checked_at=int(time.time()),ok=True,status='verified')),flush=True)
sys.exit(int(sys.argv[2]))
"""


def run(*args, check=True):
    return subprocess.run(args, capture_output=True, text=True, check=check, timeout=15)


def child(directory, reference, exit_code):
    coordinator = core.Coordinator(directory)
    with coordinator.admit("backup", adapters.request_id("backup", reference), reference=reference) as op:
        op.start()
        run("/usr/bin/systemd-run", "--quiet", "--no-block",
            "--unit=" + PREFIX + reference + ".service",
            "--property=Type=oneshot", "--property=RemainAfterExit=yes",
            "--property=User=josh", "--property=Group=josh", "--property=Slice=system.slice",
            "--property=StandardOutput=journal", "--property=TimeoutStartSec=10s",
            "/usr/bin/python3", "-I", "-c", WORKER, reference, exit_code)
        print("worker submitted", flush=True)
        time.sleep(30)


def expect_blocked(action):
    try:
        action()
    except core.Blocked:
        return
    raise RuntimeError("Unexpected maintenance admission or recovery")


def test(directory, exit_code):
    coordinator = core.Coordinator(directory)
    coordinator.initialize()
    reference = uuid.uuid4().hex
    rid = adapters.request_id("backup", reference)
    unit = PREFIX + reference + ".service"
    supervisor.PROOF_DIRECTORY = directory.parent / ("proof-" + reference)
    supervisor.PROOF_DIRECTORY.mkdir(mode=0o700)
    supervisor.UNIT_PREFIX = PREFIX
    # Only in this process: the synthetic transient unit uses a distinct path.
    supervisor.TEMPLATE = "/run/systemd/transient/" + unit
    proc = subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve()),
                             "--child", str(directory), reference, str(exit_code)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        if not select.select([proc.stdout], [], [], 15)[0] or proc.stdout.readline().strip() != "worker submitted":
            raise RuntimeError("Worker submission not acknowledged")
        if coordinator.status()["state"] != "busy":
            raise RuntimeError("Live admission lock not held")
        proc.kill()
        proc.communicate(timeout=5)
        # Fresh instance, no inherited locks or in-memory proof.
        restarted = core.Coordinator(directory)
        if restarted.status()["state"] != "recovery_required":
            raise RuntimeError("Interrupted operation lost")
        def competing():
            with restarted.admit("install", str(uuid.uuid4())):
                raise RuntimeError("Conflicting install admitted")
        expect_blocked(competing)
        # Real fixed account systemd status and journal proof; no worker restart.
        for _ in range(12):
            state = supervisor.properties(unit)
            if state["ActiveState"] in ("active", "failed"):
                break
            time.sleep(.5)
        else:
            raise RuntimeError("Worker did not reach terminal state")
        invocation = state["InvocationID"]
        if exit_code:
            if restarted.recover_verified({"backup": supervisor.recover}, only_kind="backup") != "recovered":
                raise RuntimeError("Failed worker was not released")
            if restarted.receipt(rid)["state"] != "recovered":
                raise RuntimeError("Failed worker recorded incorrectly")
            print("Interrupted supervisor + failed worker released without success: PASS", flush=True)
        else:
            if restarted.recover_verified({"backup": supervisor.recover}, only_kind="backup") != "succeeded":
                raise RuntimeError("Completed worker did not recover")
            if restarted.receipt(rid)["state"] != "succeeded":
                raise RuntimeError("Recovery receipt missing")
            def replay():
                with restarted.admit("backup", rid, reference=reference):
                    raise RuntimeError("Duplicate worker admitted")
            expect_blocked(replay)
            print("Interrupted supervisor + verified worker recovery; replay denied: PASS", flush=True)
        if supervisor.properties(unit)["InvocationID"] != invocation:
            raise RuntimeError("Worker invocation changed")
        if not exit_code:
            record = supervisor.persisted_proof(reference)
            if record is None or record["proof"]["invocation"] != invocation:
                raise RuntimeError("Durable root proof unavailable")
            if not supervisor.cleanup_verified(restarted, adapters, reference):
                raise RuntimeError("Verified terminal worker cleanup failed")
            print("Durable root proof and verified terminal cleanup: PASS", flush=True)
        elif supervisor.persisted_proof(reference) is not None:
            raise RuntimeError("Failed worker created a verified root proof")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=5)
        run("/usr/bin/systemctl", "stop", unit, check=False)
        run("/usr/bin/systemctl", "reset-failed", unit, check=False)


def main():
    if os.geteuid() != 0:
        raise PermissionError("Authorized root execution required")
    if len(sys.argv) == 5 and sys.argv[1] == "--child":
        child(*sys.argv[2:])
        return
    if len(sys.argv) != 1:
        raise ValueError("Unexpected arguments")
    with tempfile.TemporaryDirectory(prefix="asr568-crash-", dir="/run") as directory:
        test(Path(directory) / "success", 0)
        test(Path(directory) / "failure", 17)
    print("Isolated coordinator crash recovery: PASS")


if __name__ == "__main__":
    main()
