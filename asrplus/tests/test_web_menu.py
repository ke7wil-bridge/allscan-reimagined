#!/usr/bin/env python3
"""ASRPlus shared header and grouped menu: every page has the same menu,
marks where you are, and the include is not a page of its own.

Run: python3 asrplus/tests/test_web_menu.py
"""
from __future__ import annotations

import re
import http.client
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_test_server import PHP, WebServerMixin  # noqa: E402

GROUPS = ["nodes", "reports", "rules", "shared", "alerts", "updates", "look"]
RULES = ["Station limit", "Idle disconnect", "Always allowed", "Bans"]
SHARED = ["Keypad (DTMF) buttons", "Shared Favorites", "Schedules", "Live talker updates"]
# page -> (group that starts open, group label, sibling-page chips, "On this page" chips, headline)
PAGES = {
    "/reports/": ("reports", "Reports", [], ["Today so far", "Daily reports", "Graphs", "Station history", "Who pressed what (activity log)", "Download"], "Reports"),
    "/capacity/": ("rules", "Who can connect", RULES, [], "Station limit"),
    "/idle/": ("rules", "Who can connect", RULES, [], "Idle disconnect"),
    "/exempt/": ("rules", "Who can connect", RULES, [], "Always allowed"),
    "/bans/": ("rules", "Who can connect", RULES, [], "Bans"),
    "/dtmf/": ("shared", "Shared with every node", SHARED, [], "Keypad (DTMF) buttons"),
    "/favorites/": ("shared", "Shared with every node", SHARED, [], "Shared Favorites"),
    "/schedules/": ("shared", "Shared with every node", SHARED, [], "Schedules"),
    "/fast/": ("shared", "Shared with every node", SHARED, [], "Live talker updates"),
    "/alerts/": ("alerts", "Alerts &amp; email", [], ["Alerts", "Where to send", "Report email", "Settings change check", "Recent messages"], "Alerts &amp; email"),
    "/updates/": ("updates", "Updates &amp; backups", ["Update all nodes", "Settings backups"], [], "Update all nodes"),
    "/settings-backups/": ("updates", "Updates &amp; backups", ["Update all nodes", "Settings backups"], [], "Settings backups"),
    "/branding/": ("look", "Appearance", [], [], "Logo &amp; name"),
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
        # Nodes and ASR Assist show because their pages are in this package
        self.assertIn("<span>Nodes</span>", page)
        self.assertIn('href="assist/">ASR Assist</a>', page)
        for label in ["Station limit", "Idle disconnect", "Always allowed", "Settings change check", "Live talker updates", "Logo &amp; name"]:
            self.assertIn(">" + label + "</a>", page)
        self.assertIn('id="preferences-menu"', page)
        self.assertIn('href="/asr/">Open ASR</a>', page)
        self.assertNotIn('id="theme"', page)
        self.assertNotIn("Support", page)

    def test_every_page_has_the_same_menu_and_its_chips(self):
        for path, (group, groupLabel, chips, sections, headline) in PAGES.items():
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
                # the page's own name is the headline; the crumb is "Network > Group"
                self.assertIn("<h1>" + headline + "</h1>", page)
                self.assertIn('<div class="page-crumb">Test Network <span aria-hidden="true">›</span> ' + groupLabel + "</div>", page)
                nav = re.search(r'<nav id="nav" class="chips".*?</nav>', page, re.S)
                self.assertEqual(re.findall(r'class="chip"[^>]*>([^<]*)</a>', nav.group(0)) if nav else [], chips)
                on_page = re.search(r'<nav id="nav-sections".*?</nav>', page, re.S)
                self.assertEqual(re.findall(r'class="chip"[^>]*>([^<]*)</a>', on_page.group(0)) if on_page else [], sections)
                self.assertNotIn("Georgia", page)

    def test_capacity_split_keeps_every_section_on_exactly_one_page(self):
        want = {"/capacity/": ["limit-title", "nodes-title", "rec-title"], "/idle/": ["idle-title"], "/exempt/": ["exempt-title"]}
        for path, ids in want.items():
            _, page = self.request(path)
            self.assertEqual(re.findall(r'<h2 id="([a-z-]+-title)">', page), ids, path)
            self.assertIn('/capacity/capacity.js', page)
        _, fast = self.request("/fast/")
        self.assertIn('id="fast-on"', fast)
        self.assertIn("fast/fast.js", fast)
        _, updates = self.request("/updates/")
        self.assertNotIn("fast-on", updates)
        self.assertNotIn("fast.js", updates)

    def test_each_capacity_page_sends_only_its_own_settings(self):
        script = (Path(__file__).resolve().parents[1] / "web" / "capacity" / "capacity.js").read_text()
        # every save names one action with only that section's data, so one page cannot blank another's
        self.assertIn("{ action: 'save', limit, enforce:", script)
        self.assertIn("{ action: 'idle-save', idle }", script)
        self.assertIn("{ action: 'exempt-save', exempt:", script)
        self.assertEqual(script.count("action: 'save'"), 1)
        self.assertIn("fetch('../capacity/api.php'", script)

    def test_old_addresses_are_redirected(self):
        shell = (Path(__file__).resolve().parents[1] / "web" / "shell.js").read_text()
        for page, anchor, target in [("/capacity/", "#idle-title", "../idle/"), ("/capacity/", "#exempt-title", "../exempt/"), ("/updates/", "#fast-title", "../fast/")]:
            self.assertIn(f"['{page}', '{anchor}', '{target}']", shell)
        # the anchors that stayed are still on their pages
        self.assertIn('id="log-title"', self.request("/updates/")[1])
        self.assertIn('id="drift-title"', self.request("/alerts/")[1])
        self.assertIn('id="channels-title"', self.request("/alerts/")[1])

    def test_backup_toggle_page_and_api_authorization(self):
        _, page = self.request("/settings-backups/")
        self.assertIn('id="backup-nodes"', page)
        self.assertIn("backups.js", page)
        self.assertNotIn('id="backup-nodes"', self.request("/settings-backups/", None)[1])
        self.assertEqual(self.request("/settings-backups/api.php", None)[0], 403)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/settings-backups/api.php", body='{"action":"save","node":"hub-a","enabled":true}',
                           headers={"Cookie": "stub_user=admin", "Origin": "https://example.invalid",
                                    "Content-Type": "application/json", "X-ASRPlus-Requested-With": "control"})
        response = connection.getresponse()
        self.assertEqual(response.status, 403)
        response.read()
        connection.close()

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
