#!/usr/bin/env python3
"""Supervised runner for the ASRPlus VM harness (transport-pluggable).

Transports:
  virsh  libvirt qemu guest agent (only the VMs your manifest allows)
  ssh    existing `ssh -J JUMP -p PORT USER@127.0.0.1` route to mock VMs
         listed in harness-local.json; uses the user's existing SSH config,
         creates no keys.

Per guest: back up rpt.conf, enable a private archivedir, inject synthetic
RXKEY/RXUNKEY (18xx/19xx only), collect evidence, clean up, restore rpt.conf
and verify the checksum. Never links nodes, never reloads Asterisk, never
starts or stops a VM. Evidence goes to
~/qa-evidence/asrplus-vm-qualification/<time>/ for vm_harness.py.
"""
from __future__ import annotations

import argparse
import base64
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import vm_harness as harness

HERE = Path(__file__).parent
EVIDENCE = Path.home() / "qa-evidence" / "asrplus-vm-qualification"
BASE = "/var/lib/asrplus-harness"  # root-only on the guest
ARCHIVE = f"{BASE}/archive"
CONF = "/etc/asterisk/rpt.conf"
BACKUP = f"{BASE}/rpt.conf.bak"
COLLECTOR = f"{BASE}/guest_collector.py"


def _local():
    """Lab-specific values (ssh ports, user, jump host, bind-mounted rpt.conf)
    live in an untracked harness-local.json next to this file, never in the repo.
    Shape: {"user": "...", "jump": "...", "ssh_ports": {"vm": 22}, "conf_paths": {"vm": "/path/rpt.conf"}}"""
    p = HERE / "harness-local.json"
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {}


LOCAL = _local()
CONF_PATHS = LOCAL.get("conf_paths", {})
SSH_PORTS = LOCAL.get("ssh_ports", {})
SSH_USER = LOCAL.get("user", "")


class SshTransport:
    def __init__(self, jump=None):
        self.jump = jump or LOCAL.get("jump", "")

    def sh(self, vm, cmd):
        r = subprocess.run(["ssh"] + (["-J", self.jump] if self.jump else []) + ["-p", str(SSH_PORTS[vm]), f"{SSH_USER}@127.0.0.1",
                            "sudo sh -c " + shlex.quote(cmd)], capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout, r.stderr

    def put(self, vm, dest, data):
        b64 = base64.b64encode(data).decode()
        return self.sh(vm, f"echo {b64} | base64 -d > {shlex.quote(dest)}")


class VirshTransport:
    def _q(self, vm, obj):
        out = subprocess.run(["virsh", "qemu-agent-command", vm, json.dumps(obj)],
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)["return"]

    def sh(self, vm, cmd):
        pid = self._q(vm, {"execute": "guest-exec", "arguments": {
            "path": "/bin/sh", "arg": ["-c", cmd], "capture-output": True}})["pid"]
        for _ in range(120):
            r = self._q(vm, {"execute": "guest-exec-status", "arguments": {"pid": pid}})
            if r["exited"]:
                d = lambda k: base64.b64decode(r.get(k, "")).decode(errors="replace")
                return r["exitcode"], d("out-data"), d("err-data")
            time.sleep(1)
        raise TimeoutError(vm)

    def put(self, vm, dest, data):
        h = self._q(vm, {"execute": "guest-file-open", "arguments": {"path": dest, "mode": "w"}})
        self._q(vm, {"execute": "guest-file-write", "arguments": {"handle": h, "buf-b64": base64.b64encode(data).decode()}})
        self._q(vm, {"execute": "guest-file-close", "arguments": {"handle": h}})


def run_guest(tr, node, members, collector_src, enable_archivedir=True):
    """Returns (evidence_json_text, restored_ok, before, after)."""
    vm, role = node.name, node.role
    if not harness.SYNTHETIC_NODE.fullmatch(node.node_number) or not harness.SYNTHETIC_NODE.fullmatch(node.synthetic_caller):
        raise SystemExit("refused: non-synthetic identity")
    CONF = CONF_PATHS.get(vm, globals()["CONF"])
    py = f"python3 {COLLECTOR}"
    if tr.sh(vm, f"mkdir -m 0700 {BASE}")[0] != 0:
        raise RuntimeError(f"{BASE} already exists on {vm}: an earlier run did not finish; check its rpt.conf backup first")
    try:
        before = tr.sh(vm, f"cp -p {CONF} {BACKUP} && sha256sum {CONF}")[1].split()[0]
        if enable_archivedir:
            tr.sh(vm, f"sed -i '0,/^\\[[0-9]*\\](node-main)/ s|^\\[[0-9]*\\](node-main).*|&\\narchivedir={ARCHIVE}|' {CONF}")
        tr.put(vm, COLLECTOR, collector_src)
        tr.sh(vm, f"mkdir -p {ARCHIVE}/{node.node_number}")
        tr.sh(vm, f"{py} inject --node {node.node_number} --caller {node.synthetic_caller}")
        ms = " ".join(f"--member {m}" for m in members)
        rc, evidence, err = tr.sh(vm, f"{py} collect --node {node.node_number} "
                                      f"--caller {node.synthetic_caller} --role {role} {ms} --hostname {vm} < {CONF}")
        if rc != 0:
            raise RuntimeError(f"collect failed on {vm}: {err[:200]}")
    finally:
        out = tr.sh(vm, f"{py} cleanup; rm -rf {ARCHIVE} {COLLECTOR}; cp -p {BACKUP} {CONF} && rm -f {BACKUP}; rmdir {BASE}; sha256sum {CONF}")[1]
        after = out.split()[-2] if out.split() else ""
    return evidence, after == before, before, after


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("profile", choices=sorted(harness.MANIFESTS))
    ap.add_argument("--transport", choices=("virsh", "ssh"), required=True)
    ap.add_argument("--no-enable-archivedir", action="store_true")
    a = ap.parse_args(argv)
    m = harness.load_manifest(harness.manifest_for(a.profile))
    if not m.enabled:
        raise SystemExit("manifest disabled")
    if (a.transport == "ssh") != (m.profile == "windows-mock"):
        raise SystemExit("transport does not match profile")
    tr = SshTransport() if a.transport == "ssh" else VirshTransport()
    src = (HERE / "guest_collector.py").read_bytes()
    out = EVIDENCE / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    members = sorted(n.name for n in m.nodes if n.role == "member")
    ok = True
    for n in m.nodes:
        ev, restored, b, af = run_guest(tr, n, members, src, not a.no_enable_archivedir)
        (out / f"{n.name}.json").write_text(ev)
        (out / f"{n.name}.sha256").write_text(f"before {b}\nafter {af}\n")
        print(n.name, "restored" if restored else "CONFIG MISMATCH")
        ok = ok and restored
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
