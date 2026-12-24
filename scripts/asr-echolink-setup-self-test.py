#!/usr/bin/env python3
"""Self-test for asr-echolink-setup.py (issue #160). Runs against a fake
Asterisk and temp config files; never touches /etc/asterisk."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("echolink_setup", Path(__file__).with_name("asr-echolink-setup.py"))
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

SECRET = "S3cr3t-Pa55word!"
STOCK_ECHOLINK = """[el0]
call = INVALID\t\t\t\t\t\t; Change this!
pwd = INVALID\t\t\t\t\t\t; Change this!
name = YOUR NAME\t\t\t\t\t; Change this!
qth = INVALID\t\t\t\t\t\t; Change this!
email = INVALID\t\t\t\t\t\t; Change this!
node = 000000                       ; Change this!
lat = 0.0\t\t\t\t\t\t\t; Latitude in decimal degrees
lon = 0.0
maxstns = 20
rtcptimeout = 10
astnode = 1999\t\t\t\t\t\t; Change this!
context = radio-secure
server1 = nasouth.echolink.org
server2 = naeast.echolink.org
#tryinclude "custom/echolink.conf"
"""
STOCK_MODULES = """[modules]
autoload = yes
noload  = chan_echolink.so               ; Echolink Channel Driver
noload = chan_sip.so
"""
STOCK_RPT = """[general]

[nodes]
1999 = radio@127.0.0.1/1999,NONE

[node-main](!)
rxchannel = dahdi/pseudo
erxgain = -3                        ; EchoLink receive gain adjustment
etxgain = 3                         ; EchoLink transmit gain adjustment

[1999](node-main)
rxchannel = SimpleUSB/1999
duplex = 1
"""

FAKE_ASTERISK = r"""#!/usr/bin/env python3
import json, os, re, sys
state_path = os.environ["FAKE_AST_STATE"]
state = json.load(open(state_path))
cmd = sys.argv[2] if len(sys.argv) > 2 else ""
state.setdefault("log", []).append(cmd)
def save(): json.dump(state, open(state_path, "w"))
if not state.get("running", True):
    print("Unable to connect to remote asterisk"); save(); sys.exit(1)
if cmd == "core show version":
    print("Asterisk 22.5.0+asl3")
elif cmd.startswith("module show like"):
    print(("chan_echolink.so  Echolink Channel Driver  0  Running  extended\n1 modules loaded") if state.get("loaded") else "0 modules loaded")
elif cmd == "core show channels concise":
    for i in range(state.get("sessions", 0)):
        print(f"EchoLink/{i}!radio-secure!s!1!Up!Rpt!1999!!!!3!")
    if state.get("sessions_fail"):
        print("failed"); save(); sys.exit(1)
elif cmd == "module unload chan_echolink.so":
    state["loaded"] = False; state["unloads"] = state.get("unloads", 0) + 1
    print("Unloaded chan_echolink.so")
elif cmd == "module load chan_echolink.so":
    conf = open(os.environ["FAKE_EL_CONF"]).read()
    if "pwd = REJECTME" in conf or state.get("fail_load"):
        print("Unable to load module chan_echolink.so");
    else:
        state["loaded"] = True; print("Loaded chan_echolink.so")
elif cmd == "module reload app_rpt.so":
    if state.get("fail_reload"):
        print("Module 'app_rpt.so' reload failed")
    else:
        state["rpt_reloads"] = state.get("rpt_reloads", 0) + 1; print("Module 'app_rpt.so' reloaded successfully.")
elif cmd.startswith("echolink dbget nodename"):
    if state.get("registered"):
        print("123456|N0CALL-L|192.0.2.7")
    else:
        print("Error: Entry for 123456 not found!")
save()
"""


class Env:
    def __init__(self, root: Path):
        self.root = root
        etc = root / "etc"
        (etc / "custom").mkdir(parents=True)
        self.el = etc / "echolink.conf"
        self.modules = etc / "modules.conf"
        self.rpt = etc / "rpt.conf"
        self.binary = root / "chan_echolink.so"
        self.state = root / "ast-state.json"
        self.fake = root / "asterisk"
        self.el.write_text(STOCK_ECHOLINK)
        os.chmod(self.el, 0o644)  # stock ASL3 ships it world-readable
        self.modules.write_text(STOCK_MODULES)
        self.rpt.write_text(STOCK_RPT)
        self.binary.touch()
        self.fake.write_text(FAKE_ASTERISK)
        self.fake.chmod(0o755)
        self.set_state(loaded=False, running=True)
        os.environ["FAKE_AST_STATE"] = str(self.state)
        os.environ["FAKE_EL_CONF"] = str(self.el)
        mod.ECHOLINK_CONF = self.el
        mod.CUSTOM_ECHOLINK_CONF = etc / "custom" / "echolink.conf"
        mod.MODULES_CONF = self.modules
        mod.RPT_CONF = self.rpt
        mod.MODULE_PATH = self.binary
        mod.BACKUP_ROOT = root / "backups"
        mod.AUDIT_LOG = root / "log" / "echolink-audit.jsonl"
        mod.LOCK_PATH = root / "lock" / "echolink.lock"
        mod.MESSAGES_LOG = root / "messages.log"
        mod.ASTERISK = str(self.fake)
        mod.time.sleep = lambda _s: None
        mod.tcp_reachable = lambda host, port=5200, timeout=4.0: True
        mod.port_listening = lambda port: True
        mod.os.geteuid = lambda: 0

    def set_state(self, **values):
        current = json.loads(self.state.read_text()) if self.state.exists() else {}
        current.update(values)
        self.state.write_text(json.dumps(current))

    def ast(self) -> dict:
        return json.loads(self.state.read_text())


def run(verb: str, payload: dict | None = None, actor: str = "qa_admin") -> tuple[int, dict, str]:
    argv = [verb] + (["--actor", actor] if actor else [])
    out = io.StringIO()
    old_stdin = sys.stdin
    raw = json.dumps(payload or {}).encode()
    sys.stdin = io.TextIOWrapper(io.BytesIO(raw))
    try:
        with contextlib.redirect_stdout(out):
            code = mod.main(argv)
    finally:
        sys.stdin = old_stdin
    text = out.getvalue()
    return code, json.loads(text), text


GOOD = {"call": "n0call-l", "pwd": SECRET, "name": "Test Sysop", "qth": "Lexington, KY", "email": "sysop@example.com",
        "node": "123456", "astnode": "1999", "maxstns": "10"}

checks = 0


def ok(cond: bool, label: str) -> None:
    global checks
    if not cond:
        raise AssertionError(label)
    checks += 1


with tempfile.TemporaryDirectory() as tmp:
    env = Env(Path(tmp))
    secret_seen: list[str] = []

    # Deterministic second-boundary regression; use separate fixture backups.
    boundary_root = env.root / "boundary-backups"
    seconds = 1797389999
    with mock.patch.object(mod, "BACKUP_ROOT", boundary_root), mock.patch.object(
            mod.time, "time_ns", side_effect=[seconds * 1_000_000_000 + 999_999_999,
                                             (seconds + 1) * 1_000_000_000]):
        first_boundary = mod.backup("first")
        second_boundary = mod.backup("second")
        ok(first_boundary < second_boundary, "backup IDs remain ordered across a second boundary")
        ok(second_boundary == mod.time.strftime("%Y%m%d-%H%M%S", mod.time.localtime(seconds+1)) + "-000000000",
           "backup ID uses one coherent timestamp")
        ok(len(mod.list_backups()) == 2, "both boundary backups retained")

    # --- module discovery follows astmoddir (ASL3 Debian uses the multiarch dir)
    saved = mod.MODULE_PATH
    mod.MODULE_PATH = None
    moddir = env.root / "lib" / "x86_64-linux-gnu" / "asterisk" / "modules"
    moddir.mkdir(parents=True)
    (moddir / "chan_echolink.so").touch()
    mod.ASTERISK_CONF = env.root / "asterisk.conf"
    mod.ASTERISK_CONF.write_text(f"[directories](!)\nastmoddir => {moddir}\n")
    ok(mod.module_path() == moddir / "chan_echolink.so" and mod.module_installed(), "astmoddir module found")
    mod.ASTERISK_CONF.write_text("[directories](!)\n")
    mod.MODULE_DIR_CANDIDATES = (str(env.root / "none"), str(moddir))
    ok(mod.module_installed(), "multiarch candidate found without astmoddir")
    mod.MODULE_PATH = saved

    # --- config editor: preserves comments, unrelated keys and includes
    edited = mod.set_keys(STOCK_ECHOLINK, "el0", {"call": "N0CALL-L", "port": "5198"})
    ok("call = N0CALL-L\t\t\t\t\t\t; Change this!" in edited, "inline comment kept on replaced key")
    ok(edited.rstrip().endswith('#tryinclude "custom/echolink.conf"'), "include stays last")
    ok("port = 5198" in edited and "server2 = naeast.echolink.org" in edited, "missing key appended, others kept")
    ok(mod.read_section("[a]\nk = one ; c\nk = two\n")[1]["k"] == "one", "first value wins like Asterisk")
    ok(mod.read_section("[a]\nk = semi\\;colon ; c\n")[1]["k"] == "semi;colon", "escaped semicolon parsed")

    # --- fresh native ASL3: stock placeholders, module noload, not loaded
    code, st, text = run("status", actor="")
    ok(code == 0 and st["state"] == "needs-setup", "fresh install needs setup")
    ok(st["configState"] == "disabled" and not st["loaded"], "stock noload detected")
    ok(set(st["config"]["missing"]) >= {"call", "pwd", "node"}, "placeholders reported missing")
    ok(st["config"]["fields"]["call"] == "" and st["config"]["fields"]["node"] == "", "placeholders not shown as values")
    ok(st["localNodes"] == ["1999"], "local nodes from rpt.conf")
    ok(st["gains"]["rx"] == {"db": -3.0, "source": "template", "valid": True}, "template rx gain read")
    ok(st["gains"]["tx"]["db"] == 3.0, "template tx gain read")

    # --- validation errors are plain language and never echo the password
    for bad, needle in (({**GOOD, "call": "N0CALL"}, "-L"), ({**GOOD, "pwd": "bad;pass"}, "semicolon"),
                        ({**GOOD, "astnode": "2000"}, "AllStar node"), ({**GOOD, "email": "nope"}, "email"),
                        ({**GOOD, "node": "12a"}, "node number"), ({**GOOD, "evil": "1"}, "unsupported"),
                        ({**GOOD, "name": "x;y"}, "Name")):
        code, res, text = run("apply", bad)
        ok(code == 1 and needle.lower() in res["error"].lower(), f"validation: {needle}")
        ok("bad;pass" not in text and SECRET not in text, "validation output has no password")
    ok(env.el.read_text() == STOCK_ECHOLINK, "rejected requests change nothing")

    # --- guided install
    code, res, text = run("apply", GOOD)
    ok(code == 0 and res["loaded"] and res["state"] == "running", "apply loads driver")
    ok(SECRET not in text, "apply output never contains the password")
    conf = env.el.read_text()
    ok(f"pwd = {SECRET}" in conf and "call = N0CALL-L" in conf and "astnode = 1999" in conf, "values written")
    ok("server1 = nasouth.echolink.org" in conf and '#tryinclude "custom/echolink.conf"' in conf, "unrelated lines kept")
    ok(stat.S_IMODE(env.el.stat().st_mode) == 0o640, "echolink.conf no longer world-readable once it holds the password")
    ok(mod.modules_state(env.modules.read_text()) == "enabled", "modules.conf now loads EchoLink (restart persistence)")
    ok("noload = chan_sip.so" in env.modules.read_text(), "other modules.conf entries kept")
    ok(res["config"]["passwordSet"] and "pwd" not in res["config"]["fields"], "status reports passwordSet only")
    backups = sorted(mod.BACKUP_ROOT.iterdir())
    ok(len(backups) == 1 and stat.S_IMODE(backups[0].stat().st_mode) == 0o700, "backup dir is root-only")
    ok(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in backups[0].iterdir()), "backup files 0600")
    ok((backups[0] / "echolink.conf").read_text() == STOCK_ECHOLINK, "backup taken before edit")

    # --- preconfigured: reload drops calls, so confirmation is required
    before = env.el.read_text()
    code, res, _ = run("apply", {**GOOD, "pwd": "", "qth": "Frankfort, KY"})
    ok(code == 1 and "Confirm" in res["error"] and env.el.read_text() == before, "loaded driver needs confirmDisrupt")
    code, res, text = run("apply", {**GOOD, "pwd": "", "qth": "Frankfort, KY", "confirmDisrupt": True})
    ok(code == 0 and f"pwd = {SECRET}" in env.el.read_text(), "blank password keeps stored password")
    ok("qth = Frankfort, KY" in env.el.read_text() and env.ast()["unloads"] == 1, "update reloads driver once")

    # --- no-op save: identical values do not reload the driver or churn backups
    snap_conf, snap_unloads, snap_backups = env.el.read_text(), env.ast().get("unloads", 0), len(mod.list_backups())
    code, res, text = run("apply", {**GOOD, "pwd": "", "qth": "Frankfort, KY"})
    ok(code == 0 and res.get("noChange") is True and "Nothing changed" in res["message"], "unchanged save reports no change")
    ok(env.ast().get("unloads", 0) == snap_unloads and env.el.read_text() == snap_conf, "no-op save does not reload or rewrite")
    ok(len(mod.list_backups()) == snap_backups, "no-op save makes no backup")
    ok(SECRET not in text, "no-op output has no password")
    code, res, _ = run("apply", {**GOOD, "pwd": SECRET, "qth": "Frankfort, KY"})
    ok(res.get("noChange") is True, "same password value is also a no-op")
    code, res, _ = run("apply", {**GOOD, "pwd": "", "qth": "Elsewhere, KY"})
    ok(code == 1 and "Confirm" in res["error"], "a real change still needs confirmation")
    env.el.write_text(snap_conf)

    # --- confirmation can show active EchoLink sessions
    env.set_state(sessions=2)
    code, res, text = run("status", actor="")
    ok(res["activeSessions"] == 2, "status counts active EchoLink sessions")
    env.set_state(sessions=0, sessions_fail=True)
    code, res, _ = run("status", actor="")
    ok(res["activeSessions"] is None, "unreadable sessions reported as unknown")
    ok(SECRET not in json.dumps(res), "status has no password")
    env.set_state(sessions_fail=False)

    # existing deny/permit lines (from global bans) survive an edit
    env.el.write_text(env.el.read_text().replace("context = radio-secure", "context = radio-secure\ndeny = K1BAD-L,W2BAD"))
    run("apply", {"name": "New Name", "confirmDisrupt": True})
    ok("deny = K1BAD-L,W2BAD" in env.el.read_text(), "deny list preserved")

    # --- failure + automatic rollback (driver refuses to start)
    good_conf = env.el.read_text()
    code, res, text = run("apply", {**GOOD, "pwd": "REJECTME", "confirmDisrupt": True})
    ok(code == 1 and "restored" in res.get("error", ""), f"failed start reports rollback: {res.get('error')} {code}")
    ok(env.el.read_text() == good_conf, "previous config restored after failed start")
    ok(env.ast()["loaded"], "previous driver reloaded after rollback")
    ok("REJECTME" not in text, "failed apply output has no password")

    # --- missing module binary
    env.binary.unlink()
    code, st, _ = run("status", actor="")
    ok(st["state"] == "missing" and "asl3-asterisk" in st["reason"], "missing driver reported")
    code, res, _ = run("enable", {})
    ok(code == 1 and "not installed" in res["error"], "cannot enable without driver")
    env.binary.touch()

    # --- disable / enable
    code, res, _ = run("disable", {})
    ok(code == 1 and "Confirm" in res["error"], "disable while loaded needs confirmation")
    code, res, _ = run("disable", {"confirmDisrupt": True})
    ok(code == 0 and not res["loaded"] and res["configState"] == "disabled" and res["state"] == "disabled", "disable")
    code, res, _ = run("enable", {})
    ok(code == 0 and res["loaded"] and res["configState"] == "enabled", "enable")

    # --- gains: independent RX/TX, bounded, live reload without dropping links
    unloads = env.ast()["unloads"]
    code, res, _ = run("gain", {"node": "1999", "rx": -6.3, "tx": 4})
    ok(code == 0 and res["gains"]["rx"] == {"db": -6.5, "source": "node", "valid": True}, "rx gain rounded to 0.5 dB")
    ok(res["gains"]["tx"]["db"] == 4.0 and res["gainApplied"]["live"], "tx gain independent and live")
    rpt = env.rpt.read_text()
    ok("[1999](node-main)\nrxchannel = SimpleUSB/1999\nduplex = 1\nerxgain = -6.5\netxgain = 4.0" in rpt, "gain in node stanza")
    ok("erxgain = -3                        ; EchoLink receive gain adjustment" in rpt, "template untouched")
    ok(env.ast()["unloads"] == unloads and env.ast()["rpt_reloads"] >= 1, "gain uses app_rpt reload, EchoLink stays up")
    code, res, _ = run("gain", {"node": "1999", "rx": 0, "tx": 0})
    ok(code == 0 and "erxgain = 0.0" in env.rpt.read_text() and env.rpt.read_text().count("erxgain") == 2, "unity reset edits in place")
    code, res, _ = run("gain", {"node": "1999", "rx": mod.DEFAULT_RX_GAIN, "tx": mod.DEFAULT_TX_GAIN})
    ok(res["gains"]["rx"]["db"] == -3.0 and res["gains"]["tx"]["db"] == 3.0, "default reset")
    for bad in ({"node": "1999", "rx": 13, "tx": 0}, {"node": "1999", "rx": 0, "tx": -21},
                {"node": "1999", "rx": "loud", "tx": 0}, {"node": "1999", "rx": float("nan"), "tx": 0},
                {"node": "2000", "rx": 0, "tx": 0}):
        before = env.rpt.read_text()
        code, res, _ = run("gain", bad)
        ok(code == 1 and env.rpt.read_text() == before, f"gain rejected: {bad}")
    env.set_state(fail_reload=True)
    before = env.rpt.read_text()
    code, res, _ = run("gain", {"node": "1999", "rx": 2, "tx": 2})
    ok(code == 1 and env.rpt.read_text() == before, "failed app_rpt reload restores rpt.conf")
    env.set_state(fail_reload=False)

    # Asterisk stopped: gain persists and applies at start (restart persistence)
    env.set_state(running=False)
    code, res, _ = run("gain", {"node": "1999", "rx": 1.5, "tx": -1})
    ok(code == 0 and not res["gainApplied"]["live"] and "erxgain = 1.5" in env.rpt.read_text(), "gain persists while down")
    env.set_state(running=True)
    ok(mod.node_gains(env.rpt.read_text(), "1999")["rx"]["db"] == 1.5, "gain re-read after restart")

    # --- clipping
    ok(mod.clip_warnings(6.0, 6.0) == [] and len(mod.clip_warnings(8, 0)) == 1, "clip warning above +6 dB")
    code, res, _ = run("gain", {"node": "1999", "rx": 10, "tx": 0})
    ok(any("RX gain" in w for w in res["warnings"]), "clip warning returned to UI")
    tone = [int(16384 * ((i % 8) - 3.5) / 3.5) for i in range(64)]  # ~-6 dBFS peaks
    ok(max(mod.apply_gain_to_samples(tone, 0)) == max(tone), "unity is transparent")
    ok(max(mod.apply_gain_to_samples(tone, 6.0)) == 32700 or max(mod.apply_gain_to_samples(tone, 6.0)) <= 32767, "+6 dB fits")
    loud = mod.apply_gain_to_samples(tone, 12.0)
    ok(loud.count(32767) > 0 and min(loud) == -32768, "+12 dB on -6 dBFS audio saturates (clips)")
    quiet = mod.apply_gain_to_samples(tone, -20.0)
    ok(max(abs(s) for s in quiet) <= 1640, "-20 dB attenuates by 10x")

    # --- rollback to the pre-setup backup restores stock files
    first = sorted(b["id"] for b in mod.list_backups())[0]
    ok(json.loads((mod.BACKUP_ROOT / first / "manifest.json").read_text())["reason"] == "before EchoLink setup", "original backup kept")
    code, res, _ = run("rollback", {"backupId": first})
    ok(code == 1 and "Confirm" in res["error"], "rollback while loaded needs confirmation")
    code, res, text = run("rollback", {"backupId": first, "confirmDisrupt": True})
    ok(code == 0 and env.el.read_text() == STOCK_ECHOLINK and env.modules.read_text() == STOCK_MODULES, "rollback restores")
    ok(not env.ast()["loaded"] and res["state"] == "needs-setup", "rollback leaves noload driver stopped")
    code, res, _ = run("rollback", {"backupId": "../../etc", "confirmDisrupt": True})
    ok(code == 1 and res["error"] == "Unknown backup.", "rollback id is validated")
    ok(len(mod.list_backups()) <= mod.KEEP_BACKUPS, "backups pruned")

    # --- diagnostics
    run("apply", GOOD)
    env.set_state(registered=True)
    (env.root / "messages.log").write_text("[2026-12-14] WARNING[1] chan_echolink.c: Failed to contact 203.0.113.9\n")
    code, diag, text = run("diagnose", actor="")
    byid = {c["id"]: c for c in diag["checks"]}
    ok(byid["registration"]["ok"] is True and byid["module"]["ok"] and byid["udp"]["ok"], "diagnose checks pass")
    ok("192.0.2.7" not in text and "203.0.113.9" not in text and "<ip>" in text, "diagnose hides IP addresses")
    env.set_state(registered=False)
    ok({c["id"]: c for c in run("diagnose", actor="")[1]["checks"]}["registration"]["ok"] is False, "unregistered shown")

    # --- custom include override warning
    mod.CUSTOM_ECHOLINK_CONF.write_text("[el0](+)\ncall = OTHER-L\n")
    ok(any("custom/echolink.conf" in w for w in run("status", actor="")[1]["warnings"]), "custom override warned")

    # --- privilege and lock
    mod.os.geteuid = lambda: 1000
    code, res, _ = run("apply", GOOD)
    ok(code == 1 and "root" in res["error"], "changes need root")
    mod.os.geteuid = lambda: 0
    code, res, _ = run("apply", GOOD, actor="bad actor;rm")
    ok(code == 1 and res["error"] == "Missing actor.", "actor validated")
    with mod.Lock():
        code, res, _ = run("gain", {"node": "1999", "rx": 0, "tx": 0})
        ok(code == 1 and "in progress" in res["error"], "concurrent change refused")

    # --- secrecy across everything we wrote
    audit = mod.AUDIT_LOG.read_text()
    ok(SECRET not in audit and "REJECTME" not in audit and "pwd" not in audit, "audit log has no password")
    ok(stat.S_IMODE(mod.AUDIT_LOG.stat().st_mode) == 0o640, "audit log mode")
    ok(SECRET not in run("status", actor="")[2] and SECRET not in run("backups", actor="")[2], "status/backups clean")
    ok(SECRET not in json.dumps(env.ast()), "password never passed to Asterisk CLI")


# ======================================================================
# Docker installs: the host broker runs this helper with the provisioning
# profile in its environment. Files live in the bind-mounted Asterisk config
# folder on the host; Asterisk commands go through `docker exec`.

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
log = os.environ["FAKE_DOCKER_LOG"]
with open(log, "a") as fh: fh.write(json.dumps(sys.argv[1:]) + "\n")
assert sys.argv[1] == "exec", sys.argv
container, argv = sys.argv[2], sys.argv[3:]
if container != "allstarlink3":
    print("Error: No such container: " + container, file=sys.stderr); sys.exit(1)
if argv[0] == "/usr/sbin/asterisk":
    sys.exit(subprocess.run([os.environ["FAKE_AST_BIN"], *argv[1:]]).returncode)
if argv[0] == "ls":   # module presence check: ls -d -- <fixed paths>
    assert argv[1:3] == ["-d", "--"] and all(a.endswith("/chan_echolink.so") for a in argv[3:]), argv
    if os.environ.get("FAKE_EL_MODULE") == "1": print(argv[-1])
    sys.exit(2)   # like ls: other candidates are missing
if argv[0] == "cat":
    print("  sl  local_address rem_address   st\n   0: 00000000:144E 00000000:0000 07\n   1: 00000000:144F 00000000:0000 07")
    sys.exit(0)
if argv[0] == "tail":
    print("[2026-12-18] WARNING[9] chan_echolink.c: lost contact with 198.51.100.4"); sys.exit(0)
sys.exit(2)
"""

HAND_MADE = """; Set up by hand on this node before ASR
[el0]
call = KE7WIL-L
pwd = HandMadeSecret9
name = Hand Made
qth = Somewhere, AZ
email = owner@example.com
node = 654321
astnode = 1999
maxstns = 5
server1 = nasouth.echolink.org
server2 = naeast.echolink.org
server3 = servers.echolink.org
context = radio-secure
remote_custom_key = keep-me      ; hand-made extra
"""
LOADED_MODULES = "[modules]\nautoload = yes\nload = chan_echolink.so\n"


def load_docker_helper(host_dir: Path):
    """Copy the helper beside a stand-in provisioning backend, exactly as the
    host installer places it beside the real one, and load that copy."""
    (host_dir / "asr-echolink-setup.py").write_bytes(Path(__file__).with_name("asr-echolink-setup.py").read_bytes())
    (host_dir / "asr-provisioning-backend.py").write_text(
        "import json\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
        "def load_profile(path):\n"
        "    data = json.loads(Path(path).read_text())\n"
        "    return SimpleNamespace(asterisk_container=data['asteriskContainer'], asterisk_config=Path(data['asteriskConfig']))\n")
    dspec = importlib.util.spec_from_file_location("echolink_setup_docker", host_dir / "asr-echolink-setup.py")
    dmod = importlib.util.module_from_spec(dspec)
    sys.modules[dspec.name] = dmod
    dspec.loader.exec_module(dmod)
    return dmod


def drun(dmod, verb: str, payload: dict | None = None, actor: str = "qa_admin") -> tuple[int, dict, str]:
    argv = [verb] + (["--actor", actor] if actor else [])
    out = io.StringIO()
    old_stdin = sys.stdin
    sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload or {}).encode()))
    try:
        with contextlib.redirect_stdout(out):
            code = dmod.main(argv)
    finally:
        sys.stdin = old_stdin
    return code, json.loads(out.getvalue()), out.getvalue()


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    host_dir = root / "libexec"; host_dir.mkdir()
    conf = root / "docker-volumes" / "asterisk-config"; (conf / "custom").mkdir(parents=True)
    (conf / "echolink.conf").write_text(HAND_MADE)
    os.chmod(conf / "echolink.conf", 0o600)
    (conf / "modules.conf").write_text(LOADED_MODULES)
    (conf / "rpt.conf").write_text(STOCK_RPT)
    profile = root / "container-provisioning.json"
    profile.write_text(json.dumps({"asteriskContainer": "allstarlink3", "asteriskConfig": str(conf)}))
    fake_ast = root / "asterisk"; fake_ast.write_text(FAKE_ASTERISK); fake_ast.chmod(0o755)
    fake_docker = root / "docker"; fake_docker.write_text(FAKE_DOCKER); fake_docker.chmod(0o755)
    state = root / "ast-state.json"; state.write_text(json.dumps({"loaded": True, "running": True}))
    docker_log = root / "docker.log"
    os.environ.update({"FAKE_AST_STATE": str(state), "FAKE_EL_CONF": str(conf / "echolink.conf"),
                       "FAKE_AST_BIN": str(fake_ast), "FAKE_DOCKER_LOG": str(docker_log), "FAKE_EL_MODULE": "1",
                       "ASR_CONTAINER_PROVISIONING_PROFILE": str(profile)})
    dmod = load_docker_helper(host_dir)
    dmod.DOCKER = str(fake_docker)
    dmod.BACKUP_ROOT = root / "host-backups"
    dmod.AUDIT_LOG = root / "host-log" / "echolink-audit.jsonl"
    dmod.LOCK_PATH = root / "host-lock" / "echolink.lock"
    dmod.time.sleep = lambda _s: None
    dmod.tcp_reachable = lambda host, port=5200, timeout=4.0: True
    dmod.os.geteuid = lambda: 0
    ast_state = lambda: json.loads(state.read_text())
    docker_calls = lambda: [json.loads(line) for line in docker_log.read_text().splitlines()] if docker_log.exists() else []

    # --- an existing hand-made setup is detected and shown as configured
    code, res, text = drun(dmod, "status", actor="")
    ok(code == 0 and dmod.CONTAINER == "allstarlink3" and dmod.ECHOLINK_CONF == conf / "echolink.conf", "docker: profile selects container config")
    ok(res["state"] == "running" and res["config"]["configured"] and res["config"].get("origin") == "hand-made", "docker: hand-made setup shown as configured")
    ok(any("outside ASR" in w for w in res["warnings"]), "docker: hand-made setup warned")
    ok(res["installed"] and res["loaded"], "docker: driver checks run inside the container")
    ok("HandMadeSecret9" not in text, "docker: status never returns the password")
    ok(all(call[:2] == ["exec", "allstarlink3"] for call in docker_calls()), "docker: every Asterisk call is docker exec into the Asterisk container")
    ok(not any("HandMadeSecret9" in json.dumps(call) for call in docker_calls()), "docker: password never passed to docker")

    # --- it is never overwritten silently
    code, res, _ = drun(dmod, "apply", {"name": "Changed Name"})
    ok(code == 1 and "loaded" not in res and "drops active EchoLink" in res["error"], "docker: loaded driver change needs confirm")
    state.write_text(json.dumps({"loaded": False, "running": True}))
    code, res, _ = drun(dmod, "apply", {"name": "Changed Name"})
    ok(code == 1 and "outside ASR" in res["error"], "docker: hand-made change needs explicit confirm even when stopped")
    ok((conf / "echolink.conf").read_text() == HAND_MADE and not dmod.BACKUP_ROOT.exists(), "docker: refused change wrote nothing")

    # --- restore on failure: the driver will not start with the new settings
    state.write_text(json.dumps({"loaded": True, "running": True, "fail_load": True}))
    code, res, _ = drun(dmod, "apply", {"name": "Changed Name", "confirmDisrupt": True})
    ok(code == 1 and "previous configuration was restored" in res["error"], "docker: failed start reported in plain English")
    ok((conf / "echolink.conf").read_text() == HAND_MADE, "docker: hand-made echolink.conf restored byte-for-byte")
    ok((conf / "modules.conf").read_text() == LOADED_MODULES, "docker: modules.conf restored")
    first = dmod.list_backups()[-1]
    ok(first["reason"] == "original EchoLink setup (made outside ASR)" and "echolink.conf" in first["files"], "docker: original setup backed up first")
    saved = dmod.BACKUP_ROOT / first["id"] / "echolink.conf"
    ok(saved.read_text() == HAND_MADE and stat.S_IMODE(saved.stat().st_mode) == 0o600, "docker: backup is exact and root-only")
    ok(drun(dmod, "status", actor="")[1]["config"].get("origin") == "hand-made", "docker: rolled-back apply does not count as ASR setup")

    # --- confirmed change: only the edited field changes, hand-made keys kept
    state.write_text(json.dumps({"loaded": True, "running": True}))
    code, res, _ = drun(dmod, "apply", {"name": "Changed Name", "confirmDisrupt": True})
    after = (conf / "echolink.conf").read_text()
    ok(code == 0 and res["state"] == "running" and res["message"].startswith("EchoLink settings saved"), "docker: confirmed apply works")
    ok("name = Changed Name" in after and "pwd = HandMadeSecret9" in after and "remote_custom_key = keep-me" in after
       and "; Set up by hand" in after and "maxstns = 5" in after, "docker: hand-made keys, comments and password kept")
    ok(stat.S_IMODE((conf / "echolink.conf").stat().st_mode) & 0o007 == 0, "docker: echolink.conf not world-readable")
    cmds = [c[4] for c in docker_calls() if c[2] == "/usr/sbin/asterisk"]
    ok("module unload chan_echolink.so" in cmds and "module load chan_echolink.so" in cmds, "docker: chan_echolink reloaded in the container")
    ok(res["config"].get("origin") is None and not any("outside ASR" in w for w in res["warnings"]), "docker: ASR-saved setup no longer flagged")

    # --- gain: app_rpt reloaded in the container; failed reload restores rpt.conf
    code, res, _ = drun(dmod, "gain", {"node": "1999", "rx": -1.5, "tx": 2})
    ok(code == 0 and res["gainApplied"]["live"] and "erxgain = -1.5" in (conf / "rpt.conf").read_text(), "docker: gain applied live")
    rpt_before = (conf / "rpt.conf").read_text()
    state.write_text(json.dumps({**ast_state(), "fail_reload": True}))
    code, res, _ = drun(dmod, "gain", {"node": "1999", "rx": 4, "tx": 4})
    ok(code == 1 and (conf / "rpt.conf").read_text() == rpt_before, "docker: failed app_rpt reload restores rpt.conf")
    state.write_text(json.dumps({**ast_state(), "fail_reload": False}))

    # --- rollback to the original hand-made setup
    code, res, _ = drun(dmod, "rollback", {"backupId": first["id"], "confirmDisrupt": True})
    ok(code == 0 and (conf / "echolink.conf").read_text() == HAND_MADE, "docker: rollback returns the hand-made setup")

    # --- diagnostics read the container's sockets and log
    code, diag, text = drun(dmod, "diagnose", actor="")
    byid = {c["id"]: c for c in diag["checks"]}
    ok(byid["udp"]["ok"] is True, "docker: UDP 5198/5199 seen in the container")
    ok(any("lost contact" in line for line in diag["recentErrors"]) and "198.51.100.4" not in text, "docker: container log read, IPs hidden")
    ok(dmod.udp_ports_from_proc("  sl local\n 0: 0100007F:1F90 00000000:0000 07\n") == {8080}, "docker: /proc/net/udp parsed")

    # --- module missing inside the container
    os.environ["FAKE_EL_MODULE"] = "0"
    ok(drun(dmod, "status", actor="")[1]["state"] == "missing", "docker: missing driver detected in the container")
    os.environ["FAKE_EL_MODULE"] = "1"

    # --- never follow a link out of the shared config folder
    (conf / "custom" / "echolink.conf").symlink_to("/etc/passwd")
    code, res, _ = drun(dmod, "status", actor="")
    ok(code == 1 and "not a plain file" in res["error"], "docker: symlinked config refused")
    (conf / "custom" / "echolink.conf").unlink()

    # --- a bad profile fails closed with a plain message
    os.environ["ASR_CONTAINER_PROVISIONING_PROFILE"] = str(root / "missing.json")
    code, res, _ = drun(dmod, "status", actor="")
    ok(code == 1 and "Docker setup could not be read" in res["error"], "docker: unreadable profile refused")
    del os.environ["ASR_CONTAINER_PROVISIONING_PROFILE"]

# ---------------------------------------------------------------- broker and client
bspec = importlib.util.spec_from_file_location("echolink_broker", Path(__file__).with_name("asr-container-host-broker.py"))
broker = importlib.util.module_from_spec(bspec); bspec.loader.exec_module(broker)
import base64
def breq(obj):
    return broker.read_request(io.BytesIO(json.dumps(obj).encode()))
ok(broker.PROGRAMS["echolink-setup"].endswith("/asr-echolink-setup.py"), "broker: fixed EchoLink helper path")
ok(breq({"schema": 1, "program": "echolink-setup", "args": ["status"]})["kind"] == "control", "broker: status allowed")
change = breq({"schema": 1, "program": "echolink-setup", "args": ["apply", "--actor", "admin"],
               "stdinBase64": base64.b64encode(b'{"name":"x"}').decode()})
ok(change["controlStdin"] == b'{"name":"x"}', "broker: change request forwarded on stdin")
for bad in ({"schema": 1, "program": "echolink-setup", "args": ["apply"]},
            {"schema": 1, "program": "echolink-setup", "args": ["backups"]},
            {"schema": 1, "program": "echolink-setup", "args": ["apply", "--actor", "a b;rm"]},
            {"schema": 1, "program": "echolink-setup", "args": ["status", "--actor", "admin"]},
            {"schema": 1, "program": "echolink-setup", "args": ["status"], "stdinBase64": "e30="},
            {"schema": 1, "program": "echolink-setup", "args": ["apply", "--actor", "admin"],
             "stdinBase64": base64.b64encode(b"x" * (16 * 1024 + 1)).decode()}):
    try:
        breq(bad)
    except broker.BrokerError:
        ok(True, "broker: invalid EchoLink request refused")
    else:
        raise AssertionError(f"broker accepted {bad}")

cspec = importlib.util.spec_from_file_location("echolink_client", Path(__file__).with_name("asr-container-host-control-client.py"))
client = importlib.util.module_from_spec(cspec); cspec.loader.exec_module(client)
ok(client.NAMES["allscan-reimagined-echolink-setup"] == "echolink-setup", "client: installed name maps to EchoLink program")


import socket, threading
with tempfile.TemporaryDirectory() as tmp:
    sock_path = str(Path(tmp) / "broker.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); server.bind(sock_path); server.listen(1)
    seen = {}
    def serve():
        conn, _ = server.accept()
        data = b""
        while True:
            chunk = conn.recv(65536)
            if not chunk: break
            data += chunk
        seen["request"] = json.loads(data)
        conn.sendall(json.dumps({"schema": 1, "exitCode": 1, "stdout": '{"ok": false, "error": "Enter your EchoLink password."}', "stderr": ""}).encode())
        conn.close()
    thread = threading.Thread(target=serve); thread.start()
    old = (sys.argv, sys.stdin, os.environ.get("ASR_CONTAINER_HOST_SOCKET"), os.environ.get("ASR_BROKER_TESTING"))
    os.environ.update({"ASR_CONTAINER_HOST_SOCKET": sock_path, "ASR_BROKER_TESTING": "1"})
    sys.argv = ["/usr/local/sbin/allscan-reimagined-echolink-setup", "enable", "--actor", "admin"]
    sys.stdin = io.TextIOWrapper(io.BytesIO(b""))
    err = io.StringIO()
    real_geteuid = os.geteuid
    client.os.geteuid = lambda: 33
    try:
        with contextlib.redirect_stderr(err):
            code = client.main()
    finally:
        sys.argv, sys.stdin = old[0], old[1]
        client.os.geteuid = real_geteuid
        for key, value in (("ASR_CONTAINER_HOST_SOCKET", old[2]), ("ASR_BROKER_TESTING", old[3])):
            if value is None: os.environ.pop(key, None)
            else: os.environ[key] = value
    thread.join(5); server.close()
    ok(seen["request"] == {"schema": 1, "program": "echolink-setup", "args": ["enable", "--actor", "admin"], "stdinBase64": "e30="},
       "client: change sent with stdin (empty becomes {})")
    ok(code == 1 and json.loads(err.getvalue())["error"] == "Enter your EchoLink password.", "client: helper error relayed as JSON")

print(f"EchoLink setup self-test: PASS ({checks} checks)")
