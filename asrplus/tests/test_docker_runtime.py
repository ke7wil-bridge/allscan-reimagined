#!/usr/bin/env python3
"""ASRPlus on a Docker node: the runtime adapter, the member agent and --docker install.

Offline only: a fake `docker` program records every call and answers from
fixed text; temporary roots stand in for the node. Nothing is installed and
no real Docker, Asterisk or ASR helper is run.
Run: python3 asrplus/tests/test_docker_runtime.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_runtime as runtime  # noqa: E402
import asrplus_drop_client  # noqa: E402
import asrplus_update_broker_client as broker  # noqa: E402
from asrplus_command_integrity import sign_command  # noqa: E402

KEY = bytes.fromhex("ef" * 32)
UID = os.getuid()
WEB, AST = "asr-web-1", "asl3-1"

FAKE_DOCKER = r"""#!/bin/sh
log="$(dirname "$0")/calls.log"
printf '%s' "$1" >> "$log"; shift_first=1
for arg in "$@"; do
  if [ "$shift_first" = 1 ]; then shift_first=0; continue; fi
  printf '\037%s' "$arg" >> "$log"
done
printf '\n' >> "$log"
case "$*" in
  "exec asl3-1 /usr/sbin/asterisk -rx rpt lstats 1998")
    echo "NODE PEER RECONNECTS DIRECTION CONNECT TIME CONNECT STATE"
    echo "2000 192.0.2.1 0 OUT 00:01:02 ESTABLISHED"
    echo "2001 192.0.2.2 0 IN 00:00:02 CONNECTING"
    echo "N0WEB 198.51.100.7 0 IN 00:00:02 ESTABLISHED" ;;
  "exec asl3-1 /usr/sbin/asterisk -rx rpt cmd 1998 ilink "*) echo "" ;;
  "exec asl3-1 /usr/sbin/asterisk -rx core show channels concise")
    echo "IAX2/client-77!allstar!s!1!Up!Rpt!1998,X,N0CALL!!!3!10!!"
    echo "IAX2/allstar-public-5!allstar!s!1!Up!Rpt!1998,X,N0WEB!!!3!10!!" ;;
  "exec asr-web-1 cat /var/www/html/asr/astdb.txt") echo "2000|W1AW|Newington|CT" ;;
  "exec asr-web-1 cat /run/allscan-reimagined/astapi-1998.json")
    printf '{"updated": %s, "current": {"1998": {"current_talker": {"node": "2000", "last_keyed": "now"}, "last_talkers": []}}}\n' "$(date +%s)" ;;
  "exec asr-web-1 cat /var/www/html/allscan/public-status.json")
    echo '{"node": {"number": "1998"}, "bridges": {"ysf": {"up": true}}}' ;;
  "exec asr-web-1 cat /var/www/html/asr/asr-connected-clients.json") echo '{}' ;;
  "exec asr-web-1 head -c 4096 /opt/asr-source/asr-api.php")
    echo "<?php"; echo "const ASR_VERSION = '9.9.9-rc.1';" ;;
  "exec -u www-data asr-web-1 sudo -n /usr/local/sbin/allscan-reimagined-global-ban list")
    echo '{"ok": true, "bans": []}' ;;
  "exec -u www-data asr-web-1 sudo -n /usr/local/sbin/allscan-reimagined-"*) echo '{"ok": true, "bans": []}' ;;
  "exec asl3-1 /usr/sbin/asterisk -rx iax2 show channels")
    echo "Peer Username ID (Lo/Rem) ID (Lo/Rem) Seq"
    echo "198.51.100.7 allstar-public 00005/00009 00009/00005" ;;
  "exec asl3-1 /usr/sbin/asterisk -rx channel request hangup IAX2/allstar-public-5")
    echo "Requested Hangup on channel 'IAX2/allstar-public-5'" ;;
  *) echo "unexpected docker call" >&2; exit 97 ;;
esac
"""


def load_agent():
    path = ROOT / "member" / "asrplus-agent"
    loader = importlib.machinery.SourceFileLoader("asrplus_agent_docker_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Node:
    """A temporary Docker node: mode file, ASR profile, config volume, fake docker."""

    def __init__(self, base: Path, *, mode: str | None = "docker", profile: dict | None = None):
        self.base = base
        self.config_dir = base / "volumes" / "asr-config"
        self.config_dir.mkdir(parents=True)
        (self.config_dir / "config.json").write_text(json.dumps({"node": "1998", "bridges": []}))
        self.mode = base / "etc" / "asrplus" / "runtime.json"
        self.profile = base / "etc" / "allscan-reimagined" / "container-provisioning.json"
        self.profile.parent.mkdir(parents=True)
        if mode:
            runtime.write_mode(mode, self.mode)
        self.write_profile(profile)
        self.bin = base / "bin"
        self.bin.mkdir()
        self.docker = self.bin / "docker"
        self.docker.write_text(FAKE_DOCKER)
        self.docker.chmod(0o755)

    def write_profile(self, profile: dict | None = None) -> None:
        value = profile or {"schema": 1, "backend": "container-host", "webContainer": WEB,
                            "asteriskContainer": AST, "asteriskConfig": "/srv/asterisk",
                            "asrConfig": str(self.config_dir), "clientUid": 33, "clientGid": 33,
                            "hostProc": "/proc", "runtimeHostRoot": "/opt/allscan-reimagined-bridges"}
        self.profile.write_text(json.dumps(value))
        self.profile.chmod(0o644)

    def load(self) -> runtime.Runtime:
        return runtime.load(self.mode, self.profile, owner=UID, docker_bin=str(self.docker))

    def calls(self) -> list[list[str]]:
        log = self.bin / "calls.log"
        if not log.exists():
            return []
        return [line.split("\x1f") for line in log.read_text().splitlines()]

    def agent_config(self) -> dict:
        return {"runtimeFile": str(self.mode), "containerProfile": str(self.profile),
                "runtimeOwner": UID, "dockerBin": str(self.docker)}


class RuntimeLoad(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_mode_file_is_native_and_unchanged(self):
        rt = runtime.load(self.base / "none.json", self.base / "none-profile.json", owner=UID)
        self.assertFalse(rt.docker)
        self.assertEqual(rt.asterisk_argv("core restart now"), ["/usr/sbin/asterisk", "-rx", "core restart now"])
        self.assertEqual(rt.helper_argv("asl-ban", ["list"]),
                         ["/usr/local/sbin/allscan-reimagined-asl-ban", "list"])
        self.assertEqual(rt.status_dir(), Path("/run/allscan-reimagined"))

    def test_docker_mode_reads_names_from_asr_profile(self):
        node = Node(self.base)
        rt = node.load()
        self.assertTrue(rt.docker)
        self.assertEqual((rt.web_container, rt.asterisk_container), (WEB, AST))
        self.assertEqual(rt.asr_config_path(), node.config_dir / "config.json")
        self.assertEqual(rt.status_dir(), runtime.DOCKER_STATUS_DIR)

    def test_docker_mode_without_profile_fails_closed(self):
        node = Node(self.base)
        node.profile.unlink()
        with self.assertRaisesRegex(runtime.RuntimeUnavailable, "profile is missing"):
            node.load()

    def test_unsafe_or_bad_profiles_fail_closed(self):
        node = Node(self.base)
        node.profile.chmod(0o666)
        with self.assertRaisesRegex(runtime.RuntimeUnavailable, "only root can change"):
            node.load()
        node.profile.chmod(0o644)
        with self.assertRaisesRegex(runtime.RuntimeUnavailable, "only root can change"):
            runtime.load(node.mode, node.profile, owner=UID + 1)
        for change in ({"webContainer": "bad name; rm"}, {"asteriskContainer": WEB},
                       {"schema": 2}, {"asrConfig": "../etc"}):
            base = json.loads(node.profile.read_text())
            node.write_profile(base | change)
            with self.assertRaises(runtime.RuntimeUnavailable):
                node.load()
            node.write_profile()
        link = self.base / "link.json"
        link.symlink_to(node.profile)
        with self.assertRaises(runtime.RuntimeUnavailable):
            runtime.load(node.mode, link, owner=UID)

    def test_unsafe_mode_file_fails_closed(self):
        node = Node(self.base)
        node.mode.chmod(0o666)
        with self.assertRaises(runtime.RuntimeUnavailable):
            node.load()

    def test_native_mode_file_is_native(self):
        node = Node(self.base, mode="native")
        node.profile.unlink()
        self.assertFalse(node.load().docker)


class ArgvTables(unittest.TestCase):
    def setUp(self):
        self.rt = runtime.Runtime(True, WEB, AST, Path("/srv/asr"))

    def test_asterisk_allowlist(self):
        for command in ("rpt lstats 1998", "rpt stats 1998", "rpt cmd 1998 ilink 3 2000",
                        "rpt cmd 1998 ilink 13 2000", "rpt cmd 1998 ilink 11 2000",
                        "core show channels concise"):
            self.assertEqual(self.rt.asterisk_argv(command),
                             ["/usr/bin/docker", "exec", AST, "/usr/sbin/asterisk", "-rx", command])
        for command in ("core restart now", "rpt cmd 1998 ilink 3 2000; reboot", "rpt cmd 1998 ilink 6 2000",
                        "rpt lstats 1998 ", "module unload app_rpt.so", "channel request hangup all"):
            with self.assertRaises(runtime.RuntimeUnavailable, msg=command):
                self.rt.asterisk_argv(command)

    def test_helpers_run_like_asr_web_page(self):
        self.assertEqual(self.rt.helper_argv("asl-ban", ["list"]),
                         ["/usr/bin/docker", "exec", "-u", "www-data", WEB, "sudo", "-n",
                          "/usr/local/sbin/allscan-reimagined-asl-ban", "list"])
        self.assertEqual(self.rt.helper_argv("bridge-recovery", ["--manual-link", "connect", "beacon"]),
                         ["/usr/bin/docker", "exec", "-u", "www-data", WEB,
                          "/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery",
                          "--manual-link", "connect", "beacon"])
        with self.assertRaises(runtime.RuntimeUnavailable):
            self.rt.helper_argv("sh", ["-c", "id"])
        with self.assertRaises(runtime.RuntimeUnavailable):
            self.rt.helper_argv("asl-ban", ["a\x00b"])

    def test_files_are_fixed_reads(self):
        self.assertEqual(self.rt.web_file_argv("talkers", "1998"),
                         ["/usr/bin/docker", "exec", WEB, "cat", "/run/allscan-reimagined/astapi-1998.json"])
        with self.assertRaises(runtime.RuntimeUnavailable):
            self.rt.web_file_argv("talkers", "../../etc/shadow")
        with self.assertRaises(runtime.RuntimeUnavailable):
            self.rt.web_file_argv("/etc/shadow")

    def test_one_status_reads_the_containers_side_by_side(self):
        calls = []

        def slow(argv, stdin):
            calls.append(argv)
            time.sleep(0.2)
            if "lstats" in argv[-1]:
                return 0, "2000 x 0 OUT 00:00:01 ESTABLISHED", ""
            return (1, "", "gone") if argv[-1].endswith("public-status.json") else (0, "text of " + argv[-1], "")
        runtime._ASTDB.clear()
        self.addCleanup(runtime._ASTDB.clear)
        rt = runtime.Runtime(True, WEB, AST, runner=slow)
        for expected in (6, 5):  # the node directory is kept for a minute, everything else is read again
            calls.clear()
            began = time.monotonic()
            ready = rt.prefetch("1998")
            self.assertIn("ESTABLISHED", ready.asterisk("rpt lstats 1998").stdout)
            self.assertTrue(ready.read_text("talkers", "", "1998").endswith("astapi-1998.json"))
            self.assertTrue(ready.read_text("astdb", "").endswith("astdb.txt"))
            self.assertIsNone(ready.read_text("public-status", ""))  # a failed read still reads as failed
            self.assertTrue(ready.read_text("asr-api", ""))
            self.assertTrue(ready.read_text("connected-clients", ""))
            self.assertLess(time.monotonic() - began, 0.6)  # not six times 0.2 s
            self.assertEqual(len(calls), expected)

    def test_a_status_whose_asterisk_read_fails_still_fails(self):
        def broken(argv, stdin):
            if "lstats" in argv[-1]:
                raise subprocess.TimeoutExpired(argv, 8)
            return 0, "", ""
        with self.assertRaises(subprocess.TimeoutExpired):
            runtime.Runtime(True, WEB, AST, runner=broken).prefetch("1998").asterisk("rpt lstats 1998")

    def test_only_the_talker_file_can_be_followed(self):
        argv = self.rt.web_follow_argv("talkers", "1998")
        self.assertEqual(argv[:4], ["/usr/bin/docker", "exec", WEB, "php"])
        self.assertEqual(argv[-1], "/run/allscan-reimagined/astapi-1998.json")
        for name, node in (("talkers", "../../etc/shadow"), ("astdb", ""), ("/etc/shadow", "")):
            with self.assertRaises(runtime.RuntimeUnavailable):
                self.rt.web_follow_argv(name, node)

    @unittest.skipUnless(shutil.which("php"), "needs php")
    def test_following_prints_each_change_once_as_one_line(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        target = base / "astapi.json"
        target.write_text('{"a":\n1}')
        with subprocess.Popen(["php", "-r", runtime.FOLLOW_PHP, "--", str(target)],
                              stdout=subprocess.PIPE, text=True) as process:
            try:
                self.assertEqual(json.loads(process.stdout.readline()), {"a": 1})
                fresh = base / "new.json"
                fresh.write_text('{"a": 2}')
                began = time.monotonic()
                fresh.replace(target)
                self.assertEqual(json.loads(process.stdout.readline()), {"a": 2})
                self.assertLess(time.monotonic() - began, 1.0)
            finally:
                process.kill()

    def test_updater_operations(self):
        self.assertEqual(self.rt.updater_argv("queue"), [runtime.CONTAINER_UPDATER, "queue"])
        self.assertEqual(self.rt.updater_argv("status", "20261225-010203-0123abcd"),
                         [runtime.CONTAINER_UPDATER, "status", "20261225-010203-0123abcd"])
        for op, job in (("status", "../x"), ("approve-compose", ""), ("run-job", "20261225-010203-0123abcd")):
            with self.assertRaises(runtime.RuntimeUnavailable):
                self.rt.updater_argv(op, job)


class OpenReads(unittest.TestCase):
    """The live feed's own open reads into the containers (ContainerReader)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.asterisk = self.base / "asterisk"
        self.links("2000 192.0.2.1 0 OUT 00:01:02 ESTABLISHED")
        self.asterisk.chmod(0o755)
        self.docker = self.base / "docker"
        # Runs the real link-list script here, and answers the file questions as READ_PHP does.
        self.docker.write_text(f"""#!{sys.executable}
import os, sys
open({str(self.base / "calls")!r}, "a").write(" ".join(sys.argv[1:4]) + "\\n")
if os.path.exists({str(self.base / "down")!r}):
    sys.exit(1)
if "/bin/sh" in sys.argv:
    script = sys.argv[sys.argv.index("-c") + 1].replace({runtime.ASTERISK!r}, {str(self.asterisk)!r})
    os.execv("/bin/sh", ["/bin/sh", "-c", script, *sys.argv[sys.argv.index("-c") + 2:]])
paths = sys.argv[sys.argv.index("--") + 1:]
for line in sys.stdin:
    path = paths[2 * int(line)]
    if "public-status" in path:
        sys.stdout.write("-1\\n")
    elif "connected" in path:
        continue  # never answers
    else:
        sys.stdout.write(str(len(path)) + "\\n" + path)
    sys.stdout.flush()
""")
        self.docker.chmod(0o755)
        runtime._ASTDB.clear()
        self.addCleanup(runtime._ASTDB.clear)
        self.rt = runtime.Runtime(True, WEB, AST, docker_bin=str(self.docker))
        self.reader = runtime.ContainerReader(self.rt, "1998")
        self.reader.ANSWER_SECONDS = 1.0
        self.addCleanup(self.reader.close)

    def links(self, *rows: str) -> None:
        staged = self.base / "staged"
        staged.write_text("#!/bin/sh\n[ \"$*\" = '-rx rpt lstats 1998' ] || exit 9\n"
                          + "".join(f"echo '{row}'\n" for row in rows))
        staged.chmod(0o755)
        os.replace(staged, self.asterisk)

    def calls(self) -> list[str]:
        return (self.base / "calls").read_text().splitlines()

    def test_many_reads_use_one_docker_exec_each(self):
        self.reader.open()
        for _ in range(5):
            self.assertEqual(self.reader.file("asr-api", ""), (True, runtime.WEB_FILES["asr-api"]))
            self.assertEqual(self.reader.file("public-status", ""), (True, None))  # not there: an answer too
            self.assertIn("2000", self.reader.links("rpt lstats 1998"))
        self.assertEqual(self.reader.file("talkers", "1998")[1], "/run/allscan-reimagined/astapi-1998.json")
        self.assertEqual(sorted(self.calls()), sorted([f"exec -i {AST}", f"exec -i {WEB}"]))

    def test_only_this_node_and_the_fixed_questions(self):
        for name, node in (("passwd", ""), ("talkers", "1997"), ("asr-api", "1997")):
            self.assertEqual(self.reader.file(name, node), (False, None))
        self.assertIsNone(self.reader.links("rpt lstats 1997"))
        self.assertIsNone(self.reader.links("core restart now"))
        for bad in ("1998; reboot", "$(id)", "", "-1"):
            with self.assertRaises(runtime.RuntimeUnavailable):
                self.rt.links_argv(bad)
        self.assertNotIn("1998", " ".join(self.rt.links_argv("1998")[:-1]))  # an argument, never script text
        with self.assertRaises(runtime.RuntimeUnavailable):
            runtime.NATIVE.links_argv("1998")

    def test_a_changed_link_shows_while_following_and_old_answers_are_not_used(self):
        self.assertEqual(self.reader.signature(), [])
        self.assertTrue(self.reader.follow(20))
        self.assertTrue(self.reader.follow(20))  # already going on: not asked twice
        deadline = time.monotonic() + 3
        while not self.reader.signature() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.reader.signature(), [["2000", "OUT", "ESTABLISHED"]])
        self.links()
        while self.reader.signature() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.reader.signature(), [])
        self.links("2001 192.0.2.1 0 IN 00:00:01 ESTABLISHED")
        time.sleep(3)
        self.assertTrue(self.reader.idle)
        self.assertIn("2001", self.reader.links("rpt lstats 1998"))

    def test_no_answer_or_no_container_falls_back(self):
        self.assertEqual(self.reader.file("connected-clients", ""), (False, None))  # it never answers
        self.assertEqual(self.reader.file("asr-api", ""), (False, None))  # not reopened at once
        (self.base / "down").touch()
        down = runtime.ContainerReader(self.rt, "1998")
        down.ANSWER_SECONDS = 0.3
        self.addCleanup(down.close)
        down.open()
        time.sleep(0.2)
        self.assertEqual(down.file("asr-api", ""), (False, None))
        self.assertIsNone(down.links("rpt lstats 1998"))
        rt = runtime.replace(self.rt, reader=down, runner=lambda argv, stdin: (0, "the usual way", ""))
        self.assertEqual(rt.asterisk("rpt lstats 1998").stdout, "the usual way")
        self.assertEqual(rt.read_text("asr-api", ""), "the usual way")

    def test_a_failed_asterisk_answer_is_not_an_empty_link_list(self):
        self.asterisk.write_text("#!/bin/sh\nexit 1\n")
        self.assertIsNone(self.reader.links("rpt lstats 1998"))

    def test_closing_ends_both_reads(self):
        self.reader.open()
        self.assertIsNotNone(self.reader.links("rpt lstats 1998"))
        processes = [self.reader.files, self.reader.lister]
        self.reader.close()
        self.assertTrue(all(process.returncode is not None for process in processes))
        self.assertEqual(self.reader.file("asr-api", ""), (False, None))  # and they stay closed

    @unittest.skipUnless(shutil.which("php"), "needs PHP")
    def test_the_php_side_answers_with_lengths(self):
        one, two = self.base / "one", self.base / "two"
        one.write_text("first\nfile\u00e9")
        two.write_text("0123456789")
        out = subprocess.run(["php", "-r", runtime.READ_PHP, "--", str(one), "100", str(two), "4",
                              str(self.base / "none"), "9"], input="1\n0\n2\n7\n", capture_output=True,
                             text=True, timeout=10).stdout
        self.assertEqual(out, "4\n0123" + "12\nfirst\nfile\u00e9" + "-1\n-1\n")


class DockerUpdates(unittest.TestCase):
    command = {"action": "asr-update-start", "batchId": "a" * 32, "targetVersion": "9.9.9-rc.2",
               "targetSha256": "b" * 64}

    def runner(self, replies):
        self.seen = []

        def run(argv, stdin):
            self.seen.append((argv, stdin))
            return 0, json.dumps(replies.pop(0)), ""
        return run

    def test_start_queues_exact_offer_with_container_updater(self):
        rt = runtime.Runtime(True, WEB, AST, Path("/srv/asr"),
                             runner=self.runner([{"jobId": "20261225-010203-0123abcd", "state": "queued",
                                                  "offer": {"version": "9.9.9-rc.2", "sha256": "b" * 64}}]))
        result = broker.broker_update({}, self.command, runtime=rt)
        self.assertEqual(result["updateState"], "queued")
        argv, stdin = self.seen[0]
        self.assertEqual(argv, [runtime.CONTAINER_UPDATER, "queue"])
        self.assertEqual(json.loads(stdin), {"version": "9.9.9-rc.2", "sha256": "b" * 64})

    def test_observe_maps_container_states(self):
        rt = runtime.Runtime(True, WEB, AST, Path("/srv/asr"),
                             runner=self.runner([{"jobId": "20261225-010203-0123abcd", "state": "building"}]))
        result = broker.broker_update({}, self.command | {"action": "asr-update-observe",
                                                          "jobId": "20261225-010203-0123abcd"}, runtime=rt)
        self.assertEqual(result["updateState"], "staging")
        self.assertEqual(self.seen[0][0], [runtime.CONTAINER_UPDATER, "status", "20261225-010203-0123abcd"])

    def test_busy_and_wrong_release(self):
        rt = runtime.Runtime(True, WEB, AST, Path("/srv/asr"), runner=self.runner([
            {"ok": False, "error": "Another maintenance operation is running"},
            {"jobId": "20261225-010203-0123abcd", "state": "queued",
             "offer": {"version": "9.9.9-rc.3", "sha256": "c" * 64}}]))
        self.assertEqual(broker.broker_update({}, self.command, runtime=rt)["updateState"], "busy")
        self.assertEqual(broker.broker_update({}, self.command, runtime=rt)["updateState"], "failed")


class DockerAgent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.node = Node(self.base)
        key = self.base / "hub.key"
        key.write_text(KEY.hex())
        key.chmod(0o600)
        self.agent = load_agent()
        self.config = self.node.agent_config() | {
            "hub": "hub-b", "node": "1998",
            "commandLedger": str(self.base / "ledger.json"),
            "commandIntegrity": {"keyFile": str(key), "keyId": "hub-b-k1", "mode": "required"},
            "allowedActions": ["connect", "disconnect", "drop-client", "ban", "unban", "ban-list"],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def allowed(self, argv: list[str]) -> bool:
        rt = self.node.load()
        if argv[:2] == ["exec", AST]:
            return argv[2:4] == ["/usr/sbin/asterisk", "-rx"] and any(
                rule.fullmatch(argv[4]) for rule in runtime.ASTERISK_ALLOWED)
        if argv[:2] == ["exec", WEB]:
            return argv[2:] in ([*r[3:]] for r in (rt.web_file_argv(n, "1998") for n in runtime.WEB_FILES))
        return argv[:4] == ["exec", "-u", "www-data", WEB]

    def assert_only_fixed_calls(self):
        calls = self.node.calls()
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(self.allowed(call), call)

    def test_collect_reads_through_containers(self):
        status = self.agent.collect(self.config)
        self.assertEqual([row["node"] for row in status["connections"]], ["2000", "N0WEB"])
        self.assertEqual(status["connections"][0]["label"], "W1AW Newington CT")
        self.assertTrue(status["connections"][0]["keyed"])
        self.assertEqual(status["pending_connections"][0]["node"], "2001")
        self.assertEqual(status["bridges"], {"ysf": {"up": True}})
        self.assertEqual(self.agent.update_facts(self.node.load())["asr_version"], "9.9.9-rc.1")
        self.assert_only_fixed_calls()

    def test_broken_profile_reports_app_rpt_down_not_a_crash(self):
        self.node.profile.chmod(0o666)
        with self.assertRaises(runtime.RuntimeUnavailable):
            self.agent.collect(self.config)
        self.assertEqual(self.node.calls(), [])

    def command(self, action: str, **extra) -> dict:
        payload = {"id": f"c-{action}-{len(extra)}", "hub": "hub-b", "localNode": "1998",
                   "action": action, "node": "2000", "issuedAt": 0, "expiresAt": 2**31} | extra
        return payload

    def test_connect_goes_into_asterisk_container(self):
        seen = []
        self.agent.execute_native_link = lambda argv: seen.append(argv) or {"ok": True, "exitCode": 0, "message": "ok"}
        result = self.agent.execute_action(self.config, self.command("connect", linkMode="monitor"))
        self.assertTrue(result["ok"])
        self.assertEqual(seen, [[str(self.node.docker), "exec", AST, "/usr/sbin/asterisk", "-rx",
                                 "rpt cmd 1998 ilink 2 2000"]])

    def test_connect_to_managed_bridge_uses_asr_hold_in_web_container(self):
        (self.node.config_dir / "config.json").write_text(json.dumps({"node": "1998", "bridges": [
            {"id": "beacon", "node": "2000", "mode": "beacon", "cardType": "standard"}]}))
        seen = []
        with mock.patch.object(self.agent.subprocess, "run", side_effect=lambda argv, **kw: seen.append(argv) or
                               subprocess.CompletedProcess(argv, 0, '{"ok": true, "manualDisconnect": true}', "")):
            result = self.agent.execute_action(self.config, self.command("disconnect"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen, [[str(self.node.docker), "exec", "-u", "www-data", WEB,
                                 "/usr/local/sbin/allscan-reimagined-fixed-bridge-recovery",
                                 "--manual-link", "disconnect", "beacon"]])

    def test_drop_client_runs_only_in_asterisk_container(self):
        # ASR's web container has no allscan_wt_clients.sh and no sudo rule for it.
        result = self.agent.execute_action(self.config, self.command("drop-client", node="N0WEB"))
        self.assertTrue(result["ok"], result)
        calls = self.node.calls()
        self.assertIn(["exec", AST, "/usr/sbin/asterisk", "-rx",
                       "channel request hangup IAX2/allstar-public-5"], calls)
        self.assertFalse(any("allscan_wt_clients" in " ".join(call) for call in calls))
        self.assert_only_fixed_calls()

    def test_docker_has_no_wt_clients_web_helper(self):
        rt = runtime.Runtime(docker=True, web_container=WEB, asterisk_container=AST)
        with self.assertRaises(runtime.RuntimeUnavailable):
            rt.helper_argv("wt-clients", [])
        with self.assertRaises(runtime.RuntimeUnavailable):
            rt.asterisk_argv("channel request hangup IAX2/x;y-1")

    def test_bans_run_asr_helpers_in_web_container(self):
        policy = {"settings": {"banSharing": 1}}
        with mock.patch.object(self.agent, "active_policy", return_value=policy):
            listed = self.agent.execute_action(self.config, self.command("ban-list", node=""))
            banned = self.agent.execute_action(self.config, self.command(
                "ban", kind="node", value="2002", duration="1h", reason="test", actor="admin"))
            person = self.agent.execute_action(self.config, self.command(
                "ban", kind="allstar-call", value="N0CALL", duration="1h", reason="x", actor="admin"))
        self.assertTrue(listed["ok"] and banned["ok"] and person["ok"], (listed, banned, person))
        calls = self.node.calls()
        self.assertIn(["exec", "-u", "www-data", WEB, "sudo", "-n",
                       "/usr/local/sbin/allscan-reimagined-asl-ban", "ban", "--kind", "node", "--value", "2002",
                       "--actor", "admin", "--duration", "1h", "--reason", "test"], calls)
        self.assertIn(["exec", "-u", "www-data", WEB, "sudo", "-n",
                       "/usr/local/sbin/allscan-reimagined-global-ban", "ban", "N0CALL", "1h",
                       "--actor", "admin"], calls)
        self.assert_only_fixed_calls()

    def test_ban_broker_setting_is_not_needed_on_docker(self):
        config = self.config | {"banBroker": {}}
        with mock.patch.object(self.agent, "active_policy", return_value={"settings": {"banSharing": 1}}), \
                mock.patch.object(self.agent, "broker_ban", side_effect=AssertionError("broker")):
            self.assertTrue(self.agent.execute_action(config, self.command("ban-list", node=""))["ok"])

    def test_signed_update_goes_to_container_updater(self):
        command = sign_command({"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z",
                                "hub": "hub-b", "localNode": "1998", "node": "", "actor": "op",
                                "action": "asr-update-start", "batchId": "a" * 32,
                                "targetVersion": "9.9.9-rc.2", "targetSha256": "b" * 64},
                               KEY, "hub-b-k1")
        self.assertIn("signature", command)
        seen = []

        def fake_update(config, cmd, **kwargs):
            seen.append(kwargs.get("runtime"))
            return {"ok": True, "updateState": "queued"}
        executor = mock.Mock()
        with mock.patch.object(self.agent, "update_modules", return_value=(executor, fake_update)):
            self.agent.execute_once(self.config, command)
        self.assertEqual(len(seen), 1)
        self.assertTrue(seen[0].docker)

    def test_the_live_feed_hears_of_a_link_command_before_it_is_done(self):
        event = self.base / "link-event"
        config = self.config | {"linkEvent": str(event), "statusCache": str(self.base / "cache")}
        seen = []

        def native(arguments):
            seen.append(event.exists())
            return {"ok": True, "exitCode": 0, "message": ""}
        command = sign_command({"id": os.urandom(16).hex(), "utc": "2026-01-01T00:00:00Z", "hub": "hub-b",
                                "localNode": "1998", "action": "connect", "node": "2000", "actor": "t",
                                "permanent": False}, KEY, "hub-b-k1")
        with mock.patch.object(self.agent, "execute_native_link", native):
            self.assertTrue(self.agent.execute_once(config, command)["ok"])
        self.assertEqual(seen, [True])

    def test_directory_finds_a_name_without_reading_every_line(self):
        names = self.agent.Directory("2000|W1AW|Newington|CT\n12000|N0NE|Other|TX\r\n2001|SHORT\n2002||Only town|\n")
        self.assertEqual(names.get("2000", "?"), "W1AW Newington CT")
        self.assertEqual(names.get("12000", "?"), "N0NE Other TX")
        self.assertEqual(names.get("2002", "?"), "Only town")
        for node in ("2001", "200", "N0WEB", "", "2000|W1AW"):
            self.assertEqual(names.get(node, "?"), "?")
        self.assertEqual(self.agent.Directory("").get("2000", "?"), "?")
        self.assertEqual(self.agent.labels(str(self.base / "none")).get("2000", "?"), "?")


class DockerInstaller(unittest.TestCase):
    INSTALL = ROOT / "package" / "install.sh"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "node"
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def run_installer(self, *args):
        env = {"PATH": "/usr/bin:/bin", "ASRPLUS_ROOT": str(self.root), "ASRPLUS_TEST_OWNER": str(UID)}
        return subprocess.run(["sh", str(self.INSTALL), *args], capture_output=True, text=True,
                              env=env, check=False, timeout=30)

    @unittest.skipIf(os.geteuid() == 0, "run as a normal user so nothing can be installed")
    def test_docker_flag_needs_asr_profile(self):
        result = self.run_installer("--docker")
        self.assertEqual(result.returncode, 1)
        self.assertIn("profile is missing", result.stderr)
        self.assertIn("Nothing was changed.", result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "run as a normal user so nothing can be installed")
    def test_docker_flag_with_valid_profile_passes_the_check(self):
        node = Node(self.base / "n", mode=None)
        target = self.root / "etc" / "allscan-reimagined"
        target.mkdir(parents=True)
        (target / "container-provisioning.json").write_text(node.profile.read_text())
        (target / "container-provisioning.json").chmod(0o644)
        result = self.run_installer("--docker")
        self.assertIn(f"ASR web container: {WEB}", result.stderr)
        self.assertIn("Run this with sudo.", result.stderr)
        self.assertFalse((self.root / "etc" / "asrplus" / "runtime.json").exists())

    @unittest.skipIf(os.geteuid() == 0, "run as a normal user so nothing can be installed")
    def test_docker_flag_inside_a_container_is_refused(self):
        (self.root / ".dockerenv").write_text("")
        result = self.run_installer("--docker")
        self.assertEqual(result.returncode, 1)
        self.assertIn("on the Docker host", result.stderr)

    def test_plain_install_points_docker_nodes_at_the_flag(self):
        target = self.root / "etc" / "allscan-reimagined"
        target.mkdir(parents=True)
        (target / "container-provisioning.json").write_text("{}")
        result = self.run_installer()
        self.assertEqual(result.returncode, 1)
        self.assertIn("--docker", result.stderr)


class DockerSetupRefusals(unittest.TestCase):
    def test_mode_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            mode = Path(tmp) / "runtime.json"
            self.assertFalse(runtime.docker_mode(mode))
            runtime.write_mode("docker", mode)
            self.assertTrue(runtime.docker_mode(mode))
            runtime.write_mode("native", mode)
            self.assertFalse(runtime.docker_mode(mode))

    def test_capacity_apply_on_docker_is_no_longer_refused(self):
        """The capacity limit now works on Docker members (see test_capacity_docker.py)."""
        with tempfile.TemporaryDirectory() as tmp:
            runtime.write_mode("docker", Path(tmp + str(runtime.MODE_FILE)))
            env = os.environ | {"ASRPLUS_ROOT": tmp}
            tool = ROOT / "setup" / "asrplus-capacity"
            apply = subprocess.run([sys.executable, str(tool), "apply"], capture_output=True, text=True,
                                   env=env, timeout=30, check=False)
            self.assertEqual(apply.returncode, 0)
            self.assertNotIn("member only for now", apply.stderr)


if __name__ == "__main__":
    unittest.main()
