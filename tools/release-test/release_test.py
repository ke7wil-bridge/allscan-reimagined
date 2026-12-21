#!/usr/bin/env python3
"""Run only on Josh's libvirt development host, with both reserved guests idle."""
import argparse
import hashlib
import io
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import time
import uuid

HERE = Path(__file__).resolve().parent
DOMAINS = ("asr-beta-test-641893", "josh-asl3-dev-1")
FORBIDDEN = {"641890", "623121", "623122", "623123", "641893"}
STAGE_ROOT = "/var/tmp/asrplus-release-"
CODE = {
    "approve": r"^\s*sudo asrplus approve (ASRPLUS-JOIN-1:[A-Za-z0-9_=-]+)\s*$",
    "finish": r"^\s*sudo asrplus finish (ASRPLUS-OK-1:[A-Za-z0-9_=-]+)\s*$",
}


class Failure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Failure(message)


def call(args, *, data=None, timeout=60):
    # Never display command args/output: enrollment and setup may carry keys.
    try:
        result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise Failure("command unavailable or timed out") from None
    if result.returncode:
        raise Failure(f"command failed (exit {result.returncode})")
    return result.stdout.decode(errors="replace").strip()


def member_node(value):
    if not re.fullmatch(r"[0-9]{3,10}", value) or value in FORBIDDEN:
        raise argparse.ArgumentTypeError("expected a non-protected member node")
    return value


def verified_mac(domain, address, inventory):
    require(domain in DOMAINS, "domain is not allowed")
    ip = ipaddress.IPv4Address(address)
    require(ip.is_private and not (ip.is_loopback or ip.is_link_local
            or ip.is_unspecified or ip.is_reserved), "expected private guest IPv4")
    matches = []
    for row in inventory.splitlines():
        fields = row.split()
        if len(fields) == 4 and fields[2] == "ipv4":
            if fields[3].split("/")[0] == str(ip):
                if re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", fields[1]):
                    matches.append(fields[1])
    require(len(matches) == 1 and matches[0] != "00:00:00:00:00:00",
            "address not uniquely attested by allowed guest agent")
    return matches[0]


def package_data(path, expected):
    data = path.read_bytes()
    require(re.fullmatch(r"[0-9a-f]{64}", expected) is not None
            and hashlib.sha256(data).hexdigest() == expected, "package SHA256 mismatch")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        names = set()
        root = None
        for entry in archive:
            pieces = entry.name.split("/")
            require(all(re.fullmatch(r"[A-Za-z0-9_.+-]+", p) and p not in (".", "..")
                        for p in pieces), "unsafe package path")
            require(entry.isfile() or entry.isdir(), "unsafe package entry")
            require(entry.name not in names, "duplicate package entry")
            names.add(entry.name)
            root = root or pieces[0]
            require(pieces[0] == root and root.startswith("asrplus-test-"), "invalid package root")
        require(all(f"{root}/{name}" in names for name in
                    ("install.sh", "VERSION", "SHA256SUMS")), "incomplete test package")
    return data


def enrollment_code(output, action):
    matches = re.findall(CODE[action], output, re.MULTILINE)
    require(len(matches) == 1, "missing or ambiguous enrollment code")
    return matches[0]


def wait(label, fn, seconds=120):
    deadline = time.monotonic() + seconds
    while True:
        try:
            if fn():
                return
        except Failure:
            pass
        if time.monotonic() >= deadline:
            raise Failure(f"{label} did not become ready")
        time.sleep(3)


class Guest:
    def __init__(self, domain, ip, user, node, run_id):
        self.domain, self.ip, self.user, self.node = domain, str(ipaddress.IPv4Address(ip)), user, node
        self.stage = STAGE_ROOT + run_id
        self.mac = verified_mac(domain, ip, call(
            ["virsh", "domifaddr", domain, "--source", "agent"]))
        self.staged = False
        self.baseline = False
        self.install_attempted = False

    def run(self, *args, data=None, timeout=60):
        # Revalidate at every command; no guessed endpoints, ProxyJump or
        # relaxed host checks. The guest must see its attested NIC and IP.
        require(call(["virsh", "domstate", self.domain]) == "running", "guest stopped")
        require(verified_mac(self.domain, self.ip, call(
            ["virsh", "domifaddr", self.domain, "--source", "agent"])) == self.mac,
            "guest address changed")
        guard = (
            'set -eu; set -- $SSH_CONNECTION; test "$3" = ' + shlex.quote(self.ip)
            + '; grep -Fxl ' + shlex.quote(self.mac)
            + ' /sys/class/net/*/address >/dev/null; exec sudo -n -- '
            + shlex.join(args))
        return call(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                     "-o", "ConnectTimeout=8", "-o", "ConnectionAttempts=1",
                     "-o", "ProxyCommand=none", "-o", "ProxyJump=none",
                     "-o", "ControlMaster=no", "-o", "ControlPath=none",
                     "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
                     "-o", "PermitLocalCommand=no", "-o", f"HostName={self.ip}",
                     f"{self.user}@{self.ip}", guard], data=data, timeout=timeout)

    def preflight(self):
        self.run("bash", "-s", "--", "preflight", self.node,
                 data=(HERE / "guest.sh").read_bytes())

    def upload(self, name, data):
        self.run("bash", "-c", 'umask 077; cat > "$1"', "upload",
                 self.stage + "/" + name, data=data, timeout=180)

    def prepare(self, data):
        self.run("mkdir", "-m", "0700", "--", self.stage)
        self.staged = True
        self.upload("guest.sh", (HERE / "guest.sh").read_bytes())
        self.helper("baseline")
        self.baseline = True
        self.upload("package.tar.gz", data)

    def helper(self, action, *args):
        return self.run("bash", self.stage + "/guest.sh", action, self.node, *args,
                        timeout=180)

    def install(self):
        self.install_attempted = True
        self.helper("install")

    def capacity(self):
        try:
            value = json.loads(self.run("asrplus-capacity", "--json", "status"))
            require(isinstance(value, dict), "invalid capacity status")
            return value
        except (ValueError, TypeError):
            raise Failure("invalid capacity status") from None

    def finish_stage(self):
        self.run("rm", "-rf", "--", self.stage)
        self.staged = False


def installed(status):
    return (status.get("phase") == "installed" and not status.get("message")
            and status.get("enforce") is True and status.get("limit") == 1)


def enforced(status):
    live = status.get("live") or {}
    return (installed(status) and status.get("restartNeeded") is False
            and live.get("available") is True and live.get("reconciled") is True
            and live.get("enforce") is True and live.get("limit") == 1
            and live.get("connected") == 0 and not live.get("problem"))


PROBE = r'''
# Read the Asterisk-created runtime generation without modifying the ledger.
# Never reconcile or fabricate a generation. Only synthetic local reservations,
# no RF, external nodes, dial or actual link commands.
import sqlite3, subprocess, sys
db = sqlite3.connect("file:/var/lib/asrplus-capacity/admission.db?mode=ro", uri=True)
generation, = db.execute("SELECT runtime_generation FROM runtime_state WHERE id=1").fetchone()
db.close()
pid = subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", "asterisk"], text=True).strip()
assert pid.isdigit() and pid != "0" and generation.startswith(pid + "-")
subprocess.run(["runuser", "-u", "asterisk", "--", "python3", "-c", sys.argv[1], generation], check=True)
'''
ADMISSION = r'''
import json, socket, sys, uuid
gen = sys.argv[1]
def request(data):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
        s.settimeout(3)
        s.connect("/run/asrplus-capacity/admission.sock")
        s.sendall(json.dumps(data).encode())
        return json.loads(s.recv(16384))
def base():
    token = "release-test-" + uuid.uuid4().hex
    return dict(token=token, channel_id=token, runtime_generation=gen)
def reserve(b):
    return request(dict(b, operation="reserve", ingress="echolink",
                        identity="release-test-local-only", identity_verified=True))
a, b = base(), base()
attempted = [a, b]
try:
    first = reserve(a)
    assert first.get("ok") is True and first.get("decision") == "admit", first
    full = reserve(b)
    assert full.get("ok") is False and full.get("decision") == "deny" and full.get("reason") == "capacity", full
    assert request(dict(a, operation="release")).get("ok") is True
    c = base()
    attempted.append(c)
    assert reserve(c).get("ok") is True
finally:
    for item in attempted:
        request(dict(item, operation="release"))
'''


class Results:
    def __init__(self):
        self.rows = []

    def step(self, name, fn, *, required=True):
        try:
            fn()
        except (Failure, ValueError, OSError, tarfile.TarError, AssertionError, KeyboardInterrupt) as exc:
            # No remote stderr or credentials in reports.
            self.rows.append((name, "FAIL", str(exc) if isinstance(exc, Failure)
                              else type(exc).__name__))
            if required:
                raise Failure(name) from None
            return False
        self.rows.append((name, "PASS", ""))
        return True

    def print(self):
        print(f"{'CHECK':53} RESULT  DETAIL")
        for name, result, detail in self.rows:
            print(f"{name:53} {result:7} {detail}")


def release(args, results):
    guests = []
    master = member = None
    try:
        require(args.master_ip != args.member_ip, "guest addresses must differ")
        # Explicit confirmation required; never start, clone, snapshot or stop a VM.
        require(args.confirm_dev_only, "confirm both dev VMs are reserved and idle")
        inventory = call(["virsh", "list", "--all"])
        require(all(re.search(r"^\s*\d+\s+" + domain + r"\s+running\s*$", inventory, re.M)
                    for domain in DOMAINS), "both allowed guests must already be running")
        data = package_data(args.package, args.sha256)
        run_id = uuid.uuid4().hex
        master = Guest(DOMAINS[0], args.master_ip, args.ssh_user, "641893", run_id)
        member = Guest(DOMAINS[1], args.member_ip, args.ssh_user, args.member_node, run_id)
        guests = [master, member]
        require(master.mac != member.mac, "guest identities collide")
        # Confirm route before creating an enrollment key or approving anything.
        route = master.run("ip", "-4", "route", "get", member.ip)
        require(re.search(r"\bsrc\s+" + re.escape(master.ip) + r"\b", route),
                "master must reach the attested member using its attested IP")
        for g in guests:
            results.step(g.domain + " clean preflight", g.preflight)
        for g in guests:
            results.step(g.domain + " preserve baseline", lambda g=g: g.prepare(data))
        for g in guests:
            results.step(g.domain + " install package", g.install)
            results.step(g.domain + " health after installation", lambda g=g: g.helper("health"))
        results.step("Create master", lambda: master.run("asrplus", "create", "--node",
                      master.node, "--name", "ASRPlus release test"))

        def join():
            code = enrollment_code(member.run("asrplus", "join", "--node", member.node,
                                               "--address", member.ip), "approve")
            # Read codes through stdin; avoid recording them in SSH/sudo
            # command audit logs (and never print the returned code).
            approval = enrollment_code(master.run(
                "bash", "-c", 'IFS= read -r code; exec asrplus approve "$code"',
                data=(code + "\n").encode()), "finish")
            member.run("bash", "-c", 'IFS= read -r code; exec asrplus finish "$code" --allow-from "$1"',
                       "finish", master.ip, data=(approval + "\n").encode())
        results.step("Join member with restricted SSH key", join)
        results.step("Master reaches member via signed SSH", lambda: wait("member online",
                     lambda: re.search(r"\(node " + member.node + r"\): online\b",
                                       master.run("asrplus", "status")) is not None))
        results.step("Dashboard user reads network and live status",
                     lambda: wait("dashboard files", lambda: master.helper("dashboard", member.node) == ""))
        for g in guests:
            results.step(g.domain + " setup/SSH health", lambda g=g: g.run("asrplus", "check"))
            results.step(g.domain + " runtime health", lambda g=g: g.helper("health"))
        results.step("Enable limit=1 on both through master", lambda: master.run(
            "asrplus-capacity", "--json", "set", "--enforce", "on", "--limit", "1",
            "--nodes", master.node, member.node))
        for g in guests:
            results.step(g.domain + " capacity installed", lambda g=g: wait(
                "patched capacity module", lambda: installed(g.capacity())))
            results.step(g.domain + " Asterisk file access (#695)", lambda g=g: g.helper("capacity-files"))
            results.step(g.domain + " restart Asterisk", lambda g=g: g.helper("restart"))
            results.step(g.domain + " Asterisk/SSH/dashboard healthy", lambda g=g: wait(
                "runtime health", lambda: g.helper("health") == ""))
            results.step(g.domain + " live enforcement/reconciled", lambda g=g: wait(
                "live enforcing admission service", lambda: enforced(g.capacity())))
            results.step(g.domain + " admit, refuse at limit, release", lambda g=g: g.run(
                "python3", "-c", PROBE, ADMISSION))
        # Require a new pull, not a cached pre-restart online badge.
        after = int(master.run("date", "+%s"))
        results.step("Master still reaches member after capacity restarts", lambda: wait(
            "member online after restart", lambda: re.search(
                r"\(node " + member.node + r"\): online\b", master.run("asrplus", "status")) is not None
            and master.run("python3", "-c",
                'import json,sys; assert int(json.load(open(sys.argv[1]))["generated_epoch"]) >= int(sys.argv[2])',
                "/var/lib/asrplus/remote-status/n" + member.node + ".json", str(after)) == ""))
    except (Failure, ValueError, OSError, tarfile.TarError, KeyboardInterrupt) as exc:
        results.rows.append(("Release sequence completed", "FAIL",
                             str(exc) if isinstance(exc, Failure) else type(exc).__name__))
    else:
        results.rows.append(("Release sequence completed", "PASS", ""))
    finally:
        # Turn both off locally even if the master/member enrollment broke.
        # Keep successful cleanup distinct from any failed product assertion.
        for g in reversed(guests):
            if not g.staged:
                continue
            if not g.install_attempted:
                results.step(g.domain + " remove staging", g.finish_stage, required=False)
                continue
            restored = results.step(g.domain + " remove capacity and restore stock",
                                    lambda g=g: g.helper("remove-capacity"), required=False)
            if not restored:
                restored = results.step(g.domain + " emergency baseline recovery",
                                        lambda g=g: g.helper("repair"), required=False)
            if restored and results.step(g.domain + " uninstall and verify clean",
                                         lambda g=g: g.helper("uninstall"), required=False):
                results.step(g.domain + " remove staging", g.finish_stage, required=False)
            else:
                results.rows.append((g.domain + " cleanup incomplete", "FAIL",
                                     "Retained private recovery staging " + g.stage))
        results.step("Final allowed VM inventory", lambda: require(
            all(re.search(r"^\s*\d+\s+" + domain + r"\s+running\s*$",
                          call(["virsh", "list", "--all"]), re.M) for domain in DOMAINS),
            "allowed VM state changed"), required=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="trusted package digest")
    parser.add_argument("--master-ip", required=True)
    parser.add_argument("--member-ip", required=True)
    parser.add_argument("--member-node", type=member_node, required=True)
    parser.add_argument("--ssh-user", required=True)
    parser.add_argument("--confirm-dev-only", action="store_true",
                        help="both listed dev guests are reserved, clean and idle")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", args.ssh_user):
        parser.error("invalid SSH username")
    # SIGTERM gets the same bounded recovery path as Ctrl-C.
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    results = Results()
    # Unlike a file in /tmp, this user-runtime path cannot be precreated by
    # another user; an interrupted invocation releases the advisory lock.
    lock_path = Path.home() / ".asrplus-release-test.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("another release test is running")
        release(args, results)
    results.print()
    return int(any(row[1] == "FAIL" for row in results.rows))


if __name__ == "__main__":
    sys.exit(main())
