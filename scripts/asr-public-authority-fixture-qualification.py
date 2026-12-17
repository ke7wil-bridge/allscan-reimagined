#!/usr/bin/python3 -I
"""#555 public authority transaction: real systemd, real Docker, real reboot.

Runs entirely inside a disposable privileged systemd+Docker container
(asr555-fx) with its own /etc, /var and Docker daemon. Never touches the
host's live 641890 unit, markers or containers.

Outer mode (development user): build/start the fixture, run inner phases,
restart the fixture container between phases to emulate reboot.
Inner mode (root inside the fixture): --inner <phase>.

Only the four producer scripts are stubs (the real producer needs a live
EchoLink peer). The reviewed systemd unit, boot interlock drop-in, markers,
consumer bind, web container and updater code are the real ones.

End-to-end phases drive the real public update job (preflight admission ->
quiesce -> backup -> Compose swap -> restore) on a Compose-managed web
container, plus a failed-health rollback and a crash + reboot + recovery.
Fixture limits (stubbed): release download/signature (local staged payload),
Asterisk activity probe (no AllStar peer), host-helper installation, and the
/asr/ HTTP health probe (Running + installed version instead).
"""
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

FX = "asr555-fx"
FX_IMAGE = "asr555-fixture:qa"
WEB_IMAGE = "allscan-reimagined:1.0.0-beta.8.8.2"
VERSION = "1.0.0-beta.8.8.2"
JOB = "20261217-040000-aaaaaaaa"
OFFER = {"version": "9.9.9-beta.555", "sha256": "b" * 64}
WEB = "allscan-reimagined-layered-allscan-1"
PROJECT = "asr555"
COMPOSE_DIR = Path("/root/compose")
# E2E phases run inside the real job sandbox (ProtectHome=read-only, PrivateTmp).
E2E_DIR = Path("/var/lib/asr555-e2e")
# Same sandbox as allscan-reimagined-container-update@.service plus its drop-ins.
JOB_SANDBOX = ["-p", "ProtectSystem=full", "-p", "ProtectHome=read-only", "-p", "PrivateTmp=true",
               "-p", "NoNewPrivileges=true", "-p", "UMask=0077",
               "-p", "ReadWritePaths=/usr/local/libexec/allscan-reimagined /usr/local/sbin"]
CONSUMER_WRITE = ["-p", "ReadWritePaths=/etc/asr-talker-authority-641890-consumer"]
VOLUMES = ("/var/www/html", "/etc/allscan", "/etc/allscan-reimagined", "/var/lib/allscan-reimagined")
E2E_VERSIONS = {"readonly": "1.0.0-beta.8.9.4", "update": "1.0.0-beta.8.9.5", "rollback": "1.0.0-beta.8.9.6", "interrupt": "1.0.0-beta.8.9.7"}
E2E_JOBS = {"readonly": "20261217-050000-aaaaaaa0", "update": "20261217-050000-aaaaaaa1", "rollback": "20261217-050000-aaaaaaa2",
            "interrupt": "20261217-050000-aaaaaaa3"}
FIXTURE_DOCKERFILE = """FROM debian:stable-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends systemd systemd-sysv docker.io docker-cli docker-compose python3 ca-certificates dbus && apt-get clean && rm -rf /var/lib/apt/lists/*
RUN systemctl mask getty@tty1.service systemd-logind.service console-getty.service || true
STOPSIGNAL SIGRTMIN+3
CMD ["/lib/systemd/systemd"]
"""


def compose_model():
    return {"name": PROJECT, "services": {"web": {
        "image": WEB_IMAGE, "container_name": WEB, "restart": "unless-stopped",
        "network_mode": "none", "entrypoint": ["apache2-foreground"],
        "volumes": [*({"type": "bind", "source": f"/srv/asr-volume-{i}", "target": d}
                      for i, d in enumerate(VOLUMES)),
                    {"type": "bind", "source": "/etc/asr-talker-authority-641890-consumer",
                     "target": "/etc/asr-talker-authority", "read_only": True}]}}}
ONE = hashlib.sha256(b"1\n").hexdigest()

STUB_SERVICE = r'''import json, os, signal, subprocess, sys, time
if "--cleanup-failed-service" in sys.argv or "--notify-failed-service" in sys.argv:
    sys.exit(0)
stop = False
def handler(*_):
    global stop
    stop = True
signal.signal(signal.SIGTERM, handler)
web = "allscan-reimagined-layered-allscan-1"
while not stop:
    body = json.dumps({"schema": 1, "authority": "asr_echolink_session", "node": "641890",
                       "generated": int(time.time()), "current": {}, "sessions": {}})
    subprocess.run(["/usr/bin/docker", "exec", "-i", web, "sh", "-c",
        "mkdir -p /run/asr-echolink-identity && cat > /run/asr-echolink-identity/sessions.json.tmp && mv /run/asr-echolink-identity/sessions.json.tmp /run/asr-echolink-identity/sessions.json"],
        input=body.encode(), timeout=10)
    for _ in range(4):
        if stop:
            break
        time.sleep(0.25)
sys.exit(0)
'''


def sh(argv, check=True, **kw):
    result = subprocess.run(argv, text=True, capture_output=True, **kw)
    if check and result.returncode:
        raise SystemExit(f"FAILED {argv!r}\n{result.stdout}\n{result.stderr}")
    return result


# ---------------------------------------------------------------- inner side
def load(installed=False):
    path = Path("/src/scripts/asr-container-updater.py")
    if installed:
        # The job requires a root-owned worker identical to the installed copy.
        target = Path("/usr/local/libexec/allscan-reimagined/asr-container-updater.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        os.chmod(target, 0o644)
        path = target
    spec = importlib.util.spec_from_file_location("upd", path)
    up = importlib.util.module_from_spec(spec)
    sys.modules["upd"] = up
    spec.loader.exec_module(up)
    return up


def authority(up):
    files = {up.ECHOLINK_DOCKER_UNIT: hashlib.sha256(up.ECHOLINK_DOCKER_UNIT_PATH.read_bytes()).hexdigest()}
    for name in up.ECHOLINK_DOCKER_FILES:
        files[name] = hashlib.sha256((up.ECHOLINK_DOCKER_DEST / name).read_bytes()).hexdigest()
    return {"hold": {"schema": 1, "node": "641890", "jobId": JOB, **OFFER},
            "consumerMarkers": up.public_consumer_snapshot(), "files": files,
            "hostMarkers": {p.name: up.trusted_marker(p) for p in up.ECHOLINK_HOST_MARKERS}}


def meta(up):
    current = up.inspect(WEB)
    return {"project": PROJECT, "service": "web", "workingDir": str(COMPOSE_DIR),
            "configFiles": [str(COMPOSE_DIR / "compose.json")], "webContainer": WEB,
            "image": current["Config"]["Image"], "imageId": current["Image"],
            "approvedModel": compose_model()}


def write_journal(up, auth):
    up.STATE.mkdir(parents=True, exist_ok=True)
    os.chmod(up.STATE, 0o700)
    path = up.transaction_path(JOB)
    record = {"schema": 1, "jobId": JOB, "phase": "prepared", "publicAuthority": auth}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(record, handle)


def state(up):
    s = up.systemd_properties(up.ECHOLINK_DOCKER_UNIT)
    names = sorted(p.name for p in up.ECHOLINK_CONSUMER_SOURCE.iterdir())
    return {"active": s.get("ActiveState"), "sub": s.get("SubState"), "enabled": s.get("UnitFileState"),
            "restarts": s.get("NRestarts"), "hold": up.read_public_authority_hold() is not None,
            "consumer": names}


def expect(cond, label, detail=None):
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else f" :: {detail}"), flush=True)
    if not cond:
        raise SystemExit(1)


def expect_refusal(fn, label):
    try:
        fn()
    except Exception as exc:  # UpdateError is the expected class
        expect(type(exc).__name__ == "UpdateError", label, f"{type(exc).__name__}: {exc}")
        return
    expect(False, label, "no refusal")


def feed_fresh(up, since):
    r = up.run(["/usr/bin/docker", "exec", "allscan-reimagined-layered-allscan-1", "cat",
                "/run/asr-echolink-identity/sessions.json"], timeout=10)
    try:
        return r.returncode == 0 and up.fresh_echolink_feed(r.stdout, now=time.time(), not_before=since)
    except (ValueError, KeyError):
        return False


def fixture_healthy(up):
    """Fixture limit: no AllStar peer/astdb, so the /asr/ HTTP probe cannot pass.
    Keep the real Running + installed-version checks; the HTTP probe is covered
    by real installs (641893 install/rollback/reboot)."""
    def healthy(web, version):
        state = up.inspect(web).get("State", {})
        return state.get("Running") is True and (version is None or up.installed_version(web) == version)
    return healthy


def e2e_prepare(up, idle_calls):
    """Wire the real job to fixture-only stand-ins (see module docstring)."""
    E2E_DIR.mkdir(mode=0o700, exist_ok=True)
    for d in (up.STATE, up.BACKUPS, up.WORK, up.DOCKER_HOME, up.DOCKER_CONFIG, up.DOCKER_BUILDX):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    worker = up.HOST_DEST / "asr-container-updater.py"
    if Path(up.__file__).resolve() != worker:
        raise SystemExit("E2E phases must run the installed root-owned worker")
    selected = SimpleNamespace(web_container=WEB, asterisk_container="allstarlink3",
                               client_uid=33, client_gid=33)
    up.profile = lambda: selected
    up.backend = lambda: SimpleNamespace(validate_active_profile=lambda _s: None)
    up.require_public_radio_idle = lambda s: idle_calls.append(s.web_container)
    up.legacy_history_plan = lambda *_a: None
    up.migrate_stopped_legacy_history = lambda _p: None
    up.maintenance_writer_guard = contextlib.nullcontext
    up.release_inventory = lambda _staged: up.host_inventory()
    up.host_payload = lambda _staged, _inv: {worker.name: worker.read_bytes()}
    up.install_host_helpers = lambda _payload, _inv=None: None
    return selected


def e2e_stage(up, version):
    stage = E2E_DIR / ("stage-" + version)
    if stage.exists():
        subprocess.run(["rm", "-rf", str(stage)], check=True)
    (stage / "container").mkdir(parents=True)
    (stage / "package.json").write_text(json.dumps({"version": version}) + "\n")
    (stage / "container/Dockerfile.layered").write_text(
        f"FROM {WEB_IMAGE}\nCOPY package.json /opt/asr-source/package.json\n")
    unit = stage / "payload/ops/talker-authority" / up.ECHOLINK_DOCKER_UNIT
    unit.parent.mkdir(parents=True)
    unit.write_bytes(Path("/src/ops/talker-authority", up.ECHOLINK_DOCKER_UNIT).read_bytes())
    (stage / "payload/scripts").mkdir(parents=True)
    for name in up.ECHOLINK_DOCKER_FILES:
        (stage / "payload/scripts" / name).write_bytes((up.ECHOLINK_DOCKER_DEST / name).read_bytes())
    return stage


def e2e_queue(up, kind):
    """Real admission feeds the real job; only download/staging are local."""
    selected = up.profile()
    version, job = E2E_VERSIONS[kind], E2E_JOBS[kind]
    payload = ("fixture release " + version).encode()
    sha = hashlib.sha256(payload).hexdigest()
    offer = {"version": version, "sha256": sha}
    current = up.inspect(WEB)
    m = meta(up)
    qualified = up.public_authority_admission(selected, current, m)
    expect(qualified is True, f"{kind}: preflight admission qualified on real host state")
    checks = {"ok": True, "installedVersion": up.installed_version(WEB), "availableVersion": version,
              "release": {"version": version, "url": "https://example.invalid/release", "sha256": sha},
              "compose": m, "mounts": [{"source": f"/srv/asr-volume-{i}", "destination": d}
                                       for i, d in enumerate(VOLUMES)],
              "publicAuthorityQualified": qualified}
    up.preflight = lambda **_kw: json.loads(json.dumps(checks))
    stage = e2e_stage(up, version)

    def check_expected_offer(expected, release):
        if expected != {k: release.get(k) for k in ("version", "sha256")}:
            raise up.UpdateError("offer mismatch")
    up.native_updater = lambda: SimpleNamespace(
        MAX_ARCHIVE=1 << 20, UpdateError=up.UpdateError, fetch=lambda *_a: payload,
        stage_release=lambda *_a: stage, check_expected_offer=check_expected_offer)
    up.status(job, "queued", offer=offer)
    return job, version, m


def inner_e2e(up, phase):
    both = ["echolink-session-authority-enabled", "m17-ingress-authority-enabled"]
    idle = []
    e2e_prepare(up, idle)
    if phase == "e2e-update":
        before = up.inspect(WEB)["Image"]
        job, version, _ = e2e_queue(up, "update")
        since = int(time.time())
        code = up.run_job(job)
        result = up.read_status(job)
        expect(code == 0 and result["state"] == "complete" and result["echoLinkAuthority"] == "restored",
               "update: real public job completed", result)
        after = up.inspect(WEB)
        expect(after["Image"] != before and after["Image"] == result["imageId"]
               and up.installed_version(WEB) == version, "update: Compose swapped to the built release image")
        st = state(up)
        expect(st["active"] == "active" and not st["hold"] and st["consumer"] == both and st["restarts"] == "0",
               "update: producer re-armed, hold released, pair intact", st)
        expect(feed_fresh(up, since), "update: identity feed fresh in the new container")
        expect(len(idle) == 3, "update: radio idle checked at admission, staging and before stop", idle)
        expect(not up.active_jobs(), "update: no unresolved job or hold remains")
    elif phase == "e2e-readonly-sandbox":
        # Live 8.9.5 failure: /etc read-only in the job. Must refuse before any stop.
        before = up.inspect(WEB)["Image"]
        job, _version, _ = e2e_queue(up, "readonly")
        code = up.run_job(job)
        result = up.read_status(job)
        st = state(up)
        expect(code == 1 and result["state"] == "failed" and result.get("manualInterventionRequired") is not True,
               "read-only sandbox: job refused cleanly", result)
        expect(st["active"] == "active" and not st["hold"] and st["consumer"] == both
               and up.inspect(WEB)["Image"] == before and not up.active_jobs(),
               "read-only sandbox: nothing stopped, no hold, pair intact", st)
    elif phase == "e2e-rollback":
        before = up.inspect(WEB)["Image"]
        previous = up.installed_version(WEB)
        job, version, _ = e2e_queue(up, "rollback")
        real = up.healthy
        up.healthy = lambda web, v: False if v == version else real(web, v)
        code = up.run_job(job)
        result = up.read_status(job)
        expect(code == 1 and result["state"] == "failed" and result.get("restoration") == "succeeded"
               and result.get("manualInterventionRequired") is False,
               "rollback: failed target health rolled back through the journal", result)
        expect(up.inspect(WEB)["Image"] == before and up.installed_version(WEB) == previous,
               "rollback: previous image and version restored")
        st = state(up)
        expect(st["active"] == "active" and not st["hold"] and st["consumer"] == both,
               "rollback: producer re-armed on the restored container", st)
        (E2E_DIR / "rollback-image").write_text(before)
    elif phase == "e2e-interrupt":
        (E2E_DIR / "interrupt-image").write_text(up.inspect(WEB)["Image"])
        (E2E_DIR / "interrupt-version").write_text(up.installed_version(WEB))
        job, _version, _ = e2e_queue(up, "interrupt")

        def crash(_payload, _inv=None):
            print("PASS interrupt: worker killed during installation (after quiesce + backup)", flush=True)
            os._exit(9)
        up.install_host_helpers = crash
        up.run_job(job)
        expect(False, "interrupt: worker should not survive")
    elif phase == "e2e-after-crash-reboot":
        st = state(up)
        expect(st["active"] == "inactive" and st["hold"] and st["consumer"] == both[1:],
               "crash+reboot: producer held off at boot, EchoLink revoked, M17 kept", st)
        expect(up.requires_recovery(up.read_status(E2E_JOBS["interrupt"])), "crash+reboot: job marked for recovery")
        result = up.recover()
        expect(result.get("status") == "restored", "crash+reboot: recovery restored the journaled job", result)
        expect(up.inspect(WEB)["Image"] == (E2E_DIR / "interrupt-image").read_text()
               and up.installed_version(WEB) == (E2E_DIR / "interrupt-version").read_text(),
               "crash+reboot: original image and version restored from backup")
        st = state(up)
        expect(st["active"] == "active" and not st["hold"] and st["consumer"] == both,
               "crash+reboot: producer re-armed, hold released, pair intact", st)
        expect(not up.active_jobs(), "crash+reboot: nothing left to recover")
    else:
        raise SystemExit("unknown phase")


def inner(phase):
    up = load(installed=phase.startswith("e2e-"))
    up.healthy = fixture_healthy(up)
    if phase.startswith("e2e-"):
        inner_e2e(up, phase)
        return
    both = ["echolink-session-authority-enabled", "m17-ingress-authority-enabled"]
    only_m17 = ["m17-ingress-authority-enabled"]
    if phase == "baseline":
        up.require_public_boot_interlock()
        expect(True, "boot interlock drop-in installed and loaded exactly")
        expect(up.reviewed_public_echolink_unit(up.ECHOLINK_DOCKER_UNIT_PATH.read_bytes(),
               Path("/src/ops/talker-authority", up.ECHOLINK_DOCKER_UNIT).read_bytes()) == "current",
               "installed unit is the reviewed packaged unit")
        st = state(up)
        expect(st["active"] == "active" and st["enabled"] == "enabled" and st["restarts"] == "0"
               and not st["hold"] and st["consumer"] == both, "producer healthy, both consumer markers", st)
        time.sleep(6)
        expect(feed_fresh(up, int(time.time()) - 10), "identity feed fresh in web container")
        auth = authority(up)
        up.verify_public_authority_files(auth)
        expect(True, "authority snapshot verifies")
        # Fail-closed probes (each restored afterwards).
        extra = up.ECHOLINK_CONSUMER_SOURCE / "unknown-flag"
        extra.write_bytes(b"1\n"); os.chmod(extra, 0o644)
        expect_refusal(up.public_consumer_snapshot, "unknown consumer file refused")
        extra.unlink()
        script = up.ECHOLINK_DOCKER_DEST / up.ECHOLINK_DOCKER_FILES[0]
        original = script.read_bytes()
        script.write_bytes(original + b"\n# changed\n")
        expect_refusal(lambda: up.verify_public_authority_files(auth), "changed producer refused")
        script.write_bytes(original)
        other = dict(auth["hold"], jobId="20261217-040000-cccccccc")
        up.claim_public_authority_hold(other)
        expect_refusal(lambda: up.claim_public_authority_hold(auth["hold"]), "foreign hold refused")
        up.release_public_authority_hold(other)
        expect_refusal(lambda: up.require_public_consumer_transaction(auth["hold"], auth["consumerMarkers"]),
                       "marker change without hold/journal refused")
        write_journal(up, auth)
        Path("/root/authority.json").write_text(json.dumps(auth))
    elif phase == "quiesce":
        auth = json.loads(Path("/root/authority.json").read_text())
        up.quiesce_public_authority(auth)
        st = state(up)
        expect(st["active"] == "inactive" and st["hold"] and st["consumer"] == only_m17,
               "quiesce: producer stopped, hold set, EchoLink revoked, M17 kept", st)
        up.quiesce_public_authority(auth)
        expect(state(up) == st, "quiesce is idempotent (crash-retry safe)")
    elif phase == "after-reboot-held":
        st = state(up)
        expect(st["active"] == "inactive" and st["enabled"] == "enabled" and st["hold"]
               and st["consumer"] == only_m17, "reboot while held: producer did NOT start, M17 kept", st)
        r = up.run(["/usr/bin/systemctl", "show", up.ECHOLINK_DOCKER_UNIT, "--property=ConditionResult"])
        expect("ConditionResult=no" in r.stdout, "boot start blocked by interlock condition", r.stdout)
    elif phase == "restore":
        auth = json.loads(Path("/root/authority.json").read_text())
        expect_refusal(lambda: up.restore_public_echolink_consumer(dict(auth["hold"], jobId="20261217-040000-dddddddd"),
                       auth["consumerMarkers"]), "restore under wrong job refused")
        up.restore_public_authority(auth, meta(up), VERSION)
        st = state(up)
        expect(st["active"] == "active" and not st["hold"] and st["consumer"] == both
               and st["restarts"] == "0", "restore: hold released, both markers, producer running (fixture health: running+version)", st)
        expect(feed_fresh(up, int(time.time()) - 15), "identity feed fresh after restore")
        mode = (up.ECHOLINK_CONSUMER_SOURCE / both[0]).stat()
        expect(mode.st_mode & 0o777 == 0o644 and mode.st_nlink == 1, "restored marker 0644, single link")
    elif phase == "after-reboot-restored":
        st = state(up)
        expect(st["active"] == "active" and st["enabled"] == "enabled" and not st["hold"]
               and st["consumer"] == both, "reboot after restore: producer boots, pair intact", st)
        time.sleep(6)
        expect(feed_fresh(up, int(time.time()) - 10), "identity feed fresh after reboot")
        up.verify_public_authority_files(json.loads(Path("/root/authority.json").read_text()))
        expect(True, "authority snapshot still verifies after reboot")
    elif phase == "rollback-unhealthy":
        auth = json.loads(Path("/root/authority.json").read_text())
        write_journal(up, auth)
        up.quiesce_public_authority(auth)
        up.healthy = lambda *_a, **_k: False  # simulate failed target container
        expect_refusal(lambda: up.restore_public_authority(auth, meta(up), VERSION),
                       "restore refused on unhealthy container")
        st = state(up)
        expect(st["active"] == "inactive" and st["hold"] and st["consumer"] == only_m17,
               "failed restore stays fail-closed (held, revoked, M17 kept)", st)
    else:
        raise SystemExit("unknown phase")


# ---------------------------------------------------------------- outer side
def fx(*argv, check=True):
    return sh(["/usr/bin/docker", "exec", FX, *argv], check=check)


def run_phase(phase, *, consumer_write=True):
    argv = ["/usr/bin/python3", "-I", "/src/scripts/asr-public-authority-fixture-qualification.py", "--inner", phase]
    if phase.startswith("e2e-"):
        argv = ["systemd-run", "--quiet", "--wait", "--pipe", "--collect",
                *JOB_SANDBOX, *(CONSUMER_WRITE if consumer_write else []), *argv]
    r = fx(*argv, check=False)
    print(r.stdout, end="")
    if r.returncode:
        print(r.stderr)
        raise SystemExit(f"phase {phase} failed")


def wait_boot():
    for _ in range(60):
        r = fx("systemctl", "is-system-running", check=False)
        if r.stdout.strip() in {"running", "degraded"}:
            return
        time.sleep(2)
    raise SystemExit("fixture did not boot")


def reboot():
    sh(["/usr/bin/docker", "restart", "-t", "30", FX])
    wait_boot()
    for _ in range(60):  # inner Docker + restart policy bring the web container back
        r = fx("docker", "inspect", "-f", "{{.State.Running}}", "allscan-reimagined-layered-allscan-1", check=False)
        if r.stdout.strip() == "true":
            break
        time.sleep(2)
    time.sleep(10)


def provision(src: Path):
    import tempfile
    with tempfile.TemporaryDirectory(prefix="asr555-fx-image-") as context:
        Path(context, "Dockerfile").write_text(FIXTURE_DOCKERFILE)
        sh(["/usr/bin/docker", "build", "-q", "-t", FX_IMAGE, context])
    sh(["/usr/bin/docker", "rm", "-f", FX], check=False)
    sh(["/usr/bin/docker", "volume", "rm", "-f", "asr555-fx-docker"], check=False)
    sh(["/usr/bin/docker", "run", "-d", "--name", FX, "--hostname", FX, "--privileged",
        "--cgroupns=private", "--tmpfs", "/run", "--tmpfs", "/run/lock",
        "-v", "asr555-fx-docker:/var/lib/docker", "-v", f"{src}:/src:ro", FX_IMAGE])
    wait_boot()
    for _ in range(30):
        if fx("docker", "info", check=False).returncode == 0:
            break
        time.sleep(1)
    save = subprocess.Popen(["/usr/bin/docker", "save", WEB_IMAGE], stdout=subprocess.PIPE)
    sh(["/usr/bin/docker", "exec", "-i", FX, "docker", "load"], stdin=save.stdout)
    save.wait()
    stub = STUB_SERVICE.replace("'", "'\\''")
    script = f"""set -eu
umask 022
unit=allscan-reimagined-echolink-docker-641890.service
install -d -m 755 /usr/local/libexec/asr-echolink-docker-641890 /etc/asr-talker-authority \
  /etc/asr-talker-authority-641890-consumer /etc/systemd/system/$unit.d
for f in asr-echolink-session-identity.py asr-echolink-docker-transport.py asr-echolink-docker-feed-writer.py; do
  printf '# fixture stub\\n' > /usr/local/libexec/asr-echolink-docker-641890/$f; done
printf '%s' '{stub}' > /usr/local/libexec/asr-echolink-docker-641890/asr-echolink-docker-service.py
chmod 644 /usr/local/libexec/asr-echolink-docker-641890/*
install -m 644 /src/ops/talker-authority/$unit /etc/systemd/system/$unit
printf '[Unit]\\nConditionPathExists=!/var/lib/allscan-reimagined/container-updates/641890-authority-hold.json\\n' \
  > /etc/systemd/system/$unit.d/555-update-interlock.conf
install -d -m 700 /var/lib/allscan-reimagined/container-updates
for m in echolink-docker-service-641890-enabled echolink-docker-service-641890-manage-logging; do
  printf '1\\n' > /etc/asr-talker-authority/$m; chmod 644 /etc/asr-talker-authority/$m; done
for m in echolink-session-authority-enabled m17-ingress-authority-enabled; do
  printf '1\\n' > /etc/asr-talker-authority-641890-consumer/$m; chmod 644 /etc/asr-talker-authority-641890-consumer/$m; done
for i in 0 1 2 3; do install -d -m 755 /srv/asr-volume-$i; printf 'persistent %s\\n' $i > /srv/asr-volume-$i/sentinel.txt; done
install -d -m 700 {COMPOSE_DIR}
cat > {COMPOSE_DIR}/compose.json <<'JSON'
{json.dumps(compose_model())}
JSON
docker compose --project-directory {COMPOSE_DIR} --project-name {PROJECT} -f {COMPOSE_DIR}/compose.json up -d >/dev/null
install -d -m 755 /usr/local/libexec/allscan-reimagined /usr/local/sbin
for u in allscan-reimagined-container-update@.service allscan-reimagined-container-update-recovery.service; do
  printf '[Unit]\\nDescription=fixture %s\\n[Service]\\nType=oneshot\\nExecStart=/bin/true\\n' $u > /etc/systemd/system/$u
  install -d -m 755 /etc/systemd/system/$u.d
  printf '[Service]\\nReadWritePaths=/etc/asr-talker-authority-641890-consumer\\n' > /etc/systemd/system/$u.d/555-public-authority.conf
done
systemctl daemon-reload
systemctl enable --now $unit
"""
    sh(["/usr/bin/docker", "exec", "-i", FX, "sh", "-s"], input=script)
    time.sleep(8)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inner")
    parser.add_argument("--keep", action="store_true", help="leave the fixture running")
    args = parser.parse_args()
    if args.inner:
        if os.geteuid() != 0 or not Path("/src/scripts").is_dir() or os.uname().nodename != FX:
            raise SystemExit("inner mode runs only as root inside the asr555-fx fixture")
        inner(args.inner)
        return
    if os.geteuid() == 0:
        raise SystemExit("run the outer driver as the Docker-authorized development user")
    src = Path(__file__).resolve().parents[1]
    provision(src)
    run_phase("baseline")
    run_phase("quiesce")
    print("-- reboot fixture (held)", flush=True)
    reboot()
    run_phase("after-reboot-held")
    run_phase("restore")
    print("-- reboot fixture (restored)", flush=True)
    reboot()
    run_phase("after-reboot-restored")
    run_phase("rollback-unhealthy")
    # rollback-unhealthy deliberately leaves the hold; start E2E from a clean fixture.
    provision(src)
    run_phase("e2e-readonly-sandbox", consumer_write=False)
    run_phase("e2e-update")
    run_phase("e2e-rollback")
    r = fx("systemd-run", "--quiet", "--wait", "--pipe", "--collect", *JOB_SANDBOX, *CONSUMER_WRITE,
           "/usr/bin/python3", "-I", "/src/scripts/asr-public-authority-fixture-qualification.py",
           "--inner", "e2e-interrupt", check=False)
    print(r.stdout, end="")
    if r.returncode != 9:
        print(r.stderr)
        raise SystemExit("interrupt phase did not crash as planned")
    print("-- reboot fixture (crashed mid-update)", flush=True)
    reboot()
    run_phase("e2e-after-crash-reboot")
    print("public authority fixture qualification passed")
    if not args.keep:
        sh(["/usr/bin/docker", "rm", "-f", FX], check=False)
        sh(["/usr/bin/docker", "volume", "rm", "-f", "asr555-fx-docker"], check=False)


if __name__ == "__main__":
    main()
