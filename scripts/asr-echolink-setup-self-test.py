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

print(f"EchoLink setup self-test: PASS ({checks} checks)")
