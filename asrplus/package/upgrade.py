#!/usr/bin/env python3
"""Update an installed ASRPlus to the copy that came with this ASR release.

ASR's installer runs this after every ASR update, so ASRPlus is updated on each
node together with ASR, in the same order the nodes take ASR updates. It only
updates an ASRPlus that this package installed. It never installs ASRPlus on a
node that does not have it, never touches an ASRPlus that was set up some other
way, and never moves to an older version.

Every update keeps a backup. If the new files fail their checks, or a service
that was running before does not come back, the backup is put back and the
services that were running are started again.

Usage: upgrade.py <package dir>   (the folder holding lib/, systemd/, web/, VERSION)
Exit: 0 updated, already current, or nothing to do; 1 failed and restored.
Tests set ASRPLUS_ROOT to a temporary root and ASRPLUS_NO_SYSTEM=1.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(os.environ.get("ASRPLUS_ROOT", "/"))
SYSTEM = os.environ.get("ASRPLUS_NO_SYSTEM") != "1"
TOOLS = ["asrplus", "asrplus-agent", "asrplus-bridge-broker", "asrplus-control", "asrplus-remote-endpoint",
         "asrplus-status", "asrplus-report-recorder", "asrplus-update-manager",
         "asrplus-capacity", "asrplus-capacityd", "asrplus-bans", "asrplus-alerts", "asrplus-branding", "asrplus-fast", "asrplus-dtmf", "asrplus-assist", "asrplus-backups", "asrplus-favorites", "asrplus-schedules"]
UNITS = ["asrplus-agent.service", "asrplus-agent.timer", "asrplus-agent.path", "asrplus-bridge-broker.service",
         "asrplus-talker-watcher.service", "asrplus-status.service", "asrplus-report-recorder.service",
         "asrplus-puller.service", "asrplus-update-manager.service", "asrplus-update-manager.timer",
         "asrplus-capacityd.service", "asrplus-capacity-apply.service", "asrplus-capacity-apply.timer",
         "asrplus-idle.service", "asrplus-idle.timer", "asrplus-alerts.service", "asrplus-alerts.timer",
         "asrplus-echolink-logging.service", "asrplus-settings-backup.service",
         "asrplus-settings-backup.timer", "asrplus-settings-backup-upload.service", "asrplus-full-backup.service",
         "asrplus-schedules-apply.service", "asrplus-schedules-resume.service", "asrplus-schedules-resume.timer"]
# Long-running units are checked after the restart; the agent and Update
# Manager services are oneshots their timers start, so never restarted directly.
ONESHOTS = {"asrplus-agent.service", "asrplus-bridge-broker.service", "asrplus-update-manager.service", "asrplus-capacity-apply.service",
            "asrplus-idle.service", "asrplus-alerts.service", "asrplus-settings-backup.service",
            "asrplus-settings-backup-upload.service", "asrplus-full-backup.service", "asrplus-schedules-apply.service",
            # The timer turns itself off when the last timed pause ends, which can be during an update.
            "asrplus-schedules-resume.service", "asrplus-schedules-resume.timer"}
CHECKED = [unit for unit in UNITS if unit not in ONESHOTS]
KEEP_BACKUPS = 3
SETTLE_SECONDS = 8
VERSION = re.compile(r"^[0-9][0-9A-Za-z.+-]{0,31}$")


def path(value: str) -> Path:
    return ROOT / value.lstrip("/")


LIB = "/usr/local/lib/asrplus"
SBIN = "/usr/local/sbin"
UNIT_DIR = "/etc/systemd/system"
WEB = "/var/www/html/asrplus"
LINK = "/var/www/html/asr/asrplus"
SUDOERS = "/etc/sudoers.d/asrplus-web"
BACKUPS = "/var/backups/asrplus"
RESULT = "/var/lib/asrplus/self-update.json"
RUNTIME_MODE = "/etc/asrplus/runtime.json"
# The same drop-ins install.sh --docker writes.
DOCKER_UNITS = ["asrplus-capacity-apply", "asrplus-idle"]
DOCKER_DROPIN = "# ASRPlus on Docker: written by the ASRPlus installer.\n[Service]\nProtectHome=no\n"
# The settings backup only reads the Asterisk folder, which on a Docker host often lives under /home.
DOCKER_READ_DROPIN = "# ASRPlus on Docker: written by the ASRPlus installer.\n[Service]\nProtectHome=read-only\n"
DOCKER_DROPINS = {**{unit: DOCKER_DROPIN for unit in DOCKER_UNITS}, "asrplus-settings-backup": DOCKER_READ_DROPIN}


class UpgradeError(RuntimeError):
    pass


def say(message: str) -> None:
    print(f"ASRPlus: {message}", flush=True)


def version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"[0-9]+", value))


def read_version(folder: Path) -> str:
    try:
        value = (folder / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value if VERSION.match(value) else ""


def verify_package(package: Path) -> str:
    """Check every file against SHA256SUMS; return the digest of the list."""
    sums = package / "SHA256SUMS"
    try:
        listing = sums.read_bytes()
    except OSError as error:
        raise UpgradeError("the ASRPlus files in this release have no checksum list") from error
    listed = set()
    for line in listing.decode("utf-8").splitlines():
        digest, _, name = line.partition("  ")
        name = name.removeprefix("./")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not name or name.startswith("/") or ".." in Path(name).parts:
            raise UpgradeError("the ASRPlus checksum list is malformed")
        with open(package / name, "rb") as handle:
            if hashlib.sha256(handle.read()).hexdigest() != digest:
                raise UpgradeError(f"the ASRPlus file {name} does not match its checksum")
        listed.add(name)
    present = {str(item.relative_to(package)) for item in package.rglob("*")
               if item.is_file() and item.name != "SHA256SUMS"}
    if present - listed:
        raise UpgradeError("the ASRPlus package has files missing from its checksum list")
    if not read_version(package):
        raise UpgradeError("the ASRPlus package has no valid VERSION")
    return hashlib.sha256(listing).hexdigest()


def installed_here() -> str:
    """Return 'ours', 'none' or 'other'."""
    lib = path(LIB)
    owned = 0
    for tool in TOOLS:
        target = path(SBIN) / tool
        if not (target.exists() or target.is_symlink()):
            continue
        if not target.is_symlink() or os.readlink(target) != f"{LIB}/{tool}":
            return "other"
        owned += 1
    if owned and lib.is_dir():
        return "ours"
    return "none" if not owned else "other"


def systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    if not SYSTEM:
        return subprocess.CompletedProcess(["systemctl", *args], 0, "", "")
    result = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=60, check=False)
    if check and result.returncode != 0:
        raise UpgradeError(f"systemctl {' '.join(args)} failed")
    return result


def unit_states() -> dict[str, dict[str, bool]]:
    if not SYSTEM:
        fake = os.environ.get("ASRPLUS_TEST_ACTIVE", "")
        return {unit: {"active": unit in fake.split(","), "enabled": False} for unit in UNITS}
    states = {}
    for unit in UNITS:
        states[unit] = {
            "active": systemctl("is-active", "--quiet", unit, check=False).returncode == 0,
            "enabled": systemctl("is-enabled", "--quiet", unit, check=False).returncode == 0,
        }
    return states


def copy_tree(source: Path, destination: Path) -> None:
    shutil.copytree(source, destination, symlinks=True)


def backup(stamp: str, old_version: str, states: dict) -> Path:
    root = path(BACKUPS)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder = Path(tempfile.mkdtemp(prefix=f"{stamp}-{old_version or 'unknown'}-", dir=root))
    copy_tree(path(LIB), folder / "lib")
    if path(WEB).is_dir():
        copy_tree(path(WEB), folder / "web")
    (folder / "systemd").mkdir()
    for unit in UNITS:
        if (path(UNIT_DIR) / unit).is_file():
            shutil.copy2(path(UNIT_DIR) / unit, folder / "systemd" / unit)
    if path(SUDOERS).is_file():
        shutil.copy2(path(SUDOERS), folder / "asrplus-web.sudoers")
    (folder / "states.json").write_text(json.dumps(states, indent=2) + "\n", encoding="utf-8")
    return folder


def prune_backups(keep: Path) -> None:
    folders = sorted((item for item in path(BACKUPS).iterdir() if item.is_dir()), key=lambda item: item.name)
    for old in folders[:-KEEP_BACKUPS]:
        if old != keep:
            shutil.rmtree(old, ignore_errors=True)


def install_tree(source: Path, destination: Path, *, file_mode) -> None:
    """Put source in place of destination with two renames on one filesystem."""
    staging = destination.with_name(destination.name + ".new")
    previous = destination.with_name(destination.name + ".old")
    for leftover in (staging, previous):
        shutil.rmtree(leftover, ignore_errors=True)
    shutil.copytree(source, staging)
    for item in staging.rglob("*"):
        item.chmod(0o755 if item.is_dir() else file_mode(item))
    staging.chmod(0o755)
    if destination.exists():
        destination.rename(previous)
    staging.rename(destination)
    shutil.rmtree(previous, ignore_errors=True)


def lib_mode(item: Path) -> int:
    return 0o644 if item.suffix in {".py", ".service", ".timer", ".path"} \
        or item.name in {"VERSION", "PACKAGE-SHA256"} else 0o755


def validate_sudoers(file: Path) -> None:
    if not SYSTEM:
        return
    if subprocess.run(["visudo", "-cf", str(file)], capture_output=True, timeout=30, check=False).returncode != 0:
        raise UpgradeError("the new ASRPlus sudoers rule did not validate")


def apply(package: Path, digest: str) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        lib = Path(scratch) / "lib"
        shutil.copytree(package / "lib", lib)
        shutil.copy2(package / "VERSION", lib / "VERSION")
        if (package / "systemd").is_dir():  # adopt compares units in place with these
            shutil.copytree(package / "systemd", lib / "systemd")
        (lib / "PACKAGE-SHA256").write_text(digest + "\n", encoding="utf-8")
        install_tree(lib, path(LIB), file_mode=lib_mode)
    for tool in TOOLS:
        link = path(SBIN) / tool
        if (path(LIB) / tool).is_file() and not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(f"{LIB}/{tool}")
    for unit in UNITS:
        source = package / "systemd" / unit
        if source.is_file():
            target = path(UNIT_DIR) / unit
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            target.chmod(0o644)
    web_source = package / "web"
    if web_source.is_dir() and path(WEB).is_dir():
        with tempfile.TemporaryDirectory() as scratch:
            web = Path(scratch) / "web"
            shutil.copytree(web_source, web, ignore=shutil.ignore_patterns("*.sudoers", "*.md", "tests"))
            install_tree(web, path(WEB), file_mode=lambda _item: 0o644)
        shutil.copyfile(package / "VERSION", path(WEB) / ".asrplus-package")
        (path(WEB) / ".asrplus-package").chmod(0o644)
        link = path(LINK)
        # A side-by-side install keeps its own page and leaves /asr/asrplus to what serves it now.
        side = path("/var/www/html/asr/asrplus-next")
        if link.parent.is_dir() and not (link.exists() or link.is_symlink() or side.is_symlink()):
            link.symlink_to(WEB)
    rule = web_source / "asrplus-web.sudoers"
    if rule.is_file() and path(SUDOERS).is_file() and rule.read_bytes() != path(SUDOERS).read_bytes():
        validate_sudoers(rule)
        put_sudoers(rule)


def put_sudoers(source: Path) -> None:
    staged = path(SUDOERS).with_name(".asrplus-web.new")
    staged.unlink(missing_ok=True)
    shutil.copyfile(source, staged)
    staged.chmod(0o440)
    staged.replace(path(SUDOERS))


def restart(states: dict) -> None:
    systemctl("daemon-reload")
    for unit in CHECKED:
        if states.get(unit, {}).get("active"):
            systemctl("restart", unit)


def activate_backup_timer() -> None:
    role = path("/etc/asrplus/role")
    if SYSTEM and role.is_file() and role.read_text(encoding="utf-8").strip() in {"member", "controller"}:
        path("/var/lib/asrplus-settings-backup").mkdir(parents=True, exist_ok=True, mode=0o700)
        path("/var/lib/asrplus-settings-backup-status").mkdir(parents=True, exist_ok=True, mode=0o755)
        systemctl("enable", "--now", "asrplus-settings-backup.timer")


def health(states: dict) -> None:
    for item in sorted(path(LIB).iterdir()):
        if item.suffix == ".py" or item.name in TOOLS:
            try:
                with tempfile.TemporaryDirectory() as scratch:
                    py_compile.compile(str(item), cfile=str(Path(scratch) / "check.pyc"), doraise=True)
            except py_compile.PyCompileError as error:
                raise UpgradeError(f"the new {item.name} does not compile") from error
    if not SYSTEM:
        if os.environ.get("ASRPLUS_TEST_UNHEALTHY"):
            raise UpgradeError(f"{os.environ['ASRPLUS_TEST_UNHEALTHY']} did not come back")
        return
    wanted = [unit for unit in CHECKED if states.get(unit, {}).get("active")]
    deadline = time.monotonic() + 15
    while True:
        down = [unit for unit in wanted if systemctl("is-active", "--quiet", unit, check=False).returncode != 0]
        if not down:
            break
        if time.monotonic() > deadline:
            raise UpgradeError(f"{', '.join(down)} did not come back after the update")
        time.sleep(1)
    # A service that crashes and restarts on its own can look active for a
    # moment: it must stay up, with no automatic restarts, for a while.
    started = {unit: restarts(unit) for unit in wanted}
    time.sleep(SETTLE_SECONDS)
    unstable = [unit for unit in wanted
                if systemctl("is-active", "--quiet", unit, check=False).returncode != 0
                or restarts(unit) != started[unit]]
    if unstable:
        raise UpgradeError(f"{', '.join(unstable)} did not stay running after the update")


def restarts(unit: str) -> str:
    return systemctl("show", "-p", "NRestarts", "--value", unit, check=False).stdout.strip()


def restore(folder: Path, states: dict) -> None:
    install_tree(folder / "lib", path(LIB), file_mode=lib_mode)
    if (folder / "web").is_dir():
        install_tree(folder / "web", path(WEB), file_mode=lambda _item: 0o644)
    for unit in UNITS:
        saved = folder / "systemd" / unit
        if saved.is_file():
            shutil.copy2(saved, path(UNIT_DIR) / unit)
    if (folder / "asrplus-web.sudoers").is_file():
        put_sudoers(folder / "asrplus-web.sudoers")
    systemctl("daemon-reload", check=False)
    for unit in CHECKED:
        if states.get(unit, {}).get("active"):
            systemctl("restart", unit, check=False)


def docker_dropins() -> None:
    """On a Docker host, the capacity limit and idle disconnect edit files that often
    live under /home. A node set up before those drop-ins existed gets them here."""
    try:
        mode = json.loads(path(RUNTIME_MODE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(mode, dict) or mode.get("mode") != "docker":
        return
    changed = False
    for unit, text in DOCKER_DROPINS.items():
        target = path(UNIT_DIR) / f"{unit}.service.d" / "asrplus-docker.conf"
        if target.is_file() and target.read_text(encoding="utf-8") == text:
            continue
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        target.write_text(text, encoding="utf-8")
        target.chmod(0o644)
        changed = True
    if changed:
        systemctl("daemon-reload", check=False)


def record(result: dict) -> None:
    target = path(RESULT)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(".self-update.json.new")
    staged.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    staged.chmod(0o644)
    staged.replace(target)


def record_refusal(error: Exception, old_version: str, new_version: str) -> None:
    """An update refused before any change still leaves a result, so the master's
    Update Manager never reports a node as updated when its ASRPlus was not."""
    try:
        record({"from": old_version or "unknown", "to": new_version or "unknown",
                "at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                "result": "failed", "reason": str(error)})
    except OSError:
        pass


def record_current(version: str) -> None:
    """Nothing to change: say so, so the master can tell 'checked, current' from 'never ran'."""
    try:
        record({"from": version or "unknown", "to": version or "unknown",
                "at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), "result": "current"})
    except OSError:
        pass


def upgrade(package: Path) -> int:
    state = installed_here()
    if state == "none":
        say("not installed on this node; nothing to update.")
        return 0
    if state == "other":
        say("this node's ASRPlus was set up another way; it was left unchanged.")
        return 0
    old_version = read_version(path(LIB))
    new_version = read_version(package)
    try:
        digest = verify_package(package)
        docker_dropins()
    except (UpgradeError, OSError) as error:
        record_refusal(error, old_version, new_version)
        raise UpgradeError(str(error)) from error
    try:
        old_digest = (path(LIB) / "PACKAGE-SHA256").read_text(encoding="utf-8").strip()
    except OSError:
        old_digest = ""
    if old_digest == digest:
        say(f"{old_version} is already current.")
        record_current(old_version)
        return 0
    if old_version and version_key(new_version) < version_key(old_version):
        say(f"{old_version} is newer than the {new_version} in this release; it was left unchanged.")
        record_current(old_version)
        return 0
    echo_unit = "asrplus-echolink-logging.service"
    target = path(UNIT_DIR) / echo_unit
    if (package / "systemd" / echo_unit).is_file() and (target.exists() or target.is_symlink()):
        previous = path(LIB) / "systemd" / echo_unit
        if (target.is_symlink() or not target.is_file() or
                not any(item.is_file() and not item.is_symlink() and item.read_bytes() == target.read_bytes()
                        for item in (previous, package / "systemd" / echo_unit))):
            error = UpgradeError("existing EchoLink logging unit is not owned by this package")
            record_refusal(error, old_version, new_version)
            raise error
    now = _dt.datetime.now(_dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    states = unit_states()
    folder = backup(stamp, old_version, states)
    result = {"from": old_version or "unknown", "to": new_version, "at": now.isoformat(timespec="seconds"),
              "backup": str(Path("/") / folder.relative_to(ROOT))}
    try:
        apply(package, digest)
        restart(states)
        health(states)
        activate_backup_timer()
    except (UpgradeError, OSError, subprocess.SubprocessError) as error:
        if not states.get("asrplus-settings-backup.timer", {}).get("enabled"):
            systemctl("disable", "--now", "asrplus-settings-backup.timer", check=False)
        say(f"update to {new_version} failed ({error}); putting {old_version or 'the previous version'} back.")
        try:
            restore(folder, states)
        except (OSError, subprocess.SubprocessError) as restore_error:
            record(result | {"result": "failed", "reason": str(error), "restore": f"failed: {restore_error}"})
            say(f"restoring failed too; the backup is in {result['backup']}.")
            return 1
        record(result | {"result": "restored", "reason": str(error)})
        return 1
    record(result | {"result": "updated"})
    prune_backups(folder)
    say(f"updated from {old_version or 'an unversioned install'} to {new_version}.")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage: upgrade.py <package dir>", file=sys.stderr)
        return 2
    if SYSTEM and os.geteuid() != 0:
        print("Run this as root.", file=sys.stderr)
        return 2
    try:
        return upgrade(Path(argv[1]).resolve())
    except UpgradeError as error:
        say(f"the update was not started: {error}.")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
