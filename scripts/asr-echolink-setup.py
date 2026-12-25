#!/usr/bin/env python3
"""Privileged EchoLink setup boundary for the ASR admin UI (issue #160).

Verbs (requests that carry data arrive as JSON on stdin, never in argv):
  status                  read-only: module, configuration (no secrets), gains
  diagnose                read-only: status plus ports, directory and registration
  apply    --actor NAME   write echolink.conf (+ enable module); backup first
  gain     --actor NAME   set erxgain/etxgain in the local node stanza of rpt.conf
  enable   --actor NAME   load chan_echolink.so now and on every restart
  disable  --actor NAME   unload chan_echolink.so and mark it noload
  rollback --actor NAME   restore a backup set taken before an earlier change
  backups                 list backup sets

Docker installs: the host broker (asr-container-host-broker.py) runs this same
helper as root on the Docker host with ASR_CONTAINER_PROVISIONING_PROFILE set.
Files are then edited in the host directory bind-mounted at the Asterisk
container's /etc/asterisk, and every Asterisk command runs inside that
container with `docker exec`. Backups, the audit log and the lock stay on the
host. Native installs never set the variable (sudo resets the environment), so
their behaviour is unchanged.

The EchoLink password is never printed, logged, audited or returned. Backups
that contain it are root-only (0700 directory, 0600 files).

Gain semantics come from ASL3 app_rpt: `erxgain` (EchoLink -> AllStar) and
`etxgain` (AllStar -> EchoLink) in the node stanza of rpt.conf, in dB, applied
per voice frame; defaults -3.0 and +3.0. `module reload app_rpt.so` re-reads
them without dropping links. The `gain` key in echolink.conf is the station's
antenna gain for the directory listing, not audio.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ECHOLINK_CONF = Path("/etc/asterisk/echolink.conf")
CUSTOM_ECHOLINK_CONF = Path("/etc/asterisk/custom/echolink.conf")
MODULES_CONF = Path("/etc/asterisk/modules.conf")
RPT_CONF = Path("/etc/asterisk/rpt.conf")
ASTERISK_CONF = Path("/etc/asterisk/asterisk.conf")
# None = discover from astmoddir. ASL3 on Debian uses the multiarch directory
# (/usr/lib/x86_64-linux-gnu/asterisk/modules), not /usr/lib/asterisk/modules.
MODULE_PATH: Path | None = None
MODULE_DIR_CANDIDATES = ("/usr/lib/x86_64-linux-gnu/asterisk/modules", "/usr/lib/aarch64-linux-gnu/asterisk/modules",
                         "/usr/lib/arm-linux-gnueabihf/asterisk/modules", "/usr/lib/asterisk/modules")
BACKUP_ROOT = Path("/var/lib/allscan-reimagined/echolink-backups")
AUDIT_LOG = Path("/var/log/allscan-reimagined/echolink-audit.jsonl")
LOCK_PATH = Path("/run/lock/allscan-reimagined-echolink.lock")
MESSAGES_LOG = Path("/var/log/asterisk/messages.log")
ASTERISK = "/usr/sbin/asterisk"
DOCKER = "docker"
PROFILE_ENV = "ASR_CONTAINER_PROVISIONING_PROFILE"
# Docker installs only: name of the Asterisk container (None = native).
CONTAINER: str | None = None
MODULE = "chan_echolink.so"
MAX_STDIN = 16 * 1024
KEEP_BACKUPS = 12

GAIN_MIN, GAIN_MAX = -20.0, 12.0
DEFAULT_RX_GAIN, DEFAULT_TX_GAIN = -3.0, 3.0  # ASL3 app_rpt.h DEFAULT_ERXGAIN / DEFAULT_ETXGAIN
CLIP_WARN_DB = 6.0

PLACEHOLDERS = {"", "INVALID", "YOUR NAME", "000000", "0"}
SECRET_KEYS = {"pwd"}
# Editable echolink.conf keys -> validator name. Everything else in the file
# (servers, deny/permit, ports, includes, comments) is preserved untouched.
FIELDS = {
    "call": "call", "pwd": "password", "name": "text", "qth": "text", "email": "email",
    "node": "elnode", "astnode": "astnode", "maxstns": "maxstns",
    "lat": "lat", "lon": "lon", "freq": "freq", "tone": "tone",
    "power": "digit9", "height": "digit9", "gain": "digit9", "dir": "digit8",
}
DEFAULTS = {"maxstns": "20", "rtcptimeout": "10", "context": "radio-secure",
            "lat": "0.0", "lon": "0.0", "freq": "0.0", "tone": "0.0",
            "power": "0", "height": "0", "gain": "0", "dir": "0",
            "server1": "nasouth.echolink.org", "server2": "naeast.echolink.org",
            "server3": "servers.echolink.org", "server4": "backup.echolink.org"}


class SetupError(RuntimeError):
    """A failure whose message is safe to show to an admin."""


# ---------------------------------------------------------------- config text

SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(\([^)]*\))?\s*(?:[;#].*)?$")
KEY_RE = re.compile(r"^(\s*)([A-Za-z0-9_]+)(\s*=>?\s*)(.*)$")


def strip_comment(value: str) -> str:
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value) and value[i + 1] == ";":
            out.append(";")
            i += 2
            continue
        if ch == ";":
            break
        out.append(ch)
        i += 1
    return "".join(out).strip()


def sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """Return (name, header_index, end_index_exclusive) for each category."""
    found: list[tuple[str, int]] = []
    for idx, line in enumerate(lines):
        match = SECTION_RE.match(line)
        if match:
            found.append((match.group(1).strip(), idx))
    result = []
    for n, (name, idx) in enumerate(found):
        end = found[n + 1][1] if n + 1 < len(found) else len(lines)
        result.append((name, idx, end))
    return result


def read_section(text: str, name: str | None = None) -> tuple[str | None, dict[str, str]]:
    """First value wins, matching ast_variable_retrieve(). Keys are lower-cased."""
    lines = text.splitlines()
    for sec, start, end in sections(lines):
        if name is not None and sec != name:
            continue
        values: dict[str, str] = {}
        for line in lines[start + 1:end]:
            if line.lstrip().startswith((";", "#")):
                continue
            match = KEY_RE.match(line)
            if match:
                key = match.group(2).lower()
                values.setdefault(key, strip_comment(match.group(4)))
        return sec, values
    return None, {}


def set_keys(text: str, section: str, updates: dict[str, str], create_header: str | None = None) -> str:
    """Replace the first occurrence of each key in `section`; append missing keys
    after the section's last key line. Comments and unrelated lines are kept."""
    lines = text.splitlines()
    trailing_newline = text.endswith("\n") or not text
    bounds = next(((s, e) for name, s, e in sections(lines) if name == section), None)
    if bounds is None:
        header = create_header or f"[{section}]"
        insert_at = len(lines)
        # Keep a closing #include/#tryinclude block after the new section.
        while insert_at > 0 and lines[insert_at - 1].lstrip().startswith(("#include", "#tryinclude")):
            insert_at -= 1
        block = [header] + [f"{k} = {v}" for k, v in updates.items()] + [""]
        if insert_at and lines[insert_at - 1].strip():
            block.insert(0, "")
        lines[insert_at:insert_at] = block
        return "\n".join(lines) + ("\n" if trailing_newline else "")
    start, end = bounds
    pending = dict(updates)
    last_key = start
    for idx in range(start + 1, end):
        line = lines[idx]
        if line.lstrip().startswith((";", "#")):
            continue
        match = KEY_RE.match(line)
        if not match:
            continue
        last_key = idx
        key = match.group(2).lower()
        if key in pending:
            raw = match.group(4)
            comment = ""
            cut = re.search(r"(?<!\\)(\s*;.*)$", raw)
            if cut:
                comment = cut.group(1)
            lines[idx] = f"{match.group(1)}{match.group(2)}{match.group(3)}{pending.pop(key)}{comment}"
    if pending:
        lines[last_key + 1:last_key + 1] = [f"{k} = {v}" for k, v in pending.items()]
    return "\n".join(lines) + ("\n" if trailing_newline else "")


def modules_state(text: str) -> str:
    states = []
    for line in text.splitlines():
        line = strip_comment(line)
        match = re.fullmatch(r"(load|noload|preload|require)\s*=>?\s*chan_echolink\.so", line, re.I)
        if match:
            states.append(match.group(1).lower())
    if "noload" in states:
        return "disabled"
    if states:
        return "enabled"
    return "automatic-or-unspecified"


def set_module_state(text: str, enabled: bool) -> str:
    want = "load" if enabled else "noload"
    lines = text.splitlines()
    out = []
    replaced = False
    for line in lines:
        bare = strip_comment(line)
        if re.fullmatch(r"(load|noload|preload|require)\s*=>?\s*chan_echolink\.so", bare, re.I):
            if replaced:
                continue  # drop duplicates so a later noload can't win
            comment = ""
            cut = re.search(r"(\s*;.*)$", line)
            if cut:
                comment = cut.group(1)
            out.append(f"{want} = chan_echolink.so{comment}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        bounds = next(((s, e) for name, s, e in sections(out) if name.lower() == "modules"), None)
        entry = f"{want} = chan_echolink.so"
        if bounds is None:
            out += ["", "[modules]", entry]
        else:
            out.insert(bounds[1], entry)
    return "\n".join(out) + "\n"


def local_nodes(rpt_text: str) -> list[str]:
    return [name for name, _s, _e in sections(rpt_text.splitlines()) if re.fullmatch(r"\d{3,7}", name)]


def node_header(rpt_text: str, node: str) -> str | None:
    for line in rpt_text.splitlines():
        match = SECTION_RE.match(line)
        if match and match.group(1).strip() == node:
            return line.strip()
    return None


def template_of(rpt_text: str, node: str) -> str | None:
    header = node_header(rpt_text, node) or ""
    match = re.search(r"\(([^)!]*)\)", header)
    return match.group(1).strip() if match and match.group(1).strip() else None


def parse_db(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


def node_gains(rpt_text: str, node: str) -> dict[str, Any]:
    _sec, values = read_section(rpt_text, node)
    template = template_of(rpt_text, node)
    tvalues = read_section(rpt_text, template)[1] if template else {}
    result: dict[str, Any] = {}
    for key, default, label in (("erxgain", DEFAULT_RX_GAIN, "rx"), ("etxgain", DEFAULT_TX_GAIN, "tx")):
        if key in values:
            source, raw = "node", values[key]
        elif key in tvalues:
            source, raw = "template", tvalues[key]
        else:
            source, raw = "default", None
        parsed = parse_db(raw)
        result[label] = {"db": parsed if parsed is not None else default, "source": source,
                         "valid": raw is None or parsed is not None}
    return result


# ---------------------------------------------------------------- validation

CALL_RE = re.compile(r"^(?=[A-Z0-9]*\d)[A-Z0-9]{3,8}-[LR]$")
TEXT_RE = re.compile(r"^[^\x00-\x1f\x7f;\[\]\\]{1,40}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}$")


def _num(value: Any, low: float, high: float, label: str) -> str:
    try:
        number = float(str(value).strip())
    except ValueError:
        raise SetupError(f"{label} must be a number.") from None
    if not (low <= number <= high):
        raise SetupError(f"{label} must be between {low:g} and {high:g}.")
    return f"{number:g}" if label not in ("Latitude", "Longitude") else f"{number:.4f}".rstrip("0").rstrip(".")


def validate_field(key: str, value: Any, nodes: list[str]) -> str:
    kind = FIELDS[key]
    text = str(value if value is not None else "").strip()
    if kind == "call":
        text = text.upper()
        if not CALL_RE.match(text):
            raise SetupError("EchoLink callsign must be your callsign with -L (link) or -R (repeater), e.g. N0CALL-L.")
        return text
    if kind == "password":
        raw = str(value if value is not None else "")
        if not raw or len(raw) > 64 or raw != raw.strip() or re.search(r"[\x00-\x1f\x7f;]", raw):
            raise SetupError("EchoLink password must be 1-64 characters with no spaces at the ends, semicolons or control characters.")
        return raw
    if kind == "text":
        if not TEXT_RE.match(text):
            raise SetupError(f"{key.upper() if key == 'qth' else key.capitalize()} must be 1-40 characters without ; [ ] or \\.")
        return text
    if kind == "email":
        if not EMAIL_RE.match(text):
            raise SetupError("Enter the email address registered with EchoLink.")
        return text
    if kind == "elnode":
        if not re.fullmatch(r"[1-9]\d{0,6}", text):
            raise SetupError("EchoLink node number must be the 1-7 digit number EchoLink assigned to you.")
        return text
    if kind == "astnode":
        if text not in nodes:
            raise SetupError("Choose an AllStar node configured on this server.")
        return text
    if kind == "maxstns":
        return str(int(float(_num(text, 1, 50, "Max stations"))))
    if kind == "lat":
        return _num(text, -90, 90, "Latitude")
    if kind == "lon":
        return _num(text, -180, 180, "Longitude")
    if kind == "freq":
        return _num(text, 0, 2000, "Frequency")
    if kind == "tone":
        return _num(text, 0, 300, "CTCSS tone")
    if kind in ("digit9", "digit8"):
        top = 9 if kind == "digit9" else 8
        if not re.fullmatch(r"\d", text) or int(text) > top:
            raise SetupError(f"{key.capitalize()} must be a whole number 0-{top}.")
        return text
    raise SetupError("Unsupported field.")


def validate_gain(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise SetupError(f"{label} gain must be a number of dB.") from None
    if number != number or not (GAIN_MIN <= number <= GAIN_MAX):
        raise SetupError(f"{label} gain must be between {GAIN_MIN:g} and +{GAIN_MAX:g} dB.")
    return round(number * 2) / 2  # 0.5 dB steps


def clip_warnings(rx: float, tx: float) -> list[str]:
    out = []
    if rx > CLIP_WARN_DB:
        out.append(f"RX gain above +{CLIP_WARN_DB:g} dB may clip loud EchoLink stations.")
    if tx > CLIP_WARN_DB:
        out.append(f"TX gain above +{CLIP_WARN_DB:g} dB may clip audio sent to EchoLink.")
    return out


def apply_gain_to_samples(samples: list[int], db: float) -> list[int]:
    """Mirror of ast_frame_adjust_volume_float() for 16-bit signed linear audio:
    scale by 10^(dB/20) and saturate. Used by the self-test clipping checks."""
    factor = pow(10.0, db / 20.0)
    return [max(-32768, min(32767, int(s * factor))) for s in samples]


# ---------------------------------------------------------------- system

def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def in_container(argv: list[str]) -> list[str]:
    """Run argv inside the Asterisk container on Docker installs, else natively."""
    return [DOCKER, "exec", CONTAINER, *argv] if CONTAINER else argv


def configure_container(profile_path: str) -> None:
    """Point every path and command at the Docker install described by the
    root-owned provisioning profile. Refuse anything that is not a plain file."""
    global CONTAINER, ECHOLINK_CONF, CUSTOM_ECHOLINK_CONF, MODULES_CONF, RPT_CONF, ASTERISK_CONF
    import importlib.util
    spec = importlib.util.spec_from_file_location("asr_echolink_backend", Path(__file__).with_name("asr-provisioning-backend.py"))
    if not spec or not spec.loader:
        raise SetupError("The ASR host service is incomplete. Run the ASR updater on the Docker host.")
    backend = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = backend
    try:
        spec.loader.exec_module(backend)
        profile = backend.load_profile(Path(profile_path))
    except Exception:
        raise SetupError("The ASR Docker setup could not be read. Run the ASR updater on the Docker host.") from None
    if profile is None:
        raise SetupError("The ASR Docker setup could not be read. Run the ASR updater on the Docker host.")
    root = Path(profile.asterisk_config)
    CONTAINER = profile.asterisk_container
    ECHOLINK_CONF = root / "echolink.conf"
    CUSTOM_ECHOLINK_CONF = root / "custom" / "echolink.conf"
    MODULES_CONF = root / "modules.conf"
    RPT_CONF = root / "rpt.conf"
    ASTERISK_CONF = root / "asterisk.conf"
    check_container_files()


def check_container_files() -> None:
    # The config directory is shared with the container: never follow a link
    # out of it, and never back up or edit anything but plain files.
    for path in (ECHOLINK_CONF, CUSTOM_ECHOLINK_CONF, MODULES_CONF, RPT_CONF, ASTERISK_CONF):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SetupError(f"{path.name} in the Asterisk configuration folder is not a plain file, so ASR will not touch it.")


def asterisk(command: str, timeout: int = 10) -> tuple[bool, str]:
    try:
        proc = subprocess.run(in_container([ASTERISK, "-rx", command]), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    return proc.returncode == 0, proc.stdout


def module_path() -> Path:
    if MODULE_PATH is not None:
        return MODULE_PATH
    text = read_text(ASTERISK_CONF) or ""
    match = re.search(r"(?m)^\s*astmoddir\s*=>?\s*(/[^\s;]+)", text)
    dirs = ([match.group(1)] if match else []) + list(MODULE_DIR_CANDIDATES)
    for directory in dirs:
        candidate = Path(directory) / MODULE
        if candidate.is_file():
            return candidate
    return Path(dirs[0]) / MODULE


def module_installed() -> bool:
    if CONTAINER and MODULE_PATH is None:
        text = read_text(ASTERISK_CONF) or ""
        match = re.search(r"(?m)^\s*astmoddir\s*=>?\s*(/[^\s;]+)", text)
        # asterisk.conf is shared with the container: use its module folder
        # only when it is a plain absolute path, and check one fixed file name.
        configured = match.group(1) if match else ""
        safe = re.fullmatch(r"/[A-Za-z0-9._/-]{1,200}", configured) and ".." not in configured.split("/")
        dirs = ([configured] if safe else []) + list(MODULE_DIR_CANDIDATES)
        candidates = [f"{directory.rstrip('/')}/{MODULE}" for directory in dirs]
        try:
            proc = subprocess.run(in_container(["ls", "-d", "--", *candidates]),
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return False
        # ls exits non-zero when any candidate is missing; one listed is enough.
        return any(line.endswith("/" + MODULE) for line in proc.stdout.splitlines())
    return module_path().is_file()


def module_loaded() -> bool:
    ok, out = asterisk(f"module show like {MODULE}")
    return ok and bool(re.search(r"(?im)^chan_echolink\.so\s+.*\bRunning\b", out))


def asterisk_running() -> bool:
    ok, out = asterisk("core show version", timeout=6)
    return ok and "Asterisk" in out


def atomic_write(path: Path, text: str, private: bool = False) -> None:
    """private=True drops world access (the file holds the EchoLink password)."""
    info = path.stat() if path.exists() else None
    tmp = path.with_name(f".{path.name}.asr-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    if info is not None:
        os.chmod(tmp, stat.S_IMODE(info.st_mode) & (0o770 if private else 0o7777))
        try:
            os.chown(tmp, info.st_uid, info.st_gid)
        except PermissionError:
            pass
    else:
        # New file: match the ownership of its directory (root:asterisk on ASL3)
        # so the asterisk user can read it.
        parent = path.parent.stat()
        os.chmod(tmp, 0o640)
        try:
            os.chown(tmp, 0 if os.geteuid() == 0 else -1, parent.st_gid)
        except PermissionError:
            pass
    os.replace(tmp, path)


def secure_dir(path: Path, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise SetupError("Unsafe backup or log directory.")
    os.chmod(path, mode)


def backup(reason: str) -> str:
    secure_dir(BACKUP_ROOT, 0o700)
    while True:
        # Derive both fields from one clock sample. Two samples can straddle
        # a second boundary and sort a new backup before the original set.
        seconds, nanos = divmod(time.time_ns(), 1_000_000_000)
        backup_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(seconds)) + f"-{nanos:09d}"
        target = BACKUP_ROOT / backup_id
        try:
            target.mkdir(mode=0o700)
            break
        except FileExistsError:
            continue
    manifest = {"id": backup_id, "reason": reason, "epoch": int(time.time()), "files": []}
    for path in (ECHOLINK_CONF, MODULES_CONF, RPT_CONF):
        if path.is_file():
            dest = target / path.name
            shutil.copyfile(path, dest)
            os.chmod(dest, 0o600)
            manifest["files"].append(path.name)
    (target / "manifest.json").write_text(json.dumps(manifest))
    os.chmod(target / "manifest.json", 0o600)
    sets = sorted(p for p in BACKUP_ROOT.iterdir() if p.is_dir() and not p.is_symlink())
    # Always keep the oldest set: it is the configuration from before ASR ever
    # touched EchoLink, the one an operator most needs to get back to.
    for old in sets[1:-(KEEP_BACKUPS - 1)]:
        shutil.rmtree(old, ignore_errors=True)
    return backup_id


def list_backups() -> list[dict[str, Any]]:
    if not BACKUP_ROOT.is_dir():
        return []
    rows = []
    for path in sorted(BACKUP_ROOT.iterdir(), reverse=True):
        try:
            manifest = json.loads((path / "manifest.json").read_text())
        except (OSError, ValueError):
            continue
        rows.append({"id": manifest.get("id", path.name), "reason": str(manifest.get("reason", ""))[:60],
                     "epoch": int(manifest.get("epoch", 0)), "files": manifest.get("files", [])})
    return rows


def restore(backup_id: str) -> list[str]:
    if not re.fullmatch(r"\d{8}-\d{6}-\d{9}", backup_id or ""):
        raise SetupError("Unknown backup.")
    source = BACKUP_ROOT / backup_id
    if not source.is_dir() or source.is_symlink():
        raise SetupError("Unknown backup.")
    restored = []
    for path in (ECHOLINK_CONF, MODULES_CONF, RPT_CONF):
        saved = source / path.name
        if saved.is_file():
            atomic_write(path, saved.read_text(encoding="utf-8", errors="replace"))
            restored.append(path.name)
    return restored


def audit(event: dict[str, Any]) -> None:
    for key in list(event):
        if key in SECRET_KEYS or "password" in key.lower():
            event.pop(key)
    secure_dir(AUDIT_LOG.parent, 0o750)
    record = {"schema": 1, "epoch": int(time.time()), **event}
    fd = os.open(AUDIT_LOG, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o640)
    try:
        os.write(fd, (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(fd)


class Lock:
    def __enter__(self):
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd)
            raise SetupError("Another EchoLink change is in progress. Try again in a moment.") from None
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def asr_has_applied() -> bool:
    """True once ASR itself has saved EchoLink settings on this node."""
    try:
        with AUDIT_LOG.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("action") == "apply" and row.get("result") == "ok":
                    return True
    except OSError:
        pass
    return False


def hand_made(config: dict[str, Any]) -> bool:
    """Docker installs: a working EchoLink setup that ASR did not write (made
    by hand). ASR keeps it and asks before changing it."""
    return bool(CONTAINER) and config.get("configured") is True and not asr_has_applied()


HAND_MADE_WARNING = ("EchoLink was already set up on this node outside ASR. ASR keeps that setup as it is; "
                     "saving changes here backs it up first.")
HAND_MADE_CONFIRM = ("EchoLink is already set up on this node outside ASR. Confirm to change that setup; "
                     "ASR backs it up first and only changes the fields you edited.")


# ---------------------------------------------------------------- status

def config_view(text: str | None, nodes: list[str]) -> dict[str, Any]:
    if text is None:
        return {"present": False, "section": None, "fields": {}, "passwordSet": False, "configured": False,
                "missing": ["echolink.conf"]}
    section, values = read_section(text)
    fields = {k: values.get(k, "") for k in FIELDS if k not in SECRET_KEYS}
    password_set = values.get("pwd", "").upper() not in PLACEHOLDERS
    missing = []
    if not CALL_RE.match(values.get("call", "").upper()):
        missing.append("call")
    if not password_set:
        missing.append("pwd")
    if not re.fullmatch(r"[1-9]\d{0,6}", values.get("node", "")):
        missing.append("node")
    if values.get("astnode", "") not in nodes:
        missing.append("astnode")
    for key in ("name", "qth", "email"):
        if values.get(key, "").upper() in PLACEHOLDERS:
            missing.append(key)
    for key in ("call", "name", "qth", "email"):
        if fields.get(key, "").upper() in PLACEHOLDERS:
            fields[key] = ""
    if fields.get("node") in ("000000",):
        fields["node"] = ""
    return {"present": True, "section": section, "fields": fields, "passwordSet": password_set,
            "configured": not missing, "missing": missing,
            "port": values.get("port", "5198"), "context": values.get("context", "radio-secure")}


def active_sessions() -> int | None:
    """Count of connected EchoLink stations, or None when it cannot be read."""
    ok, out = asterisk("core show channels concise")
    if not ok:
        return None
    count = 0
    for line in out.splitlines():
        fields = line.split("!")
        if fields[0].lower().startswith("echolink/") and len(fields) > 4 and fields[4] == "Up":
            count += 1
    return count


def status() -> dict[str, Any]:
    rpt_text = read_text(RPT_CONF) or ""
    nodes = local_nodes(rpt_text)
    modules_text = read_text(MODULES_CONF)
    config = config_view(read_text(ECHOLINK_CONF), nodes)
    custom = read_text(CUSTOM_ECHOLINK_CONF)
    custom_keys = sorted(set(read_section(custom)[1]) & set(FIELDS)) if custom else []
    running = asterisk_running()
    loaded = running and module_loaded()
    installed = module_installed()
    config_state = modules_state(modules_text) if modules_text is not None else "unknown"
    gains = {}
    astnode = config["fields"].get("astnode") if config["fields"].get("astnode") in nodes else (nodes[0] if nodes else None)
    if astnode:
        gains = node_gains(rpt_text, astnode)
    if not installed:
        state, reason = "missing", "The ASL3 EchoLink driver (chan_echolink.so) is not installed. Update the asl3-asterisk package."
    elif not config["configured"]:
        state, reason = "needs-setup", "EchoLink needs your callsign, password and node details."
    elif config_state == "disabled" and not loaded:
        state, reason = "disabled", "EchoLink is configured but disabled."
    elif not running:
        state, reason = "asterisk-down", "Asterisk is not running."
    elif not loaded:
        state, reason = "not-loaded", "EchoLink is enabled but the driver is not running. Check the callsign, password and ports."
    else:
        state, reason = "running", "EchoLink driver is running. Use Diagnose to confirm directory registration."
    warnings = []
    if hand_made(config):
        config["origin"] = "hand-made"
        warnings.append(HAND_MADE_WARNING)
    if custom_keys:
        warnings.append("custom/echolink.conf also sets: " + ", ".join(custom_keys) + ". ASR edits echolink.conf only.")
    if gains:
        warnings += clip_warnings(gains["rx"]["db"], gains["tx"]["db"])
    return {"ok": True, "state": state, "reason": reason, "installed": installed, "configState": config_state,
            "loaded": loaded, "asteriskRunning": running,
            "activeSessions": active_sessions() if loaded else (0 if running else None), "config": config, "localNodes": nodes,
            "gainNode": astnode, "gains": gains,
            "gainLimits": {"min": GAIN_MIN, "max": GAIN_MAX, "step": 0.5,
                           "defaultRx": DEFAULT_RX_GAIN, "defaultTx": DEFAULT_TX_GAIN, "clipWarn": CLIP_WARN_DB},
            "warnings": warnings, "backups": list_backups()[:KEEP_BACKUPS]}


def udp_ports_from_proc(text: str) -> set[int]:
    """Local UDP ports from /proc/net/udp{,6} text (hex address:port column)."""
    ports = set()
    for line in text.splitlines():
        cols = line.split()
        if len(cols) > 2 and ":" in cols[1] and cols[0].endswith(":"):
            try:
                ports.add(int(cols[1].rsplit(":", 1)[1], 16))
            except ValueError:
                continue
    return ports


def port_listening(port: str) -> bool:
    if CONTAINER:
        # The container may not ship ss; its own /proc/net shows its sockets.
        try:
            proc = subprocess.run(in_container(["cat", "/proc/net/udp", "/proc/net/udp6"]),
                                  capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return port.isdigit() and int(port) in udp_ports_from_proc(proc.stdout)
    try:
        out = subprocess.run(["ss", "-Hlun"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    for line in out.splitlines():
        cols = line.split()
        if len(cols) > 3 and cols[3].rsplit(":", 1)[-1] == port:
            return True
    return False


def tcp_reachable(host: str, port: int = 5200, timeout: float = 4.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def recent_errors(limit: int = 6) -> list[str]:
    if CONTAINER:
        try:
            proc = subprocess.run(in_container(["tail", "-c", str(512 * 1024), str(MESSAGES_LOG)]),
                                  capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return []
        tail = proc.stdout.decode("utf-8", "replace").splitlines() if proc.returncode == 0 else []
    else:
        try:
            with MESSAGES_LOG.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 512 * 1024))
                tail = handle.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return []
    hits = [line for line in tail if "chan_echolink" in line and re.search(r"\b(ERROR|WARNING)\b", line)]
    clean = []
    for line in hits[-limit:]:
        line = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>", line)  # never echo peer addresses
        clean.append(line[-220:])
    return clean


def diagnose() -> dict[str, Any]:
    result = status()
    cfg = result["config"]
    port = str(cfg.get("port") or "5198")
    checks = []
    checks.append({"id": "module", "ok": result["loaded"], "label": "EchoLink driver running"})
    rtp = int(port) if port.isdigit() else 5198
    checks.append({"id": "udp", "ok": port_listening(str(rtp)) and port_listening(str(rtp + 1)),
                   "label": f"Listening on UDP {rtp} and {rtp + 1}",
                   "help": f"Forward UDP {rtp}-{rtp + 1} from your router to this node."})
    _sec, values = read_section(read_text(ECHOLINK_CONF) or "")
    server = values.get("server1", DEFAULTS["server1"])
    reachable = bool(re.fullmatch(r"[A-Za-z0-9.-]{1,253}", server)) and tcp_reachable(server)
    checks.append({"id": "directory", "ok": reachable, "label": "EchoLink directory reachable (TCP 5200)",
                   "help": "Allow outbound TCP 5200 to the EchoLink servers."})
    registered = None
    if result["loaded"] and cfg["fields"].get("node"):
        ok, out = asterisk(f"echolink dbget nodename {cfg['fields']['node']}")
        call = (cfg["fields"].get("call") or "").upper()
        registered = bool(ok and call and re.search(rf"^\s*\d+\|{re.escape(call)}\|", out, re.M))
    checks.append({"id": "registration", "ok": registered, "label": "Listed in the EchoLink directory",
                   "help": "Registration can take up to 6 minutes after a change. A wrong password or callsign keeps the node unlisted."})
    result["checks"] = checks
    result["recentErrors"] = recent_errors()
    return result


# ---------------------------------------------------------------- changes

def reload_echolink(was_loaded: bool) -> bool:
    if was_loaded:
        asterisk(f"module unload {MODULE}", timeout=20)
    asterisk(f"module load {MODULE}", timeout=20)
    for _ in range(10):
        if module_loaded():
            return True
        time.sleep(0.5)
    return False


def require_confirm(payload: dict[str, Any], loaded: bool) -> None:
    if loaded and payload.get("confirmDisrupt") is not True:
        raise SetupError("This change reloads EchoLink and drops active EchoLink connections. Confirm to continue.")


def do_apply(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    allowed = set(FIELDS) | {"enable", "confirmDisrupt"}
    if set(payload) - allowed:
        raise SetupError("Request contains unsupported fields.")
    rpt_text = read_text(RPT_CONF) or ""
    nodes = local_nodes(rpt_text)
    current_text = read_text(ECHOLINK_CONF)
    section, current = read_section(current_text or "")
    updates: dict[str, str] = {}
    for key in FIELDS:
        if key not in payload:
            continue
        if key == "pwd" and (payload[key] is None or payload[key] == ""):
            continue  # blank keeps the stored password
        updates[key] = validate_field(key, payload[key], nodes)
    merged = {**current, **updates}
    if merged.get("pwd", "").upper() in PLACEHOLDERS:
        raise SetupError("Enter your EchoLink password.")
    for key in ("call", "name", "qth", "email", "node", "astnode"):
        if key not in updates:
            validate_field(key, merged.get(key, ""), nodes)
    enable = payload.get("enable", True) is True
    if not module_installed() and enable:
        raise SetupError("The ASL3 EchoLink driver (chan_echolink.so) is not installed. Update the asl3-asterisk package.")
    loaded = module_loaded()
    if enable and current_text is not None and section is not None \
            and set_keys(current_text, section, updates) == current_text \
            and not (ECHOLINK_CONF.exists() and ECHOLINK_CONF.stat().st_mode & 0o007) \
            and modules_state(read_text(MODULES_CONF) or "") == "enabled" \
            and (loaded or not asterisk_running()):
        result = status()
        result["noChange"] = True
        result["message"] = "Nothing changed. These settings are already saved, so EchoLink was not reloaded."
        return result
    require_confirm(payload, loaded)
    original = hand_made(config_view(current_text, nodes))
    if original and payload.get("confirmDisrupt") is not True:
        raise SetupError(HAND_MADE_CONFIRM)
    with Lock():
        backup_id = backup("original EchoLink setup (made outside ASR)" if original else "before EchoLink setup")
        try:
            base = current_text if current_text is not None else ""
            if current_text is None or section is None:
                fill = {k: v for k, v in DEFAULTS.items() if k not in updates}
                new_text = set_keys(base, "el0", {**updates, **fill})
                section = "el0"
            else:
                new_text = set_keys(base, section, updates)
            if new_text != base or (ECHOLINK_CONF.exists() and ECHOLINK_CONF.stat().st_mode & 0o007):
                atomic_write(ECHOLINK_CONF, new_text, private=True)
            modules_text = read_text(MODULES_CONF) or ""
            if enable and modules_state(modules_text) != "enabled":
                atomic_write(MODULES_CONF, set_module_state(modules_text, True))
            running = asterisk_running()
            ok = True
            if enable and running:
                ok = reload_echolink(loaded)
            elif not enable and loaded:
                asterisk(f"module unload {MODULE}", timeout=20)
            if not ok:
                restore(backup_id)
                if loaded:
                    reload_echolink(False)
                audit({"action": "apply", "actor": actor, "result": "rolled-back", "backup": backup_id,
                       "fields": sorted(k for k in updates if k not in SECRET_KEYS), "secretChanged": "pwd" in updates})
                raise SetupError("EchoLink did not start with these settings, so the previous configuration was restored. "
                                 "Check the callsign, password and node number.")
        except SetupError:
            raise
        except Exception:
            restore(backup_id)
            audit({"action": "apply", "actor": actor, "result": "rolled-back", "backup": backup_id})
            raise SetupError("EchoLink settings could not be saved; the previous configuration was restored.") from None
    audit({"action": "apply", "actor": actor, "result": "ok", "backup": backup_id, "fields": sorted(k for k in updates if k not in SECRET_KEYS), "secretChanged": "pwd" in updates,
           "enabled": enable, "asteriskRunning": running})
    result = status()
    result["backup"] = backup_id
    result["message"] = ("EchoLink settings saved and the driver is running." if enable and running and ok
                         else "EchoLink settings saved. They take effect when Asterisk starts." if enable
                         else "EchoLink settings saved.")
    return result


def do_gain(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    if set(payload) - {"rx", "tx", "node"}:
        raise SetupError("Request contains unsupported fields.")
    rx = validate_gain(payload.get("rx"), "RX")
    tx = validate_gain(payload.get("tx"), "TX")
    rpt_text = read_text(RPT_CONF)
    if rpt_text is None:
        raise SetupError("rpt.conf was not found.")
    nodes = local_nodes(rpt_text)
    node = str(payload.get("node") or "")
    if node not in nodes:
        raise SetupError("Choose an AllStar node configured on this server.")
    with Lock():
        backup_id = backup("before EchoLink gain change")
        new_text = set_keys(rpt_text, node, {"erxgain": f"{rx:.1f}", "etxgain": f"{tx:.1f}"})
        atomic_write(RPT_CONF, new_text)
        check = node_gains(read_text(RPT_CONF) or "", node)
        if check["rx"]["db"] != rx or check["tx"]["db"] != tx or check["rx"]["source"] != "node":
            restore(backup_id)
            raise SetupError("The gain could not be written; the previous rpt.conf was restored.")
        applied_live = False
        if asterisk_running():
            ok, out = asterisk("module reload app_rpt.so", timeout=20)
            applied_live = ok and not re.search(r"(?i)\b(error|fail)", out)
            if not applied_live:
                restore(backup_id)
                asterisk("module reload app_rpt.so", timeout=20)
                audit({"action": "gain", "actor": actor, "result": "rolled-back", "backup": backup_id, "node": node})
                raise SetupError("app_rpt did not accept the reload, so the previous gain was restored.")
    audit({"action": "gain", "actor": actor, "result": "ok", "backup": backup_id, "node": node, "rx": rx, "tx": tx,
           "live": applied_live})
    result = status()
    result["backup"] = backup_id
    result["gainApplied"] = {"node": node, "rx": rx, "tx": tx, "live": applied_live}
    result["message"] = ("Gain saved and applied without dropping links." if applied_live
                         else "Gain saved. It applies when Asterisk starts.")
    result["warnings"] = clip_warnings(rx, tx) + [w for w in result["warnings"] if "clip" not in w]
    return result


def do_enable(payload: dict[str, Any], actor: str, enable: bool) -> dict[str, Any]:
    if set(payload) - {"confirmDisrupt"}:
        raise SetupError("Request contains unsupported fields.")
    loaded = module_loaded()
    if enable:
        if not module_installed():
            raise SetupError("The ASL3 EchoLink driver (chan_echolink.so) is not installed. Update the asl3-asterisk package.")
        if not config_view(read_text(ECHOLINK_CONF), local_nodes(read_text(RPT_CONF) or ""))["configured"]:
            raise SetupError("Finish EchoLink setup before enabling it.")
    else:
        require_confirm(payload, loaded)
    with Lock():
        backup_id = backup("before EchoLink " + ("enable" if enable else "disable"))
        modules_text = read_text(MODULES_CONF) or ""
        atomic_write(MODULES_CONF, set_module_state(modules_text, enable))
        ok = True
        if asterisk_running():
            if enable and not loaded:
                ok = reload_echolink(False)
            elif not enable and loaded:
                asterisk(f"module unload {MODULE}", timeout=20)
                ok = not module_loaded()
        if not ok:
            restore(backup_id)
            audit({"action": "enable" if enable else "disable", "actor": actor, "result": "rolled-back", "backup": backup_id})
            raise SetupError("EchoLink did not " + ("start" if enable else "stop") + "; the previous configuration was restored.")
    audit({"action": "enable" if enable else "disable", "actor": actor, "result": "ok", "backup": backup_id})
    result = status()
    result["backup"] = backup_id
    result["message"] = "EchoLink enabled." if enable else "EchoLink disabled."
    return result


def do_rollback(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    if set(payload) - {"backupId", "confirmDisrupt"}:
        raise SetupError("Request contains unsupported fields.")
    loaded = module_loaded()
    require_confirm(payload, loaded)
    backup_id = str(payload.get("backupId") or "")
    with Lock():
        safety = backup("before rollback")
        restored = restore(backup_id)
        if asterisk_running():
            asterisk("module reload app_rpt.so", timeout=20)
            want = modules_state(read_text(MODULES_CONF) or "") != "disabled"
            if want:
                reload_echolink(loaded)
            elif loaded:
                asterisk(f"module unload {MODULE}", timeout=20)
    audit({"action": "rollback", "actor": actor, "result": "ok", "backup": backup_id, "safety": safety,
           "restored": restored})
    result = status()
    result["backup"] = safety
    result["message"] = "Restored the selected backup. A backup of the replaced settings was kept."
    return result


# ---------------------------------------------------------------- entry

def read_request() -> dict[str, Any]:
    raw = sys.stdin.buffer.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        raise SetupError("Request is too large.")
    if not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        raise SetupError("Request is not valid JSON.") from None
    if not isinstance(payload, dict):
        raise SetupError("Request must be an object.")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("verb", choices=["status", "diagnose", "apply", "gain", "enable", "disable", "rollback", "backups"])
    parser.add_argument("--actor", default="")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        print(json.dumps({"ok": False, "error": "Invalid EchoLink setup command."}))
        return 2
    actor = args.actor
    try:
        profile_path = os.environ.get(PROFILE_ENV, "")
        if profile_path:
            configure_container(profile_path)
        if args.verb in ("status", "diagnose", "backups"):
            if args.verb == "status":
                result = status()
            elif args.verb == "diagnose":
                result = diagnose()
            else:
                result = {"ok": True, "backups": list_backups()}
        else:
            if not re.fullmatch(r"[A-Za-z0-9_.@+-]{1,80}", actor):
                raise SetupError("Missing actor.")
            if os.geteuid() != 0:
                raise SetupError("EchoLink changes require root.")
            payload = read_request()
            if args.verb == "apply":
                result = do_apply(payload, actor)
            elif args.verb == "gain":
                result = do_gain(payload, actor)
            elif args.verb in ("enable", "disable"):
                result = do_enable(payload, actor, args.verb == "enable")
            else:
                result = do_rollback(payload, actor)
    except SetupError as exc:
        print(json.dumps({"ok": False, "error": str(exc)[:300]}))
        return 1
    except Exception:  # never leak tracebacks (they can carry request data)
        print(json.dumps({"ok": False, "error": "EchoLink setup failed unexpectedly."}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
