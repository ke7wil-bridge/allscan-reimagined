#!/usr/bin/env python3
"""ASRPlus updates itself with every ASR update: package upgrade, restore, version report.

Offline: each node is a temporary root (ASRPLUS_ROOT) and ASRPLUS_NO_SYSTEM=1
skips systemctl and visudo. Run: python3 asrplus/tests/test_self_update.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import shutil
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
ASSEMBLE = ROOT / "package" / "assemble.sh"
sys.path.insert(0, str(ROOT / "common"))
import asrplus_network as network  # noqa: E402
RUN = subprocess.run
TOOLS = ["asrplus", "asrplus-agent", "asrplus-control", "asrplus-remote-endpoint",
         "asrplus-status", "asrplus-report-recorder"]


def load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def assemble(version: str, dest: Path) -> Path:
    RUN(["sh", str(ASSEMBLE), version, str(dest)], check=True, capture_output=True, timeout=60)
    return dest


def reseal(package: Path) -> None:
    listing = RUN("find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum",
                  shell=True, cwd=package, capture_output=True, text=True, check=True).stdout
    (package / "SHA256SUMS").write_text(listing)


class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.node = base / "node"
        self.old = assemble("0.1.0", base / "old")
        self.new = assemble("0.2.0", base / "new")

    def tearDown(self):
        self.temp.cleanup()

    def install_old(self, *, web: bool = True) -> None:
        lib = self.node / "usr/local/lib/asrplus"
        lib.mkdir(parents=True)
        for item in (self.old / "lib").iterdir():
            if item.is_dir():  # capacity-modules, as install.sh copies it
                shutil.copytree(item, lib / item.name)
            else:
                (lib / item.name).write_bytes(item.read_bytes())
        (lib / "VERSION").write_text("0.1.0\n")
        sbin = self.node / "usr/local/sbin"
        sbin.mkdir(parents=True)
        for tool in TOOLS:
            (sbin / tool).symlink_to(f"/usr/local/lib/asrplus/{tool}")
        units = self.node / "etc/systemd/system"
        units.mkdir(parents=True)
        for unit in (self.old / "systemd").iterdir():
            (units / unit.name).write_bytes(unit.read_bytes())
        if web:
            site = self.node / "var/www/html/asrplus"
            site.mkdir(parents=True)
            (site / "index.php").write_text("<?php // old dashboard\n")
            (self.node / "var/www/html/asr").mkdir(parents=True)
            (self.node / "var/www/html/asr/asrplus").symlink_to("/var/www/html/asrplus")
            sudoers = self.node / "etc/sudoers.d"
            sudoers.mkdir(parents=True)
            (sudoers / "asrplus-web").write_text("# old rule\n")

    def upgrade(self, package: Path | None = None, **env) -> subprocess.CompletedProcess[str]:
        package = package or self.new
        environment = os.environ | {"ASRPLUS_ROOT": str(self.node), "ASRPLUS_NO_SYSTEM": "1"} | env
        return RUN([sys.executable, str(package / "upgrade.py"), str(package)],
                   capture_output=True, text=True, env=environment, check=False, timeout=60)

    def lib(self, name: str) -> str:
        return (self.node / "usr/local/lib/asrplus" / name).read_text()

    def result(self) -> dict:
        return json.loads((self.node / "var/lib/asrplus/self-update.json").read_text())

    def test_docker_node_gets_the_service_drop_ins(self):
        self.install_old(web=False)
        mode = self.node / "etc/asrplus/runtime.json"
        mode.parent.mkdir(parents=True)
        mode.write_text('{"schema": 1, "mode": "docker"}\n')
        dropins = [self.node / f"etc/systemd/system/{unit}.service.d/asrplus-docker.conf"
                   for unit in ("asrplus-capacity-apply", "asrplus-idle")]
        backup = self.node / "etc/systemd/system/asrplus-settings-backup.service.d/asrplus-docker.conf"
        done = self.upgrade()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for dropin in dropins:
            self.assertIn("[Service]\nProtectHome=no\n", dropin.read_text())
        # The settings backup reads the Asterisk folder under /home but never writes it.
        self.assertIn("[Service]\nProtectHome=read-only\n", backup.read_text())
        # An already current node that still lacks one is repaired too.
        dropins[0].unlink()
        again = self.upgrade()
        self.assertIn("already current", again.stdout)
        self.assertTrue(dropins[0].is_file())

    def test_native_node_gets_no_docker_drop_ins(self):
        self.install_old()
        done = self.upgrade()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(list((self.node / "etc/systemd/system").glob("*.d")), [])

    def test_nothing_installed_is_left_alone(self):
        self.node.mkdir()
        done = self.upgrade()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("not installed", done.stdout)
        self.assertEqual(list(self.node.iterdir()), [])

    def test_asrplus_set_up_another_way_is_left_alone(self):
        sbin = self.node / "usr/local/sbin"
        sbin.mkdir(parents=True)
        (sbin / "asrplus-agent").write_text("#!/bin/sh\n# another site's agent\n")
        done = self.upgrade()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("set up another way", done.stdout)
        self.assertEqual((sbin / "asrplus-agent").read_text(), "#!/bin/sh\n# another site's agent\n")
        self.assertFalse((self.node / "var/lib/asrplus").exists())

    def test_updates_with_backup_and_reports_result(self):
        self.install_old()
        (self.node / "usr/local/sbin/asrplus-report-recorder").unlink()  # a tool added later
        done = self.upgrade(ASRPLUS_TEST_ACTIVE="asrplus-status.service")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.lib("VERSION").strip(), "0.2.0")
        digest = __import__("hashlib").sha256((self.new / "SHA256SUMS").read_bytes()).hexdigest()
        self.assertEqual(self.lib("PACKAGE-SHA256").strip(), digest)
        self.assertEqual(self.lib("asrplus-agent"), (self.new / "lib/asrplus-agent").read_text())
        # Adopt tells the package's own units and page apart by these.
        self.assertTrue(all((self.node / "usr/local/lib/asrplus/systemd" / unit.name).is_file()
                            for unit in (self.new / "systemd").iterdir()))
        self.assertEqual((self.node / "var/www/html/asrplus/.asrplus-package").read_text(),
                         (self.new / "VERSION").read_text())
        self.assertEqual(os.readlink(self.node / "usr/local/sbin/asrplus-report-recorder"),
                         "/usr/local/lib/asrplus/asrplus-report-recorder")
        site = self.node / "var/www/html/asrplus"
        self.assertEqual((site / "asrplus.js").read_text(), (self.new / "web/asrplus.js").read_text())
        self.assertFalse((site / "asrplus-web.sudoers").exists())
        self.assertEqual((self.node / "etc/sudoers.d/asrplus-web").read_text(),
                         (self.new / "web/asrplus-web.sudoers").read_text())
        self.assertEqual(oct((self.node / "etc/sudoers.d/asrplus-web").stat().st_mode & 0o777), "0o440")
        result = self.result()
        self.assertEqual((result["from"], result["to"], result["result"]), ("0.1.0", "0.2.0", "updated"))
        backup = self.node / result["backup"].lstrip("/")
        self.assertEqual((backup / "lib/VERSION").read_text().strip(), "0.1.0")
        self.assertEqual((backup / "web/index.php").read_text(), "<?php // old dashboard\n")
        states = json.loads((backup / "states.json").read_text())
        self.assertTrue(states["asrplus-status.service"]["active"])
        self.assertFalse(list((self.node / "usr/local/lib").glob("asrplus.*")))

        again = self.upgrade()
        self.assertEqual(again.returncode, 0)
        self.assertIn("already current", again.stdout)

    def test_optional_logging_upgrade_refuses_foreign_unit(self):
        self.install_old()
        unit = self.node / "etc/systemd/system/asrplus-echolink-logging.service"
        unit.write_text("[Service]\n# locally managed, do not replace\n")
        before = unit.read_bytes()
        done = self.upgrade()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("not owned by this package", done.stdout)
        self.assertEqual(unit.read_bytes(), before)
        self.assertEqual(self.lib("VERSION").strip(), "0.1.0")
        self.assertFalse((self.node / "var/backups").exists())

    def test_member_without_dashboard_gets_no_web_files(self):
        self.install_old(web=False)
        done = self.upgrade()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((self.node / "var/www").exists())
        self.assertFalse((self.node / "etc/sudoers.d").exists())

    def test_never_moves_to_an_older_version(self):
        self.install_old()
        (self.node / "usr/local/lib/asrplus/VERSION").write_text("0.3.0\n")
        done = self.upgrade()
        self.assertEqual(done.returncode, 0)
        self.assertIn("left unchanged", done.stdout)
        self.assertEqual(self.lib("VERSION").strip(), "0.3.0")

    def test_broken_file_is_restored(self):
        self.install_old()
        (self.new / "lib/asrplus_network.py").write_text("def broken(:\n")
        reseal(self.new)
        before = self.lib("asrplus_network.py")
        done = self.upgrade()
        self.assertEqual(done.returncode, 1)
        self.assertIn("putting 0.1.0 back", done.stdout)
        self.assertEqual(self.lib("asrplus_network.py"), before)
        self.assertEqual(self.lib("VERSION").strip(), "0.1.0")
        self.assertEqual((self.node / "var/www/html/asrplus/index.php").read_text(), "<?php // old dashboard\n")
        self.assertEqual((self.node / "etc/sudoers.d/asrplus-web").read_text(), "# old rule\n")
        self.assertEqual(self.result()["result"], "restored")

    def test_service_that_does_not_come_back_is_restored(self):
        self.install_old()
        done = self.upgrade(ASRPLUS_TEST_UNHEALTHY="asrplus-status.service")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.lib("VERSION").strip(), "0.1.0")
        self.assertIn("did not come back", self.result()["reason"])

    def test_tampered_package_is_refused_before_any_change(self):
        self.install_old()
        with open(self.new / "lib/asrplus-agent", "a") as handle:
            handle.write("\n# changed after signing\n")
        done = self.upgrade()
        self.assertEqual(done.returncode, 1)
        self.assertIn("does not match its checksum", done.stdout)
        self.assertEqual(self.lib("VERSION").strip(), "0.1.0")
        self.assertFalse((self.node / "var/backups").exists())
        # The refusal is recorded so the master never reports this node as updated.
        recorded = self.result()
        self.assertEqual((recorded["result"], recorded["from"], recorded["to"]), ("failed", "0.1.0", "0.2.0"))
        self.assertIn("checksum", recorded["reason"])

    def test_extra_unlisted_file_is_refused(self):
        self.install_old()
        (self.new / "lib/extra.py").write_text("print('x')\n")
        done = self.upgrade()
        self.assertEqual(done.returncode, 1)
        self.assertIn("missing from its checksum list", done.stdout)

    def test_keeps_three_backups(self):
        self.install_old()
        for version in ("0.2.0", "0.2.1", "0.2.2", "0.2.3"):
            package = assemble(version, Path(self.temp.name) / f"v{version}")
            self.assertEqual(self.upgrade(package).returncode, 0)
        self.assertEqual(self.lib("VERSION").strip(), "0.2.3")
        self.assertEqual(len(list((self.node / "var/backups/asrplus").iterdir())), 3)


class ReleaseWiringTests(unittest.TestCase):
    def test_release_stages_the_package_and_installer_runs_the_upgrade(self):
        build = (REPO / "build-release.sh").read_text()
        self.assertIn('sh asrplus/package/assemble.sh "$(cat asrplus/VERSION)" "$STAGE/payload/asrplus"', build)
        installer = (REPO / "install.sh").read_text()
        hook = installer.index('sh "$PAYLOAD_DIR/asrplus/install.sh" --upgrade')
        # After ASR's own checks passed and rollback was disarmed; never fails ASR.
        self.assertGreater(hook, installer.index("trap - ERR INT TERM\nrm -rf \"$RELEASE_PREVIOUS\""))
        self.assertIn("if ! sh \"$PAYLOAD_DIR/asrplus/install.sh\" --upgrade; then", installer)
        package = (ROOT / "package/install.sh").read_text()
        self.assertLess(package.index("--upgrade"), package.index("Never replace an ASRPlus"))

    def test_version_file_is_valid(self):
        self.assertTrue(network.clean_version((ROOT / "VERSION").read_text().strip()))
        self.assertEqual(network.clean_version("0.2.0"), "0.2.0")
        for bad in ("", "v1", "1 2", "1;rm", None, 3, "9" * 40):
            self.assertEqual(network.clean_version(bad), "")


class VersionReportTests(unittest.TestCase):
    def test_agent_reports_its_version(self):
        agent = load("asrplus_agent_version", ROOT / "member/asrplus-agent")
        self.assertEqual(agent.asrplus_version(), (ROOT / "VERSION").read_text().strip())

    def test_controller_reads_its_own_version(self):
        self.assertEqual(network.installed_version(ROOT / "controller/asrplus-status"),
                         (ROOT / "VERSION").read_text().strip())
        with tempfile.TemporaryDirectory() as temp:
            lib = Path(temp) / "lib"
            lib.mkdir()
            (lib / "VERSION").write_text("not a version!\n")
            self.assertEqual(network.installed_version(lib / "asrplus-status"), "")


if __name__ == "__main__":
    unittest.main()
