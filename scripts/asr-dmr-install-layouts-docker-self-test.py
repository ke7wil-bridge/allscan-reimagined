#!/usr/bin/env python3
"""Run the real managed DMR installer as root on a standard and a Docker layout.

The other DMR installer tests use a sandbox root, which skips every check that
applies only to an installed node. This one starts a throwaway, network-less
container, builds a fake host inside it and calls the installer exactly as the
root helper does. Only systemd, Docker and Asterisk themselves are simulated.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IMAGE = os.environ.get(
    "ASR_QA_PYTHON_IMAGE", "python:3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f")
LIBEXEC = Path("/usr/local/libexec/allscan-reimagined")
MAIN, NODE = "623123", "1001"

SYSTEMCTL = '''#!/usr/local/bin/python3
import json, pathlib, re, sys, time
args = sys.argv[1:]; state = pathlib.Path("/run/fake-active.json")
with open("/run/fake-calls.log", "a") as log: log.write("systemctl " + " ".join(args) + "\\n")
active = set(json.loads(state.read_text())) if state.exists() else set()
units = [a for a in args if a.endswith(".service")]
def runtime(unit, up):
    text = pathlib.Path("/etc/systemd/system/" + unit)
    owner = re.search(r"^# ASR-BRIDGE-OWNER: (\\S+) (\\S+)$", text.read_text(), re.M) if text.exists() else None
    if not owner: return
    identity, creation = owner.groups()
    if unit.startswith("asr-dmr-mmdvm-"):
        home, files = pathlib.Path("/run/asr-direct-dmr-" + identity), {"tgif-health": "ok"}
    elif unit.startswith("asr-dmr-admin-"):
        home = pathlib.Path("/run/asr-standalone-admin/" + identity)
        files = {".asr-bridge-owner.json": json.dumps({"schema": 1, "ownership": "asr",
            "createdBy": "allscan-reimagined-bridge-installer", "bridgeId": identity, "creationId": creation}),
            "capabilities.json": json.dumps(dict({k: True for k in ("healthy", "listClients", "kickClient",
            "kickRequiresCurrentSession", "banClient", "unbanClient", "listBans", "kickAllowsImmediateReconnect")},
            schema=1, bridgeId=identity, mode="dmr", kickContract="disconnect-until-reconnect",
            banContract="global-timed-v1", heartbeatEpoch=int(time.time()), appliedPolicyDigest="0" * 64))}
    else: return
    home.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        if up: (home / name).write_text(data)
        else: (home / name).unlink(missing_ok=True)
fail = pathlib.Path("/run/fake-fail")
if args and args[0] == "restart" and units and fail.exists() and fail.read_text() in units[0]: sys.exit(1)
if args and (args[0] in ("restart", "start") or (args[0] == "enable" and "--now" in args)):
    for u in units: active.add(u); runtime(u, True)
elif args and args[0] == "disable":
    for u in units: active.discard(u); runtime(u, False)
elif args and args[0] == "is-active": sys.exit(0 if set(units) <= active else 3)
elif args and args[0] == "show":
    value = "active" if units[0] in active else "inactive"
    if "--value" in args: print(value)
    else: print("ActiveState=" + value); print("UnitFileState=" + ("enabled" if value == "active" else "disabled"))
state.write_text(json.dumps(sorted(active)))
'''
DOCKER = '''#!/usr/local/bin/python3
import json, sys, subprocess
args = sys.argv[1:]
with open("/run/fake-calls.log", "a") as log: log.write("docker " + " ".join(args) + "\\n")
ids = {"web": "a" * 64, "ast": "b" * 64}
mounts = {"web": ("/srv/asr", "/etc/allscan-reimagined"), "ast": ("/srv/asterisk", "/etc/asterisk")}
if args[0] == "inspect":
    rows = []
    for name in mounts:
        if name in args or ids[name] in args:
            source, destination = mounts[name]
            rows.append({"Id": ids[name], "Name": "/" + name, "State": {"Running": True},
                "Mounts": [{"Type": "bind", "RW": True, "Source": source, "Destination": destination}]})
    print(json.dumps(rows))
elif args[0] == "ps":
    for name in ids: print(ids[name] + " " + name if "--no-trunc" in args else name)
elif args[0] == "exec" and args[2] != "sh": sys.exit(subprocess.run(["/usr/sbin/asterisk", *args[3:]]).returncode)
'''
ASTERISK = '''#!/bin/sh
rpt=/etc/asterisk/rpt.conf; [ -d /srv/asterisk ] && rpt=/srv/asterisk/rpt.conf
case "$2" in
  "rpt stats "*) node=${2##* }; grep -q "^\\[$node\\]" "$rpt" && echo "NODE $node STATISTICS";;
  "module show"*) echo chan_usrp.so;;
esac
'''


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text); path.chmod(0o755)


def inside(layout: str) -> None:
    docker = layout == "docker"
    if docker:  # exactly the files a Docker host receives, so a missing one is noticed
        listed = re.search(r"(?m)^HOST_FILES = (\(.*\))$", (HERE / "asr-container-updater.py").read_text())
        (LIBEXEC / "bridge-relays").mkdir(parents=True)
        for name in (*ast.literal_eval(listed.group(1)), "bridge-relays/asr-tgif-standalone-relay.py"):
            shutil.copy(HERE / name, LIBEXEC / name)
    else:
        shutil.copytree(HERE, LIBEXEC, ignore=shutil.ignore_patterns("*self-test*", "__pycache__"))
    shutil.copy(HERE.parent / "runtime/dmr/asr-tgif-dmr-proxy.py", LIBEXEC)
    executable(Path("/usr/bin/systemctl"), SYSTEMCTL)
    executable(Path("/usr/sbin/asterisk"), ASTERISK)
    executable(Path("/usr/bin/ss"), "#!/bin/sh\n")  # nothing listens in this container
    subprocess.run(["useradd", "-r", "-U", "asr-bridge"], check=True)
    config = Path("/srv/asr" if docker else "/etc/allscan-reimagined")
    asterisk = Path("/srv/asterisk" if docker else "/etc/asterisk")
    for path in (config, asterisk, Path("/opt/allscan-reimagined-bridges")):
        path.mkdir(parents=True)
    for name in ("", "/bridge-setup", "/bridge-creation-intents"):
        Path("/var/lib/allscan-reimagined" + name).mkdir(mode=0o700 if name else 0o755)
    if docker:
        executable(Path("/usr/bin/docker"), DOCKER)
        shims = LIBEXEC / "container-host-bin"; shims.mkdir()
        for name in ("systemctl", "asterisk"):
            adapter = LIBEXEC / f"asr-container-{name}.py"; adapter.chmod(0o755)
            (shims / name).symlink_to(adapter)
        profile = Path("/etc/allscan-reimagined/container-provisioning.json")
        profile.parent.mkdir(); profile.write_text(json.dumps({
            "schema": 1, "backend": "container-host", "webContainer": "web", "asteriskContainer": "ast",
            "asteriskConfig": str(asterisk), "asrConfig": str(config), "clientUid": 33, "clientGid": 33,
            "hostProc": "/proc", "runtimeHostRoot": "/opt/allscan-reimagined-bridges"}))
        profile.chmod(0o600)
        os.environ["ASR_CONTAINER_PROVISIONING_PROFILE"] = str(profile)
        os.environ["PATH"] = f"{shims}:{os.environ['PATH']}"
        account = (100, 101)  # the container's Asterisk account has no host user
        try:
            pwd.getpwnam("asterisk"); raise AssertionError("fixture host must not have an asterisk user")
        except KeyError:
            pass
    else:
        subprocess.run(["useradd", "-r", "-U", "asterisk"], check=True)
        entry = pwd.getpwnam("asterisk"); account = (entry.pw_uid, entry.pw_gid)
    files = {config / "config.json": json.dumps({"node": MAIN, "bridges": []}),
             asterisk / "rpt.conf": f"[nodes]\n{MAIN} = radio@127.0.0.1/{MAIN},NONE\n[{MAIN}]\n",
             asterisk / "modules.conf": "load = app_rpt.so\n",
             asterisk / "iax.conf": "[general]\nbindport=4569\n"}
    for path, text in files.items():
        path.write_text(text); path.chmod(0o644)
        os.chown(path, *(account if path.parent == asterisk else (33, 33)))
    os.chown(asterisk, *account); asterisk.chmod(0o775)
    rpt = asterisk / "rpt.conf"

    spec = importlib.util.spec_from_file_location("dmr_layout_install", LIBEXEC / "asr-bridge-setup-dmr-install.py")
    install = importlib.util.module_from_spec(spec); sys.modules[spec.name] = install; spec.loader.exec_module(install)
    install.sources.verify = lambda *_a, **_k: {"ok": True}
    stage = Path("/stage"); stage.mkdir()
    for name in ("Analog_Bridge", "MMDVM_Bridge", "md380-emu", "qemu-arm-static"):
        (stage / name).write_text(name)
    settings = install.planner.DmrSettings("dmr_qa", "N0CALL", 1234567, 11111, bridge_node=int(NODE),
                                           tgif_essid=3, title="QA DMR")

    def run(options=settings, password="fixture-password"):
        plan = install.planner.plan(Path("/"), options)
        return install.install(Path("/"), options, stage, password, expected_digest=plan["digest"], manage_services=True)

    before = {path: (path.read_bytes(), path.stat().st_uid, path.stat().st_gid) for path in files}
    # A failed first install must restore every file, its owner, and stop its units.
    Path("/run/fake-fail").write_text("asr-dmr-admin-")
    try:
        run()
    except subprocess.CalledProcessError:
        pass
    else:
        raise AssertionError("simulated service failure was accepted")
    assert before == {path: (path.read_bytes(), path.stat().st_uid, path.stat().st_gid) for path in files}
    assert json.loads(Path("/run/fake-active.json").read_text()) in ([], ["asterisk.service"])
    Path("/run/fake-fail").unlink()

    assert run()["provisioningVerified"] is True
    manifest_path = install.lifecycle.MANIFEST_ROOT / "dmr_qa.json"
    manifest = json.loads(manifest_path.read_text())
    text = rpt.read_text()
    begin, end = (f"; {edge} ASR BRIDGE dmr_qa {manifest['creationId']}\n" for edge in ("BEGIN", "END"))
    block = text[text.index(begin):text.index(end) + len(end)]
    assert hashlib.sha256(block.encode()).hexdigest() == manifest["asteriskBlocks"][0]["sha256"]
    assert manifest["asteriskBlocks"][0]["path"] == "/etc/asterisk/rpt.conf" and f"[{NODE}]" in block
    # Docker's rpt.conf stays with the container's account; standard moves to root.
    info = rpt.stat()
    assert (info.st_uid, info.st_gid) == (account if docker else (0, account[1])), info
    # Editing the installed bridge refreshes its registration.
    louder = install.planner.DmrSettings(**{**settings.__dict__, "dmr_to_asl_gain_db": 3.0})
    assert run(louder, "replacement-password")["changedFiles"] > 0
    assert json.loads(manifest_path.read_text())["creationId"] == manifest["creationId"]
    # A world-writable doorway is still refused.
    rpt.chmod(0o646)
    try:
        run(settings)
    except install.InstallError as error:
        assert "Unsafe Asterisk configuration owner or writable mode" in str(error), error
    else:
        raise AssertionError("world-writable rpt.conf was accepted")
    print(f"Managed DMR install, edit and rollback on the {layout} layout: PASS")


def main() -> None:
    if sys.argv[1:2] == ["--inside"]:
        inside(sys.argv[2]); return
    probe = subprocess.run(["docker", "version"], capture_output=True) if shutil.which("docker") else None
    if (probe is None or probe.returncode) and os.environ.get("GITHUB_ACTIONS") != "true":
        print("Managed DMR install on real layouts: NOT RUN (needs Docker; CI always runs it)")
        return
    for layout in sys.argv[1:] or ("standard", "docker"):
        subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{HERE}:/repo/scripts:ro",
                        "-v", f"{HERE.parent / 'runtime'}:/repo/runtime:ro", IMAGE,
                        "python3", "-B", f"/repo/scripts/{Path(__file__).name}", "--inside", layout], check=True)


if __name__ == "__main__":
    main()
