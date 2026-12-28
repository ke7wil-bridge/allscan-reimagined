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
        out = "Node\n----\n641890\n" if argv[-1] == "rpt localnodes" else state["rpt"]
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

# Restart/recreate of the Asterisk container must stop the pair so systemd
# starts a fresh generation (new namespace, new fence). Reboot ordering waits.
import asyncio
mgr = runpy.run_path(str(Path(__file__).with_name("asr-zello-service-manager.py")))
ids = ["abc 2026-01-01 true"]
async def fake_docker(*args, **kwargs):
    value = ids[0]
    return (0, value) if value else (1, "")
mgr["container_identity"].__globals__["docker"] = fake_docker
async def watch_case():
    stop, changed = asyncio.Event(), asyncio.Event()
    task = asyncio.create_task(mgr["watch_container"]("allstarlink3", stop, changed, interval=.01))
    await asyncio.sleep(.05)
    assert not stop.is_set()
    ids[0] = "def 2026-01-02 true"   # recreated
    await asyncio.wait_for(task, 1)
    assert stop.is_set() and changed.is_set()
    ids[0] = ""                      # not running yet: wait gives up with a clear error
    try:
        await mgr["wait_container"]("allstarlink3", seconds=0)
    except ValueError as error:
        assert "not running" in str(error)
    else:
        raise AssertionError("missing container accepted")
asyncio.run(watch_case())
print("ASR Zello Docker lifecycle self-test: ok")

# Docker path mapping (#891): web-visible ASR config is mapped, root-only service
# files stay at their real host path (the systemd manager reads them there).
legacy = runpy.run_path(str(Path(__file__).with_name("asr-bridge-setup-zello-install.py")))
class FakeBackend:
    @staticmethod
    def map_path(root, logical):
        return Path("/mapped") / logical.lstrip("/") if logical.startswith("/etc/allscan-reimagined") else Path(logical)
legacy["planner"].provisioning_backend = lambda: FakeBackend
rooted = legacy["rooted"]
assert rooted(Path("/"), "/etc/allscan-reimagined/config.json") == Path("/mapped/etc/allscan-reimagined/config.json")
for host_only in sorted(legacy["HOST_ONLY"]):
    assert rooted(Path("/"), host_only) == Path(host_only), host_only
assert iso["MANAGER"] in legacy["HOST_ONLY"] and iso["PENDING"] in legacy["HOST_ONLY"] and iso["RETIRE_PENDING"] in legacy["HOST_ONLY"]
print("ASR Zello Docker host-only path mapping: ok")

# chan_usrp and the stock web directory are checked where they really are (#891).
planner = runpy.run_path(str(Path(__file__).with_name("asr-bridge-setup-zello.py")))
class FakeProfile:
    asterisk_container = "allstarlink3"
class FakeLoader:
    profile = FakeProfile()
    @classmethod
    def load_profile(cls):
        return cls.profile
    @staticmethod
    def map_path(root, logical):
        return Path(logical)
planner["chan_usrp_present"].__globals__["provisioning_backend"] = lambda: FakeLoader
seen = []
def runner(argv, **kwargs):
    seen.append(list(argv))
    return subprocess.CompletedProcess(argv, 0, "/usr/lib/x86_64-linux-gnu/asterisk/modules/chan_usrp.so\n", "")
assert planner["chan_usrp_present"](Path("/"), runner=runner) is True
assert seen == [["/usr/bin/docker", "exec", "allstarlink3", "find", "/usr/lib", "-maxdepth", "5",
                 "-path", "*/asterisk/modules/chan_usrp.so"]], seen
assert planner["chan_usrp_present"](Path("/"), runner=lambda a, **k: subprocess.CompletedProcess(a, 0, "", "")) is False
assert planner["stock_web_dir"](Path("/")) == "/var/www/html/allscan"   # Docker: not required on the host
print("ASR Zello Docker planner checks (chan_usrp in container, stock web dir): ok")

# Docker policy directory comes from the web container's own state mount.
base = {"schema": 1, "trustedImage": "sha256:"+"a"*64, "runtimeImage": "sha256:"+"b"*64,
        "uid": 994, "gid": 970, "asteriskContainer": "allstarlink3"}
pdir = "/var/lib/docker/volumes/x_state/_data/admin"
_, _, mounts = mgr["plan"]({**base, "policyDir": pdir})
assert (Path(pdir), "/policy", True) in mounts["trusted"]
for bad in ("relative/p", "/var/../etc", "/a"):
    try:
        mgr["validate"]({**base, "policyDir": bad}); raise SystemExit("bad policyDir accepted")
    except ValueError:
        pass
try:
    mgr["validate"]({k: v for k, v in {**base, "policyDir": pdir}.items() if k != "asteriskContainer"}); raise SystemExit("policyDir without container accepted")
except ValueError:
    pass
# Egress calls on Docker are scoped to the Asterisk container namespace.
calls = []
eg = {"use_container_namespace": lambda p: calls.append(p), "installed": lambda: False, "remove_owned": lambda u: None}
hl = iso["HostLifecycle"](994, egress=eg, container="allstarlink3"); hl.fence_ready = False
hl.fence()["installed"](); hl.fence()
assert len(calls) == 1 and calls[0][2] == "allstarlink3", calls
print("ASR Zello Docker policy dir and egress namespace: ok")

# Docker restart waits (bounded) for Asterisk to answer before callers verify.
LISTING = "Node\n----\n641890\n"
def restart_lifecycle(fail_first, listing=LISTING):
    state = {"n": 0, "cmds": []}
    def runner(args, **k):
        state["cmds"].append(args)
        if args[:3] == ["/usr/bin/docker", "exec", "allstarlink3"]:
            state["n"] += 1
            if state["n"] <= fail_first:
                return subprocess.CompletedProcess(args, 1, "", "no console")
            return subprocess.CompletedProcess(args, 0, listing, "")
        return subprocess.CompletedProcess(args, 0, "", "")
    sleeps = []
    hl = iso["HostLifecycle"](994, runner=runner, egress={"installed": lambda: False}, container="allstarlink3",
                              sleep=sleeps.append)
    return hl, state, sleeps
hl, state, sleeps = restart_lifecycle(3)
hl.asterisk_restart()
assert state["n"] == 4 and len(sleeps) == 3 and state["cmds"][0][:3] == ["/usr/bin/docker", "restart", "allstarlink3"]
hl, state, sleeps = restart_lifecycle(10**6)
try:
    hl.asterisk_restart(); raise SystemExit("never-ready restart passed")
except RuntimeError as exc:
    assert "did not answer" in str(exc)
assert state["n"] == 90   # bounded
# A still-registered private node is NOT hidden by the wait: verification stays strict.
hl, state, _ = restart_lifecycle(0, "Node\n----\n641890\n1013\n")
hl.asterisk_restart(); hl.asterisk_active = lambda: True
try:
    hl.verify_retired_node(1013); raise SystemExit("registered node accepted")
except RuntimeError as exc:
    assert "still registered" in str(exc)
hl, state, _ = restart_lifecycle(0)
hl.asterisk_active = lambda: True
hl.verify_retired_node(1013)
print("ASR Zello Docker restart wait and strict retired-node check: ok")
