#!/usr/bin/env python3
"""The package installer refuses Docker nodes plainly and changes nothing.

Offline: each node is a temporary root (ASRPLUS_ROOT). Run as a normal user:
python3 asrplus/tests/test_docker_precheck.py
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

INSTALL = Path(__file__).resolve().parents[1] / "package" / "install.sh"
NOT_YET = "ASRPlus does not support Docker nodes yet"
NOTHING = "Nothing was changed."


@unittest.skipIf(os.geteuid() == 0, "run as a normal user so nothing can be installed")
class DockerPrecheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "node"
        self.root.mkdir()
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def touch(self, relative: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n")

    def fake_docker(self) -> None:
        docker = self.bin / "docker"
        docker.write_text("#!/bin/sh\necho 'docker must not be run' >&2\nexit 99\n")
        docker.chmod(0o755)

    def run_installer(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "ASRPLUS_ROOT": str(self.root)}
        return subprocess.run(["sh", str(INSTALL), *args], capture_output=True, text=True,
                              env=env, check=False, timeout=30)

    def assert_refused(self, result, reason: str) -> None:
        self.assertEqual(result.returncode, 1)
        self.assertIn(reason, result.stderr)
        self.assertIn(NOTHING, result.stderr)
        self.assertNotIn("sudo", result.stderr)
        self.assertNotIn("docker must not be run", result.stderr)

    def test_asr_docker_host_profile_is_refused(self):
        self.touch("etc/allscan-reimagined/container-provisioning.json")
        self.touch("var/www/html/asr/index.html")
        self.assert_refused(self.run_installer(), "This node runs ASR in Docker.")
        self.assert_refused(self.run_installer("--side-by-side"), NOT_YET)

    def test_inside_a_container_is_refused(self):
        self.touch(".dockerenv")
        self.assert_refused(self.run_installer(), "inside a container")
        (self.root / ".dockerenv").unlink()
        self.touch("run/.containerenv")
        self.assert_refused(self.run_installer(), "inside a container")

    def test_no_native_asr_or_asterisk_with_docker_is_refused(self):
        self.fake_docker()
        self.assert_refused(self.run_installer(), NOT_YET)

    def test_native_node_passes_the_check(self):
        self.fake_docker()  # Docker present for other things must not matter.
        self.touch("var/www/html/asr/index.html")
        result = self.run_installer()
        self.assertNotIn(NOT_YET, result.stderr)
        self.assertNotIn("container", result.stderr)
        self.assertIn("Run this with sudo.", result.stderr)

    def test_native_asterisk_without_asr_is_not_called_docker(self):
        self.fake_docker()
        self.touch("usr/sbin/asterisk")
        self.assertNotIn(NOT_YET, self.run_installer().stderr)

    def test_remove_and_upgrade_skip_the_check(self):
        self.touch("etc/allscan-reimagined/container-provisioning.json")
        for args in (("--remove",), ("--upgrade",)):
            result = self.run_installer(*args)
            self.assertNotIn(NOT_YET, result.stderr)
            self.assertIn("Run this with sudo.", result.stderr)


if __name__ == "__main__":
    unittest.main()
