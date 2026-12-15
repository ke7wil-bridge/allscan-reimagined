#!/usr/bin/env python3
"""Read-only post-boot ASR dependency check; never restarts services (#131)."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import fcntl
from datetime import datetime
import importlib.util
import json
import os
import stat
import smtplib
import sys
from email.message import EmailMessage
import re
import subprocess
import tempfile
import time
from pathlib import Path

CORE = ('asterisk.service', 'apache2.service')
TIMERS = ('allscan-reimagined-node-diagnostics.timer', 'allscan-reimagined-release-check.timer')
BRIDGE_MODES = {'m17', 'p25', 'nxdn', 'ysf', 'dmr', 'beacon', 'zello'}


def inspect(config: dict, runner=subprocess.run, runtime_probes=False, helper_dir=None) -> dict:
    checks = []
    container = asterisk_container()
    core = tuple(u for u in CORE if not (container and u == 'asterisk.service'))
    if runtime_probes:
        core += ('allscan-reimagined-astapi.service',)
    units = [(unit, 'service') for unit in core] + [(unit, 'timer') for unit in TIMERS]
    for unit, kind in units:
        try:
            result = runner(['systemctl', 'show', unit, '--property=LoadState,ActiveState,SubState', '--no-pager'],
                            capture_output=True, text=True, timeout=5, check=False)
            fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
            active = fields.get('ActiveState') == 'active'
            loaded = fields.get('LoadState') == 'loaded'
            checks.append({'unit': unit, 'kind': kind, 'ok': result.returncode == 0 and loaded and active,
                           'state': fields.get('ActiveState', 'unknown'), 'loaded': loaded})
        except (OSError, subprocess.TimeoutExpired):
            checks.append({'unit': unit, 'kind': kind, 'ok': False, 'state': 'unavailable', 'loaded': False})
    if container:
        checks.append(container_check(container, runner))
    bridges = config.get('bridges', [])
    if not isinstance(bridges, list):
        return {'ok': False, 'checks': checks, 'error': 'invalid bridge configuration'}
    hub_node = str(config.get('node', ''))
    managed = [b for b in bridges if isinstance(b, dict) and b.get('backendMode') == 'managed'
               and str(b.get('mode', '')).lower() in BRIDGE_MODES]
    established, link_error = (None, '')
    if managed and hub_node.isdigit():
        established, link_error = established_links(hub_node, runner)
        if established is None:
            established = set()
    # Only check services explicitly configured as managed. Never treat
    # operator-disabled or display-only bridges as failed connectivity.
    for bridge in bridges:
        if not isinstance(bridge, dict) or bridge.get('backendMode') != 'managed':
            continue
        mode = str(bridge.get('mode', '')).lower()
        if mode not in BRIDGE_MODES:
            continue
        node = str(bridge.get('node', ''))
        if established is None or not node.isdigit():
            # No hub node or link list: report inventory only, never invent state.
            checks.append({'kind': 'bridge-config', 'mode': mode, 'node': node,
                           'ok': bridge.get('manualDisconnect') is True, 'state': 'configured-not-connectivity-verified'})
            continue
        checks.append(bridge_link_check(mode, node, bridge.get('manualDisconnect') is True,
                                        node in established, link_error))
    if runtime_probes:
        checks.extend(local_runtime_checks(runner, helper_dir))
        # An established local Asterisk link does not prove the vendor
        # transport is connected. Consume existing status files, never poll
        # external networks or start/reconnect services from the health timer.
        for bridge in managed:
            if str(bridge.get('mode', '')).lower() in ('beacon', 'zello'):
                checks.append(vendor_transport_check(bridge, hub_node))
    warnings = [item for item in checks if item.get('warning')]
    return {'ok': all(item['ok'] for item in checks), 'checks': checks, 'warnings': warnings}


def vendor_status(path: Path, *, require_root: bool = False) -> dict:
    """Bounded, non-following read of a fixed, protected producer file."""
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(directory)
        if parent.st_mode & 0o022 or (require_root and parent.st_uid != 0):
            raise ValueError("unsafe vendor directory")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != parent.st_uid
                    or info.st_nlink != 1 or info.st_mode & 0o022
                    or info.st_size > 2 * 1024 * 1024):
                raise ValueError("unsafe vendor status")
            raw = handle.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError("oversized vendor status")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("invalid vendor status")
            return payload
    finally:
        os.close(directory)


def vendor_transport_check(bridge: dict, hub_node: str, reader=vendor_status,
                           clock=time.time) -> dict:
    """Separate protocol readiness from local app_rpt link establishment."""
    mode = str(bridge.get("mode", "")).lower()
    item = {"kind": "bridge-transport", "mode": mode, "node": str(bridge.get("node", "")),
            "ok": False, "state": "transport-unverified"}
    if bridge.get("manualDisconnect") is True:
        item.update(ok=True, state="manual-disconnect")
        return item
    try:
        if mode == "beacon":
            data = reader(Path("/run/beacon-link/status.json"), require_root=True)
            stamp = datetime.fromisoformat(data["heartbeat"].replace("Z", "+00:00")).timestamp()
            runtime, link = data["runtime"], data["bridge"]
            if (type(data["schema"]) is not int or data["schema"] != 1
                    or not -2 <= clock() - stamp <= 5
                    or runtime["name"] != "beacon-link" or runtime["running"] is not True
                    or link["kind"] != "allstar" or not hub_node.isdigit()
                    or str(link["target"]) != hub_node):
                return item
            if link.get("held") is True or link.get("paused") is True:
                item.update(ok=True, state="vendor-hold", warning=True)
                return item
            if (type(link.get("connected")) is not bool or link.get("held") is not False
                    or link.get("paused") is not False):
                return item
            ready = link["connected"]
        elif mode == "zello":
            base = Path("/opt/allscan-reimagined-bridges/zello")
            profile = bridge.get("zelloRuntimeProfile")
            if profile == "external-isolated-v1":
                data = reader(base / "dashboard/external-dashboard.json")
                epoch = data["sampleEpoch"]
                if (type(data["schema"]) is not int or data["schema"] != 1
                        or type(epoch) not in (int, float) or not 0 <= clock() - epoch < 1):
                    return item
                status = data["status"]
                if type(status.get("channelReady")) is not bool:
                    return item
                ready = status["channelReady"] and status.get("state") == "online"
            elif profile in (None, ""):
                status = reader(base / "runtime/status.json")
                epoch = status["epoch"]
                if type(epoch) not in (int, float) or not -10 <= clock() - epoch <= 120:
                    return item
                if not isinstance(status.get("state"), str):
                    return item
                ready = status["state"].strip().lower() == "online"
                if "channelReady" in status:
                    ready = ready and status["channelReady"] is True
            else:
                return item
        else:
            return item
        item.update(ok=ready, state="transport-connected" if ready else "transport-disconnected")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        pass
    return item


def local_runtime_checks(runner, helper_dir, asterisk_config=Path("/etc/asterisk")) -> list:
    """Bounded local probes, not proof of remote registration or streaming."""
    results = []
    def add(kind, ok, state, warning=False):
        item = {"kind": kind, "ok": ok, "state": state}
        if warning:
            item["warning"] = True
        results.append(item)
    try:
        response = runner(asterisk_cmd("core show uptime"), capture_output=True, text=True, timeout=5, check=False)
        ready = response.returncode == 0 and "System uptime:" in response.stdout
    except (OSError, subprocess.TimeoutExpired):
        ready = False
    add("asterisk-cli", ready, "responsive" if ready else "unavailable")
    # A local anonymous auth-status request checks PHP/API availability without
    # using credentials, following redirects, or weakening session requirements.
    try:
        response = runner(["/usr/bin/curl", "--noproxy", "*", "--max-time", "4", "--fail", "--silent",
                           "http://127.0.0.1/asr/asr-api.php?action=auth-status"],
                          capture_output=True, text=True, timeout=5, check=False)
        payload = json.loads(response.stdout) if response.returncode == 0 else {}
        ready = isinstance(payload, dict) and payload.get("ok") is True and type(payload.get("loggedIn")) is bool
    except (OSError, ValueError, subprocess.TimeoutExpired):
        ready = False
    add("dashboard-api", ready, "responsive" if ready else "local-api-unverified")
    if asterisk_container():
        # Host filesystem is not the Asterisk container's config. Do not
        # guess which host files represent its configured streaming services.
        return results
    def helper(name):
        spec = importlib.util.spec_from_file_location(name, helper_dir / (name + ".py"))
        if spec is None or spec.loader is None:
            raise ValueError("helper unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    el_path = asterisk_config / "echolink.conf"
    # The existing EchoLink module probe explicitly does not prove registration.
    if el_path.is_file():
        try:
            el = helper("asr-echolink-module-health").check(asterisk_config / "modules.conf",
                     Path("/usr/lib/asterisk/modules/chan_echolink.so"))
            if el["configState"] != "disabled":
                add("echolink-module", el["operational"],
                    "module-running-registration-unverified" if el["operational"] else "module-unavailable",
                    el["operational"])
        except (OSError, ValueError, ImportError, AttributeError, KeyError):
            add("echolink-module", False, "probe-unavailable")
    try:
        bc = helper("asr-broadcastify-health").snapshot(asterisk_config / "broadcastify", Path("/var/lib/asterisk"))
        for stream in bc["streams"]:
            add("broadcastify-local", stream["healthy"],
                "local-stream-ready-remote-ingest-unverified" if stream["healthy"] else "local-stream-unavailable",
                stream["healthy"])
    except (OSError, ValueError, ImportError, AttributeError, KeyError):
        add("broadcastify-local", False, "probe-unavailable")
    return results


def asterisk_container() -> str:
    """Docker-based ASL installs run Asterisk in a container (same variable as
    node diagnostics). Only a plain container name is accepted."""
    name = os.getenv('ASR_ASTERISK_LOG_CONTAINER', '').strip()
    return name if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,62}', name) else ''


def asterisk_cmd(command: str) -> list:
    container = asterisk_container()
    return (['/usr/bin/docker', 'exec', container] if container else []) + ['asterisk', '-rx', command]


def container_check(container: str, runner) -> dict:
    try:
        result = runner(['/usr/bin/docker', 'inspect', '-f', '{{.State.Running}}', container],
                        capture_output=True, text=True, timeout=5, check=False)
        running = result.returncode == 0 and result.stdout.strip() == 'true'
    except (OSError, subprocess.TimeoutExpired):
        running = False
    return {'unit': container, 'kind': 'asterisk-container', 'ok': running,
            'state': 'running' if running else 'not-running', 'loaded': running}


def write_report(result: dict, path: Path) -> None:
    """Atomically publish the result for the dashboard API (read-only consumer)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.post-reboot-health.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(result, handle, sort_keys=True)
            handle.write('\n')
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def established_links(hub_node: str, runner) -> tuple:
    """Return (set of ESTABLISHED link node numbers, error). Read-only."""
    try:
        result = runner(asterisk_cmd(f'rpt lstats {hub_node}'),
                        capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None, 'asterisk unavailable'
    if result.returncode != 0 or 'NODE' not in result.stdout:
        return None, 'link status unavailable'
    links = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if fields and fields[0].isdigit() and fields[-1] == 'ESTABLISHED':
            links.add(fields[0])
    return links, ''


def bridge_link_check(mode: str, node: str, manual: bool, linked: bool, error: str) -> dict:
    """Actual AllStar link state for a managed bridge (#131). A service can run
    while its node is missing from the hub link list; an intentional manual
    disconnect is respected and is not a failure."""
    item = {'kind': 'bridge-link', 'mode': mode, 'node': node, 'manualDisconnect': manual}
    if error:
        item.update(ok=False, state='link-state-unavailable', detail=error)
    elif linked and not manual:
        item.update(ok=True, state='linked')
    elif not linked and manual:
        item.update(ok=True, state='manual-disconnect')
    elif not linked:
        item.update(ok=False, state='not-linked',
                    action='Bridge service may be running but its node is not linked to the hub.')
    else:
        # Linked by hand while ASR still records a manual disconnect: ASR will
        # not recover it automatically if it drops again.
        item.update(ok=True, state='linked-despite-manual-disconnect', warning=True,
                    action='Use Connect for this bridge in ASR to clear the stale manual disconnect.')
    return item


def notification_transition(previous: dict, healthy: bool, send) -> dict:
    """Two consecutive failed samples; one alert per incident; retry relay failures."""
    count = min(2, int(previous.get("failures", 0)) + 1) if not healthy else 0
    alerted = previous.get("alerted") is True
    if not healthy and count == 2 and not alerted:
        if send("failure"):
            alerted = True
    elif healthy and alerted:
        if send("recovery"):
            alerted = False
    return {"failures": count, "alerted": alerted}


ALERT_DIRECTORY = Path("/var/lib/allscan-reimagined-health")
LEGACY_RECIPIENT = Path("/etc/allscan-reimagined/health-alert-recipient")


def secure_alert_read(path, limit, expected_uid=0):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe notification input")
        raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("oversized notification input")
        return raw


def valid_alert_address(address):
    return (isinstance(address, str) and len(address) <= 254
            and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", address) is not None)


@contextmanager
def alert_lock(directory=ALERT_DIRECTORY, expected_uid=0):
    directory.mkdir(mode=0o700, exist_ok=True)
    parent = directory.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != expected_uid
            or stat.S_IMODE(parent.st_mode) != 0o700):
        raise ValueError("unsafe notification state directory")
    fd = os.open(directory / "settings.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("unsafe notification lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def alert_settings(directory=ALERT_DIRECTORY, legacy=LEGACY_RECIPIENT, expected_uid=0):
    path = directory / "recipient"
    try:
        raw = secure_alert_read(path, 320, expected_uid)
    except FileNotFoundError:
        path = legacy
        try:
            raw = secure_alert_read(path, 320, expected_uid)
        except FileNotFoundError:
            return {"enabled": False, "recipient": ""}, None
    address = raw.decode("ascii").strip()
    if not address and path == directory / "recipient":
        return {"enabled": False, "recipient": ""}, None
    if not valid_alert_address(address):
        raise ValueError("invalid recipient")
    return {"enabled": True, "recipient": address}, path


def save_alert_settings(request, directory=ALERT_DIRECTORY, legacy=LEGACY_RECIPIENT, expected_uid=0):
    if (not isinstance(request, dict) or set(request) != {"enabled", "recipient"}
            or type(request["enabled"]) is not bool or not isinstance(request["recipient"], str)):
        raise ValueError("invalid notification settings")
    address = request["recipient"].strip()
    if request["enabled"] and not valid_alert_address(address):
        raise ValueError("invalid recipient")
    if not request["enabled"]:
        address = ""
    new = {"enabled": request["enabled"], "recipient": address}
    old, _ = alert_settings(directory, legacy, expected_uid)
    # Never deliver a previous recipient's outstanding recovery to a new one.
    if old != new:
        state = directory / "notification.json"
        try:
            secure_alert_read(state, 1024, expected_uid)
            state.unlink()
        except FileNotFoundError:
            pass
    fd, tmp = tempfile.mkstemp(prefix=".recipient.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(address + "\n" if address else "")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, directory / "recipient")
        # Retire the old setting if present, so rolling back cannot resurrect
        # an old recipient. A disabled private file masks legacy discovery.
        try:
            secure_alert_read(legacy, 320, expected_uid)
            legacy.unlink()
        except FileNotFoundError:
            pass
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return new


def alert_settings_command(verb):
    if os.geteuid() != 0:
        return 1
    try:
        with alert_lock():
            if verb == "--alert-settings-status":
                settings, _ = alert_settings()
            else:
                raw = sys.stdin.buffer.read(1025)
                if len(raw) > 1024:
                    raise ValueError("oversized notification settings")
                settings = save_alert_settings(json.loads(raw))
        print(json.dumps({"ok": True, **settings}))
        return 0
    except (OSError, ValueError, TypeError, UnicodeError):
        print(json.dumps({"ok": False, "error": "Health email settings unavailable or invalid."}))
        return 1


def notify_health(result, recipient_path, state_path, smtp_factory=smtplib.SMTP, expected_uid=0):
    """Use only a root-approved local recipient and private persistent state."""
    def secure_read(path, limit):
        return secure_alert_read(path, limit, expected_uid)
    try:
        address = secure_read(recipient_path, 320).decode("ascii").strip()
    except FileNotFoundError:
        return "disabled"
    if not valid_alert_address(address):
        raise ValueError("invalid recipient")
    parent = state_path.parent.lstat()
    if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != expected_uid
            or stat.S_IMODE(parent.st_mode) != 0o700):
        raise ValueError("unsafe notification state directory")
    try:
        previous = json.loads(secure_read(state_path, 1024))
        if (not isinstance(previous, dict) or type(previous.get("failures")) is not int
                or not 0 <= previous["failures"] <= 2 or type(previous.get("alerted")) is not bool):
            raise ValueError("invalid notification state")
    except FileNotFoundError:
        previous = {}
    def send(event):
        message = EmailMessage()
        message["From"] = "ASR System Health <asr-health@localhost>"
        message["To"] = address
        message["Subject"] = "ASR system health " + event
        message.set_content("System health " + event + ". Review the local ASR System Health dashboard and service journal.")
        try:
            with smtp_factory("127.0.0.1", 25, timeout=3) as relay:
                return not relay.send_message(message)
        except Exception as exc:
            print("ASR health notification relay unavailable: " + type(exc).__name__, file=sys.stderr)
            return False
    state = notification_transition(previous, result.get("ok") is True, send)
    # StateDirectory is root-owned and private. Atomic replacement is mode 0600.
    fd, tmp = tempfile.mkstemp(prefix=".health-alert.", dir=state_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, state_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return "processed"


def main() -> int:
    if sys.argv[1:] in (["--alert-settings-status"], ["--alert-settings-save"]):
        return alert_settings_command(sys.argv[1])
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=Path('/etc/allscan-reimagined/config.json'))
    parser.add_argument('--write', type=Path, help='also publish the JSON result to this path')
    parser.add_argument('--notify', action='store_true', help='opt-in local health transition email')
    parser.add_argument('--runtime-probes', action='store_true', help='check native local API and protocol readiness')
    parser.add_argument('--helper-dir', type=Path, default=Path('/opt/allscan-reimagined/current/scripts'))
    args = parser.parse_args()
    def maybe_notify(result):
        if args.notify:
            try:
                with alert_lock():
                    settings, recipient = alert_settings()
                    if settings["enabled"]:
                        notify_health(result, recipient, ALERT_DIRECTORY / "notification.json")
            except (OSError, ValueError, TypeError) as exc:
                print('ASR health notification unavailable: ' + type(exc).__name__, file=sys.stderr)

    try:
        config = json.loads(args.config.read_text())
        if not isinstance(config, dict):
            raise ValueError('invalid configuration object')
    except (OSError, ValueError):
        failure = {'ok': False, 'error': 'configuration unavailable or invalid', 'schema': 1,
                   'checkedEpoch': int(time.time()), 'checks': [], 'warnings': []}
        if args.write:
            try:
                write_report(failure, args.write)
            except OSError:
                pass
        maybe_notify(failure)
        print(json.dumps(failure, sort_keys=True))
        return 1
    result = inspect(config, runtime_probes=args.runtime_probes, helper_dir=args.helper_dir)
    result['schema'] = 1
    result['checkedEpoch'] = int(time.time())
    if args.write:
        try:
            write_report(result, args.write)
        except OSError:
            print(json.dumps({'ok': False, 'error': 'could not write health report'}))
            return 1
    maybe_notify(result)
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
