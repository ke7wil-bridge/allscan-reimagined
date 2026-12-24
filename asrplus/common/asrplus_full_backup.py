#!/usr/bin/env python3
"""Optional automatic FULL node backups with restic (off by default).

Settings backups (asrplus_settings_backup.py) are small and always local. This
is the bigger, separate, optional job: restic makes an encrypted, de-duplicated
copy of the whole node (minus volatile system folders) in a repository on a
destination the administrator chooses: a folder or USB drive, an SFTP server,
S3-compatible storage, or an rclone remote.

restic and rclone are optional tools that are only detected here. ASRPlus never
installs them; without restic the page and status say so in plain English.

It is a separate service on its own schedule. It never changes, prunes or
waits for the local settings backups, and its failures only change its own
status (the network master turns them into the existing backup alerts).

Secrets: the repository password is generated on this node and kept root-only
(0600) in the backup state directory. Storage keys use the same root-only
destination handling as asrplus_backup_destination. Secrets reach restic only
through environment variables or a root-only file, never a command line, and
are never logged or put in status files, reports or web answers.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess

import asrplus_backup_destination as dest
import asrplus_settings_backup as backup

CONFIG_NAME = "full-backup.json"          # root-only; may hold storage keys
STATE_NAME = "full-backup-state.json"     # root-only; run bookkeeping
LOCK_NAME = "full-backup.lock"
PASSWORD_NAME = "full-restic-password"    # root-only; restic repository password
KEY_NAME = "full-sftp-key"                # root-only; this node's SFTP key for full backups
KNOWN_NAME = "full-known-hosts"
CACHE_NAME = "full-cache"
RCLONE_NAME = "rclone.conf"               # root-owned rclone remotes, put there by the administrator
STATUS_NAME = "full.json"                 # public status directory; no secrets
# Everything named full-* in the state directory is also excluded from the backup itself.
STATE_EXCLUDE = "/var/lib/asrplus-settings-backup/full-*"
TYPES = dest.TYPES
BIN_DIRS = ("/usr/bin", "/usr/local/bin", "/bin")
VOLATILE = ("proc", "sys", "dev", "run", "tmp", "var/tmp", "var/cache")
EXCLUDES = (*("/" + name for name in VOLATILE), "/var/lib/apt/lists",
            "/mnt", "/media", "/srv", "/lost+found", "/swapfile", "/var/log/journal", STATE_EXCLUDE)
MAX_ATTEMPTS = 4          # runs per node-local day; the 15-minute service tick paces them
RETRY_WAIT = 20 * 60      # seconds to wait after a failed run
BACKUP_TIMEOUT = 10 * 3600
STEP_TIMEOUT = 1800
DEFAULT_HOUR = 4
DEFAULT_KEEP = {"last": 3, "daily": 7, "weekly": 4}
KEEP_LIMITS = {"last": (0, 30), "daily": (0, 30), "weekly": (0, 26)}
RCLONE_REMOTE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")
STATES = ("off", "notinstalled", "waiting", "running", "ok", "failed")
MESSAGE = {
    "off": "Full backups are off.",
    "notinstalled": "restic is not installed on this node, so full backups cannot run. ASRPlus never installs it for you.",
    "waiting": "Waiting for the next scheduled full backup.",
    "running": "A full backup is running.",
    "ok": "Newest full backup saved.",
    "failed": "The last full backup failed. Local settings backups are not affected.",
}


class FullError(dest.DestinationError):
    """A plain-English, secret-free reason that is safe to show an administrator."""


def find_tool(name, bin_dirs=BIN_DIRS):
    for folder in bin_dirs:
        candidate = Path(folder) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def validate(request, old=None):
    """Normalize an administrator request; keep stored secrets when left blank."""
    old = old or {}
    if type(request) is not dict:
        raise FullError("Invalid full backup settings.")
    enabled = request.get("enabled")
    if type(enabled) is not bool:
        raise FullError("Invalid full backup settings.")
    kind = request.get("type")
    if not enabled and kind in (None, ""):
        return dict(old, enabled=False) if old.get("type") in TYPES else {"enabled": False}
    hour = request.get("hour", old.get("hour", DEFAULT_HOUR))
    if type(hour) is not int or not 0 <= hour <= 23:
        raise FullError("Choose an hour from 0 to 23 (node local time).")
    keep = request.get("keep", old.get("keep", DEFAULT_KEEP))
    if type(keep) is not dict or set(keep) != set(DEFAULT_KEEP):
        raise FullError("Invalid full backup retention.")
    for name, (low, high) in KEEP_LIMITS.items():
        if type(keep[name]) is not int or not low <= keep[name] <= high:
            raise FullError(f"Keep between {low} and {high} {name} backups.")
    if not any(keep.values()):
        raise FullError("Keep at least one full backup.")
    common = {"enabled": enabled, "hour": hour, "keep": {name: keep[name] for name in DEFAULT_KEEP}}
    if kind == "rclone":
        remote, folder = request.get("remote"), request.get("path", "")
        if not isinstance(remote, str) or not RCLONE_REMOTE.fullmatch(remote):
            raise FullError("Enter the rclone remote name exactly as it appears in the rclone configuration.")
        folder = "asrplus-full" if folder in (None, "") else folder
        if not dest.safe_dir(folder, absolute=False):
            raise FullError("Enter a simple folder name on the rclone remote, for example asrplus-full.")
        return common | {"type": kind, "remote": remote, "path": folder.strip("/")}
    old_part = old if old.get("type") == kind else {}
    try:
        part = dest.validate(dict(request, enabled=True), old_part)
    except dest.DestinationError as error:
        raise FullError(str(error)) from None
    part.pop("enabled", None)
    return common | part


def project_status(value):
    """Bounded, secret-free projection used by the page, member reports and alerts."""
    if not isinstance(value, dict):
        value = {}
    state = value.get("state") if value.get("state") in STATES else "off"
    stamp = lambda name: (value.get(name) if isinstance(value.get(name), str)
                          and re.fullmatch(r"[0-9T:+.Z-]{10,40}", value[name]) else "")
    hour = value.get("hour") if type(value.get("hour")) is int and 0 <= value["hour"] <= 23 else DEFAULT_HOUR
    message = value.get("message") if isinstance(value.get("message"), str) and state in ("failed", "ok", "notinstalled") else ""
    return {"state": state, "type": value.get("type") if value.get("type") in TYPES else "",
            "enabled": value.get("enabled") is True and state != "off", "hour": hour,
            "message": message[:200] if message else MESSAGE[state],
            "checkedUtc": stamp("checkedUtc"), "lastOkUtc": stamp("lastOkUtc"), "sinceUtc": stamp("sinceUtc"),
            "checkedLocal": backup.safe_local_stamp(value.get("checkedLocal")),
            "lastOkLocal": backup.safe_local_stamp(value.get("lastOkLocal")),
            "zone": backup.safe_zone(value.get("zone"))}


def read_status(path):
    """Read a node's public full-backup status without following links."""
    try:
        raw = backup.optional(Path(path), limit=65536, owner=os.geteuid())
        return project_status(json.loads(raw) if raw else {})
    except (OSError, ValueError):
        return project_status({"state": "failed"})


def explain(text, kind):
    """Map restic/ssh/rclone error text to a plain, secret-free sentence."""
    text = (text or "").lower()
    rules = (
        (("wrong password", "no key could be found"),
         "The backup location already holds a repository with a different password than this node's."),
        (("host key verification failed", "remote host identification has changed"),
         "The SFTP server's identity is unknown or changed. Run Test destination to confirm it."),
        (("permission denied (publickey", "permission denied, please try again"),
         "The SFTP server refused this node's key. Add the key shown on this page to the server."),
        (("could not resolve", "connection refused", "timed out", "no route", "network is unreachable",
          "dial tcp", "i/o timeout"), "Could not reach the backup destination."),
        (("accessdenied", "access denied", "invalidaccesskeyid", "signaturedoesnotmatch", "forbidden"),
         "The storage service refused the key ID or secret key."),
        (("nosuchbucket", "bucket does not exist"), "The storage service could not find that bucket."),
        (("no space left", "quota"), "The backup destination is full."),
        (("repository is already locked", "unable to create lock"),
         "The backup repository is locked by another run; it will try again."),
        (("permission denied",), "ASRPlus cannot write to the backup destination."),
    )
    for words, message in rules:
        if any(word in text for word in words):
            return message
    return "The full backup could not be completed."


class FullBackup:
    def __init__(self, state=backup.STATE, status_dir=backup.STATUS.parent, owner=None, zone=None,
                 runner=subprocess.run, root=Path("/"), bin_dirs=BIN_DIRS, source="/", clock=None):
        self.state, self.status_path = Path(state), Path(status_dir) / STATUS_NAME
        self.owner = os.getuid() if owner is None else owner
        self.zone, self.runner, self.root = zone, runner, root
        self.bin_dirs, self.source = bin_dirs, source
        self.clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))

    # -- files ---------------------------------------------------------------
    def tz(self):
        return self.zone or backup.node_timezone()

    def setup(self):
        backup.Backup(self.root, self.state, self.status_path.with_name("status.json"), None,
                      owner=self.owner, zone=self.zone or dt.timezone.utc).setup()

    def read_private(self, name, limit=65536):
        raw = backup.optional(self.state / name, limit=limit, owner=self.owner, private=True)
        if raw is None:
            return {}
        value = json.loads(raw)
        if type(value) is not dict:
            raise ValueError("Invalid full backup file")
        return value

    def config(self):
        value = self.read_private(CONFIG_NAME)
        if not value:
            return {"enabled": False}
        try:
            return dict(validate(value, value), enabledUtc=value.get("enabledUtc", ""))
        except dest.DestinationError as error:
            raise ValueError("Stored full backup settings are invalid") from error

    def public_key(self):
        raw = backup.optional(self.state / (KEY_NAME + ".pub"), limit=1024, owner=self.owner)
        text = raw.decode("ascii", "replace").strip() if raw else ""
        return text if re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{40,120}( [A-Za-z0-9@._-]{0,64})?", text) else ""

    def ensure_key(self):
        if (self.state / KEY_NAME).exists() and self.public_key():
            backup.read_file(self.state / KEY_NAME, limit=4096, owner=self.owner, private=True)
            return
        tool = find_tool("ssh-keygen", self.bin_dirs)
        if not tool:
            raise FullError("This node has no ssh-keygen; SFTP backups need the OpenSSH client.")
        for name in (KEY_NAME, KEY_NAME + ".pub"):
            try:
                (self.state / name).unlink()
            except FileNotFoundError:
                pass
        result = self.runner([tool, "-q", "-t", "ed25519", "-N", "", "-C", "asrplus-full@" + dest.host_label(),
                              "-f", str(self.state / KEY_NAME)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
        if result.returncode != 0 or not self.public_key():
            raise FullError("Could not create the SFTP key on this node.")

    def ensure_password(self):
        path = self.state / PASSWORD_NAME
        if backup.optional(path, limit=4096, owner=self.owner, private=True):
            return
        # Created once, never replaced: replacing it would lock this node out of its own repository.
        backup.atomic(path, (secrets.token_urlsafe(48) + "\n").encode(), 0o600, new=True)

    def report(self, state, config, last_ok=None, detail=""):
        now = self.clock()
        zone = self.tz()
        value = {"state": state, "message": detail or MESSAGE[state], "enabled": config.get("enabled") is True,
                 "type": config.get("type", "") if config.get("enabled") else "",
                 "hour": config.get("hour", DEFAULT_HOUR),
                 "checkedUtc": now.isoformat(), "checkedLocal": backup.local_stamp(now, zone),
                 "zone": backup.safe_zone(now.astimezone(zone).tzname())}
        if config.get("enabledUtc"):
            value["sinceUtc"] = config["enabledUtc"]
        if last_ok:
            when = dt.datetime.fromisoformat(last_ok)
            value |= {"lastOkUtc": when.isoformat(), "lastOkLocal": backup.local_stamp(when, zone)}
        backup.atomic(self.status_path, backup.json_bytes(value), 0o644)
        return value

    # -- administrator actions -----------------------------------------------
    def installed(self, config=None):
        return {"restic": bool(find_tool("restic", self.bin_dirs)),
                "rclone": bool(find_tool("rclone", self.bin_dirs))}

    def view(self):
        self.setup()
        config = self.config()
        raw = backup.optional(self.status_path, limit=65536, owner=self.owner)
        status = project_status(json.loads(raw)) if raw else project_status({})
        public = dest.public_view({k: v for k, v in config.items() if k != "enabledUtc"})
        if config.get("type") == "sftp" and self.public_key():
            public["publicKey"] = self.public_key()
        public.setdefault("hour", DEFAULT_HOUR)
        public.setdefault("keep", dict(DEFAULT_KEEP))
        return {"full": public, "fullStatus": status, "tools": self.installed()}

    def save(self, request):
        self.setup()
        with self.lock(wait=False):   # never wait on a running backup (it can take hours)
            old = self.config()
            config = validate(request, old)
            if config["enabled"]:
                if config.get("type") == "sftp":
                    self.ensure_key()
                    if (old.get("type"), old.get("host"), old.get("port")) != ("sftp", config["host"], config["port"]):
                        try:
                            (self.state / KNOWN_NAME).unlink()
                        except FileNotFoundError:
                            pass
                self.ensure_password()
                same = {k: v for k, v in old.items() if k != "enabledUtc"} == config
                config["enabledUtc"] = old.get("enabledUtc") if old.get("enabled") and old.get("enabledUtc") else self.clock().isoformat()
                if not same:
                    # Do not start a surprise full backup the moment this is turned on:
                    # the first one runs at the next scheduled hour.
                    local = self.clock().astimezone(self.tz())
                    skip = local.date().isoformat() if local.hour >= config["hour"] else ""
                    backup.atomic(self.state / STATE_NAME, backup.json_bytes({"skipDate": skip}))
            else:
                config.pop("enabledUtc", None)
            backup.atomic(self.state / CONFIG_NAME, backup.json_bytes(config))
            if not config["enabled"]:
                self.report("off", config)
            else:
                self.report("waiting", config, (self.read_private(STATE_NAME) or {}).get("okUtc"))
        message = ("Full backup settings saved. The first backup runs at the next scheduled hour."
                   if config["enabled"] else "Full backups are off. Saved settings are kept for later.")
        return self.view() | {"message": message}

    def test(self):
        self.setup()
        config = self.config()
        if not config.get("enabled"):
            raise FullError("Turn on full backups and save first.")
        with self.lock(wait=False):
            created = self.ensure_repository(config, test=True)
        return self.view() | {"message": "Test passed. The backup location is ready"
                              + (" and a new encrypted repository was created." if created else ".")}

    # -- running ----------------------------------------------------------------
    def lock(self, wait):
        fd = os.open(self.state / LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != self.owner or info.st_nlink != 1 or info.st_mode & 0o077:
            os.close(fd)
            raise ValueError("Unsafe full backup lock")
        stream = os.fdopen(fd, "rb")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            stream.close()
            raise FullError("A full backup is running right now. Try again when it finishes.") from None
        return stream

    def environment(self, config):
        env = {"PATH": ":".join(self.bin_dirs), "HOME": str(self.state), "LANG": "C.UTF-8",
               "RESTIC_PASSWORD_FILE": str(self.state / PASSWORD_NAME),
               "RESTIC_CACHE_DIR": str(self.state / CACHE_NAME)}
        if config.get("type") == "s3":
            env |= {"AWS_ACCESS_KEY_ID": config["accessKey"], "AWS_SECRET_ACCESS_KEY": config["secretKey"],
                    "AWS_DEFAULT_REGION": config["region"]}
        if config.get("type") == "rclone":
            env["RCLONE_CONFIG"] = str(self.state / RCLONE_NAME)
        return env

    def repository(self, config, test=False):
        """(restic -r value, extra restic options). Credentials never appear here."""
        label, kind = dest.host_label(), config["type"]
        if kind == "folder":
            return f'{config["path"]}/{label}', []
        if kind == "s3":
            return f's3:{config["endpoint"]}/{config["bucket"]}/{config["prefix"]}/{label}', []
        if kind == "rclone":
            return f'rclone:{config["remote"]}:{config["path"]}/{label}', \
                ["-o", "rclone.program=" + find_tool("rclone", self.bin_dirs)]
        ssh = " ".join(["ssh", "-p", str(config["port"]), "-i", str(self.state / KEY_NAME), "-F", "/dev/null",
                        "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                        "-o", "UserKnownHostsFile=" + str(self.state / KNOWN_NAME),
                        "-o", "GlobalKnownHostsFile=/dev/null",
                        "-o", "StrictHostKeyChecking=" + ("accept-new" if test else "yes"),
                        f'{config["user"]}@{config["host"]}', "-s", "sftp"])
        return f'sftp:{config["user"]}@{config["host"]}:{config["directory"]}/{label}', ["-o", "sftp.command=" + ssh]

    def folder_ready(self, config):
        """Check the folder repository's parent without following symlinks."""
        path = Path(config["path"])
        if config.get("removable"):
            mounted = any(os.path.ismount(self.root / parent.relative_to("/")) for parent in [path, *path.parents]
                          if str(parent) not in ("/", *(root.rstrip("/") for root in dest.FOLDER_ROOTS)))
            if not mounted:
                raise FullError("The backup drive is not plugged in or not mounted.")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:]:
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    raise FullError("The destination folder does not exist.") from None
                except OSError:
                    raise FullError("The destination folder is not a plain folder.") from None
                os.close(fd)
                fd = child
        finally:
            os.close(fd)

    def run_tool(self, args, config, timeout, test=False):
        """Run restic; returns (exit code, stderr text kept only for classification)."""
        if config["type"] in dest.share.TYPES:
            try:
                with dest.share.mounted(config, root=self.root, owner=self.owner, runner=self.runner,
                                        bin_dirs=dest.share.BIN_DIRS) as folder:
                    return self.run_tool(args, folder, timeout, test)
            except dest.share.ShareError as error:
                raise FullError(str(error)) from None
        restic = find_tool("restic", self.bin_dirs)
        repo, extra = self.repository(config, test)
        command = [restic, "-r", repo, *extra, *args]
        try:
            result = self.runner(command, env=self.environment(config), stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise FullError("The full backup step took too long and was stopped.") from None
        return result.returncode, (result.stderr or b"")[-4000:].decode("utf-8", "replace")

    def ensure_repository(self, config, test=False):
        """Make sure a restic repository exists; returns True when one was just created."""
        if not find_tool("restic", self.bin_dirs):
            raise FullError(MESSAGE["notinstalled"])
        if config["type"] == "rclone":
            if not find_tool("rclone", self.bin_dirs):
                raise FullError("rclone is not installed on this node. ASRPlus never installs it for you.")
            remotes = backup.optional(self.state / RCLONE_NAME, limit=1024 * 1024, owner=self.owner, private=True)
            if remotes is None or f'[{config["remote"]}]'.encode() not in remotes:
                raise FullError("That rclone remote was not found. Put it in /var/lib/asrplus-settings-backup/rclone.conf (root only).")
        if config["type"] == "folder":
            self.folder_ready(config)
        if config["type"] == "sftp" and not self.public_key():
            raise FullError("Save the SFTP settings again to create this node's key.")
        self.ensure_password()
        code, err = self.run_tool(["cat", "config"], config, STEP_TIMEOUT, test)
        if code == 0:
            return False
        code, err2 = self.run_tool(["init", "--quiet"], config, STEP_TIMEOUT, test)
        if code != 0:
            # "Already initialized" with a failed first step means the password or the destination is wrong.
            raise FullError(explain(err + "\n" + err2, config["type"]))
        return True

    def backup_once(self, config):
        """Create the snapshot, then apply retention. Returns a note ('' when clean)."""
        self.ensure_repository(config)
        args = ["backup", "--quiet", "--one-file-system", "--exclude-caches", "--tag", "asrplus-full",
                "--host", dest.host_label()]
        for item in EXCLUDES:
            args += ["--exclude", item]
        code, err = self.run_tool(args + [self.source], config, BACKUP_TIMEOUT)
        note = ""
        if code == 3:
            note = " Some files changed or could not be read."
        elif code != 0:
            raise FullError(explain(err, config["type"]))
        keep = config["keep"]
        forget = ["forget", "--quiet", "--prune", "--tag", "asrplus-full"]
        for flag, name in (("--keep-last", "last"), ("--keep-daily", "daily"), ("--keep-weekly", "weekly")):
            if keep[name]:
                forget += [flag, str(keep[name])]
        try:
            code, _ = self.run_tool(forget, config, BACKUP_TIMEOUT)
        except FullError:
            code = 1
        if code != 0:
            note += " Old backups could not be cleaned up yet."
        return note

    def run(self):
        """One scheduled tick: back up once per node-local day, bounded retries. Never raises."""
        try:
            self.setup()
            config = self.config()
            if not config.get("enabled"):
                return self.report("off", config)
            try:
                guard = self.lock(wait=False)
            except FullError:
                return self.report("running", config, self.read_private(STATE_NAME).get("okUtc"))
            with guard:
                return self.tick(config, backup.take_now(self.state, "full", self.owner, self.clock()))
        except (OSError, ValueError, subprocess.SubprocessError):
            try:
                return self.report("failed", {"enabled": True}, detail="The full backup could not be started.")
            except (OSError, ValueError):
                return {"state": "failed"}

    def hold(self, record, config, local, now, last_ok):
        """Why a scheduled (not requested) run must not start yet: a report, or None."""
        today = local.date().isoformat()
        if record.get("okDate") == today:
            return self.report("ok", config, last_ok, record.get("note") and ("Newest full backup saved." + record["note"]) or "")
        if local.hour < config["hour"] or record.get("skipDate") == today:
            return self.report("waiting", config, last_ok)
        if record.get("date") == today and (
                record["attempts"] >= MAX_ATTEMPTS
                or (record.get("failedUtc")
                    and (now - dt.datetime.fromisoformat(record["failedUtc"])).total_seconds() < RETRY_WAIT)):
            return self.report("failed", config, last_ok, record.get("error", ""))
        return None

    def tick(self, config, forced=False):
        """One service run. `forced` is an administrator's "Back up now" request: it ignores
        the schedule, the once-a-day rule and the retry limits, but not a missing restic."""
        record = self.read_private(STATE_NAME)
        now = self.clock()
        local = now.astimezone(self.tz())
        today = local.date().isoformat()
        last_ok = record.get("okUtc")
        if not find_tool("restic", self.bin_dirs):
            return self.report("notinstalled", config, last_ok)
        if config.get("type") == "rclone" and not find_tool("rclone", self.bin_dirs):
            return self.report("notinstalled", config, last_ok,
                               "rclone is not installed on this node, so full backups cannot run. ASRPlus never installs it for you.")
        if record.get("date") != today:
            record = {k: v for k, v in record.items() if k in ("okDate", "okUtc", "note", "skipDate")} | {"date": today, "attempts": 0}
        held = None if forced else self.hold(record, config, local, now, last_ok)
        if held:
            return held
        record["attempts"] += 0 if forced else 1
        backup.atomic(self.state / STATE_NAME, backup.json_bytes(record))
        self.report("running", config, last_ok)
        try:
            note = self.backup_once(config)
        except FullError as problem:
            error = str(problem)
        except (OSError, ValueError, subprocess.SubprocessError):
            error = MESSAGE["failed"]
        else:
            done = self.clock()
            record |= {"okDate": today, "okUtc": done.isoformat(), "note": note}
            record.pop("error", None)
            record.pop("failedUtc", None)
            backup.atomic(self.state / STATE_NAME, backup.json_bytes(record))
            return self.report("ok", config, record["okUtc"], "Newest full backup saved." + note if note else "")
        record |= {"error": error[:200], "failedUtc": self.clock().isoformat()}
        backup.atomic(self.state / STATE_NAME, backup.json_bytes(record))
        return self.report("failed", config, last_ok, error)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["run", "status"])
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run this utility as root.")
    full = FullBackup(owner=0)
    result = full.run() if args.command == "run" else read_status(full.status_path)
    print(json.dumps(project_status(result), indent=2))
    return 0   # a failed full backup is reported in status; never mark the unit failed


if __name__ == "__main__":
    raise SystemExit(main())
