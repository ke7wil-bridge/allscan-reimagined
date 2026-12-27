#!/usr/bin/env python3
"""Restore settings from an off-node copy (issue #327).

Lists the encrypted settings archives that this node copied to its configured
off-node destination (folder/USB, SFTP or S3-compatible storage, using the
destination saved by asrplus_backup_destination.py), fetches one into a private
staging folder, proves it opens with this node's own key, and then hands it to
the existing restore (safety copy first, rollback on failure).

Nothing here sends anything off the node, and no credential is ever returned or
logged. Only files whose names match the engine's own backup naming are
considered; remote names are never used as paths. Off unless off-node copies
are on. The copy can only be read with this node's saved key.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import os
from pathlib import Path
import re
import shutil
import ssl
import stat
import subprocess
import tempfile
from urllib.parse import quote, urlsplit

import asrplus_backup_destination as destination
import asrplus_settings_backup as backup
import asrplus_settings_restore as restoring

STAGING = "offnode-staging"
ID = re.compile(r"\d{8}T\d{12}")
MAX_LISTED = 30
MAX_LIST_BYTES = 1024 * 1024
KEY_LOST = ("This node's backup key is missing, so the off-node copy cannot be read. "
            "A copy can only be opened with the key saved on the node that made it. "
            "Put the saved key back as root, then try again. Nothing was changed.")


class OffNodeError(destination.DestinationError):
    """Plain-English, secret-free reason that is safe to show an administrator."""


def _label(name, zone):
    when = dt.datetime.strptime(name[:21], "%Y%m%dT%H%M%S%f").replace(tzinfo=dt.timezone.utc)
    return backup.local_stamp(when, zone)


class OffNode:
    def __init__(self, place: destination.Destination, crypto=None):
        self.place, self.crypto = place, crypto

    # -- staging --------------------------------------------------------------
    def staging(self):
        path = self.place.state / STAGING
        path.mkdir(mode=0o700, exist_ok=True)
        backup.checked_dir(path, self.place.owner, private=True)
        return path

    def clear_staging(self):
        path = self.place.state / STAGING
        try:
            for item in path.iterdir():
                if item.is_file() and not item.is_symlink():
                    item.unlink()
        except FileNotFoundError:
            pass

    # -- listing --------------------------------------------------------------
    def config(self):
        config = self.place.config()
        if not config.get("enabled"):
            raise OffNodeError("Turn on off-node copies first. Restoring from an off-node copy needs a saved destination.")
        return config

    def list(self):
        """Newest first: [{'id', 'name', 'size', 'label'}], at most MAX_LISTED."""
        self.place.setup()
        config = self.config()
        found = {"folder": self.list_folder, "sftp": self.list_sftp, "s3": self.list_s3,
                 "smb": self.list_share, "nfs": self.list_share, "rclone": self.list_rclone}[config["type"]](config)
        good = {}
        for name, size in found:
            if backup.NAME.fullmatch(name) and 0 < size <= backup.MAX_ARCHIVE:
                good[name] = size
        zone = self.place.zone or backup.node_timezone()
        return [{"id": n[:21], "name": n, "size": good[n], "label": _label(n, zone)}
                for n in sorted(good, reverse=True)[:MAX_LISTED]]

    def public_list(self):
        listed = self.list()
        return {"copies": [{"id": c["id"], "label": c["label"], "sizeKb": max(1, c["size"] // 1024)} for c in listed]}

    # -- fetch ----------------------------------------------------------------
    def fetch(self, name):
        """Fetch one validated name into staging; returns the staged path."""
        if not backup.NAME.fullmatch(name):
            raise OffNodeError("Choose a listed copy.")
        config = self.config()
        data = {"folder": self.fetch_folder, "sftp": self.fetch_sftp, "s3": self.fetch_s3,
                "smb": self.fetch_share, "nfs": self.fetch_share, "rclone": self.fetch_rclone}[config["type"]](config, name)
        if not data or len(data) > backup.MAX_ARCHIVE:
            raise OffNodeError("The copy at the destination is empty or too large to be a settings backup.")
        staged = self.staging() / name
        try:
            staged.unlink()
        except FileNotFoundError:
            pass
        backup.atomic(staged, data, 0o600, new=True)
        return staged

    # -- verify ---------------------------------------------------------------
    def verify(self, manager, staged):
        """Open the staged copy with this node's own key. Plain-English failures."""
        try:
            manager.key()
        except (OSError, ValueError):
            raise OffNodeError(KEY_LOST) from None
        try:
            files = manager.decode(staged)
        except (OSError, ValueError, RuntimeError):
            raise OffNodeError("This copy could not be opened with this node's key. It may be damaged, "
                               "made with a different key, or made by a different node. Nothing was changed.") from None
        if not {"etc/asterisk/rpt.conf", "etc/allscan-reimagined/config.json"} <= files.keys():
            raise OffNodeError("This copy opens but is missing required settings. Nothing was changed.")
        return files

    def select(self, copy_id):
        if not isinstance(copy_id, str) or not ID.fullmatch(copy_id):
            raise OffNodeError("Choose a listed copy.")
        match = [c for c in self.list() if c["id"][:21] == copy_id]
        if not match:
            raise OffNodeError("That copy is no longer at the destination. Refresh the list.")
        return match[0]["name"]

    def check(self, manager, copy_id):
        try:
            staged = self.fetch(self.select(copy_id))
            self.verify(manager, staged)
        finally:
            self.clear_staging()
        return {"ok": True, "message": "This off-node copy opens with this node's key. Nothing was changed."}

    def restore(self, manager, copy_id):
        try:
            staged = self.fetch(self.select(copy_id))
            self.verify(manager, staged)
            result = restoring.restore(manager, source=staged, require_enabled=False)
        finally:
            self.clear_staging()
        return result

    # -- folder ---------------------------------------------------------------
    def _open_folder(self, config):
        path = Path(config["path"])
        if config.get("removable"):
            mounted = any(os.path.ismount(self.place.root / parent.relative_to("/")) for parent in [path, *path.parents]
                          if str(parent) not in ("/", *(root.rstrip("/") for root in destination.FOLDER_ROOTS)))
            if not mounted:
                raise OffNodeError("The backup drive is not plugged in or not mounted.")
        fd = os.open(self.place.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in [*path.parts[1:], destination.host_label()]:
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    raise OffNodeError("No copies from this node were found in that folder.") from None
                except OSError:
                    raise OffNodeError("The destination folder is not a plain folder.") from None
                os.close(fd)
                fd = child
        except BaseException:
            os.close(fd)
            raise
        return fd

    def list_folder(self, config):
        fd = self._open_folder(config)
        try:
            out = []
            for name in os.listdir(fd):
                if not backup.NAME.fullmatch(name):
                    continue
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    out.append((name, info.st_size))
            return out
        except PermissionError:
            raise OffNodeError("ASRPlus cannot read the destination folder.") from None
        finally:
            os.close(fd)

    def fetch_folder(self, config, name):
        fd = self._open_folder(config)
        try:
            file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                info = os.fstat(file)
                if not stat.S_ISREG(info.st_mode) or info.st_size > backup.MAX_ARCHIVE:
                    raise OffNodeError("The copy at the destination is not a usable settings backup.")
                with os.fdopen(os.dup(file), "rb") as stream:
                    return stream.read(backup.MAX_ARCHIVE + 1)
            finally:
                os.close(file)
        except (FileNotFoundError, PermissionError, OSError) as error:
            if isinstance(error, OffNodeError):
                raise
            raise OffNodeError("ASRPlus could not read that copy from the destination folder.") from None
        finally:
            os.close(fd)

    # -- network share (SMB / NFS), mounted for the one step ---------------------
    def list_share(self, config):
        with self.place.mount_share(config) as folder:
            return self.list_folder(folder)

    def fetch_share(self, config, name):
        with self.place.mount_share(config) as folder:
            return self.fetch_folder(folder, name)

    # -- rclone remote --------------------------------------------------------
    def list_rclone(self, config):
        folder = f'{config["remote"]}:{config["path"]}/{destination.host_label()}'
        out = self.place.rclone(["lsf", "--files-only", "--format", "ps", "--separator", "|", folder], config)
        found = []
        for line in out.decode("utf-8", "replace").splitlines():
            name, _, size = line.rpartition("|")
            if backup.NAME.fullmatch(name) and size.isdigit():
                found.append((name, int(size)))
        return found

    def fetch_rclone(self, config, name):
        folder = f'{config["remote"]}:{config["path"]}/{destination.host_label()}'
        return self.place.rclone(["cat", "--count", str(backup.MAX_ARCHIVE + 1), f"{folder}/{name}"], config)

    # -- sftp -----------------------------------------------------------------
    def _sftp(self, config, batch):
        place = self.place
        tool = shutil.which("sftp")
        if not tool:
            raise OffNodeError("This node has no sftp program; SFTP copies need the OpenSSH client.")
        if not place.public_key():
            raise OffNodeError("This node has no SFTP key saved. Save the SFTP settings first.")
        command = [tool, "-q", "-b", "-", "-F", "/dev/null", "-i", str(place.state / destination.KEY_NAME),
                   "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                   "-o", "UserKnownHostsFile=" + str(place.state / destination.KNOWN_NAME),
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=yes",
                   "-P", str(config["port"]), f'{config["user"]}@{config["host"]}']
        try:
            result = place.runner(command, input=batch.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=destination.SFTP_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise OffNodeError("The SFTP server did not answer in time.") from None
        if result.returncode != 0:
            err = (result.stderr or b"").decode("utf-8", "replace").lower()
            if "host key verification failed" in err or "remote host identification has changed" in err:
                raise OffNodeError("The SFTP server's identity is unknown or changed. Run Test destination to confirm it.")
            if "permission denied" in err:
                raise OffNodeError("The SFTP server refused this node's key.")
            if "could not resolve" in err or "connection refused" in err or "timed out" in err or "no route" in err:
                raise OffNodeError("Could not reach the SFTP server.")
            raise OffNodeError("No copies from this node could be read from the SFTP server.")
        return (result.stdout or b"")[:MAX_LIST_BYTES].decode("utf-8", "replace")

    def list_sftp(self, config):
        folder = config["directory"] + "/" + destination.host_label()
        out = []
        for line in self._sftp(config, f'ls -ln "{folder}"\n').splitlines():
            parts = line.split(None, 8)
            if len(parts) == 9 and parts[0].startswith("-") and parts[4].isdigit():
                out.append((parts[8].rsplit("/", 1)[-1], int(parts[4])))
        return out

    def fetch_sftp(self, config, name):
        folder = config["directory"] + "/" + destination.host_label()
        with tempfile.TemporaryDirectory(prefix="asrplus-fetch-") as temp:
            local = Path(temp) / "archive"
            self._sftp(config, f'get "{folder}/{name}" "{local}"\n')
            try:
                info = local.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > backup.MAX_ARCHIVE:
                    raise OffNodeError("The copy at the destination is not a usable settings backup.")
                return local.read_bytes()
            except FileNotFoundError:
                raise OffNodeError("The SFTP server did not send that copy.") from None

    # -- s3 -------------------------------------------------------------------
    def _s3(self, config, path, query, limit):
        host = urlsplit(config["endpoint"]).netloc
        canonical_query = "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(query.items()))
        empty = hashlib.sha256(b"").hexdigest()
        stamp = dt.datetime.now(dt.timezone.utc)
        headers = _signed_get(host, path, canonical_query, config["region"], config["accessKey"],
                              config["secretKey"], empty, stamp)
        context = ssl.create_default_context()
        connection = self.place.connection(host, timeout=destination.HTTP_TIMEOUT, context=context)
        try:
            connection.request("GET", path + ("?" + canonical_query if canonical_query else ""),
                               headers={k: v for k, v in headers.items() if k != "host"})
            response = connection.getresponse()
            body = response.read(limit + 1)
            status = response.status
        except (OSError, http.client.HTTPException):
            raise OffNodeError("Could not reach the storage service.") from None
        finally:
            connection.close()
        if status in (401, 403):
            raise OffNodeError("The storage service refused the key ID or secret key.")
        if status == 404:
            raise OffNodeError("The storage service could not find that bucket or copy.")
        if not 200 <= status < 300:
            raise OffNodeError("The storage service did not return the copy.")
        if len(body) > limit:
            raise OffNodeError("The storage service sent more data than a settings backup can be.")
        return body

    def list_s3(self, config):
        prefix = "/".join([config["prefix"], destination.host_label()]) + "/"
        path = "/" + quote(config["bucket"], safe="")
        out, token = [], None
        for _ in range(5):
            query = {"list-type": "2", "prefix": prefix}
            if token:
                query["continuation-token"] = token
            text = self._s3(config, path, query, MAX_LIST_BYTES).decode("utf-8", "replace")
            for block in re.findall(r"<Contents>(.*?)</Contents>", text, re.S):
                key = re.search(r"<Key>([^<]{1,512})</Key>", block)
                size = re.search(r"<Size>(\d{1,12})</Size>", block)
                if key and size and key.group(1).startswith(prefix) and "/" not in key.group(1)[len(prefix):]:
                    out.append((key.group(1)[len(prefix):], int(size.group(1))))
            more = re.search(r"<NextContinuationToken>([A-Za-z0-9+/=_.~-]{1,1024})</NextContinuationToken>", text)
            if "<IsTruncated>true</IsTruncated>" in text and more:
                token = more.group(1)
            else:
                break
        return out

    def fetch_s3(self, config, name):
        key = "/".join([config["prefix"], destination.host_label(), name])
        path = "/" + quote(config["bucket"], safe="") + "/" + quote(key, safe="/-_.~")
        return self._s3(config, path, {}, backup.MAX_ARCHIVE)


def _signed_get(host, path, canonical_query, region, access, secret, payload_hash, when):
    """AWS Signature V4 for a GET with a query string; path is already encoded."""
    import hmac as _hmac_mod
    stamp = when.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": stamp}
    names = sorted(headers)
    canonical = "\n".join(["GET", path, canonical_query, *(f"{n}:{headers[n]}" for n in names), "",
                           ";".join(names), payload_hash])
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = destination._hmac(destination._hmac(destination._hmac(destination._hmac(("AWS4" + secret).encode(), day), region), "s3"), "aws4_request")
    signature = _hmac_mod.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={access}/{scope}, "
                                f"SignedHeaders={';'.join(names)}, Signature={signature}")
    return headers
