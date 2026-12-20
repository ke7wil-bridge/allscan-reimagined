#!/usr/bin/env python3
"""ASRPlus shared custom DTMF buttons (off by default), offline.

Covers the signed `sharedDtmf` setting, the master's switch and list, a node
writing exactly the shared list into ASR's settings database and putting its
own back when sharing is off, untouched nodes staying untouched, refusal of
bad input, and the activity log. Documentation node numbers only.
Run: python3 asrplus/tests/test_dtmf.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_dtmf as dtmf  # noqa: E402
import asrplus_policy as policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError  # noqa: E402

LIST = [{"label": "Net time", "command": "*81"}, {"label": "Parrot", "command": "*3#2000"}]


def load(relative: str, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def make_asr_db(path: Path, buttons: str | None = None, show: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE cfg (cfg_id INTEGER PRIMARY KEY, val TEXT, updated INTEGER)")
    db.execute("INSERT INTO cfg VALUES (7, '1999', 1)")
    if buttons is not None:
        db.execute("INSERT INTO cfg VALUES (12, ?, 1)", (buttons,))
    if show is not None:
        db.execute("INSERT INTO cfg VALUES (15, ?, 1)", (show,))
    db.commit()
    db.close()


def asr_rows(path: Path) -> dict:
    db = sqlite3.connect(path)
    rows = dict(db.execute("SELECT cfg_id, val FROM cfg"))
    db.close()
    return rows


class Setting(unittest.TestCase):
    def test_default_is_none_and_list_is_checked(self):
        self.assertIsNone(policy.DEFAULTS["sharedDtmf"])
        self.assertEqual(policy.validate_settings({"sharedDtmf": LIST})["sharedDtmf"], LIST)
        self.assertIsNone(policy.validate_settings({"sharedDtmf": None})["sharedDtmf"])
        for bad in ("*81", [{"label": "x", "command": "81"}], [{"label": "a,b", "command": "*1"}],
                    [{"label": "x", "command": "*1", "extra": 1}], [{"label": " x", "command": "*1"}],
                    [{"label": "x", "command": "*1;rm"}], [{"label": "", "command": "*1"}],
                    [{"label": "x", "command": "*1"}] * 25):
            with self.assertRaises(IntegrityError, msg=repr(bad)[:60]):
                policy.validate_settings({"sharedDtmf": bad})


class Node(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "allscan.db"
        self.keep = Path(self.temp.name) / "keep/dtmf-own.json"

    def tearDown(self):
        self.temp.cleanup()

    def test_shared_list_replaces_own_and_off_puts_it_back(self):
        make_asr_db(self.db, "Mine *99,*55", "0")
        before = asr_rows(self.db)
        self.assertTrue(dtmf.apply_node(self.db, self.keep, LIST)["ok"])
        rows = asr_rows(self.db)
        self.assertEqual(rows[12], "Net time *81,Parrot *3#2000")
        self.assertNotIn(15, rows)  # ASR's default: buttons shown
        self.assertEqual(oct(self.keep.stat().st_mode & 0o777), "0o600")
        # A second shared list must not overwrite the node's own kept list.
        self.assertTrue(dtmf.apply_node(self.db, self.keep, LIST[:1])["ok"])
        self.assertEqual(asr_rows(self.db)[12], "Net time *81")
        self.assertTrue(dtmf.apply_node(self.db, self.keep, None)["ok"])
        self.assertEqual(asr_rows(self.db), before)
        self.assertFalse(self.keep.exists())

    def test_node_with_no_own_buttons_returns_to_none(self):
        make_asr_db(self.db)
        dtmf.apply_node(self.db, self.keep, LIST)
        dtmf.apply_node(self.db, self.keep, None)
        self.assertEqual(asr_rows(self.db), {7: "1999"})

    def test_off_without_a_kept_list_touches_nothing(self):
        make_asr_db(self.db, "Mine *99")
        result = dtmf.apply_node(self.db, self.keep, None)
        self.assertEqual((result["ok"], asr_rows(self.db)[12]), (True, "Mine *99"))

    def test_missing_database_is_reported_not_raised(self):
        self.assertFalse(dtmf.apply_node(self.db, self.keep, LIST)["ok"])
        self.assertIsNone(dtmf.read_asr(self.db))

    def test_read_asr_decodes_like_asr(self):
        make_asr_db(self.db, "Net time *81,*55,junk")
        self.assertEqual(dtmf.read_asr(self.db), [{"label": "Net time", "command": "*81"},
                                                  {"label": "*55", "command": "*55"}])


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
        make_asr_db(self.root / dtmf.ASR_DB, "Mine *99")
        self.env = capnet.Env(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def shared(self, hub: str):
        return store.read(hub, self.env.policy).get("settings", {}).get("sharedDtmf", "unset")

    def test_off_by_default_nothing_sent_and_own_buttons_offered(self):
        view = dtmf.overview(self.env)
        self.assertEqual((view["on"], view["commands"], view["most"]), (False, [], 24))
        self.assertEqual(view["thisNode"], [{"label": "Mine", "command": "*99"}])
        dtmf.save(self.env, on=False, commands=LIST)  # saving a draft while off sends nothing
        self.assertEqual([self.shared("hub-b"), self.shared("hub-c")], ["unset", "unset"])
        self.assertEqual(asr_rows(self.root / dtmf.ASR_DB)[12], "Mine *99")

    def test_on_signs_each_member_and_applies_here_then_off_undoes(self):
        view = dtmf.save(self.env, on=True, commands=LIST, actor="op")
        self.assertTrue(view["on"])
        self.assertEqual([self.shared("hub-b"), self.shared("hub-c")], [LIST, LIST])
        self.assertEqual(asr_rows(self.root / dtmf.ASR_DB)[12], "Net time *81,Parrot *3#2000")
        self.assertEqual(view["thisNode"], [{"label": "Mine", "command": "*99"}])
        revision = store.read("hub-b", self.env.policy)["revision"]
        dtmf.save(self.env, on=True, commands=LIST)  # unchanged: no new revision
        self.assertEqual(store.read("hub-b", self.env.policy)["revision"], revision)
        dtmf.save(self.env, on=False, commands=LIST)
        self.assertEqual([self.shared("hub-b"), self.shared("hub-c")], [None, None])
        self.assertEqual(asr_rows(self.root / dtmf.ASR_DB)[12], "Mine *99")
        self.assertEqual(dtmf.overview(self.env)["commands"], LIST)

    def test_bad_input_is_refused(self):
        for on, commands in ((None, LIST), ("yes", LIST), (True, []), (True, "x"),
                             (True, [{"label": "x", "command": "81"}]), (True, [{"label": "x,y", "command": "*1"}]),
                             (True, [{"label": "x", "command": "*1"}] * 25)):
            with self.assertRaises(dtmf.DtmfError):
                dtmf.save(self.env, on=on, commands=commands)
        self.assertFalse((self.root / dtmf.SETTINGS).exists())

    def test_web_refuses_on_a_member_and_unknown_keys(self):
        cli = load("setup/asrplus-dtmf", "asrplus_dtmf_cli")
        self.assertFalse(cli.web(self.env, json.dumps({"action": "save", "evil": 1}))["ok"])
        self.assertFalse(cli.web(self.env, json.dumps({"action": "drop"}))["ok"])
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertIn("master", cli.web(self.env, "{}")["error"])

    def test_page_press_goes_in_the_activity_log(self):
        import asrplus_activity as activity
        cli = load("setup/asrplus-dtmf", "asrplus_dtmf_cli2")
        for request in ({"action": "overview", "actor": "op"},
                        {"action": "save", "on": True, "commands": LIST, "actor": "op"}):
            with mock.patch.object(cli.network, "Env", lambda: self.env), \
                    mock.patch.object(sys, "stdin", io.StringIO(json.dumps(request))), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["--web"]), 0)
        (row,) = activity.read(self.root / "var/lib/asrplus/activity/activity.jsonl")
        self.assertEqual((row["account"], row["page"], row["summary"], row["outcome"]),
                         ("op", "dtmf", "Share 2 DTMF buttons with every node", "done"))


class Agent(unittest.TestCase):
    def test_member_applies_signed_list_and_untouched_node_stays_untouched(self):
        agent = load("member/asrplus-agent", "asrplus_agent_dtmf")
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "allscan.db"
            make_asr_db(db, "Mine *99")
            config = {"asrDatabase": str(db), "dtmfKeep": str(Path(temp) / "keep.json")}
            settings = dict(policy.DEFAULTS)
            with mock.patch.object(agent, "active_policy", lambda _c: {"settings": settings}):
                self.assertTrue(agent.dtmf_apply(config)["ok"])
                self.assertEqual(asr_rows(db)[12], "Mine *99")
                settings["sharedDtmf"] = LIST
                self.assertTrue(agent.dtmf_apply(config)["ok"])
                self.assertEqual(asr_rows(db)[12], "Net time *81,Parrot *3#2000")
                settings["sharedDtmf"] = None
                agent.dtmf_apply(config)
                self.assertEqual(asr_rows(db)[12], "Mine *99")


if __name__ == "__main__":
    unittest.main()
