"""Where ASR and Asterisk live on this node: installed directly, or in Docker.

Native is the default and behaves exactly as before. Docker mode is used only
when the installer was run with ``--docker`` (it writes MODE_FILE) *and* ASR's
own root-owned container profile is present and valid. Docker is never
inferred from Docker merely being installed.

In Docker mode the host-side ASRPlus (already root) reaches the containers
only through the fixed argv tables below:

- Asterisk: ``docker exec <asterisk container> /usr/sbin/asterisk -rx <cmd>``
  for an allowlisted command only.
- Asterisk's link list right after a link command: one fixed ``/bin/sh`` loop
  that repeats ``rpt lstats <node>`` for a few seconds (read-only).
- ASR files: ``docker exec <web container> cat <fixed path>`` (read-only), or a
  direct read of ASR's config volume the profile records.
- ASR helpers: ``docker exec -u www-data <web container> [sudo -n] <helper>``,
  the same way ASR's own web page runs them, so ASR stays the source of truth.
- ASR updates: ASR's host container updater (``queue`` / ``status <job>``).

Container names come only from ASR's root-owned profile, never from a command
or the network. Any mismatch fails closed with a plain message. No container
is ever given the Docker socket.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

MODE_FILE = Path("/etc/asrplus/runtime.json")
PROFILE = Path("/etc/allscan-reimagined/container-provisioning.json")
DOCKER = "/usr/bin/docker"
ASTERISK = "/usr/sbin/asterisk"
CONTAINER_UPDATER = "/usr/local/libexec/allscan-reimagined/asr-container-updater.py"
# Host folder for the dashboard status feed on a Docker node. ASR's Compose
# file mounts it read-only into the web container (a later ASR change).
DOCKER_STATUS_DIR = Path("/run/asrplus-status-feed")
NATIVE_STATUS_DIR = Path("/run/allscan-reimagined")

CONTAINER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
HOST_PATH_RE = re.compile(r"/[A-Za-z0-9_./-]+")
NODE_RE = re.compile(r"[0-9]{3,10}")
JOB_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{8}")
READ_LIMIT = 16 * 1024 * 1024
TIMEOUT = 10

# The only Asterisk commands ASRPlus sends into the Asterisk container.
ASTERISK_ALLOWED = (
    re.compile(r"rpt lstats [0-9]{3,10}"),
    re.compile(r"rpt stats [0-9]{3,10}"),
    re.compile(r"rpt cmd [0-9]{3,10} ilink (?:2|3|8|11|12|13|18) [0-9]{3,10}"),
    re.compile(r"core show channels concise"),
    # Drop Client on a Docker node: ASR's web container has no allscan_wt_clients.sh,
    # so the same two reads and the one exact-channel hangup run in Asterisk itself.
    re.compile(r"iax2 show channels"),
    re.compile(r"channel request hangup IAX2/[A-Za-z0-9_.@:+-]+-[0-9]+"),
)

# Fixed ASR files inside the web container ({node} is checked as a node number).
WEB_FILES = {
    "astdb": "/var/www/html/asr/astdb.txt",
    "connected-clients": "/var/www/html/asr/asr-connected-clients.json",
    "public-status": "/var/www/html/allscan/public-status.json",
    "talkers": "/run/allscan-reimagined/astapi-{node}.json",
    "asr-api": "/opt/asr-source/asr-api.php",
}
# Follows one of those files from inside the web container (which always has PHP): prints it as
# one line each time it is replaced. One long read instead of a new `docker exec` every time.
# It ends by itself, so a reader that goes away never leaves it behind for long.
FOLLOW_SECONDS = 60
FOLLOW_PHP = ('$l="";$e=time()+%d;while(time()<$e){$t=@file_get_contents($argv[1]);'
              'if(is_string($t)&&$t!==""&&$t!==$l){$l=$t;'
              'if(@fwrite(STDOUT,strtr($t,"\r\n","  ")."\n")===false)exit;fflush(STDOUT);}'
              'usleep(100000);}' % FOLLOW_SECONDS)
FOLLOW_FILES = frozenset({"talkers"})
# Right after a link command: Asterisk's link list again and again from one `docker exec`, so a
# new or dropped link is seen without starting another one. $1 is a checked node number. Each
# answer stands between two marker lines; a failed one has no end marker. Ends by itself.
LINKS_BEGIN, LINKS_END = "asrplus-links-begin", "asrplus-links-end"
LINKS_ROUNDS = 40
LINKS_SH = ('i=0; while [ $i -lt %d ]; do echo %s || exit; %s -rx "rpt lstats $1" && echo && echo %s; '
            'i=$((i+1)); sleep 0.1 || exit; done' % (LINKS_ROUNDS, LINKS_BEGIN, ASTERISK, LINKS_END))
# What one status needs from the containers, read side by side (see Runtime.prefetch).
STATUS_FILES = (("astdb", False), ("public-status", False), ("connected-clients", False),
                ("asr-api", False), ("talkers", True))
# The node directory is megabytes and changes about daily; a long-running reader keeps it a minute.
ASTDB_HOLD_SECONDS = 60
RECENT_SECONDS = 3  # see Runtime.prefetch: only while statuses follow a link command
_ASTDB: dict[str, tuple[float, str]] = {}
_ASTDB_LOCK = threading.Lock()
# Files read only from their start (the version line is near the top).
WEB_FILE_HEAD = {"asr-api": 4096}

# Fixed ASR helpers inside the web container, run as ASR's web page runs them.
# name -> (use sudo -n, helper path)
WEB_HELPERS = {
    "asl-ban": (True, "/usr/local/sbin/allscan-reimagined-asl-ban"),
    "global-ban": (True, "/usr/local/sbin/allscan-reimagined-global-ban"),
    "bridge-recovery": (False, "/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery"),
}
NATIVE_HELPERS = {name: path for name, (_sudo, path) in WEB_HELPERS.items()}
# Native-only: the ASR web container (rc.1) ships no such helper or sudo rule.
NATIVE_HELPERS["wt-clients"] = "/usr/local/bin/allscan_wt_clients.sh"

# Container updater states that ASRPlus's update manager does not name itself.
UPDATE_STATE_MAP = {"building": "staging", "authority-stopping": "installing",
                    "authority-restoring": "restoring"}


class RuntimeUnavailable(RuntimeError):
    """Docker mode is set but cannot be used safely. The message is plain words."""


@dataclass(frozen=True)
class Runtime:
    docker: bool = False
    web_container: str = ""
    asterisk_container: str = ""
    asr_config: Path = Path("/etc/allscan-reimagined")
    docker_bin: str = DOCKER
    updater: str = CONTAINER_UPDATER
    runner: object = field(default=None, compare=False, repr=False)
    held: dict | None = field(default=None, compare=False, repr=False)

    # ---------------------------------------------------------- argv tables
    def asterisk_argv(self, command: str) -> list[str]:
        if not self.docker:
            return [ASTERISK, "-rx", command]
        if not any(rule.fullmatch(command) for rule in ASTERISK_ALLOWED):
            raise RuntimeUnavailable("That Asterisk command is not allowed on a Docker node.")
        return [self.docker_bin, "exec", self.asterisk_container, ASTERISK, "-rx", command]

    def helper_argv(self, name: str, args: list[str]) -> list[str]:
        if name not in NATIVE_HELPERS or (self.docker and name not in WEB_HELPERS):
            raise RuntimeUnavailable("That ASR helper is not allowed.")
        clean = [str(item) for item in args]
        if any("\x00" in item or len(item) > 400 for item in clean) or len(clean) > 16:
            raise RuntimeUnavailable("The ASR helper arguments are not allowed.")
        if not self.docker:
            return [NATIVE_HELPERS[name], *clean]
        sudo, helper = WEB_HELPERS[name]
        return ([self.docker_bin, "exec", "-u", "www-data", self.web_container]
                + (["sudo", "-n"] if sudo else []) + [helper, *clean])

    def web_file_argv(self, name: str, node: str = "") -> list[str]:
        if name not in WEB_FILES:
            raise RuntimeUnavailable("That ASR file is not allowed.")
        if "{node}" in WEB_FILES[name] and not NODE_RE.fullmatch(str(node)):
            raise RuntimeUnavailable("The node number is not valid.")
        reader = (["head", "-c", str(WEB_FILE_HEAD[name])] if name in WEB_FILE_HEAD else ["cat"])
        return [self.docker_bin, "exec", self.web_container, *reader,
                WEB_FILES[name].format(node=node)]

    def web_follow_argv(self, name: str, node: str = "") -> list[str]:
        """Follow one fixed ASR file: the same path and node checks as a single read."""
        if name not in FOLLOW_FILES:
            raise RuntimeUnavailable("That ASR file cannot be followed.")
        path = self.web_file_argv(name, node)[-1]
        return [self.docker_bin, "exec", self.web_container, "php", "-r", FOLLOW_PHP, "--", path]

    def updater_argv(self, operation: str, job: str = "") -> list[str]:
        if operation == "queue":
            return [self.updater, "queue"]
        if operation == "rollback":
            return [self.updater, "rollback"]
        if operation == "status" and JOB_RE.fullmatch(job):
            return [self.updater, "status", job]
        raise RuntimeUnavailable("That update operation is not allowed.")

    # ---------------------------------------------------------- running
    def _run(self, argv: list[str], stdin: str = "", timeout: float = TIMEOUT) -> tuple[int, str, str]:
        if self.runner is not None:
            return self.runner(argv, stdin)
        result = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                                timeout=timeout, check=False)
        return result.returncode, result.stdout or "", result.stderr or ""

    def links_follow_argv(self, node: str) -> list[str]:
        if not self.docker or not NODE_RE.fullmatch(str(node)):
            raise RuntimeUnavailable("The link list can only be followed for a node number on a Docker node.")
        return [self.docker_bin, "exec", self.asterisk_container, "/bin/sh", "-c", LINKS_SH, "asrplus", str(node)]

    def prefetch(self, node: str, recent: dict | None = None, skip: frozenset = frozenset(),
                 links: Callable[[], str | None] | None = None) -> "Runtime":
        """Docker: start every read one status needs at once, instead of one after another.

        Each is its own `docker exec`, so in a row they add up to more than a second. The
        returned runtime hands out those answers; a failed read fails just as it would alone.

        Right after a link command the caller passes `recent` (its own dict, kept between
        statuses). Asterisk's link list is then still read every time, but the slower files,
        which a link command does not change, may be up to RECENT_SECONDS old and are read
        again beside the statuses, so a status is as quick as the link list. Names in `skip`
        are not read ahead. `links` gives the newest link list of a running follow (None: none
        that is fresh); it is asked last, when the files are in, so the status shows the links
        as they are when it is sent.
        """
        if not self.docker:
            return self
        command = f"rpt lstats {node}"
        with_pool = ThreadPoolExecutor(max_workers=len(STATUS_FILES) + 1)
        try:
            held = {} if links else {("asterisk", command): with_pool.submit(self.asterisk, command, 8)}
            for name, per_node in STATUS_FILES:
                if name in skip:
                    continue
                read = self._directory if name == "astdb" else self.read_text
                of_node = str(node) if per_node else ""
                if recent is None or per_node:
                    held[(name, of_node)] = with_pool.submit(read, name, "", of_node)
                    continue
                now = time.monotonic()
                kept = [(began, answer) for began, answer in recent.get(name, ())
                        if now - began < RECENT_SECONDS and not (answer.done() and answer.exception())]
                if not kept or now - kept[-1][0] >= RECENT_SECONDS / 2:
                    # Read again beside the statuses, before the old answer is too old to use.
                    kept.append((now, with_pool.submit(read, name, "", "")))
                recent[name] = kept[-2:]
                ready = [answer for _began, answer in recent[name] if answer.done()]
                held[(name, "")] = ready[-1] if ready else recent[name][0][1]
        finally:
            with_pool.shutdown(wait=False)
        if links:
            held[("asterisk", command)] = NewestLinks(self, command, links, list(held.values()))
        return replace(self, held=held)

    def _directory(self, name: str, native_path: str, node: str) -> str | None:
        with _ASTDB_LOCK:
            kept = _ASTDB.get(self.web_container)
            if kept and time.monotonic() - kept[0] < ASTDB_HOLD_SECONDS:
                return kept[1]
            text = self.read_text(name, native_path, node)
            if text:
                _ASTDB[self.web_container] = (time.monotonic(), text)
            return text

    def asterisk(self, command: str, timeout: float = TIMEOUT) -> subprocess.CompletedProcess:
        if self.held and ("asterisk", command) in self.held:
            return self.held[("asterisk", command)].result()
        argv = self.asterisk_argv(command)
        code, out, err = self._run(argv, timeout=timeout)
        return subprocess.CompletedProcess(argv, code, out, err)

    def helper(self, name: str, args: list[str], timeout: float = 45) -> subprocess.CompletedProcess:
        argv = self.helper_argv(name, args)
        code, out, err = self._run(argv, timeout=timeout)
        return subprocess.CompletedProcess(argv, code, out, err)

    def read_text(self, name: str, native_path: str | Path, node: str = "") -> str | None:
        """An ASR file's text, or None when it cannot be read. Never writes."""
        if self.held and (name, str(node)) in self.held:
            return self.held[(name, str(node))].result()
        if not self.docker:
            try:
                return Path(native_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
        try:
            code, out, _err = self._run(self.web_file_argv(name, node))
        except (OSError, subprocess.SubprocessError, RuntimeUnavailable):
            return None
        return out[:READ_LIMIT] if code == 0 else None

    def read_json(self, name: str, native_path: str | Path, node: str = "") -> dict:
        text = self.read_text(name, native_path, node)
        try:
            value = json.loads(text) if text else {}
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def asr_config_path(self) -> Path:
        """ASR's config.json on the host: the volume the profile records."""
        return self.asr_config / "config.json"

    def status_dir(self) -> Path:
        return DOCKER_STATUS_DIR if self.docker else NATIVE_STATUS_DIR

    def update(self, operation: str, offer: dict | None = None, job: str = "") -> dict:
        """Queue or read an ASR update through ASR's host container updater."""
        argv = self.updater_argv(operation, job)
        stdin = json.dumps(offer, separators=(",", ":")) if operation == "queue" else ""
        try:
            _code, out, _err = self._run(argv, stdin=stdin, timeout=60 if operation == "rollback" else 12)
            reply = json.loads(out or "{}")
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"ok": False, "error": "ASR's updater did not answer"}
        if not isinstance(reply, dict):
            return {"ok": False, "error": "ASR's updater answer is invalid"}
        if reply.get("state") in UPDATE_STATE_MAP:
            reply = reply | {"state": UPDATE_STATE_MAP[reply["state"]]}
        return reply


class NewestLinks:
    """Stands in for the link-list read in `Runtime.prefetch`: waits for the files, then looks."""

    def __init__(self, rt: Runtime, command: str, links: Callable[[], str | None], files: list):
        self.rt, self.command, self.links, self.files = rt, command, links, files

    def result(self) -> subprocess.CompletedProcess:
        wait(self.files, timeout=TIMEOUT)
        text = self.links()
        if text is None:
            return self.rt.asterisk(self.command, 8)
        return subprocess.CompletedProcess([], 0, text, "")


NATIVE = Runtime()


def _safe_root_file(path: Path, owner: int) -> dict:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_uid != owner
            or info.st_mode & 0o022 or info.st_nlink != 1):
        raise RuntimeUnavailable(f"{path} must be a root-owned file that only root can change.")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeUnavailable(f"{path} cannot be read.") from error
    if not isinstance(value, dict):
        raise RuntimeUnavailable(f"{path} is not valid.")
    return value


def parse_profile(value: dict) -> tuple[str, str, Path]:
    """Container names and ASR's config volume from ASR's own profile (schema 1)."""
    if value.get("schema") != 1 or value.get("backend") != "container-host":
        raise RuntimeUnavailable("ASR's Docker profile is a version ASRPlus does not know.")
    web, asterisk = value.get("webContainer"), value.get("asteriskContainer")
    if (not isinstance(web, str) or not CONTAINER_RE.fullmatch(web)
            or not isinstance(asterisk, str) or not CONTAINER_RE.fullmatch(asterisk)
            or web == asterisk):
        raise RuntimeUnavailable("ASR's Docker profile does not name two valid containers.")
    raw = value.get("asrConfig")
    if (not isinstance(raw, str) or not HOST_PATH_RE.fullmatch(raw)
            or ".." in Path(raw).parts or len(Path(raw).parts) < 3):
        raise RuntimeUnavailable("ASR's Docker profile has an invalid settings folder.")
    return web, asterisk, Path(raw)


def docker_profile(profile: Path = PROFILE, owner: int = 0) -> tuple[str, str, Path]:
    if not profile.exists() and not profile.is_symlink():
        raise RuntimeUnavailable("ASR's Docker profile is missing; is ASR installed in Docker here?")
    web, asterisk, config = parse_profile(_safe_root_file(profile, owner))
    if config.is_symlink() or not config.is_dir():
        raise RuntimeUnavailable("ASR's Docker settings folder is missing.")
    return web, asterisk, config


def load(mode_file: Path = MODE_FILE, profile: Path = PROFILE, owner: int = 0,
         docker_bin: str = DOCKER, runner=None) -> Runtime:
    """The runtime this node was installed for. Native unless set up with --docker."""
    if not mode_file.exists() and not mode_file.is_symlink():
        return NATIVE if runner is None else Runtime(runner=runner)
    mode = _safe_root_file(mode_file, owner)
    if mode.get("schema") != 1 or mode.get("mode") not in {"native", "docker"}:
        raise RuntimeUnavailable(f"{mode_file} is not valid.")
    if mode["mode"] == "native":
        return NATIVE if runner is None else Runtime(runner=runner)
    web, asterisk, config = docker_profile(profile, owner)
    return Runtime(True, web, asterisk, config, docker_bin, CONTAINER_UPDATER, runner)


DOCKER_UNSUPPORTED = ("This node runs ASR in Docker. ASRPlus on Docker is a member only for now; "
                      "this feature is not available here yet. Nothing was changed.")


def docker_mode(mode_file: Path = MODE_FILE) -> bool:
    """True when this node was installed with --docker (used to refuse features plainly)."""
    try:
        value = json.loads(mode_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get("mode") == "docker"


def for_config(config: dict) -> Runtime:
    """The runtime for an agent config. Tests may point at their own files."""
    if "runtimeFile" not in config and "containerProfile" not in config:
        return load()
    return load(Path(config.get("runtimeFile", MODE_FILE)),
                Path(config.get("containerProfile", PROFILE)),
                owner=int(config.get("runtimeOwner", 0)),
                docker_bin=str(config.get("dockerBin", DOCKER)))


def write_mode(mode: str, mode_file: Path = MODE_FILE) -> None:
    if mode not in {"native", "docker"}:
        raise ValueError("mode is native or docker")
    mode_file.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    staged = mode_file.with_name("." + mode_file.name + ".new")
    staged.write_text(json.dumps({"schema": 1, "mode": mode}) + "\n", encoding="utf-8")
    os.chmod(staged, 0o600)
    os.replace(staged, mode_file)


def main(argv: list[str]) -> int:
    """Installer checks: `check-docker` and `set-mode <native|docker>`."""
    try:
        if argv == ["check-docker"]:
            # Offline tests use a temporary root owned by the test user.
            root = os.environ.get("ASRPLUS_ROOT", "")
            owner = int(os.environ.get("ASRPLUS_TEST_OWNER", "0")) if root else 0
            web, asterisk, _config = docker_profile(Path(root + str(PROFILE)), owner)
            print(f"ASR web container: {web}; Asterisk container: {asterisk}")
            return 0
        if len(argv) == 2 and argv[0] == "set-mode":
            write_mode(argv[1], Path(os.environ.get("ASRPLUS_ROOT", "") + str(MODE_FILE)))
            return 0
    except (RuntimeUnavailable, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print("usage: asrplus_runtime.py check-docker | set-mode <native|docker>",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
