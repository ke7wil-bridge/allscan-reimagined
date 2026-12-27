#!/usr/bin/env python3
"""Fixed-program client for container-host bridge controls."""
from __future__ import annotations

import base64
import json
import os
import socket
import sys
from pathlib import Path

SOCKET = "/run/allscan-reimagined-host/bridge-setup.sock"
CONTROL_TIMEOUT_SECONDS = 120
MAX_CONTROL_STDIN = 2 * 1024 * 1024
NAMES = {
    "allscan-reimagined-asterisk-read": "asterisk-read",
    "allscan-reimagined-service-status": "service-status",
    "allscan-reimagined-managed-dmr-net-control": "managed-dmr",
    "allscan-reimagined-ysf-bridge-control": "ysf",
    "allscan-reimagined-p25-bridge-control": "p25",
    "allscan-reimagined-nxdn-bridge-control": "nxdn",
    "allscan-reimagined-m17-bridge-control": "m17",
    "allscan-reimagined-net-bridge-mode-control": "net-mode",
    "allscan-reimagined-fixed-bridge-recovery": "standard-link",
    "allscan-reimagined-echolink-setup": "echolink-setup",
    "allscan-reimagined-zello-dashboard": "zello-dashboard",
}
MAX_ECHOLINK_STDIN = 16 * 1024


def main() -> int:
    arguments = sys.argv[1:]
    program = NAMES.get(Path(sys.argv[0]).name)
    if program is None and arguments[:2] == ["--asr-program", "asterisk-read"]:
        program = "asterisk-read"
        arguments = arguments[2:]
    if program is None:
        print('{"ok":false,"error":"unsupported host control"}', file=sys.stderr)
        return 2
    request_object = {"schema": 1, "program": program, "args": arguments}
    if program == "ysf" and len(arguments) == 2 and arguments[0] == "--import-hosts":
        content = sys.stdin.buffer.read(MAX_CONTROL_STDIN + 1)
        if len(content) > MAX_CONTROL_STDIN:
            print('{"ok":false,"error":"YSFHosts.txt exceeds the 2 MB safety limit"}', file=sys.stderr)
            return 2
        request_object["stdinBase64"] = base64.b64encode(content).decode("ascii")
    if program == "echolink-setup" and "--actor" in arguments:
        # Change requests arrive as JSON on stdin (never argv); forward them.
        content = sys.stdin.buffer.read(MAX_ECHOLINK_STDIN + 1)
        if len(content) > MAX_ECHOLINK_STDIN:
            print('{"ok":false,"error":"Request is too large."}'); return 2
        request_object["stdinBase64"] = base64.b64encode(content or b"{}").decode("ascii")
    request = json.dumps(request_object, separators=(",", ":")).encode()
    path = os.environ.get("ASR_CONTAINER_HOST_SOCKET", SOCKET)
    if path != SOCKET and os.environ.get("ASR_BROKER_TESTING") != "1":
        print('{"ok":false,"error":"invalid broker socket"}', file=sys.stderr); return 2
    try:
        if os.geteuid() == 0:
            uid, gid = os.environ.get("SUDO_UID", ""), os.environ.get("SUDO_GID", "")
            if not uid.isdigit() or not gid.isdigit() or not 1 <= int(uid) <= 65535 or not 1 <= int(gid) <= 65535:
                raise RuntimeError("root client lacks a validated invoking UID")
            os.setgroups([]); os.setgid(int(gid)); os.setuid(int(uid))
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(CONTROL_TIMEOUT_SECONDS); connection.connect(path); connection.sendall(request); connection.shutdown(socket.SHUT_WR)
            response = b""
            while len(response) <= 1024 * 1024:
                chunk = connection.recv(65536)
                if not chunk: break
                response += chunk
                if len(response) > 1024 * 1024:
                    raise RuntimeError("broker response exceeds size limit")
        result = json.loads(response)
        if not isinstance(result, dict) or result.get("schema") != 1:
            raise RuntimeError("invalid broker response")
        success = result.get("exitCode") == 0
        target = sys.stdout if success else sys.stderr
        output = result.get("stdout") if success else (result.get("stderr") or result.get("stdout"))
        target.write(str(output or ""))
        return int(result.get("exitCode", 1))
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"ok": False, "error": f"host control unavailable: {exc}"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
