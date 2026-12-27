"""ASRPlus Update Manager: update ASR, and with it ASRPlus, on every node in turn.

Runs only on the master and is off until the operator turns it on. The
operator chooses which nodes take part and in what order (the master first by
default, then the members). A rollout updates one node at a time:

1. The master looks up the newest signed ASR release once (no package
   download) and pins its exact version and checksum for the whole rollout.
2. A member gets a signed `asr-update-start` command through the normal pull
   channel; its agent hands the pinned release to ASR's own updater, which
   checks the release signature again, backs up, installs and restores the
   previous version on failure. ASR's installer then updates ASRPlus (the
   self-update), so ASRPlus moves with ASR on every node.
3. The master follows the job with `asr-update-observe`, then waits until the
   node reports the new ASR version in fresh status for a settling period and
   its ASRPlus self-update did not fail. Only then does the next node start.
   The master updates itself directly, the same way.

Anything unexpected holds the rollout on that node with a plain reason; the
operator can retry, skip or cancel. Pausing stops new nodes from starting
(an install already running always finishes, since it cannot be cut off
safely). Traffic does not hold an update: only the node's web page restarts.
An optional window limits when a new node may start.

A node takes part only if its own signed settings say so (`fleetUpdates`),
which the operator's include list sets. The Update Manager refuses to turn on
where another update system already runs, so the two never compete.
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import inspect
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import asrplus_network
import asrplus_policy
import asrplus_policy_store
import asrplus_rollback
from asrplus_command_integrity import IntegrityError, load_central_hub, sign_command
from asrplus_update_executor import FOREIGN_UPDATERS, foreign_updater

SCHEMA = 1
VERSION = re.compile(r"^[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}(?:-(?:alpha|beta|rc)\.[0-9]{1,8}(?:\.[0-9]{1,8}){0,7})?$")
SHA = re.compile(r"^[a-f0-9]{64}$")
JOB = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
CLOCK = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
ZONE = re.compile(r"^[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){0,2}$")

OFFER_MAX_AGE = 600          # one release lookup serves every node for 10 minutes
COMMAND_TTL = 300            # the longest a signed command may live
DELIVERY_TIMEOUT = 600       # a member the master cannot reach holds the rollout
OBSERVE_INTERVAL = 10
INSTALL_TIMEOUT = 2700
BUSY_RETRY = 60
BUSY_ATTEMPTS = 10
UNREADABLE_LIMIT = 6         # progress checks in a row without a readable answer
VERIFY_TIMEOUT = 900         # after the settling period
STATUS_FRESH = 60
GRACE_DEFAULT, GRACE_MIN, GRACE_MAX = 300, 60, 1800
# "final" rolls out only releases without an alpha, beta or rc suffix; "preview"
# also takes those. The operator opts in to previews; nothing picks them silently.
CHANNELS = ("final", "preview")
CHANNEL_DEFAULT = "final"
JOURNAL_LIMIT = 1024 * 1024
HISTORY_LIMIT = 20
ACTIVE = ("running", "paused", "held")
DONE_STATES = {"done", "skipped", "current", "excluded"}
MARKER_TEXT = "pinned-offer-v1\n"
TIMER = "asrplus-update-manager.timer"

STATE_TEXT = {
    "pending": "Waiting its turn", "dispatched": "Sent to the node", "installing": "Installing",
    "verifying": "Checking the node after its update", "done": "Updated",
    "skipped": "Skipped", "current": "Already up to date", "excluded": "Not taking part",
    "failed": "Update failed",
}

# The steps one node goes through. The middle ones are ASR's own browser updater
# steps (src/lib/updateProgress.ts; a test keeps the two identical).
INSTALL_STEPS = (
    ("Get ready", ("queued", "preflight")),
    ("Download", ("downloading",)),
    ("Check the download", ("verifying",)),
    ("Prepare the install", ("staging", "building")),
    ("Back up", ("backup", "authority-stopping")),
    ("Install", ("installing", "authority-restoring")),
    ("Test", ("health",)),
)
STEPS = ("Send the update", *(label for label, _ in INSTALL_STEPS), "Check the node and its ASRPlus")
INSTALL_STEP = {state: number for number, (_, states) in enumerate(INSTALL_STEPS, 1) for state in states}
RESTORING_TEXT = "Putting the previous version back"
RESTORING_FIXED_IN = "1.0.0-rc.1.1"
# A rollback is one operator-chosen node going back to its previous version.
ROLLBACK_STEPS = ("Send the rollback", RESTORING_TEXT, "Check the node")
ROLLBACK_TEXT = {
    "installing": RESTORING_TEXT, "verifying": "Checking the node after its rollback",
    "done": "Rolled back", "current": "Already on that version", "failed": "Rollback failed",
}


class UpdateManagerError(ValueError):
    """A request the Update Manager refuses, with a plain-language reason."""


class Env:
    """Every path and outside effect, so tests can run without a real node."""

    def __init__(self, root: Path | None = None, *, clock: Callable[[], float] = time.time,
                 system: bool = True):
        base = Path(root or os.environ.get("ASRPLUS_ROOT", "/"))
        self.root = base
        self.clock = clock
        self.system = system and base == Path("/")
        self.plan = base / "etc/asrplus/update-manager.json"
        self.marker = base / "etc/asrplus/update-execution-enabled"
        self.integrity = base / "etc/asrplus/command-integrity.json"
        self.network = base / "etc/allscan-reimagined/asrplus-network.json"
        self.state_dir = base / "var/lib/asrplus/update-manager"
        self.queue = base / "var/lib/asrplus/queue"
        self.results = base / "var/lib/asrplus/results"
        self.status = base / "var/lib/asrplus/remote-status"
        self.policy = base / "var/lib/asrplus/policy"
        self.self_update = base / "var/lib/asrplus/self-update.json"
        self.asr_api = base / "opt/allscan-reimagined/current/server/asr-api.php"
        self.updater = base / "usr/local/sbin/allscan-reimagined-updater"
        self.asrplus_version_file = base / "usr/local/lib/asrplus/VERSION"
        self.adopted = base / "etc/asrplus/adopted.json"
        self.foreign = tuple(str(base / item.lstrip("/")) for item in FOREIGN_UPDATERS)
        self.release_lookup: Callable[[], dict] | None = None   # tests replace it
        self.local_updater: Callable[[list[str], str], dict] | None = None
        self.local_rollback: Any = None                          # and this: queue() and observe()
        self.systemctl: Callable[..., None] | None = None

    @property
    def state(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def journal(self) -> Path:
        return self.state_dir / "journal.jsonl"

    @property
    def offer_cache(self) -> Path:
        return self.state_dir / "offer.json"

    def now(self) -> int:
        return int(self.clock())


# ---------------------------------------------------------------- files


def _atomic(path: Path, payload: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, indent=1)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class _Lock:
    def __init__(self, env: Env):
        env.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.handle = (env.state_dir / "lock").open("a+")

    def __enter__(self):
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_):
        self.handle.close()


def journal(env: Env, event: str, node: str = "", detail: str = "", actor: str = "") -> None:
    env.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = env.journal
    try:
        if path.stat().st_size > JOURNAL_LIMIT:
            lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
    row = {"epoch": env.now(), "event": event}
    if node:
        row["node"] = node
    if detail:
        row["detail"] = str(detail)[:300]
    if actor:
        row["actor"] = re.sub(r"[^A-Za-z0-9_.@-]", "", actor)[:80]
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
    os.chmod(path, 0o600)


def recent_journal(env: Env, limit: int = 30) -> list[dict]:
    try:
        lines = env.journal.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows[::-1]


# ---------------------------------------------------------------- versions


def version_key(value: str) -> tuple:
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("invalid version")
    core, _, suffix = value.partition("-")
    major, minor, patch = map(int, core.split("."))
    if not suffix:
        return (major, minor, patch, 1, 0, ())
    channel, sequence = suffix.split(".", 1)
    return (major, minor, patch, 0, {"alpha": 1, "beta": 2, "rc": 3}[channel],
            tuple(map(int, sequence.split("."))))


def older(installed: str, target: str) -> bool | None:
    """True if installed is older than target; None if either is unknown."""
    try:
        return version_key(installed) < version_key(target)
    except ValueError:
        return None


def _trusted_file(path: Path, env: Env) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    owner_ok = info.st_uid == 0 or not env.system
    return stat.S_ISREG(info.st_mode) and owner_ok and not info.st_mode & 0o022


def local_asr_version(env: Env) -> str:
    if not _trusted_file(env.asr_api, env):
        return ""
    try:
        with env.asr_api.open("r", encoding="utf-8") as handle:
            head = handle.read(4096)
    except (OSError, UnicodeError):
        return ""
    match = re.search(r"^const ASR_VERSION = '([^']+)';", head, re.M)
    return match[1] if match and VERSION.fullmatch(match[1]) else ""


def local_asrplus_version(env: Env) -> str:
    try:
        return asrplus_network.clean_version(env.asrplus_version_file.read_text(encoding="utf-8").strip())
    except OSError:
        return ""


def local_self_update(env: Env) -> dict:
    return clean_self_update(_read(env.self_update))


def clean_self_update(value: Any) -> dict:
    """The bounded ASRPlus self-update result a node reports."""
    if not isinstance(value, dict) or value.get("result") not in {"updated", "current", "restored", "failed"}:
        return {}
    row = {"result": value["result"]}
    for key in ("from", "to"):
        if asrplus_network.clean_version(value.get(key)):
            row[key] = value[key]
    if isinstance(value.get("at"), str) and re.fullmatch(r"[0-9T:+.Z-]{10,32}", value["at"]):
        row["at"] = value["at"]
    return row


def _epoch(text: str) -> int:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0
    return int(moment.timestamp()) if moment.tzinfo else 0


# ---------------------------------------------------------------- plan


def default_plan() -> dict:
    return {"schema": SCHEMA, "enabled": False, "order": [], "window": None,
            "graceSeconds": GRACE_DEFAULT, "channel": CHANNEL_DEFAULT}


def network(env: Env) -> asrplus_network.Network:
    return asrplus_network.load(env.network)


def validate_window(window: Any) -> dict | None:
    if window is None:
        return None
    if (not isinstance(window, dict) or set(window) != {"start", "end", "timezone"}
            or not all(isinstance(window[key], str) for key in window)
            or not CLOCK.fullmatch(window["start"]) or not CLOCK.fullmatch(window["end"])
            or window["start"] == window["end"] or not ZONE.fullmatch(window["timezone"])):
        raise UpdateManagerError("The update window needs a start and end time (HH:MM) and a time zone.")
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(window["timezone"])
    except Exception as error:  # unknown zone name
        raise UpdateManagerError(f"Unknown time zone: {window['timezone'][:40]}") from error
    return dict(window)


def load_plan(env: Env, net: asrplus_network.Network | None = None) -> dict:
    raw = _read(env.plan)
    plan = default_plan()
    if isinstance(raw, dict) and raw.get("schema") == SCHEMA:
        plan["enabled"] = raw.get("enabled") is True
        if isinstance(raw.get("order"), list):
            plan["order"] = [str(item) for item in raw["order"] if isinstance(item, str)]
        try:
            plan["window"] = validate_window(raw.get("window"))
        except UpdateManagerError:
            plan["window"] = None
        grace = raw.get("graceSeconds")
        if type(grace) is int and GRACE_MIN <= grace <= GRACE_MAX:
            plan["graceSeconds"] = grace
        if raw.get("channel") in CHANNELS:
            plan["channel"] = raw["channel"]
    if net is not None:
        known = {hub.id for hub in net.hubs}
        seen: list[str] = []
        for item in plan["order"]:
            if item in known and item not in seen:
                seen.append(item)
        plan["order"] = seen
    return plan


def save_plan(env: Env, plan: dict) -> None:
    _atomic(env.plan, plan, 0o600)


def default_order(net: asrplus_network.Network) -> list[str]:
    return [net.controller.id] + [hub.id for hub in net.members()]


def in_window(window: dict | None, now: int) -> bool:
    if not window:
        return True
    from zoneinfo import ZoneInfo
    local = datetime.fromtimestamp(now, ZoneInfo(window["timezone"]))
    minute = local.hour * 60 + local.minute
    start = int(window["start"][:2]) * 60 + int(window["start"][3:])
    end = int(window["end"][:2]) * 60 + int(window["end"][3:])
    return start <= minute < end if start < end else minute >= start or minute < end


# ---------------------------------------------------------------- the release


def _load_updater_module(env: Env):
    """ASR's own installed updater, so the lookup and its signature checks are ASR's."""
    if not _trusted_file(env.updater, env):
        raise UpdateManagerError("ASR's updater is not installed on the master.")
    loader = importlib.machinery.SourceFileLoader("asr_updater_for_asrplus", str(env.updater))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


NO_FINAL_RELEASE = ("No final release is available yet, so there is nothing to roll out. To roll out a beta "
                    "or release candidate, choose \"Include beta and release candidates\" under When, "
                    "press Save, then check for updates again.")


def lookup_release(env: Env, channel: str = CHANNEL_DEFAULT) -> dict:
    """The newest signed release: version and checksum only, no package download."""
    if env.release_lookup is not None:
        return env.release_lookup()
    module = _load_updater_module(env)
    try:
        # A floor of 0.0.0 always returns the newest release, so members behind
        # an already-updated master still get the same pinned offer.
        # Older installed updaters (ASR 8.9.7) have no final_only argument and
        # return the newest release including previews; check() already holds
        # back a preview offer on the final channel.
        try:
            takes_final_only = "final_only" in inspect.signature(module.release_for_update).parameters
        except (TypeError, ValueError):
            takes_final_only = True
        if takes_final_only:
            release = module.release_for_update("0.0.0", final_only=channel != "preview")
        else:
            release = module.release_for_update("0.0.0")
    except module.UpdateError as error:
        if channel != "preview" and str(error) == "No published release":
            raise UpdateManagerError(NO_FINAL_RELEASE) from error
        raise UpdateManagerError(f"Release check failed: {error}") from error
    return {"version": release["version"], "sha256": release["sha256"]}


def check(env: Env, *, force: bool = False) -> dict:
    """The cached offer, or a fresh lookup when forced or stale."""
    now = env.now()
    channel = load_plan(env)["channel"]
    cached = _read(env.offer_cache)
    if (not force and isinstance(cached, dict) and cached.get("ok") is True
            and cached.get("channel") == channel
            and 0 <= now - int(cached.get("checkedEpoch") or 0) <= OFFER_MAX_AGE):
        return cached
    started = time.monotonic()
    try:
        offer = lookup_release(env, channel)
        if not VERSION.fullmatch(str(offer.get("version"))) or not SHA.fullmatch(str(offer.get("sha256"))):
            raise UpdateManagerError("The release check returned an invalid release.")
        if channel != "preview" and "-" in offer["version"]:
            raise UpdateManagerError(NO_FINAL_RELEASE)
        result = {"ok": True, "version": offer["version"], "sha256": offer["sha256"], "channel": channel,
                  "checkedEpoch": now, "checkSeconds": round(time.monotonic() - started, 2)}
    except (UpdateManagerError, OSError, KeyError, TypeError) as error:
        result = {"ok": False, "error": str(error)[:200], "checkedEpoch": now,
                  "checkSeconds": round(time.monotonic() - started, 2)}
    _atomic(env.offer_cache, result, 0o600)
    return result


# ---------------------------------------------------------------- nodes


def member_status(env: Env, hub: str) -> dict:
    value = _read(env.status / f"{hub}.json")
    return value if isinstance(value, dict) else {}


def accepts_fleet_updates(env: Env, hub: asrplus_network.Hub) -> tuple[bool, str]:
    """Whether a member's signed settings allow fleet updates and it has applied them."""
    record = asrplus_policy_store.read(hub.id, env.policy)
    if asrplus_policy.effective(record.get("settings")).get("fleetUpdates") != 1:
        return False, "Not included (its settings do not accept fleet updates)"
    badge = asrplus_policy_store.badge(record)
    if badge["state"] != "applied":
        return False, "Its new settings have not reached it yet"
    return True, ""


def node_view(env: Env, hub: asrplus_network.Hub, now: int) -> dict:
    if hub.controller:
        asr, plus, managed = local_asr_version(env), local_asrplus_version(env), _managed_here(env)
        online, self_update = True, local_self_update(env)
        back: Any = asrplus_rollback.offered(asr, root=env.root).get("version", "")
    else:
        status = member_status(env, hub.id)
        asr = status.get("asr_version") if isinstance(status.get("asr_version"), str) else ""
        plus = asrplus_network.clean_version(status.get("asrplus_version"))
        managed = status.get("asrplus_managed") if status.get("asrplus_managed") in {"package", "adopted"} else "unknown"
        generated = int(status.get("generated_epoch") or 0)
        online = 0 <= now - generated <= STATUS_FRESH
        self_update = clean_self_update(status.get("asrplus_self_update"))
        back = status.get("asr_rollback")
    # None: this node's ASRPlus is too old to say. "": there is no earlier version.
    if back is not None and not (back == "" or isinstance(back, str) and VERSION.fullmatch(back)):
        back = None
    return {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
            "asrVersion": asr if VERSION.fullmatch(asr or "") else "", "asrplusVersion": plus,
            "asrplusManaged": managed, "online": online, "selfUpdate": self_update,
            "rollbackVersion": back}


LIGHT_TEXT = {
    "current": "Up to date", "available": "Update available", "updating": "Updating",
    "failed": "Update failed", "unknown": "Not known yet",
}
UPDATING_STATES = {"dispatched", "installing", "verifying"}


def update_now_reason(view: dict, target: str) -> str:
    """Why this node cannot be updated by itself right now, or ''."""
    if not view["online"]:
        return "This node is not reporting."
    if not target:
        return "Check for updates first."
    if not view["asrVersion"]:
        return "This node has not reported its ASR version yet."
    if older(view["asrVersion"], target) is not True:
        return "Already up to date."
    return ""


def rollback_reason(view: dict) -> str:
    """Why this node cannot go back to its previous ASR version, or ''."""
    if not view["online"]:
        return "This node is not reporting."
    if view["rollbackVersion"] is None:
        return "Update this node's ASRPlus first."
    if not view["rollbackVersion"] or not view["asrVersion"]:
        return "There is no earlier version to go back to."
    return ""


def _busy_reason(run: dict) -> str:
    """Why nothing new can start yet, or empty."""
    if run.get("status") not in ACTIVE:
        return ""
    if run["status"] == "running":
        return "A rollback is already running." if _is_rollback(run) else "An update is already running."
    if run["status"] == "held":
        return f"The last {_noun(run)} is on hold. Try that node again or cancel it first."
    return f"The last {_noun(run)} is paused. Resume or cancel it first."


def _shared_reason(env: Env, plan: dict, state: dict, hub: asrplus_network.Hub) -> str:
    """What stops both single-node actions."""
    if not plan["enabled"]:
        return "Turn the Update Manager on first."
    busy = _busy_reason(state.get("run") or {})
    if busy:
        return busy
    if hub.id not in plan["order"]:
        return "Tick this node and save the order first."
    if not hub.controller:
        accepted, why = accepts_fleet_updates(env, hub)
        if not accepted:
            return f"{why}."
    return ""


def update_light(view: dict, item: dict | None, target: str) -> dict:
    """One status light per node, from data the manager already holds (no remote calls).

    A failed rollout step beats updating beats a failed ASRPlus self-update
    beats available beats current. A node that is not reporting, or whose
    version or the newest release is unknown, is grey.
    """
    state = item.get("state") if item else ""
    if state == "failed":
        light = "failed"
    elif state in UPDATING_STATES:
        light = "updating"
    elif view["selfUpdate"].get("result") in {"failed", "restored"}:
        light = "failed"
    elif not view["online"] or not view["asrVersion"] or not target:
        light = "unknown"
    elif older(view["asrVersion"], target) is True:
        light = "available"
    else:
        light = "current"
    return {"state": light, "text": LIGHT_TEXT[light]}


def _already_current(view: dict) -> str:
    """Why a node needs no ASR update, without hiding an ASRPlus update that failed there."""
    text = f"Already on {view['asrVersion']}"
    if view["selfUpdate"].get("result") in {"failed", "restored"}:
        text += "; its last ASRPlus update failed"
    return text


def _note_step(item: dict, step: int, now: int) -> None:
    """Remember the furthest step this try reached, and when. It never moves back."""
    if step > int(item.get("step") or 0) or "stepEpoch" not in item:
        item.update(step=max(step, int(item.get("step") or 0)), stepEpoch=now)


def _says_restoring_truly(run: dict, item: dict) -> bool:
    """ASR's updater before 1.0.0-rc.1.1 also said "restoring" in the middle of a normal
    install (#817). The node's old updater runs the update, so its word is not used."""
    return _is_rollback(run) or older(item.get("fromVersion"), RESTORING_FIXED_IN) is False


def node_progress(item: dict, run: dict) -> dict:
    """One node's place in the rollout: whole steps finished, never a guess between them.

    `percent` is steps finished out of STEPS. A failed node keeps the step it
    stopped at. stepEpoch is when the step began and checkedEpoch when the node
    last answered, so a page can show that a slow node is still working.
    """
    names = _run_steps(run)
    state, steps = item["state"], len(names)
    if state in {"done", "current"}:
        number, percent, label = steps, 100, _state_text(run, state)
    elif state in {"pending", "skipped", "excluded"}:
        number, percent, label = 0, 0, _state_text(run, state)
    else:
        # A rollout begun by an older version has no recorded step.
        known = {"dispatched": 0, "installing": 1, "verifying": steps - 1}.get(state, 0)
        index = min(max(known, int(item.get("step") or 0)), steps - 1)
        number, percent, label = index + 1, index * 100 // steps, names[index]
        if item.get("restoring") and state == "installing" and _says_restoring_truly(run, item):
            label = RESTORING_TEXT
    row = {"step": number, "steps": steps, "percent": percent, "label": label, "stopped": state == "failed"}
    if state in UPDATING_STATES | {"failed"}:
        row.update({key: item[key] for key in ("stepEpoch", "checkedEpoch") if item.get(key)})
    return row


def run_progress(run: dict) -> dict:
    """The whole rollout: the average of its nodes. 100 only when every node is settled.

    A node the operator skipped is settled; one that a cancel left out is not.
    Nodes that do not take part are not counted.
    """
    rows = [item for item in run["nodes"] if item["state"] != "excluded"]
    cancelled = run.get("status") == "cancelled"
    total = sum(100 if item["state"] == "skipped" and not cancelled else node_progress(item, run)["percent"]
                for item in rows)
    current = _current(run) if run.get("status") in ACTIVE else None
    return {"percent": total // len(rows) if rows else 100 if run.get("status") == "complete" else 0,
            "nodes": len(rows),
            "finished": sum(item["state"] in {"done", "current"} for item in rows),
            "skipped": sum(item["state"] == "skipped" for item in rows),
            "failed": sum(item["state"] == "failed" for item in rows),
            "currentNode": current["id"] if current else ""}


def _managed_here(env: Env) -> str:
    return "adopted" if env.adopted.exists() else "package"


# ---------------------------------------------------------------- state


def load_state(env: Env) -> dict:
    value = _read(env.state)
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        return {"schema": SCHEMA, "run": None, "history": []}
    value.setdefault("history", [])
    return value


def save_state(env: Env, state: dict) -> None:
    _atomic(env.state, state, 0o600)


def _finish(env: Env, state: dict, status: str, reason: str) -> None:
    run = state["run"]
    run.update(status=status, reason=reason, finishedEpoch=env.now())
    summary = {key: run.get(key) for key in ("batchId", "kind", "target", "startedEpoch", "finishedEpoch",
                                             "status", "reason", "actor")}
    summary["nodes"] = [{key: item.get(key) for key in ("id", "label", "state", "message")}
                        for item in run["nodes"]]
    state["history"] = ([summary] + state.get("history", []))[:HISTORY_LIMIT]
    journal(env, f"rollout-{status}", detail=reason)


def _hold(env: Env, run: dict, item: dict, reason: str) -> None:
    item["message"] = asrplus_rollback.short(reason, 200)
    run.update(status="held", reason=asrplus_rollback.short(f"{item['label']}: {reason}", 240))
    journal(env, "held", item["id"], reason)


# ---------------------------------------------------------------- dispatch


def _queue_member_command(env: Env, hub: asrplus_network.Hub, fields: dict) -> str:
    integrity = load_central_hub(env.integrity, hub.id)
    command = {"id": secrets.token_hex(16), "hub": hub.id, "localNode": hub.node,
               "requestedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")} | fields
    command = sign_command(command, integrity["key"], integrity["keyId"], ttl=COMMAND_TTL, now=env.now())
    folder = env.queue / hub.id
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = env.queue / f".{hub.id}.lock"
    with lock_path.open("a+") as lock:
        os.chmod(lock_path, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        _atomic(folder / f"{command['id']}.json", command, 0o600)
    return command["id"]


def _expired_unsent(env: Env, hub: str, command_id: str) -> bool:
    """The puller archived the command unsent (it expired) and no answer came."""
    folder = env.queue / hub
    return not any((folder / f"{command_id}{suffix}").exists() for suffix in (".json", ".inflight"))


def _member_result(env: Env, hub: str, command_id: str) -> dict | None:
    record = _read(env.results / hub / f"{command_id}.json")
    if not isinstance(record, dict):
        return None
    remote = record.get("remoteResult") if isinstance(record.get("remoteResult"), dict) else {}
    ack = remote.get("updateAcknowledgment")
    if isinstance(ack, dict):
        return ack
    return {"updateState": "failed", "message": str(remote.get("message") or "the node refused the command")[:200]}


def _run_local_updater(env: Env, arguments: list[str], stdin: str = "") -> dict:
    if env.local_updater is not None:
        return env.local_updater(arguments, stdin)
    try:
        result = subprocess.run([str(env.updater), *arguments], input=stdin, capture_output=True,
                                text=True, timeout=30, check=False)
        payload = json.loads(result.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"ok": False, "error": "ASR's updater did not answer"}
    return payload if isinstance(payload, dict) else {"ok": False, "error": "ASR's updater answer is invalid"}


def _local_start(env: Env, target: dict) -> dict:
    reply = _run_local_updater(env, ["--queue-update"], json.dumps(target))
    if reply.get("ok") is False:
        error = str(reply.get("error", "ASR's updater refused the update"))
        state = "current" if error == "ASR is up to date" else (
            "busy" if error == "Another maintenance operation is running" else "failed")
        return {"updateState": state, "jobId": "", "message": error}
    return {"updateState": reply.get("state", "failed"), "jobId": str(reply.get("jobId", "")),
            "message": str(reply.get("message") or "")}


def _local_observe(env: Env, job: str) -> dict:
    reply = _run_local_updater(env, ["--status-json", job])
    if "state" not in reply:
        return {"updateState": "failed", "jobId": job, "message": str(reply.get("error", "update job not found"))}
    return {"updateState": reply["state"], "jobId": str(reply.get("jobId", "")),
            "message": str(reply.get("failureReason") or reply.get("message") or ""),
            "restoration": reply.get("restoration")}


# ---------------------------------------------------------------- the rollout step


def tick(env: Env) -> dict:
    """Advance the rollout by at most one step. Safe to run every few seconds."""
    with _Lock(env):
        state = load_state(env)
        run = state.get("run")
        if not run or run.get("status") not in ACTIVE:
            return {"ok": True, "idle": True}
        plan = load_plan(env)
        if not plan["enabled"] and run["status"] == "running":
            run.update(status="paused", reason="The Update Manager was turned off.")
            journal(env, "paused", detail="turned off")
            save_state(env, state)
            return {"ok": True, "status": "paused"}
        try:
            net = network(env)
        except asrplus_network.NetworkError:
            return {"ok": False, "error": "network definition is unavailable"}
        changed = _step(env, net, plan, run)
        if all(item["state"] in DONE_STATES for item in run["nodes"]) and run["status"] == "running":
            updated = sum(1 for item in run["nodes"] if item["state"] == "done")
            verb = "rolled back" if _is_rollback(run) else "updated"
            _finish(env, state, "complete", f"{updated} node(s) {verb} to {run['target']['version']}.")
            changed = True
        if changed:
            save_state(env, state)
        return {"ok": True, "status": run["status"]}


def _is_rollback(run: dict) -> bool:
    return run.get("kind") == "rollback"      # a run begun by an older version has no kind


def _run_steps(run: dict) -> tuple[str, ...]:
    return ROLLBACK_STEPS if _is_rollback(run) else STEPS


def _state_text(run: dict, state: str) -> str:
    return (ROLLBACK_TEXT if _is_rollback(run) else {}).get(state) or STATE_TEXT.get(state, state)


def _current(run: dict) -> dict | None:
    return next((item for item in run["nodes"] if item["state"] not in DONE_STATES), None)


def _step(env: Env, net: asrplus_network.Network, plan: dict, run: dict) -> bool:
    item = _current(run)
    if item is None:
        return False
    now = env.now()
    hub = net.resolve(item["id"])
    if hub is None:
        item.update(state="skipped", message="No longer in the network")
        journal(env, "skipped", item["id"], "removed from the network")
        return True
    target, back = run["target"], _is_rollback(run)
    action = "asr-rollback" if back else "asr-update"
    fields = {"batchId": run["batchId"], "targetVersion": target["version"]} | (
        {"fromVersion": run["fromVersion"]} if back else {"targetSha256": target["sha256"]})

    if item["state"] == "pending":
        if run["status"] != "running":
            return False   # paused or held: nothing new starts
        if not run.get("now") and not in_window(plan["window"], now):
            if run.get("reason") != "Waiting for the update window.":
                run["reason"] = "Waiting for the update window."
                return True
            return False
        if now < int(item.get("retryEpoch") or 0):
            return False
        run["reason"] = ""
        view = node_view(env, hub, now)
        if view["asrVersion"] and (view["asrVersion"] == target["version"] if back
                                   else older(view["asrVersion"], target["version"]) is False):
            if item.get("attempted"):
                # This rollout asked for it: a retry still checks the node and its ASRPlus.
                item.update(state="verifying", since=now, message="")
                _note_step(item, len(_run_steps(run)) - 1, now)
                journal(env, "verifying", item["id"], view["asrVersion"])
                return True
            item.update(state="current", message=_already_current(view))
            journal(env, "current", item["id"], view["asrVersion"])
            return True
        if not hub.controller:
            accepted, why = accepts_fleet_updates(env, hub)
            if not accepted:
                item.update(state="excluded", message=why)
                journal(env, "excluded", item["id"], why)
                return True
        item.update(fromVersion=view["asrVersion"], asrplusFrom=view["asrplusVersion"], since=now,
                    attempts=int(item.get("attempts") or 0) + 1, jobId="", message="",
                    step=0, stepEpoch=now, checkedEpoch=0, restoring=False)
        if hub.controller:
            reply = (_local_rollback(env).queue(view["asrVersion"], run["fromVersion"], target["version"])
                     if back else _local_start(env, target))
            return _apply_start(env, run, item, reply, now)
        try:
            item["commandId"] = _queue_member_command(env, hub, {"action": f"{action}-start"} | fields)
        except (IntegrityError, OSError) as error:
            _hold(env, run, item, f"The update command could not be signed or queued ({error}).")
            return True
        item["state"] = "dispatched"
        journal(env, "dispatched", item["id"], target["version"])
        return True

    if item["state"] == "dispatched":
        reply = _member_result(env, hub.id, item["commandId"])
        if reply is None:
            if now - int(item["since"]) > DELIVERY_TIMEOUT:
                item.update(state="pending", attempted=True)
                _hold(env, run, item, f"The master could not reach this node to start its {_noun(run)}.")
                return True
            if _expired_unsent(env, hub.id, item["commandId"]):
                # Never delivered before it expired: send a fresh copy. One that
                # was delivered stays in flight and is answered from the node's ledger.
                try:
                    item["commandId"] = _queue_member_command(env, hub, {"action": f"{action}-start"} | fields)
                except (IntegrityError, OSError) as error:
                    _hold(env, run, item, f"The update command could not be signed or queued ({error}).")
                return True
            return False
        return _apply_start(env, run, item, reply, now)

    if item["state"] == "installing":
        if item.get("observeId"):
            reply = _member_result(env, hub.id, item["observeId"])
            if reply is None:
                if _expired_unsent(env, hub.id, item["observeId"]):
                    item["observeId"] = ""   # ask again; the job keeps running on the node
                    return True
                return False
            item["observeId"] = ""
            return _apply_progress(env, run, item, reply, now)
        if now - int(item.get("observeSent") or 0) < OBSERVE_INTERVAL:
            return False
        if now - int(item["since"]) > INSTALL_TIMEOUT:
            item["state"] = "failed"
            _hold(env, run, item, f"The {_noun(run)} did not finish in 45 minutes.")
            return True
        item["observeSent"] = now
        if hub.controller:
            return _apply_progress(env, run, item, _local_rollback(env).observe(item["jobId"]) if back
                                   else _local_observe(env, item["jobId"]), now)
        try:
            item["observeId"] = _queue_member_command(
                env, hub, {"action": f"{action}-observe", "jobId": item["jobId"]} | fields)
        except (IntegrityError, OSError) as error:
            _hold(env, run, item, f"The progress check could not be queued ({error}).")
        return True

    if item["state"] == "verifying":
        return _verify(env, hub, plan, run, item, now)
    return False


def _noun(run: dict) -> str:
    return "rollback" if _is_rollback(run) else "update"


def _local_rollback(env: Env) -> Any:
    """The master's own rollback: the same module a member runs."""
    if env.local_rollback is not None:
        return env.local_rollback

    class Local:
        @staticmethod
        def queue(installed: str, expected: str, target: str) -> dict:
            return asrplus_rollback.queue(installed, expected, target, root=env.root)

        @staticmethod
        def observe(job: str) -> dict:
            return asrplus_rollback.observe(job, root=env.root)
    return Local


def _apply_start(env: Env, run: dict, item: dict, reply: dict, now: int) -> bool:
    state = reply.get("updateState")
    message = str(reply.get("message") or "")
    if state == "current" and item.get("attempted"):
        # An earlier try in this rollout installed it, so check it like any other update.
        item.update(state="verifying", since=now, message="")
        _note_step(item, len(_run_steps(run)) - 1, now)
        journal(env, "verifying", item["id"], message)
    elif state == "current":
        item.update(state="current", message="Already up to date")
        journal(env, "current", item["id"], message)
    elif state == "busy":
        if int(item.get("attempts") or 0) >= BUSY_ATTEMPTS:
            item["state"] = "pending"
            _hold(env, run, item, "The node stayed busy with other maintenance.")
        else:
            item.update(state="pending", retryEpoch=now + BUSY_RETRY, message="Busy; trying again shortly")
            journal(env, "busy", item["id"], message)
    elif state in {"failed", None} or not JOB.fullmatch(str(reply.get("jobId", ""))):
        item.update(state="failed", attempted=True)   # it may have begun without saying so
        _hold(env, run, item, f"The {_noun(run)} could not start: {(message or 'no reason given').rstrip('.')}.")
    else:
        item.update(state="installing", jobId=reply["jobId"], since=now, observeSent=now, observeId="",
                    attempted=True, unreadable=0, checkedEpoch=now)
        _note_step(item, 1 if _is_rollback(run) else INSTALL_STEP.get(state, 1), now)
        journal(env, "installing", item["id"], reply["jobId"])
    return True


def _apply_progress(env: Env, run: dict, item: dict, reply: dict, now: int) -> bool:
    state = reply.get("updateState")
    if state == "failed" and reply.get("restoration") is None:
        # ASR's updater always says what it restored when an install fails. Without
        # that, only this progress check failed; the install may still be running.
        item["unreadable"] = int(item.get("unreadable") or 0) + 1
        if item["unreadable"] >= UNREADABLE_LIMIT:
            item["state"] = "failed"
            detail = str(reply.get("message") or "no reason given").rstrip(".")
            _hold(env, run, item, f"The {_noun(run)}'s progress could not be read ({detail}). Check the node, then try it again.")
        return True
    item.update(unreadable=0, checkedEpoch=now)
    _note_step(item, 1 if _is_rollback(run) else INSTALL_STEP.get(state, 0), now)
    item["restoring"] = state == "restoring"
    if state == "complete":
        item.update(state="verifying", since=now, message="")
        _note_step(item, len(_run_steps(run)) - 1, now)
        journal(env, "rolled-back" if _is_rollback(run) else "installed", item["id"], run["target"]["version"])
    elif state == "failed":
        item["state"] = "failed"
        restored = reply.get("restoration")
        detail = str(reply.get("message") or "no reason given")
        kept = "newer" if _is_rollback(run) else "previous"
        note = (f" The {kept} version was put back." if restored == "succeeded" else
                f" Putting the {kept} version back also failed; the node needs attention." if restored == "failed" else "")
        _hold(env, run, item, f"The {_noun(run)} failed: {detail.rstrip('.')}.{note}")
    else:
        item["message"] = "" if _is_rollback(run) else STATE_TEXT["installing"] + f" ({state})"
    return True


def _waiting(item: dict, text: str) -> bool:
    """Say what the check is waiting for. True when that is new, so it is saved once."""
    if item.get("message") == text:
        return False
    item["message"] = text
    return True


def _verify(env: Env, hub: asrplus_network.Hub, plan: dict, run: dict, item: dict, now: int) -> bool:
    view = node_view(env, hub, now)
    waited = now - int(item["since"])
    target = run["target"]["version"]
    ready = view["online"] and view["asrVersion"] == target
    settling = f"The node is on {target}. Watching it for a few minutes to make sure it stays healthy."
    if not ready:
        if waited > plan["graceSeconds"] + VERIFY_TIMEOUT:
            item["state"] = "failed"
            _hold(env, run, item, f"The node did not come back on {target}.")
            return True
        return _waiting(item, f"Waiting for the node to come back on {target}.")
    if _is_rollback(run):
        # ASRPlus never moves to an older version, so only ASR is checked here.
        if waited < plan["graceSeconds"]:
            return _waiting(item, settling)
        item.update(state="done", asrplusTo=view["asrplusVersion"], message=f"Rolled back to {target}.")
        journal(env, "done", item["id"], item["message"])
        return True
    plus = view["selfUpdate"]
    fresh = bool(plus) and _epoch(plus.get("at", "")) >= int(run["startedEpoch"])
    if fresh and plus["result"] in {"restored", "failed"}:   # final: settling cannot change it
        item["state"] = "failed"
        _hold(env, run, item, "ASR updated, but the ASRPlus update on this node failed"
              + (" and was put back." if plus["result"] == "restored" else "; check ASRPlus on it."))
        return True
    if waited < plan["graceSeconds"]:
        return _waiting(item, settling)
    if view["asrplusManaged"] == "package":
        # The package's own updater must report this rollout's result, and the
        # ASRPlus version the node reports must be the one that update installed.
        confirmed = fresh and plus["result"] in {"updated", "current"}
        if confirmed and plus["result"] == "updated" and plus.get("to") and view["asrplusVersion"] != plus["to"]:
            confirmed = False
        if not confirmed:
            if waited > plan["graceSeconds"] + VERIFY_TIMEOUT:
                item["state"] = "failed"
                _hold(env, run, item, "ASR updated, but this node never confirmed its ASRPlus update.")
                return True
            return _waiting(item, "ASR is updated. Waiting for this node to confirm its ASRPlus update.")
    note = ""
    if view["asrplusManaged"] == "adopted":
        note = " ASRPlus here is adopted and is not updated by the package yet."
    item.update(state="done", asrplusTo=view["asrplusVersion"],
                message=f"Updated to {target}" + (f", ASRPlus {view['asrplusVersion']}" if view["asrplusVersion"] else "") + "." + note)
    journal(env, "done", item["id"], item["message"])
    return True


# ---------------------------------------------------------------- operator actions


def _marker_ok(env: Env) -> bool:
    try:
        return env.marker.read_text(encoding="utf-8") == MARKER_TEXT
    except OSError:
        return False


def _systemctl(env: Env, *arguments: str) -> None:
    if env.systemctl is not None:
        env.systemctl(*arguments)
    elif env.system:
        subprocess.run(["systemctl", *arguments], capture_output=True, check=False, timeout=30)


def set_enabled(env: Env, on: bool, actor: str = "") -> None:
    other = foreign_updater(env.foreign)
    if on and other:
        raise UpdateManagerError("Another update system already manages this network "
                                 f"({other}), so the ASRPlus Update Manager stays off.")
    with _Lock(env):
        net = network(env)
        plan = load_plan(env, net)
        if on and not plan["order"]:
            plan["order"] = default_order(net)
        plan["enabled"] = on
        save_plan(env, plan)
        if on:
            env.marker.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".marker.", dir=env.marker.parent)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(MARKER_TEXT)
            os.chmod(temporary, 0o600)
            os.replace(temporary, env.marker)
        elif not other and _marker_ok(env):
            env.marker.unlink()
        journal(env, "enabled" if on else "disabled", actor=actor)
    _systemctl(env, "enable" if on else "disable", "--now", TIMER)


def set_order(env: Env, ids: list[str], actor: str = "") -> dict:
    """Which nodes take part and in what order. Members' settings follow."""
    net = network(env)
    if not isinstance(ids, list) or len(ids) > 64 or len(set(ids)) != len(ids):
        raise UpdateManagerError("List each node once.")
    hubs = []
    for item in ids:
        hub = net.resolve(str(item)) or net.by_node(str(item))
        if hub is None:
            raise UpdateManagerError(f"{str(item)[:40]} is not in this network.")
        hubs.append(hub)
    order = [hub.id for hub in hubs]
    if len(set(order)) != len(order):
        raise UpdateManagerError("List each node once.")
    with _Lock(env):
        state = load_state(env)
        if state.get("run") and state["run"].get("status") in ACTIVE:
            raise UpdateManagerError("Finish or cancel the current update before changing the order.")
        plan = load_plan(env, net)
        plan["order"] = order
        save_plan(env, plan)
        journal(env, "order", detail=", ".join(order) or "(none)", actor=actor)
    for hub in net.members():
        wanted = 1 if hub.id in order else 0
        record = asrplus_policy_store.read(hub.id, env.policy)
        if asrplus_policy.effective(record.get("settings")).get("fleetUpdates") == wanted:
            continue
        integrity = load_central_hub(env.integrity, hub.id)
        asrplus_policy_store.change(hub.id, hub.node, integrity["key"], integrity["keyId"],
                                    {"fleetUpdates": wanted}, root=env.policy)
    return plan


def set_window(env: Env, window: dict | None, grace: int | None = None, actor: str = "",
               channel: str | None = None) -> dict:
    window = validate_window(window)
    if channel is not None and channel not in CHANNELS:
        raise UpdateManagerError("Choose final releases only, or include previews.")
    if grace is not None and (type(grace) is not int or not GRACE_MIN <= grace <= GRACE_MAX):
        raise UpdateManagerError(f"The settling time must be {GRACE_MIN} to {GRACE_MAX} seconds.")
    with _Lock(env):
        plan = load_plan(env)
        plan["window"] = window
        if grace is not None:
            plan["graceSeconds"] = grace
        if channel is not None:
            plan["channel"] = channel
        save_plan(env, plan)
        journal(env, "window", detail=(json.dumps(window) if window else "any time") + f"; releases: {plan['channel']}",
                actor=actor)
    return plan


def _target_hub(net: asrplus_network.Network, node: Any) -> asrplus_network.Hub:
    """The node by id, alias or node number (what `asrplus update show` prints)."""
    hub = (net.resolve(node) or net.by_node(node)) if isinstance(node, str) else None
    if hub is None:
        raise UpdateManagerError("That node is not in this network.")
    return hub


def rollback(env: Env, node: Any, version: Any, actor: str = "") -> dict:
    """Take one node back to the ASR version it had before. It starts at once,
    outside any window, because the operator is putting a problem right."""
    net = network(env)
    hub = _target_hub(net, node)
    with _Lock(env):
        plan, state, now = load_plan(env, net), load_state(env), env.now()
        view = node_view(env, hub, now)
        why = _shared_reason(env, plan, state, hub) or rollback_reason(view)
        if why:
            raise UpdateManagerError(why)
        if version != view["rollbackVersion"]:
            raise UpdateManagerError(f"This node is already on {version}." if version == view["asrVersion"] else
                                     f"This node can only go back to {view['rollbackVersion']}. "
                                     "Reload the page and try again.")
        state["run"] = {"batchId": secrets.token_hex(16), "kind": "rollback", "now": True, "status": "running",
                        "reason": "", "fromVersion": view["asrVersion"], "target": {"version": version, "sha256": ""},
                        "startedEpoch": now, "actor": re.sub(r"[^A-Za-z0-9_.@-]", "", actor)[:80],
                        "nodes": [{"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
                                   "state": "pending", "message": "", "fromVersion": view["asrVersion"]}]}
        save_state(env, state)
        journal(env, "rollback-started", hub.id, f"{view['asrVersion']} to {version}", actor=actor)
        return state["run"]


def start(env: Env, actor: str = "", only: Any = None) -> dict:
    """Start a rollout of the saved order, or of just the nodes in `only`, at once."""
    net = network(env)
    if only is not None:
        if not isinstance(only, list) or not only or len(only) > len(net.hubs):
            raise UpdateManagerError("Choose the node to update.")
        only = [_target_hub(net, node).id for node in only]
    offer = check(env)
    if not offer.get("ok"):
        raise UpdateManagerError(offer.get("error") or "The release check failed.")
    with _Lock(env):
        plan = load_plan(env, net)
        if not plan["enabled"]:
            raise UpdateManagerError("Turn the Update Manager on first.")
        if not plan["order"]:
            raise UpdateManagerError("Choose at least one node to update.")
        state = load_state(env)
        busy = _busy_reason(state.get("run") or {})
        if busy:
            raise UpdateManagerError(busy)
        now = env.now()
        for hub_id in only or []:
            hub = net.resolve(hub_id)
            why = _shared_reason(env, plan, state, hub) or update_now_reason(node_view(env, hub, now), offer["version"])
            if why:
                raise UpdateManagerError(f"{hub.label}: {why}")
        nodes = []
        for hub_id in plan["order"]:
            if only is not None and hub_id not in only:
                continue
            hub = net.resolve(hub_id)
            view = node_view(env, hub, now)
            behind = older(view["asrVersion"], offer["version"])
            row = {"id": hub.id, "label": hub.label, "node": hub.node, "controller": hub.controller,
                   "state": "pending", "message": "", "fromVersion": view["asrVersion"]}
            if behind is False:
                row.update(state="current", message=_already_current(view))
            nodes.append(row)
        if all(row["state"] == "current" for row in nodes):
            raise UpdateManagerError(f"Every chosen node already runs ASR {offer['version']}.")
        state["run"] = {"batchId": secrets.token_hex(16), "kind": "update", "now": only is not None,
                        "status": "running", "reason": "",
                        "target": {"version": offer["version"], "sha256": offer["sha256"]},
                        "startedEpoch": now, "actor": re.sub(r"[^A-Za-z0-9_.@-]", "", actor)[:80],
                        "nodes": nodes}
        save_state(env, state)
        journal(env, "rollout-started", only[0] if only and len(only) == 1 else "", offer["version"], actor=actor)
        return state["run"]


def control(env: Env, action: str, actor: str = "") -> dict:
    """pause, resume (also retries a held node), skip (the held or next node) or cancel."""
    if action not in {"pause", "resume", "skip", "cancel"}:
        raise UpdateManagerError("Unknown update action.")
    with _Lock(env):
        state = load_state(env)
        run = state.get("run")
        if not run or run.get("status") not in ACTIVE:
            raise UpdateManagerError("No update is running.")
        item = _current(run)
        if action == "pause":
            if run["status"] != "running":
                raise UpdateManagerError("The update is not running right now.")
            run.update(status="paused", reason="Paused by the operator.")
        elif action == "resume":
            if not load_plan(env)["enabled"]:
                raise UpdateManagerError("Turn the Update Manager on first.")
            if item is not None and item["state"] == "failed":
                item.update(state="pending", message="Trying again", attempts=0, retryEpoch=0)
            run.update(status="running", reason="")
        elif action == "skip":
            if item is None:
                raise UpdateManagerError("There is no node left to skip.")
            if item["state"] in {"dispatched", "installing", "verifying"} and run["status"] != "held":
                raise UpdateManagerError("This node is updating now; wait for it, or pause.")
            item.update(state="skipped", message="Skipped by the operator")
            if run["status"] == "held":
                run.update(status="running", reason="")
        else:
            if item is not None and item["state"] in {"dispatched", "installing"}:
                raise UpdateManagerError("A node is installing right now; pause, then cancel once it finishes.")
            for row in run["nodes"]:
                if row["state"] not in DONE_STATES | {"failed"}:
                    row.update(state="skipped",
                               message="Rollback cancelled" if run.get("kind") == "rollback" else "Update cancelled")
            _finish(env, state, "cancelled", "Cancelled by the operator.")
        journal(env, action, item["id"] if item else "", actor=actor)
        save_state(env, state)
        return run


# ---------------------------------------------------------------- the view


def overview(env: Env) -> dict:
    """Everything the dashboard and `asrplus update show` need, without network calls."""
    now = env.now()
    net = network(env)
    plan = load_plan(env, net)
    offer = _read(env.offer_cache)
    offer = offer if isinstance(offer, dict) else {}
    target = offer.get("version") if offer.get("ok") else ""
    state = load_state(env)
    run = state.get("run")
    nodes = []
    order = plan["order"] if plan["order"] else default_order(net)
    listed = order + [hub.id for hub in net.hubs if hub.id not in order]
    run_items = {item["id"]: item for item in run["nodes"]} if run and run.get("status") in ACTIVE else {}
    for hub_id in listed:
        hub = net.resolve(hub_id)
        view = node_view(env, hub, now)
        view["included"] = hub_id in plan["order"]
        if not hub.controller:
            view["accepting"], view["acceptNote"] = accepts_fleet_updates(env, hub)
        else:
            view["accepting"], view["acceptNote"] = True, ""
        view["needsUpdate"] = bool(target) and older(view["asrVersion"], target) is True
        view["light"] = update_light(view, run_items.get(hub_id), target or "")
        view["progress"] = node_progress(run_items[hub_id], run) if hub_id in run_items else None
        shared = _shared_reason(env, plan, state, hub)
        why = shared or update_now_reason(view, target or "")
        view["updateNow"] = {"available": not why, "reason": why}
        why = shared or rollback_reason(view)
        view["rollback"] = {"available": not why, "version": view.pop("rollbackVersion") or "", "reason": why}
        nodes.append(view)
    if run:
        run = dict(run, kind=run.get("kind") or "update", progress=run_progress(run))
        run["nodes"] = [dict(item, stateText=_state_text(run, item["state"]),
                             progress=node_progress(item, run)) for item in run["nodes"]]
    return {"ok": True, "enabled": plan["enabled"], "order": plan["order"], "window": plan["window"],
            "graceSeconds": plan["graceSeconds"], "channel": plan["channel"], "inWindow": in_window(plan["window"], now),
            "offer": {key: offer.get(key) for key in ("ok", "version", "sha256", "checkedEpoch",
                                                      "checkSeconds", "error") if key in offer},
            "nodes": nodes, "run": run, "history": state.get("history", [])[:5],
            "journal": recent_journal(env, 20), "blockedBy": foreign_updater(env.foreign),
            "generatedEpoch": now}


__all__ = ["Env", "UpdateManagerError", "check", "control", "load_plan", "overview", "set_enabled",
           "rollback", "set_order", "set_window", "start", "tick"]
