#!/usr/bin/env python3
"""Read-only post-boot ASR dependency check; never restarts services (#131)."""
from __future__ import annotations
import argparse
from datetime import datetime
import importlib.util
import json
import os
import stat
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
        held = False
        if (mode == 'beacon' and node not in established and not link_error
                and bridge.get('manualDisconnect') is not True):
            # A vendor-held Beacon is intentionally unlinked (like a manual disconnect).
            held = vendor_transport_check(bridge, hub_node).get('state') == 'vendor-hold'
        checks.append(bridge_link_check(mode, node, bridge.get('manualDisconnect') is True,
                                        node in established, link_error, held))
    if runtime_probes:
        checks.append(apache_log_storage_check())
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


def apache_log_storage_check(path=Path("/var/log/apache2"), statvfs=None) -> dict:
    """Read-only capacity check of the filesystem that actually contains Apache logs."""
    item = {"kind": "apache-log-storage", "name": "Apache log storage"}
    try:
        s = (statvfs or os.statvfs)(path)
        block_size = s.f_frsize or s.f_bsize
        if block_size <= 0 or s.f_blocks <= 0 or not 0 <= s.f_bavail <= s.f_blocks:
            raise ValueError("invalid storage counters")
        available = s.f_bavail * block_size
        total = s.f_blocks * block_size
        # Available blocks (not free including privileged reserve) reflect usable
        # capacity. A shared filesystem includes non-Apache data.
        used_pct = 100 * (total - available) // total
        inode_pct = None
        if s.f_files > 0:
            if not 0 <= s.f_favail <= s.f_files:
                raise ValueError("invalid inode counters")
            inode_pct = 100 * (s.f_files - s.f_favail) // s.f_files
    except (OSError, ValueError):
        return dict(item, ok=True, warning=True, state="storage-unverified",
                    detail="Apache log storage could not be checked.",
                    action="Ask an administrator to verify the configured Apache log directory and available space.")
    pressure = max(used_pct, inode_pct if inode_pct is not None else 0)
    detail = f"{used_pct}% of usable filesystem space occupied; {available / 1048576:.1f} MiB available."
    if inode_pct is not None:
        detail += f" {inode_pct}% of file entries occupied."
    action = ("Move verified old web server logs to permanent storage, "
              "then check log rotation. Do not delete the active log.")
    if pressure >= 90:
        return dict(item, ok=False, state="storage-critical", detail=detail, action=action)
    if pressure >= 75:
        return dict(item, ok=True, warning=True, state="storage-low", detail=detail, action=action)
    return dict(item, ok=True, state="storage-available", detail=detail)


# The endpoint is fixed; no URL or hostname is accepted from dashboard users.
DASHBOARD_API_PATH = "/asr/asr-api.php?action=auth-status"
DASHBOARD_HTTP = "http://127.0.0.1" + DASHBOARD_API_PATH
DASHBOARD_HTTPS = "https://127.0.0.1" + DASHBOARD_API_PATH


def trusted_https_cafile(path: str, owner_uid: int = 0) -> bool:
    """Accept only a root-controlled local public certificate, never a key.

    The file is the certificate the local administrator configured, read from
    this host, so trusting it for a loopback request does not depend on the
    connection being checked. Symlinks and writable files or parents are refused.
    """
    try:
        if not path.startswith("/") or len(path) > 4096:
            return False
        target = Path(path)
        info = target.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
                or info.st_mode & 0o022 or info.st_size > 65536):
            return False
        for parent in target.parents:
            parent_info = parent.lstat()
            if (not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_uid != owner_uid
                    or parent_info.st_mode & 0o022):
                return False
        text = target.read_bytes().decode("ascii")
    except (OSError, UnicodeDecodeError):
        return False
    return "-----BEGIN CERTIFICATE-----" in text and "PRIVATE KEY" not in text


def _api_result(state, detail, action=""):
    return {"kind": "dashboard-api", "name": "Dashboard API",
            "ok": state == "responsive", "state": state,
            "detail": detail, "action": action}


def valid_hostname(host: str) -> bool:
    return bool(host) and len(host) <= 253 and all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in host.split("."))


def certificate_dns_names(cert: str) -> list:
    """DNS names in a local certificate file (read-only, bounded)."""
    try:
        out = subprocess.run(["/usr/bin/openssl", "x509", "-noout", "-ext", "subjectAltName", "-in", cert],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return re.findall(r"DNS:([^,\s]+)", out.stdout)[:8] if out.returncode == 0 else []


def certificate_cn_names(cert: str) -> list:
    """Common Name of a local certificate file, for old-style certificates with no
    Subject Alternative Name such as Debian's default self-signed one (#933)."""
    try:
        out = subprocess.run(["/usr/bin/openssl", "x509", "-noout", "-subject", "-nameopt", "multiline", "-in", cert],
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return re.findall(r"commonName\s*=\s*(\S+)\s*$", out.stdout, re.M)[:1] if out.returncode == 0 else []


def apache_tls_sites(root=Path("/etc/apache2"), dns_names=certificate_dns_names, cn_names=certificate_cn_names) -> list:
    """(hostname, certificate file) pairs of enabled Apache HTTPS sites (#570).

    Read-only. Lets the health probe verify a loopback HTTPS site whose
    certificate names the node's DNS name rather than 127.0.0.1, with no
    administrator setting. Only the first two unambiguous names are used.
    """
    sites = []
    try:
        entries = sorted((root / "sites-enabled").iterdir())[:32]
    except OSError:
        return []
    for entry in entries:
        try:
            text = entry.read_text(errors="replace")[:262144]
        except OSError:
            continue
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        for block in re.findall(r"<VirtualHost\b[^>]*:443\b[^>]*>(.*?)</VirtualHost>", text, re.S | re.I):
            directives = {}
            for line in block.splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    directives.setdefault(parts[0].lower(), parts[1].strip('"'))
            cert = directives.get("sslcertificatefile", "")
            if not cert.startswith("/"):
                continue
            server_name = directives.get("servername", "").split("://")[-1].split(":")[0]
            names = [server_name] if server_name else (dns_names(cert) or cn_names(cert))
            for name in names:
                if valid_hostname(name) and (name, cert) not in sites:
                    sites.append((name, cert))
    return sites[:2]


def dashboard_api_check(runner=subprocess.run) -> dict:
    """Verify the anonymous local API, including a single safe HTTPS upgrade."""
    result = _api_result

    # Optional administrator-controlled systemd environment override for a
    # name-based TLS virtual host. DNS is never consulted; connect to loopback
    # with the configured hostname for SNI, Host and certificate verification.
    host = os.environ.get("ASR_HEALTH_HTTPS_HOST", "")
    if host and not valid_hostname(host):
        return result("local-api-config-invalid", "The HTTPS health-check hostname is invalid.",
                      "Ask your administrator to correct the configured HTTPS hostname.")
    # Optional: trust only the exact local certificate Apache is configured
    # with (for example a self-signed certificate) for this loopback request.
    cafile = os.environ.get("ASR_HEALTH_HTTPS_CAFILE", "")
    if cafile and (not host or not trusted_https_cafile(cafile)):
        return result("local-api-config-invalid",
                      "The HTTPS health-check certificate setting is invalid.",
                      "Ask your administrator to set the HTTPS hostname and a root-owned public certificate file.")
    check = _dashboard_api_probe(runner, host, cafile)
    if host or check["state"] not in ("local-api-tls-unverified", "local-api-redirect-unverified"):
        return check
    # #570: no hostname is configured and the loopback HTTPS certificate does
    # not name 127.0.0.1, or HTTP redirects to the node's named site. Every
    # attempt still connects only to 127.0.0.1:443. Try the node's enabled HTTPS sites: first normal
    # certificate trust, then the exact root-owned certificate Apache serves.
    # Verification is never disabled.
    for name, cert in apache_tls_sites():
        for trust in ("", cert) if trusted_https_cafile(cert) else ("",):
            found = _dashboard_api_probe(runner, name, trust)
            if found["ok"]:
                found["detail"] = "The local dashboard API responded correctly over HTTPS as " + name + "."
                return found
    if check["state"] == "local-api-tls-unverified":
        check["action"] = ("Make sure this node's HTTPS certificate is valid for its name. "
                           "Do not turn off certificate checks.")
    return check


def _dashboard_api_probe(runner, host: str, cafile: str) -> dict:
    result = _api_result
    url = "https://" + host + DASHBOARD_API_PATH if host else DASHBOARD_HTTP
    for attempt in range(2):
        command = ["/usr/bin/curl", "-q", "--noproxy", "*", "--proto", "=http,https",
                   "--connect-timeout", "2", "--max-time", "4", "--max-filesize", "65536",
                   "--silent", "--write-out", "\n%{http_code}\n%{redirect_url}"]
        if host:
            command += ["--connect-to", "::127.0.0.1:443"]
        if cafile:
            command += ["--cacert", cafile]
        try:
            response = runner(command + [url], capture_output=True, text=True, timeout=5, check=False)
            if response.returncode in (51, 60, 77, 83, 90, 91):
                return result("local-api-tls-unverified", "The local HTTPS certificate could not be verified.",
                              "Check certificate trust and its hostname; do not disable verification.")
            if response.returncode == 35:
                return result("local-api-tls-failed", "The local HTTPS connection failed.",
                              "Check Apache HTTPS configuration.")
            if response.returncode != 0:
                return result("local-api-unavailable", "The local dashboard API did not respond.",
                              "Check Apache and the ASR API service.")
            body, status, redirect = response.stdout.rsplit("\n", 2)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return result("local-api-unavailable", "The local dashboard API could not be checked.",
                          "Check Apache and the ASR API service.")

        if status in {"301", "302", "303", "307", "308"}:
            # Curl reports the absolute resolved Location, but does not follow
            # it. Only the exact same loopback endpoint may upgrade to HTTPS.
            if attempt == 0 and url == DASHBOARD_HTTP and redirect in {DASHBOARD_HTTPS, "https://127.0.0.1:443" + DASHBOARD_API_PATH}:
                url = DASHBOARD_HTTPS
                continue
            return result("local-api-redirect-unverified", "The dashboard API redirected to an unapproved address.",
                          "Check Apache redirects; for a named HTTPS site, configure the health-check hostname.")
        if status != "200":
            return result("local-api-http-error", "The dashboard API returned an unexpected HTTP status.",
                          "Check Apache and ASR API configuration.")
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if not (isinstance(payload, dict) and payload.get("ok") is True
                and type(payload.get("loggedIn")) is bool):
            return result("local-api-invalid-response", "The dashboard API did not return the expected status.",
                          "Check the ASR API installation and Apache routing.")
        return result("responsive", "The local dashboard API responded correctly.")
    return result("local-api-redirect-unverified", "The dashboard API redirect could not be verified.",
                  "Check Apache redirects.")


def local_runtime_checks(runner, helper_dir, asterisk_config=Path("/etc/asterisk")) -> list:
    """Bounded local probes, not proof of remote registration or streaming."""
    results = []
    def add(kind, ok, state, warning=False, **fields):
        item = {"kind": kind, "ok": ok, "state": state}
        if warning:
            item["warning"] = True
        item.update(fields)
        results.append(item)
    try:
        response = runner(asterisk_cmd("core show uptime"), capture_output=True, text=True, timeout=5, check=False)
        ready = response.returncode == 0 and "System uptime:" in response.stdout
    except (OSError, subprocess.TimeoutExpired):
        ready = False
    add("asterisk-cli", ready, "responsive" if ready else "unavailable")
    results.append(dashboard_api_check(runner))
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
    if el_path.is_file():
        try:
            el = helper("asr-echolink-module-health").check(
                asterisk_config / "modules.conf", asterisk_conf=asterisk_config / "asterisk.conf",
                echolink_conf=el_path)
            if el["configState"] != "disabled":
                add("echolink-module", el["operational"],
                    "module-running" if el["operational"] else "module-unavailable",
                    name="EchoLink local module")
                if el["operational"]:
                    registration = el.get("registration")
                    add("echolink-registration", registration != "missing",
                        "remote-registration-confirmed" if registration == "verified"
                        else "remote-registration-missing" if registration == "missing"
                        else "remote-status-stale" if registration == "stale"
                        else "remote-registration-unavailable",
                        registration != "verified", name="EchoLink directory registration")
        except (OSError, ValueError, ImportError, AttributeError, KeyError):
            add("echolink-module", False, "probe-unavailable")
    try:
        bc = helper("asr-broadcastify-health").snapshot(asterisk_config / "broadcastify", Path("/var/lib/asterisk"))
        for stream in bc["streams"]:
            add("broadcastify-local", stream["healthy"],
                "local-stream-ready" if stream["healthy"] else "local-stream-unavailable",
                name=f"Broadcastify {stream['id']} local stream")
            remote = stream.get("remote", {})
            state = remote.get("state", "remote-status-unavailable")
            add("broadcastify-remote", state != "remote-ingest-offline", state,
                state in {"remote-ingest-unverified", "remote-status-stale", "remote-status-unavailable"},
                name=f"Broadcastify {stream['id']} remote ingest")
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


def bridge_link_check(mode: str, node: str, manual: bool, linked: bool, error: str,
                      held: bool = False) -> dict:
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
    elif not linked and held:
        item.update(ok=True, state='vendor-hold', warning=True)
    elif not linked:
        item.update(ok=False, state='not-linked',
                    action='Bridge service may be running but its node is not linked to the hub.')
    else:
        # Linked by hand while ASR still records a manual disconnect: ASR will
        # not recover it automatically if it drops again.
        item.update(ok=True, state='linked-despite-manual-disconnect', warning=True,
                    action='Use Connect for this bridge in ASR to clear the stale manual disconnect.')
    return item


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, default=Path('/etc/allscan-reimagined/config.json'))
    parser.add_argument('--write', type=Path, help='also publish the JSON result to this path')
    parser.add_argument('--runtime-probes', action='store_true', help='check native local API and protocol readiness')
    parser.add_argument('--helper-dir', type=Path, default=Path('/opt/allscan-reimagined/current/scripts'))
    args = parser.parse_args()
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
    print(json.dumps(result, sort_keys=True))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
