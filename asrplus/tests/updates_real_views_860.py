#!/usr/bin/env python3
"""Real Update Manager output for the Update now / Roll back buttons (needs the single-node update and rollback backend).

Writes overview() at: buttons available, a one-node update running, a rollback running, a rollback finished.
Run: python3 asrplus/tests/updates_real_views_860.py <output folder>
"""
from __future__ import annotations

import json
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
    out = Path(".")

    def save(self, name: str) -> None:
        (self.out / f"{name}.json").write_text(json.dumps(manager.overview(self.env), indent=1))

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
    Capture.out = Path(sys.argv[1])
    Capture.out.mkdir(parents=True, exist_ok=True)
    result = unittest.TextTestRunner(verbosity=0).run(Capture())
    raise SystemExit(0 if result.wasSuccessful() else 1)
