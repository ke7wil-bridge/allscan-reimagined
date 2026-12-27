#!/usr/bin/env python3
"""Persist live nonstandard Apache listeners across ASR worker restarts."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


CONFIG_ROOT = Path(os.environ.get("ASR_APACHE_CONFIG_ROOT", "/etc/apache2"))
STATE_PATH = Path(
    os.environ.get(
        "ASR_APACHE_LISTENER_STATE",
        "/etc/allscan-reimagined/apache-listeners.json",
    )
)
MANAGED_NAME = "allscan-reimagined-listeners.conf"
MANAGED_AVAILABLE = CONFIG_ROOT / "conf-available" / MANAGED_NAME
MANAGED_ENABLED = CONFIG_ROOT / "conf-enabled" / MANAGED_NAME
LISTEN_RE = re.compile(r"^\s*Listen\s+(?:\[[^]]+\]|[^\s:]+:)?(\d+)\s*(?:#.*)?$")
SS_PORT_RE = re.compile(r"(?:\[[^]]+\]|[^\s:]+|\*):(\d+)\s")


def active_config_files() -> list[Path]:
    files: list[Path] = []
    for path in (CONFIG_ROOT / "apache2.conf", CONFIG_ROOT / "ports.conf"):
        if path.is_file():
            files.append(path)
    for directory in (CONFIG_ROOT / "conf-enabled", CONFIG_ROOT / "sites-enabled"):
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if path.name == MANAGED_NAME or not path.is_file():
                continue
            files.append(path)
    return files


POLL_LOG_EXPRESSION = (
    "expr=!(%{REQUEST_STATUS} == 200 && %{REQUEST_METHOD} == 'GET' "
    "&& %{REQUEST_URI} == '/asr/asr-api.php' "
    "&& %{QUERY_STRING} =~ m#^action=(bridge-status|fast-standard-activity|"
    "fast-ysf-net-activity|fast-next-mode-activity|zello-fast-relay)$#)"
)
DEFAULT_ACCESS_LOG = re.compile(
    r'^([ \t]*CustomLog[ \t]+\$\{APACHE_LOG_DIR\}/'
    r'(?:access\.log[ \t]+combined|other_vhosts_access\.log[ \t]+vhost_combined))'
    r'([ \t]*)(\r?\n|$)', re.MULTILINE | re.IGNORECASE,
)


def polling_log_config(content: str) -> str:
    # Only stock, unconditional access logs; preserve custom directives.
    return DEFAULT_ACCESS_LOG.sub(
        lambda m: m[1] + ' "' + POLL_LOG_EXPRESSION + '"' + m[2] + m[3], content,
    )


def configure_polling_logs() -> None:
    changed = {}
    try:
        for entry in active_config_files():
            path = entry.resolve()
            if path in changed or CONFIG_ROOT.resolve() not in path.parents:
                continue
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
                continue
            original = path.read_text(encoding="utf-8")
            updated = polling_log_config(original)
            if updated == original:
                continue
            changed[path] = (original, stat.S_IMODE(info.st_mode))
            atomic_write(path, updated, stat.S_IMODE(info.st_mode))
        if changed:
            validate()
    except Exception:
        for path, (original, mode) in changed.items():
            atomic_write(path, original, mode)
        raise


def configured_ports() -> set[int]:
    ports: set[int] = set()
    for path in active_config_files():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            match = LISTEN_RE.match(line)
            if match:
                ports.add(int(match.group(1)))
    return ports


def live_apache_ports(ss_output: str | None = None) -> set[int]:
    if ss_output is None:
        try:
            completed = subprocess.run(
                ["ss", "-H", "-ltnp"],
                check=False,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            ss_output = completed.stdout
        except OSError:
            ss_output = ""
    ports: set[int] = set()
    for line in ss_output.splitlines():
        if '(("apache2"' not in line and '(("httpd"' not in line:
            continue
        match = SS_PORT_RE.search(line)
        if match:
            ports.add(int(match.group(1)))
    return ports


def load_state() -> set[int]:
    try:
        payload = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return set()
    values = payload.get("ports", []) if isinstance(payload, dict) else []
    return {int(port) for port in values if isinstance(port, int) and 0 < port < 65536}


def atomic_write(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def save_state(ports: set[int]) -> None:
    atomic_write(
        STATE_PATH,
        json.dumps({"version": 1, "ports": sorted(ports)}, indent=2) + "\n",
        0o600,
    )


def render(ports: set[int]) -> None:
    persistent_elsewhere = configured_ports()
    managed_ports = sorted(ports - persistent_elsewhere)
    lines = [
        "# Managed by AllScan Reimagined.",
        "# Preserves nonstandard Apache listeners that were active before an ASR update.",
    ]
    lines.extend(f"Listen {port}" for port in managed_ports)
    atomic_write(MANAGED_AVAILABLE, "\n".join(lines) + "\n", 0o644)
    MANAGED_ENABLED.parent.mkdir(parents=True, exist_ok=True)
    if not MANAGED_ENABLED.exists():
        MANAGED_ENABLED.symlink_to(Path("../conf-available") / MANAGED_NAME)


def validate() -> None:
    if os.environ.get("ASR_APACHE_LISTENER_SKIP_CONFIGTEST") == "1":
        return
    subprocess.run(["apache2ctl", "configtest"], check=True)


def render_validated(ports: set[int]) -> None:
    previous_content = MANAGED_AVAILABLE.read_bytes() if MANAGED_AVAILABLE.is_file() else None
    enabled_existed = MANAGED_ENABLED.exists() or MANAGED_ENABLED.is_symlink()
    try:
        render(ports)
        validate()
    except Exception:
        if previous_content is None:
            MANAGED_AVAILABLE.unlink(missing_ok=True)
        else:
            atomic_write(MANAGED_AVAILABLE, previous_content.decode("utf-8"), 0o644)
        if not enabled_existed:
            MANAGED_ENABLED.unlink(missing_ok=True)
        raise


def preserve(extra_ports: set[int] | None = None, ss_output: str | None = None) -> set[int]:
    saved = load_state()
    live_custom = live_apache_ports(ss_output) - configured_ports()
    ports = saved | live_custom | (extra_ports or set())
    render_validated(ports)
    save_state(ports)
    return ports


TRUSTED_TLS_HOSTS = Path(os.environ.get(
    "ASR_TRUSTED_LOOPBACK_TLS_HOSTS", "/etc/allscan-reimagined-trusted-loopback-tls-hosts"))
LOCAL_APACHE = {"http://127.0.0.1", "http://127.0.0.1:80", "http://localhost", "http://localhost:80"}


def tailscale_serve_names(status: dict) -> list[str]:
    """This node's own Tailscale Serve HTTPS names that proxy to local Apache."""
    names = []
    web = status.get("Web") if isinstance(status, dict) else None
    for hostport, config in (web.items() if isinstance(web, dict) else []):
        host, _, port = str(hostport).rpartition(":")
        handlers = config.get("Handlers") if isinstance(config, dict) else None
        root = handlers.get("/") if isinstance(handlers, dict) else None
        proxy = str(root.get("Proxy", "")).rstrip("/") if isinstance(root, dict) else ""
        host = host.lower()
        if (proxy in LOCAL_APACHE and host.endswith(".ts.net") and port.isdigit()
                and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", host)):
            # The browser leaves :443 out of the Host header and keeps any other port.
            name = host if port == "443" else f"{host}:{port}"
            if name not in names:
                names.append(name)
    return names


def trust_tailscale_serve(status: dict) -> list[str]:
    """Add Serve names to the root-owned loopback TLS host list (#570/#557).

    Tailscale Serve ends HTTPS and forwards to Apache over loopback HTTP, so
    same-origin checks (settings, rollback) need this node's own Serve name.
    Administrator entries are kept; an unsafe existing file is left alone.
    """
    names = tailscale_serve_names(status)
    if not names:
        return []
    existing: list[str] = []
    try:
        info = TRUSTED_TLS_HOSTS.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size > 8192:
            return []
        existing = [line.strip() for line in TRUSTED_TLS_HOSTS.read_text(encoding="utf-8").splitlines() if line.strip()]
    except FileNotFoundError:
        pass
    known = {line.lower() for line in existing}
    added = [name for name in names if name not in known]
    if added:
        atomic_write(TRUSTED_TLS_HOSTS, "\n".join(existing + added) + "\n", 0o644)
    return added


def self_test() -> None:
    global CONFIG_ROOT, STATE_PATH, MANAGED_AVAILABLE, MANAGED_ENABLED
    with tempfile.TemporaryDirectory(prefix="asr-apache-listeners-") as temporary:
        root = Path(temporary)
        CONFIG_ROOT = root / "apache2"
        STATE_PATH = root / "allscan-reimagined" / "apache-listeners.json"
        MANAGED_AVAILABLE = CONFIG_ROOT / "conf-available" / MANAGED_NAME
        MANAGED_ENABLED = CONFIG_ROOT / "conf-enabled" / MANAGED_NAME
        (CONFIG_ROOT / "conf-enabled").mkdir(parents=True)
        (CONFIG_ROOT / "sites-enabled").mkdir(parents=True)
        (CONFIG_ROOT / "ports.conf").write_text("Listen 80\nListen 443\n", encoding="utf-8")
        os.environ["ASR_APACHE_LISTENER_SKIP_CONFIGTEST"] = "1"
        log_line = '    CustomLog ${APACHE_LOG_DIR}/access.log combined\n'
        customized = '    CustomLog ${APACHE_LOG_DIR}/access.log combined env=custom\n'
        default_log = CONFIG_ROOT / "sites-enabled" / "000-default.conf"
        default_log.write_text(log_line + customized, encoding="utf-8")
        configure_polling_logs()
        filtered = default_log.read_text(encoding="utf-8")
        assert filtered == log_line.rstrip() + ' "' + POLL_LOG_EXPRESSION + '"\n' + customized
        assert polling_log_config(filtered) == filtered
        assert all(action in POLL_LOG_EXPRESSION for action in (
            "bridge-status", "fast-standard-activity", "fast-ysf-net-activity",
            "fast-next-mode-activity", "zello-fast-relay"))
        assert "%{REQUEST_STATUS} == 200" in POLL_LOG_EXPRESSION
        assert "%{REQUEST_METHOD} == 'GET'" in POLL_LOG_EXPRESSION
        assert "%{REQUEST_URI} == '/asr/asr-api.php'" in POLL_LOG_EXPRESSION
        fake_ss = "\n".join(
            (
                'LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("apache2",pid=10,fd=4))',
                'LISTEN 0 511 0.0.0.0:18080 0.0.0.0:* users:(("apache2",pid=10,fd=5))',
                'LISTEN 0 128 0.0.0.0:9999 0.0.0.0:* users:(("other",pid=20,fd=6))',
            )
        )
        assert preserve(ss_output=fake_ss) == {18080}
        assert load_state() == {18080}
        assert "Listen 18080" in MANAGED_AVAILABLE.read_text(encoding="utf-8")
        assert "Listen 80" not in MANAGED_AVAILABLE.read_text(encoding="utf-8")
        assert preserve(ss_output="") == {18080}, "saved custom ports must survive later updates"
        global TRUSTED_TLS_HOSTS
        TRUSTED_TLS_HOSTS = root / "trusted-loopback-tls-hosts"
        serve = {"TCP": {"443": {"HTTPS": True}}, "Web": {
            "Node-A.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:80"}}},
            "node-b.tail1.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:80"}}},
            "node-c.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": "https://example.org"}}},
            "node-d.example.org:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1"}}},
            "node-e.tail1.ts.net:443": {"Handlers": {"/api": {"Proxy": "http://127.0.0.1:80"}}}}}
        assert tailscale_serve_names(serve) == ["node-a.tail1.ts.net", "node-b.tail1.ts.net:8443"]
        assert tailscale_serve_names({"Web": "bad"}) == [] and tailscale_serve_names([]) == []
        TRUSTED_TLS_HOSTS.write_text("radio.example.org\n", encoding="utf-8")
        assert trust_tailscale_serve(serve) == ["node-a.tail1.ts.net", "node-b.tail1.ts.net:8443"]
        assert TRUSTED_TLS_HOSTS.read_text(encoding="utf-8") == "radio.example.org\nnode-a.tail1.ts.net\nnode-b.tail1.ts.net:8443\n"
        assert stat.S_IMODE(TRUSTED_TLS_HOSTS.stat().st_mode) == 0o644
        assert trust_tailscale_serve(serve) == [], "names are added once"
        TRUSTED_TLS_HOSTS.unlink()
        TRUSTED_TLS_HOSTS.symlink_to(root / "elsewhere")
        assert trust_tailscale_serve(serve) == [] and not (root / "elsewhere").exists()
        print("Tailscale Serve loopback trust self-test: PASS")
    print("Apache listener preservation self-test: PASS")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("capture")
    subparsers.add_parser("configure-polling-logs")
    add_parser = subparsers.add_parser("add")
    add_parser.add_argument("port", type=int)
    subparsers.add_parser("apply")
    subparsers.add_parser("self-test")
    subparsers.add_parser("trust-tailscale-serve")
    args = parser.parse_args()
    if args.command == "self-test":
        self_test()
        return
    if os.geteuid() != 0:
        parser.error("root is required")
    if args.command == "capture":
        preserve()
    elif args.command == "configure-polling-logs":
        configure_polling_logs()
    elif args.command == "trust-tailscale-serve":
        try:
            status = json.loads(subprocess.run(["tailscale", "serve", "status", "--json"], capture_output=True,
                                               text=True, timeout=10, check=False).stdout or "{}")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return
        for name in trust_tailscale_serve(status):
            print(f"Trusted Tailscale Serve name for same-origin checks: {name}")
    elif args.command == "add":
        if not 0 < args.port < 65536:
            parser.error("port must be between 1 and 65535")
        preserve({args.port})
    else:
        render_validated(load_state())


if __name__ == "__main__":
    main()
