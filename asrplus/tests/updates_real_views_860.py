#!/usr/bin/env python3
"""Real Update Manager output for the Update now / Roll back buttons (needs the single-node update and rollback backend).

Collects overview() at: buttons available, a one-node update running, a rollback running, a rollback finished.
Prints one JSON object {name: overview} on stdout; the browser test runs this script itself.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import test_rollback as base  # noqa: E402
except ImportError as error:  # a tree without the backend
    raise SystemExit(f"this tree has no single-node update/rollback backend yet: {error}")

manager = base.manager


class Capture(base.ManagerRollbackTests):
    views: dict = {}

    def save(self, name: str) -> None:
        self.views[name] = manager.overview(self.env)

    def runTest(self):  # noqa: N802
        self.ready_to_go_back()
        manager.check(self.env)
        self.save("buttons-available")
        manager.rollback(self.env, "hub-b", "1.2.0", "tester")
        manager.tick(self.env)
        self.answer_back("hub-b", "queued")
        manager.tick(self.env)
        self.save("rollback-running")


if __name__ == "__main__":
    with open(os.devnull, "w") as quiet:
        result = unittest.TextTestRunner(stream=quiet, verbosity=0).run(Capture())
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(Capture.views))
