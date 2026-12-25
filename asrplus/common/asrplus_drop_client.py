"""Drop one callsign-only web or IaxRpt client from this hub.

Equivalent to standard ASR "Drop Client": hang up the exact IAX channel of a
client that has no AllStar node number. Fail closed: the callsign must match
exactly one eligible client channel on this hub, and hub links, bridges,
numbered AllStar nodes and anonymous sessions are never eligible.
"""
from __future__ import annotations

import re
import subprocess
from typing import Callable

CALLSIGN = re.compile(r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,7}")
# The only channel shapes a callsign-only client can own.
WEB_CHANNEL = re.compile(r"IAX2/allstar-public-[0-9]+")
IAXRPT_CHANNEL = re.compile(r"IAX2/[A-Za-z0-9_.@:+-]+-[0-9]+")
WT_HELPER = "/usr/local/bin/allscan_wt_clients.sh"
ASTERISK = "/usr/sbin/asterisk"

Runner = Callable[[list[str]], tuple[int, str]]


def _run(arguments: list[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return 75, str(error)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def runtime_runner(rt, local_node: str) -> Runner:
    """Run the fixed calls below through a Docker node's runtime adapter.

    ASR's web container has no Drop Client helper, so everything runs in the
    Asterisk container through the adapter's exact-command allowlist: the same
    channel listing, labelling and one-channel hangup that ASR's script does.
    """
    def ast(command: str) -> tuple[int, str]:
        return _run(rt.asterisk_argv(command))

    def run(arguments: list[str]) -> tuple[int, str]:
        try:
            if arguments == [WT_HELPER]:
                return 0, _wt_listing(ast, local_node)
            if len(arguments) == 3 and arguments[:2] == [WT_HELPER, "drop"]:
                if not (WEB_CHANNEL.fullmatch(arguments[2]) or IAXRPT_CHANNEL.fullmatch(arguments[2])):
                    return 2, "unsafe channel name"
                code, out = ast(f"channel request hangup {arguments[2]}")
                if code == 0 and re.search(r"requested hangup|success", out, re.I):
                    return 0, f"Drop requested: {arguments[2]}\n"
                return 3, out
            if arguments[:2] == [ASTERISK, "-rx"] and len(arguments) == 3:
                return _run(rt.asterisk_argv(arguments[2]))
            return 2, "not allowed"
        except RuntimeError as error:
            return 2, str(error)
    return run


def _wt_listing(ast: Callable[[str], tuple[int, str]], node: str) -> str:
    """Web Transceiver lines like ASR's helper: 'CALL (Web Transceiver)|ip|channel'."""
    code, concise = ast("core show channels concise")
    if code != 0:
        return ""
    lines = []
    for row in concise.splitlines():
        channel = row.split("!")[0]
        if not WEB_CHANNEL.fullmatch(channel):
            continue
        padded = f"{int(channel.rsplit('-', 1)[1]):05d}"
        _c, iax = ast("iax2 show channels")
        ip = next((f[0] for f in (l.split() for l in iax.splitlines())
                   if len(f) > 3 and f[2].startswith(padded + "/")), "")
        if not ip:
            continue
        _c, stats = ast(f"rpt lstats {node}")
        call = next((f[0] for f in (l.split() for l in stats.splitlines())
                     if len(f) > 3 and f[1] == ip and f[3] == "IN"), "Web Transceiver")
        lines.append(f"{call} (Web Transceiver)|{ip}|{channel}")
    return "\n".join(lines) + "\n"


def normalize_callsign(value: object) -> str:
    """Upper-case base callsign, or '' when the value is not a plain callsign."""
    text = str(value or "").strip().upper()
    # A callsign always has a letter; an all-digit value is an AllStar node.
    return text if CALLSIGN.fullmatch(text) and re.search(r"[A-Z]", text) else ""


def eligible_channels(callsign: str, local_node: str, run: Runner = _run) -> list[str]:
    """Every IAX channel on this hub that belongs to this callsign-only client."""
    call = normalize_callsign(callsign)
    if not call or not re.fullmatch(r"[0-9]{3,10}", str(local_node)):
        return []
    found: set[str] = set()
    # Web Transceiver sessions, labelled by ASR's own Drop Client helper.
    code, listing = run([WT_HELPER])
    if code == 0:
        for line in listing.splitlines():
            parts = [part.strip() for part in line.split("|")]
            if len(parts) != 3 or not parts[0].endswith(" (Web Transceiver)"):
                continue
            label_call = re.sub(r"[^A-Z0-9]", "", parts[0][: -len(" (Web Transceiver)")].upper())
            if label_call == call and WEB_CHANNEL.fullmatch(parts[2]):
                found.add(parts[2])
    # IaxRpt clients: an Up Rpt channel whose data is "<local node>,X,<CALL>".
    code, concise = run([ASTERISK, "-rx", "core show channels concise"])
    if code == 0:
        for line in concise.splitlines():
            fields = line.split("!")
            if (len(fields) > 6 and IAXRPT_CHANNEL.fullmatch(fields[0]) and fields[4] == "Up"
                    and fields[5] == "Rpt" and not WEB_CHANNEL.fullmatch(fields[0])):
                match = re.fullmatch(re.escape(str(local_node)) + r",X,([A-Za-z0-9_-]{2,32})", fields[6])
                if match and normalize_callsign(match.group(1)) == call:
                    found.add(fields[0])
    return sorted(found)


def drop_client(callsign: str, local_node: str, run: Runner = _run) -> dict:
    """Drop the single client owned by this callsign; never guess between several."""
    call = normalize_callsign(callsign)
    if not call:
        return {"ok": False, "exitCode": 2, "message": "invalid client callsign"}
    channels = eligible_channels(call, local_node, run)
    if not channels:
        return {"ok": False, "exitCode": 3, "message": f"no web or IaxRpt client {call} is connected to this hub"}
    if len(channels) > 1:
        return {"ok": False, "exitCode": 3,
                "message": f"{len(channels)} sessions match {call}; nothing was disconnected"}
    code, output = run([WT_HELPER, "drop", channels[0]])
    if code == 0 and output.strip().startswith("Drop requested:"):
        return {"ok": True, "exitCode": 0, "message": f"Dropped {call} ({channels[0]})", "channel": channels[0]}
    return {"ok": False, "exitCode": 75 if code == 75 else 1,
            "message": (output.strip() or "Asterisk did not accept the hangup request")[:200]}
