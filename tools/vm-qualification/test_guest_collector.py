import json
import tempfile
import unittest
from pathlib import Path

import guest_collector as gc
import vm_harness as harness

HERE = Path(__file__).parent
NOW = 1_800_000_000.0


class GuestCollectorTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name) / "archive"
        self.state = Path(d.name) / "inv.json"

    def test_inject_collect_cleanup_restores_file_exactly(self):
        target = gc.day_file(self.root, "1801", NOW)
        target.parent.mkdir(parents=True)
        target.write_text("2026122410000000,RXKEY,55555\n")
        gc.inject(self.root, self.state, "1801", "19102", NOW)
        ev = gc.collect(self.root, "1801", "19102", "member", [], NOW + 5)
        self.assertEqual({e["event"] for e in ev["archive"]["events"]}, {"RXKEY", "RXUNKEY"})
        self.assertEqual(gc.cleanup(self.root, self.state), 2)
        self.assertEqual(target.read_text(), "2026122410000000,RXKEY,55555\n")
        self.assertFalse(self.state.exists())

    def test_configured_reflects_rpt_conf(self):
        self.assertFalse(gc.archivedir_configured(";archivedir = /x\n", self.root))
        self.assertTrue(gc.archivedir_configured(f"archivedir = {self.root}\n", self.root))

    def test_cleanup_refuses_an_inventory_that_names_a_path(self):
        victim = self.state.parent / "victim.txt"
        victim.write_text("keep\n")
        for node, day in (("../..", "20261224"), ("1801", "../../victim"), ("600001", "20261224")):
            self.state.write_text(json.dumps({"node": node, "day": day, "lines": ["keep"]}))
            with self.assertRaises(SystemExit):
                gc.cleanup(self.root, self.state)
        self.assertEqual(victim.read_text(), "keep\n")

    def test_refuses_real_node_numbers_and_double_inject(self):
        with self.assertRaises(SystemExit):
            gc.inject(self.root, self.state, "600001", "19102", NOW)
        with self.assertRaises(SystemExit):
            gc.inject(self.root, self.state, "1801", "600002", NOW)
        gc.inject(self.root, self.state, "1801", "19102", NOW)
        with self.assertRaises(SystemExit):
            gc.inject(self.root, self.state, "1801", "19102", NOW)

    def test_three_node_manifest_and_evidence_gate(self):
        m = harness.load_manifest(HERE / "vm-harness-3node.example.json")
        self.assertEqual((m.profile, len(m.nodes)), ("three-node", 3))
        raw = json.loads((HERE / "vm-harness-3node.example.json").read_text())
        raw["nodes"][1]["name"] = "thomas-asl3-test-1"
        p = self.state.parent / "bad.json"
        p.write_text(json.dumps(raw))
        with self.assertRaisesRegex(harness.HarnessError, "josh-asl3-dev"):
            harness.load_manifest(p)


if __name__ == "__main__":
    unittest.main()
