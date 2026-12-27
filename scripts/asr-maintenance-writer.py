"""Candidate host-broker admission for synchronous configuration changes.

Only the explicitly reviewed Virtual host is eligible. A root-owned opt-in
marker keeps existing deployments unchanged. Unknown or asynchronous routes
are rejected during enrollment until their worker lifecycle is qualified.
"""
import json
import os
from pathlib import Path
import runpy
import re
import stat
import uuid
from contextlib import contextmanager

MARKER = Path("/etc/asr-maintenance/maintenance-writers-enrolled")
MARKER_CONTENT = b"asr-maintenance-writers-v1\n"


def enrolled():
    try:
        fd = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if os.path.lexists(MARKER):
            raise RuntimeError("Unsafe maintenance enrollment marker")
        return False
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or info.st_nlink != 1
                or stream.read(64) != MARKER_CONTENT):
            raise RuntimeError("Invalid maintenance writer enrollment")
    for parent in MARKER.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError("Unsafe maintenance enrollment path")
    return True


def classify(request):
    kind = request["kind"]
    if kind == "update":
        # The separate managed updater worker owns admission. Its queue and
        # recovery must be switched together with the actual worker units.
        return "updater"
    if kind == "setup":
        # The fixed root helper owns admission for direct and broker calls.
        return "setup-local"
    if kind != "control":
        return "unsupported"
    program, args = request["program"], request["args"]
    if program in {"asterisk-read", "service-status"}:
        return "read"
    if program == "standard-link":
        return "read" if args == ["--plan-json"] else "standard-link-local"
    # Digital bridge helpers own admission so direct, timer and broker calls
    # share one durable operation; the broker must not admit them again.
    if program == "managed-dmr":
        return "read" if args[-1] == "--status" else "digital-bridge-local"
    if program == "ysf":
        return "read" if args[0] == "--catalog-status" else "digital-bridge-local"
    if program in {"p25", "nxdn"}:
        return "read" if args[0] == "status" else "digital-bridge-local"
    if program == "m17":
        if args == ["catalog"] or args[-1] == "status":
            return "read"
        # The fixed M17 helper binds the exact command durably and keeps the
        # operation unresolved until a connector proof; a queued broker
        # response is never treated as completion.
        return "m17-local"
    if program == "net-mode":
        return "net-mode-local"
    if program == "echolink-setup":
        # The fixed EchoLink helper takes its own lock and a backup before
        # every change and restores it on failure; reads change nothing.
        return "read" if args[0] in {"status", "diagnose"} else "echolink-local"
    return "unsupported"


def trusted_core():
    path = Path(__file__).resolve().with_name("asr-maintenance-coordinator.py")
    for item in (path, *path.parents):
        info = item.lstat()
        expected = stat.S_ISREG if item == path else stat.S_ISDIR
        if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Untrusted maintenance coordinator")
    return runpy.run_path(str(path))["Coordinator"]()


def completed(response):
    if not isinstance(response, dict) or response.get("exitCode") != 0:
        return False
    try:
        output = json.loads(response["stdout"])
    except (KeyError, TypeError, ValueError):
        return False
    return (isinstance(output, dict) and output.get("ok") is True
            and not any(output.get(key) for key in
                        ("queued", "pending", "manualInterventionRequired", "recoveryRequired")))


SETUP_ROUTES = frozenset({"backup","m17-plan","p25-plan","nxdn-plan","ysf-plan","dstar-plan","dmr-plan",
                         "p25-install","nxdn-install","ysf-install","dstar-install","dmr-install","dmr-diagnose",
                         "dmr-security-update","net-bridge-plan","bridge-renumber-plan","bridge-renumber"})


@contextmanager
def setup_admission(coordinator, command, payload):
    # Nested Net/M17 lifecycle mutations are not admitted as synchronous setup.
    if command not in SETUP_ROUTES or (command.endswith("-install") and
            str(payload.get("bridgeRole") or "standard")!="standard"):
        raise RuntimeError("This setup route requires separate maintenance qualification")
    rid=str(uuid.uuid4())
    with coordinator.admit("configuration_write",rid,reference="setup-"+command+"-"+rid) as op:
        op.start()
        def finish(result):
            if not isinstance(result,dict) or result.get("ok") is not True or any(
                    result.get(k) for k in ("queued","pending","manualInterventionRequired","recoveryRequired")):
                raise RuntimeError("Bridge setup completion not verified")
            op.finish_verified()
        yield finish


def run_net_mode(coordinator, current_mode, requested_mode, execute):
    """Local fixed mode helper owns admission, not the broker.

    M17 transitions may queue connector commands during teardown/rollback;
    do not nest that asynchronous operation under a synchronous receipt.
    """
    if current_mode not in {"dmr","ysf","p25","nxdn"} or requested_mode not in {"dmr","ysf","p25","nxdn"}:
        raise RuntimeError("M17 or unrecognized Net Bridge transition is not enrolled")
    rid=str(uuid.uuid4())
    with coordinator.admit("configuration_write",rid,reference="net-mode-"+requested_mode+"-"+rid) as op:
        op.start()
        result=execute()
        if (not isinstance(result,dict) or result.get("ok") is not True or
                result.get("ready") is not True or result.get("mode")!=requested_mode
                or result.get("node")!=1999):
            raise RuntimeError("Net Bridge mode completion not verified")
        op.finish_verified()
        return result


def run_standard_link(coordinator, verb, identity, execute):
    """Single admission owned by the fixed host helper, including direct calls."""
    if verb not in {"connect", "disconnect"} or not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", identity):
        raise RuntimeError("Invalid coordinated Standard Bridge request")
    rid = str(uuid.uuid4())
    with coordinator.admit("configuration_write", rid, reference="standard-link-" + rid) as op:
        op.start()
        result = execute()
        desired = verb == "connect"
        if (not isinstance(result, dict) or result.get("ok") is not True
                or result.get("bridgeId") != identity or result.get("linked") is not desired
                or result.get("manualDisconnect") is not (not desired)
                or any(result.get(k) for k in ("queued", "pending", "recoveryRequired", "manualInterventionRequired"))):
            raise RuntimeError("Standard Bridge link and saved recovery policy were not verified")
        op.finish_verified()
        return result


def run_digital_bridge(coordinator, mode, action, identity, execute, precheck=None):
    """Single admission owned by direct managed DMR, YSF, P25 and NXDN control calls.

    precheck runs the helper's read-only input and configuration validation
    before admission, so an ordinary rejected request (bad target, tuning
    disabled) is refused without leaving a started operation that blocks all
    host maintenance for review. The helper still re-validates in execute.
    """
    actions = {"connect", "disconnect"}
    if mode == "ysf":
        actions |= {"import-hosts", "sync-custom-hosts"}
    elif mode == "dmr":
        actions |= {"set-static-token", "clear-static-token"}
    if mode not in {"dmr", "ysf", "p25", "nxdn"} or action not in actions:
        raise RuntimeError("Invalid coordinated digital bridge request")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", str(identity or "")):
        raise RuntimeError("Invalid coordinated digital bridge identity")
    if precheck is not None:
        precheck()
    rid = str(uuid.uuid4())
    with coordinator.admit("configuration_write", rid, reference=f"{mode}-{action}-{rid}") as op:
        op.start()
        result = execute()
        if isinstance(result, list):
            verified = all(isinstance(item, dict) and item.get("ok") is True for item in result)
        else:
            verified = (
                isinstance(result, dict)
                and result.get("ok") is True
                and not any(result.get(k) for k in ("queued", "pending", "recoveryRequired", "manualInterventionRequired"))
            )
        if not verified:
            raise RuntimeError("Digital bridge mutation completion not verified")
        op.finish_verified()
        return result


def run(request, profile, execute, *, coordinator=None):
    if not enrolled():
        return execute()
    if (profile.web_container != "allscan-reimagined-layered-allscan-1"
            or profile.asterisk_container != "allstarlink3"):
        raise RuntimeError("Maintenance writer enrollment restricted to Virtual")
    route = classify(request)
    if route == "read":
        return execute()
    if route in {"net-mode-local","setup-local","standard-link-local","digital-bridge-local","m17-local","echolink-local"}:
        # The fixed root helper owns admission and returns its original result.
        return execute()
    if route == "updater":
        if request.get("update") in {"check","status","diagnostic","preflight"}:
            return execute()
        if request.get("update") in {"queue","recover","rollback"}:
            # The updater requires an exact offer and a ready coordinator
            # before queueing; its fixed worker and recovery unit own durable
            # admission. The broker must not admit them a second time.
            return execute()
        raise RuntimeError("This updater route is not enrolled")
    if route != "writer":
        raise RuntimeError("This asynchronous maintenance route is not yet enrolled")
    coordinator = trusted_core() if coordinator is None else coordinator
    request_id = str(uuid.uuid4())
    with coordinator.admit("configuration_write", request_id, reference="broker-"+request_id) as op:
        op.start()
        result = execute()
        if not completed(result):
            raise RuntimeError("Configuration operation not verified; maintenance review required")
        op.finish_verified()
        return result
