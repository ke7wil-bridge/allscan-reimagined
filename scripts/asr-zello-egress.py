#!/usr/bin/env python3
"""Dedicated-UID IPv4 egress fence for the trusted Zello peer.

Only ASR's dedicated nftables table is managed. The fence remains in place
on service stop or manager failure; explicit, verified installer rollback
must remove it. Never flush the host firewall.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import subprocess

TABLE = "asr_zello_egress"
MARKER = "allscan-reimagined:zello-isolated-v1"
HOST = "zello.io"
NFT = "/usr/sbin/nft"
# On a Docker node the trusted peer shares the Asterisk container's network
# namespace, so the fence must be installed inside that namespace, through the
# same validated netns-exec route the other Docker bridges use. Empty = host.
PREFIX = []


def use_container_namespace(prefix):
    """Install and inspect the fence inside a container namespace (Docker)."""
    global PREFIX
    if prefix:
        if (not isinstance(prefix, list) or len(prefix) < 4
                or prefix[0] != "/usr/local/libexec/allscan-reimagined/asr-container-netns-exec.py"
                or prefix[-1] != "--" or any(not isinstance(i, str) for i in prefix)):
            raise ValueError("invalid container namespace prefix")
    PREFIX = list(prefix or [])


def addresses(values):
    result = set()
    for value in values:
        ip = ipaddress.IPv4Address(value)
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("non-public Zello endpoint address")
        result.add(str(ip))
    if not result or len(result) > 32:
        raise ValueError("invalid Zello endpoint address count")
    return sorted(result)


def resolve():
    return addresses(info[4][0] for info in
                     socket.getaddrinfo(HOST, 443, socket.AF_INET, socket.SOCK_STREAM))


def rules(uid, rx, tx, ips, *, replace=False, closed=False):
    if (type(uid) is not int or not 0 < uid < 2**31
            or type(rx) is not int or type(tx) is not int
            or not 1024 <= rx <= 65535 or not 1024 <= tx <= 65535 or rx == tx):
        raise ValueError("invalid egress identity or media ports")
    if closed:
        if ips:
            raise ValueError("closed fence cannot have endpoint addresses")
        ips = []
    else:
        ips = addresses(ips)
    commands = [f"delete table inet {TABLE}"] if replace else []
    commands += [
        f'add table inet {TABLE} {{ comment "{MARKER}"; }}',
        f"add chain inet {TABLE} output {{ type filter hook output priority -10; policy accept; }}",
        f"add rule inet {TABLE} output meta skuid {uid} ip daddr 127.0.0.1 udp sport {rx} udp dport {tx} counter accept",
    ]
    if ips:
        commands.append(f"add rule inet {TABLE} output meta skuid {uid} ip daddr {{ {', '.join(ips)} }} tcp dport 443 counter accept")
    commands.append(f"add rule inet {TABLE} output meta skuid {uid} counter reject")
    return "\n".join(commands) + "\n"


def nft(*args, input_text=None):
    result = subprocess.run([*PREFIX, NFT, *args], input=input_text, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=15, check=True)
    return result.stdout


def installed():
    data = json.loads(nft("-j", "list", "tables"))
    for item in data["nftables"]:
        table = item.get("table", {})
        if table.get("family") == "inet" and table.get("name") == TABLE:
            detail = json.loads(nft("-j", "list", "table", "inet", TABLE))
            records = [i["table"] for i in detail["nftables"] if "table" in i]
            if len(records) != 1:
                raise RuntimeError("refusing to modify unowned firewall table")
            marker = records[0].get("comment")
            if marker is None:
                # nftables 1.0.6 (Debian 12) omits table comments from
                # JSON even when the kernel retains the comment. Check the
                # exact table header and its immediate table-level comment
                # in textual output, never a rule comment or substring.
                lines = nft("list", "table", "inet", TABLE).splitlines()
                if (len(lines) >= 3 and lines[0].strip() == f"table inet {TABLE} {{"
                        and lines[1].strip() == f'comment "{MARKER}"'):
                    marker = MARKER
            if marker != MARKER:
                raise RuntimeError("refusing to modify unowned firewall table")
            return True
    return False


def install(uid, rx, tx, ips, *, closed=False):
    # nft batch replacement is atomic: never delete separately before add.
    batch = rules(uid, rx, tx, ips, replace=installed(), closed=closed)
    nft("-c", "-f", "-", input_text=batch)
    nft("-f", "-", input_text=batch)
    if not installed():
        raise RuntimeError("egress fence not installed")


def remove_owned(uid):
    """Rollback only the fresh install's marked, UID-scoped table."""
    if not installed():
        return
    detail = json.loads(nft("-j", "list", "table", "inet", TABLE))
    ruleset = [i["rule"] for i in detail["nftables"] if "rule" in i]
    if not ruleset or any(
            not any(expr.get("match", {}).get("left") == {"meta": {"key": "skuid"}}
                    and expr["match"].get("op") == "=="
                    and expr["match"].get("right") == uid
                    for expr in rule.get("expr", []))
            for rule in ruleset):
        raise RuntimeError("firewall UID ownership changed; rollback refused")
    nft("delete", "table", "inet", TABLE)
    if installed():
        raise RuntimeError("owned firewall table removal failed")
