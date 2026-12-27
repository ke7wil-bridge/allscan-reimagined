"""Offline tests for the ASRPlus Reports page (asrplus/web/reports).

Runs the pages under `php -S` with a stand-in for ASR's sign-in and a report
database built here with the recorder's own schema. Documentation node
numbers only (1999, 2001, 2002).
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WEB = ROOT / "web"
REPORTS = WEB / "reports"
STUB = HERE / "test_web_stub_asr.php"
RECORDER = ROOT / "controller" / "asrplus-report-recorder"
PHP = shutil.which("php")
sys.path.insert(0, str(HERE))
from test_web_dashboard import FORBIDDEN_ANY_CASE, FORBIDDEN_NODES, FORBIDDEN_WORDS, free_port, network  # noqa: E402

ZONE = "America/Denver"  # deliberately not the zone of any one network


def recorder_schema() -> str:
    loader = importlib.machinery.SourceFileLoader("asrplus_report_recorder", str(RECORDER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module.SCHEMA


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def station(hub, callsign, node_id, keyups, direction="IN", location="Test City"):
    return {"hub": hub, "callsign": callsign, "node_id": node_id, "mode": "AllStar", "direction": direction,
            "location": location, "connected_seconds": 3600.0 + keyups * 10, "keyups": keyups,
            "airtime_seconds": keyups * 12.5}


def report(day: str, zone: str = ZONE, scale: int = 1, live: bool = False, previous=None) -> dict:
    stations = [station("Hub A", "N0CALL", "1999", 12 * scale), station("Hub A", "N0TEST", "", 4 * scale, "OUT"),
                station("Hub B", "N0CALL", "1999", 3 * scale),
                station("Hub B", "N0FORM", "", 1, location="=HYPERLINK(\"x\")")]
    keyups = sum(s["keyups"] for s in stations)
    airtime = sum(s["airtime_seconds"] for s in stations)
    body = {
        "day": day, "timezone": zone, "generated_at": f"{day}T07:00:05Z",
        "summary": {"coverage_complete": scale != 2, "unique_connections": 3, "peak": 2 + scale, "keyups": keyups,
                    "airtime_seconds": airtime, "connected_seconds": sum(s["connected_seconds"] for s in stations),
                    "critical_errors": 0,
                    "transmission_breakdown": {"incoming": {"keyups": keyups - 4 * scale, "airtime_seconds": airtime - 50 * scale},
                                               "outgoing": {"keyups": 4 * scale, "airtime_seconds": 50.0 * scale},
                                               "unclassified": {"keyups": 0, "airtime_seconds": 0},
                                               "total": {"keyups": keyups, "airtime_seconds": airtime}}},
        "coverage_notes": [] if scale != 2 else ["Recorder was not running for about 40 minutes of this period."],
        "digital": [],
        "hubs": [{"name": "Hub A", "node": "2001", "available": True, "coverage_complete": True, "health": "Available",
                  "peak": 2, "keyups": 16 * scale, "airtime_seconds": 200.0 * scale, "connected_seconds": 7200.0, "failures": []},
                 {"name": "Hub B", "node": "2002", "available": True, "coverage_complete": scale != 2,
                  "health": "Available" if scale != 2 else "Available 97% of the time",
                  "peak": 1, "keyups": 3 * scale + 1, "airtime_seconds": 50.0 * scale, "connected_seconds": 3600.0,
                  "failures": []}],
        "stations": stations,
        "health_events": [] if scale != 2 else ["Hub B (node 2002) was offline from 03:10 to 03:50."],
    }
    if live:
        start = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo(zone))
        body.update(window_start=iso(start), window_end=iso(datetime.now(timezone.utc)), boundary_basis="local midnight",
                    previous_report_day=previous, previous_report_generated_at=f"{previous}T07:00:05Z" if previous else None)
    return body


def build_fixture(root: Path, days: list[str], hourly_days: list[str], zone: str = ZONE) -> None:
    """Report database like the recorder writes it, for the given local days."""
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(root / "analytics.sqlite3"))
    db.executescript(recorder_schema())
    with db:
        for index, day in enumerate(days):
            body = report(day, zone, scale=1 + index % 3)
            s = body["summary"]
            db.execute("INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                day, body["generated_at"], zone, int(s["coverage_complete"]), s["unique_connections"], s["peak"],
                s["keyups"], s["airtime_seconds"], 0, json.dumps(body), body["generated_at"]))
            for hub in body["hubs"]:
                db.execute("INSERT INTO hubs VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    day, hub["name"], hub["node"], 1, int(hub["coverage_complete"]), hub["health"], hub["peak"],
                    hub["keyups"], hub["airtime_seconds"], "[]"))
            for st in body["stations"]:
                db.execute("INSERT INTO stations VALUES (?,?,?,?,?,?,?,?,?,?)", (
                    day, st["hub"], st["callsign"], st["node_id"], st["mode"], st["direction"], st["location"],
                    st["connected_seconds"], st["keyups"], st["airtime_seconds"]))
            for note in body["coverage_notes"]:
                db.execute("INSERT INTO coverage VALUES (?,?)", (day, note))
        local = ZoneInfo(zone)
        for day in hourly_days:
            midnight = datetime.fromisoformat(day).replace(tzinfo=local)
            for hour in range(24):
                start = (midnight + timedelta(hours=hour)).astimezone(timezone.utc)
                busy = 8 <= hour <= 21
                keyups = (hour % 7 + 1) * 3 if busy else hour % 2
                key = iso(start)
                db.execute("INSERT INTO hourly_network VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                    key, (midnight + timedelta(hours=hour)).strftime("%Y-%m-%dT%H:00"), zone, int(hour != 3),
                    3 if busy else 1, 2 if busy else 1, keyups, keyups * 11.0, 3600.0 * (3 if busy else 1), key, "{}"))
                for name, node, share in (("Hub A", "2001", 2), ("Hub B", "2002", 1)):
                    db.execute("INSERT INTO hourly_hubs VALUES (?,?,?,?,?,?,?,?,?,?)", (
                        key, name, node, 1, 1, share, share, keyups * share // 3, keyups * share * 11.0 / 3, 3600.0 * share))
                db.execute("INSERT INTO hourly_stations VALUES (?,?,?,?,?,?,?,?)", (
                    key, "Hub A", "N0CALL", "1999", "AllStar", 3600.0, keyups, keyups * 11.0))
    db.close()


def write_live(root: Path, day: str, previous) -> None:
    (root / "live-report.json").write_text(json.dumps(report(day, live=True, previous=previous)))


@unittest.skipUnless(PHP, "php is not installed")
class WebReportsTest(unittest.TestCase):
    DAYS = ["2026-12-10", "2026-12-11", "2026-12-12"]

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asrplus-reports-test-"))
        cls.data = cls.tmp / "reports"
        cls.network_path = cls.tmp / "asrplus-network.json"
        cls.port = free_port()
        env = os.environ | {
            "ASRPLUS_ASR_COMMON": str(STUB),
            "ASRPLUS_NETWORK_PATH": str(cls.network_path),
            "ASRPLUS_STATUS_PATH": str(cls.tmp / "status.json"),
            "ASRPLUS_CACHE_DIR": str(cls.tmp),
            "ASRPLUS_REPORTS_DIR": str(cls.data),
            "ASRPLUS_ACTIVITY_LOG": str(cls.tmp / "activity" / "activity.jsonl"),
        }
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

    def setUp(self):
        shutil.rmtree(self.data, ignore_errors=True)
        self.network_path.write_text(json.dumps(network()))
        build_fixture(self.data, self.DAYS, ["2026-12-12"])

    def request(self, path, user="admin"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}"}
        if user:
            headers["Cookie"] = f"stub_user={user}"
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        data = response.read().decode()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def api(self, query, user="admin", status=200):
        code, headers, data = self.request("/reports/api.php?" + query, user)
        self.assertEqual(code, status, data)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        return json.loads(data)

    # -- static checks -------------------------------------------------------
    def test_php_syntax(self):
        for path in sorted(REPORTS.glob("*.php")):
            result = subprocess.run([PHP, "-l", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{path.name}: {result.stdout}{result.stderr}")

    def test_javascript_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        result = subprocess.run([node, "--check", str(REPORTS / "reports.js")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_private_network_details(self):
        extra = ["central time", "america/chicago", "capacity", "maintenance", "beacon", "pdfunite", "/var/lib/netoh"]
        for path in sorted(p for p in WEB.rglob("*") if p.is_file()):
            text = path.read_text(encoding="utf-8")
            lower = text.lower()
            for word in FORBIDDEN_ANY_CASE + (extra if path.parent == REPORTS else []):
                self.assertFalse(word in lower, f"{word!r} in {path.relative_to(WEB)}")
            self.assertIsNone(FORBIDDEN_WORDS.search(text), f"hub abbreviation in {path.relative_to(WEB)}")
            self.assertIsNone(FORBIDDEN_NODES.search(text), f"private node number in {path.relative_to(WEB)}")

    def test_package_clean_check(self):
        script = ROOT / "package" / "check-clean.sh"
        if not script.exists():
            self.skipTest("check-clean.sh is not in this checkout")
        result = subprocess.run(["sh", str(script), str(WEB)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_dashboard_menu_links_to_reports(self):
        page = self.request("/index.php")[2]
        self.assertIn('href="reports/#latest" data-menu-page="reports/">Today so far</a>', page)
        self.assertIn('aria-controls="menu-group-reports"', page)

    # -- sign-in -------------------------------------------------------------
    def test_signed_out_and_non_admin_are_refused(self):
        for user in (None, "readonly", "modify"):
            code, headers, page = self.request("/reports/", user)
            self.assertEqual(code, 403, user)
            self.assertIn("Sign in needed", page)
            self.assertNotIn("reports.js", page)
            self.assertNotIn("Test Network", page)
            self.assertNotIn("Location", headers)
            for path in ("/reports/api.php?action=dates", "/reports/api.php?action=live",
                         "/reports/api.php?action=report&date=2026-12-12",
                         "/reports/export.php?kind=summary&dates=2026-12-12"):
                code, _, data = self.request(path, user)
                self.assertEqual(code, 403, (user, path))
                self.assertNotIn("N0CALL", data)
        self.assertTrue(json.loads(self.request("/reports/api.php", None)[2])["signIn"])

    # -- activity log --------------------------------------------------------
    def write_activity(self, rotated=(), current=()):
        folder = self.tmp / "activity"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        for name, entries in (("activity.jsonl.1", rotated), ("activity.jsonl", current)):
            if entries:
                (folder / name).write_text("".join(json.dumps(e) + "\n" for e in entries) + "not json\n")

    @staticmethod
    def press(utc, account, summary, hub="Hub A", outcome="done"):
        return {"utc": utc, "account": account, "page": "dashboard", "action": "connect", "summary": summary,
                "outcome": outcome, "hub": hub, "node": "2001", "target": "1999", "detail": "", "extra": "x"}

    def test_activity_log_newest_first_in_node_dates(self):
        # Node zone is America/Denver (UTC-7): 2026-12-12 runs 07:00Z to 07:00Z next day.
        self.write_activity(rotated=[self.press("2026-12-12T06:59:59Z", "early", "Before the day")],
                            current=[self.press("2026-12-12T07:00:00Z", "op1", "Connect 1999 to Hub A"),
                                     self.press("2026-12-13T06:00:00Z", "op2", "Disconnect 1999 from Hub B",
                                                hub="Hub B", outcome="queued"),
                                     self.press("2026-12-13T07:00:00Z", "late", "After the day")])
        data = self.api("action=activity&from=2026-12-12&to=2026-12-12")
        self.assertEqual(data["state"], "ok")
        self.assertEqual([row["account"] for row in data["rows"]], ["op2", "op1"])
        self.assertNotIn("extra", data["rows"][0])
        self.assertEqual(data["rows"][0]["outcome"], "queued")
        both = self.api("action=activity&from=2026-12-11&to=2026-12-13")
        self.assertEqual([row["account"] for row in both["rows"]], ["late", "op2", "op1", "early"])
        found = self.api("action=activity&from=2026-12-11&to=2026-12-13&q=hub%20b")
        self.assertEqual([row["account"] for row in found["rows"]], ["op2"])

    def test_activity_log_empty_and_bad_requests(self):
        shutil.rmtree(self.tmp / "activity", ignore_errors=True)
        data = self.api("action=activity&from=2026-12-12&to=2026-12-12")
        self.assertEqual((data["state"], data["rows"]), ("none", []))
        self.assertIn("No buttons", data["message"])
        self.api("action=activity&from=2026-12-13&to=2026-12-12", status=400)
        self.api("action=activity&from=2026-12-12&to=2026-12-12&q=" + "x" * 41, status=400)

    def test_activity_log_needs_the_same_sign_in_as_reports(self):
        self.write_activity(current=[self.press("2026-12-12T12:00:00Z", "op1", "Connect 1999 to Hub A")])
        for user in (None, "readonly", "modify"):
            code, _, data = self.request("/reports/api.php?action=activity&from=2026-12-12&to=2026-12-12", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("op1", data)

    def test_activity_tab_sits_after_station_history(self):
        page = self.request("/reports/")[2]
        self.assertIn('id="view-activity"', page)
        station = page.index('href="../reports/#station">Station history</a>')
        self.assertLess(station, page.index('href="../reports/#activity">Who pressed what (activity log)</a>'))

    def test_helper_include_is_not_a_page(self):
        self.assertEqual(self.request("/reports/reports-common.php")[0], 404)

    # -- page ----------------------------------------------------------------
    def test_page_uses_network_name_and_links_back(self):
        code, headers, page = self.request("/reports/")
        self.assertEqual(code, 200)
        self.assertIn("<title>Test Network Reports</title>", page)
        self.assertIn('<a class="page-logo" href="../">', page)
        self.assertIn('alt="ASRPlus dashboard"', page)
        self.assertIn('href="../reports/#daily">Daily reports</a>', page)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store, private")

    def test_page_works_before_network_setup(self):
        self.network_path.unlink()
        code, _, page = self.request("/reports/")
        self.assertEqual(code, 200)
        self.assertIn("ASRPlus Reports", page)

    # -- data ----------------------------------------------------------------
    def test_dates_newest_first_with_timezone(self):
        payload = self.api("action=dates")
        self.assertEqual([d["day"] for d in payload["dates"]], list(reversed(self.DAYS)))
        self.assertEqual(payload["timezone"], ZONE)
        self.assertRegex(payload["today"], r"^\d{4}-\d{2}-\d{2}$")

    def test_report_for_a_day(self):
        body = self.api("action=report&date=2026-12-11")["report"]
        self.assertEqual(body["day"], "2026-12-11")
        self.assertEqual([h["node"] for h in body["hubs"]], ["2001", "2002"])
        self.assertEqual(self.api("action=report&date=2026-12-01", status=404)["ok"], False)
        self.api("action=report&date=2026-13-01", status=400)
        self.api("action=report&date=x'%20OR%201=1", status=400)

    def test_live_report(self):
        self.assertFalse(self.api("action=live")["ready"])
        write_live(self.data, "2026-12-13", "2026-12-12")
        payload = self.api("action=live")
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["report"]["day"], "2026-12-13")
        self.assertEqual(payload["previous_report_day"], "2026-12-12")
        # A snapshot of a day that already has its daily report is not shown.
        write_live(self.data, "2026-12-12", "2026-12-11")
        self.assertFalse(self.api("action=live")["ready"])
        (self.data / "live-report.json").write_text("{not json")
        self.assertFalse(self.api("action=live")["ready"])

    def test_new_install_without_database(self):
        (self.data / "analytics.sqlite3").unlink()
        payload = self.api("action=dates")
        self.assertEqual(payload["dates"], [])
        self.assertIn("first full hour", payload["message"])
        self.assertFalse(self.api("action=live")["ready"])
        write_live(self.data, "2026-12-13", None)
        live = self.api("action=live")
        self.assertTrue(live["ready"])
        self.assertIsNone(live["report"]["previous_report_day"])
        self.assertIsNone(live["previous_report_day"])
        self.assertFalse(self.api("action=analytics&from=2026-12-01&to=2026-12-13")["ready"])
        self.assertFalse(self.api("action=hourly&from=2026-12-01&to=2026-12-13")["ready"])
        self.assertEqual(self.api("action=station&q=N0CALL&from=2026-12-01&to=2026-12-13")["rows"], [])
        self.api("action=report&date=2026-12-12", status=404)
        self.assertEqual(self.request("/reports/export.php?kind=summary&dates=2026-12-12")[0], 404)
        self.assertEqual(self.request("/reports/")[0], 200)

    def test_new_install_with_live_and_no_daily_report(self):
        shutil.rmtree(self.data)
        build_fixture(self.data, [], [])
        self.assertEqual(self.api("action=dates")["dates"], [])
        write_live(self.data, "2026-12-13", None)
        self.assertTrue(self.api("action=live")["ready"])

    def test_analytics(self):
        payload = self.api("action=analytics&from=2026-12-11&to=2026-12-12")
        self.assertTrue(payload["ready"])
        self.assertEqual([d["day"] for d in payload["daily"]], ["2026-12-11", "2026-12-12"])
        self.assertEqual(payload["digital"], [])
        self.assertEqual({h["name"] for h in payload["hubs"]}, {"Hub A", "Hub B"})
        n0call = next(s for s in payload["stations"] if s["callsign"] == "N0CALL")
        self.assertEqual(n0call["days"], 2)
        self.api("action=analytics&from=2026-12-12&to=2026-12-11", status=400)

    def test_hourly_uses_the_recorded_time_zone(self):
        payload = self.api("action=hourly&from=2026-12-12&to=2026-12-12")
        self.assertEqual(payload["timezone"], ZONE)
        hours = payload["hours"]
        self.assertEqual(len(hours), 24)
        # Local midnight in Denver is 07:00 UTC (would be 06:00 for Chicago).
        self.assertEqual(hours[0]["hour_start"], "2026-12-12T07:00:00Z")
        self.assertEqual(hours[0]["hour_local"], "2026-12-12T00:00")
        self.assertEqual(hours[-1]["hour_start"], "2026-12-13T06:00:00Z")
        self.assertEqual(len(payload["hubs"]), 48)
        self.assertEqual(payload["stations"][0]["callsign"], "N0CALL")
        self.assertEqual(self.api("action=hourly&from=2026-12-11&to=2026-12-11")["hours"], [])

    def test_station_search(self):
        rows = self.api("action=station&q=n0call&from=2026-12-10&to=2026-12-12")["rows"]
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["day"], "2026-12-12")
        self.assertEqual(len(self.api("action=station&q=1999&from=2026-12-12&to=2026-12-12")["rows"]), 2)
        self.assertEqual(self.api("action=station&q=%25&from=2026-12-10&to=2026-12-12", status=400)["ok"], False)
        self.api("action=station&q=N0CALL'--&from=2026-12-10&to=2026-12-12", status=400)

    def test_export_csv(self):
        code, headers, data = self.request("/reports/export.php?kind=summary&dates=2026-12-12,2026-12-10")
        self.assertEqual(code, 200, data)
        self.assertTrue(headers["Content-Type"].startswith("text/csv"))
        self.assertIn('filename="network-daily-totals-2026-12-10-to-2026-12-12.csv"', headers["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(data)))
        self.assertEqual(rows[0][:3], ["day", "timezone", "coverage_complete"])
        self.assertEqual([r[0] for r in rows[1:]], ["2026-12-10", "2026-12-12"])
        code, _, data = self.request("/reports/export.php?kind=stations&dates=2026-12-11")
        rows = list(csv.reader(io.StringIO(data)))
        self.assertEqual(len(rows), 5)
        locations = [r[6] for r in rows[1:]]
        self.assertIn("'=HYPERLINK(\"x\")", locations)  # no spreadsheet formulas
        for bad in ("kind=pdf&dates=2026-12-11", "kind=summary&dates=", "kind=summary&dates=2026-12-99"):
            self.assertEqual(self.request("/reports/export.php?" + bad)[0], 400, bad)
        self.assertEqual(self.request("/reports/export.php?kind=summary&dates=2026-11-01")[0], 404)

    def test_database_is_opened_read_only(self):
        db = self.data / "analytics.sqlite3"
        before = db.stat().st_mtime_ns
        self.api("action=dates")
        self.api("action=analytics&from=2026-12-10&to=2026-12-12")
        self.assertEqual(db.stat().st_mtime_ns, before)
        self.assertFalse((self.data / "analytics.sqlite3-journal").exists())

    def test_unknown_action(self):
        self.api("action=drop", status=404)


if __name__ == "__main__":
    unittest.main()
