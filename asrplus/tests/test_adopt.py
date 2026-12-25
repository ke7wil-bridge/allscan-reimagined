#!/usr/bin/env python3
"""Adopt an existing ASRPlus in place: scan, apply, verify, rollback, side-by-side install.

Offline: the node is a temporary root seeded with a legacy layout (ASRPLUS_ROOT,
ASRPLUS_NO_SYSTEM=1). Documentation node numbers and made-up names only.
Run: python3 asrplus/tests/test_adopt.py
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "setup" / "asrplus"
RUN = subprocess.run
LEGACY_UNIT = "[Service]\nExecStart=/opt/legacy/status\n"


def tree_hashes(base: Path) -> dict[str, str]:
    out = {}
    for item in sorted(base.rglob("*")):
        rel = str(item.relative_to(base))
        if rel.startswith("var/lib/asrplus-adopt"):
            continue
        if item.is_symlink():
            out[rel] = "link:" + os.readlink(item)
        elif item.is_file():
            out[rel] = hashlib.sha256(item.read_bytes()).hexdigest() + oct(item.stat().st_mode & 0o777)
        else:
            out[rel] = "dir"
    return out


class AdoptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.node = Path(self.temp.name) / "node"
        self.profile = Path(self.temp.name) / "profile.json"
        self.seed(extras=True)

    def tearDown(self):
        self.temp.cleanup()

    def put(self, name: str, text: str, mode: int = 0o644) -> Path:
        target = self.node / name.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        target.chmod(mode)
        return target

    def seed(self, extras: bool) -> None:
        # The package's files, as install.sh --side-by-side leaves them.
        lib = self.node / "usr/local/lib/asrplus"
        (lib / "systemd").mkdir(parents=True)
        (lib / "VERSION").write_text("0.3.1\n")
        for unit in (ROOT / "package/systemd").iterdir():
            shutil.copy(unit, lib / "systemd" / unit.name)
        for tool in ("asrplus-agent", "asrplus-control", "asrplus-remote-endpoint",
                     "asrplus-status", "asrplus-report-recorder"):
            (lib / tool).write_text("#!/bin/sh\n")
        (self.node / "var/www/html/asr").mkdir(parents=True)
        (self.node / "var/lib").mkdir(parents=True)  # always there on a real node; holds the backups
        # A legacy ASRPlus: its own collector unit and tool, node list and keys.
        self.put("/etc/systemd/system/asrplus-status.service", LEGACY_UNIT)
        self.put("/etc/systemd/system/multi-user.target.wants/asrplus-status.service", "")
        self.put("/usr/local/sbin/asrplus-status", "#!/bin/sh\necho legacy\n", 0o755)
        legacy_route = self.node / "var/www/html/legacy-page"
        legacy_route.mkdir(parents=True)
        (self.node / "var/www/html/asr/asrplus").symlink_to("/var/www/html/legacy-page")
        self.put("/etc/legacy/network.json", json.dumps({"hubs": [
            {"id": "alpha", "node": "1999", "name": "Alpha Hub", "capacity": 60},
            {"id": "beta", "node": "1998", "name": "Beta Hub"}]}))
        self.put("/etc/legacy/keys/beta.key", "a" * 64 + "\n", 0o600)
        self.put("/etc/asrplus/command-integrity.json", json.dumps({"hubs": {"beta": {
            "keyFile": "/etc/legacy/keys/beta.key", "keyId": "beta-1", "mode": "required"}}}), 0o600)
        features = []
        if extras:
            self.put("/etc/systemd/system/legacy-capacity.service", "[Service]\n")
            self.put("/etc/systemd/system/multi-user.target.wants/legacy-capacity.service", "")
            self.put("/etc/legacy-capacity/config.json", json.dumps(
                {"capacity": 60, "mode": "enforce", "signing_key": "secret"}))
            self.put("/etc/legacy-idle/config.json", json.dumps({"mode": "enforce", "tier1": 54}))
            features = [
                {"id": "capacity", "label": "Capacity limit", "units": ["legacy-capacity.service"],
                 "files": ["/etc/legacy-capacity/config.json", "/var/lib/sounds/reject.ulaw"],
                 "values": {"/etc/legacy-capacity/config.json": ["capacity", "mode", "signing_key"]}},
                {"id": "idle-kick", "label": "Idle disconnect", "files": ["/etc/legacy-idle/config.json"],
                 "values": {"/etc/legacy-idle/config.json": ["mode", "tier1"]}},
                {"id": "unused", "label": "Not on this node", "files": ["/etc/nothing/here.json"]}]
            self.put("/var/lib/sounds/reject.ulaw", "audio")
        self.profile.write_text(json.dumps({"schema": 1, "legacyConfig": "/etc/legacy/network.json",
                                            "features": features}))

    def run_setup(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ | {"ASRPLUS_ROOT": str(self.node), "ASRPLUS_NO_SYSTEM": "1"}
        return RUN([sys.executable, str(SETUP), *args], capture_output=True, text=True,
                   env=env, check=False, timeout=30)

    def scan(self) -> dict:
        result = self.run_setup("adopt", "scan", "--profile", str(self.profile), "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def apply(self) -> subprocess.CompletedProcess[str]:
        return self.run_setup("adopt", "apply", "--profile", str(self.profile),
                              "--node", "1999", "--name", "Example Net", "--yes")

    def test_scan_changes_nothing_and_classifies(self):
        before = tree_hashes(self.node)
        report = self.scan()
        self.assertEqual(tree_hashes(self.node), before)
        features = {item["id"]: item for item in report["features"]}
        self.assertEqual(features["capacity"]["action"], "leave")
        self.assertEqual(features["idle-kick"]["action"], "leave")
        self.assertEqual(features["unused"]["action"], "absent")
        self.assertEqual(features["capacity"]["values"]["/etc/legacy-capacity/config.json"],
                         {"capacity": 60, "mode": "enforce"})  # never the key
        self.assertNotIn("secret", json.dumps(report))
        pieces = {item["name"]: item for item in report["pieces"]}
        self.assertEqual(pieces["asrplus-status.service"]["action"], "leave")
        self.assertEqual(pieces["/asr/asrplus/"]["action"], "leave")
        self.assertEqual([hub["id"] for hub in report["network"]["hubs"]], ["alpha", "beta"])
        self.assertEqual(report["network"]["keyedHubs"], ["beta"])
        text = self.run_setup("adopt", "scan", "--profile", str(self.profile)).stdout
        self.assertIn("LEAVE", text)
        self.assertIn("Capacity limit", text)

    def test_apply_with_extras_leaves_every_legacy_piece_alone(self):
        before = tree_hashes(self.node)
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("capacity, idle-kick", result.stdout)
        after = tree_hashes(self.node)
        changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
        allowed_prefixes = ("etc/allscan-reimagined", "etc/asrplus/role", "etc/asrplus/adopted.json",
                            "etc/asrplus/keys", "var/lib/asrplus", "etc/asrplus")
        self.assertTrue(all(name.startswith(allowed_prefixes) for name in changed), changed)
        self.assertEqual(before["etc/asrplus/command-integrity.json"], after["etc/asrplus/command-integrity.json"])
        network = json.loads((self.node / "etc/allscan-reimagined/asrplus-network.json").read_text())
        self.assertEqual([(hub["id"], hub.get("controller", False)) for hub in network["hubs"]],
                         [("alpha", True), ("beta", False)])
        self.assertEqual(self.run_setup("adopt", "verify").returncode, 0)
        # The adopted key is used where it already is.
        sys.path.insert(0, str(ROOT / "common"))
        import importlib.machinery, importlib.util
        os.environ["ASRPLUS_ROOT"], os.environ["ASRPLUS_NO_SYSTEM"] = str(self.node), "1"
        try:
            loader = importlib.machinery.SourceFileLoader("asrplus_setup_adopt", str(SETUP))
            spec = importlib.util.spec_from_loader(loader.name, loader)
            module = importlib.util.module_from_spec(spec)
            loader.exec_module(module)
            key, key_id = module.hub_key("beta")
        finally:
            del os.environ["ASRPLUS_ROOT"], os.environ["ASRPLUS_NO_SYSTEM"]
        self.assertEqual(key_id, "beta-1")
        self.assertEqual(len(key), 32)

    def test_verify_catches_a_changed_setting_and_unit(self):
        self.assertEqual(self.apply().returncode, 0)
        self.put("/etc/legacy-idle/config.json", json.dumps({"mode": "monitor", "tier1": 54}))
        (self.node / "etc/systemd/system/multi-user.target.wants/legacy-capacity.service").unlink()
        result = self.run_setup("adopt", "verify")
        self.assertEqual(result.returncode, 1)
        self.assertIn("legacy-idle/config.json changed", result.stdout)
        self.assertIn("legacy-capacity.service", result.stdout)

    def test_rollback_restores_exactly(self):
        before = tree_hashes(self.node)
        self.assertEqual(self.apply().returncode, 0)
        result = self.run_setup("adopt", "rollback", "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(tree_hashes(self.node), before)

    def test_replace_when_package_covers_everything_then_rollback(self):
        self.temp.cleanup()
        self.temp = tempfile.TemporaryDirectory()
        self.node = Path(self.temp.name) / "node"
        self.profile = Path(self.temp.name) / "profile.json"
        self.seed(extras=False)
        before = tree_hashes(self.node)
        report = self.scan()
        pieces = {item["name"]: item["action"] for item in report["pieces"]}
        self.assertEqual(pieces["asrplus-status.service"], "replace")
        self.assertEqual(pieces["/usr/local/sbin/asrplus-status"], "replace")
        self.assertEqual(pieces["/asr/asrplus/"], "replace")
        self.assertEqual(self.apply().returncode, 0)
        unit = self.node / "etc/systemd/system/asrplus-status.service"
        self.assertEqual(unit.read_text(), (ROOT / "package/systemd/asrplus-status.service").read_text())
        self.assertEqual(os.readlink(self.node / "usr/local/sbin/asrplus-status"),
                         "/usr/local/lib/asrplus/asrplus-status")
        self.assertEqual(os.readlink(self.node / "var/www/html/asr/asrplus"), "/var/www/html/asrplus")
        self.assertEqual(self.run_setup("adopt", "verify").returncode, 0)
        self.assertEqual(self.run_setup("adopt", "rollback", "--yes").returncode, 0)
        self.assertEqual(tree_hashes(self.node), before)

    def test_refusals(self):
        self.assertNotEqual(self.run_setup("adopt", "apply", "--profile", str(self.profile),
                                           "--node", "1999", "--name", "X").returncode, 0)  # no --yes
        bad = self.run_setup("adopt", "apply", "--profile", str(self.profile),
                             "--node", "1997", "--name", "X", "--yes")
        self.assertIn("not in the existing node list", bad.stderr)
        self.assertEqual(self.apply().returncode, 0)
        self.assertIn("already adopted", self.apply().stderr)
        off = self.run_setup("off", "--yes")
        self.assertEqual(off.returncode, 2)
        self.assertIn("adopt rollback", off.stderr)
        self.assertTrue((self.node / "etc/legacy/keys/beta.key").is_file())

    def test_profile_validation(self):
        for features in ([{"id": "Bad Id"}], [{"id": "ok", "files": ["relative/path"]}],
                         [{"id": "ok", "files": ["/etc/../shadow"]}],
                         [{"id": "ok", "units": ["evil;rm.service"]}],
                         [{"id": "ok", "files": ["/a"], "values": {"/b": ["x"]}}]):
            self.profile.write_text(json.dumps({"schema": 1, "features": features}))
            result = self.run_setup("adopt", "scan", "--profile", str(self.profile))
            self.assertEqual(result.returncode, 2, features)

    def _replace_node(self):
        self.temp.cleanup()
        self.temp = tempfile.TemporaryDirectory()
        self.node = Path(self.temp.name) / "node"
        self.profile = Path(self.temp.name) / "profile.json"
        self.seed(extras=False)

    def _adopt_in_process(self, host):
        sys.path.insert(0, str(ROOT / "common"))
        import asrplus_adopt as adopt
        profile = adopt.load_profile(host, str(self.profile))
        saved = lambda payload: (self.node / "etc/allscan-reimagined").mkdir(parents=True, exist_ok=True) or \
            (self.node / "etc/allscan-reimagined/asrplus-network.json").write_text(json.dumps(payload))
        return adopt, lambda: adopt.apply(host, profile, "1999", "Example Net", saved)

    def test_apply_that_fails_midway_puts_everything_back_by_itself(self):
        self._replace_node()
        before = tree_hashes(self.node)
        sys.path.insert(0, str(ROOT / "common"))
        import asrplus_adopt as adopt
        host = adopt.Host(self.node, False)

        failures = []

        def broken(*args):  # fails once, like a unit that will not start; the undo then works
            if args and args[0] == "enable" and not failures:
                failures.append(args)
                raise adopt.AdoptError("systemctl enable failed")
        host.systemctl = broken
        adopt_module, run = self._adopt_in_process(host)
        with self.assertRaises(adopt.AdoptError) as caught:
            run()
        self.assertIn("put back", str(caught.exception))
        self.assertEqual(tree_hashes(self.node), before)
        self.assertTrue(failures)

    def test_rollback_removes_the_page_link_the_status_unit_creates_later(self):
        self._replace_node()
        link = self.node / "var/www/html/asr/asrplus"
        link.unlink()  # a node whose page link is not there yet
        before = tree_hashes(self.node)
        self.assertEqual(self.apply().returncode, 0)
        link.symlink_to("/var/www/html/asrplus")  # what the unit's ExecStartPre does on first start
        self.assertEqual(self.run_setup("adopt", "rollback", "--yes").returncode, 0)
        self.assertEqual(tree_hashes(self.node), before)

    def test_apply_that_does_not_verify_is_undone_by_itself(self):
        self._replace_node()
        before = tree_hashes(self.node)
        sys.path.insert(0, str(ROOT / "common"))
        import asrplus_adopt as adopt
        host = adopt.Host(self.node, False)
        adopt_module, run = self._adopt_in_process(host)
        original = adopt.verify
        adopt.verify = lambda host: ["asrplus-status.service changed"]
        try:
            with self.assertRaises(adopt.AdoptError) as caught:
                run()
        finally:
            adopt.verify = original
        self.assertIn("did not check out", str(caught.exception))
        self.assertEqual(tree_hashes(self.node), before)

    def test_install_side_by_side_is_sound_shell(self):
        script = (ROOT / "package/install.sh").read_text()
        self.assertEqual(RUN(["sh", "-n", str(ROOT / "package/install.sh")]).returncode, 0)
        self.assertIn("--side-by-side", script)
        self.assertIn("/var/www/html/asr/asrplus-next", script)
        # Removal deletes only what is provably the package's.
        remove = script.split('if [ "${1:-}" = "--remove" ]; then', 1)[1].split('echo "ASRPlus is removed')[0]
        self.assertNotIn('rm -f "/usr/local/sbin/$tool"; done', remove)
        self.assertIn('cmp -s "/etc/systemd/system/$unit"', remove)
        self.assertIn('.asrplus-package', remove)


if __name__ == "__main__":
    unittest.main()
