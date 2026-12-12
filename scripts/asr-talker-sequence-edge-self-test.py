#!/usr/bin/env python3
"""Sequence regressions for the Dec 7 talker QA edge cases D2-D5 (#473).

Independent QA (#451) left three attribution edge cases without coverage:

* missing YSF TX OFF: a TX ON whose OFF never reached the log must not hide
  the node owner's own radio as bridge loopback for the whole stale window;
* echo before TX ON: loopback of the node's own callsign logged just before
  the TX ON that caused it must not become Current or Last Talker;
* M17 identity mismatch: the reflector's last-heard list must not replace
  the caller that the reflector's own stream open named.

Timing reference (674982, YSF MMDVM_Bridge logs Dec 5-8): the reflector
never echoed the node's own stream during TX, so loopback is only expected
right at the TX ON edge (YSF_LOOPBACK_WINDOW_SECONDS).
"""
from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("asr_bridge_status", ROOT / "scripts/asr_bridge_status.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

LOCAL = frozenset({"KN4EWT", "KN4EWT-RPT"})
NOW = 1796531900


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def ysf(*lines: str) -> dict:
    state = module.initial_activity_state()
    for line in lines:
        module.apply_activity_line(state, line, "ysf", NOW, LOCAL, "")
    return state


def at(clock: str, text: str) -> str:
    return f"M: 2026-12-06 02:{clock} YSF, {text}"


def data(clock: str, call: str) -> str:
    return at(clock, f"received network data from {call:<10} to ALL        at {call}")


def end(clock: str, seconds: float) -> str:
    return at(clock, f"received network end of transmission, {seconds} seconds, 0% packet loss, BER: 0.0%")


def incoming(state: dict) -> list[str]:
    return [e.get("callsign") for e in state["tx_events"] if e.get("direction") == "incoming"]


# --- D2: missing YSF TX OFF -------------------------------------------------
# The bridge keyed (TX ON) and the OFF was lost. 90 s later the owner keys
# their own radio with the node callsign: that is a real over, not loopback.
d2 = ysf(at("31:00.300", "TX state = ON"),
         data("32:30.000", "KN4EWT"))
check(d2["role"] == "source" and d2["current_user"] == "KN4EWT",
      f"D2: owner's radio hidden after a missing TX OFF: {d2['role']} {d2['current_user']!r}")
module.apply_activity_line(d2, end("32:40.000", 10.0), "ysf", NOW, LOCAL, "")
check(incoming(d2) == ["KN4EWT"] and d2["last_source_user"] == "KN4EWT",
      f"D2: owner's over after a missing TX OFF was not recorded: {d2['tx_events']}")

# A missing TX OFF followed by a remote station still attributes the remote.
d2_remote = ysf(at("31:00.300", "TX state = ON"), data("32:30.000", "W1AW"), end("32:40.000", 10.0))
check(incoming(d2_remote) == ["W1AW"], "D2: remote station lost after a missing TX OFF")

# The next TX ON/OFF pair closes cleanly as one outgoing relay.
d2_next = ysf(at("31:00.300", "TX state = ON"), at("32:30.000", "TX state = ON"),
              at("32:40.000", "TX state = OFF"))
check(d2_next["role"] == "idle" and [e.get("direction") for e in d2_next["tx_events"]] == ["outgoing"],
      f"D2: relay after a missing TX OFF did not close once: {d2_next['tx_events']}")

# Guard: real loopback right after TX ON, repeated with every frame, stays relay.
loop = ysf(at("31:00.300", "TX state = ON"),
           *[data(f"31:0{second}.500", "KN4EWT") for second in range(7)],
           end("31:07.000", 6.5), at("31:07.100", "TX state = OFF"))
check(not incoming(loop) and not loop["last_source_user"],
      f"D2 guard: steady loopback became a talker: {loop['tx_events']} {loop['last_source_user']!r}")

# --- D3: echo before TX ON --------------------------------------------------
# Loopback of the node callsign is logged 200 ms before the TX ON that caused it.
before = ysf(data("31:00.100", "W1AW"), end("31:04.000", 3.9))  # earlier real talker
for line in (data("31:10.100", "KN4EWT"), at("31:10.300", "TX state = ON")):
    module.apply_activity_line(before, line, "ysf", NOW, LOCAL, "")
check(before["role"] == "relay" and before["current_user"] == "",
      f"D3: echo before TX ON stayed a talker: {before['role']} {before['current_user']!r}")
check(before["last_source_user"] == "W1AW" and before["last_user"] == "W1AW",
      f"D3: echo before TX ON replaced Last Talker: {before['last_source_user']!r}")
for line in (data("31:10.400", "KN4EWT"), end("31:15.000", 4.9), at("31:15.100", "TX state = OFF")):
    module.apply_activity_line(before, line, "ysf", NOW, LOCAL, "")
check(incoming(before) == ["W1AW"] and before["role"] == "idle",
      f"D3: echo before TX ON was recorded as an incoming over: {before['tx_events']}")

# Guard: the owner's real over that the bridge doubles much later stays recorded
# as the Last Talker (only a TX ON at the stream's start can be its cause).
doubled = ysf(data("31:00.100", "KN4EWT"), data("31:00.200", "KN4EWT"),
              data("31:08.000", "KN4EWT"), at("31:08.100", "TX state = ON"))
check(doubled["last_source_user"] == "KN4EWT",
      f"D3 guard: owner's over undone by a later TX ON: {doubled['last_source_user']!r}")

# Guard: a remote station right before TX ON is never undone.
remote = ysf(data("31:00.100", "W1AW"), at("31:00.300", "TX state = ON"))
check(remote["last_source_user"] == "W1AW", "D3 guard: remote station undone by TX ON")

# --- Docker: the same YSF sequences through the sanitized host feed ---------
# Docker installs read YSF through the host activity publisher, which rewrites
# each line (sanitize_host_activity_line) before the container parses it.
# The rewrite must keep each line's timestamp and every voice line, or the
# loopback window above would behave differently on Docker.
def host_feed(lines: tuple[str, ...]) -> list[str]:
    fed = []
    for line in lines:
        clean = module.sanitize_host_activity_line(line, "ysf", NOW, resolve_id=False)
        check(bool(clean), f"Docker: host feed dropped a YSF line: {line!r}")
        # The container re-checks every published line; it must be stable.
        check(module.sanitize_host_activity_line(clean, "ysf", NOW, resolve_id=False) == clean,
              f"Docker: host feed line not stable on re-check: {clean!r}")
        fed.append(clean)
    return fed


def outcome(state: dict) -> tuple:
    return (state["role"], state["current_user"], state["last_user"],
            state["last_source_user"], incoming(state))


ysf_sequences = {
    "D2 owner after missing TX OFF": (at("31:00.300", "TX state = ON"), data("32:30.000", "KN4EWT"),
                                      end("32:40.000", 10.0)),
    "D2 remote after missing TX OFF": (at("31:00.300", "TX state = ON"), data("32:30.000", "W1AW"),
                                       end("32:40.000", 10.0)),
    "D2 steady loopback": (at("31:00.300", "TX state = ON"),
                           *[data(f"31:0{second}.500", "KN4EWT") for second in range(7)],
                           end("31:07.000", 6.5), at("31:07.100", "TX state = OFF")),
    "D3 echo before TX ON": (data("31:00.100", "W1AW"), end("31:04.000", 3.9),
                             data("31:10.100", "KN4EWT"), at("31:10.300", "TX state = ON"),
                             data("31:10.400", "KN4EWT"), end("31:15.000", 4.9),
                             at("31:15.100", "TX state = OFF")),
    "D3 owner over doubled later": (data("31:00.100", "KN4EWT"), data("31:00.200", "KN4EWT"),
                                    data("31:08.000", "KN4EWT"), at("31:08.100", "TX state = ON")),
    "D3 remote before TX ON": (data("31:00.100", "W1AW"), at("31:00.300", "TX state = ON")),
}
for name, lines in ysf_sequences.items():
    native, docker = outcome(ysf(*lines)), outcome(ysf(*host_feed(lines)))
    check(native == docker, f"Docker: {name} differs from native: native={native} docker={docker}")
# Spot-check that the Docker run reached the expected answers, not just agreement.
check(outcome(ysf(*host_feed(ysf_sequences["D3 echo before TX ON"])))[3:] == ("W1AW", ["W1AW"]),
      "Docker: echo before TX ON replaced Last Talker")
check(outcome(ysf(*host_feed(ysf_sequences["D2 owner after missing TX OFF"])))[3:] == ("KN4EWT", ["KN4EWT"]),
      "Docker: owner's over after a missing TX OFF was not recorded")

# --- D4/D5: M17 identity mismatch -------------------------------------------
# (Docker managed M17 reads ASR's own connector feed, not mrefd.json, so the
# reflector last-heard mismatch below applies to native installs only.)
reflector_users: list[dict] = []
real_path = module.Path


class FakeReflectorPath(type(real_path())):
    def read_text(self, *args, **kwargs):  # type: ignore[override]
        if str(self) == "/var/log/m17/mrefd.json":
            return json.dumps({"Users": reflector_users})
        return super().read_text(*args, **kwargs)


module.Path = FakeReflectorPath
try:
    T = 1796531700

    def opening(user: str, epoch: int) -> str:
        return f"{epoch}.100 h mrefd[1]: Opening stream on module A from client {user} with id 0x1 by user {user}"

    def closing(epoch: int) -> str:
        return f"{epoch}.900 h mrefd[1]: Closing stream on module A"

    def m17_end(epoch: int, seconds: float) -> str:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(epoch))
        return f"M: {stamp}.000 M17 received end of voice transmission, {seconds} seconds"

    def m17(*steps: tuple[str, str, int]) -> dict:
        state = module.initial_activity_state()
        for kind, line, now in steps:
            apply = module.apply_m17_journal if kind == "journal" else module.apply_m17_activity
            apply(state, line, now, "KN4EWT", "KN4EWT-N")
        return state

    # The stream was opened by W1AW; the reflector's last-heard list names
    # K1ABC within the +/-2 s match window. Current and Last must agree on W1AW.
    reflector_users[:] = [{"Source": "K1ABC", "LastHeardTime": T + 5}]
    mismatch = m17(("journal", opening("W1AW", T), T + 1))
    check(mismatch["current_user"] == "W1AW", "D4: journal caller not current")
    for kind, line, now in (("log", m17_end(T + 5, 5.0), T + 6), ("journal", closing(T + 5), T + 6)):
        (module.apply_m17_journal if kind == "journal" else module.apply_m17_activity)(
            mismatch, line, now, "KN4EWT", "KN4EWT-N")
    check(incoming(mismatch) == ["W1AW"] and mismatch["last_source_user"] == "W1AW",
          f"D4: reflector last-heard replaced the stream caller: {mismatch['tx_events']}")
    check(mismatch["role"] == "idle", "D4: stream did not close")

    # Agreement still records exactly one over.
    reflector_users[:] = [{"Source": "W1AW", "LastHeardTime": T + 5}]
    agree = m17(("journal", opening("W1AW", T), T + 1), ("log", m17_end(T + 5, 5.0), T + 6),
                ("journal", closing(T + 5), T + 6))
    check(incoming(agree) == ["W1AW"], f"D5: agreeing evidence duplicated or lost: {agree['tx_events']}")

    # No journal stream: the unique last-heard match is still used, and the
    # bridge's own reflector identity is still never a talker.
    reflector_users[:] = [{"Source": "W1AW", "LastHeardTime": T + 5}]
    log_only = m17(("log", m17_end(T + 5, 5.0), T + 6))
    check(incoming(log_only) == ["W1AW"], "D5: log-only end lost its unique reflector match")
    reflector_users[:] = [{"Source": "KN4EWT N", "LastHeardTime": T + 5}]
    own = m17(("log", m17_end(T + 5, 5.0), T + 6))
    check(not incoming(own), "D5: bridge's own reflector stream became a talker")

    # Ambiguous last-heard (two stations in the window) stays unknown.
    reflector_users[:] = [{"Source": "W1AW", "LastHeardTime": T + 5},
                          {"Source": "K1ABC", "LastHeardTime": T + 4}]
    ambiguous = m17(("log", m17_end(T + 5, 5.0), T + 6))
    check(not incoming(ambiguous), "D5: ambiguous reflector match was attributed")
finally:
    module.Path = real_path

print("Talker sequence edge cases D2-D5 self-test (native + Docker host feed): ok")
