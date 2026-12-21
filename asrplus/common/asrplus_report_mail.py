#!/usr/bin/env python3
"""Report email delivery, on the master: optional, off by default.

When it is on, the master emails the network's daily report (and, if chosen,
a weekly one) through the email channels already set up for Alerts. It only
reads the report database the recorder keeps (/var/lib/asrplus/reports) and
never changes a node. A report is sent once: when its day has ended, at the
chosen time of day, in the recorder's own time zone. Reports from before it
was turned on are never sent, and a failed send is retried for two hours.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import zoneinfo
from typing import Any

import asrplus_alerts as alerts
import asrplus_capacity as capacity
import asrplus_capacity_network as capnet

REPORTS_DB = "var/lib/asrplus/reports/analytics.sqlite3"
RETRY_SECONDS = 900
MAX_TRIES = 8
UNIDENTIFIED = "Unidentified%"
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _database(env: capnet.Env) -> sqlite3.Connection | None:
    path = env.path(REPORTS_DB)
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        db.execute("SELECT count(*) FROM reports").fetchone()
        return db
    except sqlite3.Error:
        return None


def _zone(name: Any) -> dt.tzinfo:
    try:
        return zoneinfo.ZoneInfo(str(name))
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return dt.timezone.utc


def _hours(seconds: Any) -> str:
    seconds = float(seconds or 0)
    if seconds < 3600:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def _clean(text: Any) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", " ", str(text or "")).strip()[:60]


def _top(rows: list, count: int) -> list[str]:
    if not count or not rows:
        return []
    lines = ["", f"Busiest stations (airtime):"]
    for row in rows[:count]:
        lines.append(f"  {_clean(row['callsign']):<12} {_hours(row['airtime_seconds']):>8}   {int(row['keyups'] or 0)} keyups")
    return lines


def daily_lines(db: sqlite3.Connection, day: str, top: int) -> tuple[str, list[str]] | None:
    row = db.execute("SELECT raw_json FROM reports WHERE day=?", (day,)).fetchone()
    try:
        report = json.loads(row["raw_json"]) if row else None
    except (ValueError, TypeError):
        report = None
    if not isinstance(report, dict) or not isinstance(report.get("summary"), dict):
        return None
    summary = report["summary"]
    lines = [f"Network report for {day} ({_clean(report.get('timezone'))})", "",
             f"People and nodes connected: {int(summary.get('unique_connections') or 0)}",
             f"Most connected at once: {int(summary.get('peak') or 0)}",
             f"Transmissions (keyups): {int(summary.get('keyups') or 0)}",
             f"Airtime: {_hours(summary.get('airtime_seconds'))}"]
    if not summary.get("coverage_complete", True):
        lines.append("Note: part of this day was not recorded, so the numbers may be low.")
    hubs = [item for item in report.get("hubs") or [] if isinstance(item, dict)]
    if hubs:
        lines += ["", "By hub:"]
        for hub in hubs[:30]:
            state = "" if hub.get("available", True) else "  (was not reporting)"
            lines.append(f"  {_clean(hub.get('name') or hub.get('node')):<22} peak {int(hub.get('peak') or 0):>3}   "
                         f"{int(hub.get('keyups') or 0):>4} keyups   {_hours(hub.get('airtime_seconds')):>8}{state}")
    stations = [item for item in report.get("stations") or [] if isinstance(item, dict)
                and _clean(item.get("callsign")) and not str(item.get("callsign")).startswith("Unidentified")]
    merged: dict[str, dict] = {}
    for item in stations:
        entry = merged.setdefault(_clean(item["callsign"]), {"callsign": _clean(item["callsign"]),
                                                              "airtime_seconds": 0.0, "keyups": 0})
        entry["airtime_seconds"] += float(item.get("airtime_seconds") or 0)
        entry["keyups"] += int(item.get("keyups") or 0)
    ranked = sorted((item for item in merged.values() if item["keyups"]),
                    key=lambda item: (-item["airtime_seconds"], item["callsign"]))
    lines += _top(ranked, top)
    for note in (report.get("coverage_notes") or [])[:5]:
        lines.append(f"Note: {_clean(note)}")
    return day, lines


def weekly_lines(db: sqlite3.Connection, last_day: str, top: int) -> list[str] | None:
    end = dt.date.fromisoformat(last_day)
    first = (end - dt.timedelta(days=6)).isoformat()
    days = db.execute("SELECT day,coverage_complete,unique_connections,peak,keyups,airtime_seconds FROM reports "
                      "WHERE day BETWEEN ? AND ? ORDER BY day", (first, last_day)).fetchall()
    if not days:
        return None
    lines = [f"Network report for the week {first} to {last_day}", "",
             f"Days recorded: {len(days)} of 7",
             f"Most connected at once: {max(int(item['peak'] or 0) for item in days)}",
             f"Transmissions (keyups): {sum(int(item['keyups'] or 0) for item in days)}",
             f"Airtime: {_hours(sum(float(item['airtime_seconds'] or 0) for item in days))}"]
    unique = db.execute("SELECT COUNT(DISTINCT callsign) FROM stations WHERE day BETWEEN ? AND ? AND callsign<>'' "
                        "AND callsign NOT LIKE ?", (first, last_day, UNIDENTIFIED)).fetchone()[0]
    lines.insert(3, f"Different stations heard: {int(unique or 0)}")
    if len(days) < 7 or any(not item["coverage_complete"] for item in days):
        lines.append("Note: some of this week was not recorded, so the numbers may be low.")
    lines += ["", "Day by day:"]
    for item in days:
        lines.append(f"  {item['day']}   peak {int(item['peak'] or 0):>3}   {int(item['keyups'] or 0):>4} keyups   "
                     f"{_hours(item['airtime_seconds']):>8}")
    ranked = db.execute("SELECT callsign, SUM(COALESCE(airtime_seconds,0)) AS airtime_seconds, "
                        "SUM(COALESCE(keyups,0)) AS keyups FROM stations WHERE day BETWEEN ? AND ? AND callsign<>'' "
                        "AND callsign NOT LIKE ? GROUP BY callsign HAVING keyups>0 "
                        "ORDER BY airtime_seconds DESC, callsign LIMIT ?", (first, last_day, UNIDENTIFIED, max(top, 0))).fetchall()
    return lines + _top(ranked, top)


def _due(now: dt.datetime, settings: dict) -> dict:
    """The newest daily and weekly send times that have already passed, in the recorder's zone."""
    hour, minute = (int(part) for part in settings["time"].split(":"))
    today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    daily = today if now >= today else today - dt.timedelta(days=1)
    weekly = daily
    while weekly.weekday() != settings["weekday"]:
        weekly -= dt.timedelta(days=1)
    return {"daily": daily, "weekly": weekly}


def _deliver(env: capnet.Env, settings: dict, state: dict, title: str, lines: list[str]) -> dict:
    results: dict[str, str] = {}
    now = int(env.clock())
    for channel in alerts.report_channels(settings):
        error = alerts.send_one(env, channel, title, lines)
        results[channel["name"]] = error
        state["channels"][channel["id"]] = {"at": now, "error": error}
    return results


def _network_name(env: capnet.Env) -> str:
    return _clean(capnet.network(env).name) or "ASRPlus"


def check(env: capnet.Env) -> dict:
    """One pass (the timer runs it every minute): send any report that has come due."""
    settings = alerts.load(env)
    options = settings["reports"]
    if not options["on"] or capacity.role(env) != "controller":
        return {"ok": True, "sent": 0, "skipped": "off" if not options["on"] else "not the master"}
    db = _database(env)
    if db is None:
        return {"ok": True, "sent": 0, "skipped": "no report database yet"}
    sent = 0
    try:
        latest = db.execute("SELECT timezone FROM reports ORDER BY day DESC LIMIT 1").fetchone()
        zone = _zone(latest["timezone"] if latest else "UTC")
        now = int(env.clock())
        local = dt.datetime.fromtimestamp(now, zone)
        due = _due(local, options)
        with alerts._state(env) as state:
            mark = state["reports"]
            mark.setdefault("since", now)
            jobs = []
            if options["daily"]:
                jobs.append(("lastDaily", "daily", due["daily"], (due["daily"] - dt.timedelta(days=1)).date().isoformat()))
            if options["weekly"]:
                jobs.append(("lastWeekly", "weekly", due["weekly"], (due["weekly"] - dt.timedelta(days=1)).date().isoformat()))
            for key, kind, moment, day in jobs:
                if mark.get(key) == day or moment.timestamp() < mark["since"]:
                    continue
                tries = mark.setdefault("tries", {})
                attempt = tries.get(kind) if isinstance(tries.get(kind), dict) and tries[kind].get("day") == day \
                    else {"day": day, "n": 0, "next": 0}
                if now < attempt["next"]:
                    continue
                name = _network_name(env)
                if kind == "daily":
                    built = daily_lines(db, day, options["top"])
                    body = built[1] if built else None
                    title = f"{name}: daily report for {day}"
                else:
                    body = weekly_lines(db, day, options["top"])
                    title = f"{name}: weekly report for the week ending {day}"
                if body is None:
                    results: dict[str, str] = {"": "no report was recorded for that period"}
                else:
                    results = _deliver(env, settings, state, title, body)
                if body is not None and any(not error for error in results.values()):
                    mark[key] = day
                    tries.pop(kind, None)
                    sent += 1
                    alerts._record(state, now, title, body[:3] + ["(report email)"], results)
                    continue
                attempt["n"] += 1
                attempt["next"] = now + RETRY_SECONDS
                tries[kind] = attempt
                if attempt["n"] >= MAX_TRIES:  # give up and say so once
                    mark[key] = day
                    tries.pop(kind, None)
                    reason = "; ".join(f"{who or 'report'}: {error}" for who, error in sorted(results.items()) if error)
                    alerts._record(state, now, f"{title} could not be sent", [reason[:300] or "not sent"],
                                   {who or "report": error for who, error in results.items()})
    finally:
        db.close()
    return {"ok": True, "sent": sent}


def test(env: capnet.Env) -> dict:
    """Email the newest recorded daily report (or a short sample) now, to the report addresses."""
    settings = alerts.load(env)
    if not alerts.report_channels(settings):
        raise alerts.AlertsError("Report email needs an email channel that is on. Add one under Where to send.")
    name = _network_name(env)
    built = None
    db = _database(env)
    if db is not None:
        try:
            row = db.execute("SELECT day FROM reports ORDER BY day DESC LIMIT 1").fetchone()
            built = daily_lines(db, row["day"], settings["reports"]["top"]) if row else None
        finally:
            db.close()
    if built:
        title, lines = f"{name}: test report for {built[0]}", ["This is a test. Your daily report will look like this.", ""] + built[1]
    else:
        title = f"{name}: test report"
        lines = ["This is a test. No daily report has been recorded yet, so there are no numbers to show.",
                 "Your daily report will arrive here once the first full day has been recorded."]
    with alerts._state(env) as state:
        results = _deliver(env, settings, state, title, lines)
        alerts._record(state, int(env.clock()), title, lines[:3], results)
    failed = {who: error for who, error in results.items() if error}
    message = ("Test report sent to " + ", ".join(sorted(results)) + "." if not failed else
               "; ".join(f"{who}: {error}" for who, error in sorted(failed.items())) + ".")
    return alerts.overview(env) | {"message": message, "testOk": not failed}


__all__ = ["check", "daily_lines", "test", "weekly_lines"]
