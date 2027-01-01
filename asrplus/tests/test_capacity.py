#!/usr/bin/env python3
"""ASRPlus optional capacity limit, offline.

Covers the signed settings, the ledger (exact limit, count-only, limit change),
the admission service (exempt network nodes, caller account, bad config, a
real socket round trip), the node installer against a fake node (diversion,
hold, rpt.conf line, never restarting Asterisk, refusing a node that already
has its own capacity limit), the master's network settings, and that adopting
leaves an existing capacity limit alone. Documentation node numbers only.
Run: python3 asrplus/tests/test_capacity.py
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "common"))

import asrplus_adopt  # noqa: E402
import asrplus_capacity as capacity  # noqa: E402
import asrplus_capacity_ledger as ledger_module  # noqa: E402
import asrplus_capacity_network as capnet  # noqa: E402
import asrplus_capacity_recording as recording  # noqa: E402
import asrplus_policy  # noqa: E402
import asrplus_policy_store as store  # noqa: E402
from asrplus_command_integrity import IntegrityError  # noqa: E402

VENDOR = "2:22.10.1+asl3-3.10.9-1.deb12"
STOCK = b"stock app_rpt module"
PATCHED = b"patched app_rpt module"


def load(name: str, relative: str):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / relative))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


capd = load("asrplus_capacityd", "member/asrplus-capacityd")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()



class AtomicWriteModes(unittest.TestCase):
    def test_fixed_modes_never_reach_other_users_and_edits_keep_the_file_as_it_was(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            capacity._atomic_bytes(folder / "secret", b"x", 0o777)
            self.assertEqual((folder / "secret").stat().st_mode & 0o777, 0o640)
            theirs = folder / "theirs.conf"
            theirs.write_bytes(b"old")
            theirs.chmod(0o644)
            capacity._atomic_bytes(theirs, b"new", None)  # an edit to someone else's file
            self.assertEqual((theirs.read_bytes(), theirs.stat().st_mode & 0o777), (b"new", 0o644))


class FakeNode:
    """Just enough of dpkg, apt-mark, id and systemctl for the installer."""

    def __init__(self, root: Path):
        self.root = root
        self.calls: list[list[str]] = []
        self.vendor = VENDOR
        self.arch = "amd64"
        self.held: set[str] = set()
        self.diverted = False
        self.asterisk_start = 1          # monotonic usec of the running Asterisk
        self.asterisk_active = True
        self.service_active = True

    def __call__(self, command: list[str], **_kwargs) -> subprocess.CompletedProcess:
        self.calls.append(command)
        out, code = "", 0
        module = self.root / capacity.MODULE
        diverted = self.root / capacity.DIVERTED
        if command[:2] == ["dpkg-query", "-W"]:
            out = self.vendor
        elif command == ["dpkg", "--print-architecture"]:
            out = self.arch
        elif command[:2] == ["dpkg-divert", "--listpackage"]:
            out = "asrplus\n" if self.diverted else "LOCAL\n"
        elif command[0] == "dpkg-divert" and "--add" in command:
            module.rename(diverted)
            self.diverted = True
        elif command[0] == "dpkg-divert" and "--remove" in command:
            diverted.rename(module)
            self.diverted = False
        elif command == ["apt-mark", "showhold"]:
            out = "\n".join(sorted(self.held))
        elif command[:2] == ["apt-mark", "hold"]:
            self.held |= set(command[2:])
        elif command[:2] == ["apt-mark", "unhold"]:
            self.held -= set(command[2:])
        elif command == ["id", "-u", "asterisk"]:
            out = "107"
        elif command[:3] == ["systemctl", "show", "asterisk.service"]:
            if "MainPID" in command:
                out = "MainPID=0"
            else:
                out = (f"ExecMainStartTimestampMonotonic={self.asterisk_start}\n"
                       f"ActiveState={'active' if self.asterisk_active else 'inactive'}")
        elif command[:2] == ["systemctl", "restart"]:
            self.asterisk_start = time.monotonic_ns() // 1000 + 1
        elif command[:3] == ["systemctl", "is-active", "--quiet"]:
            code = 0 if self.service_active else 3
        return subprocess.CompletedProcess(command, code, out, "")


def make_node(root: Path, *, module: bytes = STOCK, conf: str = "[general]\n\n[1999]\nrxchannel=dahdi/pseudo\n") -> FakeNode:
    (root / capacity.MODULE).parent.mkdir(parents=True)
    (root / capacity.MODULE).write_bytes(module)
    shipped = root / capacity.SHIPPED / VENDOR.split(":", 1)[1]
    shipped.mkdir(parents=True)
    (shipped / "app_rpt.so").write_bytes(PATCHED)
    (shipped / "app_rpt.so.sha256").write_text(sha(PATCHED) + "\n")
    (shipped / "stock.sha256").write_text(sha(STOCK) + "\n")
    (root / capacity.RPT_CONF).parent.mkdir(parents=True)
    (root / capacity.RPT_CONF).write_text(conf)
    (root / "proc/sys/kernel/random").mkdir(parents=True)
    (root / "proc/sys/kernel/random/boot_id").write_text("boot-1\n")
    return FakeNode(root)


ON = {"capacity": 1, "enforce": 1, "limit": 2, "exempt": ["1998", "1999"]}
OFF = {"capacity": 0, "enforce": 0, "limit": 2, "exempt": []}


class PolicySettings(unittest.TestCase):
    def test_capacity_settings_are_off_by_default_and_bounded(self):
        defaults = asrplus_policy.effective(None)
        self.assertEqual((defaults["capacity"], defaults["capacityEnforce"], defaults["capacityExempt"]), (0, 0, []))
        asrplus_policy.validate_settings({"capacity": 1, "capacityLimit": 999, "capacityExempt": ["1998", "1999"]})
        for bad in ({"capacityLimit": 0}, {"capacityLimit": 1000}, {"capacity": 2},
                    {"capacityExempt": ["1999", "1998"]}, {"capacityExempt": ["19"]},
                    {"capacityExempt": ["1998", "1998"]}, {"capacityExempt": "1998"},
                    {"capacityExempt": ["1" * 3] * 501}):
            with self.assertRaises(IntegrityError, msg=bad):
                asrplus_policy.validate_settings(bad)

    def test_exempt_list_is_signed(self):
        key = bytes.fromhex("ab" * 32)
        document = asrplus_policy.sign_policy("hub-b", "1998", "k1", 1, {"capacityExempt": ["1999"]}, key)
        asrplus_policy.verify_policy(document, key, "k1", "hub-b", "1998")
        document["settings"]["capacityExempt"] = ["1999", "2000"]
        with self.assertRaises(IntegrityError):
            asrplus_policy.verify_policy(document, key, "k1", "hub-b", "1998")


class Ledger(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "admission.db"
        ledger_module.initialize(self.path, limit=2)
        self.ledger = ledger_module.Ledger(self.path)
        self.ledger.reconcile(runtime_generation="g1", complete=True, observed_channels=set())

    def tearDown(self):
        self.temp.cleanup()

    def reserve(self, n: int, enforce: bool = True):
        return self.ledger.reserve(token=f"t{n}", channel_id=f"c{n}", runtime_generation="g1",
                                   ingress="native", admission_class="ordinary",
                                   identity=f"native:{n}", enforce=enforce)

    def test_exact_limit_count_only_and_limit_change(self):
        self.assertEqual(self.reserve(1)["decision"], "admit")
        self.assertEqual(self.reserve(2)["decision"], "admit")
        refused = self.reserve(3)
        self.assertEqual((refused["decision"], refused["reason"]), ("deny", "capacity"))
        counted = self.reserve(4, enforce=False)
        self.assertEqual((counted["decision"], counted.get("over_limit")), ("admit", True))
        self.assertTrue(self.ledger.set_limit(5))
        self.assertEqual(self.reserve(5)["decision"], "admit")
        self.assertFalse(self.ledger.set_limit(0))
        snap = self.ledger.snapshot()
        self.assertEqual((snap["ordinary_limit"], snap["capacity_rejections"]), (5, 1))
        self.assertTrue(self.ledger.release(token="t1", channel_id="c1", runtime_generation="g1"))


class Service(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.db = base / "admission.db"
        ledger_module.initialize(self.db, limit=60)
        self.config = base / "config.json"
        self.write_config(limit=1, enforce=True)
        self.status = base / "status.json"
        self.service = capd.AdmissionService(ledger_module.Ledger(self.db), self.config, self.status)
        self.uid = os.getuid()
        self.assertTrue(self.service.handle({"operation": "reconcile", "runtime_generation": "g1",
                                             "complete": True, "observed_channels": []}, self.uid)["ok"])

    def tearDown(self):
        self.temp.cleanup()

    def write_config(self, **changes):
        value = {"allowedUids": [os.getuid()], "enforce": True, "limit": 1, "exempt": ["1999"]} | changes
        self.config.write_text(json.dumps(value))
        stamp = time.time_ns() + 10_000_000
        os.utime(self.config, ns=(stamp, stamp))

    def reserve(self, n: int, identity: str, ingress: str = "native", uid: int | None = None):
        return self.service.handle({"operation": "reserve", "token": f"t{n}", "channel_id": f"c{n}",
                                    "runtime_generation": "g1", "ingress": ingress,
                                    "identity": identity, "identity_verified": True},
                                   self.uid if uid is None else uid)

    def test_network_nodes_never_use_a_slot(self):
        self.assertTrue(self.reserve(1, "1999")["ok"])          # exempt
        self.assertTrue(self.reserve(2, "2001")["ok"])          # the one slot
        self.assertEqual(self.reserve(3, "2002")["reason"], "capacity")
        self.assertTrue(self.reserve(4, "1999", ingress="outbound")["ok"])
        self.assertEqual(self.reserve(5, "1999", ingress="echolink")["reason"], "capacity")
        status = self.service.status()
        self.assertEqual((status["connected"], status["exempt"], status["limit"], status["refused24h"]), (1, 2, 1, 2))

    def test_status_catches_up_after_quick_changes(self):
        self.assertTrue(self.reserve(1, "2001")["ok"])
        self.service.write_status(force=True)
        self.service.handle({"operation": "release", "token": "t1", "channel_id": "c1",
                             "runtime_generation": "g1"}, self.uid)
        self.assertTrue(self.service.status_dirty)          # throttled, not lost
        self.service.write_status(force=True)
        self.assertEqual(json.loads(self.status.read_text())["connected"], 0)
        self.assertFalse(self.service.status_dirty)

    def test_count_only_never_refuses(self):
        self.write_config(enforce=False)
        self.assertTrue(self.reserve(1, "2001")["ok"])
        self.assertTrue(self.reserve(2, "2002")["ok"])
        self.assertEqual(self.service.status()["overLimit24h"], 1)

    def test_only_asterisk_may_ask_and_bad_config_keeps_last_good(self):
        self.assertEqual(self.reserve(1, "2001", uid=self.uid + 1)["reason"], "unauthorized")
        self.config.write_text('{"allowedUids":[0],"enforce":"yes","limit":1,"exempt":[]}')
        os.utime(self.config, ns=(time.time_ns() + 20_000_000,) * 2)
        self.assertTrue(self.reserve(2, "2001")["ok"])
        self.assertIn("enforce", self.service.status()["problem"])
        self.assertEqual(self.reserve(3, "x", ingress="phone")["reason"], "identity_unverified")

    def test_missing_config_fails_closed(self):
        service = capd.AdmissionService(ledger_module.Ledger(self.db), Path(self.temp.name) / "none.json")
        self.assertEqual(service.handle({"operation": "reconcile"}, self.uid)["reason"], "classification_unavailable")

    def test_limit_change_takes_effect_without_restart(self):
        self.assertTrue(self.reserve(1, "2001")["ok"])
        self.write_config(limit=2)
        self.assertTrue(self.reserve(2, "2002")["ok"])

    def test_numeric_group_socket_is_never_world_connectable_and_a_wrong_group_is_refused(self):
        """Docker: the unit runs with the container's gid as its own group; nothing is chowned."""
        mine = Path(self.temp.name) / "mine.sock"
        thread = threading.Thread(target=capd.serve, args=(self.service, mine, str(os.getgid())), daemon=True)
        thread.start()
        for _ in range(100):
            if mine.exists():
                mode = mine.stat().st_mode & 0o777
                self.assertEqual(mode & 0o002, 0, "others may never connect, not even while it starts")
                if mode == 0o660:  # the service sets this just after it creates the socket
                    break
            time.sleep(0.02)
        self.assertEqual(mine.stat().st_mode & 0o777, 0o660)
        other = Path(self.temp.name) / "other.sock"
        with self.assertRaises(ValueError):
            capd.serve(self.service, other, str(os.getgid() + 1))

    def test_socket_round_trip_is_canonical_only(self):
        path = Path(self.temp.name) / "s.sock"
        import grp
        group = grp.getgrgid(os.getgid()).gr_name
        thread = threading.Thread(target=capd.serve, args=(self.service, path, group), daemon=True)
        thread.start()
        for _ in range(100):
            if path.exists():
                break
            time.sleep(0.02)

        def ask(raw: bytes) -> dict:
            # The socket file appears at bind(), a moment before listen(); retry until it accepts.
            for attempt in range(100):
                with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
                    try:
                        sock.connect(str(path))
                    except (ConnectionRefusedError, FileNotFoundError):
                        if attempt == 99:
                            raise
                        time.sleep(0.02)
                        continue
                    sock.sendall(raw)
                    return json.loads(sock.recv(4096))

        request = {"channel_id": "c9", "identity": "2001", "identity_verified": True, "ingress": "native",
                   "operation": "reserve", "runtime_generation": "g1", "token": "t9"}
        self.assertTrue(ask(capd.canonical(request))["ok"])
        self.assertEqual(ask(json.dumps(request, indent=1).encode())["reason"], "noncanonical")
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o660")


class Installer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def env(self, node: FakeNode) -> capacity.Env:
        return capacity.Env(self.root, runner=node)

    def test_install_never_restarts_and_removal_waits_for_restart(self):
        node = make_node(self.root)
        env = self.env(node)
        view = capacity.apply(env, ON)
        self.assertEqual((view["phase"], view["restartNeeded"], view["message"]), ("installed", True, ""))
        self.assertEqual((self.root / capacity.MODULE).read_bytes(), PATCHED)
        self.assertEqual((self.root / capacity.DIVERTED).read_bytes(), STOCK)
        self.assertEqual(node.held, set(capacity.HELD))
        conf = (self.root / capacity.RPT_CONF).read_text()
        self.assertEqual(capacity.rpt_conf_line(conf), "ours")
        self.assertTrue(conf.startswith("[general]\n" + capacity.MARK + "\n" + capacity.SOCKET_LINE))
        config = json.loads((self.root / capacity.CONFIG).read_text())
        self.assertEqual(config, {"allowedUids": [107], "enforce": True, "limit": 2, "exempt": ["1998", "1999"],
                                  "scoped": {"echolink": [], "iax": []}})
        self.assertFalse(any(call[:2] == ["systemctl", "restart"] for call in node.calls))
        # Settings change: no restart, no reinstall.
        capacity.apply(env, ON | {"limit": 5, "enforce": 0})
        self.assertEqual(json.loads((self.root / capacity.CONFIG).read_text())["limit"], 5)
        # Operator restart.
        self.assertEqual(capacity.restart(env)["message"], "Asterisk restarted.")
        self.assertFalse(capacity.status(env)["restartNeeded"])
        self.assertEqual(capacity.restart(env)["message"], "No restart is needed.")
        # Off: stock module and rpt.conf back at once; service and hold stay until the restart.
        view = capacity.apply(env, OFF)
        self.assertEqual((view["phase"], view["restartNeeded"]), ("removing", True))
        self.assertEqual((self.root / capacity.MODULE).read_bytes(), STOCK)
        self.assertEqual(capacity.rpt_conf_line((self.root / capacity.RPT_CONF).read_text()), "absent")
        self.assertFalse(json.loads((self.root / capacity.CONFIG).read_text())["enforce"])
        self.assertEqual(node.held, set(capacity.HELD))
        capacity.restart(env)
        view = capacity.apply(env, OFF)
        self.assertEqual(view["phase"], "off")
        self.assertEqual(node.held, set())
        self.assertFalse((self.root / capacity.CONFIG).exists())
        self.assertEqual((self.root / capacity.RPT_CONF).read_text(), "[general]\n\n[1999]\nrxchannel=dahdi/pseudo\n")

    def test_keeps_holds_it_did_not_add(self):
        node = make_node(self.root)
        node.held = {"asl3-asterisk"}
        env = self.env(node)
        capacity.apply(env, ON)
        capacity.restart(env)
        capacity.apply(env, OFF)
        capacity.restart(env)
        capacity.apply(env, OFF)
        self.assertEqual(node.held, {"asl3-asterisk"})

    def test_node_with_its_own_capacity_limit_is_left_alone(self):
        conf = "[general]\ncapacity_socket=/run/other-capacity/admission.sock\n"
        node = make_node(self.root, conf=conf)
        view = capacity.apply(self.env(node), ON)
        self.assertEqual(view["phase"], "off")
        self.assertIn("already has its own capacity limit", view["message"])
        self.assertEqual((self.root / capacity.RPT_CONF).read_text(), conf)
        self.assertFalse(any(call[0] in {"dpkg-divert", "apt-mark"} and len(call) > 2 and call[1] != "--listpackage"
                             and call[1] != "showhold" for call in node.calls))

    def test_changed_module_or_other_release_is_refused(self):
        node = make_node(self.root, module=b"a site's own patched module")
        view = capacity.apply(self.env(node), ON)
        self.assertIn("not the stock AllStarLink one", view["message"])
        self.assertEqual((self.root / capacity.MODULE).read_bytes(), b"a site's own patched module")
        node.vendor = "2:22.10.1+asl3-3.10.9-1.deb12+site.1"
        self.assertIn("no capacity module", capacity.apply(self.env(node), ON)["message"])
        node.vendor, node.arch = VENDOR, "arm64"
        self.assertIn("amd64", capacity.apply(self.env(node), ON)["message"])

    def test_restart_refused_while_service_down(self):
        node = make_node(self.root)
        env = self.env(node)
        capacity.apply(env, ON)
        node.service_active = False
        self.assertFalse(capacity.restart(env)["ok"])
        self.assertFalse(any(call[:2] == ["systemctl", "restart"] for call in node.calls))

    def test_failed_service_start_leaves_nothing_running(self):
        node = make_node(self.root)
        real = node.__call__

        def failing(command, **kwargs):
            if command[:3] == ["systemctl", "enable", "--now"] and command[3] == capacity.SERVICE:
                node.calls.append(command)
                return subprocess.CompletedProcess(command, 1, "", "fatal signal")
            return real(command, **kwargs)

        view = capacity.apply(capacity.Env(self.root, runner=failing), ON)
        self.assertEqual(view["phase"], "off")
        self.assertIn("fatal signal", view["message"])
        self.assertFalse((self.root / capacity.CONFIG).exists())
        self.assertIn(["systemctl", "disable", "--now", capacity.SERVICE], node.calls)
        self.assertEqual((self.root / capacity.MODULE).read_bytes(), STOCK)

    def test_rpt_conf_without_general_section(self):
        text = "[1999]\nrxchannel=dahdi/pseudo\n"
        added = capacity.add_rpt_conf_line(text)
        self.assertTrue(added.startswith("[general]\n" + capacity.MARK))
        self.assertEqual(capacity.rpt_conf_line(added), "ours")
        self.assertEqual(capacity.rpt_conf_line(capacity.remove_rpt_conf_line(added)), "absent")

    def test_local_off_wins(self):
        (self.root / "etc/asrplus").mkdir(parents=True)
        (self.root / capacity.ROLE).write_text("member\n")
        (self.root / capacity.AGENT_CONFIG).write_text("{}")
        policy = {"settings": asrplus_policy.effective({"capacity": 1, "capacityLimit": 7})}
        env = capacity.Env(self.root, runner=FakeNode(self.root))
        self.assertEqual(capacity.desired(env, lambda _c: policy)["limit"], 7)
        (self.root / capacity.LOCAL_OFF).write_text("off\n")
        self.assertEqual(capacity.desired(env, lambda _c: policy)["capacity"], 0)


    def test_status_shows_local_off(self):
        env = capacity.Env(self.root, runner=FakeNode(self.root))
        self.assertFalse(capacity.status(env)["localOff"])
        (self.root / "etc/asrplus").mkdir(parents=True, exist_ok=True)
        (self.root / capacity.LOCAL_OFF).write_text("off\n")
        self.assertTrue(capacity.status(env)["localOff"])


class NetworkSettings(unittest.TestCase):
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
        self.env = capnet.Env(self.root, runner=FakeNode(self.root))

    def tearDown(self):
        self.temp.cleanup()

    def test_save_sends_each_node_its_share(self):
        view = capnet.save(self.env, enforce=True, limit=40, nodes=["1999", "hub-b"])
        self.assertEqual((view["limit"], view["enforce"]), (40, True))
        record = store.read("hub-b", self.env.policy)
        self.assertEqual({k: record["settings"][k] for k in ("capacity", "capacityEnforce", "capacityLimit", "capacityExempt")},
                         {"capacity": 1, "capacityEnforce": 1, "capacityLimit": 40, "capacityExempt": ["1997", "1998", "1999"]})
        self.assertEqual(store.read("hub-c", self.env.policy), {})   # never touched
        local = json.loads((self.root / capacity.LOCAL_SETTINGS).read_text())
        self.assertEqual({key: local[key] for key in ("capacity", "capacityEnforce", "capacityLimit")},
                         {"capacity": 1, "capacityEnforce": 1, "capacityLimit": 40})
        self.assertEqual(local["idleMode"], 0)   # idle disconnect stays off unless turned on
        self.assertEqual(capacity.desired(self.env)["exempt"], ["1997", "1998", "1999"])
        capnet.save(self.env, nodes=[])
        self.assertEqual(store.read("hub-b", self.env.policy)["settings"]["capacity"], 0)
        with self.assertRaises(capacity.CapacityError):
            capnet.save(self.env, limit=0)
        with self.assertRaises(capacity.CapacityError):
            capnet.save(self.env, nodes=["2001"])

    def test_restart_needs_a_waiting_change(self):
        capnet.save(self.env, nodes=["hub-b"])
        with self.assertRaises(capacity.CapacityError):
            capnet.restart(self.env, "hub-b")
        status = self.root / "var/lib/asrplus/remote-status/hub-b.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"generated_epoch": int(time.time()),
                                      "capacity": {"phase": "installed", "restartNeeded": True}}))
        view = capnet.restart(self.env, "hub-b")
        self.assertIn("Restart sent", view["message"])
        queued = list((self.root / "var/lib/asrplus/queue/hub-b").glob("*.json"))
        self.assertEqual(json.loads(queued[0].read_text())["action"], "capacity-restart")


class MasterKeepsMemberCapacityFacts(unittest.TestCase):
    def test_status_filter_keeps_bounded_capacity_facts(self):
        endpoint = load("asrplus_remote_endpoint_cap", "controller/asrplus-remote-endpoint")
        facts = endpoint.update_facts({"capacity": {
            "phase": "installed", "restartNeeded": True, "message": "x" * 900, "secret": "no",
            "live": {"connected": 3, "limit": 60, "exempt": 2, "enforce": True, "refused24h": -1}}})
        cap = facts["capacity"]
        self.assertEqual((cap["phase"], cap["restartNeeded"], len(cap["message"])), ("installed", True, 300))
        self.assertNotIn("secret", cap)
        self.assertEqual((cap["live"]["connected"], cap["live"]["refused24h"]), (3, None))
        self.assertNotIn("capacity", endpoint.update_facts({}))


class AdoptLeavesCapacityAlone(unittest.TestCase):
    def test_capacity_is_not_a_feature_adopt_takes_over(self):
        self.assertNotIn("capacity", asrplus_adopt.PACKAGE_COVERS)

AUDIO = bytes((i * 7) % 256 for i in range(16000))   # two seconds of "u-law"
LOUD = bytes(range(256)) * 5


class AudioNode(FakeNode):
    """A master with sox and one voice; output is whatever the test says."""

    def __init__(self, root: Path, output: bytes = AUDIO):
        super().__init__(root)
        self.output = output
        for tool in ("sox", "piper", "espeak-ng"):
            (root / "usr/bin").mkdir(parents=True, exist_ok=True)
            (root / "usr/bin" / tool).write_text("")
        (root / "usr/lib/piper-tts/voices").mkdir(parents=True, exist_ok=True)
        (root / "usr/lib/piper-tts/voices/en_US-amy-low.onnx").write_text("")
        self.spoken: list[str] = []

    def __call__(self, command, **kwargs):
        if command[0] == "piper":
            Path(command[command.index("-f") + 1]).write_bytes(b"RIFF....")
            return subprocess.CompletedProcess(command, 0, "", "")
        if command[0] == "sox":
            Path(command[command.index("ul") + 1]).write_bytes(self.output)
            return subprocess.CompletedProcess(command, 0, "", "")
        return super().__call__(command, **kwargs)


class RefusalRecording(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.node = AudioNode(self.root)
        self.env = capacity.Env(self.root, runner=self.node)

    def tearDown(self):
        self.temp.cleanup()

    def test_policy_carries_one_hashed_recording_and_refuses_anything_else(self):
        blob = {"sha256": sha(AUDIO), "data": recording.base64.b64encode(AUDIO).decode()}
        self.assertEqual(asrplus_policy.validate_settings({"capacityRecording": blob})["capacityRecording"], blob)
        self.assertIsNone(asrplus_policy.effective(None)["capacityRecording"])
        for bad in ({"sha256": "0" * 64, "data": blob["data"]}, {"sha256": blob["sha256"]}, "x",
                    {"sha256": sha(b"a" * 140000), "data": recording.base64.b64encode(b"a" * 140000).decode()},
                    {"sha256": blob["sha256"], "data": "not base64!"}):
            with self.assertRaises(IntegrityError):
                asrplus_policy.validate_settings({"capacityRecording": bad})

    def test_typed_message_with_an_installed_voice(self):
        self.assertEqual([item["id"] for item in recording.voices(self.env)],
                         ["piper:en_US-amy-low", "espeak:en-us", "espeak:en-gb"])
        state = recording.set_text(self.env, "The  network is full.\nPlease try later.", "piper:en_US-amy-low", "admin")
        self.assertEqual((state["mode"], state["seconds"], state["text"]),
                         ("text", 2.0, "The network is full. Please try later."))
        self.assertEqual(recording.blob(self.env)["sha256"], sha(AUDIO))
        self.assertEqual((self.root / recording.AUDIO).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(capacity.CapacityError):
            recording.set_text(self.env, "x" * 401, "piper:en_US-amy-low")
        with self.assertRaises(capacity.CapacityError):
            recording.set_text(self.env, "hello", "piper:../../etc/passwd")
        with self.assertRaises(capacity.CapacityError):
            recording.set_text(self.env, "hello", "flite:slt")   # not installed here

    def test_too_long_or_unreadable_audio_is_refused_and_keeps_the_old_one(self):
        recording.set_text(self.env, "hello", "piper:en_US-amy-low")
        self.node.output = bytes(125000)         # over 15 seconds
        with self.assertRaises(capacity.CapacityError):
            recording.set_text(self.env, "a much longer message", "piper:en_US-amy-low")
        self.node.output = b""
        with self.assertRaises(capacity.CapacityError):
            recording.set_text(self.env, "hello", "piper:en_US-amy-low")
        self.assertEqual(recording.load(self.env)["sha256"], sha(AUDIO))
        with self.assertRaises(capacity.CapacityError):
            recording.set_upload(self.env, "x.exe", recording.base64.b64encode(b"MZ" + bytes(500)).decode())
        with self.assertRaises(capacity.CapacityError):
            recording.set_upload(self.env, "x.wav", "A" * 4_100_000)

    def test_upload_turn_off_and_on(self):
        wav = b"RIFF" + bytes(300)
        self.node.output = LOUD
        state = recording.set_upload(self.env, "closed <b>.wav", recording.base64.b64encode(wav).decode(), "admin")
        self.assertEqual((state["mode"], state["name"]), ("upload", "closed b.wav"))
        self.assertIsNotNone(recording.blob(self.env))
        self.assertEqual(recording.turn_off(self.env)["mode"], "off")
        self.assertIsNone(recording.blob(self.env))
        self.assertEqual(recording.turn_on(self.env)["mode"], "upload")
        header = recording.preview_wav(self.env)[:12]
        self.assertEqual((header[:4], header[8:]), (b"RIFF", b"WAVE"))

    def test_tampered_audio_is_never_sent(self):
        recording.set_text(self.env, "hello", "piper:en_US-amy-low")
        (self.root / recording.AUDIO).write_bytes(AUDIO[:-1] + b"\x00")
        self.assertIsNone(recording.blob(self.env))
        self.assertEqual(recording.load(self.env)["mode"], "off")

    def test_node_writes_only_a_verified_recording_and_only_while_installed(self):
        blob = {"sha256": sha(AUDIO), "data": recording.base64.b64encode(AUDIO).decode()}
        target = self.root / capacity.RECORDING_FILE
        make_node(self.root)
        node = FakeNode(self.root)
        env = capacity.Env(self.root, runner=node)
        capacity.apply(env, OFF | {"recording": blob})
        self.assertFalse(target.exists())                       # limit not installed: nothing played
        view = capacity.apply(env, ON | {"recording": blob})
        self.assertEqual((target.read_bytes(), target.stat().st_mode & 0o777), (AUDIO, 0o640))
        self.assertTrue(view["recording"])
        self.assertFalse(any(call[:2] == ["systemctl", "restart"] for call in node.calls))
        capacity.apply(env, ON | {"recording": None})           # master turned it off
        self.assertFalse(target.exists())
        capacity.apply(env, ON | {"recording": blob | {"sha256": "0" * 64}})
        self.assertFalse(target.exists())
        self.assertIn("hash", capacity.status(env)["recordingProblem"])
        capacity.apply(env, ON | {"recording": blob})
        capacity.apply(env, OFF)                                # limit removed: recording removed too
        self.assertFalse(target.exists())

    def test_master_sends_every_included_node_the_same_recording(self):
        net = NetworkSettings("test_save_sends_each_node_its_share")
        net.setUp()
        try:
            env = capnet.Env(net.root, runner=AudioNode(net.root))
            capnet.save(env, enforce=True, limit=40, nodes=["1999", "hub-b"])
            view = capnet.save_recording(env, "recording-text", text="We are full.", voice="piper:en_US-amy-low")
            self.assertEqual(view["recording"]["mode"], "text")
            sent = store.read("hub-b", env.policy)["settings"]["capacityRecording"]
            self.assertEqual(sent["sha256"], sha(AUDIO))
            self.assertEqual(store.read("hub-c", env.policy), {})   # not included: untouched
            local = json.loads((net.root / capacity.LOCAL_SETTINGS).read_text())
            self.assertEqual(local["capacityRecording"], sha(AUDIO))
            self.assertEqual(capacity.desired(env)["recording"]["sha256"], sha(AUDIO))
            capnet.save_recording(env, "recording-off")
            self.assertIsNone(store.read("hub-b", env.policy)["settings"]["capacityRecording"])
            self.assertIsNone(capacity.desired(env)["recording"])
        finally:
            net.tearDown()


if __name__ == "__main__":
    unittest.main()
