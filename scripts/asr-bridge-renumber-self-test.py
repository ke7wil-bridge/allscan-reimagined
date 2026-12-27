#!/usr/bin/env python3
"""Self-test for asr-bridge-renumber.py (issue 866). No Asterisk or root needed."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import importlib.util

spec = importlib.util.spec_from_file_location("renumber_under_test", HERE / "asr-bridge-renumber.py")
r = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = r
spec.loader.exec_module(r)

MAIN = "641890"
BRIDGES = [  # id, mode, node, marker style
    ("dmr_1001", "dmr", "1001", "new"), ("ysf_1002", "ysf", "1002", "new"), ("p25_1003", "p25", "1003", "legacy"),
    ("nxdn_1004", "nxdn", "1004", "new"), ("m17_1005", "m17", "1005", "new"), ("dstar_1006", "dstar", "1006", "new"),
    ("dmr_freedmr", "dmr", "1007", "new"),
]


def creation(bridge_id: str) -> str:
    return hashlib.sha256(bridge_id.encode()).hexdigest()[:32]


def block(bridge_id: str, node: str, style: str) -> str:
    if style == "new":
        begin, end = f"; BEGIN ASR BRIDGE {bridge_id} {creation(bridge_id)}\n", f"; END ASR BRIDGE {bridge_id} {creation(bridge_id)}\n"
    else:
        begin, end = f"; ASR BRIDGE SETUP BEGIN {bridge_id}\n", f"; ASR BRIDGE SETUP END {bridge_id}\n"
    return (f"{begin}[{node}] ; {bridge_id} ({node} is the label)\nrxchannel = USRP/127.0.0.1:3400{node[-1]}:3200{node[-1]}\n"
            f"duplex = 1\n{end}")


class Fixture:
    def __init__(self, root: Path, bridges=BRIDGES, extra_rpt: str = ""):
        self.root = root
        self.rpt = root / "rpt.conf"
        self.config = root / "config.json"
        self.manifests = root / "manifests"
        self.installations = root / "installations"
        self.manifests.mkdir()
        self.installations.mkdir()
        text = f"[{MAIN}]\nrxchannel = SimpleUSB/usb\n\n[nodes]\n{MAIN} = radio@127.0.0.1/{MAIN},NONE\n"
        for _, _, node, _ in bridges:
            text += f"{node} = radio@127.0.0.1:4572/{node},NONE\n"
        text += "\n"
        for bridge_id, _, node, style in bridges:
            text += block(bridge_id, node, style) + "\n"
        self.rpt.write_text(text + extra_rpt)
        self.config.write_text(json.dumps({"node": MAIN, "bridges": [
            {"id": b, "mode": m, "node": n, "title": b.upper(), "cardType": "standard"} for b, m, n, _ in bridges
        ] + [{"id": "dmr_net", "mode": "dmr", "node": "1999", "cardType": "dmr_net", "title": "Net"}]}, indent=2) + "\n")
        for bridge_id, _, node, style in bridges:
            if style == "new":
                lines = block(bridge_id, node, style).splitlines(keepends=True)
                self.manifests.joinpath(f"{bridge_id}.json").write_text(json.dumps({
                    "bridgeId": bridge_id, "bridgeNode": node, "mainNode": MAIN,
                    "asteriskBlocks": [{"marker": bridge_id, "creationId": creation(bridge_id),
                                        "sha256": hashlib.sha256("".join(lines).encode()).hexdigest()}]}, indent=2))
            self.installations.joinpath(f"{bridge_id}.json").write_text(json.dumps({"bridgeId": bridge_id, "bridgeNode": node}))
        self.links: dict[str, str] = {}
        self.restarts = 0
        self.fail_after_restart = False
        self.commands: list[str] = []
        self.mode_ok = True

    def run(self, argv, **_kw):
        cmd = " ".join(argv)
        self.commands.append(cmd)
        if argv[:2] == ["systemctl", "restart"]:
            self.restarts += 1
            self.links.clear()
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:2] == ["asterisk", "-rx"]:
            c = argv[2]
            if c.startswith("rpt show variables"):
                links = "".join(f",{l}{n}" for n, l in self.links.items())
                return subprocess.CompletedProcess(argv, 0, f"RPT_LINKS={len(self.links)}{links}\n", "")
            if c.startswith("rpt stats"):
                node = c.split()[-1]
                if self.fail_after_restart and self.restarts == 1:
                    return subprocess.CompletedProcess(argv, 0, "", "")
                present = re.search(rf"(?m)^\[{node}\]", self.rpt.read_text()) is not None
                return subprocess.CompletedProcess(argv, 0, f"NODE {node} STATISTICS\n" if present else "", "")
            m = re.fullmatch(rf"rpt cmd {MAIN} ilink 3 (\d+)", c)
            if m:
                self.links[m.group(1)] = "T"
                return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError(f"unexpected command {cmd}")

    def env(self) -> "r.Env":
        return r.Env(rpt=self.rpt, config=self.config, manifests=self.manifests, installations=self.installations,
                     backups=self.root / "backups", lock=self.root / "lock", run=self.run, sleep=lambda _s: None,
                     friendly_names=None)

    def state(self) -> dict[str, bytes]:
        paths = [self.rpt, self.config, *self.manifests.glob("*.json"), *self.installations.glob("*.json")]
        return {str(p): p.read_bytes() for p in paths}

    def nodes(self) -> dict[str, str]:
        return {b["id"]: b["node"] for b in json.loads(self.config.read_text())["bridges"]}


def refused(fn, needle: str) -> None:
    try:
        fn()
    except r.RenumberError as error:
        assert needle in str(error), f"wrong refusal: {error!r} (wanted {needle!r})"
        return
    raise AssertionError(f"accepted; wanted refusal containing {needle!r}")


def check_consistent(fx: Fixture) -> None:
    """Every record agrees with rpt.conf and the block checksums still verify."""
    text = fx.rpt.read_text()
    for entry in json.loads(fx.config.read_text())["bridges"]:
        if entry["node"] == "1999":
            continue
        bridge_id, node = entry["id"], entry["node"]
        blocks = r.find_blocks(text, bridge_id)
        assert len(blocks) == 1, bridge_id
        lines = text.splitlines(keepends=True)[blocks[0][0]:blocks[0][1]]
        assert any(l.startswith(f"[{node}]") for l in lines), (bridge_id, node)
        assert len([l for l in text.splitlines() if l.startswith(f"{node} = radio@") and l.endswith(f"/{node},NONE")]) == 1, (bridge_id, node)
        manifest = fx.manifests / f"{bridge_id}.json"
        if manifest.exists():
            data = json.loads(manifest.read_text())
            assert data["bridgeNode"] == node
            assert data["asteriskBlocks"][0]["sha256"] == hashlib.sha256("".join(lines).encode()).hexdigest(), bridge_id
        assert json.loads((fx.installations / f"{bridge_id}.json").read_text())["bridgeNode"] == node


def test_swap_and_chain() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        fx = Fixture(Path(tmp))
        check_consistent(fx)
        fx.links = {"1001": "T", "1002": "T", "1007": "T"}
        env = fx.env()
        # The real 641890 need: a six-way chain plus the free number it ends on, in one operation.
        moves = {"ysf_1002": "1008", "p25_1003": "1009", "nxdn_1004": "1010", "m17_1005": "1011",
                 "dstar_1006": "1012", "dmr_freedmr": "1002"}
        plan = r.run({"operation": "plan", "moves": moves}, env)
        assert plan["ok"] and set(plan["moves"]) == set(moves)
        assert not [c for c in fx.commands if "restart" in c], "plan must not touch Asterisk"
        before = fx.state()
        refused(lambda: r.run({"operation": "apply", "moves": moves, "planDigest": "0" * 64}, env), "changed since")
        assert fx.state() == before
        result = r.run({"operation": "apply", "moves": moves, "planDigest": plan["digest"]}, env)
        assert result["ok"] and fx.restarts == 1, "one Asterisk restart for the whole set"
        assert fx.nodes()["ysf_1002"] == "1008" and fx.nodes()["dmr_freedmr"] == "1002" and fx.nodes()["dmr_1001"] == "1001"
        assert fx.nodes()["dstar_1006"] == "1012", "D-Star must move in the same transaction"
        check_consistent(fx)
        assert fx.links == {"1001": "T", "1008": "T", "1002": "T"}, fx.links
        assert "dmr_net" in fx.nodes() and fx.nodes()["dmr_net"] == "1999"
        assert (fx.root / "backups").is_dir()


def test_docker_host_commands() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        fx = Fixture(Path(tmp))
        env = fx.env()
        env.container = "allstarlink3"
        seen = []
        inner = env.run
        def spy(argv, **kw):
            seen.append(list(argv))
            if argv[:2] == ["docker", "exec"]:
                return inner(argv[3:], **kw)
            if argv[:2] == ["docker", "restart"]:
                return inner(["systemctl", "restart", "asterisk.service"], **kw)
            if argv[:3] == ["systemctl", "start", "--no-block"]:
                return subprocess.CompletedProcess(argv, 0, "", "")
            raise AssertionError(argv)
        env.run = spy
        fx.links = {"1001": "T"}
        moves = {"dstar_1006": "1012"}
        plan = r.run({"operation": "plan", "moves": moves}, env)
        r.run({"operation": "apply", "moves": moves, "planDigest": plan["digest"]}, env)
        assert ["docker", "restart", "allstarlink3"] in seen
        assert any(c[:3] == ["docker", "exec", "allstarlink3"] for c in seen)
        assert any(c[:3] == ["systemctl", "start", "--no-block"] for c in seen)
        assert fx.nodes()["dstar_1006"] == "1012" and fx.links == {"1001": "T"}
        check_consistent(fx)


def test_swap_two() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        fx = Fixture(Path(tmp))
        moves = {"ysf_1002": "1003", "p25_1003": "1002"}
        plan = r.run({"operation": "plan", "moves": moves}, fx.env())
        r.run({"operation": "apply", "moves": moves, "planDigest": plan["digest"]}, fx.env())
        assert fx.nodes()["ysf_1002"] == "1003" and fx.nodes()["p25_1003"] == "1002"
        check_consistent(fx)


def test_refusals() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        fx = Fixture(Path(tmp))
        env = fx.env()
        before = fx.state()
        plan = lambda moves: r.run({"operation": "plan", "moves": moves}, env)
        refused(lambda: plan({"ysf_1002": "1003"}), "both")                       # collision
        refused(lambda: plan({"ysf_1002": "1999"}), "1999")
        refused(lambda: plan({"ysf_1002": MAIN}), "1001 to 1998")
        saved_config = fx.config.read_bytes()
        odd = json.loads(fx.config.read_text()); odd["node"] = "1500"; fx.config.write_text(json.dumps(odd))
        refused(lambda: plan({"ysf_1002": "1500"}), "own number")
        fx.config.write_bytes(saved_config)
        refused(lambda: plan({"zello_x": "1020"}), "not in ASR")
        refused(lambda: plan({"ysf_1002": "2000"}), "1001 to 1998")
        refused(lambda: plan({"dmr_net": "1020"}), "fixed at 1999")
        refused(lambda: plan({"nope": "1020"}), "not in ASR")
        refused(lambda: plan({"ysf_1002": "1002"}), "Nothing to change")
        refused(lambda: plan({"ysf_1002": "12"}), "1001 to 1998")
        refused(lambda: r.run({"operation": "plan", "moves": {}}, env), "at least one")
        refused(lambda: r.run({"operation": "plan", "moves": {"ysf_1002": "1020"}, "x": 1}, env), "Unsupported")
        fx.rpt.write_text(fx.rpt.read_text() + "\n[1030]\nrxchannel = x\n")
        refused(lambda: plan({"ysf_1002": "1030"}), "already defined")
        assert {k: v for k, v in fx.state().items() if k != str(fx.rpt)} == {k: v for k, v in before.items() if k != str(fx.rpt)}
        assert not [c for c in fx.commands if "restart" in c]
    with tempfile.TemporaryDirectory() as tmp:
        fx = Fixture(Path(tmp), extra_rpt="; ASR BRIDGE SETUP BEGIN ysf_1002\n")
        refused(lambda: r.run({"operation": "plan", "moves": {"ysf_1002": "1020"}}, fx.env()), "")
    with tempfile.TemporaryDirectory() as tmp:  # a stray mention of the old number inside the block is not guessed at
        fx = Fixture(Path(tmp))
        fx.rpt.write_text(fx.rpt.read_text().replace("duplex = 1\n; END ASR BRIDGE ysf_1002", "duplex = 1\nlinkto = 1002\n; END ASR BRIDGE ysf_1002", 1))
        refused(lambda: r.run({"operation": "plan", "moves": {"ysf_1002": "1020"}}, fx.env()), "outside its stanza")


def test_rollback() -> None:
    for failure in ("asterisk-never-returns", "write-fails"):
        with tempfile.TemporaryDirectory() as tmp:
            fx = Fixture(Path(tmp))
            fx.links = {"1001": "T", "1002": "T"}
            env = fx.env()
            moves = {"ysf_1002": "1020", "p25_1003": "1021"}
            plan = r.run({"operation": "plan", "moves": moves}, env)
            before = fx.state()
            if failure == "asterisk-never-returns":
                fx.fail_after_restart = True
                env.sleep = lambda _s: None
            else:
                original = r.atomic_write
                calls = {"n": 0}
                def flaky(path, data):
                    calls["n"] += 1
                    if calls["n"] == 3:
                        raise OSError("disk full")
                    return original(path, data)
                r.atomic_write = flaky
            try:
                refused(lambda: r.run({"operation": "apply", "moves": moves, "planDigest": plan["digest"]}, env), "Nothing was changed")
            finally:
                if failure == "write-fails":
                    r.atomic_write = original
            assert fx.state() == before, f"{failure}: files were not restored"
            check_consistent(fx)


def test_unowned_notes_and_lock() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        fx = Fixture(Path(tmp))
        plan = r.run({"operation": "plan", "moves": {"p25_1003": "1030"}}, fx.env())
        assert any("no ownership record" in note for note in plan["notes"]), plan["notes"]
        import fcntl
        with open(fx.root / "lock", "a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            refused(lambda: r.run({"operation": "apply", "moves": {"p25_1003": "1030"}, "planDigest": plan["digest"]}, fx.env()), "Another bridge change")


def test_service_namespace_check() -> None:
    import os
    pids = {"asr-reflector-relay-ysf": "11", "mmdvm-bridge-ysf": "12"}
    ns = {"/proc/5/ns/net": "net:[1]", "/proc/11/ns/net": "net:[1]", "/proc/12/ns/net": "net:[9]"}

    def run(cmd, **_k):
        out = ""
        if cmd[0] == "docker":
            out = "5\n"
        elif cmd[:2] == ["systemctl", "list-units"]:
            out = "".join(f"{u}.service loaded active running x\n" for u in pids)
        elif cmd[:2] == ["systemctl", "show"]:
            out = pids[cmd[-1].removesuffix(".service")] + "\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    real = os.readlink
    os.readlink = lambda path: ns[str(path)]
    try:
        env = r.Env(rpt=Path("x"), config=Path("x"), manifests=Path("x"), installations=Path("x"), backups=Path("x"), lock=Path("x"),
                    run=run, sleep=lambda _s: None, container="allstarlink3")
        bad = r.check_services(env, 10)
        assert bad == ["mmdvm-bridge-ysf.service"], bad
        pids["mmdvm-bridge-ysf"] = "11"
        assert r.check_services(env, 10) == []
        env.container = None
        assert r.check_services(env) == []
    finally:
        os.readlink = real


def main() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"{name}: PASS")
    print("ASR bridge renumber self-test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
