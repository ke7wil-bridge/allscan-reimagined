#!/usr/bin/env python3
"""ASRPlus network bans (off by default), offline.

Covers the switch (master file and each member's signed setting), refusal while
off, what the page shows from ASR's own ban lists, ban/unban going through
ASR's helpers only, and refusal of bad input. Documentation node numbers only.
Run: python3 asrplus/tests/test_bans.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_bans as bans  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_policy_store as store  # noqa: E402

PHP = shutil.which("php")


def load_cli():
    path = ROOT / "setup" / "asrplus-bans"
    loader = importlib.machinery.SourceFileLoader("asrplus_bans_cli", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FakeAsr:
    """ASR's two ban helpers, recording what they were asked to do."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.global_bans = [{"rule": "N0CALL", "createdAt": 100, "expiresAt": 0, "reason": "x"}]
        self.node_bans = [{"kind": "node", "value": "2000", "createdAt": 200, "expiresAt": 999, "reason": "loop"}]
        self.fail = False

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        name, verb = Path(command[0]).name, command[1]
        if self.fail:
            return subprocess.CompletedProcess(command, 1, '{"ok": false, "error": "helper broke"}', "")
        if verb == "list":
            rows = self.global_bans if name.endswith("global-ban") else self.node_bans
            return subprocess.CompletedProcess(command, 0, json.dumps({"ok": True, "bans": rows}) + "\n", "")
        out = {"ok": True, "hubFanout": {"ok": True, "hubs": {"hub-c": {"ok": False}, "hub-b": {"ok": True}}}}
        return subprocess.CompletedProcess(command, 0, json.dumps(out) + "\n", "")


class Bans(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
            {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12", "actions": ["connect", "disconnect"]}]}))
        keys = self.root / "etc/asrplus/keys"
        keys.mkdir(parents=True)
        hubs = {}
        for hub in ("hub-b", "hub-c"):
            (keys / f"{hub}.key").write_text(("ab" * 32) + "\n")
            (keys / f"{hub}.key").chmod(0o600)
            hubs[hub] = {"keyFile": str(keys / f"{hub}.key"), "keyId": f"{hub}-1", "mode": "required"}
        (self.root / "etc/asrplus/command-integrity.json").write_text(json.dumps({"hubs": hubs}))
        (self.root / capacity.ROLE).write_text("controller\n")
        self.asr = FakeAsr()
        self.env = capnet.Env(self.root, runner=self.asr)

    def tearDown(self):
        self.temp.cleanup()

    def changes(self):
        return [call for call in self.asr.calls if call[1] != "list"]

    def sharing(self, hub: str):
        return store.read(hub, self.env.policy).get("settings", {}).get("banSharing")

    def test_off_by_default_and_nothing_is_sent_or_listed(self):
        view = bans.overview(self.env)
        self.assertEqual((view["on"], view["bans"]), (False, []))
        self.assertEqual(self.asr.calls, [])
        self.assertEqual([self.sharing("hub-b"), self.sharing("hub-c")], [None, None])
        with self.assertRaises(bans.BansError):
            bans.ban(self.env, "callsign", "N0CALL", "1h", "")
        self.assertEqual(self.asr.calls, [])

    def test_turning_on_signs_each_member_setting_and_off_revokes_it(self):
        view = bans.save(self.env, on=True, actor="op")
        self.assertTrue(view["on"])
        self.assertEqual([self.sharing("hub-b"), self.sharing("hub-c")], [1, 1])
        self.assertEqual({row["value"] for row in view["bans"]}, {"N0CALL", "2000"})
        self.assertEqual(next(n for n in view["nodes"] if n["id"] == "hub-c")["allowed"], False)
        view = bans.save(self.env, on=False)
        self.assertEqual([self.sharing("hub-b"), self.sharing("hub-c")], [0, 0])
        self.assertEqual(view["bans"], [])

    def test_page_presses_go_in_the_activity_log(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock
        import asrplus_activity as activity
        cli = load_cli()
        log = self.root / "var/lib/asrplus/activity/activity.jsonl"
        for request in ({"action": "overview", "actor": "op"}, {"action": "save", "on": True, "actor": "op"},
                        {"action": "ban", "kind": "callsign", "value": "n0call", "duration": "1h",
                         "reason": "spam", "actor": "op2"}):
            with mock.patch.object(cli.network, "Env", lambda: self.env), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(request))), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--web"]), 0)
        switched, banned = activity.read(log)
        self.assertEqual((switched["account"], switched["page"], switched["summary"], switched["outcome"]),
                         ("op", "bans", "Turn network bans on", "done"))
        self.assertEqual((banned["account"], banned["summary"]),
                         ("op2", "Ban callsign N0CALL on every node (1h): spam"))

    def test_turning_off_an_untouched_network_changes_nothing(self):
        bans.save(self.env, on=False)
        self.assertEqual([self.sharing("hub-b"), self.sharing("hub-c")], [None, None])

    def test_switch_must_be_a_boolean(self):
        for bad in (None, "yes", 1):
            with self.assertRaises(bans.BansError):
                bans.save(self.env, on=bad)

    def test_ban_goes_through_asr_helpers_only(self):
        bans.save(self.env, on=True)
        self.asr.calls.clear()
        result = bans.ban(self.env, "callsign", "n0call-L", "1h", "ignored", "op")
        [call] = self.changes()
        self.assertEqual([Path(call[0]).name] + call[1:], ["allscan-reimagined-global-ban", "ban", "N0CALL", "1h", "--actor", "op"])
        self.assertIn("hub-c", result["message"])
        self.asr.calls.clear()
        bans.ban(self.env, "node", "2001", "permanent", "loop\x07 here", "op")
        [call] = self.changes()
        self.assertEqual(call[1:], ["ban", "--kind", "node", "--value", "2001", "--actor", "op",
                                    "--duration", "permanent", "--reason", "loop  here"])
        self.asr.calls.clear()
        bans.unban(self.env, "callsign", "N0CALL", "op")
        self.assertEqual(self.changes()[0][1:], ["unban", "N0CALL", "--actor", "op"])

    def test_bad_input_is_refused_before_any_helper_runs(self):
        bans.save(self.env, on=True)
        self.asr.calls.clear()
        for args in (("callsign", "bad value", "1h"), ("callsign", "", "1h"), ("node", "12", "1h"),
                     ("node", "1998", "1h"), ("other", "N0CALL", "1h"), ("callsign", "N0CALL", "forever"),
                     ("callsign", "N0CALL; rm", "1h")):
            with self.assertRaises(bans.BansError, msg=args):
                bans.ban(self.env, *args, "")
        self.assertEqual(self.changes(), [])

    def test_helper_failure_is_reported_in_plain_words(self):
        bans.save(self.env, on=True)
        self.asr.fail = True
        with self.assertRaisesRegex(bans.BansError, "helper broke"):
            bans.ban(self.env, "callsign", "N0CALL", "1h", "")
        self.assertIn("could not be read", bans.overview(self.env)["problem"])

    def test_web_requests_are_validated(self):
        cli = load_cli()
        self.assertFalse(cli.web(self.env, "[]")["ok"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "save", "on": True, "extra": 1}))["ok"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "wipe"}))["ok"])
        self.assertTrue(cli.web(self.env, json.dumps({"action": "save", "on": True, "actor": "op"}))["on"])
        self.assertEqual(cli.web(self.env, json.dumps({"action": "ban", "kind": "callsign", "value": "N0CALL",
                                                       "duration": "1h"}))["ok"], True)
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertIn("master", cli.web(self.env, "{}")["error"])

    @unittest.skipUnless(PHP, "php is not installed")
    def test_php_syntax(self):
        for name in ("index.php", "api.php"):
            result = subprocess.run([PHP, "-l", str(ROOT / "web" / "bans" / name)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
