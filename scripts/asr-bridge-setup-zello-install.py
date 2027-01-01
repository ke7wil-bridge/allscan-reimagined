#!/usr/bin/env python3
"""Transactional installer for the ASR-managed Zello bridge."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RUNTIME_SOURCE = Path(os.environ.get(
    "ASR_ZELLO_RUNTIME_SOURCE", "/usr/local/share/allscan-reimagined/runtime/zello"))
STATE = "/var/lib/allscan-reimagined/bridge-setup/installations"
SERVICE = "allscan-reimagined-zello.service"
UNIT = f"/etc/systemd/system/{SERVICE}"

class InstallError(RuntimeError):
    pass

def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    if not spec or not spec.loader:
        raise InstallError(f"missing {filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

planner = load("zello_installer_plan", "asr-bridge-setup-zello.py")
session_patch = load("zello_session_patch", "asr-zello-session-patch.py")

# Root-only files the host's systemd service or the root helper read at their
# real /etc path. On Docker nodes the ASR config directory is a web-visible
# volume, so these must never be mapped into it (the service manager would not
# find them, and a web-writable directory must not hold root's service config).
HOST_ONLY = frozenset({
    "/etc/allscan-reimagined/zello-isolated.json",
    "/etc/allscan-reimagined/zello-install-pending.json",
    "/etc/allscan-reimagined/zello-retire-pending.json",
    "/etc/allscan-reimagined/zello-local-runtime.json",
})

def rooted(root: Path, logical: str) -> Path:
    if not logical.startswith("/") or ".." in Path(logical).parts:
        raise InstallError("unsafe managed path")
    path = root / logical.lstrip("/")
    if root == Path("/") and logical not in HOST_ONLY:
        # Docker nodes: ASR/Asterisk configuration and bridge runtime live in
        # mounted host directories. The provisioning backend maps them and
        # refuses symbolic links inside the mapped tree itself.
        try:
            mapped = planner.provisioning_backend().map_path(root, logical)
        except Exception as exc:
            raise InstallError("unsafe managed path") from exc
        if mapped != path:
            return mapped
    current = root.resolve()
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise InstallError(f"symbolic link in managed path: {logical}")
    return path

def atomic(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            if path.exists():
                owner = path.stat()
                os.fchown(handle.fileno(), owner.st_uid, owner.st_gid)
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)

def clean_secret(value: str, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum or "\0" in value or "\r" in value or "\n" in value:
        raise InstallError(f"invalid {label}")
    return value

def validate_private_key(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 16384 or "\0" in value:
        raise InstallError("invalid Zello private key")
    value = value.strip().replace("\r\n", "\n")
    if not re.fullmatch(r"-----BEGIN (?:RSA )?PRIVATE KEY-----\n[A-Za-z0-9+/=\n]+\n-----END (?:RSA )?PRIVATE KEY-----", value):
        raise InstallError("Zello private key is not PEM formatted")
    return value + "\n"

def env_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$") + '"'

def compose_yaml(plan: dict[str, Any]) -> str:
    root = plan["resources"]["root"]
    stock = plan["resources"]["stockWeb"]
    return f"""services:
  zello:
    image: allscan-reimagined/zello:managed
    container_name: asr-zello-bridge
    network_mode: host
    restart: unless-stopped
    environment:
      ASR_ZELLO_SECRETS: "/run/secrets/zello.json"
      USRP_BIND: "127.0.0.1"
      USRP_HOST: "127.0.0.1"
      USRP_RXPORT: "{plan['ports']['usrp_rx']}"
      USRP_TXPORT: "{plan['ports']['usrp_tx']}"
      ASR_ZELLO_TO_ASL_GAIN_DB: "{plan['settings'].get('zello_to_asl_gain_db', 0)}"
      ASR_ASL_TO_ZELLO_GAIN_DB: "{plan['settings'].get('asl_to_zello_gain_db', 0)}"
      USRP_GAIN_RX_DB: "{plan['settings'].get('asl_to_zello_gain_db', 0)}"
      USRP_GAIN_TX_DB: "{plan['settings'].get('zello_to_asl_gain_db', 0)}"
      ZELLO_PRIVATE_KEY: "/run/secrets/zello.key"
      ASR_ZELLO_HEALTH: "/run/zello/status.json"
      ZELLO_GLOBAL_BANS: "/run/asr-global/global-bans.list"
      ZELLO_SESSION_KICKS: "/run/asr-global/asr-zello-kicks.json"
    volumes:
      - {root}/secrets/zello.json:/run/secrets/zello.json:ro
      - {root}/secrets/zello.key:/run/secrets/zello.key:ro
      - {root}/runtime:/run/zello
      - {stock}:/var/www/html/allscan
      - /var/lib/allscan-reimagined/admin:/run/asr-global:ro
    healthcheck:
      test:
        - CMD-SHELL
        - >-
          python3 -c 'import json,time; d=json.load(open("/run/zello/status.json")); assert d["state"] == "online" and d.get("channelReady") is True and 0 <= time.time()-int(d.get("epoch",0)) < 120'
      interval: 10s
      timeout: 3s
      retries: 9
      start_period: 10s
"""

def unit_text(plan: dict[str, Any]) -> str:
    root = plan["resources"]["root"]
    compose = plan["resources"]["compose"]
    return f"""[Unit]
Description=ASR managed Zello bridge
After=docker.service network-online.target asterisk.service
Requires=docker.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=/bin/mkdir -p {root}/runtime
ExecStartPre=/usr/bin/test -f /var/lib/allscan-reimagined/admin/global-bans.list
ExecStart=/usr/bin/docker compose -f {compose} up -d
ExecStop=/usr/bin/docker compose -f {compose} down
TimeoutStartSec=120

[Install]
WantedBy=multi-user.target
"""

def file_spec(root: Path, plan: dict[str, Any], secrets: dict[str, str]) -> dict[str, tuple[bytes, int]]:
    outputs = planner.integration_files(root, plan)
    settings = plan["settings"]
    password = clean_secret(secrets.get("password", ""), "Zello password", 256)
    private_key = validate_private_key(secrets.get("privateKey", ""))
    credentials = {
        "username": settings["username"], "password": password,
        "channel": settings["channel"], "issuer": settings["issuer"],
        "wsEndpoint": settings["ws_endpoint"],
    }
    outputs[plan["resources"]["credentials"]] = (
        (json.dumps(credentials, separators=(",", ":")) + "\n").encode(), 0o600)
    outputs[plan["resources"]["privateKey"]] = (private_key.encode(), 0o600)
    outputs[plan["resources"]["compose"]] = (compose_yaml(plan).encode(), 0o644)
    outputs[UNIT] = (unit_text(plan).encode(), 0o644)
    return outputs

def prepare_runtime_source(source: Path, destination: Path) -> None:
    """Stage upstream Zello source and enforce the chan_usrp unkey debounce."""
    shutil.copytree(source, destination)
    usrp = destination / "asl_zello_bridge/usrp.py"
    if not usrp.is_file():
        raise InstallError("Zello runtime is missing asl_zello_bridge/usrp.py")
    zello = destination / "asl_zello_bridge/zello.py"
    if not zello.is_file():
        raise InstallError("Zello runtime is missing asl_zello_bridge/zello.py")
    session_patch.patch_file(zello)
    text = usrp.read_text()
    marker = "def _commit_usrp_off(self):"
    if marker not in text:
        transport = "        self._transport = None\n\n        self._usrp_ptt = usrp_ptt"
        replacement = "        self._transport = None\n        self._usrp_off_handle = None\n\n        self._usrp_ptt = usrp_ptt"
        false_edge = """    def datagram_received(self, data, addr):
        ptt = self._frame_ptt_state(data)
        if not ptt:
            if self._usrp_ptt.is_set():
                _write_relay_state(False)
            self._usrp_ptt.clear()
            return

        if not self._usrp_ptt.is_set():
"""
        debounced_edge = """    def _commit_usrp_off(self):
        self._usrp_off_handle = None
        if self._usrp_ptt.is_set():
            _write_relay_state(False)
        self._usrp_ptt.clear()

    def datagram_received(self, data, addr):
        ptt = self._frame_ptt_state(data)
        if not ptt:
            # chan_usrp can emit an isolated false marker during continuous TX.
            # Delay the edge so the following voice frame can cancel it.
            if self._usrp_ptt.is_set() and self._usrp_off_handle is None:
                self._usrp_off_handle = asyncio.get_running_loop().call_later(
                    0.15, self._commit_usrp_off)
            return

        if self._usrp_off_handle is not None:
            self._usrp_off_handle.cancel()
            self._usrp_off_handle = None
        if not self._usrp_ptt.is_set():
"""
        if transport not in text or false_edge not in text:
            raise InstallError("unsupported Zello USRP runtime; relay debounce cannot be applied safely")
        text = text.replace(transport, replacement, 1).replace(false_edge, debounced_edge, 1)
    startup_anchor = "        self._zello_ptt = zello_ptt"
    startup_reset = startup_anchor + "\n        _write_relay_state(False)"
    if startup_reset not in text:
        if text.count(startup_anchor) != 1:
            raise InstallError("unsupported Zello USRP runtime; relay startup reset cannot be applied safely")
        text = text.replace(startup_anchor, startup_reset, 1)
    # Correct the PCM amplitude conversion: decibels use 20*log10(amplitude).
    # The upstream runtime uses 10*log10, which doubles requested gain in dB.
    old_gain = "return math.pow(10, db / 10)"
    new_gain = "return math.pow(10, db / 20)"
    if old_gain in text:
        text = text.replace(old_gain, new_gain, 1)
    elif new_gain not in text:
        raise InstallError("unsupported Zello USRP gain conversion")
    # Support fractional dB consistently with the setup API and UI.
    for env_name in ("USRP_GAIN_RX_DB", "USRP_GAIN_TX_DB"):
        old = f"int(os.environ.get('{env_name}', 0))"
        new = f"float(os.environ.get('{env_name}', 0))"
        if old in text:
            text = text.replace(old, new, 1)
        elif new not in text:
            raise InstallError(f"unsupported Zello {env_name} parser")
    # Measure actual post-gain 16-bit PCM in both directions. The sidecar
    # shares only four numeric levels and timestamps; no voice is retained.
    # Keep the relay-state source patch idempotent across image rebuilds.
    meter_marker = "def _asr_audio_meter_pcm(pcm):"
    if meter_marker not in text:
        class_anchor = "class USRPController(asyncio.DatagramProtocol):"
        if text.count(class_anchor) != 1:
            raise InstallError("unsupported Zello USRP runtime; audio meter cannot be applied safely")
        meter_helpers = """import json as _asr_meter_json
import time as _asr_meter_time
import tempfile as _asr_meter_tempfile


def _asr_audio_meter_pcm(pcm):
    if not isinstance(pcm, (bytes, bytearray, memoryview)) or not pcm or len(pcm) % 2 or len(pcm) > 640:
        return 0, 0.0
    samples = struct.unpack('<' + str(len(pcm) // 2) + 'h', pcm)
    peak = max(abs(sample) for sample in samples)
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    return peak, rms


"""
        text = text.replace(class_anchor, meter_helpers + class_anchor, 1)
        init_anchor = "        self._usrp_gain_rx = db_to_linear(USRP_GAIN_RX_DB)"
        if text.count(init_anchor) != 1:
            raise InstallError("unsupported Zello USRP runtime; audio meter initialization unavailable")
        text = text.replace(init_anchor, """        self._asr_meter = {
            'inboundAudioPeak': 0, 'inboundAudioRms': 0.0, 'inboundAudioEpoch': 0.0,
            'outboundAudioPeak': 0, 'outboundAudioRms': 0.0, 'outboundAudioEpoch': 0.0,
        }
        self._asr_meter_last_write = 0.0
""" + init_anchor, 1)
        method_anchor = "    def connection_made(self, transport):"
        if text.count(method_anchor) != 1:
            raise InstallError("unsupported Zello USRP runtime; audio meter method unavailable")
        text = text.replace(method_anchor, """    def _asr_meter_sample(self, direction, pcm):
        if direction not in ('inbound', 'outbound'):
            return
        if not isinstance(pcm, (bytes, bytearray, memoryview)) or not pcm or len(pcm) % 2 or len(pcm) > 640:
            return
        try:
            peak, rms = _asr_audio_meter_pcm(pcm)
        except (ValueError, TypeError, OverflowError, struct.error):
            # Instrumentation is strictly best effort, never a voice-path fault.
            return
        now = _asr_meter_time.time()
        self._asr_meter[direction + 'AudioPeak'] = peak
        self._asr_meter[direction + 'AudioRms'] = rms
        self._asr_meter[direction + 'AudioEpoch'] = now
        if 0.0 <= now - self._asr_meter_last_write < 0.25:
            return
        # This directory is a container bind mount, not the public web root.
        path = '/run/zello/audio-meter.json'
        tmp = None
        try:
            # Unique O_EXCL temporary files avoid following a predictable
            # symlink in the shared container runtime directory. Permissions
            # are set before publication so readers never see a private file.
            fd, tmp = _asr_meter_tempfile.mkstemp(prefix='.audio-meter.', dir='/run/zello')
            with os.fdopen(fd, 'w') as handle:
                _asr_meter_json.dump(self._asr_meter, handle)
                handle.flush()
                os.fchmod(handle.fileno(), 0o644)
            os.replace(tmp, path)
            tmp = None
            self._asr_meter_last_write = now
        except (OSError, ValueError, TypeError):
            # Monitoring must never interrupt audio forwarding. Retry the
            # next frame after a failed write instead of suppressing updates.
            pass
        finally:
            if tmp is not None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

""" + method_anchor, 1)
        rx_anchor = "        loop.create_task(self._stream_out.write(frame))"
        tx_anchor = "        frame = header + pcm"
        if text.count(rx_anchor) != 1 or text.count(tx_anchor) != 1:
            raise InstallError("unsupported Zello USRP runtime; PCM measurement points unavailable")
        text = text.replace(rx_anchor, "        self._asr_meter_sample('outbound', frame)\n".replace('\\n', '\n') + rx_anchor, 1)
        text = text.replace(tx_anchor, "        self._asr_meter_sample('inbound', pcm)\n".replace('\\n', '\n') + tx_anchor, 1)
    usrp.write_text(text)
    if (marker not in text
            or "call_later(" not in text
            or "self._usrp_off_handle.cancel()" not in text
            or startup_reset not in text):
        raise InstallError("Zello relay debounce validation failed")


RUNTIME_MANIFEST = "asr-zello-runtime.json"
RUNTIME_CONTRACT = "asr-zello-v1"
RUNTIME_REQUIRED = {
    "Dockerfile", "asl_zello_bridge/usrp.py",
    "asl_zello_bridge/zello.py", "asl_zello_bridge/stream.py",
}
RUNTIME_TOP_LEVEL = {
    "Dockerfile", "pyproject.toml", "poetry.lock", "uv.lock",
    "setup.py", "setup.cfg", "MANIFEST.in", "requirements.txt",
    "requirements.lock",
}


def secure_runtime_path(path: Path, owner: int, *, directory: bool) -> None:
    """Only trusted, non-writable, non-linked inputs may reach a root Docker build."""
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid not in (0, owner)
            or info.st_mode & 0o022 or (not directory and info.st_nlink != 1)):
        raise InstallError("unsafe Zello runtime path; use root-owned regular files/directories")


def runtime_file_allowed(name: str) -> bool:
    return (name in RUNTIME_TOP_LEVEL
            or re.fullmatch(r"asl_zello_bridge/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py", name) is not None
            or re.fullmatch(r"requirements-[A-Za-z0-9_-]+\.txt", name) is not None)


def read_runtime(source: Path, *, owner: int = 0) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Validate an administrator-authorized, already ASR-compatible build context.

    Never fetch upstream code, infer permission from availability, copy a checkout,
    or execute supplied code during discovery. Only manifest-listed inputs are staged.
    """
    hint = ("Obtain an authorized ASR-compatible Zello runtime and install its "
            f"{RUNTIME_MANIFEST} at {source}. See ASR external Zello runtime documentation.")
    if not source.is_absolute() or ".." in source.parts or source == Path("/"):
        raise InstallError("unsafe Zello runtime path")
    try:
        for part in reversed((source, *source.parents)):
            secure_runtime_path(part, owner, directory=True)
        manifest_path = source / RUNTIME_MANIFEST
        secure_runtime_path(manifest_path, owner, directory=False)
        if manifest_path.stat().st_size > 128 * 1024:
            raise InstallError("Zello runtime manifest is too large")
        raw = manifest_path.read_bytes()
    except FileNotFoundError:
        raise InstallError("Zello runtime or authorization manifest is missing. " + hint) from None
    except OSError:
        raise InstallError("Zello runtime path cannot be read. " + hint) from None
    try:
        manifest = json.loads(raw)
    except (ValueError, UnicodeError):
        raise InstallError("invalid Zello runtime manifest. " + hint) from None
    if (not isinstance(manifest, dict) or manifest.get("schema") != 1
            or manifest.get("contract") != RUNTIME_CONTRACT
            or manifest.get("authorizedUse") is not True
            or manifest.get("authorizedBuild") is not True
            or not isinstance(manifest.get("permissionReference"), str)
            or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", manifest["permissionReference"])):
        raise InstallError("Zello runtime authorization or compatibility declaration is missing. " + hint)
    for key in ("source", "version"):
        if (not isinstance(manifest.get(key), str)
                or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,120}", manifest[key])):
            raise InstallError("Zello runtime source/version is invalid")
    files = manifest.get("files")
    if (not isinstance(files, dict) or not RUNTIME_REQUIRED <= files.keys()
            or len(files) > 256):
        raise InstallError("Zello runtime manifest is incomplete or incompatible. " + hint)
    contents: dict[str, bytes] = {}
    total = 0
    for name, digest in sorted(files.items()):
        if (not runtime_file_allowed(name) or not isinstance(digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise InstallError("unsafe or unsupported Zello runtime build input")
        path = source / name
        try:
            for parent in reversed(path.parents):
                if parent == source or source in parent.parents:
                    secure_runtime_path(parent, owner, directory=True)
            secure_runtime_path(path, owner, directory=False)
            total += path.stat().st_size
            if total > 32 * 1024 * 1024:
                raise InstallError("Zello runtime build inputs exceed size limit")
            content = path.read_bytes()
        except OSError:
            raise InstallError("Zello runtime build input is missing or unreadable") from None
        if hashlib.sha256(content).hexdigest() != digest:
            raise InstallError("Zello runtime checksum mismatch; obtain a current authorized manifest")
        if re.search(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----\s+[A-Za-z0-9+/=]{32}", content):
            raise InstallError("private key material in Zello runtime build input")
        if name.endswith(".py"):
            try:
                compile(content, name, "exec")
            except (SyntaxError, ValueError):
                raise InstallError("Zello runtime Python input is invalid") from None
        contents[name] = content
    # These are static compatibility checks, not evidence of live protocol behavior.
    combined = b"\n".join(data for name, data in contents.items() if name.endswith(".py"))
    for marker in (b"ASR_ZELLO_SECRETS", b"ASR_ZELLO_HEALTH", b"ZELLO_GLOBAL_BANS",
                   b"ZELLO_SESSION_KICKS", b"USRP_GAIN_RX_DB", b"USRP_GAIN_TX_DB",
                   b"audio-meter.json"):
        if marker not in combined:
            raise InstallError("Zello runtime lacks required ASR integration interfaces. " + hint)
    if not re.search(rb"async\s+def\s+clear\s*\(", contents["asl_zello_bridge/stream.py"]):
        raise InstallError("Zello runtime lacks required stream clear support (#351)")
    return ({"path": str(source), "source": manifest["source"],
             "version": manifest["version"], "contract": RUNTIME_CONTRACT,
             "manifestSha256": hashlib.sha256(raw).hexdigest()}, contents)


def docker_dependencies() -> None:
    for command, message in (
        (["/usr/bin/docker", "--version"], "Docker is missing; install Docker Engine"),
        (["/usr/bin/docker", "compose", "version"], "Docker Compose v2 is missing; install the Compose plugin"),
        (["/usr/bin/docker", "info"], "Docker daemon is unavailable; start Docker"),
    ):
        try:
            result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            raise InstallError(message) from None
        if result.returncode:
            raise InstallError(message)


def runtime_plan(root: Path, settings) -> dict[str, Any]:
    metadata, _ = read_runtime(RUNTIME_SOURCE)
    docker_dependencies()
    plan = planner.plan(root, settings)
    plan["runtime"] = metadata
    del plan["digest"]
    plan["digest"] = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return plan


def build_image(expected_runtime: dict[str, Any]) -> None:
    metadata, contents = read_runtime(RUNTIME_SOURCE)
    if metadata != expected_runtime:
        raise InstallError("Zello runtime preview is stale; preview again")
    with tempfile.TemporaryDirectory(prefix="asr-zello-runtime-") as raw_stage:
        stage = Path(raw_stage)
        for name, data in contents.items():
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        # Use only explicitly authorized, checksummed inputs. Existing patch
        # helpers remain available for independently authorized development,
        # but are not invoked against externally supplied source by ASR.
        result = subprocess.run(["/usr/bin/docker", "build", "-t", "allscan-reimagined/zello:managed",
                                 str(stage)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise InstallError("Zello runtime build failed; have the runtime administrator verify the authorized build inputs")


def restore_image(prior: str) -> None:
    if prior:
        subprocess.run(["docker", "image", "tag", prior, "allscan-reimagined/zello:managed"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.run(["docker", "image", "rm", "-f", "allscan-reimagined/zello:managed"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def verify_runtime(plan: dict[str, Any], started_at: int) -> None:
    running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", "asr-zello-bridge"],
                             capture_output=True, text=True)
    if running.returncode or running.stdout.strip() != "true":
        raise InstallError("Zello container did not start")
    last = ""
    for _ in range(40):
        health = subprocess.run(["docker", "inspect", "-f",
                                 "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                                 "asr-zello-bridge"], capture_output=True, text=True)
        last = health.stdout.strip()
        if health.returncode == 0 and last == "healthy":
            fresh = subprocess.run(
                ["/usr/bin/docker", "exec", "asr-zello-bridge", "python3", "-c",
                 'import json,sys,time; d=json.load(open("/run/zello/status.json")); '
                 'assert d["state"] == "online" and d.get("channelReady") is True '
                 'and int(sys.argv[1]) < int(d["epoch"]) <= time.time() '
                 'and time.time()-int(d["epoch"]) < 120', str(started_at)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if fresh.returncode == 0:
                break
        time.sleep(1)
    else:
        raise InstallError(f"Zello authentication/channel health did not pass: {last or 'unknown'}")
    node = plan["bridgeNode"]
    for _ in range(20):
        result = subprocess.run(["asterisk", "-rx", f"rpt stats {node}"],
                                capture_output=True, text=True)
        if result.returncode == 0 and f"NODE {node} STATISTICS" in result.stdout:
            return
        time.sleep(0.5)
    raise InstallError(f"Asterisk did not register Zello transport node {node}")

def install(root: Path, settings, secrets: dict[str, str], *, expected_digest: str,
            manage_services: bool = False, fail_after: int | None = None) -> dict[str, Any]:
    if manage_services and root != Path("/"):
        raise InstallError("service management is only valid for the real host")
    plan = runtime_plan(root, settings) if manage_services else planner.plan(root, settings)
    if plan["digest"] != expected_digest:
        raise InstallError("preview is stale; preview again")
    outputs = file_spec(root, plan, secrets)
    identity = settings.bridge_id
    record = f"{STATE}/{identity}.json"
    existing = rooted(root, record)
    old_record = json.loads(existing.read_text()) if existing.is_file() else None
    if old_record and old_record.get("bridgeType") != "zello":
        raise InstallError("existing installation belongs to another bridge type")
    allowed = set(old_record.get("ownedFiles", [])) if old_record else set()
    for logical in (*outputs, record):
        target = rooted(root, logical)
        if target.exists() and logical not in (planner.CONFIG, planner.RPT, planner.MODULES, record) and logical not in allowed:
            raise InstallError(f"existing file is not owned by this bridge: {logical}")
        if target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
            raise InstallError(f"managed path is not a regular single-link file: {logical}")
    before = {logical: (rooted(root, logical).read_bytes(), stat.S_IMODE(rooted(root, logical).stat().st_mode))
              if rooted(root, logical).is_file() else None for logical in (*outputs, record)}
    owners = {logical: (rooted(root, logical).stat().st_uid, rooted(root, logical).stat().st_gid)
              if rooted(root, logical).is_file() else None for logical in (*outputs, record)}
    backup = rooted(root, f"/var/lib/allscan-reimagined/bridge-setup/backups/{time.time_ns()}-{identity}")
    backup.mkdir(parents=True, mode=0o700)
    atomic(backup / "manifest.json", (json.dumps({
        k: {"existed": v is not None, "sha256": hashlib.sha256(v[0]).hexdigest() if v else None}
        for k, v in before.items()}, indent=2, sort_keys=True) + "\n").encode(), 0o600)
    prior_image = ""
    service_was_enabled = False
    service_was_active = False
    asterisk_changed = False
    service_touched = False
    image_built = False
    changed = 0
    written = set()
    try:
        if manage_services:
            service_was_enabled = subprocess.run(
                ["systemctl", "is-enabled", "--quiet", SERVICE]).returncode == 0
            service_was_active = subprocess.run(
                ["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0
            check = subprocess.run(["/usr/bin/docker", "image", "inspect", "allscan-reimagined/zello:managed",
                                    "--format", "{{.Id}}"], capture_output=True, text=True)
            prior_image = check.stdout.strip() if check.returncode == 0 else ""
            build_image(plan["runtime"])
            image_built = True
        for logical, (data, mode) in outputs.items():
            if before[logical] == (data, mode):
                continue
            atomic(rooted(root, logical), data, mode)
            written.add(logical)
            changed += 1
            asterisk_changed |= logical in (planner.RPT, planner.MODULES)
            if fail_after is not None and changed >= fail_after:
                raise InstallError("injected apply failure")
        if manage_services:
            service_touched = True
            subprocess.run(["systemctl", "daemon-reload"], check=True)
            if asterisk_changed:
                subprocess.run(["systemctl", "restart", "asterisk.service"], check=True,
                               capture_output=True, text=True)
            started_at = int(time.time())
            subprocess.run(["systemctl", "enable", "--now", SERVICE], check=True,
                           capture_output=True, text=True)
            if service_was_active:
                subprocess.run(["systemctl", "restart", SERVICE], check=True,
                               capture_output=True, text=True)
            verify_runtime(plan, started_at)
        owned = sorted(path for path in outputs if path not in (planner.CONFIG, planner.RPT, planner.MODULES))
        record_data = {
            "schema": 1, "bridgeType": "zello", "bridgeId": identity,
            "bridgeNode": plan["bridgeNode"], "ports": plan["ports"], "service": SERVICE,
            "provisioningVerified": manage_services, "liveAudioVerified": False,
            "committedAt": old_record.get("committedAt", int(time.time())) if old_record else int(time.time()),
            "ownedFiles": owned,
            **({"runtime": plan["runtime"]} if manage_services else {}),
        }
        written.add(record)
        atomic(existing, (json.dumps(record_data, indent=2, sort_keys=True) + "\n").encode(), 0o600)
        return {"ok": True, "digest": plan["digest"], "bridgeId": identity,
                "bridgeNode": plan["bridgeNode"], "service": SERVICE,
                "changedFiles": changed, "backup": str(backup),
                "provisioningVerified": manage_services, "liveAudioVerified": False}
    except Exception:
        rollback_error = None
        if service_touched:
            subprocess.run(["systemctl", "disable", "--now", SERVICE],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for logical, original in reversed(list(before.items())):
                if logical not in written:
                    continue
                target = rooted(root, logical)
                if original is None:
                    target.unlink(missing_ok=True)
                else:
                    atomic(target, original[0], original[1])
                    if owners[logical] is not None:
                        os.chown(target, *owners[logical])
            for logical, original in before.items():
                target = rooted(root, logical)
                if original is None and target.exists():
                    raise InstallError(f"rollback verification failed: {logical}")
                if original is not None and (not target.is_file() or
                    target.read_bytes() != original[0] or
                    stat.S_IMODE(target.stat().st_mode) != original[1]):
                    raise InstallError(f"rollback verification failed: {logical}")
        except Exception as exc:
            rollback_error = exc
        if service_touched:
            subprocess.run(["systemctl", "daemon-reload"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if asterisk_changed:
                subprocess.run(["systemctl", "restart", "asterisk.service"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if image_built or service_touched:
            try:
                if image_built:
                    restore_image(prior_image)
                if service_touched and service_was_enabled:
                    subprocess.run(["systemctl", "enable", SERVICE], check=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if service_touched and service_was_active:
                    subprocess.run(["systemctl", "start", SERVICE], check=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as exc:
                rollback_error = rollback_error or exc
        if rollback_error:
            raise rollback_error
        raise
