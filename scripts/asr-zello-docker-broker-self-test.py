#!/usr/bin/env python3
"""Zello on Docker (#891): broker/client allow-list and host contract. No host changes."""
import ast
import importlib.util
import io
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


broker = load("zello_broker", "asr-container-host-broker.py")


def request(command, payload):
    raw = json.dumps({"schema": 1, "command": command, "payload": payload}).encode()
    return broker.read_request(io.BytesIO(raw))


plan = {"bridgeId": "zello", "username": "u", "channel": "c", "issuer": "i",
        "wsEndpoint": "wss://zello.io/ws"}
assert request("zello-plan", plan)["kind"] == "setup"
# The page adds its own request identifier to every setup payload (found live on 641890).
rid = "server-0123456789abcdef"
for command, payload in (("zello-plan", plan), ("zello-install", dict(plan, planDigest="a" * 64, password="x", privateKey="y")),
                         ("zello-retire-plan", {"bridgeId": "zello"}),
                         ("zello-retire", {"bridgeId": "zello", "planDigest": "a" * 64, "confirmation": "REMOVE ZELLO"})):
    assert request(command, dict(payload, _requestId=rid))["kind"] == "setup", command
assert request("zello-install", dict(plan, planDigest="a" * 64, password="x", privateKey="y"))["kind"] == "setup"
assert request("zello-retire-plan", {"bridgeId": "zello"})["kind"] == "setup"
assert request("zello-retire", {"bridgeId": "zello", "planDigest": "a" * 64, "confirmation": "REMOVE ZELLO"})
for command, payload in (("zello-plan", dict(plan, password="x")),   # credentials never on a plan
                         ("zello-install", dict(plan, extra=1)),
                         ("zello-retire-plan", {"bridgeId": "zello", "x": 1}),
                         ("zello-retire", {"bridgeId": "zello", "privateKey": "k"})):
    try:
        request(command, payload)
    except broker.BrokerError:
        pass
    else:
        raise AssertionError("unsupported field accepted: " + command)

# Read-only dashboard program: no arguments, nothing else.
broker.validate_control("zello-dashboard", [])
try:
    broker.validate_control("zello-dashboard", ["--x"])
except broker.BrokerError:
    pass
else:
    raise AssertionError("dashboard arguments accepted")
broker.validate_control("service-status", ["show-batch", "allscan-reimagined-zello-isolated.service",
                                          "p25gateway-qa.service"])

# The container client forwards the same commands; the host installer ships the files.
client_text = (HERE / "asr-container-host-client.py").read_text()
client_commands = ast.literal_eval(re.search(r"COMMANDS = (\{.*?\n\})", client_text, re.S).group(1))
assert {"zello-plan", "zello-install", "zello-retire-plan", "zello-retire"} <= client_commands
installer = load("zello_host_install", "asr-container-host-install.py")
for name in ("asr-bridge-setup-zello.py", "asr-bridge-setup-zello-install.py",
             "asr-bridge-setup-zello-isolated.py", "asr-container-zello-dashboard.py",
             "asr-zello-session-patch.py"):
    assert name in installer.HOST_FILES and (HERE / name).is_file()
for name in installer.ZELLO_ISOLATED_FILES:
    assert (HERE / name).is_file(), name
assert (HERE / "systemd" / installer.ZELLO_UNIT).is_file()
updater_text = (HERE / "asr-container-updater.py").read_text()
for name in ("asr-bridge-setup-zello-isolated.py", "asr-container-zello-dashboard.py"):
    assert name in updater_text

# Credentials never travel in argv or in the broker's results.
assert "argv" not in re.findall(r"zello", client_text, re.I) and "password" not in client_text
reapply = (HERE.parent / "docker/layered-reapply.sh").read_text()
for verb in ("zello-plan", "zello-install", "zello-retire-plan", "zello-retire"):
    assert re.search(r"asr-bridge-setup-helper\.py " + verb + r"\n", reapply), verb
assert "allscan-reimagined-zello-dashboard" in reapply
assert "/etc/allscan-reimagined /etc/systemd/system" in (HERE / "asr-container-host-install.py").read_text(), "broker unit must be able to write the root-only /etc/allscan-reimagined journals"
print("Zello on Docker broker allow-list, dashboard read, host files and sudoers: PASS")

# Pending-journal yes/no for the Settings page (journals stay host-only).
import subprocess, sys as _sys, tempfile
src = (HERE / "asr-container-zello-dashboard.py").read_text()
assert '["--pending"]' in (HERE / "asr-container-host-broker.py").read_text()
mod = load("zello_dash_pending", "asr-container-zello-dashboard.py")
import os as _os, io, contextlib
def ask(base_files):
    with tempfile.TemporaryDirectory() as d:
        for n in base_files:
            open(_os.path.join(d, n), "w").write("{\"secret\":\"x\"}")
        real = _os.path.join
        mod.__dict__["os"].path.lexists  # sanity
        orig = mod.pending.__globals__["os"].path.lexists
        mod.pending.__globals__["os"].path.lexists = lambda p: orig(p.replace("/etc/allscan-reimagined", d))
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert mod.pending() == 0
        finally:
            mod.pending.__globals__["os"].path.lexists = orig
        return buf.getvalue()
assert ask([]) == "no\n"
assert ask(["zello-retire-pending.json"]) == "yes\n" and ask(["zello-install-pending.json"]) == "yes\n"
assert "secret" not in ask(["zello-retire-pending.json"])
for php in sorted((HERE.parent / "compat").glob("*/asr-settings/settings-controller.php")):
    text = php.read_text()
    assert text.count("|| asrSettingsZelloPendingOnHost()") == 2, php
    assert "zelloPending" in text, php
assert '"zelloPending": 1' in (HERE / "asr-container-host-install.py").read_text()
print("Zello Docker pending-journal flag (host answer, all compat copies): PASS")
