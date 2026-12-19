#!/usr/bin/env python3
"""ASRPlus shared header and grouped menu: every page has the same menu,
marks where you are, and the include is not a page of its own.

Run: python3 asrplus/tests/test_web_menu.py
"""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
STUB = Path(__file__).resolve().parent / "test_web_stub_asr.php"
PHP = shutil.which("php")
NETWORK = {"schema": 1, "networkId": "test-net", "name": "Test Network", "hubs": [
    {"id": "hub-a", "node": "2001", "label": "Hub A", "controller": True}]}
GROUPS = ["reports", "rules", "alerts", "updates", "theme"]
# page -> (group that starts open, chip labels in order)
PAGES = {
    "/reports/": ("reports", ["Today so far", "Daily reports", "Graphs", "Station history", "Download"]),
    "/capacity/": ("rules", ["Capacity limit", "Idle disconnect", "Whitelist &amp; exemptions", "Bans"]),
    "/bans/": ("rules", ["Capacity limit", "Idle disconnect", "Whitelist &amp; exemptions", "Bans"]),
    "/alerts/": ("alerts", ["Alerts", "Where to send", "Report email", "Recent messages"]),
    "/updates/": ("updates", ["Rolling updates", "Recent activity"]),
}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(PHP, "php is not installed")
class WebMenuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asrplus-menu-test-"))
        (cls.tmp / "network.json").write_text(json.dumps(NETWORK))
        cls.port = free_port()
        env = os.environ | {"ASRPLUS_ASR_COMMON": str(STUB), "ASRPLUS_NETWORK_PATH": str(cls.tmp / "network.json"),
                            "ASRPLUS_CACHE_DIR": str(cls.tmp)}
        cls.server = subprocess.Popen([PHP, "-S", f"127.0.0.1:{cls.port}", "-t", str(WEB)], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def request(self, path, user="admin"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}"} | ({"Cookie": f"stub_user={user}"} if user else {})
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        data = response.read().decode()
        connection.close()
        return response.status, data

    def open_groups(self, page):
        return re.findall(r'aria-expanded="true" aria-controls="menu-group-(\w+)"', page)

    def test_include_is_not_a_page(self):
        self.assertEqual(self.request("/asrplus-shell.php")[0], 404)

    def test_dashboard_has_the_grouped_menu(self):
        _, page = self.request("/index.php")
        self.assertEqual(re.findall(r'aria-controls="menu-group-(\w+)"', page), GROUPS)
        self.assertEqual(self.open_groups(page), [])
        self.assertIn('href="./" aria-current="page">Dashboard</a>', page)
        self.assertIn('id="preferences-menu"', page)
        self.assertIn('href="/asr/">Open ASR</a>', page)
        self.assertNotIn('id="theme"', page)
        self.assertNotIn("Support", page)

    def test_every_page_has_the_same_menu_and_its_chips(self):
        for path, (group, chips) in PAGES.items():
            with self.subTest(path=path):
                code, page = self.request(path)
                self.assertEqual(code, 200)
                self.assertEqual(page.count('id="menu-panel"'), 1)
                self.assertEqual(re.findall(r'aria-controls="menu-group-(\w+)"', page), GROUPS)
                self.assertEqual(self.open_groups(page), [group])
                self.assertIn('<body class="asrp-page"', page)
                self.assertIn('<a class="page-logo" href="../">', page)
                self.assertIn('href="../#preferences">Preferences</a>', page)
                self.assertIn('src="../shell.js', page)
                self.assertNotIn("Back to dashboard", page)
                nav = re.search(r'<nav id="nav" class="chips".*?</nav>', page, re.S).group(0)
                self.assertEqual(re.findall(r'class="chip"[^>]*>([^<]*)</a>', nav), chips)

    def test_signed_out_pages_keep_the_menu_but_no_data(self):
        for path in PAGES:
            with self.subTest(path=path):
                code, page = self.request(path, None)
                self.assertEqual(code, 403)
                self.assertIn('id="menu-panel"', page)
                self.assertIn("Sign in needed", page)
                self.assertNotIn("Test Network", page)


if __name__ == "__main__":
    unittest.main()
