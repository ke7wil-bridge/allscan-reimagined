#!/usr/bin/env python3
"""Narrow root broker for bridge provisioning from an unprivileged web tier."""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import socket
import struct
import stat
import runpy
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
HELPER = HERE / "asr-bridge-setup-helper.py"
UPDATER = HERE / "asr-container-updater.py"
MAX_REQUEST = 3 * 1024 * 1024
MAX_RESPONSE = 1024 * 1024
MAX_CONTROL_STDIN = 2 * 1024 * 1024
COMMANDS = frozenset({
    "m17-plan", "m17-install", "p25-plan", "p25-install",
    "nxdn-plan", "nxdn-install", "ysf-plan", "ysf-install",
    "dstar-plan", "dstar-install", "ambe-sticks", "endpoint-inventory",
    "dmr-plan", "dmr-install", "dmr-diagnose",
    "dmr-security-update",
    "net-bridge-plan", "net-bridge-install", "net-bridge-reset",
    "bridge-renumber-plan", "bridge-renumber",
    "zello-plan", "zello-install", "zello-retire-plan", "zello-retire",
})
# Zello requests carry credentials on stdin only (never argv, logs or results);
# accept nothing but the exact fields the Zello setup helper understands.
# "_requestId" is the page's per-request identifier; the setup helper strips and checks it.
ZELLO_PLAN_KEYS = frozenset({"_requestId", "bridgeId", "username", "channel", "issuer", "wsEndpoint", "title",
                             "bridgeNode", "zelloToAslGainDb", "aslToZelloGainDb"})
ZELLO_INSTALL_KEYS = ZELLO_PLAN_KEYS | {"planDigest", "password", "privateKey"}
ZELLO_RETIRE_PLAN_KEYS = frozenset({"_requestId", "bridgeId"})
ZELLO_RETIRE_KEYS = frozenset({"_requestId", "bridgeId", "planDigest", "confirmation"})
ZELLO_KEYS = {"zello-plan": ZELLO_PLAN_KEYS, "zello-install": ZELLO_INSTALL_KEYS,
              "zello-retire-plan": ZELLO_RETIRE_PLAN_KEYS, "zello-retire": ZELLO_RETIRE_KEYS}
UPDATE_OPERATIONS = frozenset({"check", "preflight", "queue", "recover", "rollback", "status", "diagnostic"})
PROGRAMS = {
    "asterisk-read": str(HERE / "asr-container-asterisk.py"),
    "service-status": str(HERE / "asr-container-systemctl.py"),
    "managed-dmr": "/usr/local/sbin/allscan-reimagined-managed-dmr-net-control",
    "ysf": "/usr/local/sbin/allscan-reimagined-ysf-bridge-control",
    "p25": "/usr/local/sbin/allscan-reimagined-p25-bridge-control",
    "nxdn": "/usr/local/sbin/allscan-reimagined-nxdn-bridge-control",
    "m17": "/usr/local/sbin/allscan-reimagined-m17-bridge-control",
    "net-mode": "/usr/local/sbin/allscan-reimagined-net-bridge-mode-control",
    "standard-link": str(HERE / "asr-container-standard-link.py"),
    "zello-dashboard": str(HERE / "asr-container-zello-dashboard.py"),
    # EchoLink Setup (Settings > Bridges). The same helper as native installs; the
    # provisioning profile in its environment points it at the bind-mounted
    # Asterisk configuration and the Asterisk container.
    "echolink-setup": str(HERE / "asr-echolink-setup.py"),
}
ECHOLINK_READ_VERBS = frozenset({"status", "diagnose"})
ECHOLINK_CHANGE_VERBS = frozenset({"apply", "gain", "enable", "disable", "rollback"})
MAX_ECHOLINK_STDIN = 16 * 1024
DOCKER_HOME = "/var/cache/allscan-reimagined/docker-home"
DOCKER_CONFIG = "/var/cache/allscan-reimagined/docker-config"
BUILDX_CONFIG = "/var/cache/allscan-reimagined/buildx"


class BrokerError(RuntimeError):
    pass


def child_environment(profile_path: Path, profile) -> dict[str, str]:
    """Return the complete, non-inherited environment for privileged helpers."""
    environment = {
        "PATH": f"{HERE / 'container-host-bin'}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        # Docker's buildx plugin normally falls back to $HOME/.docker/buildx.
        # Pin all three locations because this environment intentionally
        # replaces (rather than extends) the systemd service environment.
        "HOME": DOCKER_HOME,
        "DOCKER_CONFIG": DOCKER_CONFIG,
        "BUILDX_CONFIG": BUILDX_CONFIG,
        "ASR_CONTAINER_PROVISIONING_PROFILE": str(profile_path),
    }
    return environment


def load_backend():
    import importlib.util
    path = HERE / "asr-provisioning-backend.py"
    spec = importlib.util.spec_from_file_location("asr_provisioning_backend_broker", path)
    if not spec or not spec.loader:
        raise BrokerError("provisioning backend module is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def peer_uid(fd: int = 0) -> int:
    try:
        sock = socket.socket(fileno=os.dup(fd))
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", raw)
        return uid
    except OSError as exc:
        test_uid = os.environ.get("ASR_BROKER_TEST_PEER_UID")
        if test_uid and os.environ.get("ASR_BROKER_TESTING") == "1":
            return int(test_uid)
        raise BrokerError("broker request is not a Unix socket") from exc


def read_request(stream=sys.stdin.buffer) -> dict:
    raw = stream.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        raise BrokerError("broker request exceeds size limit")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BrokerError("broker request is not valid JSON") from exc
    if not isinstance(value, dict):
        raise BrokerError("broker request has an invalid shape")
    if set(value) == {"schema", "command", "payload"}:
        if value.get("schema") != 1 or value.get("command") not in COMMANDS:
            raise BrokerError("broker command is not allowed")
        if not isinstance(value.get("payload"), dict):
            raise BrokerError("broker payload must be an object")
        allowed_keys = ZELLO_KEYS.get(value["command"])
        if allowed_keys is not None and not set(value["payload"]) <= allowed_keys:
            raise BrokerError("broker payload has unsupported fields")
        value["kind"] = "setup"
    elif set(value) in ({"schema", "update"}, {"schema", "update", "jobId"}, {"schema", "update", "offer"}):
        operation = value.get("update")
        job = value.get("jobId", "")
        if (value.get("schema") != 1 or operation not in UPDATE_OPERATIONS
                or (operation in {"status", "diagnostic"}) != bool(job)
                or (job and re.fullmatch(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}", job) is None)):
            raise BrokerError("broker update operation is not allowed")
        if "offer" in value:
            offer = value["offer"]
            if (operation != "queue" or not isinstance(offer, dict) or set(offer) != {"version", "sha256"}
                    or not isinstance(offer["version"], str) or len(offer["version"]) > 80
                    or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)\.[0-9]+(?:\.[0-9]+)*)?", offer["version"])
                    or not isinstance(offer["sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", offer["sha256"])):
                raise BrokerError("invalid update offer")
        value["kind"] = "update"
    elif set(value) in ({"schema", "program", "args"},
                        {"schema", "program", "args", "stdinBase64"}):
        if value.get("schema") != 1 or value.get("program") not in PROGRAMS:
            raise BrokerError("broker control program is not allowed")
        if not isinstance(value.get("args"), list) or not all(isinstance(item, str) for item in value["args"]):
            raise BrokerError("broker control arguments are invalid")
        validate_control(value["program"], value["args"])
        encoded = value.get("stdinBase64")
        expects_stdin = value["program"] == "ysf" and len(value["args"]) == 2 \
            and value["args"][0] == "--import-hosts"
        # EchoLink changes may carry a small JSON request (it can hold the
        # EchoLink password); reads never carry input.
        echolink_change = value["program"] == "echolink-setup" and value["args"][0] in ECHOLINK_CHANGE_VERBS
        if echolink_change:
            expects_stdin = encoded is not None
        if (encoded is None) != (not expects_stdin) or (encoded is not None and not isinstance(encoded, str)):
            raise BrokerError("broker control input is invalid")
        if encoded is not None:
            try:
                control_stdin = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise BrokerError("broker control input is invalid") from exc
            if (not control_stdin or len(control_stdin) > MAX_CONTROL_STDIN
                    or (echolink_change and len(control_stdin) > MAX_ECHOLINK_STDIN)):
                raise BrokerError("broker control input exceeds size limit")
            value["controlStdin"] = control_stdin
        value["kind"] = "control"
    else:
        raise BrokerError("broker request has an invalid shape")
    return value


def validate_control(program: str, args: list[str]) -> None:
    import re
    bid = lambda value: re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", value) is not None
    user = lambda value: re.fullmatch(r"[A-Za-z0-9_.@+-]{1,80}", value) is not None
    number = lambda value, maximum: value.isdigit() and 1 <= int(value) <= maximum
    valid = False
    if program == "asterisk-read":
        valid = (len(args) == 2 and args[0] == "-rx"
                 and re.fullmatch(r"rpt lstats [0-9]{3,10}", args[1]) is not None)
    elif program == "service-status":
        properties = ["-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestampMonotonic"]
        unit_pattern = (
            r"(?:allscan-reimagined-zello-isolated|"
            r"allscan-reimagined-m17-bridge@[a-z][a-z0-9_-]{1,31}|"
            r"asr-dmr-(?:vocoder|mmdvm|analog|admin)-[a-z][a-z0-9_-]{1,31}|"
            r"(?:p25gateway|nxdngateway|ysfgateway|dstargateway|mmdvm-bridge|analog-bridge|"
            r"md380-emu|asr-mqtt|asr-ambe)-[a-z][a-z0-9_-]{1,31})\.service"
        )
        if args[:1] == ["show-batch"]:
            units = args[1:]
            valid = (2 <= len(units) <= 8 and len(set(units)) == len(units)
                     and all(re.fullmatch(unit_pattern, unit) for unit in units))
        else:
            valid = (len(args) == 9 and args[0] == "show" and args[2] == "--no-pager"
                     and args[3:] == properties
                     and re.fullmatch(unit_pattern, args[1]) is not None)
    elif program == "managed-dmr":
        valid = ((len(args) == 4 and args[:1] == ["--bridge"] and bid(args[1])
                  and args[2] == "--connect" and number(args[3], 16777215) and args[3] != "4000")
                 or (len(args) == 3 and args[:1] == ["--bridge"] and bid(args[1])
                     and args[2] in {"--disconnect", "--status"}))
    elif program == "ysf":
        valid = ((len(args) == 5 and args[0] == "--connect" and bid(args[1])
                  and re.fullmatch(r"[0-9]{5}", args[2]) and args[3] == "--user" and user(args[4]))
                 or (len(args) == 4 and args[0] == "--disconnect" and bid(args[1])
                     and args[2] == "--user" and user(args[3]))
                 or (len(args) == 2 and args[0] in {"--catalog-status", "--import-hosts"}
                     and bid(args[1])))
    elif program in {"p25", "nxdn"}:
        destination_ok = lambda value: (number(value, 65534) and int(value) >= 11
                                        and int(value) not in ({20, 9999, 10999} if program == "p25" else {20, 9999}))
        valid = ((len(args) == 5 and args[0] == "connect" and bid(args[1])
                  and destination_ok(args[2]) and args[3] == "--user" and user(args[4]))
                 or (len(args) == 4 and args[0] == "disconnect" and bid(args[1])
                     and args[2] == "--user" and user(args[3]))
                 or (len(args) == 2 and args[0] == "status" and bid(args[1])))
    elif program == "m17":
        valid = ((args == ["catalog"])
                 or (len(args) == 3 and args[0] == "--bridge" and bid(args[1]) and args[2] == "status")
                 or (len(args) == 3 and args[0] == "--bridge" and bid(args[1])
                     and args[2] in {"qualification-start", "qualification-complete", "qualification-cancel"})
                 or (len(args) == 5 and args[0] == "--bridge" and bid(args[1])
                     and args[2] == "--user" and user(args[3]) and args[4] == "disconnect")
                 or (len(args) == 9 and args[0] == "--bridge" and bid(args[1])
                     and args[2] == "--user" and user(args[3]) and args[4] == "connect"
                     and args[5] == "--reflector" and re.fullmatch(r"M17-[A-Z0-9]{3}", args[6])
                     and args[7] == "--module" and re.fullmatch(r"[A-Z]", args[8])))
    elif program == "zello-dashboard":
        valid = args == [] or args == ["--pending"]
    elif program == "standard-link":
        valid = args == ["--plan-json"] or (len(args) == 3 and args[0] == "--manual-link"
                  and args[1] in {"connect", "disconnect"} and bid(args[2]))
    elif program == "echolink-setup":
        valid = ((len(args) == 1 and args[0] in ECHOLINK_READ_VERBS)
                 or (len(args) == 3 and args[0] in ECHOLINK_CHANGE_VERBS and args[1] == "--actor"
                     and re.fullmatch(r"[A-Za-z0-9_.@+-]{1,80}", args[2]) is not None))
    elif program == "net-mode":
        valid = len(args) == 2 and args[0] == "--mode" and (args[1] in {"dmr", "ysf", "p25", "nxdn", "m17"}
                                                             or re.fullmatch(r"dmr-[a-z][a-z0-9]{1,23}", args[1]) is not None)
    if not valid:
        raise BrokerError("broker control arguments are not allowed")


def execute(request: dict, profile_path: Path = PROFILE) -> dict:
    backend = load_backend()
    try:
        profile = backend.load_profile(profile_path)
    except backend.BackendError as exc:
        raise BrokerError(str(exc)) from exc
    if profile is None:
        raise BrokerError("container provisioning profile is unavailable")
    if peer_uid() != profile.client_uid:
        raise BrokerError("broker peer is not authorized")
    try:
        if request["kind"] == "control" and request["program"] in {"service-status", "asterisk-read", "zello-dashboard"}:
            # Only the two explicitly read-only external programs qualify.
            # Recheck their allowlists at the execution boundary; never use a
            # read snapshot for setup, update, or bridge-control operations.
            validate_control(request["program"], request["args"])
            backend.validate_read_profile(profile)
        else:
            backend.validate_active_profile(profile)
    except backend.BackendError as exc:
        raise BrokerError(str(exc)) from exc
    executable = (HELPER if request["kind"] == "setup" else
                  UPDATER if request["kind"] == "update" else Path(PROGRAMS[request["program"]]))
    if not executable.is_file() or executable.is_symlink():
        raise BrokerError("host bridge helper is unavailable")
    info = executable.stat()
    parent = executable.parent.stat()
    if (info.st_uid != 0 or info.st_nlink != 1 or info.st_mode & 0o022
            or parent.st_uid != 0 or parent.st_mode & 0o022):
        raise BrokerError("host bridge helper permissions are unsafe")
    environment = child_environment(profile_path, profile)
    if request["kind"] == "setup":
        argv = [str(executable), request["command"]]
    elif request["kind"] == "update":
        argv = [str(executable), request["update"]]
        if request.get("jobId"):
            argv.append(request["jobId"])
    else:
        argv = [str(executable), *request["args"]]
    # P25/NXDN keep their authenticated MQTT brokers on loopback in the
    # Asterisk container network namespace.  Run their short-lived root control
    # commands in that namespace as well; the long-running status watchers use
    # the same launcher and drop to the dedicated service account after entry.
    if request["kind"] == "control" and request["program"] in {"p25", "nxdn"}:
        environment["ASR_CONTAINER_WATCH_CONFIG"] = "/run/allscan-reimagined-bridge-rpc/config.json"
        environment["ASR_CONTAINER_WATCH_SECRETS"] = "/run/allscan-reimagined-bridge-rpc/bridge-mqtt-secrets.json"
        netns = HERE / "asr-container-netns-exec.py"
        netns_info = netns.stat()
        if (not netns.is_file() or netns.is_symlink() or netns_info.st_uid != 0
                or netns_info.st_nlink != 1 or netns_info.st_mode & 0o022):
            raise BrokerError("network namespace launcher is unsafe")
        argv = [str(netns), "--container", profile.asterisk_container,
                "--proc-root", str(profile.host_proc), "--", *argv]
    input_data = (json.dumps(request["payload"], separators=(",", ":"))
                  if request["kind"] == "setup" else
                  json.dumps(request["offer"], separators=(",", ":")) if request["kind"] == "update" and "offer" in request
                  else b"" if request["kind"] == "update" else request.get("controlStdin"))
    text_mode = isinstance(input_data, str)
    def invoke():
        result = subprocess.run(
            argv, input=input_data,
            capture_output=True, text=text_mode, env=environment, check=False, timeout=1200,
        )
        stdout = result.stdout if isinstance(result.stdout, str) else result.stdout.decode("utf-8", "replace")
        stderr = result.stderr if isinstance(result.stderr, str) else result.stderr.decode("utf-8", "replace")
        if len(stdout) + len(stderr) > MAX_RESPONSE:
            raise BrokerError("host helper response exceeds size limit")
        if (request["kind"] == "setup" and request["command"].endswith("-install")
                and result.returncode == 0
                and not os.path.lexists(Path("/etc/asr-maintenance/maintenance-writers-enrolled"))):
            backend.refresh_watch_snapshots(profile)
        return {"schema": 1, "exitCode": result.returncode,
                "stdout": stdout, "stderr": stderr}

    # Avoid extra file/module work on frequent read-only telemetry paths.
    # The marker is an explicit coordinated cutover, not auto-enrollment.
    if request["kind"] == "control" and request["program"] in {"asterisk-read","service-status","zello-dashboard"}:
        return invoke()
    marker = Path("/etc/asr-maintenance/maintenance-writers-enrolled")
    if not os.path.lexists(marker):
        return invoke()
    path = HERE / "asr-maintenance-writer.py"
    for item in (path, HERE):
        info = item.lstat()
        expected = stat.S_ISREG if item == path else stat.S_ISDIR
        if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise BrokerError("Maintenance writer source is untrusted")
    try:
        return runpy.run_path(str(path))["run"](request, profile, invoke)
    except RuntimeError as exc:
        raise BrokerError(str(exc)) from exc


def write_response(response: dict) -> int:
    """Deliver one response; a disconnected peer cannot receive a retry."""
    payload = (json.dumps(response, separators=(",", ":")) + "\n").encode("ascii")
    fd = sys.stdout.fileno()
    try:
        sys.stdout.flush()
        # Bypass TextIOWrapper: an unbuffered short write can otherwise be
        # reported as a complete text write. Only advance by bytes accepted.
        pending = memoryview(payload)
        while pending:
            count = os.write(fd, pending)
            if count == 0:
                raise OSError("broker response write made no progress")
            pending = pending[count:]
    except (BrokenPipeError, ConnectionResetError):
        # A failed flush can leave bytes in Python's buffered stdout. Replace
        # its descriptor so interpreter shutdown cannot flush to the dead peer
        # and turn this expected transport event into exit status 120.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), fd)
        # Log only the numeric result, never the request or helper output.
        # This is a transport exit status, not an operation success signal.
        print(
            f"ASR broker: client disconnected during response; "
            f"response not delivered (exitCode={response['exitCode']})",
            file=sys.stderr, flush=True,
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", type=Path, default=PROFILE)
    args = parser.parse_args()
    try:
        response = execute(read_request(), args.profile)
    except (BrokerError, OSError, ValueError) as exc:
        response = {"schema": 1, "exitCode": 1, "stdout": "",
                    "stderr": json.dumps({"ok": False, "error": str(exc)}) + "\n"}
    return write_response(response)


if __name__ == "__main__":
    raise SystemExit(main())
