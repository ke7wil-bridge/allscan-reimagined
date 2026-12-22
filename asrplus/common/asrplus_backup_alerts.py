#!/usr/bin/env python3
"""Settings-backup alerts for the master's network alerts (optional, read-only).

Looks only at the small backup status each node already reports (state, its
schedule hour, and node-local check/latest times) and raises one condition per
node when the nightly settings backup failed or did not happen. Nothing is
raised for a node whose backups are off. Delivery, quiet hours, reminders and
the "cleared" notice are all done by asrplus_alerts; this module holds no
secrets and writes nothing except its own first-seen note in the alerts state.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

import asrplus_capacity as capacity
import asrplus_capacity_network as capnet

MASTER_STATUS = "var/lib/asrplus-settings-backup-status/status.json"
MASTER_FULL = "var/lib/asrplus-settings-backup-status/full.json"
FULL_MISSED = 49 * 3600           # a node-local day is judged late only after about two days
LOCAL = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d)(?: ([A-Za-z0-9+-]{1,12}))?")
WINDOW = timedelta(minutes=75)    # the timer tries at :00, :15, :30 and :45 of the hour
CHECK_STALE = 2 * 3600            # the node's own check should run at least hourly
SETTLE = 25 * 3600                # watch a node this long before calling a missing first copy "missed"


def _local(value: Any) -> datetime | None:
    found = LOCAL.fullmatch(value) if isinstance(value, str) else None
    if not found:
        return None
    try:
        return datetime.strptime(found.group(1), "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _epoch(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def _judge(backup: dict, label: str, now: int, since: int) -> str | None:
    if backup.get("enabled") is not True or backup.get("state") == "off":
        return None
    hour = backup.get("hour") if type(backup.get("hour")) is int and 0 <= backup["hour"] <= 23 else 3
    zone = f" {backup['zone']}" if re.fullmatch(r"[A-Za-z0-9+-]{1,12}", str(backup.get("zone") or "")) else ""
    at = f"{hour:02d}:00 node local time{zone}"
    latest = backup["latestLocal"] if _local(backup.get("latestLocal")) else ""
    saved = f" Last saved copy: {latest}." if latest else " No copy has been saved yet."
    if backup.get("state") == "failed":
        return f"{label}: the settings backup failed (scheduled for {at}).{saved}"
    checked = _epoch(backup.get("checkedUtc"))
    if checked is None or now - checked >= CHECK_STALE:
        seen = backup["checkedLocal"] if _local(backup.get("checkedLocal")) else "never"
        return (f"{label}: the settings backup has not checked in since {seen}, so it may not be running."
                f"{saved}")
    # Compare in the node's own local clock: both stamps were written there.
    checked_local, last = _local(backup.get("checkedLocal")), _local(latest)
    if checked_local is None:
        return None
    slot = checked_local.replace(hour=hour, minute=0)
    if checked_local < slot:
        slot -= timedelta(days=1)
    if checked_local < slot + WINDOW or (last is not None and last >= slot):
        return None
    if last is None and now - since < SETTLE:
        return None  # newly enabled: its first copy is not overdue yet
    return f"{label}: the settings backup did not run at its {at}.{saved}"


def _judge_full(full: dict, label: str, now: int) -> str | None:
    """Optional full (restic) backups: failed, stopped reporting, or no good copy for about two days."""
    if full.get("enabled") is not True or full.get("state") == "off":
        return None
    zone = f" {full['zone']}" if re.fullmatch(r"[A-Za-z0-9+-]{1,12}", str(full.get("zone") or "")) else ""
    hour = full.get("hour") if type(full.get("hour")) is int and 0 <= full["hour"] <= 23 else 4
    at = f"{hour:02d}:00 node local time{zone}"
    latest = full["lastOkLocal"] if _local(full.get("lastOkLocal")) else ""
    saved = f" Last full backup: {latest}." if latest else " No full backup has been saved yet."
    if full.get("state") == "notinstalled":
        return f"{label}: full backups are on but restic is not installed, so none will run.{saved}"
    if full.get("state") == "failed":
        return f"{label}: the full backup failed (scheduled for {at}).{saved}"
    checked = _epoch(full.get("checkedUtc"))
    if checked is None or now - checked >= CHECK_STALE:
        seen = full["checkedLocal"] if _local(full.get("checkedLocal")) else "never"
        return f"{label}: the full backup has not checked in since {seen}, so it may not be running.{saved}"
    last = _epoch(full.get("lastOkUtc"))
    since = _epoch(full.get("sinceUtc"))
    reference = last if last is not None else since
    if reference is not None and now - reference >= FULL_MISSED and full.get("state") != "running":
        return f"{label}: no full backup was saved at its {at} for two days.{saved}"
    return None


def problems(env: capnet.Env, settings: dict, state: dict | None, hubs: list) -> dict:
    """One condition per node whose enabled backup failed or was missed."""
    if not settings["events"].get("backup"):
        return {}
    now = int(env.clock())
    seen = ((state or {}).get("backups") or {}) if state is not None else {}
    active: dict[str, dict] = {}
    for hub in hubs:
        if hub.controller:
            raw = capacity._read_json(env.path(MASTER_STATUS))
        else:
            status = capacity._read_json(env.remote_status / f"{hub.id}.json")
            age = now - status["generated_epoch"] if isinstance(status, dict) \
                and type(status.get("generated_epoch")) in (int, float) else None
            if age is None or age >= settings["thresholds"]["downMinutes"] * 60:
                raw = None  # silent node: the "not reporting" alert covers it
            else:
                raw = status.get("settings_backup")
        backup = raw if isinstance(raw, dict) else {}
        # The optional full backup is judged on its own, even when settings backups are off.
        if hub.controller:
            full = capacity._read_json(env.path(MASTER_FULL))
        else:
            full = backup.get("full")
        if isinstance(full, dict) and (hub.controller or raw is not None):
            text = _judge_full(full, f"{hub.label} ({hub.node})", now)
            if text:
                active["fullbackup:" + hub.id] = {"kind": "backup", "urgent": False, "text": text}
        on = backup.get("enabled") is True and backup.get("state") != "off"
        if state is not None:
            if on:
                seen.setdefault(hub.id, now)
            elif raw is not None:
                seen.pop(hub.id, None)  # off (or never on): start fresh if it is turned on later
        if not on:
            continue
        text = _judge(backup, f"{hub.label} ({hub.node})", now, seen.get(hub.id, now))
        if text:
            active["backup:" + hub.id] = {"kind": "backup", "urgent": False, "text": text}
    if state is not None:
        state["backups"] = {key: value for key, value in seen.items() if type(value) is int}
    return active
