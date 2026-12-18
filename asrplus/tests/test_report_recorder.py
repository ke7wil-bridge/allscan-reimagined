#!/usr/bin/env python3
"""ASRPlus Reports recorder: sampling, talk timing, outages, gaps and hour/day storage, offline.

Feeds hand-made dashboard snapshots with a fixed clock. Documentation node numbers only.
Run: python3 asrplus/tests/test_report_recorder.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load():
    path = ROOT / "controller" / "asrplus-report-recorder"
    loader = importlib.machinery.SourceFileLoader("asrplus_report_recorder_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def snapshot(now, connections_a=(), talkers=(), b_up=True):
    return {"ok": True, "generatedEpoch": now, "hubs": [
        {"id": "n2000", "node": "2000", "name": "Shack Hub", "available": True, "stale": False,
         "connections": list(connections_a)},
        {"id": "n2001", "node": "2001", "name": "Garage", "available": b_up, "stale": not b_up,
         "connections": [{"node": "2000", "direction": "IN", "mode": "T"}] if b_up else []},
    ], "talkers": list(talkers)}


class RecorderTests(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.module = load()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.status = self.root / "status.json"
        self.recorder = self.module.Recorder(self.root / "reports", self.status, zone="UTC")
        self.t0 = 1797552000.0  # 2026-12-18 00:00:00 UTC

    def tearDown(self):
        self.recorder.db.close()
        self.temp.cleanup()

    def feed(self, start, seconds, make, step=2):
        now = start
        while now < start + seconds:
            self.status.write_text(json.dumps(make(now)))
            self.recorder.tick(now)
            now += step
        return now

    def test_connections_talks_and_live_report(self):
        remote = {"node": "1999", "direction": "OUT", "mode": "T", "label": "Test club"}
        echo = {"node": "N0CALL", "direction": "IN", "mode": "IAX"}
        talk = {"current": True, "callsign": "N0CALL", "node": "N0CALL", "hubId": "n2000",
                "source": "AllStar", "startedEpoch": self.t0 + 100}
        end = self.feed(self.t0, 100, lambda n: snapshot(n, [remote]))
        end = self.feed(end, 30, lambda n: snapshot(n, [remote, echo], [talk]))
        self.feed(end, 20, lambda n: snapshot(n, [remote, echo]))
        live = json.loads((self.root / "reports" / "live-report.json").read_text())
        self.assertEqual(live["day"], "2026-12-18")
        self.assertIsNone(live["previous_report_day"])
        report = self.recorder.report(self.recorder.day, self.t0 + 150, live=True)
        summary = report["summary"]
        self.assertEqual(summary["keyups"], 1)
        self.assertAlmostEqual(summary["airtime_seconds"], 30, delta=2)
        self.assertEqual(summary["transmission_breakdown"]["incoming"]["keyups"], 1)
        self.assertEqual(summary["peak"], 2)  # 1999 and N0CALL; Garage is in the network
        self.assertEqual(summary["unique_connections"], 2)  # 1999 and N0CALL; not the Garage link
        stations = {(s["hub"], s["callsign"] or s["node_id"]): s for s in report["stations"]}
        self.assertAlmostEqual(stations[("Shack Hub", "1999")]["connected_seconds"], 148, delta=2)
        self.assertEqual(stations[("Shack Hub", "N0CALL")]["keyups"], 1)
        self.assertEqual(stations[("Shack Hub", "N0CALL")]["direction"], "IN")
        self.assertEqual([h["name"] for h in report["hubs"]], ["Garage", "Shack Hub"])

    def test_outage_gap_and_rollover_store_hour_and_day(self):
        end = self.feed(self.t0 + 86400 - 400, 100, lambda n: snapshot(n))
        end = self.feed(end, 60, lambda n: snapshot(n, b_up=False))
        end = self.feed(end, 40, lambda n: snapshot(n))
        # Status goes silent for two minutes (a coverage gap), then midnight passes.
        self.feed(end + 120, 200, lambda n: snapshot(n))
        db = sqlite3.connect(str(self.root / "reports" / "analytics.sqlite3"))
        day = db.execute("SELECT day,coverage_complete,raw_json FROM reports").fetchall()
        self.assertEqual([row[0] for row in day], ["2026-12-18"])
        self.assertEqual(day[0][1], 0)
        raw = json.loads(day[0][2])
        self.assertTrue(any("Garage (node 2001) was offline" in event for event in raw["health_events"]))
        self.assertTrue(any("No network status" in note for note in raw["coverage_notes"]))
        hubs = dict(db.execute("SELECT name,health FROM hubs WHERE day='2026-12-18'").fetchall())
        self.assertIn("% of the time", hubs["Garage"])
        self.assertEqual(hubs["Shack Hub"], "Available")
        hours = [row[0] for row in db.execute("SELECT hour_start FROM hourly_network ORDER BY 1")]
        self.assertEqual(hours, ["2026-12-18T23:00:00Z"])
        live = json.loads((self.root / "reports" / "live-report.json").read_text())
        self.assertEqual((live["day"], live["previous_report_day"]), ("2026-12-19", "2026-12-18"))

    def test_state_survives_restart(self):
        end = self.feed(self.t0, 120, lambda n: snapshot(n, [{"node": "1999", "direction": "OUT"}]))
        self.recorder.save_state()
        self.recorder.db.close()
        self.recorder = self.module.Recorder(self.root / "reports", self.status, zone="UTC")
        self.feed(end, 20, lambda n: snapshot(n, [{"node": "1999", "direction": "OUT"}]))
        stations = self.recorder.report(self.recorder.day, end + 20)["stations"]
        self.assertAlmostEqual(next(s for s in stations if s["node_id"] == "1999")["connected_seconds"], 138, delta=3)

    def test_stale_or_missing_status_counts_nothing(self):
        self.recorder.tick(self.t0)  # no status file
        self.status.write_text(json.dumps(snapshot(self.t0 - 600)))
        self.recorder.tick(self.t0 + 2)
        self.status.write_text("not json")
        self.recorder.tick(self.t0 + 4)
        self.assertEqual(self.recorder.day.covered, 0)
        self.assertEqual(self.recorder.day.stations, {})


if __name__ == "__main__":
    unittest.main()
