#!/usr/bin/env python3
"""ASRPlus optional idle disconnect, offline.

Covers the signed settings (off by default, bounded), tier maths, who may be
disconnected and in what order, the app_rpt activity log, rpt.conf archive
lines, a whole pass against a real ledger and a fake Asterisk in monitor and
enforce modes (exact channel, protections, pause, rate limit, missing log),
setting it up and taking it down, a node with its own idle disconnect left
alone, and the master's network settings. Documentation node numbers only.
Run: python3 asrplus/tests/test_idle.py
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_ledger as ledger_module  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_idle as idle  # noqa: E402
import asrplus_policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError  # noqa: E402

NODE = "1999"
NOW = 1_800_000_000.0


def stamp(epoch: float, digits: int = 16) -> str:
    text = time.strftime("%Y%m%d%H%M%S", time.localtime(epoch))
    return text + ("%02d" % int((epoch % 1) * 100) if digits == 16 else "")


class Settings(unittest.TestCase):
    def test_off_by_default_and_bounded(self):
        defaults = asrplus_policy.effective(None)
        self.assertEqual((defaults["idleMode"], defaults["idleTier1"], defaults["idleTier2"]), (0, 0, 0))
        self.assertEqual(idle.clean(None)["mode"], 0)
        for bad in ({"idleMode": 3}, {"idleTier1Percent": 49}, {"idleTier2Minutes": 0},
                    {"idleMinInterval": 59}, {"idleMaxPerHour": 31}, {"idleProtected": ["2002", "2001"]}):
            with self.assertRaises(IntegrityError, msg=bad):
                asrplus_policy.validate_settings(bad)
        asrplus_policy.validate_settings({"idleMode": 2, "idleProtected": ["2001", "2002"]})

    def test_tiers_match_the_approved_policy_at_sixty(self):
        config = idle.clean({"idleTier1": 1, "idleTier2": 1})
        self.assertEqual((idle.tier_start(60, 90), idle.tier_start(60, 96)), (54, 58))
        self.assertEqual(idle.idle_tier(53, 60, config), ("below_tiers", None))
        self.assertEqual(idle.idle_tier(54, 60, config), ("tier1", 7200))
        self.assertEqual(idle.idle_tier(57, 60, config), ("tier1", 7200))
        self.assertEqual(idle.idle_tier(58, 60, config), ("tier2", 3600))
        only2 = idle.clean({"idleTier2": 1})
        self.assertEqual(idle.idle_tier(55, 60, only2), ("below_tiers", None))
        self.assertEqual(idle.idle_tier(-1, 60, config)[1], None)


class Decisions(unittest.TestCase):
    def station(self, uid, connected, last=None, **extra):
        return {"uniqueid": uid, "connected_seconds": connected, "last_rx_seconds_ago": last,
                "transmitting": False, "activity_reliable": True, "protected_reason": None} | extra

    def test_never_transmitted_first_then_longest_idle(self):
        rows = [self.station("a", 9000, 4000), self.station("b", 8000), self.station("c", 9500, 8000),
                self.station("d", 10000)]
        ordered = [s["uniqueid"] for s in idle.select(rows, 3600)]
        self.assertEqual(ordered, ["d", "b", "c", "a"])

    def test_protections_and_idle_means_not_transmitting(self):
        rows = [self.station("keyed", 9000, transmitting=True),
                self.station("unproved", 9000, activity_reliable=False),
                self.station("listed", 9000, protected_reason="protected_list"),
                self.station("recent", 9000, 60),
                self.station("bad", 9000, 9999)]
        self.assertEqual(idle.select(rows, 3600), [])
        self.assertEqual([s["decision"] for s in rows],
                         ["protected_transmitting", "protected_activity_unproved", "protected_protected_list",
                          "not_idle_long_enough", "protected_activity_unproved"])


class ActivityLog(unittest.TestCase):
    def test_reads_both_date_formats_and_timeout_unkey(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            now = time.time()
            for digits in (14, 16):
                day = folder / str(digits)
                day.mkdir()
                (day / (time.strftime("%Y%m%d", time.localtime(now)) + ".txt")).write_text(
                    f"{stamp(now - 120, digits)},RXKEY,2001\n{stamp(now - 100, digits)},RXUNKEY(T),2001\n"
                    f"{stamp(now - 50, digits)},RXKEY,2002\n{stamp(now - 40, digits)},LINKTRX,2003\n")
                found = idle.read_archive(day, digits, now - 60, now)
                self.assertTrue(found["complete"])
                self.assertEqual(found["open"], {"2001": False, "2002": True})
                self.assertAlmostEqual(found["last"]["2001"], now - 100, delta=1.1)

    def test_missing_day_or_bad_line_is_never_complete(self):
        with tempfile.TemporaryDirectory() as temp:
            now = time.time()
            self.assertFalse(idle.read_archive(Path(temp), 16, now - 3 * 86400, now)["complete"])
            (Path(temp) / (time.strftime("%Y%m%d", time.localtime(now)) + ".txt")).write_text("garbage,RXKEY,2001\n")
            with self.assertRaises(ValueError):
                idle.read_archive(Path(temp), 16, now - 60, now)


class RptConf(unittest.TestCase):
    CONF = "[general]\n\n[node-main](!)\nduplex=1\n\n[1999](node-main)\nrxchannel=dahdi/pseudo\n"

    def test_adds_marked_lines_once_and_removes_only_them(self):
        self.assertEqual(idle.archive_info(self.CONF, NODE)["dir"], None)
        added = idle.add_archive_lines(self.CONF, NODE)
        self.assertEqual(idle.add_archive_lines(added, NODE), added)
        info = idle.archive_info(added, NODE)
        self.assertEqual((info["dir"], info["digits"], info["ours"]), ("/var/log/asrplus-idle", 16, True))
        self.assertEqual(idle.remove_archive_lines(added), self.CONF)
        with self.assertRaises(capacity.CapacityError):
            idle.add_archive_lines(self.CONF, "2005")

    def test_uses_the_node_or_template_archive_and_refuses_odd_formats(self):
        conf = self.CONF.replace("duplex=1", "duplex=1\narchivedir = /var/spool/asterisk/monitor ; log")
        info = idle.archive_info(conf, NODE)
        self.assertEqual((info["dir"], info["digits"], info["ours"]), ("/var/spool/asterisk/monitor", 14, False))
        odd = conf + "archivedatefmt=%d%m%Y\n"
        self.assertTrue(idle.archive_info(odd, NODE)["problem"])
        self.assertTrue(idle.archive_info(self.CONF, "2005")["problem"])


class FakeAsterisk:
    """Asterisk CLI, timedatectl and systemctl for one node."""

    def __init__(self):
        self.channels: dict[str, tuple[str, str]] = {}   # uniqueid -> (channel, remote)
        self.keyed: dict[str, bool] = {}
        self.extra_channels: list[str] = []
        self.uptime = 10 ** 6
        self.synced = True
        self.hangups: list[str] = []
        self.calls: list[list[str]] = []

    def concise(self) -> str:
        lines = [f"{channel}!radio-secure!{NODE}!1!Up!Rpt!{NODE},X!{remote}!!!3!100!(None)!{uid}"
                 for uid, (channel, remote) in self.channels.items()]
        return "\n".join(lines + self.extra_channels) + "\n"

    def __call__(self, command, **_kwargs):
        self.calls.append(command)
        out, code = "", 0
        if command[:2] == [idle.ASTERISK, "-rx"]:
            text = command[2]
            if text == "core show channels concise":
                out = self.concise()
            elif text == f"rpt show variables {NODE}":
                links = [f"{remote}T{'K' if self.keyed.get(remote) else 'U'}" for _, remote in self.channels.values()]
                out = f"RPT_ALINKS={len(links)}" + "".join("," + item for item in links) + "\n"
            elif text == "core show uptime seconds":
                out = f"System uptime: {self.uptime}\n"
            elif text.startswith("channel request hangup "):
                name = text.rsplit(" ", 1)[1]
                self.hangups.append(name)
                self.channels = {uid: row for uid, row in self.channels.items() if row[0] != name}
            else:
                code = 1
        elif command[0] == "timedatectl":
            out = "yes\n" if self.synced else "no\n"
        elif command[:2] == ["id", "-u"]:
            out = str(os.getuid())
        return subprocess.CompletedProcess(command, code, out, "")


class Pass(unittest.TestCase):
    """A whole pass: real ledger, fake Asterisk, limit 4, tier 1 at 75 % (3 stations) idle 60 min."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ast = FakeAsterisk()
        self.now = time.time()
        self.env = capacity.Env(self.root, clock=lambda: self.now, runner=self.ast)
        db = self.root / idle.LEDGER
        db.parent.mkdir(parents=True)
        ledger_module.initialize(db, limit=4)
        self.anchor = ledger_module.open_wal_observation_anchor(db)
        self.ticks = int((self.now - 20000) * 1e9)
        self.ledger = ledger_module.Ledger(db, clock=lambda: self.ticks)
        self.ledger.reconcile(runtime_generation="g1", complete=True, observed_channels=set())
        self.archive = self.root / "archive"
        (self.archive / NODE).mkdir(parents=True)
        self.log = self.archive / NODE / (time.strftime("%Y%m%d", time.localtime(self.now)) + ".txt")
        self.log.write_text("")
        # the look-back reaches into yesterday when the test runs just after midnight
        (self.archive / NODE / (time.strftime("%Y%m%d", time.localtime(self.now - 86400)) + ".txt")).write_text("")
        (self.root / "proc").mkdir(exist_ok=True)
        (self.root / "proc/locks").write_text("")
        self.config = {"mode": 1, "node": NODE, "limit": 4, "exempt": ["1998", NODE],
                       "tier1": {"on": 1, "percent": 75, "minutes": 60}, "tier2": {"on": 0, "percent": 96, "minutes": 30},
                       "minInterval": 120, "maxPerHour": 10, "protected": [],
                       "archiveDir": str(self.archive), "archiveDigits": 16}
        self.write_config()

    def tearDown(self):
        self.anchor.close()
        self.temp.cleanup()

    def write_config(self, **changes):
        path = self.root / idle.CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.config | changes))
        path.chmod(0o600)

    def connect(self, remote, ago, *, ingress="native", identity=None):
        uid = f"{1700000000 + len(self.ast.channels)}.{len(self.ast.channels)}"
        self.ticks = max(self.ticks + 1, int((self.now - ago) * 1e9))
        result = self.ledger.reserve(token=f"t{uid}", channel_id=uid, runtime_generation="g1", ingress=ingress,
                                     admission_class="ordinary", identity=identity or f"{ingress}:{remote}",
                                     enforce=False)
        self.assertEqual(result["decision"], "admit")
        self.assertTrue(self.ledger.establish(token=f"t{uid}", channel_id=uid, runtime_generation="g1"))
        self.ast.channels[uid] = (f"IAX2/{remote}-{len(self.ast.channels)}", remote)
        return uid

    def live(self, connected=None):
        path = self.root / capacity.LIVE_STATUS
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"available": True, "reconciled": True, "updated": int(self.now),
                                    "connected": len(self.ast.channels) if connected is None else connected}))

    def key(self, remote, ago, unkey_ago=None):
        with self.log.open("a") as handle:
            handle.write(f"{stamp(self.now - ago)},RXKEY,{remote}\n")
            if unkey_ago is not None:
                handle.write(f"{stamp(self.now - unkey_ago)},RXUNKEY,{remote}\n")

    def three(self):
        self.connect("2001", 9000)
        self.connect("2002", 8000)
        self.connect("2003", 7000)
        self.key("2001", 6000, 5990)
        self.key("2003", 100, 90)
        self.live()

    def run_pass(self):
        return idle.run_once(self.env, sleep=lambda _seconds: None)

    def test_monitor_shows_who_would_go_and_never_acts(self):
        self.three()
        row = self.run_pass()
        self.assertEqual((row["mode"], row["tier"], row["thresholdMinutes"]), ("monitor", "tier1", 60))
        self.assertEqual([item["node"] for item in row["wouldDisconnect"]], ["2002", "2001"])
        self.assertTrue(row["wouldDisconnect"][0]["neverTransmitted"])
        self.assertIn("monitor_mode", row["blockers"])
        self.assertEqual(self.ast.hangups, [])
        self.assertEqual(json.loads((self.root / idle.STATUS).read_text())["eligible"], 2)

    def test_enforce_hangs_up_that_exact_channel_once_then_waits(self):
        self.three()
        self.write_config(mode=2)
        row = self.run_pass()
        self.assertEqual(row["action"], "disconnected")
        self.assertEqual(self.ast.hangups, ["IAX2/2002-1"])
        self.assertEqual(row["lastDisconnected"]["node"], "2002")
        journal = (self.root / idle.STATE_DIR / "actions.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(journal[0])["remote"], "2002")
        # 2002's slot stays in this fake ledger, so the next pass still sees 3: the rate limit holds it.
        self.ast.channels = {uid: row for uid, row in self.ast.channels.items()}
        second = self.run_pass()
        self.assertIsNone(second["action"])
        self.assertEqual(len(self.ast.hangups), 1)

    def test_below_the_tier_nothing_happens(self):
        self.connect("2001", 9000)
        self.connect("2002", 8000)
        self.live()
        self.write_config(mode=2)
        row = self.run_pass()
        self.assertEqual((row["tier"], row["action"]), ("below_tiers", None))
        self.assertIn("below_tier", row["blockers"])

    def test_protected_private_echolink_outbound_and_keyed_stay(self):
        self.connect("2001", 9000)
        self.connect("1500", 9000)               # private node
        self.connect("3123456", 9000)            # EchoLink
        self.connect("2004", 9000, ingress="outbound")
        self.connect("2005", 9000)
        self.connect("2006", 9000)
        self.ast.keyed["2006"] = True
        self.config["limit"] = 4
        self.live()
        self.write_config(mode=2, protected=["2005"])
        row = self.run_pass()
        decisions = row["decisions"]
        self.assertEqual(decisions.get("protected_private_node"), 1)
        self.assertEqual(decisions.get("protected_echolink"), 1)
        self.assertEqual(decisions.get("protected_outbound"), 1)
        self.assertEqual(decisions.get("protected_protected_list"), 1)
        self.assertEqual(decisions.get("protected_transmitting"), 1)
        self.assertEqual(self.ast.hangups, ["IAX2/2001-0"])

    def test_whitelisted_echolink_and_app_stations_are_never_idle_disconnected(self):
        # Connected as ordinary, then whitelisted (the verified list reached the node later).
        echolink = self.connect("3123456", 9000, ingress="echolink", identity="echolink:W1AW")
        app = self.connect("2002", 9000, ingress="public", identity="public:k1abc")
        self.connect("3654321", 9000, ingress="echolink", identity="echolink:KD0XYZ")   # not whitelisted
        self.connect("2001", 9000)
        self.connect("2003", 9000)
        self.live()
        self.write_config(mode=2, scoped={"echolink": ["W1AW"], "iax": ["K1ABC"]})
        row = self.run_pass()
        self.assertEqual(row["decisions"].get("protected_whitelist"), 2)
        # The rest of EchoLink and app callers are never disconnected either (not node links).
        self.assertEqual(row["decisions"].get("protected_not_a_node_link"), 1)
        self.assertEqual(self.ast.hangups, ["IAX2/2001-3"])
        self.assertNotIn(self.ast.channels[echolink][0], self.ast.hangups)
        self.assertNotIn(self.ast.channels[app][0], self.ast.hangups)

    def test_whitelisted_class_never_counts_or_goes(self):
        uid = "1700000099.99"
        self.assertEqual(self.ledger.reserve(token="tw", channel_id=uid, runtime_generation="g1", ingress="echolink",
                                             admission_class="whitelist", identity="echolink:W1AW",
                                             enforce=False)["decision"], "admit")
        self.assertTrue(self.ledger.establish(token="tw", channel_id=uid, runtime_generation="g1"))
        self.ast.channels[uid] = ("IAX2/3123456-9", "3123456")
        self.three()
        self.live(connected=3)
        self.write_config(mode=2, scoped={"echolink": [], "iax": []})    # even after it is revoked
        row = self.run_pass()
        self.assertEqual(self.ast.hangups, ["IAX2/2002-2"])            # an ordinary idle station, not the whitelisted one
        self.assertEqual(row["lastDisconnected"]["node"], "2002")

    def test_bad_scoped_settings_never_act(self):
        self.three()
        for bad in ({"echolink": ["w1aw"], "iax": []}, {"echolink": ["*"], "iax": []}, {"echolink": []}, ["W1AW"]):
            self.write_config(mode=2, scoped=bad)
            row = self.run_pass()
            self.assertIn("settings_problem", row["blockers"], bad)
        self.assertEqual(self.ast.hangups, [])

    def test_identity_must_match_the_ledger(self):
        self.connect("2001", 9000, identity="native:2009")
        self.connect("2002", 9000, identity="native:2002")
        self.connect("2003", 9000)
        self.key("2002", 50, 40)
        self.key("2003", 50, 40)
        self.live()
        self.write_config(mode=2)
        row = self.run_pass()
        self.assertEqual(row["decisions"].get("protected_identity_mismatch"), 1)
        self.assertEqual(self.ast.hangups, [])

    def test_gates_pause_clock_missing_log_count_mismatch(self):
        self.three()
        self.write_config(mode=2)
        (self.root / idle.PAUSE).parent.mkdir(parents=True, exist_ok=True)
        (self.root / idle.PAUSE).write_text("paused\n")
        self.assertIn("paused", self.run_pass()["blockers"])
        (self.root / idle.PAUSE).unlink()
        self.ast.synced = False
        self.assertIn("clock_not_synchronized", self.run_pass()["blockers"])
        self.ast.synced = True
        self.live(connected=2)
        self.assertIn("ledger_and_service_differ", self.run_pass()["blockers"])
        self.live()
        self.log.unlink()
        row = self.run_pass()
        self.assertEqual(row["decisions"].get("protected_activity_unproved"), 3)
        self.ast.uptime = 100                       # Asterisk restarted after they connected
        self.log.write_text("")
        self.assertEqual(self.run_pass()["decisions"].get("protected_activity_unproved"), 3)
        self.assertEqual(self.ast.hangups, [])

    def test_asr_install_lock_counts_only_while_held(self):
        self.three()
        self.write_config(mode=2)
        lock = self.root / idle.BUSY[0]
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("")
        locks = self.root / "proc/locks"
        locks.parent.mkdir(parents=True, exist_ok=True)
        info = lock.stat()
        held = f"1: FLOCK  ADVISORY  WRITE 4242 {os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino} 0 EOF\n"
        locks.write_text(held)
        self.assertIn("asr_update_running", self.run_pass()["blockers"])
        self.assertEqual(self.ast.hangups, [])
        locks.write_text("1: FLOCK  ADVISORY  WRITE 4242 00:1a:99999999 0 EOF\n")   # left in place, not held
        self.assertEqual(self.run_pass()["action"], "disconnected")

    def test_untrusted_or_missing_settings_never_act(self):
        self.three()
        self.write_config(mode=2)
        (self.root / idle.CONFIG).chmod(0o666)
        row = self.run_pass()
        self.assertIn("settings_problem", row["blockers"])
        (self.root / idle.CONFIG).unlink()
        self.assertEqual(self.run_pass(), {"mode": "off"})
        self.assertFalse((self.root / idle.STATUS).exists())
        self.assertEqual(self.ast.hangups, [])

    def test_stale_service_status_means_no_evidence(self):
        self.three()
        self.write_config(mode=2)
        self.now += 120
        row = self.run_pass()
        self.assertIn("evidence_unavailable", row["blockers"])
        self.assertEqual(self.ast.hangups, [])

    def test_master_view_is_bounded(self):
        self.three()
        self.run_pass()
        state = {"idle": {"mode": 1, "problem": "", "archive": "asrplus"}}
        view = idle.clean_view(idle.status(self.env, state) | {"junk": 1})
        self.assertEqual(view["live"]["wouldDisconnect"][0]["node"], "2002")
        self.assertNotIn("junk", view)
        self.assertEqual(idle.clean_view({"mode": "x", "live": {"wouldDisconnect": [{"node": "evil"}]}})["live"]["wouldDisconnect"], [])


class Apply(unittest.TestCase):
    CONF = "[general]\n\n[1999](node-main)\nrxchannel=dahdi/pseudo\n"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / capacity.RPT_CONF).parent.mkdir(parents=True)
        (self.root / capacity.RPT_CONF).write_text(self.CONF)
        (self.root / "etc/allscan-reimagined").mkdir(parents=True)
        (self.root / capacity.AGENT_CONFIG).write_text(json.dumps({"node": NODE}))
        (self.root / "proc/sys/kernel/random").mkdir(parents=True)
        (self.root / "proc/sys/kernel/random/boot_id").write_text("boot-1\n")
        self.ast = FakeAsterisk()
        self.env = capacity.Env(self.root, runner=self.ast)
        self.want = {"capacity": 1, "enforce": 1, "limit": 60, "exempt": [NODE],
                     "idle": idle.clean({"idleMode": 1, "idleTier1": 1})}

    def tearDown(self):
        self.temp.cleanup()

    def test_turns_on_with_an_activity_log_and_off_again(self):
        state = {"phase": "installed"}
        idle.apply(self.env, state, self.want | {"scoped": {"echolink": ["W1AW"], "iax": []}})
        self.assertEqual(json.loads((self.root / idle.CONFIG).read_text())["scoped"], {"echolink": ["W1AW"], "iax": []})
        idle.apply(self.env, state, self.want)
        conf = (self.root / capacity.RPT_CONF).read_text()
        self.assertIn(idle.MARK, conf)
        self.assertIn("archiveaudio=no", conf)
        self.assertTrue(state.get("changed"))                       # restart needed, never restarted
        config = self.root / idle.CONFIG
        self.assertEqual(oct(config.stat().st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(config.read_text())["archiveDir"], "/var/log/asrplus-idle")
        self.assertIn(["systemctl", "enable", "--now", idle.TIMER], self.ast.calls)
        self.assertFalse(any(call[:2] == ["systemctl", "restart"] for call in self.ast.calls))
        self.assertEqual(state["idle"]["archive"], "asrplus")
        idle.apply(self.env, state, self.want | {"idle": idle.clean({})})
        self.assertFalse(config.exists())
        self.assertEqual((self.root / capacity.RPT_CONF).read_text(), self.CONF)
        self.assertIn(["systemctl", "disable", "--now", idle.TIMER], self.ast.calls)

    def test_needs_the_capacity_limit_installed(self):
        state = {"phase": "off"}
        idle.apply(self.env, state, self.want)
        self.assertFalse((self.root / idle.CONFIG).exists())
        self.assertIn("capacity limit", state["idle"]["problem"])

    def test_a_node_with_its_own_idle_disconnect_is_left_alone(self):
        (self.root / "etc/site-idle").mkdir(parents=True)
        (self.root / "etc/site-idle/config.json").write_text('{"mode":"enforce"}')
        state = {"phase": "installed"}
        idle.apply(self.env, state, self.want)
        self.assertIn("own idle disconnect", state["idle"]["problem"])
        self.assertEqual((self.root / capacity.RPT_CONF).read_text(), self.CONF)
        self.assertFalse((self.root / idle.CONFIG).exists())
        self.assertEqual((self.root / "etc/site-idle/config.json").read_text(), '{"mode":"enforce"}')
        self.assertEqual(self.ast.calls, [])
        (self.root / "etc/site-idle/config.json").unlink()
        unit = self.root / "etc/systemd/system/timers.target.wants/site-idle-disconnect@1999.timer"
        unit.parent.mkdir(parents=True)
        unit.write_text("")
        idle.apply(self.env, state, self.want)
        self.assertIn("own idle disconnect", state["idle"]["problem"])
        unit.unlink()
        idle.apply(self.env, state, self.want)                  # ours alone is not foreign
        idle.apply(self.env, state, self.want)
        self.assertEqual(state["idle"]["problem"], "")

    def test_existing_activity_log_is_used_as_is(self):
        conf = self.CONF + "archivedir=/var/spool/asterisk/monitor\n"
        (self.root / capacity.RPT_CONF).write_text(conf)
        state = {"phase": "installed"}
        idle.apply(self.env, state, self.want)
        self.assertEqual((self.root / capacity.RPT_CONF).read_text(), conf)
        self.assertNotIn("changed", state)
        self.assertEqual(json.loads((self.root / idle.CONFIG).read_text())["archiveDigits"], 14)


def network_fixture(case) -> None:
    """A controller with two member hubs, all under one temporary root (shared by the network tests)."""
    case.temp = tempfile.TemporaryDirectory()
    case.root = Path(case.temp.name)
    (case.root / "etc/allscan-reimagined").mkdir(parents=True)
    (case.root / capacity.NETWORK).write_text(json.dumps({"schema": 1, "networkId": "example-net", "hubs": [
        {"id": "hub-a", "node": "1999", "label": "Hub A", "controller": True},
        {"id": "hub-b", "node": "1998", "label": "Hub B", "address": "192.0.2.11"},
        {"id": "hub-c", "node": "1997", "label": "Hub C", "address": "192.0.2.12"}]}))
    keys = case.root / "etc/asrplus/keys"
    keys.mkdir(parents=True)
    hubs = {}
    for hub in ("hub-b", "hub-c"):
        (keys / f"{hub}.key").write_text(("ab" * 32) + "\n")
        (keys / f"{hub}.key").chmod(0o600)
        hubs[hub] = {"keyFile": str(keys / f"{hub}.key"), "keyId": f"{hub}-1", "mode": "required"}
    (case.root / "etc/asrplus/command-integrity.json").write_text(json.dumps({"hubs": hubs}))
    (case.root / capacity.ROLE).write_text("controller\n")
    case.env = capnet.Env(case.root, runner=FakeAsterisk())


class Network(unittest.TestCase):
    def setUp(self):
        network_fixture(self)

    def tearDown(self):
        self.temp.cleanup()

    def test_idle_settings_go_only_to_included_nodes(self):
        capnet.save(self.env, nodes=["hub-b"])
        view = capnet.save(self.env, idle={"mode": "monitor", "tier1": {"on": True, "minutes": 90},
                                           "protected": ["2001", "2001"]})
        self.assertEqual((view["idle"]["mode"], view["idle"]["tier1"]["minutes"]), ("monitor", 90))
        settings = store.read("hub-b", self.env.policy)["settings"]
        self.assertEqual((settings["idleMode"], settings["idleTier1"], settings["idleTier1Minutes"],
                          settings["idleProtected"]), (1, 1, 90, ["2001"]))
        self.assertEqual(store.read("hub-c", self.env.policy), {})          # never touched
        local = json.loads((self.root / capacity.LOCAL_SETTINGS).read_text())
        self.assertEqual(local["idleMode"], 0)                             # master not included
        capnet.save(self.env, nodes=["hub-a", "hub-b"])
        self.assertEqual(capacity.desired(self.env)["idle"]["mode"], 1)
        capnet.save(self.env, nodes=[])
        self.assertEqual(store.read("hub-b", self.env.policy)["settings"]["idleMode"], 0)

    def test_bad_idle_changes_are_refused(self):
        for bad in ({"mode": "always"}, {"tier1": {"percent": 101}}, {"minInterval": 10},
                    {"protected": ["abc"]}, {"other": 1},
                    {"mode": "enforce"},                                           # no tier on
                    {"tier1": {"on": True}, "tier2": {"on": True, "percent": 80}},  # tier 2 below tier 1
                    {"tier1": {"on": True, "minutes": 30}, "tier2": {"on": True, "minutes": 60}}):
            with self.assertRaises(capacity.CapacityError, msg=bad):
                capnet.save(self.env, idle=bad)
        self.assertEqual(capnet.overview(self.env)["idle"]["mode"], "off")


if __name__ == "__main__":
    unittest.main()
