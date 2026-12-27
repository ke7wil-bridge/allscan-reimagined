import json
import tempfile
import unittest
from pathlib import Path

import vm_harness as harness


HERE = Path(__file__).parent


class VMHarnessTest(unittest.TestCase):
    def manifest(self, enabled=False):
        raw = json.loads((HERE / "vm-harness.example.json").read_text())
        raw["enabled"] = enabled
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "manifest.json"
        path.write_text(json.dumps(raw))
        return harness.load_manifest(path), raw

    def evidence(self, manifest, now=2_000_000_000):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        members = sorted(node.name for node in manifest.nodes if node.role == "member")
        for node in manifest.nodes:
            row = {
                "schema": 1,
                "hostname": node.name,
                "role": node.role,
                "node_number": node.node_number,
                "collected_at": now - 10,
                "visible_members": members if node.role == "controller" else [],
                "synthetic_call": {"caller": node.synthetic_caller, "inbound": True},
                "archive": {
                    "path": "/var/log/asterisk/archive",
                    "configured": True,
                    "exists": True,
                    "writable": True,
                    "latest_event_at": now - 15,
                    "events": [
                        {"event": "RXKEY", "remote": node.synthetic_caller},
                        {"event": "RXUNKEY", "remote": node.synthetic_caller},
                    ],
                },
            }
            (root / f"{node.name}.json").write_text(json.dumps(row))
        return root

    def test_default_is_off_and_plan_has_no_lifecycle_actions(self):
        manifest, _ = self.manifest()
        self.assertFalse(manifest.enabled)
        plan = harness.qualification_plan(manifest)
        self.assertEqual(plan["vm_lifecycle_actions"], [])
        self.assertEqual(plan["network_mutations"], [])
        with self.assertRaisesRegex(harness.HarnessError, "disabled"):
            harness.validate_evidence(manifest, Path("missing"))

    def test_exact_five_node_evidence_passes(self):
        manifest, _ = self.manifest(enabled=True)
        result = harness.validate_evidence(manifest, self.evidence(manifest), now=2_000_000_000)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(len(result["nodes"]), 5)

    def test_rejects_unassigned_or_production_identity(self):
        _, raw = self.manifest()
        raw["nodes"][0]["name"] = "example-hub"
        raw["nodes"][0]["node_number"] = "600001"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bad.json"
            path.write_text(json.dumps(raw))
            with self.assertRaises(harness.HarnessError):
                harness.load_manifest(path)

    def test_archive_and_caller_evidence_fail_closed(self):
        manifest, _ = self.manifest(enabled=True)
        root = self.evidence(manifest)
        path = root / f"{manifest.nodes[0].name}.json"
        row = json.loads(path.read_text())
        row["archive"]["events"] = [{"event": "RXKEY", "remote": "19101"}]
        path.write_text(json.dumps(row))
        with self.assertRaisesRegex(harness.HarnessError, "RXKEY/RXUNKEY"):
            harness.validate_evidence(manifest, root, now=2_000_000_000)

    def test_controller_must_see_exact_members(self):
        manifest, _ = self.manifest(enabled=True)
        root = self.evidence(manifest)
        path = root / f"{manifest.controller.name}.json"
        row = json.loads(path.read_text())
        row["visible_members"].pop()
        path.write_text(json.dumps(row))
        with self.assertRaisesRegex(harness.HarnessError, "4-member"):
            harness.validate_evidence(manifest, root, now=2_000_000_000)

    def test_malformed_controller_inventory_fails_cleanly(self):
        manifest, _ = self.manifest(enabled=True)
        root = self.evidence(manifest)
        path = root / f"{manifest.controller.name}.json"
        row = json.loads(path.read_text())
        row["visible_members"] = None
        path.write_text(json.dumps(row))
        with self.assertRaisesRegex(harness.HarnessError, "malformed"):
            harness.validate_evidence(manifest, root, now=2_000_000_000)


if __name__ == "__main__":
    unittest.main()
