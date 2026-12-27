#!/usr/bin/env python3
"""Zello host lifecycle on a Docker node: Asterisk is a container, never asterisk.service."""
from pathlib import Path
import runpy
import subprocess

iso = runpy.run_path(str(Path(__file__).with_name("asr-bridge-setup-zello-isolated.py")))
Host = iso["HostLifecycle"]
calls = []
state = {"running": "true", "rpt": "NODE 1013 STATISTICS"}


def runner(argv, **kwargs):
    calls.append(list(argv))
    out, rc = "", 0
    if argv[:2] == ["/usr/bin/docker", "inspect"]:
        out = state["running"]
    elif argv[:3] == ["/usr/bin/docker", "exec", "allstarlink3"]:
        out = state["rpt"]
    elif "show" in argv and "--value" in argv:
        out = "not-found" if "LoadState" in " ".join(argv) else "inactive"
    elif argv[:2] == ["/usr/bin/docker", "ps"]:
        out = ""
    return subprocess.CompletedProcess(argv, rc, out + "\n", "")


class Egress(dict):
    pass


egress = {"installed": lambda: False}
host = Host(4000, runner=runner, egress=egress, container="allstarlink3",
            wall=lambda: 1000.0, sleep=lambda _: None)
host.preflight()
assert ["/usr/bin/docker", "inspect", "--format", "{{.State.Running}}", "allstarlink3"] in calls
assert not any("asterisk.service" in " ".join(c) for c in calls), "Docker nodes must not touch asterisk.service"
calls.clear()
host.start(changed=True)
assert ["/usr/bin/docker", "restart", "allstarlink3"] in calls, calls
assert not any(c[:2] == ["/usr/bin/systemctl", "restart"] and "asterisk.service" in c for c in calls)
calls.clear()
out, rc = host.asterisk_rx("rpt stats 1013")
assert calls == [["/usr/bin/docker", "exec", "allstarlink3", "asterisk", "-rx", "rpt stats 1013"]], calls
assert rc == 0 and "NODE 1013 STATISTICS" in out
state["running"] = "false"
assert host.asterisk_active() is False
try:
    Host(4000, runner=runner, egress=egress, container="allstarlink3").preflight()
except RuntimeError as error:
    assert "Asterisk must be active" in str(error)
else:
    raise AssertionError("preflight passed with Asterisk container stopped")
calls.clear()
native = Host(4000, runner=runner, egress=egress, container=None)
state["running"] = "true"
native.asterisk_rx("rpt stats 1013")
native.asterisk_restart()
assert calls[0][0] == "/usr/sbin/asterisk" and ["/usr/bin/systemctl", "restart", "asterisk.service"] == calls[1], calls
print("ASR Zello Docker lifecycle self-test: ok")
