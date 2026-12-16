"""Bounded retry policy for the existing 03:00 Arizona encrypted backup.

Source candidate only. No timer is installed by this module.
"""
import contextlib
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
import uuid
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("America/Phoenix")
SLOT_NAMESPACE = uuid.UUID("f6701b87-1149-4c82-96e2-77e5d18d9a42")
WINDOWS = (0, 15, 30, 45)
NOTICE_STATES = frozenset({"attempting", "deferred", "retry_window_exhausted",
                           "review_required", "not_verified", "verified"})


def window(now):
    local = now.astimezone(ZONE)
    if local.hour != 3:
        return None
    for index, minute in enumerate(WINDOWS):
        if minute <= local.minute < minute + 5:
            return local.date().isoformat(), index
    return None


def reference_for(day):
    return uuid.uuid5(SLOT_NAMESPACE, "encrypted-source:" + day).hex


def secure(path, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
            or (not directory and info.st_nlink != 1)):
        raise RuntimeError("Unsafe scheduled maintenance state")


class Schedule:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = self.directory / "schedule.lock"
        self.state = self.directory / "scheduled-backup.json"

    def initialize(self):
        self.directory.mkdir(mode=0o700)
        fd = os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        self.save({"schema": 1, "day": "", "lastWindow": -1})

    @contextlib.contextmanager
    def guard(self):
        secure(self.directory, True)
        secure(self.lock)
        fd = os.open(self.lock, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def load(self):
        secure(self.state)
        if self.state.stat().st_size > 1024:
            raise RuntimeError("Oversized schedule state")
        data = json.loads(self.state.read_text())
        if (not isinstance(data, dict) or set(data) != {"schema", "day", "lastWindow"}
                or type(data["schema"]) is not int or data["schema"] != 1
                or not isinstance(data["day"], str) or type(data["lastWindow"]) is not int
                or data["lastWindow"] not in (-1, 0, 1, 2, 3)):
            raise RuntimeError("Invalid schedule state")
        if data["day"]:
            if dt.date.fromisoformat(data["day"]).isoformat() != data["day"] or data["lastWindow"] < 0:
                raise RuntimeError("Invalid schedule date")
        elif data["lastWindow"] != -1:
            raise RuntimeError("Invalid initial schedule")
        return data

    def save(self, data):
        fd, name = tempfile.mkstemp(prefix=".schedule-", dir=self.directory)
        try:
            with os.fdopen(fd, "w") as output:
                json.dump(data, output, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(name, self.state)
            directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def tick(self, now, mode, coordinator, adapters, blocked, supervise, notify=None):
        """Only original timer can authorize a slot; retries cannot create one.

        One deterministic operation identity per logical day. Retry only when
        there is no journal receipt (no admitted operation). A prepared,
        aborted, running or recovered receipt never causes a second worker
        start. The existing backup must be independently verified to succeed.
        """
        slot = window(now)
        if slot is None or mode not in ("scheduled", "retry"):
            return {"status": "outside_window"}
        day, index = slot
        if (mode == "scheduled") != (index == 0):
            return {"status": "outside_window"}
        with self.guard():
            data = self.load()
            if data["day"] > day:
                raise RuntimeError("Schedule clock moved backwards")
            if mode == "retry" and data["day"] != day:
                return {"status": "not_scheduled"}
            if data["day"] == day and data["lastWindow"] >= index:
                return {"status": "already_checked"}
            # Persist the bounded attempt window before looking at admission.
            self.save({"schema": 1, "day": day, "lastWindow": index})
            ref = reference_for(day)

            def finish(status, result=None):
                if notify is not None:
                    notify(day, status)
                return {"status": status} if result is None else result

            try:
                receipt = coordinator.receipt(adapters.request_id("backup", ref))
                if receipt is not None:
                    return finish("verified" if receipt["state"] == "succeeded" else "review_required")
                if coordinator.status()["state"] != "ready":
                    return finish("deferred" if index < 3 else "retry_window_exhausted")
                finish("attempting")
                result = supervise(coordinator, adapters, ref)
                if result.get("status") != "verified":
                    return finish("not_verified")
                return finish("verified", result)
            except blocked:
                # A racing host operation may have won admission. No worker
                # is replayed: the next tick checks the same durable receipt.
                return finish("deferred" if index < 3 else "retry_window_exhausted")
            except Exception:
                finish("not_verified")
                raise


NOTICE_FILES = frozenset({"scheduled-backup.json", "monitoring-copy.json", "monitoring-verify.json"})


def publish_notice(day, status, *, directory=Path("/var/lib/asr-maintenance-notify"), now=None,
                   filename="scheduled-backup.json"):
    """Root-only atomic projection; no secrets, free text or installation authority."""
    if os.geteuid() != 0:
        raise PermissionError("Root notification publisher required")
    for path in (directory, *directory.parents):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError("Unsafe notification directory")
    if filename not in NOTICE_FILES or status not in NOTICE_STATES or dt.date.fromisoformat(day).isoformat() != day:
        raise ValueError("Invalid backup notification")
    stamp = int(dt.datetime.now(dt.timezone.utc).timestamp()) if now is None else now
    if type(stamp) is not int or dt.datetime.fromtimestamp(stamp, ZONE).date().isoformat() != day:
        raise ValueError("Invalid backup notification time")
    fd, name = tempfile.mkstemp(prefix=".backup-", dir=directory)
    try:
        with os.fdopen(fd, "w") as output:
            os.fchmod(output.fileno(), 0o644)
            json.dump({"schema": 1, "day": day, "status": status, "observedEpoch": stamp}, output,
                      separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, directory / filename)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(name):
            os.unlink(name)
