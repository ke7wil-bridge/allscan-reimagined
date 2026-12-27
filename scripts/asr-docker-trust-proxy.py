#!/usr/bin/env python3
"""Trust the HTTPS reverse proxy in front of a Docker ASR node.

Tailscale Serve ends HTTPS on the host and reaches the container through the
published port, so Apache sees the Docker bridge gateway as the client and
plain HTTP.  Settings and rollback forms compare the browser's Origin with
the request scheme, so they need two root-owned lists:

  /etc/allscan-reimagined-trusted-proxies            exact proxy addresses
  /etc/allscan-reimagined-trusted-loopback-tls-hosts exact public host names

This writes the container's default gateway (the only proxy actually in use)
and the host names from ASR_TRUSTED_TLS_HOSTS (comma separated) or the
root-owned files /run/allscan-reimagined-host/trusted-tls-hosts
(host service) or /etc/allscan-reimagined/trusted-tls-hosts (persistent volume).  Administrator
lines already in the files are kept.  Nothing is trusted from request headers.
"""
from __future__ import annotations

import grp
import ipaddress
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

PROXIES = Path(os.environ.get("ASR_TRUSTED_PROXIES_FILE", "/etc/allscan-reimagined-trusted-proxies"))
HOSTS = Path(os.environ.get("ASR_TRUSTED_LOOPBACK_TLS_HOSTS", "/etc/allscan-reimagined-trusted-loopback-tls-hosts"))
HOST_FILES = [Path(os.environ.get("ASR_HOST_TRUSTED_TLS_HOSTS", "/run/allscan-reimagined-host/trusted-tls-hosts")),
              Path(os.environ.get("ASR_VOLUME_TRUSTED_TLS_HOSTS", "/etc/allscan-reimagined/trusted-tls-hosts"))]
ROUTE = Path(os.environ.get("ASR_PROC_NET_ROUTE", "/proc/net/route"))
HOST_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,252}")


def default_gateway(route_text: str) -> str:
    for line in route_text.splitlines()[1:]:
        fields = line.split()
        if len(fields) > 7 and fields[1] == "00000000" and fields[7] == "00000000" and int(fields[3], 16) & 2:
            raw = bytes.fromhex(fields[2])[::-1]
            return str(ipaddress.IPv4Address(raw))
    return ""


def owned_lines(path: Path) -> list[str] | None:
    """Lines of a regular, root-owned file nobody else can write; [] when absent."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022 or info.st_size > 8192:
        return None
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def merge(path: Path, wanted: list[str]) -> list[str]:
    existing = owned_lines(path)
    if existing is None:
        return []
    known = {line.lower() for line in existing}
    added = [item for item in wanted if item.lower() not in known]
    if added:
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix=".trust.")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(existing + added) + "\n")
        # Readable by the web server group only; root owns it and nobody else writes.
        os.chmod(name, 0o640)
        try:
            os.chown(name, -1, grp.getgrnam("www-data").gr_gid)
        except (KeyError, PermissionError):
            pass
        os.replace(name, path)
    return added


def wanted_hosts(env: str, file_lines: list[str]) -> list[str]:
    out: list[str] = []
    for item in [part.strip().lower() for part in env.split(",")] + [line.lower() for line in file_lines]:
        if item and HOST_RE.fullmatch(item) and item not in out:
            out.append(item)
    return out


def main() -> int:
    if os.environ.get("ASR_UPDATE_MODE", "native") == "native":
        return 0
    gateway = default_gateway(ROUTE.read_text(encoding="utf-8")) if ROUTE.exists() else ""
    if gateway and not ipaddress.ip_address(gateway).is_unspecified:
        for item in merge(PROXIES, [gateway]):
            print(f"Trusted Docker proxy address for same-origin checks: {item}")
    host_lines = [line for source in HOST_FILES for line in (owned_lines(source) or [])]
    for item in merge(HOSTS, wanted_hosts(os.environ.get("ASR_TRUSTED_TLS_HOSTS", ""), host_lines)):
        print(f"Trusted HTTPS host name for same-origin checks: {item}")
    return 0


def self_test() -> None:
    global PROXIES, HOSTS
    route = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
             "eth0\t00000000\t010015AC\t0003\t0\t0\t0\t00000000\t0\t0\t0\n"
             "eth0\t000015AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
    assert default_gateway(route) == "172.21.0.1"
    assert default_gateway(route.replace("0003", "0001")) == ""
    assert default_gateway("") == ""
    assert wanted_hosts("Node.TS.net, bad host,;x, ", ["other.example", "BAD_NAME"]) == ["node.ts.net", "other.example"]
    with tempfile.TemporaryDirectory(prefix="asr-docker-trust-") as temporary:
        root = Path(temporary)
        PROXIES, HOSTS = root / "proxies", root / "hosts"
        assert merge(PROXIES, ["172.21.0.1"]) == ["172.21.0.1"]
        assert merge(PROXIES, ["172.21.0.1"]) == [], "added once"
        assert oct(PROXIES.stat().st_mode & 0o777) == "0o640"
        HOSTS.write_text("admin.example\n", encoding="utf-8")
        HOSTS.chmod(0o644)
        assert merge(HOSTS, ["node.ts.net"]) == ["node.ts.net"]
        assert HOSTS.read_text(encoding="utf-8") == "admin.example\nnode.ts.net\n", "admin lines kept"
        HOSTS.chmod(0o666)
        assert merge(HOSTS, ["more.ts.net"]) == [], "writable file left alone"
        link = root / "link"
        link.symlink_to(HOSTS)
        assert merge(link, ["x.example"]) == [], "symlink left alone"
    print("asr-docker-trust-proxy self-test passed")


if __name__ == "__main__":
    if sys.argv[1:] == ["self-test"]:
        self_test()
    else:
        raise SystemExit(main())
