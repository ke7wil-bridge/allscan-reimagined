#!/usr/bin/env python3
"""ASRPlus shared header and grouped menu: every page has the same menu,
marks where you are, and the include is not a page of its own.

Run: python3 asrplus/tests/test_web_menu.py
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_test_server import PHP, WebServerMixin  # noqa: E402

GROUPS = ["reports", "rules", "alerts", "updates", "theme"]
# page -> (group that starts open, chip labels in order)
PAGES = {
    "/reports/": ("reports", ["Today so far", "Daily reports", "Graphs", "Station history", "Activity log", "Download"]),
    "/capacity/": ("rules", ["Capacity limit", "Idle disconnect", "Whitelist &amp; exemptions", "Bans", "DTMF buttons", "Shared Favorites"]),
    "/bans/": ("rules", ["Capacity limit", "Idle disconnect", "Whitelist &amp; exemptions", "Bans", "DTMF buttons", "Shared Favorites"]),
    "/dtmf/": ("rules", ["Capacity limit", "Idle disconnect", "Whitelist &amp; exemptions", "Bans", "DTMF buttons", "Shared Favorites"]),
    "/favorites/": ("rules", ["Capacity limit", "Idle disconnect", "Whitelist &amp; exemptions", "Bans", "DTMF buttons", "Shared Favorites"]),
    "/alerts/": ("alerts", ["Alerts", "Where to send", "Report email", "Recent messages"]),
    "/updates/": ("updates", ["Rolling updates", "Recent activity"]),
}


@unittest.skipUnless(PHP, "php is not installed")
class WebMenuTest(WebServerMixin, unittest.TestCase):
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
