#!/usr/bin/env python3
"""Publish sanitized reflector client snapshots for a containerized ASR web tier."""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

DEFAULT_CONFIG = Path("/etc/allscan-reimagined/bridge-client-sources.json")
DEFAULT_OUTPUT = Path("/run/allscan-reimagined-bridge-clients-host")
# A reflector relay ASR runs in front of a local reflector (#708) publishes
# its live sessions here; the reflector itself then sees every client as local.
RELAY_ROOT = Path("/run/asr-standalone-admin")
CALLSIGN = re.compile(r"[A-Z0-9][A-Z0-9/._ -]{0,19}")
BRIDGE_ID = re.compile(r"[a-z][a-z0-9_-]{1,31}")
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
LOG_LINE = re.compile(
    r"^[A-Z]:\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.\d+\s+(.*)$"
)
ROSTER_ROW = re.compile(
    r"^\s*([A-Z0-9][A-Z0-9 ./_-]{0,19})\s+:\s+(\S+)\s+(\d+)/(\d+)\s*$"
)


class CollectorError(RuntimeError):
    pass


class UpstreamUnavailable(CollectorError):
    pass


UPSTREAM_DOWN = r"DMR, Connection to the master has timed out|TGIF DMR socket lost|TGIF authentication rejected by master|TGIF configuration rejected by master|TGIF DMR session closed|TGIF DMR reconnect failed"
UPSTREAM_UP = r"DMR, Logged into the master successfully|TGIF DMR session configured and online"


def recent_upstream_outage(bridge_id: str, roster_path: Path, now: int) -> bool:
    """Fail closed unless this live service has explicit, recent upstream failure evidence."""
    if not BRIDGE_ID.fullmatch(bridge_id):
        return False
    try:
        # The installed producer refreshes its roster source every 30 seconds,
        # including while disconnected. A dead or broken producer must still fail.
        info = roster_path.lstat()
        if (roster_path.is_symlink() or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or not -5 <= now - info.st_mtime <= 90):
            return False
        dmr_rows(read_json_file(roster_path), now, 45)
        unit = f"asr-dmr-mmdvm-{bridge_id}.service"
        status = subprocess.run(
            ["systemctl", "show", unit, "-p", "ActiveState", "-p", "SubState", "-p", "InvocationID"],
            capture_output=True, text=True, timeout=3, check=True,
        )
        values = dict(line.split("=", 1) for line in status.stdout.splitlines() if "=" in line)
        invocation = values.get("InvocationID", "")
        if (values.get("ActiveState") != "active" or values.get("SubState") != "running"
                or not re.fullmatch(r"[0-9a-f]{32}", invocation) or invocation == "0" * 32):
            return False
        evidence = subprocess.run(
            ["journalctl", "--no-pager", "-q", "-o", "json", "-n", "1",
             "--grep", f"{UPSTREAM_DOWN}|{UPSTREAM_UP}",
             f"_SYSTEMD_INVOCATION_ID={invocation}", f"_SYSTEMD_UNIT={unit}"],
            capture_output=True, text=True, timeout=3, check=True,
        )
        if not evidence.stdout.strip():
            return False
        entry = json.loads(evidence.stdout)
        age = now - int(entry["__REALTIME_TIMESTAMP"]) / 1000000
        return -5 <= age <= 150 and bool(re.search(UPSTREAM_DOWN, entry["MESSAGE"]))
    except (CollectorError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return False



def epoch_utc(value: str) -> int:
    try:
        parsed = dt.datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=dt.timezone.utc
        )
    except ValueError:
        return 0
    return int(parsed.timestamp())


def safe_callsign(value: Any) -> str:
    value = " ".join(str(value).strip().upper().split())
    return value if CALLSIGN.fullmatch(value) else ""


def read_json_file(path: Path, max_bytes: int = 2 * 1024 * 1024) -> dict[str, Any]:
    info = path.lstat()
    if (path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_size < 2 or info.st_size > max_bytes):
        raise CollectorError(f"unsafe JSON source: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CollectorError(f"invalid JSON source: {path}") from exc
    if not isinstance(payload, dict):
        raise CollectorError(f"invalid JSON source: {path}")
    return payload


def docker_output(container: str, arguments: list[str], timeout: int = 10) -> str:
    if not CONTAINER.fullmatch(container):
        raise CollectorError("invalid Docker container name")
    result = subprocess.run(
        ["docker", arguments[0], container, *arguments[1:]], capture_output=True, text=True,
        timeout=timeout, check=False, env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode:
        raise CollectorError(f"Docker source unavailable: {container}")
    return result.stdout


def docker_exec_json(container: str, path: str) -> dict[str, Any]:
    if not path.startswith("/") or "\0" in path or ".." in Path(path).parts:
        raise CollectorError("invalid container JSON path")
    raw = docker_output(container, ["exec", "cat", path])
    if len(raw.encode("utf-8")) > 2 * 1024 * 1024:
        raise CollectorError("container JSON source is too large")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CollectorError("container JSON source is invalid") from exc
    if not isinstance(payload, dict):
        raise CollectorError("container JSON source is invalid")
    return payload


def docker_file_mtime(container: str, path: str) -> int:
    if not path.startswith("/") or "\0" in path or ".." in Path(path).parts:
        raise CollectorError("invalid container file path")
    raw = docker_output(container, ["exec", "stat", "-c", "%Y", "--", path]).strip()
    if not raw.isdigit():
        raise CollectorError("container source timestamp is invalid")
    return int(raw)


def docker_logs(container: str, tail_lines: int) -> list[str]:
    tail_lines = min(20_000, max(100, tail_lines))
    # docker logs writes to stderr for the json-file log driver.
    result = subprocess.run(
        ["docker", "logs", "--tail", str(tail_lines), container],
        capture_output=True, text=True, timeout=15, check=False,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode:
        raise CollectorError(f"Docker log source unavailable: {container}")
    return (result.stdout + "\n" + result.stderr).splitlines()


def tail_lines(path: Path, max_bytes: int = 2 * 1024 * 1024) -> list[str]:
    info = path.lstat()
    if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CollectorError(f"unsafe log source: {path}")
    with path.open("rb") as handle:
        handle.seek(max(0, info.st_size - max_bytes))
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raw = raw[-max_bytes:]
    return raw.decode("utf-8", errors="replace").splitlines()[-12_000:]


def resolve_log_path(pattern: str, now: int) -> Path:
    if not pattern.startswith("/") or "\0" in pattern or ".." in Path(pattern).parts:
        raise CollectorError("invalid reflector log path")
    value = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime(pattern)
    path = Path(value)
    if not path.is_file():
        raise CollectorError(f"reflector log source unavailable: {path}")
    return path


def roster_rows(lines: list[str], header: str, now: int, max_age: int) -> list[dict[str, Any]]:
    latest_epoch = 0
    latest: dict[str, str] = {}
    pending_epoch = 0
    pending: dict[str, str] = {}
    pending_header = False

    def finish() -> None:
        nonlocal latest_epoch, latest, pending_epoch, pending, pending_header
        if pending_header:
            # An empty roster is authoritative too.
            latest_epoch, latest = pending_epoch, pending.copy()
        pending_epoch, pending, pending_header = 0, {}, False

    for line in lines:
        matched = LOG_LINE.fullmatch(line)
        if not matched:
            continue
        epoch, message = epoch_utc(matched.group(1)), matched.group(2)
        if pending_header:
            row = ROSTER_ROW.fullmatch(message)
            if row and epoch == pending_epoch:
                timer, timeout = int(row.group(3)), int(row.group(4))
                callsign = safe_callsign(row.group(1))
                if callsign and not row.group(2).startswith(("127.", "::1", "[::1]", "::ffff:127.")) and timeout > 0 and 0 <= timer < timeout:
                    pending[row.group(2)] = callsign
                continue
            finish()
        if message == header:
            pending_header, pending_epoch, pending = True, epoch, {}
        elif message in {"No repeaters linked", "No repeaters/gateways linked"}:
            latest_epoch, latest = epoch, {}
    finish()
    if latest_epoch <= 0 or latest_epoch > now + 300 or now - latest_epoch > max_age:
        raise CollectorError("reflector roster is stale or incomplete")
    return [
        {"callsign": callsign, "connected": True, "last_seen_epoch": latest_epoch}
        for callsign in latest.values()
    ]


def m17_rows(payload: dict[str, Any], now: int) -> list[dict[str, Any]]:
    clients = payload.get("Clients")
    if not isinstance(clients, list):
        raise CollectorError("M17 source has no authoritative Clients list")
    rows = []
    for client in clients:
        if not isinstance(client, dict):
            continue
        callsign = safe_callsign(client.get("Callsign", ""))
        protocol = str(client.get("Protocol", "M17")).strip().upper()
        if callsign and str(client.get("IP", "")).strip() not in {"127.0.0.1", "::1", "::ffff:127.0.0.1"} and protocol in {"", "M17"}:
            rows.append({"callsign": callsign, "connected": True,
                         "last_seen_epoch": now})
    return rows


def dmr_rows(payload: dict[str, Any], now: int, max_client_age: int) -> list[dict[str, Any]]:
    clients = payload.get("clients")
    meta = payload.get("_asr_meta", {})
    kind = meta.get("clients", {}).get("kind") if isinstance(meta, dict) else None
    if not isinstance(clients, list) or kind != "current":
        raise CollectorError("DMR source is not an authoritative current roster")
    rows = []
    for client in clients:
        if not isinstance(client, dict) or client.get("connected") is not True:
            continue
        try:
            seen = int(client.get("last_seen_epoch", 0))
        except (TypeError, ValueError):
            continue
        if seen <= 0 or seen > now + 300 or now - seen > max_client_age:
            continue
        callsign = safe_callsign(client.get("callsign", ""))
        dmrid = str(client.get("dmrid") or client.get("id") or "").strip()
        if not callsign and not re.fullmatch(r"[1-9][0-9]{2,8}", dmrid):
            continue
        row: dict[str, Any] = {"connected": True, "last_seen_epoch": seen}
        if callsign:
            row["callsign"] = callsign
        if re.fullmatch(r"[1-9][0-9]{2,8}", dmrid):
            row["dmrid"] = dmrid
        rows.append(row)
    return rows


def dedupe(rows: list[dict[str, Any]], excludes: set[str]) -> list[dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        callsign = safe_callsign(row.get("callsign", ""))
        if callsign in excludes:
            continue
        dmrid = str(row.get("dmrid", "")).strip()
        key = f"id:{dmrid}" if dmrid else f"call:{callsign}"
        if key not in {"id:", "call:"}:
            result[key] = row
    return sorted(result.values(), key=lambda item: (
        safe_callsign(item.get("callsign", "")), str(item.get("dmrid", ""))))


def relay_rows(bridge_id: str, mode: str, now: int, root: Path = RELAY_ROOT) -> list[dict[str, Any]] | None:
    """The relay's current clients, or None when this bridge has no live relay."""
    path = root / bridge_id / "sessions.json"
    try:
        info = path.lstat()
    except OSError:
        return None
    if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
        return None
    try:
        payload = read_json_file(path, 262144)
    except (CollectorError, OSError, ValueError):
        return None
    updated = payload.get("updatedEpoch")
    if (payload.get("schema") != 1 or payload.get("adapter") != "asr-reflector-relay"
            or payload.get("bridgeId") != bridge_id or payload.get("mode") != mode
            or type(updated) is not int or abs(now - updated) > 15
            or not isinstance(payload.get("clients"), list)):
        return None
    rows = []
    for client in payload["clients"][:500]:
        callsign = safe_callsign(client.get("callsign")) if isinstance(client, dict) else ""
        if callsign:
            since = client.get("connected_since_epoch")
            rows.append({"callsign": callsign, "connected": True,
                         "last_seen_epoch": int(client.get("last_seen_epoch") or now),
                         "connected_since_epoch": since if type(since) is int and 0 < since <= now else now})
    return rows


def collect_bridge(bridge_id: str, spec: dict[str, Any], now: int,
                   default_max_age: int) -> dict[str, Any]:
    mode = str(spec.get("mode", "")).lower()
    source = spec.get("source")
    if mode not in {"dmr", "ysf", "p25", "nxdn", "m17"} or not isinstance(source, dict):
        raise CollectorError(f"invalid source configuration for {bridge_id}")
    source_type = source.get("type")
    max_age = int(spec.get("maxSourceAge", default_max_age))
    if not 10 <= max_age <= 900:
        raise CollectorError(f"invalid source age for {bridge_id}")
    live = relay_rows(bridge_id, mode, now) if mode in {"ysf", "p25", "nxdn", "m17"} else None
    if live is not None:
        rows = live
    elif mode == "m17" and source_type == "docker_json":
        container = str(source.get("container", ""))
        path = str(source.get("path", ""))
        mtime = docker_file_mtime(container, path)
        if mtime > now + 300 or now - mtime > max_age:
            raise CollectorError("M17 roster source is stale")
        rows = m17_rows(docker_exec_json(container, path), now)
    elif mode == "ysf" and source_type == "docker_logs":
        rows = roster_rows(
            docker_logs(str(source.get("container", "")), int(source.get("tailLines", 4000))),
            "Currently linked repeaters/gateways:", now, max_age,
        )
    elif mode in {"p25", "nxdn"} and source_type == "reflector_log":
        rows = roster_rows(
            tail_lines(resolve_log_path(str(source.get("pathPattern", "")), now)),
            "Currently linked repeaters:", now, max_age,
        )
    elif mode == "dmr" and source_type == "json_file":
        path = Path(str(source.get("path", "")))
        health_value = str(source.get("healthPath", "")).strip()
        health_path = Path(health_value) if health_value else path
        try:
            info = health_path.lstat()
        except FileNotFoundError:
            if health_value and recent_upstream_outage(bridge_id, path, now):
                raise UpstreamUnavailable("TGIF upstream unavailable")
            raise
        if health_path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CollectorError("DMR roster health source is unsafe")
        if info.st_mtime > now + 300:
            raise CollectorError("DMR roster source timestamp is in the future")
        if now - int(info.st_mtime) > max_age:
            if health_value and recent_upstream_outage(bridge_id, path, now):
                raise UpstreamUnavailable("TGIF upstream unavailable")
            raise CollectorError("DMR roster source is stale")
        max_client_age = int(spec.get("maxClientAge", 45))
        if not 1 <= max_client_age <= max_age:
            raise CollectorError(f"invalid DMR client age for {bridge_id}")
        rows = dmr_rows(read_json_file(path), now, max_client_age)
    else:
        raise CollectorError(f"unsupported source for {bridge_id}")
    exclude_values = spec.get("excludeCallsigns", [])
    if not isinstance(exclude_values, list):
        raise CollectorError(f"invalid callsign exclusions for {bridge_id}")
    excluded_ids = {str(value).strip() for value in spec.get("excludeDmrIds", [])}
    rows = [row for row in rows if str(row.get("dmrid", "")).strip() not in excluded_ids]
    excluded = {safe_callsign(value) for value in exclude_values}
    excluded.discard("")
    return {"schema": 1, "bridgeId": bridge_id, "mode": mode,
            "updatedEpoch": now, "clients": dedupe(rows, excluded)}


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fchmod(handle.fileno(), 0o644)
            os.fchown(handle.fileno(), 0, 0)
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def load_config(path: Path) -> dict[str, Any]:
    info = path.lstat()
    if path.is_symlink() or info.st_uid != 0 or info.st_mode & 0o022:
        raise CollectorError("bridge-client source configuration is unsafe")
    payload = read_json_file(path, 256 * 1024)
    if payload.get("schema") != 1 or not isinstance(payload.get("bridges"), dict):
        raise CollectorError("bridge-client source configuration is invalid")
    return payload


def run(config_path: Path, now: int | None = None) -> int:
    config = load_config(config_path)
    output = DEFAULT_OUTPUT
    if not output.is_absolute() or ".." in output.parts or output.is_symlink():
        raise CollectorError("bridge-client output directory is unsafe")
    output.mkdir(parents=True, exist_ok=True)
    info = output.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise CollectorError("bridge-client output directory is unsafe")
    os.chmod(output, 0o755)
    lock = output / ".collector.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return 0
    epoch = int(time.time() if now is None else now)
    failures: list[str] = []
    configured = set()
    try:
        for bridge_id, spec in config["bridges"].items():
            if not isinstance(bridge_id, str) or not BRIDGE_ID.fullmatch(bridge_id) or not isinstance(spec, dict):
                failures.append(str(bridge_id))
                continue
            configured.add(bridge_id)
            try:
                snapshot = collect_bridge(
                    bridge_id, spec, epoch, int(config.get("maxSourceAge", 180))
                )
                atomic_json(output / f"{bridge_id}.json", snapshot)
                marker = output / f".{bridge_id}.upstream-outage"
                if marker.exists():
                    marker.unlink()
                    print(f"{bridge_id}: TGIF roster recovered", flush=True)
            except UpstreamUnavailable:
                # An unavailable roster must never be published as an empty,
                # healthy roster. Other bridges continue to publish normally.
                (output / f"{bridge_id}.json").unlink(missing_ok=True)
                marker = output / f".{bridge_id}.upstream-outage"
                if not marker.exists():
                    atomic_json(marker, {"sinceEpoch": epoch})
                    print(f"{bridge_id}: TGIF upstream unavailable; roster withdrawn", flush=True)
            except (CollectorError, OSError, TypeError, ValueError, subprocess.SubprocessError) as exc:
                # Never leave an old roster looking current after source failure.
                (output / f"{bridge_id}.json").unlink(missing_ok=True)
                failures.append(f"{bridge_id}: {exc}")
        for stale in output.glob("*.json"):
            if stale.stem not in configured and BRIDGE_ID.fullmatch(stale.stem):
                stale.unlink(missing_ok=True)
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
    if failures:
        print("host bridge-client sources failed: " + "; ".join(failures), file=os.sys.stderr)
        return 1
    return 0


def self_test() -> None:
    now = 1_795_177_200
    lines = [
        "M: 2026-11-20 12:18:49.216 Currently linked repeaters/gateways:",
        "M: 2026-11-20 12:18:49.216     KE7WIL    : 127.0.0.1:49304 4/60",
        "M: 2026-11-20 12:18:49.216     KF0WSS    : 198.51.100.8:35771 0/60",
    ]
    rows = roster_rows(lines, "Currently linked repeaters/gateways:", now, 180)
    assert [row["callsign"] for row in rows] == ["KF0WSS"]
    assert all("ip" not in row and "address" not in row for row in rows)
    assert m17_rows({"Clients": [{"Callsign": "KE7WIL", "IP": "127.0.0.1",
                                  "Protocol": "M17"}]}, now) == []
    dmr = {"clients": [
        {"callsign": "KE7WIL", "dmrid": "3224939", "connected": True,
         "last_seen_epoch": now - 5},
        {"callsign": "OLD1", "dmrid": "1234567", "connected": True,
         "last_seen_epoch": now - 46},
    ], "_asr_meta": {"clients": {"kind": "current", "mode": "dmr"}}}
    assert [row["callsign"] for row in dmr_rows(dmr, now, 45)] == ["KE7WIL"]
    try:
        roster_rows(lines, "Currently linked repeaters/gateways:", now + 181, 180)
    except CollectorError:
        pass
    else:
        raise AssertionError("stale roster was accepted")
    try:
        m17_rows({"Users": []}, now)
    except CollectorError:
        pass
    else:
        raise AssertionError("malformed M17 roster was accepted")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "ysf_1002").mkdir()
        relay = {"schema": 1, "adapter": "asr-reflector-relay", "bridgeId": "ysf_1002", "mode": "ysf",
                 "updatedEpoch": now, "clients": [{"callsign": "KE7WIL", "connected_since_epoch": now - 9,
                                                   "last_seen_epoch": now - 1}]}
        (root / "ysf_1002" / "sessions.json").write_text(json.dumps(relay))
        os.chmod(root / "ysf_1002" / "sessions.json", int("644", 8))
        live = relay_rows("ysf_1002", "ysf", now, root)
        assert live and live[0]["callsign"] == "KE7WIL" and live[0]["connected_since_epoch"] == now - 9
        assert relay_rows("ysf_1002", "ysf", now + 60, root) is None, "stale relay list trusted"
        assert relay_rows("p25_1003", "p25", now, root) is None
        os.chmod(root / "ysf_1002" / "sessions.json", int("666", 8))  # deliberately unsafe: proves it is rejected
        assert relay_rows("ysf_1002", "ysf", now, root) is None, "writable relay list trusted"
    print("host bridge-client source, freshness, sanitization, and DMR roster self-test: ok")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    try:
        return run(args.config)
    except (CollectorError, OSError, TypeError, ValueError) as exc:
        print(f"host bridge-client collection failed: {exc}", file=os.sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
