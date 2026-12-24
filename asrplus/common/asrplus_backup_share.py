"""ASRPlus #327: network-share destinations (Windows/Samba SMB and NFS) for backups.

A share is mounted only for the few seconds one backup step needs, on a private
root-only mount point, then unmounted. While mounted it looks like an ordinary
folder, so the folder code of the settings copy, off-node restore and restic full
backups is reused unchanged. Nothing is mounted permanently and nothing is put in
fstab. ASRPlus never installs the mount tools (cifs-utils, nfs-common).

Passwords are kept root-only (0600) in the node's destination file, are handed to
mount.cifs through a short-lived 0600 credentials file (never a command line), and
never appear in logs, status files or anything the page can read.
"""
from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
import stat
import subprocess
from pathlib import Path

TYPES = ("smb", "nfs")
RUN_DIR = "run/asrplus-share"          # relative to the node root; systemd RuntimeDirectory in the units
BIN_DIRS = ("/usr/sbin", "/usr/bin", "/sbin", "/bin")
MOUNT_TIMEOUT = 60
UMOUNT_TIMEOUT = 30
SMB_VERSIONS = ("3.1.1", "3.0", "2.1")
DEFAULT_SMB_VERSION = "3.0"

HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}))*")
SHARE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")
USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]{0,63}")
DOMAIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
SAFE_DIR = re.compile(r"(?:/?[A-Za-z0-9_][A-Za-z0-9_.-]{0,63})(?:/[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}){0,7}")
EXPORT = re.compile(r"/(?:[A-Za-z0-9_][A-Za-z0-9_.-]{0,63})(?:/[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}){0,7}")


class ShareError(Exception):
    """A plain-English, secret-free reason that is safe to show an administrator."""


def _ipv4(value):
    try:
        import ipaddress
        return ipaddress.ip_address(value).version == 4
    except ValueError:
        return False


def _subdir(value):
    value = "" if value is None else value
    if value == "":
        return ""
    if (not isinstance(value, str) or not SAFE_DIR.fullmatch(value) or value.startswith("/")
            or ".." in value.split("/")):
        raise ShareError("Enter a simple folder name on the share, for example asrplus.")
    return value.strip("/")


def validate(kind, request, old=None):
    """Normalize an SMB or NFS destination. Stored SMB passwords are kept when left blank."""
    old = old if isinstance(old, dict) else {}
    text = lambda name, limit=256: request.get(name) if isinstance(request.get(name), str) and len(request.get(name)) <= limit else None
    host = text("host")
    if host is None or not (HOST.fullmatch(host) or _ipv4(host)) or host.startswith("-"):
        raise ShareError("Enter the server name or IPv4 address of the share.")
    enabled = request.get("enabled")
    if kind == "nfs":
        export = text("export")
        if export is None or not EXPORT.fullmatch(export) or ".." in export.split("/"):
            raise ShareError("Enter the NFS export path on the server, for example /volume1/backups.")
        return {"enabled": enabled, "type": "nfs", "host": host.lower(), "export": export.rstrip("/"),
                "path": _subdir(request.get("path"))}
    share = text("share", 80)
    if share is None or not SHARE.fullmatch(share):
        raise ShareError("Enter the share name, for example backups. Use letters, numbers, - . and _ only.")
    user = text("user", 64) or ""
    domain = text("domain", 64) or ""
    if user and not USER.fullmatch(user):
        raise ShareError("Enter the share user name (letters, numbers, - . _ @), or leave it empty for a guest share.")
    if domain and not DOMAIN.fullmatch(domain):
        raise ShareError("Enter the domain or workgroup name, or leave it empty.")
    version = request.get("smbVersion", old.get("smbVersion", DEFAULT_SMB_VERSION)) or DEFAULT_SMB_VERSION
    if version not in SMB_VERSIONS:
        raise ShareError("Choose a Windows share version from the list.")
    password = text("password", 128) or ""
    if not password and old.get("type") == "smb" and old.get("user") == user:
        password = old.get("password", "")
    if user:
        if (not password or any(ord(c) < 32 or ord(c) == 127 for c in password)
                or password != password.strip()):
            raise ShareError("Enter the share password (no spaces at either end).")
    else:
        password, domain = "", ""
    return {"enabled": enabled, "type": "smb", "host": host.lower(), "share": share, "user": user,
            "domain": domain, "smbVersion": version, "password": password, "path": _subdir(request.get("path"))}


def public_view(config):
    """Page-safe copy of a share destination: the password is never returned."""
    view = {k: v for k, v in config.items() if k != "password"}
    if config.get("type") == "smb":
        view["passwordSaved"] = bool(config.get("password"))
    return view


def find_tool(name, bin_dirs=BIN_DIRS):
    return shutil.which(name, path=":".join(bin_dirs))


def explain(text, kind):
    """Map mount error text to a plain, secret-free sentence."""
    low = (text or "").lower()
    if any(w in low for w in ("permission denied", "logon_failure", "access denied", "authentication", "error(13)", "error(1)")):
        return ("The share refused the user name or password." if kind == "smb"
                else "The NFS server refused this node. Allow this node's address in the export settings.")
    if any(w in low for w in ("bad_network_name", "no such file", "not found", "error(2)", "access denied by server", "does not exist")):
        return "The share or folder was not found on that server."
    if any(w in low for w in ("timed out", "unreachable", "refused", "host is down", "no route", "unknown host",
                              "name or service", "error(110)", "error(111)", "error(112)", "error(113)", "temporary failure")):
        return "Could not reach the server. Check the name or address and that it is on."
    if "wrong fs type" in low or "unknown filesystem" in low:
        return ("The Windows share tools (cifs-utils) are not installed on this node. ASRPlus never installs them for you."
                if kind == "smb" else
                "The NFS tools (nfs-common) are not installed on this node. ASRPlus never installs them for you.")
    return "Could not open the network share. Check the settings and try again."


def _private_dir(path, owner):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = os.lstat(path)
    if stat.S_ISDIR(info.st_mode) and info.st_uid == owner and info.st_mode & 0o077:
        os.chmod(path, 0o700)
        info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o077:
        raise ShareError("The private mount folder is not safe to use.")


@contextlib.contextmanager
def mounted(config, root=Path("/"), owner=None, runner=subprocess.run, bin_dirs=BIN_DIRS):
    """Mount the share privately and yield an ordinary folder-destination config.

    The yielded path is relative to ``root`` like every other folder destination,
    so callers reuse their folder code. The share is unmounted afterwards even on
    errors."""
    kind = config.get("type")
    if kind not in TYPES:
        raise ShareError("Not a network share destination.")
    owner = os.geteuid() if owner is None else owner
    tool = find_tool("mount.cifs" if kind == "smb" else "mount.nfs", bin_dirs)
    if not tool:
        raise ShareError(explain("wrong fs type", kind))
    mount, umount = find_tool("mount", bin_dirs), find_tool("umount", bin_dirs)
    if not mount or not umount:
        raise ShareError("The mount tools are missing on this node.")
    run_dir = Path(root) / RUN_DIR
    _private_dir(run_dir, owner)
    token = secrets.token_hex(6)
    point = run_dir / ("m-" + token)
    creds = run_dir / ("c-" + token)
    point.mkdir(mode=0o700)
    ismount = False
    env = {"PATH": ":".join(bin_dirs), "LANG": "C.UTF-8", "HOME": str(run_dir)}
    try:
        if kind == "smb":
            lines = []
            if config.get("user"):
                lines += [f'username={config["user"]}', f'password={config["password"]}']
                if config.get("domain"):
                    lines.append(f'domain={config["domain"]}')
            options = ["vers=" + config.get("smbVersion", DEFAULT_SMB_VERSION), "nosuid", "nodev", "noexec", "soft",
                       "file_mode=0600", "dir_mode=0700", "uid=0", "gid=0"]
            if lines:
                fd = os.open(creds, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w") as stream:
                    stream.write("\n".join(lines) + "\n")
                options.append("credentials=" + str(creds))
            else:
                options.append("guest")
            command = [mount, "-t", "cifs", f'//{config["host"]}/{config["share"]}', str(point), "-o", ",".join(options)]
        else:
            options = ["nosuid", "nodev", "noexec", "soft", "timeo=100", "retrans=2", "nolock"]
            command = [mount, "-t", "nfs", f'{config["host"]}:{config["export"]}', str(point), "-o", ",".join(options)]
        try:
            result = runner(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=MOUNT_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise ShareError("The server did not answer in time. Check the name or address and that it is on.") from None
        if result.returncode != 0:
            raise ShareError(explain((result.stderr or b"")[-2000:].decode("utf-8", "replace"), kind))
        ismount = True
        with contextlib.suppress(OSError):
            creds.unlink()
        relative = "/" + str(point.relative_to(root)).lstrip("/")
        sub = config.get("path") or ""
        if sub:
            try:
                (point / sub).mkdir(mode=0o700, parents=True, exist_ok=True)
            except OSError:
                raise ShareError("ASRPlus cannot create that folder on the share.") from None
        yield {"enabled": True, "type": "folder", "path": relative + ("/" + sub if sub else ""), "removable": False}
    finally:
        with contextlib.suppress(OSError):
            creds.unlink()
        if ismount:
            for args in ([umount, str(point)], [umount, "-l", str(point)]):
                try:
                    done = runner(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=UMOUNT_TIMEOUT, check=False)
                except (OSError, subprocess.SubprocessError):
                    continue
                if done.returncode == 0:
                    break
        with contextlib.suppress(OSError):
            point.rmdir()
