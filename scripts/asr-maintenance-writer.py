"""Candidate host-broker admission for synchronous configuration changes.

Only the explicitly reviewed Virtual host is eligible. A root-owned opt-in
marker keeps existing deployments unchanged. Unknown or asynchronous routes
are rejected during enrollment until their worker lifecycle is qualified.
"""
import json
import os
from pathlib import Path
import runpy
import stat
import uuid

MARKER = Path("/etc/allscan-reimagined/maintenance-writers-enrolled")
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
        # Plan commands are included conservatively: some allocate or persist
        # prerequisite state. Do not assume a planning route is read-only.
        return "writer"
    if kind != "control":
        return "unsupported"
    program, args = request["program"], request["args"]
    if program in {"asterisk-read", "service-status"}:
        return "read"
    if program == "standard-link":
        return "read" if args == ["--plan-json"] else "writer"
    if program == "managed-dmr":
        return "read" if args[-1] == "--status" else "writer"
    if program == "ysf":
        return "read" if args[0] == "--catalog-status" else "writer"
    if program in {"p25", "nxdn"}:
        return "read" if args[0] == "status" else "writer"
    if program == "m17":
        if args == ["catalog"] or args[-1] == "status":
            return "read"
        # Queued M17 connector work is not proven by broker exit.
        return "unsupported"
    if program == "net-mode":
        return "net-mode-local"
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


def run(request, profile, execute, *, coordinator=None):
    if not enrolled():
        return execute()
    if (profile.web_container != "allscan-reimagined-layered-allscan-1"
            or profile.asterisk_container != "allstarlink3"):
        raise RuntimeError("Maintenance writer enrollment restricted to Virtual")
    route = classify(request)
    if route == "read":
        return execute()
    if route == "net-mode-local":
        # The fixed root helper owns admission and returns its original result.
        return execute()
    if route == "updater":
        if request.get("update") in {"check","status","diagnostic","preflight"}:
            return execute()
        raise RuntimeError("Managed updater worker migration must be qualified before activation")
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
