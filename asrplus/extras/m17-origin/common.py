"""Shared settings for the M17 origin publisher and receiver."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat

CONFIG = Path("/etc/asrplus/m17-origin.json")
NODE = re.compile(r"[0-9]{3,10}")
BRIDGE = re.compile(r"[0-9]{4}")
CALLSIGN = re.compile(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}")
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}")
USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
ABSOLUTE = re.compile(r"/[A-Za-z0-9._/-]{1,250}")
HISTORY_SECONDS = 43200


def read_trusted_json(path: Path, limit: int, extra_uids: tuple = ()):
    """A regular file owned by root, this user or a named service user; never a
    link, never group or world writable, bounded size."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid(), *extra_uids)
                or info.st_mode & 0o022 or info.st_size > limit):
            raise ValueError("untrusted file")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized file")
    return json.loads(raw)


def settings(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("settings must be an object")
    origin, bridge, relay = data.get("origin"), data.get("bridge"), data.get("relay")
    requires = data.get("requires", [])
    if (not all(isinstance(v, str) and NODE.fullmatch(v) for v in (origin, relay))
            or not isinstance(bridge, str) or not BRIDGE.fullmatch(bridge)
            or not isinstance(requires, list) or len(requires) > 8
            or not all(isinstance(v, str) and NODE.fullmatch(v) for v in requires)):
        raise ValueError("origin, bridge, relay or requires is invalid")
    clean = {"origin": origin, "bridge": bridge, "relay": relay, "requires": list(requires)}
    ssh = data.get("ssh")
    if ssh is not None:
        if (not isinstance(ssh, dict)
                or not HOST.fullmatch(str(ssh.get("host", "")))
                or not USER.fullmatch(str(ssh.get("user", "")))
                or not HOST.fullmatch(str(ssh.get("hostKeyAlias") or ssh.get("host")))
                or not all(ABSOLUTE.fullmatch(str(ssh.get(k, ""))) for k in ("identityFile", "knownHostsFile"))):
            raise ValueError("ssh settings are invalid")
        clean["ssh"] = {"host": ssh["host"], "user": ssh["user"],
                        "hostKeyAlias": ssh.get("hostKeyAlias") or ssh["host"],
                        "identityFile": ssh["identityFile"], "knownHostsFile": ssh["knownHostsFile"]}
    return clean


def load_settings(path: Path = CONFIG) -> dict:
    return settings(read_trusted_json(path, 8192))
