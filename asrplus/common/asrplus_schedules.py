#!/usr/bin/env python3
"""Schedule control: pause cron schedules and timers on every node. Off by default.

One optional switch on the master (`/etc/asrplus/schedules.json`) plus each member's
signed `scheduleControl` setting. While it is on, the operator can pause or resume a
cron schedule, and enable, disable, pause or resume a systemd timer, on any
node from one page. Only what the node itself allows can be touched: each node
keeps its own root-owned list (`/etc/asrplus/schedule-control.json`) of schedule
names (each is one file in `/etc/cron.d`) and timer units. Nothing arbitrary is
ever run: the page and the signed command carry only a kind, a listed name and
one of a few fixed operations.

A paused schedule keeps its lines; each job line gets the marker
`#asrplus-paused# ` and resume removes exactly that marker, so nothing the
operator wrote is ever lost. Pausing a timer stops it until the node restarts;
disabling it also keeps it from starting at boot.

A pause can also be given a length. The node itself remembers when it ends
(`/var/lib/asrplus-schedules/until.json`) and resumes it, even if the master is
gone or schedule control has been turned off since. A small timer checks once a
minute and runs only while a timed pause is waiting to end.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Any, Callable

import asrplus_capacity as capacity
import asrplus_capacity_network as capnet
import asrplus_policy_store
from asrplus_command_integrity import load_central_hub

SETTINGS = "etc/asrplus/schedules.json"
ALLOW_LIST = "etc/asrplus/schedule-control.json"
CRON_DIR = "etc/cron.d"
REQUEST = "var/lib/asrplus-agent/schedule-request.json"
RESULT = "var/lib/asrplus-agent/schedule-result.json"
PAUSED = "#asrplus-paused# "
UNTIL = "var/lib/asrplus-schedules/until.json"
RESUME_TIMER = "asrplus-schedules-resume.timer"
# The length is part of the operation, so a node that does not know timed
# pauses refuses the command instead of pausing with no end.
TIMED = {f"pause-{minutes}": minutes for minutes in (30, 60, 240, 720, 1440)}
KINDS = {"schedule": ("pause", "resume", *TIMED), "timer": ("enable", "disable", "pause", "resume", *TIMED)}
GIVE_UP = 86400  # stop retrying an automatic resume that has failed for a day
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
CRON_FILE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
UNIT = re.compile(r"^[A-Za-z0-9@_:-]{1,80}\.timer$")
ENV_LINE = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_]*\s*=")
STAMP = re.compile(r"[^A-Za-z0-9 :+./-]")
MOST = 20
# The timers that keep a node reachable and in step with the master. They can
# never be listed, so nothing can cut a node off from the page that controls it.
PROTECTED = re.compile(r"^asrplus-(agent|puller|capacity-apply|update-manager|schedules-resume)\.timer$")


class CronError(capacity.CapacityError):
    pass


# ------------------------------------------------------------------ on a node


def _allow(env: capnet.Env) -> dict:
    value = capacity._read_json(env.path(ALLOW_LIST))
    schedules, timers = {}, []
    if isinstance(value, dict):
        for name, file in (value.get("schedules") or {}).items() if isinstance(value.get("schedules"), dict) else []:
            if isinstance(name, str) and NAME.fullmatch(name) and isinstance(file, str) and CRON_FILE.fullmatch(file):
                schedules[name] = file
        for unit in value.get("timers") if isinstance(value.get("timers"), list) else []:
            if isinstance(unit, str) and UNIT.fullmatch(unit) and not PROTECTED.fullmatch(unit) and unit not in timers:
                timers.append(unit)
    return {"schedules": dict(list(schedules.items())[:MOST]), "timers": timers[:MOST]}


def _save_allow(env: capnet.Env, allow: dict) -> None:
    capacity._atomic_json(env.path(ALLOW_LIST), {"schedules": allow["schedules"], "timers": allow["timers"]}, 0o600)


def _cron_path(env: capnet.Env, file: str) -> Path:
    """The one allowed cron.d file: a plain, root-owned file directly inside cron.d."""
    folder = env.path(CRON_DIR)
    path = folder / file
    try:
        info = path.lstat()
    except OSError as error:
        raise CronError("That schedule's file is missing.") from error
    if not stat.S_ISREG(info.st_mode) or folder.resolve() != path.resolve().parent:
        raise CronError("That schedule is not a plain file in /etc/cron.d.")
    if env.root == Path("/") and (info.st_uid != 0 or info.st_mode & 0o022):
        raise CronError("That schedule's file must be owned by root and not writable by others.")
    return path


def _is_job(line: str) -> bool:
    text = line.strip()
    return bool(text) and not text.startswith("#") and not ENV_LINE.match(text)


def _cron_state(lines: list[str]) -> tuple[str, int]:
    active = sum(1 for line in lines if _is_job(line))
    paused = sum(1 for line in lines if line.startswith(PAUSED))
    state = "empty" if not active and not paused else "paused" if not active else "active" if not paused else "mixed"
    return state, active + paused


def _set_cron(env: capnet.Env, file: str, op: str) -> str:
    path = _cron_path(env, file)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    if op == "pause":
        changed = [PAUSED + line if _is_job(line) else line for line in lines]
    else:
        changed = [line[len(PAUSED):] if line.startswith(PAUSED) else line for line in lines]
    if changed != lines:
        mode = stat.S_IMODE(path.stat().st_mode)
        temporary = path.with_name("." + path.name + ".asrplus")  # cron ignores names with a dot
        temporary.write_text("".join(changed), encoding="utf-8")
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    return _cron_state(changed)[0]


def _timer_facts(env: capnet.Env, unit: str) -> dict:
    result = env.run("systemctl", "show", "-p", "UnitFileState", "-p", "ActiveState",
                     "-p", "NextElapseUSecRealtime", "-p", "LastTriggerUSec", "--", unit)
    values = dict(line.split("=", 1) for line in (result.stdout or "").splitlines() if "=" in line)
    stamp = lambda key: STAMP.sub("", values.get(key, ""))[:40]  # noqa: E731
    return {"unit": unit, "enabled": values.get("UnitFileState") in {"enabled", "enabled-runtime", "static"},
            "active": values.get("ActiveState") == "active", "next": stamp("NextElapseUSecRealtime"),
            "last": stamp("LastTriggerUSec"), "found": result.returncode == 0 and "UnitFileState" in values}


@contextlib.contextmanager
def _locked(env: capnet.Env):
    """One change at a time: the page, a signed command and the automatic resume."""
    folder = env.path(UNTIL).parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder / ".lock", "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _waiting(env: capnet.Env) -> dict[str, dict]:
    """Timed pauses that have not ended: "kind:name" -> {until, target}."""
    value = capacity._read_json(env.path(UNTIL))
    return {key: row for key, row in (value.items() if isinstance(value, dict) else ())
            if isinstance(row, dict) and type(row.get("until")) is int and isinstance(row.get("target"), str)}


def _save_waiting(env: capnet.Env, waiting: dict) -> bool:
    """Store the timed pauses and run the resume timer only while there are any."""
    if waiting:
        capacity._atomic_json(env.path(UNTIL), waiting, 0o600)
        return env.run("systemctl", "enable", "--now", "--", RESUME_TIMER).returncode == 0
    env.path(UNTIL).unlink(missing_ok=True)
    return env.run("systemctl", "disable", "--now", "--", RESUME_TIMER).returncode == 0


def resume_due(env: capnet.Env, early: bool = False) -> int:
    """The resume timer: end every timed pause whose time has come (or all of them now). A failure is retried."""
    with _locked(env):
        waiting, now, failed = _waiting(env), int(env.clock()), 0
        for key, row in list(waiting.items()):
            if now < row["until"] and not early:
                continue
            try:
                if key.startswith("schedule:"):
                    _set_cron(env, row["target"], "resume")
                elif _timer_facts(env, row["target"])["enabled"] \
                        and env.run("systemctl", "start", "--", row["target"]).returncode != 0:
                    raise CronError("systemd could not start the timer")
            except (CronError, OSError, UnicodeError):
                failed += 1
                if now < row["until"] + GIVE_UP:
                    continue
            del waiting[key]
        _save_waiting(env, waiting)
    return 1 if failed else 0


def status(env: capnet.Env) -> dict:
    """What this node lets the master control, and its state right now."""
    allow = _allow(env)
    waiting = _waiting(env)
    schedules, problems = [], []
    for name, file in allow["schedules"].items():
        try:
            lines = _cron_path(env, file).read_text(encoding="utf-8").splitlines()
            state, jobs = _cron_state(lines)
            schedules.append({"name": name, "state": state, "jobs": jobs})
        except (CronError, OSError, UnicodeError):
            schedules.append({"name": name, "state": "missing", "jobs": 0})
            problems.append(name)
    timers = [_timer_facts(env, unit) for unit in allow["timers"]]
    problems += [item["unit"] for item in timers if not item["found"]]
    for key, row in [*((f"schedule:{row['name']}", row) for row in schedules),
                     *((f"timer:{row['unit']}", row) for row in timers)]:
        if key in waiting:
            row["until"] = waiting[key]["until"]
    return {"schedules": schedules, "timers": timers, "timed": True,
            "problem": ("Could not read: " + ", ".join(problems[:5]) + ".") if problems else ""}


def apply(env: capnet.Env, kind: Any, name: Any, op: Any) -> dict:
    """Do one allowed thing to one allowed schedule or timer on this node."""
    if kind not in KINDS or op not in KINDS[kind] or not isinstance(name, str):
        raise CronError("That is not a schedule action this node knows.")
    allow = _allow(env)
    target = allow["schedules"].get(name) if kind == "schedule" else name if name in allow["timers"] else None
    if target is None:
        raise CronError(f"This node does not list that {kind}.")
    with _locked(env):
        waiting, key = _waiting(env), f"{kind}:{name}"
        before = waiting.pop(key, None)
        if op not in TIMED:
            outcome = _change(env, kind, name, target, op)
            if before:
                _save_waiting(env, waiting)
            return outcome
        if kind == "schedule":
            _cron_path(env, target)
        elif not _timer_facts(env, name)["enabled"]:
            raise CronError(f"Timer {name} is disabled, so it cannot be paused for a set time.")
        # The end is stored before the pause starts, so a pause never outlives its time.
        timed = waiting | {key: {"until": int(env.clock()) + TIMED[op] * 60, "target": target}}
        previous = waiting | ({key: before} if before else {})
        if not _save_waiting(env, timed):
            _save_waiting(env, previous)
            raise CronError("The automatic resume could not be started, so nothing was paused.")
        try:
            outcome = _change(env, kind, name, target, "pause")
        except (CronError, OSError, UnicodeError):
            _save_waiting(env, previous)
            raise
        return outcome | {"message": outcome["message"][:-1] + f" for {_length(TIMED[op])}."}


def _length(minutes: int) -> str:
    return f"{minutes} minutes" if minutes < 60 else "1 hour" if minutes == 60 else f"{minutes // 60} hours"


def _change(env: capnet.Env, kind: str, name: str, target: str, op: str) -> dict:
    if kind == "schedule":
        state = _set_cron(env, target, op)
        return {"ok": True, "message": f"Schedule {name} is now {state}."}
    commands = {"enable": ("enable", "--now"), "disable": ("disable", "--now"),
                "pause": ("stop",), "resume": ("start",)}[op]
    result = env.run("systemctl", *commands, "--", name)
    if result.returncode != 0:
        raise CronError(f"systemd could not {op} {name}.")
    verb = {"enable": "enabled", "disable": "disabled", "pause": "paused", "resume": "resumed"}[op]
    return {"ok": True, "message": f"Timer {name} {verb}."}


def clean_facts(value: Any) -> dict | None:
    """What a member reported, cut down to the fields and sizes the master shows."""
    if not isinstance(value, dict):
        return None
    schedules, timers = [], []
    for row in value.get("schedules") if isinstance(value.get("schedules"), list) else []:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and NAME.fullmatch(row["name"]) \
                and row.get("state") in {"active", "paused", "mixed", "empty", "missing"}:
            jobs = row.get("jobs")
            schedules.append({"name": row["name"], "state": row["state"],
                              "jobs": jobs if type(jobs) is int and 0 <= jobs < 1000 else 0} | _until(row))
    for row in value.get("timers") if isinstance(value.get("timers"), list) else []:
        if isinstance(row, dict) and isinstance(row.get("unit"), str) and UNIT.fullmatch(row["unit"]) \
                and not PROTECTED.fullmatch(row["unit"]):
            timers.append({"unit": row["unit"], "enabled": row.get("enabled") is True,
                           "active": row.get("active") is True, "found": row.get("found") is True,
                           "next": STAMP.sub("", str(row.get("next", "")))[:40],
                           "last": STAMP.sub("", str(row.get("last", "")))[:40]} | _until(row))
    problem = re.sub(r"[^A-Za-z0-9 ,.:@_-]", "", str(value.get("problem", "")))[:120]
    return {"schedules": schedules[:MOST], "timers": timers[:MOST], "timed": value.get("timed") is True,
            "problem": problem}


def _until(row: dict) -> dict:
    until = row.get("until")
    return {"until": until} if type(until) is int and 0 < until < 1 << 40 else {}


# The agent runs sandboxed, so a change is done by a root unit it starts: the
# agent leaves one request file, starts the unit, and reads the result file.


def delegate(env: capnet.Env, kind: Any, name: Any, op: Any, start: Callable[[], None]) -> dict:
    if kind not in KINDS or op not in KINDS[kind] or not isinstance(name, str) \
            or not (NAME.fullmatch(name) or UNIT.fullmatch(name)):
        return {"ok": False, "exitCode": 2, "message": "command validation failed"}
    token = secrets.token_hex(8)
    request, result = env.path(REQUEST), env.path(RESULT)
    result.unlink(missing_ok=True)
    capacity._atomic_json(request, {"id": token, "kind": kind, "name": name, "op": op}, 0o600)
    try:
        start()
    except OSError:
        pass
    outcome = capacity._read_json(result)
    request.unlink(missing_ok=True)
    result.unlink(missing_ok=True)
    if not isinstance(outcome, dict) or outcome.get("id") != token:
        return {"ok": False, "exitCode": 75, "message": "the schedule change did not report back; its state is uncertain"}
    return {"ok": outcome.get("ok") is True, "exitCode": 0 if outcome.get("ok") is True else 1,
            "message": str(outcome.get("message", ""))[:200]}


def run_pending(env: capnet.Env) -> int:
    """The root unit: do the one request the agent left, write its result."""
    request = capacity._read_json(env.path(REQUEST))
    if not isinstance(request, dict) or not re.fullmatch(r"[a-f0-9]{16}", str(request.get("id", ""))):
        return 1
    try:
        outcome = apply(env, request.get("kind"), request.get("name"), request.get("op"))
    except CronError as error:
        outcome = {"ok": False, "message": str(error)[:200]}
    except (OSError, UnicodeError):
        outcome = {"ok": False, "message": "The change could not be made."}
    capacity._atomic_json(env.path(RESULT), {"id": request["id"], **outcome}, 0o600)
    return 0 if outcome["ok"] else 1


# --------------------------------------------------- the operator's node list


def allow_schedule(env: capnet.Env, name: Any, file: Any) -> dict:
    if not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(file, str) or not CRON_FILE.fullmatch(file):
        raise CronError("A schedule name is lowercase letters, numbers and dashes; the file is one name in /etc/cron.d.")
    _cron_path(env, file)
    allow = _allow(env)
    if len(allow["schedules"]) >= MOST and name not in allow["schedules"]:
        raise CronError("That is the most schedules one node can list.")
    allow["schedules"][name] = file
    _save_allow(env, allow)
    return status(env)


def allow_timer(env: capnet.Env, unit: Any) -> dict:
    if not isinstance(unit, str) or not UNIT.fullmatch(unit):
        raise CronError("Enter a timer name such as example.timer.")
    if PROTECTED.fullmatch(unit):
        raise CronError("That timer keeps this node connected to the master and cannot be listed.")
    allow = _allow(env)
    if unit not in allow["timers"]:
        if len(allow["timers"]) >= MOST:
            raise CronError("That is the most timers one node can list.")
        allow["timers"].append(unit)
    _save_allow(env, allow)
    return status(env)


def forget(env: capnet.Env, name: Any) -> dict:
    allow = _allow(env)
    allow["schedules"].pop(name, None)
    allow["timers"] = [unit for unit in allow["timers"] if unit != name]
    _save_allow(env, allow)
    return status(env)


def suggest(env: capnet.Env) -> dict:
    allow = _allow(env)
    listed = set(allow["schedules"].values())
    folder = env.path(CRON_DIR)
    files = sorted(item.name for item in folder.iterdir()
                   if item.is_file() and not item.is_symlink() and CRON_FILE.fullmatch(item.name)
                   and item.name not in listed) if folder.is_dir() else []
    result = env.run("systemctl", "list-unit-files", "--type=timer", "--no-legend", "--no-pager")
    timers = sorted({row.split()[0] for row in (result.stdout or "").splitlines()
                     if row.split() and UNIT.fullmatch(row.split()[0]) and not PROTECTED.fullmatch(row.split()[0])
                     and row.split()[0] not in allow["timers"]})
    return {"files": files[:100], "timers": timers[:100]}


# ------------------------------------------------------------------ the master


def enabled(env: capnet.Env) -> bool:
    value = capacity._read_json(env.path(SETTINGS))
    return isinstance(value, dict) and value.get("on") is True


def save(env: capnet.Env, *, on: Any, actor: str = "") -> dict:
    """Turn schedule control on or off for the whole network (master and members)."""
    if type(on) is not bool:
        raise CronError("Schedule control must be on or off.")
    net = capnet.network(env)
    capacity._atomic_json(env.path(SETTINGS), {"on": on, "changedBy": str(actor)[:80],
                                               "changedAt": int(env.clock())}, 0o600)
    for hub in net.members():
        record = asrplus_policy_store.read(hub.id, env.policy)
        if (record.get("settings") or {}).get("scheduleControl", 0) == (1 if on else 0):
            continue  # an untouched node stays untouched
        integrity = load_central_hub(env.integrity, hub.id)
        asrplus_policy_store.change(hub.id, hub.node, integrity["key"], integrity["keyId"],
                                    {"scheduleControl": 1 if on else 0}, root=env.policy)
    return overview(env)


def overview(env: capnet.Env) -> dict:
    net = capnet.network(env)
    on = enabled(env)
    nodes = []
    for hub in [net.controller] + net.members():
        view = {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
                "allowed": hub.controller or hub.allows("schedule-set"), "online": True, "settings": "applied",
                "scheduleControl": None}
        if hub.controller:
            if on:
                view["scheduleControl"] = status(env)
        else:
            report = capacity._read_json(env.remote_status / f"{hub.id}.json")
            report = report if isinstance(report, dict) else {}
            view["online"] = 0 <= int(env.clock()) - int(report.get("generated_epoch") or 0) <= capnet.STATUS_FRESH
            record = asrplus_policy_store.read(hub.id, env.policy)
            view["settings"] = asrplus_policy_store.badge(record)["state"] if record else "default"
            if on:
                view["scheduleControl"] = clean_facts(report.get("scheduleControl"))
        nodes.append(view)
    return {"ok": True, "on": on, "nodes": nodes}


def act(env: capnet.Env, node: Any, kind: Any, name: Any, op: Any, actor: str = "") -> dict:
    """Pause, resume, enable or disable one listed schedule or timer on one node."""
    if not enabled(env):
        raise CronError("Schedule control is off. Turn it on first.")
    if kind not in KINDS or op not in KINDS[kind] or not isinstance(name, str) \
            or not (NAME.fullmatch(name) if kind == "schedule" else UNIT.fullmatch(name)):
        raise CronError("That is not a schedule action.")
    net = capnet.network(env)
    hub = net.resolve(str(node)) or net.by_node(str(node))
    if hub is None:
        raise CronError("That node is not in this network.")
    actor = re.sub(r"[^A-Za-z0-9_.@-]", "", actor)[:80] or "asrplus"
    if hub.controller:
        try:
            outcome = apply(env, kind, name, op)
        except (OSError, UnicodeError) as error:
            raise CronError("The change could not be made on this node.") from error
        return overview(env) | {"message": outcome["message"]}
    if not hub.allows("schedule-set"):
        raise CronError(f"{hub.label} does not accept schedule changes.")
    report = capacity._read_json(env.remote_status / f"{hub.id}.json")
    reported = clean_facts(report.get("scheduleControl") if isinstance(report, dict) else None)
    names = {row["name"] for row in (reported or {}).get("schedules", [])} \
        | {row["unit"] for row in (reported or {}).get("timers", [])}
    if name not in names:
        raise CronError(f"{hub.label} has not listed that {kind}.")
    if op in TIMED and not reported["timed"]:
        raise CronError(f"{hub.label} needs a newer ASRPlus to pause for a set time.")
    capnet._queue_command(env, hub, {"action": "schedule-set", "kind": kind, "name": name, "op": op, "actor": actor})
    return overview(env) | {"message": f"Sent to {hub.label}. It changes when the master next reaches it, "
                                       "and this page shows the result after its next report."}


__all__ = ["CronError", "act", "allow_schedule", "allow_timer", "apply", "clean_facts", "delegate", "enabled",
           "forget", "overview", "resume_due", "run_pending", "save", "status", "suggest"]
