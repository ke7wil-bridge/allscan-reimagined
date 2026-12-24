#!/usr/bin/env python3
"""Optional off-node copy of the newest encrypted settings backup.

Copies the already-encrypted archive that asrplus_settings_backup.py made to
one destination the administrator chooses: a folder (another disk or a USB
drive mounted under /media, /mnt or /srv), an SFTP server, or S3-compatible
storage (Backblaze B2, Wasabi, AWS and similar). Off by default. Uses only the
Python standard library and the OpenSSH sftp client already on ASL3 nodes.

Credentials live in a root-only file inside the root-only backup directory.
They are never printed, logged, put on a command line, or returned to the web
page; status files hold only state, destination type and times.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
from urllib.parse import quote, urlsplit

import asrplus_backup_share as share
import asrplus_settings_backup as backup

CONFIG_NAME = "destination.json"           # root-only, holds credentials
STATE_NAME = "destination-state.json"      # root-only, upload bookkeeping
KEY_NAME = "destination-sftp-key"          # root-only SFTP key made on this node
KNOWN_NAME = "destination-known-hosts"     # SFTP server identity, pinned on first test
STATUS_NAME = "destination.json"           # in the public status directory, no secrets
TYPES = ("folder", "sftp", "s3", "smb", "nfs", "rclone")
RCLONE_NAME = "rclone.conf"                # root-owned rclone remotes, put there by the administrator
RCLONE_REMOTE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")
RCLONE_BIN_DIRS = ("/usr/bin", "/usr/local/bin", "/bin")
RCLONE_TIMEOUT = 300
FOLDER_ROOTS = ("/media/", "/mnt/", "/srv/")
MAX_ATTEMPTS = 6        # per backup copy; the 15-minute backup timer paces them
TRIES_PER_RUN = 2
SFTP_TIMEOUT = 120
HTTP_TIMEOUT = 60
MESSAGE = {
    "off": "Off-node copies are off.",
    "waiting": "Waiting for a local backup to copy.",
    "uploaded": "Newest backup copied off this node.",
    "failed": "Could not copy the newest backup off this node. The local backup is not affected.",
}
SAFE_DIR = re.compile(r"(?:/?[A-Za-z0-9_][A-Za-z0-9_.-]{0,63})(?:/[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}){0,7}")
HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*")
USER = re.compile(r"[a-z_][a-z0-9_.-]{0,31}")
REGION = re.compile(r"[a-z0-9-]{2,32}")
BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
ACCESS = re.compile(r"[A-Za-z0-9]{8,128}")
SECRET = re.compile(r"[A-Za-z0-9/+=_-]{16,128}")


class DestinationError(Exception):
    """A plain-English, secret-free reason that is safe to show an administrator."""


def host_label():
    label = re.sub(r"[^A-Za-z0-9_.-]", "-", socket.gethostname())[:63].strip(".-")
    return label or "node"


def _ip_literal(value):
    try:
        import ipaddress
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def safe_dir(value, *, absolute=None):
    if not isinstance(value, str) or not SAFE_DIR.fullmatch(value) or ".." in value.split("/"):
        return False
    return absolute is None or value.startswith("/") == absolute


def validate(request, old=None):
    """Normalize an administrator request; keep stored secrets when left blank."""
    old = old or {}
    if type(request) is not dict:
        raise DestinationError("Invalid destination settings.")
    enabled = request.get("enabled")
    if type(enabled) is not bool:
        raise DestinationError("Invalid destination settings.")
    kind = request.get("type")
    if not enabled and kind in (None, ""):
        return dict(old, enabled=False) if old.get("type") in TYPES else {"enabled": False}
    if kind not in TYPES:
        raise DestinationError("Choose where to copy backups: a folder or drive, a network share, an SFTP server, S3-compatible storage, or an rclone remote.")
    same = old.get("type") == kind
    text = lambda name, limit=256: request.get(name) if isinstance(request.get(name), str) and len(request.get(name)) <= limit else None
    if kind in share.TYPES:
        try:
            return share.validate(kind, dict(request, enabled=enabled), old if same else {})
        except share.ShareError as error:
            raise DestinationError(str(error)) from None
    if kind == "rclone":
        remote, folder = text("remote", 32), text("path") or ""
        if remote is None or not RCLONE_REMOTE.fullmatch(remote):
            raise DestinationError("Enter the rclone remote name exactly as it appears in the rclone configuration.")
        folder = folder or "asrplus"
        if not safe_dir(folder, absolute=False):
            raise DestinationError("Enter a simple folder name on the rclone remote, for example asrplus.")
        return {"enabled": enabled, "type": kind, "remote": remote, "path": folder.strip("/")}
    if kind == "folder":
        path = text("path")
        if (path is None or not safe_dir(path, absolute=True) or not path.startswith(FOLDER_ROOTS)
                or path.rstrip("/") in {root.rstrip("/") for root in FOLDER_ROOTS}):
            raise DestinationError("Enter a folder under /media, /mnt or /srv, for example /media/usb/asrplus.")
        removable = request.get("removable", False)
        if type(removable) is not bool:
            raise DestinationError("Invalid destination settings.")
        return {"enabled": enabled, "type": kind, "path": path.rstrip("/"), "removable": removable}
    if kind == "sftp":
        host, user, directory = text("host"), text("user", 32), text("directory")
        port = request.get("port", 22)
        if host is None or not (HOST.fullmatch(host) or _ip_literal(host)) or host.startswith("-"):
            raise DestinationError("Enter the SFTP server name or address.")
        if type(port) is not int or not 1 <= port <= 65535:
            raise DestinationError("Enter an SFTP port from 1 to 65535.")
        if user is None or not USER.fullmatch(user):
            raise DestinationError("Enter the SFTP user name (lowercase letters, numbers, - . _).")
        if directory is None or not safe_dir(directory):
            raise DestinationError("Enter the folder on the SFTP server, for example backups/asrplus.")
        return {"enabled": enabled, "type": kind, "host": host.lower(), "port": port,
                "user": user, "directory": directory.rstrip("/")}
    endpoint, region, bucket, prefix = text("endpoint"), text("region", 32), text("bucket", 63), text("prefix")
    parts = urlsplit(endpoint) if endpoint else None
    try:
        port = parts.port if parts else None
    except ValueError:
        parts = None
    if (parts is None or parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or not (HOST.fullmatch(parts.hostname) or _ip_literal(parts.hostname))):
        raise DestinationError("Enter the storage address starting with https://, for example https://s3.us-west-004.backblazeb2.com.")
    if region is None or not REGION.fullmatch(region):
        raise DestinationError("Enter the storage region, for example us-west-004 or us-east-1.")
    if bucket is None or not BUCKET.fullmatch(bucket) or ".." in bucket:
        raise DestinationError("Enter the bucket name.")
    if prefix in (None, ""):
        prefix = "asrplus"
    if not safe_dir(prefix, absolute=False):
        raise DestinationError("Enter a simple folder name inside the bucket, for example asrplus.")
    access, secret = text("accessKey", 128) or "", text("secretKey", 128) or ""
    if not access and same:
        access = old.get("accessKey", "")
    if not secret and same:
        secret = old.get("secretKey", "")
    if not ACCESS.fullmatch(access) or not SECRET.fullmatch(secret):
        raise DestinationError("Enter the storage key ID and secret key.")
    host = parts.hostname.lower() + (f":{port}" if port else "")
    return {"enabled": enabled, "type": kind, "endpoint": "https://" + host, "region": region,
            "bucket": bucket, "prefix": prefix.strip("/"), "accessKey": access, "secretKey": secret}


def public_view(config, public_key=""):
    """What the administrator page may see: never secrets."""
    view = {key: value for key, value in config.items() if key not in {"accessKey", "secretKey", "password"}}
    view.setdefault("enabled", False)
    if config.get("type") == "smb":
        view["passwordSaved"] = bool(config.get("password"))
    if config.get("type") == "s3":
        access = config.get("accessKey", "")
        view["accessKeyHint"] = ("…" + access[-4:]) if len(access) >= 8 else ""
        view["secretSaved"] = bool(config.get("secretKey"))
    if config.get("type") == "sftp" and public_key:
        view["publicKey"] = public_key
    return view


# --- AWS Signature Version 4 (S3) ---------------------------------------

def _hmac(key, text):
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def sigv4_headers(method, host, path, region, access, secret, payload_hash, when, extra=None):
    """Headers for a signed S3 request; path is already URI-encoded."""
    stamp = when.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": stamp}
    headers.update({key.lower(): value.strip() for key, value in (extra or {}).items()})
    names = sorted(headers)
    canonical = "\n".join([method, path, "", *(f"{name}:{headers[name]}" for name in names), "",
                           ";".join(names), payload_hash])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret).encode(), day), region), "s3"), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access}/{scope}, "
                                f"SignedHeaders={';'.join(names)}, Signature={signature}")
    return headers


class _wrapped:
    """Turn a share.mounted() context into one that reports DestinationError."""
    def __init__(self, inner):
        self.inner = inner

    def __enter__(self):
        try:
            return self.inner.__enter__()
        except share.ShareError as error:
            raise DestinationError(str(error)) from None

    def __exit__(self, *exc):
        return self.inner.__exit__(*exc)


class Destination:
    def __init__(self, state=backup.STATE, status_dir=backup.STATUS.parent, owner=None, zone=None,
                 runner=subprocess.run, connection=http.client.HTTPSConnection, root=Path("/")):
        self.state, self.status_path = Path(state), Path(status_dir) / STATUS_NAME
        self.owner = os.getuid() if owner is None else owner
        self.zone = zone
        self.runner, self.connection, self.root = runner, connection, root

    # -- files ---------------------------------------------------------------
    def manager(self):
        return backup.Backup(self.root, self.state, self.status_path.with_name("status.json"), None,
                             owner=self.owner, zone=self.zone or dt.timezone.utc)

    def setup(self):
        self.manager().setup()

    def read_private(self, name, limit=65536):
        raw = backup.optional(self.state / name, limit=limit, owner=self.owner, private=True)
        if raw is None:
            return {}
        value = json.loads(raw)
        if type(value) is not dict:
            raise ValueError("Invalid destination file")
        return value

    def config(self):
        value = self.read_private(CONFIG_NAME)
        if not value:
            return {"enabled": False}
        try:
            return validate(value, value)
        except DestinationError as error:
            raise ValueError("Stored destination is invalid") from error

    def public_key(self):
        raw = backup.optional(self.state / (KEY_NAME + ".pub"), limit=1024, owner=self.owner)
        text = raw.decode("ascii", "replace").strip() if raw else ""
        return text if re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{40,120}( [A-Za-z0-9@._-]{0,64})?", text) else ""

    def ensure_key(self):
        if (self.state / KEY_NAME).exists() and self.public_key():
            backup.read_file(self.state / KEY_NAME, limit=4096, owner=self.owner, private=True)
            return
        tool = shutil.which("ssh-keygen")
        if not tool:
            raise DestinationError("This node has no ssh-keygen; SFTP copies need the OpenSSH client.")
        for name in (KEY_NAME, KEY_NAME + ".pub"):
            try:
                (self.state / name).unlink()
            except FileNotFoundError:
                pass
        result = self.runner([tool, "-q", "-t", "ed25519", "-N", "", "-C", "asrplus-backup@" + host_label(),
                              "-f", str(self.state / KEY_NAME)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
        if result.returncode != 0 or not self.public_key():
            raise DestinationError("Could not create the SFTP key on this node.")

    def report(self, state, config, last_utc=None, detail=""):
        now = dt.datetime.now(dt.timezone.utc)
        zone = self.zone or backup.node_timezone()
        value = {"state": state, "message": detail or MESSAGE[state], "enabled": config.get("enabled") is True,
                 "type": config.get("type", "") if config.get("enabled") else "",
                 "checkedUtc": now.isoformat(), "checkedLocal": backup.local_stamp(now, zone),
                 "zone": backup.safe_zone(now.astimezone(zone).tzname())}
        if last_utc:
            when = dt.datetime.fromisoformat(last_utc)
            value |= {"lastUploadUtc": when.isoformat(), "lastUploadLocal": backup.local_stamp(when, zone)}
        backup.atomic(self.status_path, backup.json_bytes(value), 0o644)
        return value

    # -- administrator actions -----------------------------------------------
    def view(self):
        self.setup()
        config = self.config()
        status = backup.optional(self.status_path, limit=65536, owner=self.owner)
        status = json.loads(status) if status else {"state": "off", "message": MESSAGE["off"]}
        return {"destination": public_view(config, self.public_key() if config.get("type") == "sftp" else ""),
                "uploadStatus": project_status(status)}

    def save(self, request):
        self.setup()
        with self.manager().lock():
            old = self.config()
            config = validate(request, old)
            if config.get("type") == "sftp":
                self.ensure_key()
                if (old.get("type"), old.get("host"), old.get("port")) != ("sftp", config["host"], config["port"]):
                    try:
                        (self.state / KNOWN_NAME).unlink()   # new server: pin its identity on the next test
                    except FileNotFoundError:
                        pass
            backup.atomic(self.state / CONFIG_NAME, backup.json_bytes(config))
            if not config["enabled"]:
                self.report("off", config)
            elif old != config:
                backup.atomic(self.state / STATE_NAME, backup.json_bytes({}))
                self.report("waiting", config)
        return self.view() | {"message": "Off-node copy settings saved." if config["enabled"]
                              else "Off-node copies are off. Saved settings are kept for later."}

    def test(self):
        self.setup()
        config = self.config()
        if not config.get("enabled"):
            raise DestinationError("Turn on off-node copies and save first.")
        name = ".asrplus-test-" + secrets.token_hex(6)
        self.send(config, name, b"ASRPlus destination test. Safe to delete.\n", test=True)
        return self.view() | {"message": "Test passed. ASRPlus wrote and removed a small test file."}

    # -- scheduled upload -----------------------------------------------------
    def upload(self):
        """Copy the newest local archive once; never touches local backups."""
        self.setup()
        config = self.config()
        if not config.get("enabled"):
            return self.report("off", config)
        manager = self.manager()
        with manager.lock():
            copies = manager.archives()
            if not copies:
                return self.report("waiting", config)
            latest = copies[0]
            data = backup.read_file(latest, limit=backup.MAX_ARCHIVE, owner=self.owner, private=True)
            record = self.read_private(STATE_NAME)
            # Change detection only; secrets are left out (save() already resets the bookkeeping when any field changes).
            fingerprint = hashlib.sha256(backup.json_bytes(
                {k: v for k, v in config.items() if k not in ("password", "secretKey", "accessKey")})).hexdigest()
            if record.get("config") != fingerprint:
                record = {"config": fingerprint}
            if record.get("name") == latest.name and record.get("done"):
                return self.report("uploaded", config, record.get("uploadedUtc"))
            if record.get("name") != latest.name:
                record |= {"name": latest.name, "attempts": 0, "done": False}
            if record["attempts"] >= MAX_ATTEMPTS:
                return self.report("failed", config, record.get("uploadedUtc"), record.get("error", ""))
            record["attempts"] += 1
            backup.atomic(self.state / STATE_NAME, backup.json_bytes(record))
        error = ""
        for attempt in range(TRIES_PER_RUN):
            try:
                self.send(config, latest.name, data)
                error = ""
                break
            except DestinationError as problem:
                error = str(problem)
            except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException):
                error = MESSAGE["failed"]
            if attempt + 1 < TRIES_PER_RUN:
                time.sleep(5)
        with manager.lock():
            current = self.read_private(STATE_NAME)
            if current.get("name") != record["name"] or current.get("config") != record["config"]:
                return self.report("failed" if error else "waiting", config, current.get("uploadedUtc"))
            if error:
                current["error"] = error[:200]
                backup.atomic(self.state / STATE_NAME, backup.json_bytes(current))
                return self.report("failed", config, current.get("uploadedUtc"), error)
            current |= {"done": True, "uploadedUtc": dt.datetime.now(dt.timezone.utc).isoformat()}
            current.pop("error", None)
            backup.atomic(self.state / STATE_NAME, backup.json_bytes(current))
            return self.report("uploaded", config, current["uploadedUtc"])

    # -- transports -----------------------------------------------------------
    def send(self, config, name, data, test=False):
        if not re.fullmatch(r"\.?[A-Za-z0-9_.-]{1,80}", name):
            raise ValueError("Unexpected archive name")
        if config["type"] in share.TYPES:
            return self.send_share(config, name, data, test)
        return {"folder": self.send_folder, "sftp": self.send_sftp, "s3": self.send_s3,
                "rclone": self.send_rclone}[config["type"]](config, name, data, test)

    def mount_share(self, config):
        """Mount an SMB/NFS destination privately for one step (context manager)."""
        try:
            return _wrapped(share.mounted(config, root=self.root, owner=self.owner, runner=self.runner))
        except share.ShareError as error:
            raise DestinationError(str(error)) from None

    def send_share(self, config, name, data, test):
        with self.mount_share(config) as folder:
            self.send_folder(folder, name, data, test)

    def rclone_env(self):
        return {"PATH": ":".join(RCLONE_BIN_DIRS), "HOME": str(self.state), "LANG": "C.UTF-8",
                "RCLONE_CONFIG": str(self.state / RCLONE_NAME)}

    def rclone(self, args, config, data=None):
        tool = shutil.which("rclone", path=":".join(RCLONE_BIN_DIRS))
        if not tool:
            raise DestinationError("rclone is not installed on this node. ASRPlus never installs it for you.")
        remotes = backup.optional(self.state / RCLONE_NAME, limit=1024 * 1024, owner=self.owner, private=True)
        if remotes is None or f'[{config["remote"]}]'.encode() not in remotes:
            raise DestinationError("That rclone remote was not found. Put it in /var/lib/asrplus-settings-backup/rclone.conf (root only).")
        try:
            done = self.runner([tool, *args], env=self.rclone_env(), input=data, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=RCLONE_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise DestinationError("The rclone remote did not answer in time.") from None
        if done.returncode != 0:
            raise DestinationError("rclone could not copy to that remote. Check the remote and try again.")
        return done.stdout or b""

    def send_rclone(self, config, name, data, test):
        folder = f'{config["remote"]}:{config["path"]}/{host_label()}'
        target = f"{folder}/{name}"
        if not test and name in self.rclone(["lsf", "--files-only", folder], config).decode("utf-8", "replace").split("\n"):
            return   # already there from an earlier run; never overwrite
        self.rclone(["rcat", target], config, data)
        if test:
            self.rclone(["deletefile", target], config)

    def send_folder(self, config, name, data, test):
        path = Path(config["path"])
        if config.get("removable"):
            mounted = any(os.path.ismount(self.root / parent.relative_to("/")) for parent in [path, *path.parents]
                          if str(parent) not in ("/", *(root.rstrip("/") for root in FOLDER_ROOTS)))
            if not mounted:
                raise DestinationError("The backup drive is not plugged in or not mounted.")
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:]:
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    raise DestinationError("The destination folder does not exist.") from None
                except OSError:
                    raise DestinationError("The destination folder is not a plain folder.") from None
                os.close(fd)
                fd = child
            try:
                os.mkdir(host_label(), 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(host_label(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            temp = ".part-" + secrets.token_hex(6)
            out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(out, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                if test:
                    os.unlink(temp, dir_fd=fd)
                    return
                try:
                    os.stat(name, dir_fd=fd, follow_symlinks=False)
                    os.unlink(temp, dir_fd=fd)   # already there from an earlier run; never overwrite
                except FileNotFoundError:
                    os.rename(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
                os.fsync(fd)
            except BaseException:
                try:
                    os.unlink(temp, dir_fd=fd)
                except OSError:
                    pass
                raise
        except PermissionError:
            raise DestinationError("ASRPlus cannot write to the destination folder.") from None
        finally:
            os.close(fd)

    def send_sftp(self, config, name, data, test):
        tool = shutil.which("sftp")
        if not tool:
            raise DestinationError("This node has no sftp program; SFTP copies need the OpenSSH client.")
        if not self.public_key():
            raise DestinationError("Save the SFTP settings again to create this node's key.")
        folder = config["directory"] + "/" + host_label()
        with tempfile.TemporaryDirectory(prefix="asrplus-upload-") as temp:
            local = Path(temp) / "archive"
            local.write_bytes(data)
            batch = (f'-mkdir "{config["directory"]}"\n-mkdir "{folder}"\n'
                     f'put "{local}" "{folder}/.part-{name}"\n')
            batch += (f'rm "{folder}/.part-{name}"\n' if test
                      else f'rename "{folder}/.part-{name}" "{folder}/{name}"\n')
            command = [tool, "-q", "-b", "-", "-F", "/dev/null", "-i", str(self.state / KEY_NAME),
                       "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                       "-o", "UserKnownHostsFile=" + str(self.state / KNOWN_NAME),
                       "-o", "GlobalKnownHostsFile=/dev/null",
                       # The first test pins the server identity; scheduled copies require it.
                       "-o", "StrictHostKeyChecking=" + ("accept-new" if test else "yes"),
                       "-P", str(config["port"]), f'{config["user"]}@{config["host"]}']
            try:
                result = self.runner(command, input=batch.encode(), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, timeout=SFTP_TIMEOUT, check=False)
            except subprocess.TimeoutExpired:
                raise DestinationError("The SFTP server did not answer in time.") from None
        if result.returncode != 0:
            err = (result.stderr or b"").decode("utf-8", "replace").lower()
            if "host key verification failed" in err or "remote host identification has changed" in err:
                raise DestinationError("The SFTP server's identity is unknown or changed. Run Test destination to confirm it.")
            if "permission denied" in err:
                raise DestinationError("The SFTP server refused this node's key. Add the key shown below to the server.")
            if "could not resolve" in err or "connection refused" in err or "timed out" in err or "no route" in err:
                raise DestinationError("Could not reach the SFTP server.")
            raise DestinationError("The SFTP copy failed.")

    def send_s3(self, config, name, data, test):
        host = urlsplit(config["endpoint"]).netloc
        key = "/".join([config["prefix"], host_label(), name])
        path = "/" + quote(config["bucket"], safe="") + "/" + quote(key, safe="/-_.~")
        body_hash = hashlib.sha256(data).hexdigest()
        context = ssl.create_default_context()

        def call(method, payload, payload_hash):
            headers = sigv4_headers(method, host, path, config["region"], config["accessKey"],
                                    config["secretKey"], payload_hash, dt.datetime.now(dt.timezone.utc),
                                    {"content-length": str(len(payload))} if method == "PUT" else None)
            connection = self.connection(host, timeout=HTTP_TIMEOUT, context=context)
            try:
                connection.request(method, path, body=payload if method == "PUT" else None,
                                   headers={k: v for k, v in headers.items() if k != "host"})
                response = connection.getresponse()
                response.read(65536)
                return response.status
            except (OSError, http.client.HTTPException):
                raise DestinationError("Could not reach the storage service.") from None
            finally:
                connection.close()

        status = call("PUT", data, body_hash)
        if status in (401, 403):
            raise DestinationError("The storage service refused the key ID or secret key.")
        if status == 404:
            raise DestinationError("The storage service could not find that bucket.")
        if status == 301 or status == 400:
            raise DestinationError("The storage service rejected the request. Check the address and region.")
        if not 200 <= status < 300:
            raise DestinationError("The storage service did not accept the copy.")
        if test:
            call("DELETE", b"", hashlib.sha256(b"").hexdigest())   # best effort; some keys cannot delete


def project_status(value):
    """Bounded, secret-free projection used by the page and the member report."""
    if not isinstance(value, dict):
        value = {}
    state = value.get("state") if value.get("state") in MESSAGE else "off"
    stamp = lambda name: (value.get(name) if isinstance(value.get(name), str)
                          and re.fullmatch(r"[0-9T:+.Z-]{10,40}", value[name]) else "")
    return {"state": state, "type": value.get("type") if value.get("type") in TYPES else "",
            "message": MESSAGE[state] if state != "failed" or not isinstance(value.get("message"), str)
            else value["message"][:200],
            "checkedUtc": stamp("checkedUtc"), "lastUploadUtc": stamp("lastUploadUtc"),
            "checkedLocal": backup.safe_local_stamp(value.get("checkedLocal")),
            "lastUploadLocal": backup.safe_local_stamp(value.get("lastUploadLocal")),
            "zone": backup.safe_zone(value.get("zone"))}


def read_status(path):
    """Read a node's public destination status without following links."""
    try:
        raw = backup.optional(Path(path), limit=65536, owner=os.geteuid())
        return project_status(json.loads(raw) if raw else {})
    except (OSError, ValueError):
        return project_status({"state": "failed"})


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["upload", "status"])
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run this utility as root.")
    destination = Destination(owner=0)
    try:
        result = destination.upload() if args.command == "upload" else read_status(destination.status_path)
    except (OSError, ValueError, DestinationError):
        result = {"state": "failed", "message": MESSAGE["failed"]}
        try:   # best effort, so the page does not keep showing an old result
            destination.report("failed", {"enabled": True})
        except (OSError, ValueError):
            pass
    print(json.dumps(project_status(result), indent=2))
    # A failed off-node copy is reported in status; exit 0 so it never marks
    # the local backup service as failed.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
