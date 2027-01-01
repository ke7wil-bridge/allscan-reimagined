#!/usr/bin/env python3
"""Local encrypted settings snapshots; restore lives in asrplus_settings_restore."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
from zoneinfo import ZoneInfo

STATE = Path("/var/lib/asrplus-settings-backup")
STATUS = Path("/var/lib/asrplus-settings-backup-status/status.json")
# `python3 -I` (the timer, the documented diagnostics) leaves out the script's own folder, so
# the sibling restore module could not be imported and verify/restore always reported failure.
HERE = str(Path(__file__).resolve().parent)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
# ASR's own helper first. A Docker node has no ASR on the host, so the last entry is the copy of the
# same helper that the ASRPlus package installs (root-owned, covered by the package digest).
ASR_HELPERS = (Path("/opt/allscan-reimagined/current/scripts/asr-config-export.py"),
               Path("/opt/asr-source/scripts/asr-config-export.py"),
               Path("/usr/local/lib/asrplus/asr-config-export.py"))
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 12 * 1024 * 1024
MAX_FILES = 300
MAX_ARCHIVE = 20 * 1024 * 1024
NAME = re.compile(r"\d{8}T\d{12}Z-[a-f0-9]{8}\.asrplus")
CONF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,100}\.conf")
ASR = ("config.json", "secrets.json", "station-map-cache.json")
PLUS = ("policy.json", "policy.last-good.json", "alerts.json", "update-manager.json",
        "update-runner.json", "reviewed-update-capabilities.json", "role")
EXTRA = ("etc/allscan-reimagined/asrplus-network.json", "etc/asrplus-agent.json")
MESSAGE = {
    "off": "Automatic settings backups are off.",
    "waiting": "Automatic settings backups are on; waiting for the first backup.",
    "saved": "Settings backup saved and verified.",
    "failed": "Settings backup failed. Check the local backup utility; a new copy was not confirmed.",
}
def node_timezone():
    # Read the node's actual zone (including historical DST), not the browser's.
    with open("/etc/localtime", "rb") as stream:
        return ZoneInfo.from_file(stream)


def local_stamp(value, zone):
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")


def safe_local_stamp(value):
    return value if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2} [A-Za-z0-9+:-]{1,12}", value) else ""


def safe_zone(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9+:-]{1,12}", value) else ""
RETRY_MINUTES = (0, 15, 30, 45)


def checked_dir(path: Path, owner: int, private=False):
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != owner or s.st_mode & (0o077 if private else 0o022):
        raise ValueError("Unsafe backup directory")


def read_file(path: Path, limit=MAX_FILE, owner=None, private=False):
    # Open each component without following links, including intermediate dirs.
    if not path.is_absolute():
        raise ValueError("Expected absolute path")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        child = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            a = os.fstat(child)
            if (not stat.S_ISREG(a.st_mode) or a.st_nlink != 1 or a.st_size > limit
                    or (owner is not None and a.st_uid != owner)
                    or (private and a.st_mode & 0o077)):
                raise ValueError("Unsafe or oversized settings file")
            with os.fdopen(os.dup(child), "rb") as stream:
                data = stream.read(limit + 1)
            b = os.fstat(child)
            if len(data) > limit or (a.st_size, a.st_mtime_ns, a.st_ctime_ns) != (b.st_size, b.st_mtime_ns, b.st_ctime_ns):
                raise ValueError("Settings changed while reading")
            return data
        finally:
            os.close(child)
    finally:
        os.close(fd)


def optional(path, **kwargs):
    try:
        return read_file(path, **kwargs)
    except FileNotFoundError:
        return None


def atomic(path, data, mode=0o600, *, new=False):
    fd, tmp = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if new:
            os.link(tmp, path, follow_symlinks=False)
            os.unlink(tmp)
        else:
            os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


# "Back up now": the administrator helper (root) leaves one small request file in the
# root-only state directory and starts the existing service. The service consumes the
# request and runs outside its schedule. No other privilege is involved.
NOW_FILES = {"settings": "backup-now-settings.json", "full": "full-backup-now.json"}
NOW_LAST = "backup-now-last.json"
NOW_FRESH = 1800    # seconds a request stays valid if the service never picks it up
NOW_GAP = 600       # at least this long between requests of the same kind


class NowError(ValueError):
    """A plain-English, secret-free reason that is safe to show an administrator."""


def _now_record(state, owner, name):
    raw = optional(state / name, limit=4096, owner=owner, private=True)
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        value = {}
    return value if type(value) is dict else {}


def _now_age(value, now):
    try:
        return (now - datetime.fromisoformat(value)).total_seconds()
    except (TypeError, ValueError):
        return None


def request_now(state, kind, owner, now=None):
    """Record one run-now request, rate limited per kind. Raises NowError."""
    now = now or datetime.now(timezone.utc)
    last = _now_record(state, owner, NOW_LAST)
    age = _now_age(last.get(kind), now)
    if age is not None and 0 <= age < NOW_GAP:
        raise NowError("A backup was just requested. Wait a few minutes before asking again.")
    pending = _now_age(_now_record(state, owner, NOW_FILES[kind]).get("requestedUtc"), now)
    if pending is not None and 0 <= pending < NOW_FRESH:
        raise NowError("A backup is already queued.")
    atomic(state / NOW_FILES[kind], json_bytes({"requestedUtc": now.isoformat()}))
    atomic(state / NOW_LAST, json_bytes(last | {kind: now.isoformat()}))


def cancel_now(state, kind, owner):
    """Withdraw a request that could not be started, so the rate limit does not punish it."""
    try:
        (state / NOW_FILES[kind]).unlink()
    except FileNotFoundError:
        pass
    last = _now_record(state, owner, NOW_LAST)
    last.pop(kind, None)
    atomic(state / NOW_LAST, json_bytes(last))


def take_now(state, kind, owner, now=None):
    """Consume a run-now request; True only for a fresh one."""
    now = now or datetime.now(timezone.utc)
    path = state / NOW_FILES[kind]
    try:
        age = _now_age(_now_record(state, owner, NOW_FILES[kind]).get("requestedUtc"), now)
        path.unlink()
    except FileNotFoundError:
        return False
    return age is not None and -300 <= age < NOW_FRESH


def validate_settings(value):
    if type(value) is dict and set(value) == {"enabled", "keep"}:
        value = value | {"hour": 3}
    if (type(value) is not dict or set(value) != {"enabled", "keep", "hour"}
            or type(value["enabled"]) is not bool or type(value["keep"]) is not int
            or type(value["hour"]) is not int or not 1 <= value["keep"] <= 30
            or not 0 <= value["hour"] <= 23):
        raise ValueError("Invalid backup settings")
    return value


def allowed(name):
    if name in EXTRA or name in {"etc/allscan-reimagined/" + item for item in ASR}:
        return True
    if name in {"etc/asrplus/" + item for item in PLUS}:
        return True
    parts = name.split("/")
    return (len(parts) in (3, 4) and parts[:2] == ["etc", "asterisk"]
            and (len(parts) == 3 or parts[2] == "custom") and CONF.fullmatch(parts[-1]) is not None)


class MappedRoot:
    """Where a Docker node keeps the settings that a native node keeps under /etc.

    Archives always name files the native way (etc/asterisk/..., etc/allscan-reimagined/...), so a
    copy made on a Docker node restores on a native node and the other way round. Only the host
    folder behind two of those prefixes differs. Everything else (etc/asrplus, machine-id) is the
    host's own file."""

    def __init__(self, mapping, base=Path("/")):
        self.mapping, self.base = dict(mapping), Path(base)

    def base_for(self, name):
        name = str(name)
        for prefix, target in self.mapping.items():
            if name == prefix or name.startswith(prefix + "/"):
                return Path(target), Path(prefix)
        return self.base, Path(".")

    def __truediv__(self, name):
        target, prefix = self.base_for(name)
        return target / Path(str(name)).relative_to(prefix)

    def __str__(self):
        return str(self.base)


def node_root(root=Path("/")):
    """Path("/") on a native node; a MappedRoot on a Docker node, from ASR's own root-owned
    Docker profile. Any other root (tests, staged restores) is returned unchanged."""
    if str(root) != "/":
        return root
    import asrplus_runtime
    if not asrplus_runtime.docker_mode():
        return root
    profile = asrplus_runtime._safe_root_file(asrplus_runtime.PROFILE, 0)
    _web, _asterisk, config = asrplus_runtime.parse_profile(profile)
    try:
        folder = asrplus_runtime.host_folder(profile.get("asteriskConfig"))
    except asrplus_runtime.RuntimeUnavailable as error:
        raise ValueError("ASR's Docker profile has no usable settings folders") from error
    if folder.is_symlink() or not folder.is_dir() or config.is_symlink() or not config.is_dir():
        raise ValueError("ASR's Docker profile has no usable settings folders")
    return MappedRoot({"etc/asterisk": folder, "etc/allscan-reimagined": config}, root)


def collect(root, require_complete=True):
    # Explicit configuration scope, never whole directories of credentials/data.
    paths = [*EXTRA, *("etc/allscan-reimagined/" + n for n in ASR),
             *("etc/asrplus/" + n for n in PLUS)]
    for relative in ("etc/asterisk", "etc/asterisk/custom"):
        directory = root / relative
        try:
            info = directory.lstat()
        except FileNotFoundError:
            if relative.endswith("/custom"):
                continue
            raise
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Unexpected Asterisk config directory")
        for entry in directory.iterdir():
            if CONF.fullmatch(entry.name):
                paths.append(relative + "/" + entry.name)
    data = {}
    total = 0
    for name in sorted(paths):
        content = optional(root / name)
        if content is not None:
            total += len(content)
            if len(data) >= MAX_FILES or total > MAX_TOTAL:
                raise ValueError("Settings snapshot is too large")
            data[name] = content
    required = {"etc/asterisk/rpt.conf", "etc/allscan-reimagined/config.json"}
    if require_complete and (not required <= data.keys() or not any(name.startswith("etc/asrplus/") or name in EXTRA for name in data)):
        raise ValueError("Required settings are missing")
    return data


def payload(machine, timestamp, files):
    return json_bytes({"schema": 1, "kind": "asrplus-node-settings", "machine": machine,
                       "createdUtc": timestamp.isoformat(),
                       "files": {name: base64.b64encode(value).decode("ascii") for name, value in files.items()}})


def unpack(raw, machine):
    if len(raw) > MAX_ARCHIVE:
        raise ValueError("Invalid backup size")
    obj = json.loads(raw)
    if (type(obj) is not dict or set(obj) != {"schema", "kind", "machine", "createdUtc", "files"}
            or obj["schema"] != 1 or obj["kind"] != "asrplus-node-settings" or obj["machine"] != machine
            or not isinstance(obj["createdUtc"], str) or len(obj["createdUtc"]) > 40
            or type(obj["files"]) is not dict or len(obj["files"]) > MAX_FILES):
        raise ValueError("Not a backup of this node")
    datetime.fromisoformat(obj["createdUtc"])
    total = 0
    out = {}
    for name, value in obj["files"].items():
        if not allowed(name) or type(value) is not str or len(value) > (MAX_FILE + 2) // 3 * 4:
            raise ValueError("Invalid backup member")
        content = base64.b64decode(value, validate=True)
        total += len(content)
        if len(content) > MAX_FILE or total > MAX_TOTAL:
            raise ValueError("Invalid member size")
        out[name] = content
    return out


def load_asr_crypto():
    # ASR ships and maintains this authenticated encryption implementation.
    # Only import code from a recognized, root-owned installed release.
    for candidate in ASR_HELPERS:
        if not candidate.exists():
            continue
        path = candidate.resolve(strict=True)
        if not (path in ASR_HELPERS[1:] or
                (path.name == "asr-config-export.py" and path.parent.name == "scripts"
                 and path.parent.parent.parent == Path("/opt/allscan-reimagined/releases"))):
            raise ValueError("Unrecognized ASR backup helper")
        for part in (path, *path.parents):
            info = part.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or not (
                stat.S_ISREG(info.st_mode) if part == path else stat.S_ISDIR(info.st_mode)
            ):
                raise ValueError("Untrusted ASR backup helper")
        spec = importlib.util.spec_from_file_location("asr_settings_backup_crypto", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    raise ValueError("ASR encrypted backup support is not installed")


class Backup:
    def __init__(self, root, state, status, crypto, owner=None, zone=None):
        self.root, self.state, self.status_path, self.crypto = root, state, status, crypto
        self.owner = os.getuid() if owner is None else owner
        self.zone = zone if zone is not None else node_timezone()

    def setup(self):
        self.state.mkdir(mode=0o700, exist_ok=True)
        checked_dir(self.state, self.owner, private=True)
        try:
            self.status_path.parent.mkdir(mode=0o755)
        except FileExistsError:
            pass
        else:
            self.status_path.parent.chmod(0o755)
        checked_dir(self.status_path.parent, self.owner)

    def lock(self):
        fd = os.open(self.state / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != self.owner or s.st_nlink != 1 or s.st_mode & 0o077:
            os.close(fd)
            raise ValueError("Unsafe backup lock")
        stream = os.fdopen(fd, "rb")
        fcntl.flock(stream, fcntl.LOCK_EX)
        return stream

    def settings(self):
        raw = optional(self.state / "settings.json", owner=self.owner, private=True)
        return {"enabled": False, "keep": 7, "hour": 3} if raw is None else validate_settings(json.loads(raw))

    def archives(self):
        result = []
        for path in self.state.iterdir():
            if not NAME.fullmatch(path.name):
                continue
            s = path.lstat()
            if not stat.S_ISREG(s.st_mode) or s.st_uid != self.owner or s.st_nlink != 1 or s.st_mode & 0o077:
                raise ValueError("Unsafe existing backup")
            result.append(path)
        return sorted(result, reverse=True)

    def key(self, create=False):
        path = self.state / "encryption.key"
        raw = optional(path, limit=128, owner=self.owner, private=True)
        if raw is None and create and not self.archives():
            raw = secrets.token_urlsafe(48).encode()
            atomic(path, raw)
        if raw is None or not re.fullmatch(rb"[A-Za-z0-9_-]{64}", raw):
            raise ValueError("Local backup encryption key unavailable")
        return raw

    def machine(self):
        raw = read_file(self.root / "etc/machine-id", limit=128).strip()
        if not re.fullmatch(rb"[a-f0-9]{32}", raw):
            raise ValueError("Invalid machine identity")
        return raw.decode()

    def report(self, state, settings, copies):
        checked = datetime.now(timezone.utc)
        zone = checked.astimezone(self.zone).tzname()
        value = {"state": state, "message": MESSAGE[state], "enabled": settings["enabled"],
                 "keep": settings["keep"], "hour": settings["hour"],
                 "schedule": f"{settings['hour']:02d}:00 node local time",
                 "copies": [p.name for p in copies],
                 "checkedUtc": checked.isoformat(), "checkedLocal": local_stamp(checked, self.zone),
                 "zone": safe_zone(zone)}
        if copies:
            latest = datetime.strptime(copies[0].name[:21], "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc)
            value["latestUtc"] = latest.isoformat()
            value["latestLocal"] = local_stamp(latest, self.zone)
        try:
            import asrplus_settings_restore
            value.update(asrplus_settings_restore.read_results(self.status_path))
        except ImportError:
            pass
        atomic(self.status_path, json_bytes(value), 0o644)
        return value

    def configure(self, enabled, keep=None, hour=None):
        self.setup()
        with self.lock():
            old = self.settings()
            settings = validate_settings({"enabled": enabled,
                                          "keep": old["keep"] if keep is None else keep,
                                          "hour": old["hour"] if hour is None else hour})
            if enabled:
                self.crypto.encryption_backend()
                self.key(create=True)
            atomic(self.state / "settings.json", json_bytes(settings))
            return self.report("waiting" if enabled else "off", settings, self.archives())

    def decode(self, path):
        encrypted = read_file(path, limit=MAX_ARCHIVE, owner=self.owner, private=True)
        raw, authenticated = self.crypto.decrypt_archive(encrypted, self.key())
        if not authenticated:
            raise ValueError("Expected authenticated encryption")
        return unpack(raw, self.machine())

    def run(self, now=None, force=False):
        self.setup()
        with self.lock():
            settings = self.settings()
            copies = self.archives()
            if not settings["enabled"]:
                return self.report("off", settings, copies)
            now = now or datetime.now(timezone.utc)
            try:
                now = now.astimezone(timezone.utc)
                local = now.astimezone(self.zone)
                day = local.date()
                # A spring-forward gap can remove the requested hour. Use the
                # first corresponding hour after the jump; repeated hours
                # are deduplicated by the local date of the UTC archive.
                wanted = local.replace(hour=settings["hour"], minute=0, second=0, microsecond=0, fold=0)
                resolved = wanted.astimezone(timezone.utc).astimezone(self.zone)
                hour = resolved.hour if resolved.date() == day else settings["hour"]
                if not force and (local.hour != hour or local.minute not in RETRY_MINUTES):
                    previous = optional(self.status_path, limit=65536, owner=self.owner)
                    try:
                        held = json.loads(previous) if previous is not None else {}
                    except ValueError:
                        held = {}
                    state = held.get("state") if (held.get("enabled") is True
                        and held.get("keep") == settings["keep"] and held.get("hour", 3) == settings["hour"]
                        and held.get("state") in {"waiting", "saved", "failed"}) else ("saved" if copies else "waiting")
                    return self.report(state, settings, copies)
                last = (datetime.strptime(copies[0].name[:21], "%Y%m%dT%H%M%S%f").replace(tzinfo=timezone.utc)
                        if copies else None)
                if last and last > now:
                    raise ValueError("Clock precedes the latest backup")
                # Once per node-local date, including during a repeated DST hour.
                if last and last.astimezone(self.zone).date() == day and not force:
                    self.decode(copies[0])
                else:
                    files = collect(self.root)
                    if collect(self.root) != files:
                        raise ValueError("Settings changed during capture")
                    raw = payload(self.machine(), now, files)
                    encrypted = self.crypto.encrypt_archive(raw, self.key())
                    if len(encrypted) > MAX_ARCHIVE:
                        raise ValueError("Encrypted backup too large")
                    # Authentication and round-trip validation before any write or pruning.
                    decrypted, authenticated = self.crypto.decrypt_archive(encrypted, self.key())
                    if not authenticated or unpack(decrypted, self.machine()) != files:
                        raise ValueError("Backup verification failed")
                    path = self.state / (now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + secrets.token_hex(4) + ".asrplus")
                    atomic(path, encrypted, new=True)
                    if self.decode(path) != files:
                        raise ValueError("Saved backup verification failed")
                    copies = self.archives()
                for path in copies[settings["keep"]:]:
                    path.unlink()
                return self.report("saved", settings, self.archives())
            except (OSError, ValueError, RuntimeError):
                return self.report("failed", settings, self.archives())

    def preview(self, name):
        if not NAME.fullmatch(name):
            raise ValueError("Choose a listed backup")
        checked_dir(self.state, self.owner, private=True)
        with self.lock():
            saved = self.decode(self.state / name)
            current = collect(self.root, require_complete=False)
            changes = []
            for path in sorted(saved.keys() | current.keys()):
                if path not in current:
                    action = "Would add"
                elif path not in saved:
                    action = "Not in backup; would leave alone"
                elif saved[path] != current[path]:
                    action = "Would replace"
                else:
                    action = "Unchanged"
                changes.append({"file": path, "change": action})
            return {"message": "Preview only. No settings were changed.",
                    "backup": name, "changes": changes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    enable = sub.add_parser("enable")
    enable.add_argument("--keep", type=int)
    enable.add_argument("--hour", type=int)
    sub.add_parser("disable")
    preview = sub.add_parser("preview")
    preview.add_argument("backup")
    sub.add_parser("verify")
    restore = sub.add_parser("restore")
    restore.add_argument("backup", nargs="?")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run this local settings backup utility as root.")
    try:
        # Status and off must remain available even when encryption support fails.
        if args.command == "verify":
            # The timer runs this after every backup check; with backups off there is nothing to
            # check, so stay quiet instead of failing on missing encryption support.
            quiet = Backup(node_root(), STATE, STATUS, None, owner=0)
            quiet.setup()
            if not quiet.settings()["enabled"]:
                return 0
        crypto = load_asr_crypto() if args.command in ("enable", "preview", "verify", "restore") else None
        manager = Backup(node_root(), STATE, STATUS, crypto, owner=0)
        if args.command == "run":
            manager.setup()
            if manager.settings()["enabled"]:
                try:
                    manager.crypto = load_asr_crypto()
                except (OSError, ValueError, ImportError):
                    with manager.lock():
                        print(json.dumps(manager.report("failed", manager.settings(), manager.archives())))
                    return 1
            result = manager.run(force=take_now(STATE, "settings", 0))
        elif args.command == "enable":
            result = manager.configure(True, args.keep, args.hour)
        elif args.command == "disable":
            result = manager.configure(False)
        elif args.command == "preview":
            result = manager.preview(args.backup)
        elif args.command in ("verify", "restore"):
            import asrplus_settings_restore as restoring
            result = (restoring.verify_latest(manager) if args.command == "verify"
                      else restoring.restore(manager, args.backup))
            print(json.dumps(result, indent=2))
            return 0 if result.get("ok") else 1
        else:
            raw = optional(STATUS, limit=65536, owner=0)
            result = json.loads(raw) if raw else {"state": "off", "message": MESSAGE["off"]}
        print(json.dumps(result, indent=2))
        return 1 if result.get("state") == "failed" else 0
    except (OSError, ValueError, RuntimeError, ImportError):
        print(json.dumps({"state": "failed", "message": MESSAGE["failed"]}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
