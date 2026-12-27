#!/usr/bin/env python3
"""ASRPlus network logo and name in the page headers (off by default).

Serves asrplus/web behind the stub ASR sign-in with a fake branding folder and
a fake asrplus-branding helper: headers fall back to the ASR logo and network
name while off or damaged, use the network's own while on, the logo address
is for administrators only, and the page's API checks requests first.
Run: python3 asrplus/tests/test_web_branding.py
"""
from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_test_server import PHP, WebServerMixin  # noqa: E402

LOGO = bytes.fromhex(  # a 1x1 PNG
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63f8ffff3f0005fe02fea7d6a4b2000000"
    "0049454e44ae426082")
SHA = hashlib.sha256(LOGO).hexdigest()
ASR_LOGO = "/asr/asr-logo-bright-r-tight.png"


@unittest.skipUnless(PHP, "php is not installed")
class WebBrandingTest(WebServerMixin, unittest.TestCase):
    @classmethod
    def extra_env(cls):
        cls.folder = cls.tmp / "branding"
        cls.folder.mkdir()
        cls.log = cls.tmp / "branding-request.json"
        helper = cls.tmp / "asrplus-branding"
        helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(cls.log)!r}, 'w').write(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
            "print(json.dumps({'ok': True, 'on': False, 'name': '', 'logo': None}))\n")
        helper.chmod(0o755)
        return {"ASRPLUS_BRANDING_DIR": str(cls.folder), "ASRPLUS_BRANDING_HELPER": str(helper),
                "ASRPLUS_CONTROL_NO_SUDO": "1"}

    def setUp(self):
        for name in ("branding.json", "logo.png"):
            (self.folder / name).unlink(missing_ok=True)
        self.log.unlink(missing_ok=True)

    def brand(self, on=True, name="Example Radio Net", logo=True):
        (self.folder / "logo.png").write_bytes(LOGO)
        (self.folder / "branding.json").write_text(json.dumps({
            "schema": 1, "on": on, "name": name,
            "logo": {"sha256": SHA, "width": 1, "height": 1} if logo else None}))

    def fetch(self, path, user="admin", method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        base = {"Host": f"127.0.0.1:{self.port}"} | ({"Cookie": f"stub_user={user}"} if user else {})
        connection.request(method, path, body=body, headers=base | (headers or {}))
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def post(self, payload, user="admin", origin=None, requested=True):
        headers = {"Content-Type": "application/json", "Origin": origin or f"http://127.0.0.1:{self.port}"}
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, _, data = self.fetch("/branding/api.php", user, "POST", json.dumps(payload), headers)
        return code, json.loads(data)

    def test_off_by_default(self):
        for path in ("/index.php", "/alerts/index.php", "/reports/index.php", "/branding/index.php"):
            _, page = self.request(path)
            self.assertIn(ASR_LOGO, page, path)
            self.assertNotIn("logo.php", page.split("<main", 1)[0], path)
            self.assertIn("Test Network", page, path)
        self.assertEqual(self.fetch("/logo.php")[0], 404)

    def test_switched_off_keeps_the_asr_look(self):
        self.brand(on=False)
        _, page = self.request("/index.php")
        self.assertNotIn("Example Radio Net", page)
        self.assertNotIn("custom-logo", page)
        # The Logo & name page still previews the saved logo while off.
        code, headers, _ = self.fetch(f"/logo.php?v={SHA[:16]}")
        self.assertEqual((code, headers.get("Content-Type")), (200, "image/png"))

    def test_on_uses_the_network_logo_and_name_everywhere(self):
        self.brand()
        src = f"logo.php?v={SHA[:16]}"
        _, page = self.request("/index.php")
        self.assertIn(f'<img class="custom-logo" src="{src}" width="1" height="1" alt="Example Radio Net logo">', page)
        self.assertIn("<title>Example Radio Net · ASRPlus</title>", page)
        self.assertRegex(page, r'<footer>.*custom-logo.*Example Radio Net</span></footer>')
        self.assertNotIn(ASR_LOGO, page)
        for path in ("/alerts/index.php", "/reports/index.php", "/branding/index.php"):
            _, page = self.request(path)
            self.assertIn(f'class="page-logo" href="../"><img class="custom-logo" src="../{src}"', page, path)
            self.assertIn('<div class="page-crumb">Example Radio Net', page, path)
            self.assertIn("<title>Example Radio Net ", page, path)

    def test_name_only_or_logo_only(self):
        self.brand(name="")
        _, page = self.request("/alerts/index.php")
        self.assertIn('<div class="page-crumb">Test Network', page)
        self.assertIn("custom-logo", page)
        self.brand(logo=False)
        _, page = self.request("/alerts/index.php")
        self.assertIn('<div class="page-crumb">Example Radio Net', page)
        self.assertIn(ASR_LOGO, page)

    def test_damaged_files_fall_back(self):
        self.brand()
        (self.folder / "logo.png").unlink()
        _, page = self.request("/alerts/index.php")
        self.assertIn(ASR_LOGO, page)
        self.assertEqual(self.fetch("/logo.php")[0], 404)
        self.brand()
        (self.folder / "logo.png").write_bytes(LOGO + b"tampered")
        self.assertEqual(self.fetch("/logo.php")[0], 404)
        for text in ("{", "[]", json.dumps({"schema": 1, "on": True, "name": "<b>\n</b>"}), "x" * 5000):
            (self.folder / "branding.json").write_text(text)
            code, page = self.request("/alerts/index.php")
            self.assertEqual(code, 200, text[:20])
            self.assertIn('<div class="page-crumb">Test Network', page, text[:20])
        (self.folder / "branding.json").write_text(json.dumps({"schema": 1, "on": True, "name": "<b>x</b>"}))
        _, page = self.request("/alerts/index.php")
        self.assertIn('<div class="page-crumb">&lt;b&gt;x&lt;/b&gt;', page)

    def test_logo_is_for_administrators_only(self):
        self.brand()
        code, headers, data = self.fetch("/logo.php")
        self.assertEqual((code, data), (200, LOGO))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("sandbox", headers.get("Content-Security-Policy", ""))
        for user in (None, "readonly", "modify"):
            self.assertEqual(self.fetch("/logo.php", user)[0], 404, user)
            code, page = self.request("/alerts/index.php", user)
            self.assertNotIn("Example Radio Net", page, user)
            self.assertNotIn("logo.php", page, user)

    def test_page_and_api_need_an_administrator(self):
        for user in (None, "readonly", "modify"):
            code, page = self.request("/branding/index.php", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("branding.js", page)
            self.assertEqual(self.post({"action": "save", "settings": {"on": True}}, user)[0], 403, user)
        self.assertFalse(self.log.exists())
        code, page = self.request("/branding/index.php")
        self.assertEqual(code, 200)
        self.assertIn("branding.js", page)
        self.assertIn('accept="image/png,image/jpeg,image/webp"', page)

    def test_api_checks_requests_before_the_helper_runs(self):
        bad = [
            ({"action": "save"}, {"origin": "http://evil.example"}),
            ({"action": "save"}, {"requested": False}),
            ({"action": "shell"}, {}),
            ({"action": "save", "path": "/etc/passwd"}, {}),
        ]
        for payload, options in bad:
            code, answer = self.post(payload, **options)
            self.assertIn(code, (400, 403), payload)
            self.assertFalse(answer["ok"])
        code, _, _ = self.fetch("/branding/api.php", "admin", "POST", "x" * (6 * 1024 * 1024),
                                {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}",
                                 "X-ASRPlus-Requested-With": "control"})
        self.assertEqual(code, 400)
        self.assertFalse(self.log.exists())
        code, answer = self.post({"action": "logo", "image": "iVBORw0KGgo="})
        self.assertEqual((code, answer["ok"]), (200, True))
        argv, stdin = json.loads(self.log.read_text())
        self.assertEqual(argv, ["--web"])
        self.assertEqual(json.loads(stdin), {"action": "logo", "image": "iVBORw0KGgo=", "actor": "testeradmin"})

    def test_menu_has_logo_and_name_under_appearance(self):
        _, page = self.request("/index.php")
        look = re.search(r'id="menu-group-look"[^>]*hidden>(.*?)</div>\s*</div>', page, re.S).group(1)
        self.assertIn('href="branding/" data-menu-page="branding/">Logo &amp; name</a>', look)
        self.assertIn('data-theme-choice="matrix"', look)
        self.assertIn("Preferences", look)
        _, page = self.request("/branding/index.php")
        self.assertIn('aria-expanded="true" aria-controls="menu-group-look"', page)
        self.assertIn('href="../branding/" data-menu-page="branding/" aria-current="page">Logo &amp; name</a>', page)


if __name__ == "__main__":
    unittest.main()
