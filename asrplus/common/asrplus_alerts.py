#!/usr/bin/env python3
"""Network alerts, on the master: optional, off by default.

Every minute while it is on, the master looks at what it already knows about
the network (each member's pushed status, its own status feed, the capacity
limit counts, idle disconnects, whether each node's radio software is running and the Update
Manager's record) and sends a short notice when something
starts or stops: a node not reporting, the master's own status feed going
stale, a node near its capacity limit, callers refused at the limit, or an
idle disconnect. It never changes anything on a node.

Channels: email (through a relay, always STARTTLS or SSL/TLS), ntfy, Telegram, Discord and any
Slack-style incoming webhook. Settings live in /etc/asrplus/alerts.json
(root only, mode 0600) because they hold passwords and tokens; the page only
ever sees whether a secret is set, never the secret.
"""

from __future__ import annotations

import contextlib
import email.message
import email.utils
import fcntl
import json
import re
import secrets as _secrets
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import asrplus_capacity as capacity
import asrplus_backup_alerts as backup_alerts
import asrplus_capacity_network as capnet
import asrplus_drift as drift

SETTINGS = "etc/asrplus/alerts.json"
STATE_DIR = "var/lib/asrplus/alerts"
MASTER_FEED = "run/allscan-reimagined/asrplus-status.json"
TIMER = "asrplus-alerts.timer"
TYPES = {"email": "Email", "ntfy": "ntfy", "telegram": "Telegram", "discord": "Discord",
         "slack": "Slack-style webhook"}
SECRET_FIELDS = {"email": ("password",), "ntfy": ("token",), "telegram": ("token",),
                 "discord": ("url",), "slack": ("url",)}
EVENTS = {"down": "A node stops reporting", "stale": "This master's status feed goes stale",
          "capacity": "A node nears its capacity limit", "refused": "Callers are refused at the limit",
          "idle": "An idle station is disconnected", "apprpt": "A node's radio software (app_rpt) is not running",
          "update": "An update failed", "backup": "A settings backup fails or is missed",
          "cleared": "A problem clears"}
DEFAULT_EVENTS = {"down": True, "stale": True, "capacity": True, "refused": True, "idle": False,
                  "apprpt": False, "update": False, "backup": True, "cleared": True}
THRESHOLDS = {"downMinutes": (5, 2, 120), "staleMinutes": (10, 2, 120),
              "capacityPercent": (90, 50, 100), "reminderHours": (0, 0, 48)}
REPORT_DEFAULTS = {"on": False, "daily": True, "weekly": False, "time": "07:00", "weekday": 0, "top": 10,
                   "channels": []}
MAX_CHANNELS = 8
HISTORY = 50
TIMEOUT = 10
EVENT_GAP = 3600       # at most one refused/idle notice per node per hour
CAPACITY_CLEAR = 5     # a capacity alert clears this many points under the threshold
HHMM = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
MAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}")
TOPIC = re.compile(r"[A-Za-z0-9_-]{1,64}")
TELEGRAM_TOKEN = re.compile(r"[0-9]{5,12}:[A-Za-z0-9_-]{30,60}")
TELEGRAM_CHAT = re.compile(r"-?[0-9]{1,16}|@[A-Za-z][A-Za-z0-9_]{4,31}")
CHANNEL_ID = re.compile(r"[a-f0-9]{8}")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class AlertsError(capacity.CapacityError):
    pass


# ---------------------------------------------------------------- settings

def _plain(value: Any, most: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", str(value if value is not None else "")).strip()[:most]


def _whole(value: Any, name: str) -> int:
    default, low, high = THRESHOLDS[name]
    if type(value) is not int or not low <= value <= high:
        raise AlertsError(f"{name} must be a whole number from {low} to {high}.")
    return value


def _https(value: Any, label: str) -> str:
    text = _plain(value, 500)
    parts = urllib.parse.urlsplit(text)
    if parts.scheme != "https" or not parts.hostname or not HOST.fullmatch(parts.hostname) \
            or parts.username or parts.password or "#" in text:
        raise AlertsError(f"{label} must be an https:// address.")
    return text


def _clean_channel(raw: Any, old: dict | None) -> dict:
    """One channel from the page, checked; a blank secret keeps the saved one."""
    if not isinstance(raw, dict):
        raise AlertsError("Invalid channel.")
    kind = raw.get("type")
    if kind not in TYPES:
        raise AlertsError("Pick a channel type.")
    if old is not None and old.get("type") != kind:
        old = None
    keep = old or {}

    def secret(name: str) -> str:
        given = raw.get(name)
        return _plain(given, 500) if isinstance(given, str) and given.strip() else str(keep.get(name, ""))

    channel: dict = {"id": keep.get("id") or _secrets.token_hex(4), "type": kind,
                     "name": _plain(raw.get("name"), 40) or TYPES[kind], "on": raw.get("on") is not False}
    if kind == "email":
        to = [item.strip() for item in str(raw.get("to") or "").split(",") if item.strip()]
        sender, host = _plain(raw.get("from"), 254), _plain(raw.get("host"), 253).lower()
        security, port = raw.get("security", "starttls"), raw.get("port", 587)
        user = _plain(raw.get("user"), 254)
        if not to or len(to) > 5 or not all(MAIL.fullmatch(item) for item in to):
            raise AlertsError("Email: enter up to five addresses to send to, separated by commas.")
        if not MAIL.fullmatch(sender):
            raise AlertsError("Email: enter the address the alerts come from.")
        if not (HOST.fullmatch(host) or host in LOCAL_HOSTS):
            raise AlertsError("Email: enter the mail relay's host name.")
        if security not in {"starttls", "ssl"} or type(port) is not int or not 1 <= port <= 65535:
            raise AlertsError("Email: pick STARTTLS or SSL/TLS and the relay's port.")
        channel |= {"to": to, "from": sender, "host": host, "port": port, "security": security,
                    "user": user, "password": secret("password") if user else ""}
    elif kind == "ntfy":
        server = _https(raw.get("server") or "https://ntfy.sh", "ntfy server").rstrip("/")
        topic = _plain(raw.get("topic"), 64)
        if not TOPIC.fullmatch(topic):
            raise AlertsError("ntfy: the topic may use letters, numbers, - and _ only.")
        channel |= {"server": server, "topic": topic, "token": secret("token")}
    elif kind == "telegram":
        token, chat = secret("token"), _plain(raw.get("chat"), 40)
        if not TELEGRAM_TOKEN.fullmatch(token):
            raise AlertsError("Telegram: paste the bot token from BotFather.")
        if not TELEGRAM_CHAT.fullmatch(chat):
            raise AlertsError("Telegram: enter the chat id (a number) or @channel name.")
        channel |= {"token": token, "chat": chat}
    else:
        url = secret("url")
        if not url:
            raise AlertsError(f"{TYPES[kind]}: paste the webhook address.")
        channel["url"] = _https(url, f"{TYPES[kind]} webhook")
    return channel


def _defaults() -> dict:
    return {"on": False, "events": dict(DEFAULT_EVENTS),
            "thresholds": {name: spec[0] for name, spec in THRESHOLDS.items()},
            "quiet": {"on": False, "start": "22:00", "end": "07:00"}, "channels": [],
            "reports": dict(REPORT_DEFAULTS), "drift": dict(drift.DEFAULTS)}


def load(env: capnet.Env) -> dict:
    """Saved settings, with anything missing or broken taken from the defaults."""
    current = _defaults()
    saved = capacity._read_json(env.path(SETTINGS))
    if not isinstance(saved, dict):
        return current
    current["on"] = saved.get("on") is True
    events = saved.get("events") if isinstance(saved.get("events"), dict) else {}
    current["events"] = {name: events.get(name, flag) is True for name, flag in DEFAULT_EVENTS.items()}
    limits = saved.get("thresholds") if isinstance(saved.get("thresholds"), dict) else {}
    for name, (default, low, high) in THRESHOLDS.items():
        value = limits.get(name)
        current["thresholds"][name] = value if type(value) is int and low <= value <= high else default
    quiet = saved.get("quiet") if isinstance(saved.get("quiet"), dict) else {}
    current["quiet"] = {"on": quiet.get("on") is True,
                        "start": quiet["start"] if HHMM.fullmatch(str(quiet.get("start"))) else "22:00",
                        "end": quiet["end"] if HHMM.fullmatch(str(quiet.get("end"))) else "07:00"}
    current["channels"] = [item for item in (saved.get("channels") or [])[:MAX_CHANNELS]
                           if isinstance(item, dict) and item.get("type") in TYPES
                           and CHANNEL_ID.fullmatch(str(item.get("id", "")))]
    reports = saved.get("reports") if isinstance(saved.get("reports"), dict) else {}
    mail_ids = {item["id"] for item in current["channels"] if item["type"] == "email"}
    base = REPORT_DEFAULTS
    current["reports"] = {
        "on": reports.get("on") is True, "daily": reports.get("daily", base["daily"]) is True,
        "weekly": reports.get("weekly") is True,
        "time": reports["time"] if HHMM.fullmatch(str(reports.get("time"))) else base["time"],
        "weekday": reports["weekday"] if type(reports.get("weekday")) is int and 0 <= reports["weekday"] <= 6 else 0,
        "top": reports["top"] if type(reports.get("top")) is int and 0 <= reports["top"] <= 25 else base["top"],
        "channels": [item for item in (reports.get("channels") or []) if item in mail_ids]
        if isinstance(reports.get("channels"), list) else []}
    current["drift"] = drift.normalize(saved.get("drift"))
    return current


def report_channels(settings: dict) -> list[dict]:
    """The email channels that carry reports: the ones picked, or every email channel that is on."""
    picked = settings["reports"]["channels"]
    return [item for item in settings["channels"] if item["type"] == "email" and item.get("on")
            and (not picked or item["id"] in picked)]


def _clean_reports(change: Any, current: dict) -> dict:
    if not isinstance(change, dict) or set(change) - set(REPORT_DEFAULTS):
        raise AlertsError("Invalid report email settings.")
    merged = current | change
    for name in ("on", "daily", "weekly"):
        if type(merged[name]) is not bool:
            raise AlertsError("Report email choices must be on or off.")
    if not HHMM.fullmatch(str(merged["time"])):
        raise AlertsError("Report email needs a send time (HH:MM).")
    if type(merged["weekday"]) is not int or not 0 <= merged["weekday"] <= 6:
        raise AlertsError("Pick a day of the week for the weekly report.")
    if type(merged["top"]) is not int or not 0 <= merged["top"] <= 25:
        raise AlertsError("The busiest-stations list can hold 0 to 25 stations.")
    if not isinstance(merged["channels"], list) or any(not isinstance(item, str) for item in merged["channels"]):
        raise AlertsError("Invalid report email addresses.")
    return merged


def save(env: capnet.Env, change: Any, actor: str = "") -> dict:
    """Merge a change from the page or the CLI, check it, store it, start or stop the timer."""
    if not isinstance(change, dict):
        raise AlertsError("Invalid alerts settings.")
    current = load(env)
    if "on" in change:
        if type(change["on"]) is not bool:
            raise AlertsError("Alerts must be on or off.")
        current["on"] = change["on"]
    if "events" in change:
        events = change["events"]
        if not isinstance(events, dict) or set(events) - set(EVENTS) \
                or any(type(flag) is not bool for flag in events.values()):
            raise AlertsError("Invalid alert choices.")
        current["events"] |= events
    if "thresholds" in change:
        limits = change["thresholds"]
        if not isinstance(limits, dict) or set(limits) - set(THRESHOLDS):
            raise AlertsError("Invalid thresholds.")
        current["thresholds"] |= {name: _whole(value, name) for name, value in limits.items()}
    if "quiet" in change:
        quiet = change["quiet"]
        if not isinstance(quiet, dict) or set(quiet) - {"on", "start", "end"}:
            raise AlertsError("Invalid quiet hours.")
        merged = current["quiet"] | quiet
        if type(merged["on"]) is not bool or not HHMM.fullmatch(str(merged["start"])) \
                or not HHMM.fullmatch(str(merged["end"])) or merged["start"] == merged["end"]:
            raise AlertsError("Quiet hours need a start and an end time (HH:MM), not the same.")
        current["quiet"] = merged
    if "channels" in change:
        given = change["channels"]
        if not isinstance(given, list) or len(given) > MAX_CHANNELS:
            raise AlertsError(f"Up to {MAX_CHANNELS} channels.")
        old = {item["id"]: item for item in current["channels"]}
        current["channels"] = [_clean_channel(item, old.get(str(item.get("id", ""))) if isinstance(item, dict) else None)
                               for item in given]
    if "channels" in change or "reports" in change:  # keep picks that still exist
        mail_ids = {item["id"] for item in current["channels"] if item["type"] == "email"}
        current["reports"] = current["reports"] | {"channels": [item for item in current["reports"]["channels"]
                                                                if item in mail_ids]}
    starting = False
    if "reports" in change:
        before = current["reports"]["on"]
        current["reports"] = _clean_reports(change["reports"], current["reports"])
        if set(current["reports"]["channels"]) - {item["id"] for item in current["channels"]
                                                  if item["type"] == "email"}:
            raise AlertsError("Pick only email channels that are saved.")
        starting = current["reports"]["on"] and not before
    if "drift" in change:
        try:
            current["drift"] = drift.clean(change["drift"], current["drift"])
        except drift.DriftError as error:
            raise AlertsError(str(error)) from None
    if current["on"] and not any(item.get("on") for item in current["channels"]):
        raise AlertsError("Add at least one channel that is on before turning alerts on.")
    if current["reports"]["on"]:
        if not (current["reports"]["daily"] or current["reports"]["weekly"]):
            raise AlertsError("Choose a daily or a weekly report.")
        if not report_channels(current):
            raise AlertsError("Report email needs an email channel that is on. Add one under Where to send.")
    if current["drift"]["on"] and not current["on"]:
        raise AlertsError("The drift guard sends its warnings through Alerts. Keep alerts on, or turn the drift guard off.")
    if "drift" in change or "on" in change:
        with _state(env) as state:  # newly watched files are approved as they are now
            drift.capture(env, current, state)
    if starting:
        with _state(env) as state:  # reports start from now; nothing older is sent
            state["reports"] = {"since": int(env.clock())}
    capacity._atomic_json(env.path(SETTINGS), current | {"changedBy": _plain(actor, 80),
                                                         "changedAt": int(env.clock())}, 0o600)
    watching = current["on"] or current["reports"]["on"]
    result = env.run("systemctl", "enable" if watching else "disable", "--now", TIMER)
    view = overview(env)
    if result.returncode != 0:
        view["problem"] = "The alerts timer could not be " + ("started." if watching else "stopped.")
    return view


# ---------------------------------------------------------------- state

@contextlib.contextmanager
def _state(env: capnet.Env):
    folder = env.path(STATE_DIR)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder / ".lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        value = capacity._read_json(folder / "state.json")
        state = value if isinstance(value, dict) else {}
        for key in ("conditions", "counters", "channels", "reports", "drift", "backups"):
            if not isinstance(state.get(key), dict):
                state[key] = {}
        if not isinstance(state.get("history"), list):
            state["history"] = []
        yield state
        capacity._atomic_json(folder / "state.json", state, 0o600)


def _record(state: dict, at: int, title: str, lines: list[str], results: dict) -> None:
    state["history"] = ([{"at": at, "title": title, "lines": lines[:20],
                          "sent": sorted(name for name, error in results.items() if not error),
                          "failed": sorted(name for name, error in results.items() if error)}]
                        + state["history"])[:HISTORY]


# ---------------------------------------------------------------- sending

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never resend a token to another address
        return None


class Transport:
    """The real network. Tests replace it."""

    def post(self, url: str, data: bytes, headers: dict) -> int:
        opener = urllib.request.build_opener(_NoRedirect())
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with opener.open(request, timeout=TIMEOUT) as response:
            return response.status

    def mail(self, channel: dict, message: email.message.EmailMessage) -> None:
        context = ssl.create_default_context()
        if channel["security"] == "ssl":
            client = smtplib.SMTP_SSL(channel["host"], channel["port"], timeout=TIMEOUT, context=context)
        elif channel["security"] == "starttls":
            client = smtplib.SMTP(channel["host"], channel["port"], timeout=TIMEOUT)
            client.starttls(context=context)
        else:
            raise ValueError("email needs STARTTLS or SSL/TLS")
        with client:
            if channel.get("user"):
                client.login(channel["user"], channel.get("password", ""))
            client.send_message(message)


def _transport(env: capnet.Env) -> Transport:
    return getattr(env, "alert_transport", None) or Transport()


def send_one(env: capnet.Env, channel: dict, title: str, lines: list[str], urgent: bool = False) -> str:
    """Send one notice; '' on success, else a short reason with no secret in it."""
    text = "\n".join(lines)
    transport = _transport(env)
    kind = channel["type"]
    try:
        if kind == "email":
            message = email.message.EmailMessage()
            message["Subject"], message["From"] = title, channel["from"]
            message["To"] = ", ".join(channel["to"])
            message["Date"] = email.utils.formatdate(localtime=True)
            message.set_content(text + "\n")
            transport.mail(channel, message)
            return ""
        if kind == "ntfy":
            url = f"{channel['server']}/{channel['topic']}"
            headers = {"Title": title.encode("ascii", "replace").decode(), "Priority": "high" if urgent else "default",
                       "Tags": "warning" if urgent else "information_source"}
            if channel.get("token"):
                headers["Authorization"] = "Bearer " + channel["token"]
            status = transport.post(url, text.encode(), headers)
        elif kind == "telegram":
            url = f"https://api.telegram.org/bot{channel['token']}/sendMessage"
            body = {"chat_id": channel["chat"], "text": f"{title}\n{text}"[:4000], "disable_web_page_preview": True}
            status = transport.post(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        elif kind == "discord":
            body = {"content": f"**{title}**\n{text}"[:1900], "allowed_mentions": {"parse": []}}
            status = transport.post(channel["url"], json.dumps(body).encode(), {"Content-Type": "application/json"})
        else:
            body = {"text": f"*{title}*\n{text}"[:3500]}
            status = transport.post(channel["url"], json.dumps(body).encode(), {"Content-Type": "application/json"})
    except urllib.error.HTTPError as error:
        return f"the service answered HTTP {error.code}"
    except smtplib.SMTPAuthenticationError:
        return "the mail relay refused the user name or password"
    except (smtplib.SMTPException, ssl.SSLError) as error:
        return f"the mail relay refused it ({type(error).__name__})"
    except (urllib.error.URLError, OSError, ValueError) as error:
        return f"could not reach the service ({type(error).__name__})"
    return "" if 200 <= status < 300 else f"the service answered HTTP {status}"


def _send_all(env: capnet.Env, settings: dict, state: dict, title: str, lines: list[str],
              urgent: bool, only: str = "") -> dict:
    results: dict[str, str] = {}
    now = int(env.clock())
    for channel in settings["channels"]:
        if (only and channel["id"] != only) or (not only and not channel.get("on")):
            continue
        error = send_one(env, channel, title, lines, urgent)
        results[channel["name"]] = error
        state["channels"][channel["id"]] = {"at": now, "error": error}
    return results


def test(env: capnet.Env, channel_id: Any = "") -> dict:
    """Send a test notice now (quiet hours do not apply)."""
    settings = load(env)
    only = str(channel_id or "")
    if only and not any(item["id"] == only for item in settings["channels"]):
        raise AlertsError("That channel is not saved yet. Save first, then test.")
    if not only and not any(item.get("on") for item in settings["channels"]):
        raise AlertsError("No channel is on. Add one and save first.")
    lines = [f"Test from the {capnet.network(env).name or 'ASRPlus'} alerts page. If you can read this, this channel works."]
    with _state(env) as state:
        results = _send_all(env, settings, state, "ASRPlus test alert", lines, False, only)
        _record(state, int(env.clock()), "Test alert", lines, results)
    failed = {name: error for name, error in results.items() if error}
    message = ("Test sent to " + ", ".join(sorted(results)) + "." if not failed else
               "; ".join(f"{name}: {error}" for name, error in sorted(failed.items())) + ".")
    return overview(env) | {"message": message, "testOk": not failed}


# ---------------------------------------------------------------- watching

def quiet_now(settings: dict, epoch: float) -> bool:
    quiet = settings["quiet"]
    if not quiet["on"]:
        return False
    now = time.strftime("%H:%M", time.localtime(epoch))
    start, end = quiet["start"], quiet["end"]
    return start <= now < end if start < end else now >= start or now < end


def _age(epoch: Any, now: int) -> int | None:
    return now - epoch if type(epoch) is int and 0 < epoch <= now + 300 else None


def _minutes(seconds: int | None) -> str:
    if seconds is None:
        return "never reported"
    return f"{max(1, seconds // 60)} min ago" if seconds < 7200 else f"{seconds // 3600} h ago"


def problems(env: capnet.Env, settings: dict, state: dict | None = None) -> tuple[dict, list]:
    """What is wrong right now (conditions) and what just happened (one-off events)."""
    now = int(env.clock())
    limits, events = settings["thresholds"], settings["events"]
    held = (state or {}).get("conditions", {})
    counters = (state or {}).get("counters", {})
    active: dict[str, dict] = {}
    happened: list[dict] = []
    net = capnet.network(env)
    current = capnet.load_settings(env, net)
    feed = capacity._read_json(env.path(MASTER_FEED))
    feed_age = _age((feed if isinstance(feed, dict) else {}).get("generatedEpoch"), now)
    if events["stale"] and (feed_age is None or feed_age >= limits["staleMinutes"] * 60):
        active["stale:" + net.controller.id] = {
            "kind": "stale", "urgent": True,
            "text": f"{net.controller.label} ({net.controller.node}): dashboard status feed is stale "
                    f"(last update {_minutes(feed_age)})."}
    for hub in [net.controller] + net.members():
        label = f"{hub.label} ({hub.node})"
        if hub.controller:
            node = capacity.status(env)
            if events["apprpt"] and not capacity.asterisk_started(env)[2]:
                active["apprpt:" + hub.id] = {
                    "kind": "apprpt", "urgent": True,
                    "text": f"{label}: its radio software (Asterisk/app_rpt) is not running."}
        else:
            status = capacity._read_json(env.remote_status / f"{hub.id}.json")
            status = status if isinstance(status, dict) else {}
            age = _age(status.get("generated_epoch"), now)
            if age is None or age >= limits["downMinutes"] * 60:
                if events["down"]:
                    active["down:" + hub.id] = {"kind": "down", "urgent": True,
                                                "text": f"{label}: not reporting (last report {_minutes(age)})."}
                continue  # its counts are old; judge nothing else on it
            node = status.get("capacity")
            if events["apprpt"] and status.get("app_rpt") == "down":
                active["apprpt:" + hub.id] = {
                    "kind": "apprpt", "urgent": True,
                    "text": f"{label}: its radio software (app_rpt) is not running."}
        view = capnet._clean_node(node) or {}
        live = view.get("live") or {}
        connected, limit = live.get("connected"), live.get("limit")
        key = "capacity:" + hub.id
        if events["capacity"] and hub.id in current["nodes"] and connected is not None and limit:
            percent = connected * 100 // limit
            floor = limits["capacityPercent"] - (CAPACITY_CLEAR if key in held else 0)
            if percent >= floor:
                active[key] = {"kind": "capacity", "urgent": False,
                               "text": f"{label}: {connected} of {limit} connected ({percent}%)."}
        mark = counters.get(hub.id) if isinstance(counters.get(hub.id), dict) else {}
        refused = live.get("refused24h")
        if events["refused"] and refused is not None and type(mark.get("refused")) is int \
                and refused > mark["refused"]:
            happened.append({"kind": "refused", "hub": hub.id,
                             "text": f"{label}: {refused - mark['refused']} more caller(s) refused at the limit "
                                     f"({refused} in 24 h)."})
        last = ((view.get("idle") or {}).get("live") or {}).get("lastDisconnected") or {}
        if events["idle"] and type(last.get("at")) is int and type(mark.get("idle")) is int \
                and last["at"] > mark["idle"]:
            minutes = f" after {last['idleMinutes']} idle minutes" if last.get("idleMinutes") else ""
            happened.append({"kind": "idle", "hub": hub.id,
                             "text": f"{label}: idle station {last['node']} disconnected{minutes}."})
        if state is not None:
            fresh = {"refused": refused if refused is not None else mark.get("refused"),
                     "idle": last.get("at") if type(last.get("at")) is int else mark.get("idle", 0)}
            fresh = {name: value for name, value in fresh.items() if type(value) is int}
            sent = {name: value for name, value in mark.items() if name.startswith("sent")}
            counters[hub.id] = fresh | sent
    if events["update"]:
        for hub_id, reason in _update_failures(env, {h.id: h.label for h in [net.controller] + net.members()}).items():
            hub = next(h for h in [net.controller] + net.members() if h.id == hub_id)
            active["update:" + hub_id] = {"kind": "update", "urgent": False,
                                          "text": f"{hub.label} ({hub.node}): {reason}"}
    active |= drift.problems(env, settings, state if state is not None else _stored(env))
    active |= backup_alerts.problems(env, settings, state, [net.controller] + net.members())
    return active, happened


def _update_failures(env: capnet.Env, nodes: dict[str, str]) -> dict[str, str]:
    """Nodes whose latest Update Manager record is a failure: {hub id: plain reason}.

    The newest rollout counts (the running one, else the last finished one), so a later
    good rollout clears it. A member's own failed ASRPlus self-update counts too.
    """
    import asrplus_update_manager as manager
    umenv = manager.Env(env.root, clock=env.clock, system=False)
    state = manager.load_state(umenv)
    run = state.get("run") if isinstance(state.get("run"), dict) else None
    latest = run
    if run is not None:
        items = run.get("nodes") if isinstance(run.get("nodes"), list) else []
    else:
        history = state.get("history") if isinstance(state.get("history"), list) else []
        latest = history[0] if history and isinstance(history[0], dict) else {}
        items = latest.get("nodes") or []
    what = "ASR rollback" if latest.get("kind") == "rollback" else "ASR update"
    failed: dict[str, str] = {}
    for item in items:
        if isinstance(item, dict) and item.get("state") == "failed" and item.get("id") in nodes:
            reason = str(item.get("message") or "").strip()[:120]
            failed[item["id"]] = f"the last {what} failed{': ' + reason if reason else ''}."
    for hub_id in nodes:
        if hub_id in failed:
            continue
        record = manager.member_status(umenv, hub_id).get("asrplus_self_update")
        if isinstance(record, dict) and record.get("result") == "failed":
            failed[hub_id] = "its last ASRPlus self-update failed."
    return failed


def _stored(env: capnet.Env) -> dict:
    value = capacity._read_json(env.path(STATE_DIR) / "state.json")
    return value if isinstance(value, dict) else {}


def accept_drift(env: capnet.Env) -> dict:
    """Approve every watched file as it is now."""
    settings = load(env)
    with _state(env) as state:
        drift.capture(env, settings, state, everything=True)
    view = overview(env)
    view["message"] = "Accepted. The watched files are now the approved versions."
    return view


def check(env: capnet.Env) -> dict:
    """One pass (the timer runs this every minute). Sends at most one notice per channel."""
    settings = load(env)
    if not settings["on"] or capacity.role(env) != "controller":
        return {"ok": True, "sent": 0, "skipped": "off" if not settings["on"] else "not the master"}
    now = int(env.clock())
    quiet = quiet_now(settings, now)
    reminder = settings["thresholds"]["reminderHours"] * 3600
    with _state(env) as state:
        conditions = state["conditions"]
        if settings["drift"]["on"]:
            drift.capture(env, settings, state)
        active, happened = problems(env, settings, state)
        new, still, cleared = [], [], []
        for key, item in active.items():
            held = conditions.get(key) or {"since": now, "notified": False, "sent": 0}
            held["text"], held["urgent"] = item["text"], item["urgent"]
            conditions[key] = held
            if quiet:
                continue
            if not held["notified"]:
                new.append(key)
            elif reminder and now - held.get("sent", 0) >= reminder:
                still.append(key)
        for key in [key for key in conditions if key not in active]:
            if not conditions[key].get("notified"):
                del conditions[key]  # cleared before anyone was told
            elif not quiet:
                cleared.append(key)
        events = []
        for item in happened:
            mark = state["counters"].setdefault(item["hub"], {})
            if quiet or now - mark.get("sent_" + item["kind"], 0) < EVENT_GAP:
                continue
            mark["sent_" + item["kind"]] = now
            events.append(item)
        lines = ([conditions[key]["text"] for key in new]
                 + [item["text"] for item in events]
                 + ["Still: " + conditions[key]["text"] for key in still]
                 + (["Cleared: " + conditions[key]["text"] for key in cleared] if settings["events"]["cleared"] else []))
        results: dict = {}
        if lines:
            name = capnet.network(env).name or "ASRPlus"
            count = len(new) + len(events)
            title = (f"{name}: {count} new alert{'s' if count != 1 else ''}" if count
                     else f"{name}: alert update")
            urgent = any(conditions[key]["urgent"] for key in new)
            results = _send_all(env, settings, state, title, lines, urgent)
            _record(state, now, title, lines, results)
        delivered = not lines or any(not error for error in results.values())
        if delivered:
            for key in new + still:
                conditions[key] |= {"notified": True, "sent": now}
            for key in cleared:
                del conditions[key]
    return {"ok": True, "sent": len(lines) if delivered else 0, "quiet": quiet,
            "failed": sorted(name for name, error in results.items() if error)}


# ---------------------------------------------------------------- page

def _masked(channel: dict) -> dict:
    view = {key: value for key, value in channel.items() if key not in SECRET_FIELDS[channel["type"]]}
    for name in SECRET_FIELDS[channel["type"]]:
        view[name + "Set"] = bool(channel.get(name))
    if channel["type"] in {"discord", "slack"} and channel.get("url"):
        view["urlHost"] = urllib.parse.urlsplit(channel["url"]).hostname or ""
    return view


def overview(env: capnet.Env) -> dict:
    settings = load(env)
    folder = env.path(STATE_DIR)
    stored = capacity._read_json(folder / "state.json")
    stored = stored if isinstance(stored, dict) else {}
    results = stored.get("channels") if isinstance(stored.get("channels"), dict) else {}
    channels = []
    for channel in settings["channels"]:
        last = results.get(channel["id"]) if isinstance(results.get(channel["id"]), dict) else {}
        channels.append(_masked(channel) | {"lastAt": last.get("at") if type(last.get("at")) is int else None,
                                            "lastError": str(last.get("error") or "")[:200]})
    try:
        active, _ = problems(env, settings | {"events": {name: True for name in EVENTS}})
    except (capacity.CapacityError, OSError, ValueError):
        active = {}
    history = [item for item in (stored.get("history") or []) if isinstance(item, dict)][:HISTORY]
    sent = stored.get("reports") if isinstance(stored.get("reports"), dict) else {}
    return {"ok": True, "reports": settings["reports"],
            "drift": settings["drift"], "driftSuggested": drift.SUGGESTED,
            "reportState": {key: str(sent.get(key) or "")[:20] for key in ("lastDaily", "lastWeekly")},
            "on": settings["on"], "events": settings["events"], "eventNames": EVENTS,
            "thresholds": settings["thresholds"],
            "thresholdRange": {name: [low, high] for name, (_, low, high) in THRESHOLDS.items()},
            "quiet": settings["quiet"], "quietNow": quiet_now(settings, env.clock()),
            "types": TYPES, "channels": channels, "maxChannels": MAX_CHANNELS,
            "active": sorted(item["text"] for item in active.values()), "history": history}


__all__ = ["AlertsError", "accept_drift", "check", "load", "overview", "problems", "quiet_now", "report_channels", "save",
           "send_one", "test"]
