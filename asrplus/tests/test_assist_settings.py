#!/usr/bin/env python3
"""ASR Assist across the network: the panel's switches and the signed settings, offline.

Covers the fixed shape of the signed `assistSettings` setting (no API key), a
node using the network's settings and getting its own back exactly, files ASR's
web user could plant, older members never being sent a setting they would
refuse, the page's helper and API, and the activity log.
Documentation node numbers only. Run: python3 asrplus/tests/test_assist_settings.py
"""
from __future__ import annotations

import http.client
import importlib.machinery
import importlib.util
import io
import json
from contextlib import redirect_stdout
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import asrplus_assist as assist  # noqa: E402
import asrplus_assist_format as wire  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_policy as policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError  # noqa: E402
from web_test_server import PHP, WebServerMixin  # noqa: E402

QUICK = wire.defaults() | {"enabled": True}
LOCAL = QUICK | {"provider": "local", "localUrl": "http://192.0.2.20:11434/v1", "model": "small",
                 "share": ["node_identity.node", "connections.node"]}
READY = {"ready": True, "on": False, "provider": "quick", "key": False, "network": False, "asr": True}


def load(relative: str, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class Setting(unittest.TestCase):
    def test_default_is_none_and_the_shape_is_fixed(self):
        self.assertIsNone(policy.DEFAULTS["assistSettings"])
        for good in (QUICK, LOCAL, None):
            self.assertEqual(policy.validate_settings({"assistSettings": good})["assistSettings"], good)
        for bad in ("on", {}, QUICK | {"apiKey": "x"}, QUICK | {"enabled": 1}, QUICK | {"provider": "other"},
                    LOCAL | {"localUrl": ""}, LOCAL | {"model": ""}, LOCAL | {"localUrl": "http://user:pw@192.0.2.1/v1"},
                    LOCAL | {"localUrl": "file:///etc/passwd"}, LOCAL | {"localUrl": "http://a b/v1"},
                    QUICK | {"cloudUrl": "http://192.0.2.9/v1"}, QUICK | {"model": "a\nb"}, QUICK | {"model": "x" * 81},
                    QUICK | {"share": ["node_identity.secret"]}, QUICK | {"share": "all"}, QUICK | {"share": [1]}):
            with self.assertRaises(IntegrityError, msg=repr(bad)[:80]):
                policy.validate_settings({"assistSettings": bad})

    def test_share_list_is_the_same_as_asr(self):
        source = (ROOT.parent / "server/asr-api.php").read_text(encoding="utf-8")
        tools = source.split("const ASR_ASSISTANT_TOOLS = [", 1)[1].split("\n];", 1)[0]
        keys = [f"{tool}.{field}" for tool, fields in re.findall(r"^    '(\w+)' => \[(.*)\],$", tools, re.M)
                for field, kind in re.findall(r"'(\w+)' => \['\w+', '(\w+)'\]", fields) if kind != "secret"]
        self.assertEqual(tuple(keys), wire.SHARE_KEYS)
        labels = source.split("const ASR_ASSISTANT_ITEM_LABELS = [", 1)[1].split("\n];", 1)[0].replace("\\'", "'")
        for _key, group, label in wire.SHARE_ITEMS:
            self.assertIn(f"['{group}', [", labels)
            self.assertIn(f"=> '{label}'", labels)

    def test_reported_facts_are_bounded(self):
        self.assertEqual(wire.clean_facts(READY | {"evil": "x", "provider": ["a"]}), READY)
        for old in (None, {}, "x", {"ready": 1}, {"ready": False}):
            self.assertIsNone(wire.clean_facts(old))


class Node(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name) / "asr"
        self.folder.mkdir()
        self.file = self.folder / "assistant.json"
        self.keep = Path(self.temp.name) / "keep/assist-own.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_network_settings_then_own_ones_back_exactly(self):
        own = {"enabled": False, "provider": "cloud", "cloudUrl": "https://example.com/v1?x=1", "later": [1]}
        self.file.write_text(json.dumps(own))
        self.assertTrue(assist.apply_node(self.folder, self.keep, LOCAL)["ok"])
        self.assertEqual(json.loads(self.file.read_text()), LOCAL)
        self.assertEqual(oct(self.file.stat().st_mode & 0o777), "0o660")
        self.assertEqual(oct(self.keep.stat().st_mode & 0o777), "0o600")
        assist.apply_node(self.folder, self.keep, QUICK)  # a second change keeps the first kept copy
        self.assertTrue(assist.apply_node(self.folder, self.keep, None)["ok"])
        self.assertEqual(json.loads(self.file.read_text()), own)
        self.assertFalse(self.keep.exists())

    def test_a_node_with_no_settings_goes_back_to_none(self):
        assist.apply_node(self.folder, self.keep, QUICK)
        self.assertTrue(assist.read_asr(self.folder)["enabled"])
        assist.apply_node(self.folder, self.keep, None)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_off_without_a_kept_copy_touches_nothing(self):
        self.file.write_text("{}")
        before = self.file.stat().st_mtime_ns
        self.assertTrue(assist.apply_node(self.folder, self.keep, None)["ok"])
        self.assertEqual(self.file.stat().st_mtime_ns, before)

    def test_a_planted_link_is_never_followed(self):
        secret = Path(self.temp.name) / "secret.json"
        secret.write_text(json.dumps({"password": "do-not-copy"}))
        for plant in (lambda: self.file.symlink_to(secret), lambda: os.link(secret, self.file)):
            plant()
            assist.apply_node(self.folder, self.keep, QUICK)
            self.assertNotIn("do-not-copy", self.keep.read_text())
            assist.apply_node(self.folder, self.keep, None)
            self.assertFalse(self.file.exists())
            self.assertIn("do-not-copy", secret.read_text())

    def test_the_key_is_reported_as_saved_but_never_read(self):
        (self.folder / "assistant-key.json").write_text('{"apiKey":"sk-test-123"}')
        api = Path(self.temp.name) / "asr-api.php"
        api.write_text("<?php const ASR_ASSISTANT_STATE = 1;")
        report = assist.facts(self.folder, self.keep, api)
        self.assertEqual((report["key"], report["asr"], report["ready"]), (True, True, True))
        self.assertNotIn("sk-test", json.dumps(report))
        self.assertIsNone(assist.facts(self.folder, self.keep, None)["asr"])
        api.write_text("<?php")
        self.assertFalse(assist.facts(self.folder, self.keep, api)["asr"])

    def test_the_agent_applies_reports_and_undoes(self):
        agent = load("member/asrplus-agent", "asrplus_agent_assist")
        config = {"asrConfigFolder": str(self.folder), "assistKeep": str(self.keep)}
        for wanted, enabled in ((QUICK, True), (None, False)):
            with mock.patch.object(agent, "active_policy", lambda _c, w=wanted: {"settings": {"assistSettings": w}}), \
                    mock.patch.object(agent, "runtime", lambda _c: agent.asrplus_runtime.NATIVE):
                self.assertTrue(agent.assist_apply(config)["ok"])
                self.assertEqual(agent.assist_facts(config)["assist"]["on"], enabled)
        endpoint = (ROOT / "controller/asrplus-remote-endpoint").read_text(encoding="utf-8")
        self.assertIn('facts["assist"] = assist', endpoint)

    def test_a_docker_node_uses_asrs_config_volume(self):
        agent = load("member/asrplus-agent", "asrplus_agent_assist_docker")
        docker = agent.asrplus_runtime.Runtime(True, "web", "ast", self.folder)
        with mock.patch.object(agent, "runtime", lambda _c: docker):
            folder, _keep, api = agent.assist_paths({})
        self.assertEqual((folder, api), (self.folder, None))


class Master(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
            {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12"}]}))
        keys = self.root / "etc/asrplus/keys"
        keys.mkdir(parents=True)
        hubs = {}
        for hub in ("hub-b", "hub-c"):
            (keys / f"{hub}.key").write_text(("ab" * 32) + "\n")
            (keys / f"{hub}.key").chmod(0o600)
            hubs[hub] = {"keyFile": str(keys / f"{hub}.key"), "keyId": f"{hub}-1", "mode": "required"}
        (self.root / "etc/asrplus/command-integrity.json").write_text(json.dumps({"hubs": hubs}))
        (self.root / capacity.ROLE).write_text("controller\n")
        self.env = capnet.Env(self.root)
        self.env.remote_status.mkdir(parents=True, exist_ok=True)
        self.report("hub-b", READY)
        self.report("hub-c", READY)
        self.all = ["hub-a", "hub-b", "hub-c"]
        self.own = self.root / "etc/allscan-reimagined/assistant.json"

    def tearDown(self):
        self.temp.cleanup()

    def report(self, hub, facts):
        (self.env.remote_status / f"{hub}.json").write_text(json.dumps(
            {"generated_epoch": int(time.time())} | ({"assist": facts} if facts else {})))

    def sent(self, hub):
        return store.read(hub, self.env.policy).get("settings", {}).get("assistSettings", "unset")

    def test_off_by_default_and_a_draft_sends_nothing(self):
        view = assist.overview(self.env)
        self.assertFalse(view["nodesOn"])
        self.assertEqual(view["panel"], {"on": True, "links": True, "bridges": True, "bans": True,
                                         "schedules": True, "allNodes": False})
        self.assertFalse(view["settings"]["enabled"])
        assist.save_nodes(self.env, on=False, settings=LOCAL, chosen=self.all)
        self.assertEqual([self.sent("hub-b"), self.sent("hub-c")], ["unset", "unset"])
        self.assertFalse(self.own.exists())
        self.assertEqual(assist.overview(self.env)["settings"], LOCAL)

    def test_on_signs_the_chosen_nodes_and_off_undoes(self):
        view = assist.save_nodes(self.env, on=True, settings=LOCAL, chosen=self.all, actor="op")
        self.assertEqual([self.sent("hub-b"), self.sent("hub-c")], [LOCAL, LOCAL])
        self.assertEqual(json.loads(self.own.read_text()), LOCAL)
        self.assertEqual([row["sent"] for row in view["nodes"]], [True, True, True])
        revision = store.read("hub-b", self.env.policy)["revision"]
        assist.save_nodes(self.env, on=True, settings=LOCAL, chosen=["hub-b"])  # untick two nodes
        self.assertEqual(store.read("hub-b", self.env.policy)["revision"], revision)
        self.assertIsNone(self.sent("hub-c"))
        self.assertFalse(self.own.exists())
        assist.save_nodes(self.env, on=False, settings=LOCAL, chosen=["hub-b"])
        self.assertIsNone(self.sent("hub-b"))

    def test_an_older_member_is_never_sent_a_setting_it_would_refuse(self):
        self.report("hub-c", None)
        view = assist.save_nodes(self.env, on=True, settings=QUICK, chosen=self.all)
        self.assertEqual((self.sent("hub-b"), self.sent("hub-c")), (QUICK, "unset"))
        self.assertIn("Not sent to: Hub C", view["message"])
        self.report("hub-c", READY)
        assist.save_nodes(self.env, on=True, settings=QUICK, chosen=self.all)
        self.assertEqual(self.sent("hub-c"), QUICK)

    def test_every_node_ticked_means_new_nodes_too(self):
        assist.save_nodes(self.env, on=False, settings=QUICK, chosen=self.all)
        self.assertIsNone(assist.load(self.env)["nodes"]["chosen"])

    def test_panel_choices_reach_the_dashboard_file(self):
        choices = dict(assist.PANEL_SWITCHES) | {"allNodes": True, "bans": False}
        assist.save_panel(self.env, choices, "op")
        self.assertEqual(json.loads((self.root / assist.PANEL).read_text()), {"schema": 1} | choices)
        self.assertEqual(assist.overview(self.env)["panel"], choices)
        assist.save_nodes(self.env, on=False, settings=QUICK, chosen=self.all)
        self.assertEqual(assist.overview(self.env)["panel"], choices)
        for bad in (None, {}, choices | {"x": True}, choices | {"on": 1}):
            with self.assertRaises(assist.AssistError):
                assist.save_panel(self.env, bad)

    def test_bad_input_is_refused(self):
        for on, settings, chosen in ((1, QUICK, self.all), (True, {}, self.all), (True, QUICK, []),
                                     (True, QUICK, ["nobody"]), (True, QUICK, "hub-b"), (True, QUICK, [1])):
            with self.assertRaises(assist.AssistError):
                assist.save_nodes(self.env, on=on, settings=settings, chosen=chosen)
        self.assertFalse((self.root / assist.SETTINGS).exists())

    def test_helper_refuses_members_and_logs_the_press(self):
        import asrplus_activity as activity
        cli = load("setup/asrplus-assist", "asrplus_assist_cli")
        self.assertFalse(cli.web(self.env, json.dumps({"action": "save-nodes", "apiKey": "x"}))["ok"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "drop"}))["ok"])
        for request in ({"action": "overview", "actor": "op"},
                        {"action": "save-nodes", "on": True, "settings": QUICK, "chosen": self.all, "actor": "op"}):
            with mock.patch.object(cli.network, "Env", lambda: self.env), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(request))), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--web"]), 0)
        (row,) = activity.read(self.root / "var/lib/asrplus/activity/activity.jsonl")
        self.assertEqual((row["account"], row["page"], row["summary"], row["outcome"]),
                         ("op", "assist", "Set ASR Assist on 3 nodes", "done"))
        with mock.patch.object(cli.network, "Env", lambda: self.env), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["off"]), 0)
        self.assertIn("Set by the master on the nodes: no", out.getvalue())
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertIn("master", cli.web(self.env, "{}")["error"])


@unittest.skipUnless(PHP, "php is not installed")
class Page(WebServerMixin, unittest.TestCase):
    @classmethod
    def extra_env(cls):
        cls.log = cls.tmp / "assist-request.json"
        helper = cls.tmp / "asrplus-assist"
        helper.write_text("#!/usr/bin/env python3\nimport json, sys\n"
                          f"open({str(cls.log)!r}, 'w').write(json.dumps([sys.argv[1:], json.loads(sys.stdin.read())]))\n"
                          "print(json.dumps({'ok': True}))\n")
        helper.chmod(0o755)
        cls.panel = cls.tmp / "panel.json"
        return {"ASRPLUS_ASSIST_HELPER": str(helper), "ASRPLUS_CONTROL_NO_SUDO": "1", "ASRPLUS_ASSIST_PANEL": str(cls.panel)}

    def post(self, body, user="admin", origin=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/assist/api.php", body=json.dumps(body), headers={
            "Host": f"127.0.0.1:{self.port}", "Origin": origin or f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/json", "X-ASRPlus-Requested-With": "control"}
            | ({"Cookie": f"stub_user={user}"} if user else {}))
        response = connection.getresponse()
        response.read()
        connection.close()
        return response.status

    def test_administrators_only_same_site_only_known_fields_only(self):
        good = {"action": "save-panel", "panel": {"on": True}}
        self.assertEqual(self.post(good), 200)
        self.assertEqual(json.loads(self.log.read_text()), [["--web"], good | {"actor": "testeradmin"}])
        self.log.unlink()
        self.assertEqual([self.post(good, None), self.post(good, "modify"), self.post(good, origin="https://example.invalid")], [403] * 3)
        for bad in ({"action": "save-panel", "settings": {}}, {"action": "save-nodes", "panel": {}}, {"action": "drop"},
                    {"action": ["save-panel"]}, {"action": "save-panel", "actor": "root"}, []):
            self.assertEqual(self.post(bad), 400, bad)
        self.assertFalse(self.log.exists())

    def test_dashboard_carries_the_choices(self):
        def choices():
            page = self.request("/index.php")[1]
            return json.loads(re.search(r'id="asr-assist-place" data-panel="([^"]*)"', page)[1].replace("&quot;", '"'))
        self.assertEqual(choices(), assist.PANEL_SWITCHES)
        self.panel.write_text(json.dumps({"schema": 1} | {name: True for name in assist.PANEL_SWITCHES}))
        self.assertTrue(choices()["allNodes"])
        self.panel.write_text("damaged")  # never switches anything back on
        self.assertFalse(any(choices().values()))
        self.panel.unlink()


if __name__ == "__main__":
    unittest.main()
