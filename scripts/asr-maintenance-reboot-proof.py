"""Root-owned post-reboot proof for the existing guarded Virtual reboot policy.

Source candidate. Default policy still requires the legacy producer stopped.
The explicit public-authority proof is a separate read-only qualification path;
activation of that reboot policy remains subject to review.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

RESULT = Path("/var/lib/ke7wil-scheduled-maintenance/weekly-reboot.json")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
RECOVERY = "allscan-reimagined-container-update-recovery.service"
WEB = "allscan-reimagined-layered-allscan-1"
ASL = "allstarlink3"
VM = "asr-beta-test-641893"
MARKERS = ("/etc/asr-talker-authority/echolink-session-authority-enabled",
           "/etc/asr-talker-authority/m17-ingress-authority-enabled")
FEED = "/run/asr-echolink-identity/sessions.json"


def read_record(path=RESULT):
    for directory in (path.parent, *path.parent.parents):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError("Untrusted reboot record directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > 8192):
            raise ValueError("Untrusted reboot record")
        value = json.loads(source.read(8193))
    if not isinstance(value, dict):
        raise ValueError("Invalid reboot record")
    return value


def run(*args, timeout=10):
    return subprocess.run(args, capture_output=True, text=True, check=True,
                          timeout=timeout, env={"PATH": "/usr/bin:/bin", "LANG": "C"}).stdout.strip()


def properties(unit, *fields):
    output = run("/usr/bin/systemctl", "show", unit, *("--property=" + name for name in fields))
    result = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if set(result) != set(fields):
        raise ValueError("Incomplete service status")
    return result


# Exact reviewed #555 integration bytes, not a dynamically trusted live baseline.
PUBLIC_FILES = {
    "asr-echolink-session-identity.py":
        "f2e94e76ae2e587b6f725a015d524575eba510b85aaeba244e7bc298478bec5e",
    "asr-echolink-docker-transport.py":
        "c0abf68775f51753f8d10df258e616206fc8823502ed5d7faa4b0a681a629ec0",
    "asr-echolink-docker-feed-writer.py":
        "2743860d485512a5799d8847ad627ff31add870e2bad8c9849f93e81a1b83fba",
    "asr-echolink-docker-service.py":
        "881adf5338361496c0e29678a7bb3c57d90710077ec95307054ea39969cef0dc",
    "allscan-reimagined-echolink-docker-641890.service":
        "474c8e54b9d47ad082ecc88c4c50fb69b0ba4c5d4c1f84842ece980c7daca503",
}


def public_authority_snapshot(backend, container):
    """Read-only active authority proof; never enable, stop or re-arm a service."""
    backend.require_public_boot_interlock()
    if backend.read_public_authority_hold() is not None:
        raise RuntimeError("Public authority maintenance hold is present")
    meta = backend.approved_compose(backend.compose_metadata(container))
    markers = backend.public_consumer_snapshot()
    backend.require_persistent_echolink_consumer(container, meta, markers)
    backend.require_public_consumer_state(markers, revoked=False)
    files = {}
    for name, expected in PUBLIC_FILES.items():
        path = (backend.ECHOLINK_DOCKER_UNIT_PATH if name == backend.ECHOLINK_DOCKER_UNIT
                else backend.ECHOLINK_DOCKER_DEST / name)
        if not backend.host_existing(path) or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError("Public authority producer differs from reviewed source")
        files[name] = expected
    host_markers = {path.name: backend.trusted_marker(path) for path in backend.ECHOLINK_HOST_MARKERS}
    link = backend.ECHOLINK_DOCKER_SERVICE_PATHS[2]
    if not link.is_symlink() or link.resolve() != backend.ECHOLINK_DOCKER_UNIT_PATH:
        raise RuntimeError("Public authority boot link is not verified")
    def service_ok():
        state = backend.systemd_properties(backend.ECHOLINK_DOCKER_UNIT)
        return all(state.get(k) == v for k,v in {
            "UnitFileState":"enabled","ActiveState":"active","SubState":"running",
            "Result":"success","NRestarts":"0"}.items())
    if not service_ok():
        raise RuntimeError("Public authority producer is not healthy and boot-enabled")
    feed = backend.run(["/usr/bin/docker","exec",WEB,"/usr/bin/head","-c","2097153",FEED],timeout=10)
    if feed.returncode or not backend.fresh_echolink_feed(feed.stdout,now=time.time(),not_before=0):
        raise RuntimeError("Public EchoLink identity feed is not fresh")
    backend.require_public_boot_interlock()
    backend.require_public_consumer_state(markers, revoked=False)
    if not service_ok() or backend.read_public_authority_hold() is not None:
        raise RuntimeError("Public authority changed during verification")
    return {"files":files,"hostMarkers":host_markers,"consumerMarkers":markers}


def snapshot(backend, *, public_authority=False):
    """Compare exact release/image and preserved marker contents before/after boot."""
    with backend.guard():
        if backend.active_jobs():
            raise RuntimeError("Updater transaction requires review")
        selected = backend.profile()
        if selected.web_container != WEB or selected.asterisk_container != ASL:
            raise RuntimeError("Unexpected Virtual host profile")
        backend.backend().validate_active_profile(selected)
        container = backend.inspect(WEB)
        image = container.get("Image")
        version = backend.installed_version(WEB)
        if (container.get("State", {}).get("Health", {}).get("Status") != "healthy"
                or not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
                or not isinstance(version, str) or not backend.VERSION_RE.fullmatch(version)):
            raise RuntimeError("Virtual container identity or health unavailable")
        if public_authority:
            authority = public_authority_snapshot(backend, container)
            if backend.active_jobs() or backend.inspect(WEB).get("Id") != container.get("Id"):
                raise RuntimeError("Virtual authority state changed")
            return {"schema": 1, "version": version, "image": image,
                    "authority": "public_active", **authority}
        echo = backend.systemd_properties(backend.ECHOLINK_DOCKER_UNIT)
        if echo.get("UnitFileState") != "disabled" or echo.get("ActiveState") != "inactive":
            raise RuntimeError("Legacy stopped EchoLink authority policy is not satisfied")
        markers = {}
        for path in MARKERS:
            # Only fixed filenames; hash the bytes without exposing configuration.
            result = backend.run(["/usr/bin/docker", "exec", WEB, "/usr/bin/sha256sum", path], timeout=10)
            expected = hashlib.sha256(b"1\n").hexdigest()
            if result.returncode or result.stdout.split() != [expected, path]:
                raise RuntimeError("Expected consumer authorization unavailable")
            markers[path] = expected
        absent = backend.run(["/usr/bin/docker", "exec", WEB, "/bin/sh", "-eu", "-c",
                              "test ! -e " + FEED + " && test ! -L " + FEED], timeout=10)
        if absent.returncode or backend.active_jobs() or backend.inspect(WEB).get("Id") != container.get("Id"):
            raise RuntimeError("Virtual authority state changed")
        return {"schema": 1, "version": version, "image": image, "markers": markers,
                "authority": "legacy_stopped"}


def health_checks():
    if "System uptime" not in run("/usr/bin/docker", "exec", ASL, "asterisk", "-rx", "core show uptime"):
        return False
    if run("/usr/bin/virsh", "-c", "qemu:///system", "domstate", VM) != "running":
        return False
    if "ipv4" not in run("/usr/bin/virsh", "-c", "qemu:///system", "domifaddr", VM, "--source", "lease"):
        return False
    if run("/usr/bin/systemctl", "is-active", "tailscaled.service") != "active":
        return False
    for unit in ("dev-health.timer", "asr-node-health-watchdog.timer"):
        if run("/usr/bin/systemctl", "--user", "--machine=josh@.host", "is-active", unit) != "active":
            return False
    state = properties(RECOVERY, "ActiveState", "Result", "ExecMainStartTimestampMonotonic", "Job", "MainPID")
    return (state["ActiveState"] == "inactive" and state["Result"] == "success"
            and state["Job"] == "" and state["MainPID"] == "0"
            and int(state["ExecMainStartTimestampMonotonic"]) > 0)


def verify(reference, current_boot, adapters, backend, *, reader=read_record,
           now=None, check=health_checks):
    def proof(invocation, old_boot, new_boot):
        record = reader()
        stamp = record.get("requested_at")
        if (record.get("status") != "requested" or record.get("invocation") != invocation
                or record.get("boot_id") != old_boot or type(stamp) is not int
                or not 0 <= (time.time() if now is None else now) - stamp <= 7 * 86400
                or not isinstance(record.get("maintenanceProof"), dict)):
            return False
        # Require the original snapshot plus the existing postboot service checks.
        # Never infer success merely from a changed boot ID or a notifier email.
        expected = record["maintenanceProof"]
        if expected.get("authority") not in ("legacy_stopped","public_active"):
            return False
        def current():
            return (snapshot(backend, public_authority=True) if expected["authority"] == "public_active"
                    else snapshot(backend))
        return current() == expected and check() is True and current() == expected
    return adapters.recover_reboot(reference, current_boot, proof)
