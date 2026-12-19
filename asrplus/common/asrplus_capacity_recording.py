#!/usr/bin/env python3
"""Capacity limit: the optional recording a refused caller hears (master side).

Off unless the network administrator turns it on. Three ways to make it:
type the words and pick a voice that is installed on the master, or upload
a recording. Either way the master renders ONE file (raw u-law, 8 kHz, mono,
at most MAX_SECONDS long) and every node plays that same file; each node
checks the file's hash before it uses it. A site's own private recording is never
touched: it is a separate file kept outside the package.

Converting audio runs as an unprivileged account with CPU and size limits,
because an uploaded file is untrusted.
"""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import re
import resource
import shutil
import struct
import subprocess
import tempfile
from typing import Any

import asrplus_capacity as capacity

SETTINGS = "etc/asrplus/capacity-recording.json"
AUDIO = "etc/asrplus/capacity-recording.ulaw"
MODES = ("off", "text", "upload")
MAX_SECONDS = 15
MAX_BYTES = MAX_SECONDS * 8000
MIN_BYTES = 800  # 0.1 s; the module ignores anything smaller
MAX_TEXT = 400
MAX_UPLOAD = 3_000_000
VOICE = re.compile(r"(piper|flite|espeak):[A-Za-z0-9_.+-]{1,60}")
PIPER_FOLDERS = ("usr/lib/piper-tts/voices", "var/lib/piper-tts")
TOOL_TIMEOUT = 40


def _tool(env: capacity.Env, name: str) -> str | None:
    found = shutil.which(name)
    if env.root != Path("/"):
        found = str(env.path("usr/bin") / name) if env.path("usr/bin").joinpath(name).exists() else None
    return found


def voices(env: capacity.Env) -> list[dict]:
    """The speech voices installed on this node: [{id, label, engine}]."""
    found: list[dict] = []
    for folder in PIPER_FOLDERS:
        base = env.path(folder)
        if base.is_dir() and _tool(env, "piper"):
            for model in sorted(base.glob("*.onnx")):
                if re.fullmatch(r"[A-Za-z0-9_.+-]{1,60}", model.stem):
                    found.append({"id": f"piper:{model.stem}", "label": f"{model.stem} (natural)", "engine": "piper"})
    if _tool(env, "flite"):
        result = env.run("flite", "-lv")
        for name in (result.stdout or "").replace("Voices available:", "").split():
            if re.fullmatch(r"[a-z0-9_]{2,30}", name):
                found.append({"id": f"flite:{name}", "label": f"{name} (flite)", "engine": "flite"})
    if _tool(env, "espeak-ng"):
        for name, label in (("en-us", "American English"), ("en-gb", "British English")):
            found.append({"id": f"espeak:{name}", "label": f"{label} (espeak-ng, robotic)", "engine": "espeak"})
    seen, unique = set(), []
    for item in found:
        if item["id"] not in seen:
            seen.add(item["id"])
            unique.append(item)
    return unique


def _limits() -> None:
    resource.setrlimit(resource.RLIMIT_CPU, (30, 30))
    resource.setrlimit(resource.RLIMIT_FSIZE, (20_000_000, 20_000_000))
    os.umask(0o077)


def _sandbox_user() -> dict:
    if os.geteuid() != 0:
        return {}
    import pwd
    try:
        account = pwd.getpwnam("nobody")
    except KeyError:
        return {}
    return {"user": account.pw_uid, "group": account.pw_gid}


def _hand_to_converter(path: Path, mode: int) -> None:
    """Give the unprivileged converter (and nobody else) this file or folder."""
    os.chmod(path, mode & 0o700)
    if os.geteuid() == 0:
        account = _sandbox_user()
        if account:
            os.chown(path, account["user"], account["group"])


def _for_asterisk(path: Path, mode: int) -> None:
    """Group-only access for Asterisk's own group; no access for anyone else."""
    os.chmod(path, mode & 0o750)
    if os.geteuid() == 0:
        import grp
        try:
            os.chown(path, -1, grp.getgrnam("asterisk").gr_gid)
        except KeyError:
            pass


def _run(env: capacity.Env, command: list[str], work: Path, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    """Run one converter in its own folder as an unprivileged account."""
    if env.runner is not capacity.Env._run and env.root != Path("/"):
        return env.runner(command)  # tests supply their own fake
    return subprocess.run(command, input=stdin, capture_output=True, timeout=TOOL_TIMEOUT, check=False,
                          cwd=work, env={"PATH": "/usr/bin:/bin", "HOME": str(work), "LC_ALL": "C.UTF-8"},
                          preexec_fn=_limits, **_sandbox_user())


def _to_ulaw(env: capacity.Env, source: Path, work: Path) -> bytes:
    """Any audio file to raw u-law 8 kHz mono, at most MAX_SECONDS, with a short tail."""
    target = work / "out.ulaw"
    commands = []
    if _tool(env, "sox"):
        commands.append(["sox", "--no-show-progress", str(source), "-r", "8000", "-c", "1", "-t", "ul",
                         str(target), "norm", "-3", "pad", "0", "0.3"])
    if _tool(env, "ffmpeg"):
        commands.append(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(source), "-vn", "-map_metadata", "-1",
                         "-ar", "8000", "-ac", "1", "-af", "apad=pad_dur=0.3", "-f", "mulaw", str(target)])
    if not commands:
        raise capacity.CapacityError("This node cannot convert audio (install sox or ffmpeg).")
    data = b""
    for command in commands:
        target.unlink(missing_ok=True)
        result = _run(env, command, work)
        data = target.read_bytes() if result.returncode == 0 and target.exists() else b""
        if data:
            break
    if not data:
        raise capacity.CapacityError("That audio could not be read. Try a WAV or MP3 file.")
    if len(data) > MAX_BYTES + 3000:
        raise capacity.CapacityError(f"The recording is longer than {MAX_SECONDS} seconds. Make it shorter.")
    if len(data) < MIN_BYTES:
        raise capacity.CapacityError("The recording is too short.")
    return data


def synthesize(env: capacity.Env, text: str, voice: str, work: Path) -> Path:
    text = " ".join(str(text).split())
    if not text or len(text) > MAX_TEXT:
        raise capacity.CapacityError(f"Type the message to play (up to {MAX_TEXT} characters).")
    if not VOICE.fullmatch(str(voice)) or voice not in {item["id"] for item in voices(env)}:
        raise capacity.CapacityError("That voice is not installed on this node.")
    engine, name = voice.split(":", 1)
    wav = work / "speech.wav"
    if engine == "piper":
        model = next((env.path(folder) / f"{name}.onnx" for folder in PIPER_FOLDERS
                      if (env.path(folder) / f"{name}.onnx").is_file()), None)
        if model is None:
            raise capacity.CapacityError("That voice is not installed on this node.")
        command = ["piper", "-m", str(model), "-f", str(wav)]
        result = _run(env, command, work, (text + "\n").encode())
    elif engine == "flite":
        result = _run(env, ["flite", "-voice", name, "-t", text, "-o", str(wav)], work)
    else:
        result = _run(env, ["espeak-ng", "-v", name, "-w", str(wav), "--", text], work)
    if result.returncode != 0 or not wav.exists():
        raise capacity.CapacityError("The voice could not read that message.")
    return wav


# ------------------------------------------------------------------ storage


def load(env: capacity.Env) -> dict:
    value = capacity._read_json(env.path(SETTINGS))
    value = value if isinstance(value, dict) else {}
    mode = value.get("mode") if value.get("mode") in MODES else "off"
    audio = audio_bytes(env, str(value.get("sha256") or ""))
    if audio is None:
        mode = "off"
    return {"mode": mode, "text": str(value.get("text") or "")[:MAX_TEXT],
            "voice": str(value.get("voice") or "") if VOICE.fullmatch(str(value.get("voice") or "")) else "",
            "name": re.sub(r"[^A-Za-z0-9 ._()-]", "", str(value.get("name") or ""))[:60],
            "sha256": hashlib.sha256(audio).hexdigest() if audio else "",
            "seconds": round(len(audio) / 8000, 1) if audio else 0,
            "changedBy": str(value.get("changedBy") or "")[:80], "changedAt": int(value.get("changedAt") or 0)}


def audio_bytes(env: capacity.Env, expected: str) -> bytes | None:
    try:
        data = env.path(AUDIO).read_bytes()
    except OSError:
        return None
    if not MIN_BYTES <= len(data) <= MAX_BYTES + 3000 or hashlib.sha256(data).hexdigest() != expected:
        return None
    return data


def blob(env: capacity.Env) -> dict | None:
    """What every node is sent, or None when the recording is off."""
    current = load(env)
    if current["mode"] == "off":
        return None
    data = audio_bytes(env, current["sha256"])
    if data is None:
        return None
    return {"sha256": current["sha256"], "data": base64.b64encode(data).decode("ascii")}


def _store(env: capacity.Env, audio: bytes, meta: dict, actor: str) -> dict:
    capacity._atomic_bytes(env.path(AUDIO), audio, 0o600)
    meta = meta | {"sha256": hashlib.sha256(audio).hexdigest(), "changedBy": str(actor)[:80],
                   "changedAt": int(env.clock())}
    capacity._atomic_json(env.path(SETTINGS), meta, 0o600)
    return load(env)


def set_text(env: capacity.Env, text: Any, voice: Any, actor: str = "") -> dict:
    if type(text) is not str or type(voice) is not str:
        raise capacity.CapacityError("Type the message and pick a voice.")
    with tempfile.TemporaryDirectory(prefix="asrplus-rec-") as folder:
        work = Path(folder)
        _hand_to_converter(work, 0o700)  # the converter is unprivileged
        audio = _to_ulaw(env, synthesize(env, text, voice, work), work)
    return _store(env, audio, {"mode": "text", "text": " ".join(text.split()), "voice": voice}, actor)


def set_upload(env: capacity.Env, name: Any, data_base64: Any, actor: str = "") -> dict:
    if type(data_base64) is not str or len(data_base64) > MAX_UPLOAD * 4 // 3 + 8:
        raise capacity.CapacityError("That file is too large (3 MB at most).")
    try:
        raw = base64.b64decode(data_base64, validate=True)
    except ValueError:
        raise capacity.CapacityError("That file could not be read.") from None
    if not 100 < len(raw) <= MAX_UPLOAD:
        raise capacity.CapacityError("That file is empty or too large (3 MB at most).")
    kind = "wav" if raw[:4] == b"RIFF" else "mp3" if raw[:3] == b"ID3" or raw[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2") \
        else "ogg" if raw[:4] == b"OggS" else "flac" if raw[:4] == b"fLaC" else ""
    if not kind:
        raise capacity.CapacityError("Use a WAV, MP3, OGG or FLAC file.")
    with tempfile.TemporaryDirectory(prefix="asrplus-rec-") as folder:
        work = Path(folder)
        _hand_to_converter(work, 0o700)
        source = work / f"upload.{kind}"
        source.write_bytes(raw)
        _hand_to_converter(source, 0o600)
        audio = _to_ulaw(env, source, work)
    clean = re.sub(r"[^A-Za-z0-9 ._()-]", "", str(name or "recording"))[:60] or "recording"
    return _store(env, audio, {"mode": "upload", "name": clean}, actor)


def turn_off(env: capacity.Env, actor: str = "") -> dict:
    """Silent refusal again. The rendered file stays so it can be turned back on."""
    current = load(env)
    meta = {"mode": "off", "text": current["text"], "voice": current["voice"], "name": current["name"],
            "sha256": current["sha256"], "changedBy": str(actor)[:80], "changedAt": int(env.clock())}
    capacity._atomic_json(env.path(SETTINGS), meta, 0o600)
    return load(env) | {"mode": "off"}


def turn_on(env: capacity.Env, actor: str = "") -> dict:
    value = capacity._read_json(env.path(SETTINGS))
    value = value if isinstance(value, dict) else {}
    if audio_bytes(env, str(value.get("sha256") or "")) is None:
        raise capacity.CapacityError("Make a recording first (type a message or upload one).")
    mode = "text" if value.get("text") and value.get("voice") else "upload"
    capacity._atomic_json(env.path(SETTINGS), value | {"mode": mode, "changedBy": str(actor)[:80],
                                                       "changedAt": int(env.clock())}, 0o600)
    return load(env)


def preview_wav(env: capacity.Env) -> bytes | None:
    """The rendered recording as a WAV, so the page can play exactly what callers hear."""
    current = load(env)
    data = audio_bytes(env, current["sha256"])
    if data is None:
        return None
    pcm = struct.pack(f"<{len(data)}h", *(_ULAW[byte] for byte in data))
    header = (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
              + b"data" + struct.pack("<I", len(pcm)))
    return header + pcm


def _decode(byte: int) -> int:
    byte = ~byte & 0xFF
    sample = (((byte & 0x0F) << 3) + 0x84) << ((byte & 0x70) >> 4)
    return (0x84 - sample) if byte & 0x80 else (sample - 0x84)


_ULAW = [_decode(value) for value in range(256)]


# ------------------------------------------------------------------ node side


def install_on_node(env: capacity.Env, wanted: dict | None) -> str:
    """Put the recording where app_rpt looks, or remove it. Returns what happened.

    The node verifies the hash itself; a bad file is never written. Only the
    capacity folder is touched, and only the one file inside it.
    """
    folder = env.path(capacity.RECORDING_DIR)
    target = env.path(capacity.RECORDING_FILE)
    if wanted is None:
        if target.exists() or target.is_symlink():
            target.unlink(missing_ok=True)
            return "removed"
        return ""
    try:
        data = base64.b64decode(str(wanted.get("data", "")), validate=True)
    except ValueError:
        return "bad"
    if hashlib.sha256(data).hexdigest() != wanted.get("sha256") or not MIN_BYTES <= len(data) <= MAX_BYTES + 3000:
        return "bad"
    if capacity._sha256(target) == wanted["sha256"] and not target.is_symlink():
        return ""
    folder.mkdir(parents=True, exist_ok=True)
    _for_asterisk(folder, 0o750)
    capacity._atomic_bytes(target, data, 0o640)
    _for_asterisk(target, 0o640)
    return "installed"


__all__ = ["blob", "install_on_node", "load", "preview_wav", "set_text", "set_upload", "turn_off", "turn_on", "voices"]
