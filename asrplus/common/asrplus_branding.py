#!/usr/bin/env python3
"""Network logo and name for the ASRPlus page headers: optional, off by default.

The Logo & name page picks a picture (PNG, JPEG or WebP, up to 10 MB), the
browser shrinks it to header size and sends a PNG. This module never trusts
that PNG: it reads only a plain 8-bit, non-interlaced image within the size
limits, decodes every pixel row and writes a brand-new PNG with no metadata.
Nothing here parses JPEG, WebP or SVG.

Files, readable by the web server (root:www-data, 0640) and nobody else:
  /var/lib/asrplus/branding/branding.json   on/off, the name, which logo
  /var/lib/asrplus/branding/logo.png        the re-encoded logo
It never changes a node.
"""

from __future__ import annotations

import base64
import binascii
import grp
import hashlib
import json
import os
import re
import struct
import zlib
from pathlib import Path
from typing import Any

import asrplus_capacity as capacity

FOLDER = "var/lib/asrplus/branding"
SETTINGS = FOLDER + "/branding.json"
LOGO = FOLDER + "/logo.png"
MAX_WIDTH = 1536
MAX_HEIGHT = 512
MAX_PNG_BYTES = 4 * 1024 * 1024
NAME_MAX = 48
SIGNATURE = b"\x89PNG\r\n\x1a\n"
# colour type -> bytes per pixel at bit depth 8 (grey, RGB, grey+alpha, RGBA)
CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


class BrandingError(ValueError):
    """A request the page should explain to the person, in plain words."""


def _default() -> dict:
    return {"schema": 1, "on": False, "name": "", "logo": None}


def _clean_logo(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    sha, width, height = value.get("sha256"), value.get("width"), value.get("height")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
            or type(width) is not int or type(height) is not int
            or not 1 <= width <= MAX_WIDTH or not 1 <= height <= MAX_HEIGHT):
        return None
    return {"sha256": sha, "width": width, "height": height}


def load(env: capacity.Env) -> dict:
    try:
        raw = json.loads(env.path(SETTINGS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _default()
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        return _default()
    name = raw.get("name")
    logo = _clean_logo(raw.get("logo"))
    if logo and capacity._sha256(env.path(LOGO)) != logo["sha256"]:
        logo = None
    return {
        "schema": 1,
        "on": raw.get("on") is True,
        "name": name if isinstance(name, str) and _valid_name(name) else "",
        "logo": logo,
        "changedBy": str(raw.get("changedBy", ""))[:80],
        "changedAt": raw.get("changedAt") if type(raw.get("changedAt")) is int else None,
    }


def _valid_name(name: str) -> bool:
    return len(name) <= NAME_MAX and not re.search(r"[\x00-\x1f\x7f]", name)


def _web_group() -> int:
    try:
        return grp.getgrnam("www-data").gr_gid
    except KeyError:
        return -1


def _share(path: Path, folder: bool = False) -> None:
    """root:www-data, so the web pages can read it and nobody else can."""
    if os.geteuid() != 0:
        return
    gid = _web_group()
    if gid >= 0:
        os.chown(path, 0, gid)
    mode = 0o750 if folder else 0o640
    os.chmod(path, mode & 0o750)  # owner and one group only


def _folder(env: capacity.Env) -> Path:
    folder = env.path(FOLDER)
    folder.mkdir(parents=True, exist_ok=True)
    _share(folder, folder=True)
    return folder


def _write(env: capacity.Env, settings: dict, actor: str) -> dict:
    _folder(env)
    settings = settings | {"changedBy": re.sub(r"[\x00-\x1f\x7f]", "", actor)[:80],
                           "changedAt": int(env.clock())}
    path = env.path(SETTINGS)
    capacity._atomic_json(path, settings, 0o640)
    _share(path)
    return load(env)


def save(env: capacity.Env, change: Any, actor: str = "") -> dict:
    if not isinstance(change, dict) or set(change) - {"on", "name"}:
        raise BrandingError("Invalid logo and name settings.")
    current = load(env)
    if "on" in change:
        if not isinstance(change["on"], bool):
            raise BrandingError("Invalid logo and name settings.")
        current["on"] = change["on"]
    if "name" in change:
        name = change["name"]
        if not isinstance(name, str):
            raise BrandingError("Invalid network name.")
        name = re.sub(r"\s+", " ", name).strip()
        if not _valid_name(name):
            raise BrandingError(f"Keep the network name to {NAME_MAX} characters or fewer.")
        current["name"] = name
    return _write(env, current, actor)


# ------------------------------------------------------------------ PNG


def _chunks(data: bytes):
    position = len(SIGNATURE)
    while position + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        end = position + 12 + length
        if length > len(data) or end > len(data):
            raise BrandingError("The picture is damaged. Pick it again.")
        body = data[position + 8:end - 4]
        if zlib.crc32(kind + body) != struct.unpack(">I", data[end - 4:end])[0]:
            raise BrandingError("The picture is damaged. Pick it again.")
        yield kind, body
        position = end
        if kind == b"IEND":
            return
    raise BrandingError("The picture is damaged. Pick it again.")


def _unfilter(raw: bytes, width: int, height: int, bpp: int) -> bytearray:
    stride = width * bpp
    out = bytearray(stride * height)
    previous = bytearray(stride)
    position = 0
    for row in range(height):
        kind = raw[position]
        line = bytearray(raw[position + 1:position + 1 + stride])
        position += 1 + stride
        if kind == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif kind == 2:
            line = bytearray((a + b) & 0xFF for a, b in zip(line, previous))
        elif kind == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + previous[i]) >> 1)) & 0xFF
        elif kind == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = previous[i]
                c = previous[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        elif kind != 0:
            raise BrandingError("The picture is damaged. Pick it again.")
        out[row * stride:(row + 1) * stride] = line
        previous = line
    return out


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def reencode_png(data: bytes) -> tuple[bytes, int, int]:
    """A new PNG from a plain 8-bit PNG: every pixel decoded and written again,
    no other chunk kept. Raises BrandingError for anything else."""
    if not isinstance(data, bytes) or not data.startswith(SIGNATURE):
        raise BrandingError("Use a PNG, JPEG or WebP picture.")
    if len(data) > MAX_PNG_BYTES:
        raise BrandingError("The picture is still too large after shrinking. Try a simpler picture.")
    chunks = _chunks(data)
    kind, header = next(chunks)
    if kind != b"IHDR" or len(header) != 13:
        raise BrandingError("The picture is damaged. Pick it again.")
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", header)
    if not (1 <= width <= MAX_WIDTH and 1 <= height <= MAX_HEIGHT):
        raise BrandingError(f"The logo must be at most {MAX_WIDTH} by {MAX_HEIGHT} pixels after shrinking.")
    if depth != 8 or colour not in CHANNELS or compression or filtering or interlace:
        raise BrandingError("That PNG uses a format the logo does not support. Try a JPEG or WebP copy.")
    bpp = CHANNELS[colour]
    expected = (width * bpp + 1) * height
    inflater = zlib.decompressobj()
    raw = bytearray()
    ended = False
    for kind, body in chunks:
        if kind == b"IDAT":
            if ended:
                raise BrandingError("The picture is damaged. Pick it again.")
            try:
                raw += inflater.decompress(body, expected + 1 - len(raw))
            except zlib.error:
                raise BrandingError("The picture is damaged. Pick it again.") from None
            if len(raw) > expected or inflater.unconsumed_tail:
                raise BrandingError("The picture is damaged. Pick it again.")
        elif raw:
            ended = True
        if kind == b"IEND":
            break
    try:
        raw += inflater.flush()
    except zlib.error:
        raise BrandingError("The picture is damaged. Pick it again.") from None
    if len(raw) != expected or not inflater.eof:
        raise BrandingError("The picture is damaged. Pick it again.")
    pixels = _unfilter(bytes(raw), width, height, bpp)
    stride = width * bpp
    rows = b"".join(b"\x00" + bytes(pixels[r * stride:(r + 1) * stride]) for r in range(height))
    out = (SIGNATURE + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
           + _chunk(b"IDAT", zlib.compress(rows, 9)) + _chunk(b"IEND", b""))
    return out, width, height


def set_logo(env: capacity.Env, image: Any, actor: str = "") -> dict:
    if not isinstance(image, str) or len(image) > (MAX_PNG_BYTES * 4) // 3 + 8:
        raise BrandingError("The picture is still too large after shrinking. Try a simpler picture.")
    try:
        data = base64.b64decode(image, validate=True)
    except (binascii.Error, ValueError):
        raise BrandingError("The picture did not arrive whole. Pick it again.") from None
    png, width, height = reencode_png(data)
    _folder(env)
    path = env.path(LOGO)
    capacity._atomic_bytes(path, png, 0o640)
    _share(path)
    current = load(env) | {"logo": {"sha256": hashlib.sha256(png).hexdigest(), "width": width, "height": height}}
    return _write(env, current, actor)


def reset_logo(env: capacity.Env, actor: str = "") -> dict:
    current = load(env) | {"logo": None}
    env.path(LOGO).unlink(missing_ok=True)
    return _write(env, current, actor)


def overview(env: capacity.Env) -> dict:
    current = load(env)
    return {"ok": True, "on": current["on"], "name": current["name"], "logo": current["logo"],
            "changedBy": current.get("changedBy", ""), "changedAt": current.get("changedAt"),
            "limits": {"width": MAX_WIDTH, "height": MAX_HEIGHT, "nameMax": NAME_MAX}}
