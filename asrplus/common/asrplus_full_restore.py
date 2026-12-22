#!/usr/bin/env python3
"""Restore ASRPlus/ASR settings from a full (restic) backup snapshot (issue #327).

Optional and never automatic. An administrator lists the node's full-backup
snapshots, picks one, checks it (the snapshot's settings files are restored into
a private staging folder and compared with this node, changing nothing), then
confirms a restore.

Only the settings that the local settings backup already covers are ever read
from a snapshot: ASR config and secrets, ASRPlus policy and settings files, and
Asterisk *.conf files. Nothing else is restored, so the operating system, other
programs, keys, logs and data are never overwritten. A snapshot of the current
settings is saved to the same repository first (tag asrplus-prerestore, last
three kept), files are replaced one at a time keeping owner and mode, and every
changed file is put back if any step fails.

Same secret handling as asrplus_full_backup: the repository password stays in
its root-only file and storage keys reach restic only through the environment.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

import asrplus_full_backup as full
import asrplus_settings_backup as backup
import asrplus_settings_restore as restoring

STAGING = "full-restore-staging"      # full-* names are excluded from full backups
SNAPSHOT_TAG = "asrplus-full"
SAFETY_TAG = "asrplus-prerestore"
SAFETY_KEEP = 3
MAX_LISTED = 30
MAX_OUTPUT = 4 * 1024 * 1024
MAX_NAMES = 50
FULL_ID = re.compile(r"[0-9a-f]{64}")
SHORT_ID = re.compile(r"[0-9a-f]{12}")
# Exactly the settings scope of the local settings backup, as restic include patterns.
INCLUDES = (*("/" + name for name in backup.EXTRA),
            *("/etc/allscan-reimagined/" + name for name in backup.ASR),
            *("/etc/asrplus/" + name for name in backup.PLUS),
            "/etc/asterisk/*.conf", "/etc/asterisk/custom/*.conf")
NOTHING = "Nothing was changed."


class RestoreError(full.FullError):
    """A plain-English, secret-free reason that is safe to show an administrator."""


def parse_time(text):
    """restic writes nanoseconds and an offset; return an aware datetime or None."""
    if not isinstance(text, str) or len(text) > 48:
        return None
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    text = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return when if when.tzinfo else None


def drop_unsafe(tree):
    """Delete links and special files so nothing outside the staging folder can be reached."""
    for folder, dirs, files in os.walk(tree):
        for name in [*dirs, *files]:
            path = Path(folder) / name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                path.unlink()


class FullRestore:
    def __init__(self, job):
        self.job = job

    # -- plumbing -----------------------------------------------------------
    @contextlib.contextmanager
    def ready(self):
        """Lock out the backup service, then yield the saved destination config."""
        job = self.job
        job.setup()
        config = job.config()
        if not config.get("type"):
            raise RestoreError("Full backups have not been set up on this node, so there is nothing to restore from.")
        if not full.find_tool("restic", job.bin_dirs):
            raise RestoreError(full.MESSAGE["notinstalled"])
        if config["type"] == "rclone" and not full.find_tool("rclone", job.bin_dirs):
            raise RestoreError("rclone is not installed on this node. ASRPlus never installs it for you.")
        if not backup.optional(job.state / full.PASSWORD_NAME, limit=4096, owner=job.owner, private=True):
            raise RestoreError("This node has no full backup password saved, so it cannot open the backups. "
                               "Put the saved password back as root. " + NOTHING)
        if config["type"] == "folder":
            job.folder_ready(config)
        with job.lock(wait=False):
            yield config

    def capture(self, config, args, timeout=full.STEP_TIMEOUT):
        job = self.job
        repo, extra = job.repository(config)
        command = [full.find_tool("restic", job.bin_dirs), "-r", repo, *extra, *args]
        try:
            result = job.runner(command, env=job.environment(config), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            raise RestoreError("The restore step took too long and was stopped. " + NOTHING) from None
        return result.returncode, (result.stdout or b"")[:MAX_OUTPUT], (result.stderr or b"")[-4000:].decode("utf-8", "replace")

    def listing(self, config):
        code, out, err = self.capture(config, ["snapshots", "--json", "--tag", SNAPSHOT_TAG])
        if code != 0:
            raise RestoreError(full.explain(err, config["type"]))
        try:
            items = json.loads(out)
        except ValueError:
            raise RestoreError("The backup list could not be read.") from None
        found = []
        for item in items if type(items) is list else []:
            when = parse_time(item.get("time")) if type(item) is dict else None
            if when and isinstance(item.get("id"), str) and FULL_ID.fullmatch(item["id"]):
                found.append((when, item["id"]))
        found.sort(reverse=True)
        return found[:MAX_LISTED]

    def choose(self, config, short):
        if type(short) is not str or not SHORT_ID.fullmatch(short):
            raise RestoreError("Choose a backup from the list.")
        matches = [(when, snap) for when, snap in self.listing(config) if snap.startswith(short)]
        if len(matches) != 1:
            raise RestoreError("That backup is no longer in the list. Show the backups again.")
        return matches[0][1]

    def stage(self, config, snapshot):
        """Restore only the settings files into a fresh private folder; return {name: bytes}."""
        staging = self.job.state / STAGING
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(mode=0o700)
        args = ["restore", snapshot, "--target", str(staging)]
        for pattern in INCLUDES:
            args += ["--include", pattern]
        code, _, err = self.capture(config, args, full.BACKUP_TIMEOUT)
        if code != 0:
            raise RestoreError(full.explain(err, config["type"]) + " " + NOTHING)
        drop_unsafe(staging)
        try:
            files = backup.collect(staging, require_complete=False)
        except (OSError, ValueError):
            files = {}
        if not files:
            raise RestoreError("That backup holds none of this node's ASRPlus or ASR settings. " + NOTHING)
        return files

    def compare(self, files):
        root = self.job.root
        state = {"new": [], "changed": [], "same": []}
        try:
            for name, data in sorted(files.items()):
                current = backup.optional(restoring._safe_target(root, name))
                state["new" if current is None else ("same" if current == data else "changed")].append(name)
        except (OSError, ValueError):
            raise RestoreError("A settings file on this node is not a plain file, so nothing was restored. " + NOTHING) from None
        return state

    # -- administrator actions ---------------------------------------------------
    def snapshots(self):
        with self.ready() as config:
            return {"snapshots": [{"id": snap[:12], "label": backup.local_stamp(when, self.job.tz())}
                                  for when, snap in self.listing(config)]}

    def check(self, short):
        with self.ready() as config:
            snapshot = self.choose(config, short)
            try:
                state = self.compare(self.stage(config, snapshot))
            finally:
                shutil.rmtree(self.job.state / STAGING, ignore_errors=True)
        total = sum(len(names) for names in state.values())
        return {"message": f"This backup holds {total} settings files: {len(state['changed'])} differ from this node, "
                           f"{len(state['new'])} are missing here and {len(state['same'])} already match. "
                           "Only these settings would be restored, never the rest of the system. " + NOTHING,
                "changed": (state["changed"] + state["new"])[:MAX_NAMES]}

    def safety_snapshot(self, config, names):
        root = self.job.root
        existing = [str(root / name) for name in names if backup.optional(root / name) is not None]
        if not existing:
            return
        args = ["backup", "--quiet", "--tag", SAFETY_TAG, "--host", full.dest.host_label(), *existing]
        code, _, _ = self.capture(config, args, full.STEP_TIMEOUT)
        if code not in (0, 3):
            raise RestoreError("A safety snapshot of the current settings could not be saved first. " + NOTHING)
        with contextlib.suppress(RestoreError):   # cleaning up old safety snapshots is best effort
            self.capture(config, ["forget", "--quiet", "--prune", "--tag", SAFETY_TAG,
                                  "--keep-last", str(SAFETY_KEEP)], full.STEP_TIMEOUT)

    def write_all(self, files, names):
        """Replace the named files one at a time; on any failure put every one back."""
        root = self.job.root
        targets = {name: root / name for name in names}
        metas = {name: path.lstat() if path.exists() else None for name, path in targets.items()}
        previous = {name: backup.optional(path) for name, path in targets.items()}
        applied = []
        try:
            for name in names:
                restoring._put(targets[name], files[name], metas[name])
                applied.append(name)
            for name in names:
                if backup.read_file(targets[name]) != files[name]:
                    raise ValueError("Restored file does not match")
        except (OSError, ValueError):
            try:
                for name in reversed(applied):
                    restoring._put(targets[name], previous[name], metas[name])
                    if backup.optional(targets[name]) != previous[name]:
                        raise ValueError("Rollback mismatch")
            except (OSError, ValueError):
                raise RestoreError("The restore failed and some files may not be back as they were. "
                                   "A safety snapshot of the earlier settings is in the backup repository.") from None
            raise RestoreError("The restore failed. Your previous settings were put back.") from None

    def apply(self, short, confirm):
        if confirm is not True:
            raise RestoreError("Confirm the restore first. " + NOTHING)
        with self.ready() as config:
            snapshot = self.choose(config, short)
            try:
                files = self.stage(config, snapshot)
                state = self.compare(files)
                names = state["changed"] + state["new"]
                if names:
                    self.safety_snapshot(config, state["changed"])
                    self.write_all(files, names)
            finally:
                shutil.rmtree(self.job.state / STAGING, ignore_errors=True)
        if not names:
            return {"message": "This node's settings already match that backup. " + NOTHING, "restored": True, "files": 0}
        return {"message": f"Restored {len(names)} settings files. A safety snapshot of the earlier settings was saved first. "
                           "Services pick up some changes only when they next reload.",
                "restored": True, "files": len(names)}
