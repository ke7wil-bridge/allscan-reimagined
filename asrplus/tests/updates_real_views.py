#!/usr/bin/env python3
"""Produce the Update Manager's own overview() output at several points of a rollout.

The browser test updates_progress_real_browser.cjs shows these on the Update all nodes page, so the
page is checked against what the real backend produces, not only against hand-written fixtures.
Prints one JSON object {name: overview} on stdout; the browser test runs this script itself.
Run: python3 asrplus/tests/updates_real_views.py
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_update_manager as base  # noqa: E402

manager = base.manager


class Capture(base.ManagerTests):
    views: dict = {}

    def save(self, name: str) -> None:
        self.views[name] = manager.overview(self.env)

    def runTest(self):  # noqa: N802
        self.ready()
        self.save("idle")
        manager.start(self.env)
        self.save("started")
        manager.tick(self.env)
        self.answer("hub-b", "queued")
        manager.tick(self.env)
        self.observe("installing")
        self.save("installing")
        self.clock.value += manager.STATUS_FRESH - 5
        self.save("slow")
        self.observe("health")
        self.clock.value += manager.GRACE_DEFAULT
        self.report("hub-b", "1.3.0")
        manager.tick(self.env)
        self.save("one-done")


if __name__ == "__main__":
    with open(os.devnull, "w") as quiet:
        result = unittest.TextTestRunner(stream=quiet, verbosity=0).run(Capture())
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(Capture.views))
