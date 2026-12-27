#!/usr/bin/env python3
"""Optional M17 origin publisher and receiver. No network."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "extras" / "m17-origin"))
import common  # noqa: E402
import publish  # noqa: E402
import receive  # noqa: E402

SITE = common.settings({"origin": "1990", "bridge": "1005", "relay": "1998", "requires": ["1997"],
                        "ssh": {"host": "dashboard.example", "user": "asr-m17-origin",
                                "identityFile": "/i", "knownHostsFile": "/k"}})


def fixtures(now):
    start, end = now - 20, now - 5
    raw = {"bridgeId": "m17_1005", "updatedEpoch": now, "digitalLinked": True, "allstarLinked": True,
           "linkState": "linked", "streamId": 0, "talker": "",
           "recentTalkers": [{"callsign": "N0CALL-1", "startEpoch": start, "eventEpoch": end}]}
    cache = {"updated": now, "current": {"1998": {
        "remote_nodes": [{"node": "1990", "link": "ESTABLISHED"}, {"node": "1997", "link": "established"}],
        "current_talker": None,
        "last_talkers": [{"node": "1990", "started_epoch": start, "event_epoch": end}]}}}
    return raw, cache


class Publisher(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_root = Path(folder.name)
        self.history = self.run_root / "history.json"
        self.now = int(time.time())

    def write(self, raw, cache):
        for path, data in ((publish.state_file(SITE, self.run_root), raw),
                           (publish.cache_file(SITE, self.run_root), cache)):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
            os.chmod(path, 0o600)

    def payload(self):
        return publish.build_payload(SITE, self.now, self.run_root, self.history)

    def test_corroborated_event_is_published_remembered_and_accepted(self):
        self.write(*fixtures(self.now))
        payload = self.payload()
        self.assertEqual([e["callsign"] for e in payload["events"]], ["N0CALL"])
        receive.validate(json.dumps(payload).encode(), self.now, SITE)
        raw, cache = fixtures(self.now)
        cache["current"]["1998"]["last_talkers"] = []
        self.write(raw, cache)
        self.assertEqual([e["callsign"] for e in self.payload()["events"]], ["N0CALL"])

    def test_uncorroborated_stale_or_unlinked_publishes_nothing(self):
        raw, cache = fixtures(self.now)
        other = json.loads(json.dumps(cache))
        other["current"]["1998"]["last_talkers"][0]["node"] = "999"
        unlinked = json.loads(json.dumps(cache))
        unlinked["current"]["1998"]["remote_nodes"].pop()
        stale = dict(cache, updated=self.now - 30)
        for r, c in ((raw, other), (dict(raw, updatedEpoch=self.now - 30), cache), (raw, stale), (raw, unlinked)):
            self.history.unlink(missing_ok=True)
            self.write(r, c)
            self.assertEqual(self.payload()["events"], [])

    def test_writable_or_linked_inputs_refused(self):
        self.write(*fixtures(self.now))
        real = os.fstat

        def writable(fd):
            info = real(fd)
            return os.stat_result((info.st_mode | stat.S_IWOTH, *info[1:10]))

        with patch.object(common.os, "fstat", writable), self.assertRaises(ValueError):
            self.payload()
        link = self.run_root / "link.json"
        link.symlink_to(publish.cache_file(SITE, self.run_root))
        with self.assertRaises(OSError):
            common.read_trusted_json(link, 1024)

    def test_stream_sends_only_with_fresh_evidence_and_pins_ssh(self):
        self.write(*fixtures(self.now))
        for expected in (True, False):
            if not expected:
                publish.state_file(SITE, self.run_root).unlink()
            child = Mock()
            child.stdin = io.BytesIO()
            child.stdin.close = Mock()
            stop = threading.Event()
            child.poll.side_effect = lambda: stop.set()
            publish.stream(SITE, stop, popen=lambda *a, **k: child, run=self.run_root, history=self.history)
            self.assertEqual(bool(child.stdin.getvalue()), expected)
        argv = publish.ssh_argv(SITE["ssh"])
        for option in ("IdentitiesOnly=yes", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/k",
                       "HostKeyAlias=dashboard.example"):
            self.assertIn(option, argv)
        self.assertEqual(argv[-1], "dashboard.example")


class Receiver(unittest.TestCase):
    def payload(self, now):
        return {"schema": 1, "origin": "1990", "bridge": "1005", "relay": "1998", "generated": now, "events": []}

    def receive(self, raw, ticks, now=100):
        with tempfile.TemporaryDirectory() as folder:
            count = receive.receive(io.BytesIO(raw), SITE, Path(folder), lambda: now, iter(ticks).__next__)
            return count, json.loads((Path(folder) / receive.NAME).read_text())

    def test_one_row_and_a_stream(self):
        self.assertEqual(self.receive(json.dumps(self.payload(100)).encode(), (0,))[0], 1)
        rows = b"\n".join(json.dumps(self.payload(n)).encode() for n in (100, 101)) + b"\n"
        count, last = self.receive(rows, (0, 1), 101)
        self.assertEqual((count, last["generated"]), (2, 101))

    def test_wrong_identity_and_flood_are_rejected(self):
        with self.assertRaises(ValueError):
            self.receive(json.dumps(dict(self.payload(100), origin="1991")).encode(), (0,))
        rows = b"\n".join(json.dumps(self.payload(100)).encode() for _ in range(2)) + b"\n"
        with self.assertRaises(ValueError):
            self.receive(rows, (0, 0.01))


class Settings(unittest.TestCase):
    def test_bad_settings_refused(self):
        base = {"origin": "1990", "bridge": "1005", "relay": "1998"}
        ssh = {"host": "h", "user": "u", "identityFile": "/i", "knownHostsFile": "/k"}
        for bad in ("x", dict(base, origin="a"), dict(base, bridge="1"), dict(base, requires="1997"),
                    dict(base, ssh=dict(ssh, host="-oProxyCommand=id")), dict(base, ssh=dict(ssh, user="a b")),
                    dict(base, ssh=dict(ssh, identityFile="rel"))):
            with self.assertRaises(ValueError):
                common.settings(bad)


if __name__ == "__main__":
    unittest.main()
