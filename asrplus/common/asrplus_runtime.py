"""Where ASR and Asterisk live on this node: installed directly, or in Docker.

Native is the default and behaves exactly as before. Docker mode is used only
when the installer was run with ``--docker`` (it writes MODE_FILE) *and* ASR's
own root-owned container profile is present and valid. Docker is never
inferred from Docker merely being installed.

In Docker mode the host-side ASRPlus (already root) reaches the containers
only through the fixed argv tables below:

- Asterisk: ``docker exec <asterisk container> /usr/sbin/asterisk -rx <cmd>``
  for an allowlisted command only.
- ASR files: ``docker exec <web container> cat <fixed path>`` (read-only), or a
  direct read of ASR's config volume the profile records.
- While the live feed is open (`ContainerReader`): one open ``docker exec`` per container
  that answers the same reads again and again, the files above and ``rpt lstats <node>``.
  Both scripts are fixed, only read, and end when the feed closes their input.
- ASR helpers: ``docker exec -u www-data <web container> [sudo -n] <helper>``,
  the same way ASR's own web page runs them, so ASR stays the source of truth.
- ASR updates: ASR's host container updater (``queue`` / ``status <job>``).

Container names come only from ASR's root-owned profile, never from a command
or the network. Any mismatch fails closed with a plain message. No container
is ever given the Docker socket.
"""
from __future__ import annotations

import io
import json
import os
import re
import select
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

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
# Answers "give me file number N" for the fixed files named on its command line (path and
# size limit), as a length line and the bytes; -1 when the file cannot be read.
READ_PHP = ('while(($l=fgets(STDIN))!==false){$n=2*(int)$l;'
            '$t=isset($argv[$n+2])?@file_get_contents($argv[$n+1],false,null,0,(int)$argv[$n+2]):false;'
            'if(@fwrite(STDOUT,is_string($t)?strlen($t)."\n".$t:"-1\n")===false)exit;fflush(STDOUT);}')
# Answers "K" with Asterisk's link list K times, a tenth of a second apart. $1 is a checked
# node number. Each list stands between two marker lines; one that failed has no end marker.
LINKS_BEGIN, LINKS_END, LINKS_IDLE = "asrplus-links-begin", "asrplus-links-end", "asrplus-links-idle"
LINKS_ROUNDS = 40
LINKS_SH = ('while read k; do i=0; while [ "$i" -lt "$k" ]; do echo %s; %s -rx "rpt lstats $1" && echo && echo %s; '
            'i=$((i+1)); [ "$i" -lt "$k" ] && sleep 0.1; done; echo %s; done'
            % (LINKS_BEGIN, ASTERISK, LINKS_END, LINKS_IDLE))
# What one status needs from the containers, read side by side (see Runtime.prefetch).
STATUS_FILES = (("astdb", False), ("public-status", False), ("connected-clients", False),
                ("asr-api", False), ("talkers", True))
# The node directory is megabytes and changes about daily; a long-running reader keeps it a minute.
ASTDB_HOLD_SECONDS = 60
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
    reader: object = field(default=None, compare=False, repr=False)  # a ContainerReader while the feed is open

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

    def reader_argv(self, node: str) -> list[str]:
        files = []
        for name, per_node in STATUS_FILES:
            files += [self.web_file_argv(name, node if per_node else "")[-1],
                      str(WEB_FILE_HEAD.get(name, READ_LIMIT))]
        return [self.docker_bin, "exec", "-i", self.web_container, "php", "-r", READ_PHP, "--", *files]

    def links_argv(self, node: str) -> list[str]:
        if not self.docker or not NODE_RE.fullmatch(str(node)):
            raise RuntimeUnavailable("The link list can only be followed for a node number on a Docker node.")
        return [self.docker_bin, "exec", "-i", self.asterisk_container, "/bin/sh", "-c", LINKS_SH,
                "asrplus", str(node)]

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

    def prefetch(self, node: str) -> "Runtime":
        """Docker: start every read one status needs at once, instead of one after another.

        Each is its own `docker exec`, so in a row they add up to more than a second. The
        returned runtime hands out those answers; a failed read fails just as it would alone.
        """
        if not self.docker:
            return self
        command = f"rpt lstats {node}"
        with_pool = ThreadPoolExecutor(max_workers=len(STATUS_FILES) + 1)
        try:
            held = {("asterisk", command): with_pool.submit(self.asterisk, command, 8)}
            for name, per_node in STATUS_FILES:
                read = self._directory if name == "astdb" else self.read_text
                held[(name, str(node) if per_node else "")] = with_pool.submit(
                    read, name, "", str(node) if per_node else "")
        finally:
            with_pool.shutdown(wait=False)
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
        if self.reader:
            text = self.reader.links(command)
            if text is not None:
                return subprocess.CompletedProcess([], 0, text, "")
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
        if self.reader:
            found, text = self.reader.file(name, str(node))
            if found:
                return text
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


class ContainerReader:
    """The live feed's own two open reads into the containers of a Docker node.

    A new `docker exec` costs a tenth of a second or more, and most of one small processor.
    These two stay open while the feed does and wait for a question, so a status needs none.
    Anything that goes wrong here means "not found", and the caller reads the usual way.
    """

    ANSWER_SECONDS = 2.0
    RETRY_SECONDS = 5.0
    FRESH_SECONDS = 0.3

    def __init__(self, rt: Runtime, node: str):
        self.rt, self.node = rt, str(node)
        self.files: subprocess.Popen | None = None
        self.lister: subprocess.Popen | None = None
        self.not_before = {"files": 0.0, "lister": 0.0}
        self.latest: tuple[float, str] | None = None  # when it was asked, and Asterisk's answer
        self.idle = True
        self.answered = threading.Condition()
        self.closed = False

    def open(self) -> None:
        self._running("files", self.rt.reader_argv(self.node))
        self._running("lister", self.rt.links_argv(self.node))

    def close(self) -> None:
        self.closed = True
        for process in (self.files, self.lister):
            if process is not None:
                self._end(process)

    def _end(self, process: subprocess.Popen) -> None:
        process.kill()
        process.wait()
        process.stdin.close()
        if process.args[3] != self.rt.asterisk_container:
            process.stdout.close()  # the link list's own thread closes the other one

    def _running(self, which: str, argv: list[str]) -> subprocess.Popen | None:
        process = getattr(self, which)
        if process is not None and process.poll() is None:
            return process
        if self.closed or time.monotonic() < self.not_before[which]:
            return None
        if process is not None:
            self._end(process)
        self.not_before[which] = time.monotonic() + self.RETRY_SECONDS
        try:
            process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, bufsize=0)
        except OSError:
            return None
        setattr(self, which, process)
        if which == "lister":
            self.idle = True
            threading.Thread(target=self._listen, args=(process,), name="asrplus-link-lists", daemon=True).start()
        return process

    # ASR's files

    def file(self, name: str, node: str) -> tuple[bool, str | None]:
        """(True, text or None) as `read_text` gives it, or (False, None) when this cannot tell."""
        names = [entry[0] for entry in STATUS_FILES]
        if name not in names or node not in {"", self.node}:
            return False, None
        if name == "astdb":
            kept = _ASTDB.get(self.rt.web_container)
            if kept and time.monotonic() - kept[0] < ASTDB_HOLD_SECONDS:
                return True, kept[1]
        process = self._running("files", self.rt.reader_argv(self.node))
        if process is None:
            return False, None
        try:
            process.stdin.write(b"%d\n" % names.index(name))
            text = self._answer(process.stdout.fileno(), time.monotonic() + self.ANSWER_SECONDS)
        except (OSError, ValueError):
            self._end(process)  # its next answer could belong to this question
            return False, None
        if name == "astdb" and text:
            _ASTDB[self.rt.web_container] = (time.monotonic(), text)
        return True, text

    @staticmethod
    def _answer(source: int, deadline: float) -> str | None:
        data, length = bytearray(), None
        while True:
            if length is None and b"\n" in data:
                head, _, rest = bytes(data).partition(b"\n")
                length, data = int(head), bytearray(rest)
                if length < 0:
                    return None
            if length is not None and len(data) >= length:
                return bytes(data).decode("utf-8", "replace")
            if not select.select([source], [], [], max(0.0, deadline - time.monotonic()))[0]:
                raise ValueError("no answer in time")
            chunk = os.read(source, 1 << 20)
            if not chunk:
                raise ValueError("the container closed the read")
            data += chunk

    # Asterisk's link list

    def _listen(self, process: subprocess.Popen) -> None:
        rows, asked = None, 0.0
        with io.BufferedReader(process.stdout) as lines:
            for raw in iter(lines.readline, b""):
                line = raw.decode("utf-8", "replace")
                word = line.strip()
                if word == LINKS_BEGIN:
                    rows, asked = [], time.monotonic()
                elif word == LINKS_END and rows is not None:
                    with self.answered:
                        self.latest, rows = (asked, "".join(rows)), None
                        self.answered.notify_all()
                elif word == LINKS_IDLE:
                    with self.answered:
                        self.idle = True
                elif rows is not None:
                    rows.append(line)

    def follow(self, rounds: int = LINKS_ROUNDS) -> bool:
        """Ask for the link list again and again for some seconds, unless that is already going on."""
        process = self._running("lister", self.rt.links_argv(self.node))
        if process is None:
            return False
        with self.answered:
            if not self.idle:
                return True
            self.idle = False
        try:
            process.stdin.write(b"%d\n" % rounds)
        except (OSError, ValueError):
            process.kill()
            return False
        return True

    def links(self, command: str) -> str | None:
        """Asterisk's answer to `rpt lstats`, at most a moment old; None to ask it the usual way."""
        if command != f"rpt lstats {self.node}":
            return None
        wanted = time.monotonic() - self.FRESH_SECONDS
        with self.answered:
            if self.latest and self.latest[0] >= wanted:
                return self.latest[1]
        if not self.follow(1):
            return None
        with self.answered:
            if self.answered.wait_for(lambda: self.latest and self.latest[0] >= wanted, self.ANSWER_SECONDS):
                return self.latest[1]
        return None

    def signature(self) -> list:
        """Who is linked and how, without the clocks; changes the moment a link does."""
        rows = [line.split() for line in (self.latest[1] if self.latest else "").splitlines()]
        return sorted([row[0], row[-3], row[-1]] for row in rows if len(row) in {5, 6})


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
    return web, asterisk, host_folder(value.get("asrConfig"))


def host_folder(raw: object) -> Path:
    """A settings folder named in ASR's Docker profile, refused unless it is a plain deep path."""
    if (not isinstance(raw, str) or not HOST_PATH_RE.fullmatch(raw)
            or ".." in Path(raw).parts or len(Path(raw).parts) < 3):
        raise RuntimeUnavailable("ASR's Docker profile has an invalid settings folder.")
    return Path(raw)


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
