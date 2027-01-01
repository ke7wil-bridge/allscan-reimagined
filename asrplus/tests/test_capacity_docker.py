#!/usr/bin/env python3
"""ASRPlus capacity limit on a Docker node, offline (fake docker, temporary root).

Covers: nothing in the container changes until the operator restarts it; the module,
the one compose override and the rpt.conf line go in; the container is recreated with
the override, and without it when the limit is turned off; refusals (somebody else's
module mount, no compose project, unreadable profile); a rebuilt image or a container
recreated by hand. Documentation node numbers only.
Run: python3 asrplus/tests/test_capacity_docker.py
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_docker as docker  # noqa: E402

VENDOR = "2:22.10.1+asl3-3.10.9-1.deb13"
STOCK = b"stock app_rpt module"
PATCHED = b"patched app_rpt module"
CONTAINER = "allstarlink3"
CONF_DIR = "/srv/asl3/asterisk_conf"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeDocker:
    """The host side: docker inspect/exec/compose and systemctl, for one Asterisk container."""

    def __init__(self, root: Path):
        self.root = root
        self.calls: list[list[str]] = []
        self.vendor = VENDOR
        self.now = 1_798_200_000.0        # the node's clock (seconds); the container started before it
        self.started = self.iso(self.now - 1000)
        self.running = True
        self.daemon = True                # False: Docker itself does not answer
        self.mounts: list[dict] = []
        self.labels = {"com.docker.compose.project": "asl3-docker",
                       "com.docker.compose.project.working_dir": "/srv/asl3",
                       "com.docker.compose.project.config_files": "/srv/asl3/docker-compose.yml",
                       "com.docker.compose.service": "asl3_setup"}
        self.compose_ok = True
        self.recreates = 0
        self.enable_fails = False
        self.user_exists = False

    @staticmethod
    def iso(seconds: float) -> str:
        import time
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + ".000000000Z"

    def live_hash(self) -> str:
        ours = str(self.root / docker.STAGED_MODULE)
        patched = any(m["Destination"] == docker.MODULE_IN_CONTAINER and m["Source"] == ours for m in self.mounts)
        return sha(PATCHED if patched else STOCK)

    def __call__(self, command: list[str], **_kwargs) -> subprocess.CompletedProcess:
        self.calls.append(command)
        out, code, err = "", 0, ""
        if command[0] == "/usr/bin/docker" and not self.daemon:
            code, err = 1, "Cannot connect to the Docker daemon"
        elif command[:2] == ["/usr/bin/docker", "inspect"]:
            out = json.dumps([{"State": {"Running": self.running, "StartedAt": self.started},
                               "Config": {"Labels": self.labels}, "Mounts": self.mounts}])
        elif command[:3] == ["/usr/bin/docker", "compose", "version"]:
            code = 0 if self.compose_ok else 1
        elif command[:2] == ["/usr/bin/docker", "compose"]:
            self.recreates += 1
            self.now += 30
            self.started = self.iso(self.now)
            self.mounts = []
            files = [command[i + 1] for i, word in enumerate(command) if word == "-f"]
            self.labels["com.docker.compose.project.config_files"] = ",".join(files)
            if str(self.root / docker.OVERRIDE) in files:
                self.mounts = [{"Destination": docker.MODULE_IN_CONTAINER,
                                "Source": str(self.root / docker.STAGED_MODULE)}]
        elif command[:3] == ["/usr/bin/docker", "exec", CONTAINER]:
            inner = command[3:]
            if inner[:2] == ["dpkg-query", "-W"]:
                out = self.vendor
            elif inner == ["dpkg", "--print-architecture"]:
                out = "amd64"
            elif inner == ["id", "-u", "asterisk"]:
                out = "100"
            elif inner == ["id", "-g", "asterisk"]:
                out = "101"
            elif inner == ["cat", "/proc/1/status"]:
                out = "Name:\tasterisk\nUid:\t0\t0\t0\t0\n"
            elif inner[0] == "sha256sum":
                out = f"{self.live_hash()}  {inner[1]}\n"
        elif command[:2] == ["getent", "passwd"]:
            code = 0 if self.user_exists else 2
        elif command[0] == "useradd":
            self.user_exists = True
        elif command[0] == "userdel":
            self.user_exists = False
        elif command[:3] == ["systemctl", "is-active", "--quiet"]:
            code = 0
        elif command[:2] == ["systemctl", "enable"] and self.enable_fails:
            code, err = 1, "boom"
        return subprocess.CompletedProcess(command, code, out, err)


def make_node(root: Path, *, conf: str = "[general]\n\n[1999]\nrxchannel=dahdi/pseudo\n") -> FakeDocker:
    (root / "etc/asrplus").mkdir(parents=True)
    (root / "etc/asrplus/runtime.json").write_text('{"schema": 1, "mode": "docker"}\n')
    (root / "etc/asrplus/runtime.json").chmod(0o600)
    profile = root / "etc/allscan-reimagined/container-provisioning.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(json.dumps({
        "schema": 1, "backend": "container-host", "webContainer": "asr-web", "asteriskContainer": CONTAINER,
        "asrConfig": "/var/lib/docker/volumes/asr-config/_data", "asteriskConfig": CONF_DIR}))
    profile.chmod(0o600)
    (root / CONF_DIR.lstrip("/")).mkdir(parents=True)
    (root / CONF_DIR.lstrip("/") / "rpt.conf").write_text(conf)
    shipped = root / capacity.SHIPPED / VENDOR.split(":", 1)[1]
    shipped.mkdir(parents=True)
    (shipped / "app_rpt.so").write_bytes(PATCHED)
    (shipped / "app_rpt.so.sha256").write_text(sha(PATCHED) + "\n")
    (shipped / "stock.sha256").write_text(sha(STOCK) + "\n")
    return FakeDocker(root)


ON = {"capacity": 1, "enforce": 1, "limit": 2, "exempt": ["1998", "1999"]}
OFF = {"capacity": 0, "enforce": 0, "limit": 2, "exempt": []}


class DockerCapacity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        os.environ["ASRPLUS_TEST_OWNER"] = str(os.getuid())
        self.node = make_node(self.root)
        self.env = capacity.Env(self.root, runner=self.node, clock=lambda: self.node.now)

    def tearDown(self):
        os.environ.pop("ASRPLUS_TEST_OWNER", None)
        self.temp.cleanup()

    def conf(self) -> str:
        return (self.root / CONF_DIR.lstrip("/") / "rpt.conf").read_text()

    def test_docker_node_is_detected_and_rpt_conf_is_the_hosts_folder(self):
        self.assertEqual(self.env.docker["container"], CONTAINER)
        self.assertEqual(self.env.rpt_conf(), self.root / CONF_DIR.lstrip("/") / "rpt.conf")
        self.assertEqual(capacity.problems(self.env), [])

    def test_apply_stages_everything_and_never_touches_the_container(self):
        view = capacity.apply(self.env, capacity.desired(self.env) | ON)
        self.assertEqual((view["phase"], view["docker"], view["restartNeeded"]), ("installed", True, True))
        self.assertEqual((self.root / docker.STAGED_MODULE).read_bytes(), PATCHED)
        override = (self.root / docker.OVERRIDE).read_text()
        self.assertIn(f"{self.root / docker.STAGED_MODULE}:{docker.MODULE_IN_CONTAINER}:ro", override)
        self.assertIn("asl3_setup:", override)
        self.assertEqual(capacity.rpt_conf_line(self.conf()), "ours")
        self.assertEqual(self.node.recreates, 0)
        self.assertEqual(self.node.live_hash(), sha(STOCK))   # still the stock module
        config = json.loads((self.root / capacity.CONFIG).read_text())
        self.assertEqual(config["allowedUids"], [0, 100])
        dropin = (self.root / docker.DROPIN).read_text()
        self.assertIn("--group=101", dropin)
        self.assertIn("Group=101\n", dropin)
        self.assertIn("DynamicUser=no\nUser=asrplus-capacity\n", dropin)
        self.assertTrue(self.node.user_exists)
        self.assertIn("RuntimeDirectoryPreserve=yes", dropin)
        self.assertFalse(any(c[0] in ("apt-mark", "dpkg-divert") for c in self.node.calls))

    def test_restart_recreates_once_with_the_override_and_loads_the_module(self):
        capacity.apply(self.env, ON)
        result = capacity.restart(self.env)
        self.assertTrue(result["ok"])
        self.assertEqual(self.node.recreates, 1)
        compose = next(c for c in self.node.calls if c[:2] == ["/usr/bin/docker", "compose"] and "up" in c)
        self.assertIn(str(self.root / docker.OVERRIDE), compose)
        self.assertEqual(compose[-1], "asl3_setup")
        self.assertEqual(self.node.live_hash(), sha(PATCHED))
        self.assertFalse(capacity.status(self.env)["restartNeeded"])
        self.assertEqual(capacity.restart(self.env)["message"], "No restart is needed.")
        self.assertEqual(self.node.recreates, 1)

    def test_turning_it_off_goes_back_to_the_stock_module(self):
        capacity.apply(self.env, ON)
        capacity.restart(self.env)
        self.node.now += 60
        view = capacity.apply(self.env, OFF)
        self.assertEqual(view["phase"], "removing")
        self.assertFalse((self.root / docker.OVERRIDE).exists())
        self.assertEqual(capacity.rpt_conf_line(self.conf()), "absent")
        self.assertTrue(view["restartNeeded"] or capacity.restart_needed(self.env, capacity.load_state(self.env)))
        capacity.restart(self.env)
        compose = [c for c in self.node.calls if c[:2] == ["/usr/bin/docker", "compose"] and "up" in c][-1]
        self.assertNotIn(str(self.root / docker.OVERRIDE), compose)
        self.assertEqual(self.node.live_hash(), sha(STOCK))
        view = capacity.apply(self.env, OFF)
        self.assertEqual(view["phase"], "off")
        self.assertFalse((self.root / docker.STAGED_MODULE).exists())
        self.assertFalse((self.root / docker.DROPIN).exists())
        self.assertFalse(self.node.user_exists)

    def test_mounted_files_stay_until_the_container_is_recreated(self):
        """A plain restart, a stopped container or Docker not answering keeps the old mounts:
        deleting their files would stop Asterisk from ever starting again."""
        capacity.apply(self.env, ON)
        capacity.restart(self.env)
        self.node.now += 60
        capacity.apply(self.env, OFF)
        self.node.now += 60
        self.node.started = self.node.iso(self.node.now)     # docker restart: same container, same mounts
        for running, daemon in ((True, True), (False, True), (False, False)):
            self.node.running, self.node.daemon = running, daemon
            view = capacity.apply(self.env, OFF)
            self.assertEqual((view["phase"], view["restartNeeded"]), ("removing", True))
            self.assertTrue((self.root / docker.STAGED_MODULE).exists())
        self.node.running = self.node.daemon = True
        self.assertTrue(capacity.restart(self.env)["ok"])    # recreated without our mounts
        self.assertEqual(capacity.apply(self.env, OFF)["phase"], "off")
        self.assertFalse((self.root / docker.STAGE).exists())

    def test_lost_state_never_removes_files_the_container_still_uses(self):
        capacity.apply(self.env, ON)
        capacity.restart(self.env)
        self.env.path(capacity.STATE).unlink()
        capacity.apply(self.env, OFF)
        self.assertTrue((self.root / docker.STAGED_MODULE).exists())

    def test_the_empty_folder_docker_leaves_is_cleaned_up(self):
        """Docker makes a folder with the module's name when the file was missing at a start."""
        for want, phase in ((OFF, "off"), (ON, "installed")):
            (self.root / docker.STAGED_MODULE).mkdir(parents=True)
            self.assertEqual(capacity.apply(self.env, want)["phase"], phase)
            self.assertFalse((self.root / docker.STAGED_MODULE).is_dir())
        self.assertEqual((self.root / docker.STAGED_MODULE).read_bytes(), PATCHED)

    def test_somebody_elses_module_mount_is_left_alone(self):
        self.node.mounts = [{"Destination": docker.MODULE_IN_CONTAINER, "Source": "/opt/their/app_rpt.so"}]
        view = capacity.apply(self.env, ON)
        self.assertEqual(view["phase"], "off")
        self.assertIn("Something else already replaces", view["message"])
        self.assertFalse((self.root / docker.STAGED_MODULE).exists())
        self.assertEqual(capacity.rpt_conf_line(self.conf()), "absent")

    def test_container_without_one_compose_file_is_refused(self):
        self.node.labels = {}
        self.assertIn("one Docker Compose file", " ".join(capacity.problems(self.env)))
        self.node.labels = {"com.docker.compose.project.config_files": "/a.yml,/b.yml",
                            "com.docker.compose.project": "p", "com.docker.compose.service": "s",
                            "com.docker.compose.project.working_dir": "/srv"}
        self.assertIn("one Docker Compose file", " ".join(capacity.problems(self.env)))

    def test_missing_compose_plugin_and_unknown_release_are_refused(self):
        self.node.compose_ok = False
        self.assertIn("Docker Compose is not available", " ".join(capacity.problems(self.env)))
        self.node.compose_ok = True
        self.node.vendor = "2:22.10.1+asl3-9.9.9-1.deb13"
        self.assertIn("no capacity module", " ".join(capacity.problems(self.env)))

    def test_unreadable_profile_is_refused_plainly(self):
        (self.root / "etc/allscan-reimagined/container-provisioning.json").unlink()
        env = capacity.Env(self.root, runner=self.node)
        self.assertIn("profile could not be read", " ".join(capacity.problems(env)))

    def test_a_rebuilt_image_loses_the_override_so_the_next_start_is_stock(self):
        capacity.apply(self.env, ON)
        capacity.restart(self.env)
        self.node.vendor = "2:22.10.2+asl3-3.10.10-1.deb13"
        view = capacity.apply(self.env, ON)
        self.assertFalse((self.root / docker.OVERRIDE).exists())
        self.assertIn("changed since the capacity limit was installed", view["message"])

    def test_a_container_recreated_by_hand_is_noticed(self):
        capacity.apply(self.env, ON)
        capacity.restart(self.env)
        self.node.mounts = []          # the operator ran their own compose up
        view = capacity.apply(self.env, ON)
        self.assertTrue(view["restartNeeded"])
        self.assertIn("recreated without ASRPlus's capacity module", view["message"])
        capacity.restart(self.env)
        self.assertEqual(self.node.live_hash(), sha(PATCHED))
        self.assertEqual(capacity.status(self.env)["message"], "")

    def test_a_failed_install_leaves_nothing_behind(self):
        self.node.enable_fails = True
        view = capacity.apply(self.env, ON)
        self.assertEqual(view["phase"], "off")
        self.assertIn("boom", view["message"])
        self.assertFalse((self.root / docker.STAGE).exists())
        self.assertFalse((self.root / docker.DROPIN).exists())
        self.assertEqual(capacity.rpt_conf_line(self.conf()), "absent")
        self.assertEqual(self.node.recreates, 0)

    def test_native_node_is_unchanged(self):
        (self.root / "etc/asrplus/runtime.json").write_text('{"schema": 1, "mode": "native"}\n')
        env = capacity.Env(self.root, runner=self.node)
        self.assertIsNone(env.docker)
        self.assertEqual(env.rpt_conf(), self.root / capacity.RPT_CONF)


if __name__ == "__main__":
    unittest.main()
