#!/usr/bin/env python3
"""Offline tests for the five-hub rollout simulator; nothing real is touched."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import five_hub_sim as s  # noqa: E402

ORDER = ["KY1", "AZ", "UK", "TX", "KY2"]


def fleet():
    f = s.make_fleet()
    s.take_snapshots(f)
    return f


def run(f, **kw):
    kw.setdefault("exempt_revision", 1)
    return s.rollout(f, **kw)


class FiveHubTests(unittest.TestCase):
    def test_hub_numbers(self):
        got = {h.name: h.node for h in fleet().values()}
        self.assertEqual(got, {"KY1": 674982, "KY2": 674980, "AZ": 641894, "UK": 674985, "TX": 674984})
        self.assertFalse(set(got.values()) & set(s.OUT_OF_SCOPE))

    def test_happy_path_installs_all_five_in_order(self):
        r = run(fleet())
        self.assertEqual(r["status"], "complete")
        self.assertEqual([e["hub"] for e in r["log"]], ORDER)
        self.assertTrue(all(h["revision"] == "8.9.7" for h in r["fleet"].values()))

    def test_controller_must_go_first(self):
        with self.assertRaises(s.Refused):
            run(fleet(), order=["AZ", "KY1", "UK", "TX", "KY2"])

    def test_all_five_required_once(self):
        with self.assertRaises(s.Refused):
            run(fleet(), order=["KY1", "AZ", "UK", "TX"])
        with self.assertRaises(s.Refused):
            run(fleet(), order=["KY1", "AZ", "UK", "TX", "TX"])

    def test_maintenance_window_blocks_before_any_install(self):
        r = run(fleet(), when_hour=15)
        self.assertEqual((r["status"], r["stopped_at"]), ("stopped", "KY1"))
        self.assertTrue(all(not h["installed"] for h in r["fleet"].values()))
        self.assertEqual(run(fleet(), when_hour=16)["status"], "complete")

    def test_missing_snapshot_blocks_that_hub_and_stops(self):
        f = fleet()
        f["UK"].snapshot = False
        r = run(f)
        self.assertEqual(r["stopped_at"], "UK")
        self.assertEqual(r["fleet"]["TX"]["revision"], "8.9.6")
        self.assertEqual(r["fleet"]["AZ"]["revision"], "8.9.7")

    def test_unreachable_member_stops_rollout_later_hubs_untouched(self):
        f = fleet()
        f["AZ"].reachable = False
        r = run(f)
        self.assertEqual(r["stopped_at"], "AZ")
        self.assertIn("hub unreachable", r["log"][-1]["reasons"])
        for n in ("UK", "TX", "KY2"):
            self.assertFalse(r["fleet"][n]["installed"])

    def test_failed_units_block(self):
        f = fleet()
        f["TX"].failed_units = 2
        r = run(f)
        self.assertEqual(r["stopped_at"], "TX")
        self.assertFalse(r["fleet"]["KY2"]["installed"])

    def test_enforcement_on_blocks(self):
        f = fleet()
        f["KY1"].idle_mode = "enforce"
        self.assertEqual(run(f)["stopped_at"], "KY1")

    def test_failed_install_rolls_back_and_stops(self):
        f = fleet()
        f["UK"].install_ok = False
        r = run(f)
        self.assertEqual((r["status"], r["stopped_at"]), ("stopped", "UK"))
        self.assertEqual(r["log"][-1]["rollback"], "ok")
        self.assertEqual(r["fleet"]["UK"]["revision"], "8.9.6")

    def test_failed_rollback_needs_human(self):
        f = fleet()
        f["UK"].install_ok = False
        f["UK"].rollback_ok = False
        r = run(f)
        self.assertEqual(r["status"], "needs-human")
        self.assertEqual(r["log"][-1]["rollback"], "failed")

    def test_exemption_revision_disagreement_is_flagged(self):
        f = fleet()
        r = s.rollout(f, exempt_revision=1)
        self.assertEqual(r["status"], "complete")
        f2 = fleet()
        f2["TX"].exempt_revision = 7  # stale list that the install does not overwrite
        r2 = s.rollout(f2)
        self.assertEqual(r2["status"], "stopped")
        self.assertIn("exemption", r2["reasons"][0])

    def test_out_of_scope_node_refused(self):
        f = fleet()
        f["AZ"].node = 674981  # Thomas's node
        with self.assertRaises(s.Refused):
            run(f)

    def test_controller_loss_members_keep_enforcing(self):
        f = fleet()
        run(f)
        self.assertEqual(set(s.controller_loss(f).values()), {"enforcing"})
        f["TX"].reachable = False
        self.assertEqual(s.controller_loss(f)["TX"], "not enforcing")

    def test_member_gate_fails_when_controller_down(self):
        f = fleet()
        bad = s.gate(f["AZ"], f, target_revision="8.9.7", when_hour=10,
                     links_before=f["AZ"].links, controller_up=False)
        self.assertEqual(bad, ["controller not reachable"])

    def test_link_change_after_install_rolls_back(self):
        f = fleet()
        orig = s.gate
        calls = {"n": 0}

        def drift(hub, fleet_, **kw):
            if hub.name == "AZ":
                calls["n"] += 1
                if calls["n"] == 2:  # the post-install check
                    hub.links = frozenset({1})
            return orig(hub, fleet_, **kw)
        s.gate = drift
        try:
            r = run(f)
        finally:
            s.gate = orig
        self.assertEqual(r["log"][-1]["result"], "health-failed")
        self.assertEqual(r["fleet"]["AZ"]["revision"], "8.9.6")
        self.assertFalse(r["fleet"]["UK"]["installed"])


if __name__ == "__main__":
    unittest.main()
