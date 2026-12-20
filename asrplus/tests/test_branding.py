#!/usr/bin/env python3
"""ASRPlus network logo and name (off by default), offline.

Covers the PNG check and re-encode (every row filter, metadata dropped, bad and
hostile files refused), settings, logo save and reset, file modes, and the
helper's web entry and master-only rule.
Run: python3 asrplus/tests/test_branding.py
"""
from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_branding as branding  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402

loader = importlib.machinery.SourceFileLoader("asrplus_branding_cli", str(ROOT / "setup" / "asrplus-branding"))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def filtered(rows: list[bytes], bpp: int, kinds: list[int]) -> bytes:
    """Reference PNG row filtering, one filter type per row."""
    out = bytearray()
    previous = bytes(len(rows[0]))
    for row, kind in zip(rows, kinds):
        line = bytearray()
        for i, x in enumerate(row):
            a = row[i - bpp] if i >= bpp else 0
            b = previous[i]
            c = previous[i - bpp] if i >= bpp else 0
            predictor = [0, a, b, (a + b) >> 1, paeth(a, b, c)][kind]
            line.append((x - predictor) & 0xFF)
        out += bytes([kind]) + line
        previous = row
    return bytes(out)


def png(width=6, height=5, colour=6, depth=8, interlace=0, kinds=None, extra=b"", idat=None, rows=None):
    bpp = branding.CHANNELS.get(colour, 4)
    rows = rows or [bytes((x * 37 + y * 91 + c * 13) & 0xFF for x in range(width) for c in range(bpp)) for y in range(height)]
    kinds = kinds or [y % 5 for y in range(height)]
    data = idat if idat is not None else zlib.compress(filtered(rows, bpp, kinds))
    header = struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlace)
    return (branding.SIGNATURE + chunk(b"IHDR", header) + extra
            + chunk(b"IDAT", data[: len(data) // 2]) + chunk(b"IDAT", data[len(data) // 2:]) + chunk(b"IEND", b"")), rows


def decode(data: bytes) -> tuple[list[bytes], list[bytes]]:
    """Chunk kinds and pixel rows of a PNG the module wrote (filter 0 only)."""
    kinds, idat, position = [], b"", 8
    while position < len(data):
        length, kind = struct.unpack(">I4s", data[position:position + 8])
        body = data[position + 8:position + 8 + length]
        kinds.append(kind)
        if kind == b"IHDR":
            width, height, _, colour = struct.unpack(">IIBB", body[:10])
        if kind == b"IDAT":
            idat += body
        position += 12 + length
    raw = zlib.decompress(idat)
    stride = width * branding.CHANNELS[colour]
    rows = []
    for y in range(height):
        assert raw[y * (stride + 1)] == 0
        rows.append(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
    return kinds, rows


class ReencodeTest(unittest.TestCase):
    def test_every_filter_and_colour_type_round_trips(self):
        for colour in (0, 2, 4, 6):
            for kinds in ([0] * 5, [1] * 5, [2] * 5, [3] * 5, [4] * 5, [4, 3, 2, 1, 0]):
                data, rows = png(colour=colour, kinds=kinds)
                out, width, height = branding.reencode_png(data)
                self.assertEqual((width, height), (6, 5))
                chunks, decoded = decode(out)
                self.assertEqual(chunks, [b"IHDR", b"IDAT", b"IEND"])
                self.assertEqual(decoded, rows, (colour, kinds))

    def test_metadata_is_dropped(self):
        extra = chunk(b"tEXt", b"Comment\x00<script>alert(1)</script>") + chunk(b"eXIf", b"MM\x00*gps")
        data, _ = png(extra=extra)
        out, _, _ = branding.reencode_png(data)
        self.assertNotIn(b"script", out)
        self.assertNotIn(b"gps", out)
        self.assertEqual(decode(out)[0], [b"IHDR", b"IDAT", b"IEND"])

    def test_refuses_what_is_not_a_plain_png(self):
        good, _ = png()
        cases = {
            "jpeg": b"\xff\xd8\xff\xe0" + b"\x00" * 64,
            "svg": b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
            "webp": b"RIFF\x00\x00\x00\x00WEBPVP8 ",
            "empty": b"",
            "bad crc": good[:40] + bytes([good[40] ^ 1]) + good[41:],
            "truncated": good[:-20],
            "no IEND": good[:-12],
            "interlaced": png(interlace=1)[0],
            "16-bit": png(depth=16)[0],
            "palette": png(colour=3)[0],
            "too wide": png(width=branding.MAX_WIDTH + 1, height=1)[0],
            "too tall": png(width=1, height=branding.MAX_HEIGHT + 1)[0],
            "zero size": branding.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 0, 1, 8, 6, 0, 0, 0)) + chunk(b"IEND", b""),
            "first chunk not IHDR": branding.SIGNATURE + chunk(b"IEND", b""),
            "bad filter": png(idat=zlib.compress(b"\x07" + b"\x00" * 24 + (b"\x00" * 25) * 4))[0],
            "short pixels": png(idat=zlib.compress(b"\x00" * 10))[0],
            "inflate bomb": png(idat=zlib.compress(b"\x00" * 50_000_000))[0],
            "not zlib": png(idat=b"not zlib at all")[0],
            "too large": branding.SIGNATURE + b"\x00" * branding.MAX_PNG_BYTES,
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(branding.BrandingError):
                branding.reencode_png(data)

    def test_largest_logo_is_accepted(self):
        width, height = branding.MAX_WIDTH, branding.MAX_HEIGHT
        rows = [bytes(width * 4)] * height
        data = branding.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) \
            + chunk(b"IDAT", zlib.compress(b"".join(b"\x04" + r for r in rows))) + chunk(b"IEND", b"")
        self.assertEqual(branding.reencode_png(data)[1:], (width, height))


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = capacity.Env(Path(self.tmp.name), clock=lambda: 1_800_000_000)
        role = self.env.path(capacity.ROLE)
        role.parent.mkdir(parents=True, exist_ok=True)
        role.write_text("controller\n")

    def tearDown(self):
        self.tmp.cleanup()

    def web(self, request):
        return cli.web(self.env, json.dumps(request))

    def test_off_by_default_with_no_files(self):
        result = self.web({})
        self.assertEqual((result["ok"], result["on"], result["name"], result["logo"]), (True, False, "", None))
        self.assertFalse(self.env.path(branding.FOLDER).exists())

    def test_save_name_and_switch(self):
        result = self.web({"action": "save", "settings": {"on": True, "name": "  Example   Radio  Net "}, "actor": "tester"})
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["on"], result["name"], result["changedBy"]), (True, "Example Radio Net", "tester"))
        stored = json.loads(self.env.path(branding.SETTINGS).read_text())
        self.assertEqual(stored["changedAt"], 1_800_000_000)
        self.assertEqual(self.env.path(branding.SETTINGS).stat().st_mode & 0o777, 0o640)
        self.assertFalse(self.web({"action": "save", "settings": {"on": False}})["on"])
        self.assertEqual(branding.load(self.env)["name"], "Example Radio Net")

    def test_bad_settings_are_refused(self):
        for settings in ({"name": "x" * 49}, {"name": "bad\x07name"}, {"on": "yes"}, {"name": 5}, {"logo": "x"}, [], "on"):
            result = self.web({"action": "save", "settings": settings})
            self.assertFalse(result["ok"], settings)
        self.assertFalse(self.env.path(branding.SETTINGS).exists())
        for request in ({"action": "nope"}, {"action": "save", "extra": 1}, ["save"]):
            self.assertFalse(self.web(request)["ok"], request)
        self.assertFalse(cli.web(self.env, "not json")["ok"])

    def test_logo_save_and_reset(self):
        data, rows = png(extra=chunk(b"tEXt", b"secret\x00x"))
        result = self.web({"action": "logo", "image": base64.b64encode(data).decode()})
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["logo"]["width"], result["logo"]["height"]), (6, 5))
        saved = self.env.path(branding.LOGO).read_bytes()
        self.assertNotIn(b"secret", saved)
        self.assertEqual(decode(saved)[1], rows)
        self.assertEqual(self.env.path(branding.LOGO).stat().st_mode & 0o777, 0o640)
        self.assertFalse(result["on"], "a logo alone does not turn the feature on")
        # A logo file changed behind the helper's back is not used.
        self.env.path(branding.LOGO).write_bytes(saved + b"x")
        self.assertIsNone(branding.load(self.env)["logo"])
        result = self.web({"action": "resetlogo"})
        self.assertTrue(result["ok"])
        self.assertIsNone(result["logo"])
        self.assertFalse(self.env.path(branding.LOGO).exists())

    def test_bad_logo_requests_change_nothing(self):
        for image in ("%%%not base64", base64.b64encode(b"<svg/>").decode(), 7, None,
                      "A" * ((branding.MAX_PNG_BYTES * 4) // 3 + 100)):
            result = self.web({"action": "logo", "image": image})
            self.assertFalse(result["ok"], str(image)[:20])
        self.assertFalse(self.env.path(branding.LOGO).exists())

    def test_members_refuse(self):
        self.env.path(capacity.ROLE).write_text("member\n")
        self.assertFalse(self.web({})["ok"])
        self.assertFalse(self.web({"action": "save", "settings": {"on": True}})["ok"])
        self.assertFalse(self.env.path(branding.SETTINGS).exists())

    def test_page_changes_go_to_the_activity_log(self):
        import io
        from unittest import mock
        calls = []
        fake = mock.Mock(env_path=lambda env: "log", log_web=lambda *args: calls.append(args))
        for request in ({"action": "save", "settings": {"on": True}, "actor": "a"}, {}):
            with mock.patch.object(cli, "activity", fake), mock.patch.object(cli.capacity, "Env", lambda: self.env), \
                    mock.patch("sys.stdin", io.StringIO(json.dumps(request))), mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(cli.main(["--web"]), 0)
        self.assertEqual([c[0] for c in calls], ["branding", "branding"])
        self.assertEqual(cli.ACTIVITY["save"](json.loads(calls[0][1])), "Save logo and name settings (on)")
        self.assertEqual(set(cli.ACTIVITY), {"save", "logo", "resetlogo"}, "overview is never logged")

    def test_damaged_settings_fall_back_to_off(self):
        path = self.env.path(branding.SETTINGS)
        path.parent.mkdir(parents=True)
        for text in ("{", "[]", json.dumps({"schema": 2, "on": True}),
                     json.dumps({"schema": 1, "on": "true", "name": "x\ny", "logo": {"sha256": "0" * 64, "width": 1, "height": 1}})):
            path.write_text(text)
            loaded = branding.load(self.env)
            self.assertEqual((loaded["on"], loaded["name"], loaded["logo"]), (False, "", None), text)


if __name__ == "__main__":
    unittest.main()
