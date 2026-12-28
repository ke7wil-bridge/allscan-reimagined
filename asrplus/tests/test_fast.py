#!/usr/bin/env python3
"""ASRPlus live updates (on by default), offline.

Covers: on by default and the switch, the member's feed (changes, heartbeat,
unavailable when stale), one feed at a time, the master's checks of each frame
(identity, order, clock skew, cleaning), what the dashboard collector accepts,
the collector pointing members at the feed file, and the CLI/web entry.
Documentation node numbers only. Run: python3 asrplus/tests/test_fast.py
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_fast as fast  # noqa: E402
import asrplus_network  # noqa: E402

NOW = 2_000_000_000
NODE = "1998"


def load(name, relative):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ENDPOINT = load("asrplus_endpoint_fast_test", "controller/asrplus-remote-endpoint")
COLLECTOR = load("asrplus_status_fast_test", "controller/asrplus-status")
AGENT = load("asrplus_agent_fast_test", "member/asrplus-agent")
CLI = load("asrplus_fast_cli_test", "setup/asrplus-fast")


def watcher(**changes):
    return {"healthy": True, "talker_authority": "asr", "updated_epoch": NOW, "talker_source_epoch": NOW,
            "current_talker": {"node": "2001", "callsign": "N0CALL", "info": "N0CALL", "started_epoch": NOW - 3},
            "last_talkers": [{"node": "2002", "info": "N1TEST", "event_epoch": NOW - 20, "duration": 4}],
            "talker_sequence": 7} | changes


def line(snapshot=None, node=NODE, **changes):
    snap = snapshot if snapshot is not None else {k: v for k, v in watcher().items() if k in fast.SNAPSHOT_KEYS}
    return json.dumps({"schema": 1, "node": node, "observed_epoch_ms": NOW * 1000, "snapshot": snap} | changes)


class Clock:
    def __init__(self, start=float(NOW)):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Fast(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
            {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": NODE, "label": "Hub B", "address": "192.0.2.11"}]}))
        (self.root / capacity.ROLE).parent.mkdir(parents=True, exist_ok=True)
        (self.root / capacity.ROLE).write_text("controller\n")
        self.clock = Clock()
        self.env = capnet.Env(self.root, clock=self.clock)

    def tearDown(self):
        self.temp.cleanup()

    # switch
    def test_on_by_default_then_off_and_on(self):
        self.assertTrue(fast.overview(self.env)["on"])
        self.assertTrue(fast.is_on(self.root / "missing.json"))
        (self.root / "bad.json").write_text("not json")
        self.assertFalse(fast.is_on(self.root / "bad.json"))
        self.assertTrue(fast.save(self.env, on=True, actor="op")["on"])
        self.assertTrue(fast.enabled(self.env))
        self.assertEqual(json.loads((self.root / fast.SETTINGS).read_text())["changedBy"], "op")
        self.assertFalse(fast.save(self.env, on=False)["on"])
        self.assertFalse(fast.overview(self.env)["on"])  # the operator's choice stays
        with self.assertRaises(fast.FastError):
            fast.save(self.env, on="yes")

    def test_overview_shows_which_nodes_are_live(self):
        fast.save(self.env, on=True)
        folder = self.root / "var/lib/asrplus/fast-talkers"
        folder.mkdir(parents=True)
        (folder / "hub-b.json").write_text(json.dumps({"observed_epoch_ms": NOW * 1000 - 1000}))
        self.assertEqual(fast.overview(self.env)["nodes"], [{"id": "hub-b", "name": "Hub B", "live": True}])
        (folder / "hub-b.json").write_text(json.dumps({"observed_epoch_ms": (NOW - 60) * 1000}))
        self.assertFalse(fast.overview(self.env)["nodes"][0]["live"])

    # member feed
    def test_snapshot_frame_stale_or_unhealthy_is_unavailable(self):
        ok = fast.snapshot_frame(watcher(), NODE, NOW * 1000)
        self.assertEqual(ok["snapshot"]["talker_authority"], "asr")
        self.assertEqual(ok["snapshot"]["current_talker"]["info"], "N0CALL")
        for bad in (None, [], watcher(healthy=False), watcher(talker_authority="unknown"),
                    watcher(updated_epoch=NOW - 60), watcher(current_talker="x"), watcher(last_talkers=None)):
            self.assertEqual(fast.snapshot_frame(bad, NODE, NOW * 1000)["snapshot"], {"talker_authority": "unavailable"})

    def test_stream_sends_changes_at_once_and_a_heartbeat(self):
        path = self.root / "talkers.json"
        path.write_text(json.dumps(watcher()))
        lines = []
        steps = {"n": 0}

        def sleep(seconds):
            steps["n"] += 1
            self.clock.sleep(seconds)
            if steps["n"] == 3:  # a talker change shows up on the very next look
                path.write_text(json.dumps(watcher(current_talker={}, talker_sequence=8, updated_epoch=NOW)))

        for item in fast.stream(path, NODE, clock=self.clock, sleep=sleep, seconds=2.55):
            lines.append((round(self.clock.now - NOW, 1), json.loads(item)))
        times = [t for t, _ in lines]
        self.assertEqual(times[0], 0.0)
        self.assertIn(0.3, times)  # the change, not waiting for the one-second heartbeat
        self.assertEqual(lines[1][1]["snapshot"]["current_talker"], {})
        self.assertTrue(any(t >= 1.0 for t in times[2:]))  # and still a heartbeat after that
        self.assertLessEqual(len(lines), 5)

    def test_stream_reports_unavailable_when_the_file_goes_away(self):
        out = list(fast.stream(self.root / "none.json", NODE, clock=self.clock, sleep=self.clock.sleep, seconds=0.5))
        self.assertEqual(json.loads(out[0])["snapshot"], {"talker_authority": "unavailable"})

    def test_member_allows_one_feed_at_a_time(self):
        (self.root / "talkers.json").write_text(json.dumps(watcher(updated_epoch=int(__import__("time").time()))))
        config = {"node": NODE, "talkerStatus": str(self.root / "talkers.json"),
                  "fastStreamLock": str(self.root / "fast.lock")}
        with (self.root / "fast.lock").open("a") as held:
            __import__("fcntl").flock(held, __import__("fcntl").LOCK_EX)
            out = io.StringIO()
            self.assertEqual(AGENT.talkers_stream(config, out), 1)
            self.assertIn("already open", out.getvalue())

    def test_link_signature_ignores_clocks_and_counters(self):
        cache = self.root / "astapi.json"

        def write(rows):
            cache.write_text(json.dumps({"current": {NODE: {"remote_nodes": rows}}}))
        write([{"node": "2001", "direction": "OUT", "mode": "T", "elapsed": "00:00:01"}])
        first = fast.link_signature(cache, NODE)
        write([{"node": "2001", "direction": "OUT", "mode": "T", "elapsed": "00:09:59"}])
        self.assertEqual(fast.link_signature(cache, NODE), first)
        write([{"node": "2001", "direction": "OUT", "mode": "T"}, {"node": "2002", "direction": "IN", "mode": "T"}])
        self.assertNotEqual(fast.link_signature(cache, NODE), first)
        self.assertEqual(fast.link_signature(self.root / "none.json", NODE), "")

    def test_stream_sends_a_full_status_when_links_change_and_not_before(self):
        path = self.root / "talkers.json"
        path.write_text(json.dumps(watcher()))
        links = {"now": "a"}
        built = []

        def status():
            built.append(links["now"])
            if links["now"] == "boom":
                raise RuntimeError("asterisk down")
            return {"hub": "hub-b", "connections": [links["now"]]}
        steps = {"n": 0}

        def sleep(seconds):
            steps["n"] += 1
            self.clock.sleep(seconds)
            links["now"] = {4: "b", 12: "boom", 20: "c"}.get(steps["n"], links["now"])
        class Inline:
            """Runs the status build right away, so the fake clock never races a real thread."""
            def __init__(self, target, **kwargs):
                self.target = target

            def start(self):
                self.target()

            def is_alive(self):
                return False
        with mock.patch.object(fast.threading, "Thread", Inline):
            out = [json.loads(x) for x in fast.stream(path, NODE, clock=self.clock, sleep=sleep, seconds=3.0,
                                                      links=lambda: links["now"], status=status)]
        statuses = [x for x in out if x.get("kind") == "status"]
        self.assertEqual([x["status"]["connections"] for x in statuses], [["b"], ["c"]])  # not at start; failure skipped
        self.assertTrue(all(x["node"] == NODE for x in statuses))
        # talker frames keep flowing the whole time
        self.assertGreaterEqual(len([x for x in out if "snapshot" in x]), 3)

    def test_a_link_command_makes_the_feed_send_fresh_statuses_until_it_settles(self):
        event = self.root / "link-event"
        self.assertEqual(fast.link_burst(event, NOW), "")  # no command yet
        event.touch()
        __import__("os").utime(event, (NOW, NOW))
        seen = [fast.link_burst(event, NOW + step / 10) for step in range(0, 80)]
        self.assertEqual(len(set(seen[:50])), 25)  # a new status five times a second for five seconds
        self.assertEqual(set(seen[50:]), {""})     # then quiet

    def test_statuses_follow_faster_only_right_after_a_link_command(self):
        class Inline:
            def __init__(self, target, **kwargs):
                self.start = target

            def is_alive(self):
                return False
        for hurry, least, most in ((True, 6, 11), (False, 3, 5)):
            clock = Clock()
            with mock.patch.object(fast.threading, "Thread", Inline):
                out = [json.loads(x) for x in fast.stream(
                    self.root / "none.json", NODE, clock=clock, sleep=clock.sleep, seconds=2.0,
                    links=lambda: str(clock.now), status=lambda: {}, hurry=lambda: hurry)]
            sent = len([x for x in out if x.get("kind") == "status"])
            self.assertTrue(least <= sent <= most, sent)

    def test_docker_links_come_from_the_watcher_file(self):
        local = {"remote_nodes": [{"node": "2001", "direction": "OUT", "mode": "T"}]}
        path = self.root / "talkers.json"
        path.write_text(json.dumps(watcher(links=fast.links_of(local))))
        self.assertEqual(fast.watcher_links(path), fast.links_of(local))
        self.assertNotIn("links", fast.snapshot_frame(json.loads(path.read_text()), NODE, NOW * 1000)["snapshot"])
        self.assertEqual(fast.watcher_links(self.root / "none.json"), "")

    def follow(self, config, change, follower=None):
        """Run the real watcher, make one change, and time how soon its file shows it."""
        import threading
        import time
        stop = threading.Event()
        real = AGENT.modified

        def modified(path):
            if stop.is_set():
                raise SystemExit
            return real(path)
        patches = [mock.patch.object(AGENT, "modified", modified)]
        if follower:
            docker = type("Docker", (), {"docker": True, "web_follow_argv": lambda *a: follower,
                                         "read_text": lambda *a: None})()
            patches.append(mock.patch.object(AGENT, "runtime", lambda config: docker))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        worker = threading.Thread(target=AGENT.watch_talkers, args=(config,), daemon=True)
        worker.start()
        try:
            for step, wanted in ((None, "2001"), (change, "2002")):
                began = time.monotonic()
                if step:
                    step()
                while wanted not in fast.watcher_links(Path(config["talkerStatus"])):
                    self.assertLess(time.monotonic() - began, 5, "the watcher never showed the link")
                    time.sleep(0.01)
            return time.monotonic() - began
        finally:
            stop.set()
            worker.join(5)

    def cache_writer(self):
        import time
        cache = self.root / "astapi.json"

        def write(node):
            fresh = self.root / "astapi.new"
            fresh.write_text(json.dumps({"updated": time.time(), "current": {NODE: {
                "remote_nodes": [{"node": node, "direction": "OUT", "mode": "T"}]}}}))
            fresh.replace(cache)
        write("2001")
        return cache, write

    def test_the_watcher_follows_a_link_change_at_once(self):
        cache, write = self.cache_writer()
        config = {"node": NODE, "eventPublishMode": "masterhub-pull", "authoritativeTalkerCache": str(cache),
                  "talkerStatus": str(self.root / "talkers.json"), "talkerEvent": str(self.root / "event")}
        self.assertLess(self.follow(config, lambda: write("2002")), 0.4)

    @unittest.skipUnless(shutil.which("php"), "needs php")
    def test_the_watcher_follows_a_docker_node_just_as_fast(self):
        import asrplus_runtime
        cache, write = self.cache_writer()
        config = {"node": NODE, "eventPublishMode": "masterhub-pull",
                  "talkerStatus": str(self.root / "talkers.json"), "talkerEvent": str(self.root / "event")}
        follower = ["php", "-r", asrplus_runtime.FOLLOW_PHP.replace("+60", "+3"), "--", str(cache)]
        self.assertLess(self.follow(config, lambda: write("2002"), follower), 0.6)

    def test_a_slow_status_build_never_stalls_the_talker_heartbeat(self):
        import time
        path = self.root / "talkers.json"
        links = {"now": "a"}

        def status():
            time.sleep(1.2)  # e.g. Asterisk answering slowly
            return {"connections": [links["now"]]}
        stamps = []
        steps = {"n": 0}

        def sleep(seconds):
            steps["n"] += 1
            time.sleep(seconds)
            if steps["n"] == 3:
                links["now"] = "b"
        for item in fast.stream(path, NODE, seconds=3.0, sleep=sleep, links=lambda: links["now"], status=status):
            stamps.append((round(time.time(), 1), json.loads(item).get("kind", "talkers")))
        talker_times = [t for t, kind in stamps if kind == "talkers"]
        gaps = [b - a for a, b in zip(talker_times, talker_times[1:])]
        self.assertLessEqual(max(gaps), 1.3)  # still at least one frame a second while the build ran
        self.assertEqual([kind for _, kind in stamps].count("status"), 1)

    def test_a_node_can_refuse_the_feed(self):
        marker = self.root / "no-fast-feed"
        marker.write_text("")
        out = io.StringIO()
        config = {"node": NODE, "fastRefuseMarker": str(marker), "talkerStatus": str(self.root / "t.json"),
                  "fastStreamLock": str(self.root / "l.lock")}
        self.assertEqual(AGENT.talkers_stream(config, out), 1)
        self.assertIn("does not send", out.getvalue())

    def test_a_feed_that_keeps_failing_backs_off(self):
        waits = []

        class Stop:
            n = 0

            def is_set(self):
                return self.n >= 6

            def wait(self, seconds):
                waits.append(seconds)
                self.n += 1
        saved = (ENDPOINT.fast_stream_once, fast.is_on)
        ENDPOINT.fast_stream_once = lambda definition, stop: None  # drops at once
        fast.is_on = lambda path=None: True
        try:
            ENDPOINT.fast_loop(type("D", (), {"id": "hub-b", "node": NODE})(), Stop())
        finally:
            ENDPOINT.fast_stream_once, fast.is_on = saved
        self.assertEqual(waits, [4.0, 8.0, 16.0, 32.0, 60.0, 60.0])

    def test_lines_that_arrive_together_are_all_read_at_once(self):
        source, sink = os.pipe()
        self.addCleanup(os.close, source)
        lines = ENDPOINT.feed_lines(source, 0.3, 100)
        os.write(sink, b"one\ntwo\nthr")
        began = time.monotonic()
        self.assertEqual([next(lines), next(lines)], ["one\n", "two\n"])
        self.assertLess(time.monotonic() - began, 0.2)  # the second did not wait for more to arrive
        os.write(sink, b"ee\n")
        self.assertEqual(next(lines), "three\n")
        self.assertEqual(list(lines), [])  # stalled
        for text in (b"x" * 101, b"x" * 101 + b"\n"):
            source2, sink2 = os.pipe()
            os.write(sink2, text)
            self.assertEqual(list(ENDPOINT.feed_lines(source2, 0.3, 100)), [])  # oversized
            os.close(source2)
            os.close(sink2)
        os.close(sink)
        self.assertEqual(list(ENDPOINT.feed_lines(source, 0.3, 100)), [])  # dropped

    def test_status_payload_checks(self):
        good = {"schema": 1, "kind": "status", "node": NODE, "status": {"a": 1}}
        self.assertEqual(fast.status_payload(good, NODE), {"a": 1})
        self.assertIsNone(fast.status_payload({"schema": 1, "node": NODE, "observed_epoch_ms": 1, "snapshot": {}}, NODE))
        for bad in (good | {"node": "1997"}, good | {"status": []}, good | {"extra": 1}, good | {"schema": 2}):
            with self.assertRaises(ValueError):
                fast.status_payload(bad, NODE)

    # master checks
    def clean(self, row, current, generated, fresh):
        return ENDPOINT.clean_talker(row, current, generated, fresh)

    def test_master_frame_cleans_and_stamps_on_arrival(self):
        now_ms = NOW * 1000 + 250
        frame = fast.master_frame(line(), NODE, now_ms, 0, self.clean)
        self.assertEqual((frame["schema"], frame["node"], frame["observed_epoch_ms"]), (1, NODE, now_ms))
        self.assertEqual(frame["talker_authority"], "asr")
        self.assertEqual(frame["current_talker"]["info"], "N0CALL")
        self.assertEqual(len(frame["last_talkers"]), 1)
        self.assertEqual(frame["timing"], {"receiver_received_epoch_ms": now_ms, "talker_sequence": 7})

    def test_master_frame_refuses_bad_frames(self):
        now_ms = NOW * 1000
        for bad in ("not json", "[]", line(node="1997"), line(schema=2), line(extra=1),
                    line(snapshot={"surprise": 1}), line(snapshot="x")):
            with self.assertRaises(ValueError, msg=bad):
                fast.master_frame(bad, NODE, now_ms, 0, self.clean)
        with self.assertRaises(ValueError):
            fast.master_frame(line(), NODE, now_ms, now_ms, self.clean)  # out of order
        with self.assertRaises(ValueError):
            fast.master_frame("x" * (fast.MAX_FRAME_BYTES + 1), NODE, now_ms, 0, self.clean)

    def test_master_frame_unavailable_and_clock_skew_fail_closed(self):
        now_ms = NOW * 1000
        gone = fast.master_frame(line(snapshot={"talker_authority": "unavailable"}), NODE, now_ms, 0, self.clean)
        self.assertEqual((gone["talker_authority"], gone["current_talker"]), ("unavailable", {}))
        ahead = {k: v for k, v in watcher(talker_source_epoch=NOW + 60).items() if k in fast.SNAPSHOT_KEYS}
        self.assertEqual(fast.master_frame(line(snapshot=ahead), NODE, now_ms, 0, self.clean)["talker_authority"], "unavailable")
        old = {k: v for k, v in watcher(talker_source_epoch=NOW - 60).items() if k in fast.SNAPSHOT_KEYS}
        self.assertEqual(fast.master_frame(line(snapshot=old), NODE, now_ms, 0, self.clean)["talker_authority"], "unavailable")
        near = {k: v for k, v in watcher(talker_source_epoch=NOW + 2).items() if k in fast.SNAPSHOT_KEYS}
        self.assertEqual(fast.master_frame(line(snapshot=near), NODE, now_ms, 0, self.clean)["talker_authority"], "asr")

    def test_master_frame_drops_bad_rows_like_a_status_request(self):
        snap = {k: v for k, v in watcher(current_talker={"node": "bad node!"}).items() if k in fast.SNAPSHOT_KEYS}
        frame = fast.master_frame(line(snapshot=snap), NODE, NOW * 1000, 0, self.clean)
        self.assertEqual(frame["current_talker"], {})

    # collector
    def test_collector_accepts_the_master_frame(self):
        now_ms = NOW * 1000 + 100
        frame = fast.master_frame(line(), NODE, now_ms, 0, self.clean)
        chosen, fresh = COLLECTOR.select_fast_talkers(
            {"talker_authority": "asr", "talker_source_epoch": NOW - 4, "generated_epoch": NOW - 4}, {}, frame, now_ms + 200, NODE)
        self.assertTrue(fresh)
        self.assertEqual(chosen["current_talker"]["info"], "N0CALL")

    def test_collector_ignores_a_feed_that_stopped(self):
        now_ms = NOW * 1000
        frame = fast.master_frame(line(), NODE, now_ms, 0, self.clean)
        chosen, fresh = COLLECTOR.select_fast_talkers(
            {"talker_authority": "unknown"}, {}, frame, now_ms + 10_000, NODE)
        self.assertEqual((chosen, fresh), ({}, False))  # never shows an old talker as live

    def test_collector_points_members_at_the_feed_file_and_never_the_master(self):
        network = asrplus_network.load(self.root / capacity.NETWORK)
        config = COLLECTOR.collector_config(network, {})
        hubs = {hub["id"]: hub for hub in config["hubs"]}
        self.assertEqual(hubs["hub-b"]["fastTalkerStatusFile"], str(COLLECTOR.FAST_ROOT / "hub-b.json"))
        self.assertNotIn("fastTalkerStatusFile", hubs["hub-a"])
        self.assertIn(str(COLLECTOR.FAST_ROOT / "hub-b.json"),
                      COLLECTOR.watched_files(config, self.root / "collector.json"))

    # whole path: real member feed, real master receiver and storage
    def test_a_new_link_reaches_the_stored_status_within_a_second(self):
        import subprocess
        import threading
        import time
        agent_path = ROOT / "member" / "asrplus-agent"
        cache, talkers = self.root / "astapi.json", self.root / "talkers.json"
        shim = self.root / "member.py"
        shim.write_text(f"""
import importlib.machinery, importlib.util, json, sys, time
sys.path.insert(0, {str(ROOT / 'common')!r})
loader = importlib.machinery.SourceFileLoader("agent", {str(agent_path)!r})
spec = importlib.util.spec_from_loader("agent", loader)
agent = importlib.util.module_from_spec(spec); loader.exec_module(agent)
def status(config):
    rows = json.load(open({str(cache)!r}))["current"][{NODE!r}]["remote_nodes"]
    return {{"hub": "hub-b", "node": {NODE!r}, "generated_epoch": int(time.time()),
            "connections": [{{"node": r["node"], "label": "n", "direction": r["direction"], "mode": "T",
                              "connected": "00:00:01", "received": "", "keyed": False}} for r in rows],
            "talker_authority": "asr", "talker_source_epoch": int(time.time()),
            "current_talker": {{}}, "last_talkers": []}}
agent.stamped_status = status
sys.exit(agent.talkers_stream({{"node": {NODE!r}, "talkerStatus": {str(talkers)!r},
    "authoritativeTalkerCache": {str(cache)!r}, "fastStreamLock": {str(self.root / 'l.lock')!r},
    "linkEvent": {str(self.root / 'link-event')!r}}}))
""")

        def set_links(nodes):
            cache.write_text(json.dumps({"current": {NODE: {"remote_nodes": [
                {"node": n, "direction": "OUT", "mode": "T"} for n in nodes]}}}))
        set_links(["2001"])
        keep = threading.Event()

        def keep_watcher_fresh():
            while not keep.is_set():
                talkers.write_text(json.dumps(watcher(updated_epoch=int(time.time()), talker_source_epoch=int(time.time()))))
                time.sleep(0.4)
        threading.Thread(target=keep_watcher_fresh, daemon=True).start()
        saved = (ENDPOINT.STATUS_ROOT, ENDPOINT.HUB_NODES, ENDPOINT.member_ssh_argv, fast.FAST_ROOT, fast.SETTINGS_PATH)
        real_run = ENDPOINT.subprocess.run
        ENDPOINT.subprocess.run = lambda command, *a, **k: (
            subprocess.CompletedProcess(command, 0, "", "") if command[:2] == ["/usr/bin/systemctl", "start"]
            else real_run(command, *a, **k))  # never touch this machine's services
        ENDPOINT.STATUS_ROOT, ENDPOINT.HUB_NODES = self.root / "remote-status", {"hub-b": NODE}
        ENDPOINT.member_ssh_argv = lambda definition: [sys.executable, str(shim)]
        fast.FAST_ROOT, fast.SETTINGS_PATH = self.root / "fast", self.root / "on.json"
        fast.SETTINGS_PATH.write_text('{"on": true}')
        stop = threading.Event()
        definition = type("Definition", (), {"id": "hub-b", "node": NODE, "label": "Hub B", "address": "x"})()
        worker = threading.Thread(target=ENDPOINT.fast_stream_once, args=(definition, stop), daemon=True)
        try:
            worker.start()
            # Wait until the feed has really started (not a fixed sleep: on a busy machine the
            # member process starts late, and a link set before its first look is taken as the
            # starting state, not a change). Two different talker frames mean it has looped once.
            feed = fast.FAST_ROOT / "hub-b.json"
            seen, deadline = set(), time.monotonic() + 20
            while len(seen) < 2 and time.monotonic() < deadline:
                try:
                    seen.add(json.loads(feed.read_text())["observed_epoch_ms"])
                except (OSError, ValueError, KeyError):
                    pass
                time.sleep(0.02)
            self.assertGreaterEqual(len(seen), 2, "the live feed never started")
            stored = self.root / "remote-status" / "hub-b.json"
            self.assertFalse(stored.exists())
            started = time.monotonic()
            set_links(["2001", "2002"])
            delay = None
            while time.monotonic() - started < 3:
                try:
                    rows = json.loads(stored.read_text())["connection_status"]["nodes"]
                except (OSError, ValueError, KeyError):
                    rows = []
                if {row["node"] for row in rows} == {"2001", "2002"}:
                    delay = time.monotonic() - started
                    break
                time.sleep(0.01)
            self.assertIsNotNone(delay, "the new link never reached the stored status")
            print(f"\nlink change to stored status: {delay * 1000:.0f} ms", file=sys.stderr)
            self.assertLess(delay, 1.0)
        finally:
            stop.set()
            keep.set()
            fast.SETTINGS_PATH.write_text('{"on": false}')
            worker.join(6)
            ENDPOINT.subprocess.run = real_run
            ENDPOINT.STATUS_ROOT, ENDPOINT.HUB_NODES, ENDPOINT.member_ssh_argv, fast.FAST_ROOT, fast.SETTINGS_PATH = saved

    # entry points
    def test_cli_web(self):
        self.assertFalse(CLI.web(self.env, '{"action": "save", "x": 1}')["ok"])
        self.assertFalse(CLI.web(self.env, '{"action": "save", "on": "yes"}')["ok"])
        self.assertFalse(CLI.web(self.env, '{"action": "nope"}')["ok"])
        result = CLI.web(self.env, '{"action": "save", "on": true, "actor": "op"}')
        self.assertTrue(result["ok"] and result["on"], result)
        self.assertTrue(fast.enabled(self.env))
        (self.root / capacity.ROLE).write_text("member\n")
        self.assertFalse(CLI.web(self.env, '{"action": "overview"}')["ok"])


if __name__ == "__main__":
    unittest.main()
